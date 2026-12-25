"""Identifier folding and expression translation helpers."""

import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

import sqlglot
from sqlglot import Expr, TokenType, exp
from sqlglot.errors import SqlglotError

from pgrecon.convert.target import Target

_PLAIN_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")

_RESERVED = {
    "all",
    "analyse",
    "analyze",
    "and",
    "any",
    "array",
    "as",
    "asc",
    "asymmetric",
    "both",
    "case",
    "cast",
    "check",
    "collate",
    "column",
    "constraint",
    "create",
    "current_date",
    "current_role",
    "current_time",
    "current_timestamp",
    "current_user",
    "default",
    "deferrable",
    "desc",
    "distinct",
    "do",
    "else",
    "end",
    "except",
    "false",
    "fetch",
    "for",
    "foreign",
    "from",
    "grant",
    "group",
    "having",
    "in",
    "initially",
    "intersect",
    "into",
    "lateral",
    "leading",
    "limit",
    "localtime",
    "localtimestamp",
    "not",
    "null",
    "offset",
    "on",
    "only",
    "or",
    "order",
    "placing",
    "primary",
    "references",
    "returning",
    "select",
    "session_user",
    "some",
    "symmetric",
    "table",
    "then",
    "to",
    "trailing",
    "true",
    "union",
    "unique",
    "user",
    "using",
    "variadic",
    "when",
    "where",
    "window",
    "with",
}


# Words a Paritas server refuses as an unquoted table or column name
# beyond the ones PostgreSQL reserves. Each was found by trying it
# unquoted on a development build of Paritas, December 2026.
_PARITAS_ALSO_QUOTED = {
    "authorization",
    "binary",
    "binary_double_infinity",
    "binary_double_nan",
    "binary_float_infinity",
    "binary_float_nan",
    "collation",
    "concurrently",
    "cross",
    "current_catalog",
    "current_schema",
    "freeze",
    "full",
    "ilike",
    "infinite",
    "inner",
    "is",
    "isnull",
    "join",
    "left",
    "like",
    "minus",
    "nan",
    "natural",
    "nocopy",
    "nocycle",
    "notnull",
    "outer",
    "overlaps",
    "right",
    "rowid",
    "rownum",
    "similar",
    "sysdate",
    "system_user",
    "systimestamp",
    "tablesample",
    "values",
    "verbose",
}

# Of those, the words Oracle reserves or reads as a value. Written
# without quotes in source text such a word is Oracle syntax and never
# a name, so it stays bare.
_ORACLE_SYNTAX = {
    "binary_double_infinity",
    "binary_double_nan",
    "binary_float_infinity",
    "binary_float_nan",
    "is",
    "like",
    "minus",
    "rowid",
    "rownum",
    "sysdate",
    "systimestamp",
    "values",
}

_target: ContextVar[Target] = ContextVar("pgrecon_target", default=Target.POSTGRES)


@contextmanager
def writing_for(target: Target) -> Iterator[None]:
    """Spell names and expressions for this target inside the block.

    Names are written from some fifty places; the target reaches them
    here instead of through every signature. Outside a block the
    target is PostgreSQL.
    """
    token = _target.set(target)
    try:
        yield
    finally:
        _target.reset(token)


def _for_paritas() -> bool:
    return _target.get() is Target.PARITAS


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _paritas_bare(name: str) -> str | None:
    """An Oracle name written without quotes for Paritas, or None.

    A Paritas server reads a quoted name the way Oracle does: "ORDER"
    and an unquoted order are one name, "order" is another. So a name
    Oracle stores in uppercase is written bare in lowercase when the
    server takes it that way, and every other name keeps Oracle's
    spelling inside quotes - the spelling the application sends.
    """
    lowered = name.lower()
    if (
        name == name.upper()
        and _PLAIN_IDENT.match(lowered)
        and lowered not in _RESERVED
        and lowered not in _PARITAS_ALSO_QUOTED
    ):
        return lowered
    return None


def fold_case(name: str) -> str:
    """The spelling PostgreSQL will know the name by.

    Oracle stores a name created without quotes in uppercase and
    matches it case-insensitively; PostgreSQL does the same in
    lowercase, so those fold. A name carrying lowercase letters was
    created quoted and case-sensitive on Oracle and keeps its
    spelling exactly. Every emitter goes through this one rule, so a
    table, its comments, its grants, its checks, and the views over
    it all spell the name the same way.
    """
    return name.lower() if name == name.upper() else name


def ident(name: str) -> str:
    """A catalog name as the script writes it; quoted only when needed.

    For PostgreSQL the name folds to PostgreSQL's case. For Paritas a
    name that needs quotes keeps Oracle's spelling, see _paritas_bare.
    """
    if _for_paritas():
        bare = _paritas_bare(name)
        return bare if bare is not None else _quoted(name)
    folded = fold_case(name)
    if _PLAIN_IDENT.match(folded) and folded not in _RESERVED:
        return folded
    return _quoted(folded)


def ident_written(written: str) -> str:
    """ident() for a name read from source text, quotes included.

    Source text writes a name without quotes in any case and Oracle
    means the uppercase one; the Paritas rule needs that spelling.
    """
    if _for_paritas():
        quoted = len(written) > 1 and written[0] == written[-1] == '"'
        return ident(written[1:-1] if quoted else written.upper())
    return ident(written.strip('"'))


def stored_case(name: str) -> str:
    """The spelling the server's catalog holds for a catalog name."""
    if _for_paritas():
        if name == name.upper():
            return name.lower()
        return name.upper() if name == name.lower() else name
    return fold_case(name)


def spelled(node: Expr) -> str:
    """An identifier of a folded tree as the script writes it."""
    if _for_paritas() and isinstance(node, exp.Identifier):
        return _quoted(node.name) if node.quoted else node.name
    return ident(node.name)


def _spell_for_paritas(node: exp.Identifier) -> None:
    """Set a parsed identifier to its Paritas spelling, in place."""
    oracle = node.name if node.quoted else node.name.upper()
    bare = _paritas_bare(oracle)
    if bare is None and not node.quoted and oracle.lower() in _ORACLE_SYNTAX:
        bare = oracle.lower()
    node.set("this", oracle if bare is None else bare)
    node.set("quoted", bare is None)


# PostgreSQL truncates identifiers to 63 bytes at parse time, quoted
# or not, keeping multibyte characters whole. Oracle allows 128 bytes
# from 12.2, so catalog names can arrive past the limit; two of them
# agreeing on their first 63 bytes would fold to the same name and
# make the DDL fail.
_NAMEDATALEN = 63


def over_limit(name: str) -> bool:
    return len(name.encode("utf-8")) > _NAMEDATALEN


def pg_truncate(name: str) -> str:
    """The name PostgreSQL will actually store."""
    cut = name.encode("utf-8")[:_NAMEDATALEN]
    while cut:
        try:
            return cut.decode("utf-8")
        except UnicodeDecodeError:
            cut = cut[:-1]
    return ""


def truncation_clash(names: Iterable[str]) -> tuple[str, str] | None:
    """The first pair of names PostgreSQL would fold together, if any."""
    seen: dict[str, str] = {}
    for name in names:
        key = pg_truncate(fold_case(name))
        prior = seen.get(key)
        if prior is not None and prior != name:
            return prior, name
        seen[key] = name
    return None


def _concat_parts(node: Expr) -> list[Expr]:
    """The operands of a concatenation, flattened across its links."""
    if isinstance(node, exp.DPipe):
        return _concat_parts(node.this) + _concat_parts(node.expression)
    if isinstance(node, exp.Concat):
        parts: list[Expr] = []
        for operand in node.expressions:
            parts.extend(_concat_parts(operand))
        return parts
    return [node]


# Oracle TRUNC(date, format) formats that name a date_trunc field.
# Week formats other than ISO, day-of-week formats, and ISO years have
# no field and decline.
_TRUNC_UNITS = {
    "CC": "century",
    "SCC": "century",
    "SYYYY": "year",
    "YYYY": "year",
    "YEAR": "year",
    "SYEAR": "year",
    "YYY": "year",
    "YY": "year",
    "Y": "year",
    "Q": "quarter",
    "MONTH": "month",
    "MON": "month",
    "MM": "month",
    "RM": "month",
    "IW": "week",
    "DDD": "day",
    "DD": "day",
    "J": "day",
    "HH": "hour",
    "HH12": "hour",
    "HH24": "hour",
    "MI": "minute",
}
_PG_TRUNC_FIELDS = {
    "microseconds",
    "milliseconds",
    "second",
    "minute",
    "hour",
    "day",
    "week",
    "month",
    "quarter",
    "year",
    "decade",
    "century",
    "millennium",
}


def _trunc_unit_guard(tree: Expr) -> str | None:
    """Why a date truncation cannot ship, or None.

    sqlglot turns Oracle TRUNC over a date into date_trunc but keeps
    the Oracle format string; the fold maps the formats that have a
    field, and whatever is left has none.
    """
    for node in tree.walk():
        if isinstance(node, exp.DateTrunc | exp.TimestampTrunc):
            unit = node.args.get("unit")
        elif _func_name(node) == "DATE_TRUNC" and isinstance(node, exp.Anonymous):
            # The postgres dialect re-reads an unknown field as a plain
            # call; the first argument is the field.
            unit = node.expressions[0] if node.expressions else None
        else:
            continue
        # A literal on the Oracle side, a bare field name once the
        # postgres dialect has re-read its own output.
        text = unit.name if unit is not None else ""
        if text.lower() not in _PG_TRUNC_FIELDS:
            return (
                f"TRUNC format '{text}' has no date_trunc field in"
                " PostgreSQL; rewrite it by hand"
            )
    return None


def _fold_identifiers(tree: Expr) -> Expr:
    """Fold identifiers to the converter's spelling; drop schema qualifiers.

    DBMS_METADATA quotes every identifier in uppercase; carried as-is
    the view would reference "EMP" while the converted table is emp.
    The fold is the same one ident() applies to DDL, so case-sensitive
    and reserved names come out spelled exactly as their objects were
    created. Single-schema conversion also drops the owner prefix.

    Concatenation chains become NULLIF(concat(...), ''): Oracle ||
    treats NULL as the empty string where PostgreSQL || yields NULL,
    concat() ignores NULLs, and NULLIF restores the one case Oracle
    does return NULL - every part empty, since in Oracle '' IS NULL.
    The concat call is emitted anonymously because sqlglot renders its
    own Concat node back to || on the postgres dialect.
    """
    # Oracle's raw conversions have PostgreSQL spellings.
    for node in list(tree.walk()):
        if not isinstance(node, exp.Anonymous) or not node.expressions:
            continue
        name = str(node.this).upper()
        if name == "HEXTORAW":
            node.replace(
                exp.Anonymous(
                    this="decode",
                    expressions=[node.expressions[0], exp.Literal.string("hex")],
                )
            )
        elif name == "RAWTOHEX":
            node.replace(
                exp.Anonymous(
                    this="encode",
                    expressions=[node.expressions[0], exp.Literal.string("hex")],
                )
            )
    # Oracle's USER is a function spelled like a column; a column that
    # is really named USER arrives quoted from the catalog and stays.
    # It runs before the fold, which would quote the reserved word.
    for node in list(tree.walk()):
        if (
            isinstance(node, exp.Column)
            and node.name.upper() == "USER"
            and not node.args.get("table")
            and isinstance(node.this, exp.Identifier)
            and not node.this.quoted
        ):
            node.replace(exp.CurrentUser())
    paritas = _for_paritas()
    for node in tree.walk():
        if isinstance(node, exp.Identifier) and paritas:
            _spell_for_paritas(node)
        elif isinstance(node, exp.Identifier):
            folded = fold_case(node.name)
            node.set("this", folded)
            node.set("quoted", not _PLAIN_IDENT.match(folded) or folded in _RESERVED)
        if isinstance(node, exp.Table | exp.Column) and node.args.get("db"):
            node.set("db", None)
        if isinstance(node, exp.DateTrunc | exp.TimestampTrunc):
            unit = node.args.get("unit")
            if isinstance(unit, exp.Literal) and unit.is_string:
                mapped = _TRUNC_UNITS.get(str(unit.this).upper())
                if mapped is not None:
                    unit.set("this", mapped)
    chains = [
        node
        for node in tree.walk()
        if isinstance(node, exp.DPipe | exp.Concat)
        and not isinstance(node.parent, exp.DPipe | exp.Concat)
    ]
    for chain in chains:
        chain.replace(
            exp.Nullif(
                this=exp.Anonymous(this="concat", expressions=_concat_parts(chain)),
                expression=exp.Literal.string(""),
            )
        )
    stamps = [node for node in tree.walk() if _func_name(node) == "SYSTIMESTAMP"]
    for node in stamps:
        node.replace(exp.CurrentTimestamp())
    _fold_day_arithmetic(tree)
    # Oracle GROUPING_ID(a, b) and PostgreSQL GROUPING(a, b) return
    # the same bit vector; only the name differs.
    grouping = [n for n in tree.walk() if isinstance(n, exp.GroupingId)]
    for node in grouping:
        node.replace(exp.Anonymous(this="GROUPING", expressions=node.expressions))
    # The postgres generator casts every division's numerator to
    # double precision to avoid integer division; Oracle NUMBER
    # arithmetic is exact decimal, and PostgreSQL's two-argument
    # round() exists only for numeric, so cast to decimal instead -
    # a numerator already cast by the source stays as written.
    # A Paritas server divides as Oracle does, whole-number types
    # included, and reads DECIMAL without digits as a whole number, so
    # there the division is written as the source has it; marking it
    # typed is what stops the generator adding its own cast.
    for node in tree.walk():
        if isinstance(node, exp.Div) and paritas:
            node.set("typed", True)
        elif isinstance(node, exp.Div) and not isinstance(node.this, exp.Cast):
            node.set("this", exp.Cast(this=node.this, to=exp.DataType.build("DECIMAL")))
    # Oracle folds '' to NULL, so a DECODE argument written as '' is a
    # NULL search, result, or default; compared as a real empty string
    # it would never match. The rest of the translation is sqlglot's
    # CASE, which renders NULL searches as IS NULL and column searches
    # with a both-NULL match - DECODE's null-equals-null rule.
    for node in tree.walk():
        if isinstance(node, exp.DecodeCase):
            for item in list(node.expressions):
                if isinstance(item, exp.Literal) and item.is_string and not item.this:
                    item.replace(exp.Null())
    return tree


# A stand-in for NUMBER written without digits, while the text is
# parsed: the parser reads NUMBER, NUMERIC and DECIMAL as one type and
# forgets which word the source used.
_BARE_NUMBER = "PGRECON_BARE_NUMBER"
_STAR_ONLY = (TokenType.L_PAREN, TokenType.STAR, TokenType.R_PAREN)


def _mark_bare_number(text: str) -> str:
    """The text with each NUMBER that has no digits replaced by a mark.

    NUMBER(*) has none either and is marked whole. Tokens decide, so
    the word inside a string literal or a quoted name is left alone.
    """
    tokens = sqlglot.tokenize(text, dialect="oracle")
    spans = []
    for at, token in enumerate(tokens):
        if token.token_type is not TokenType.DECIMAL or token.text.upper() != "NUMBER":
            continue
        after = tuple(t.token_type for t in tokens[at + 1 : at + 4])
        if after == _STAR_ONLY:
            spans.append((token.start, tokens[at + 3].end))
        elif not after or after[0] is not TokenType.L_PAREN:
            spans.append((token.start, token.end))
    for start, end in reversed(spans):
        text = text[:start] + _BARE_NUMBER + text[end + 1 :]
    return text


def parse_oracle(text: str) -> list[Expr | None]:
    """Oracle SQL parsed into trees, one per statement.

    For a Paritas target a NUMBER without digits stays NUMBER. The
    PostgreSQL writer would spell it DECIMAL, and a Paritas server
    reads DECIMAL without digits as a whole number: measured on a
    development build of Paritas, December 2026, CAST(7.5 AS DECIMAL)
    and CAST(7.5 AS DECIMAL(*)) are 8 there, CAST(7.5 AS NUMBER) and
    CAST(7.5 AS NUMBER(*)) are 7.5. A text that does not parse with
    the mark in it is parsed as it was.
    """
    if not _for_paritas() or "NUMBER" not in text.upper():
        return sqlglot.parse(text, dialect="oracle")
    try:
        parsed = sqlglot.parse(_mark_bare_number(text), dialect="oracle")
    except SqlglotError:
        return sqlglot.parse(text, dialect="oracle")
    for tree in parsed:
        if tree is None:
            continue
        marks = [
            node
            for node in tree.find_all(exp.DataType)
            if node.this is exp.DataType.Type.USERDEFINED
            and str(node.args.get("kind") or "").upper() == _BARE_NUMBER
        ]
        for node in marks:
            node.replace(
                exp.DataType(this=exp.DataType.Type.USERDEFINED, kind="NUMBER")
            )
    return parsed


def _fold_expression(expression: str) -> str | None:
    """An index expression folded to converted identifiers, or None."""
    try:
        parsed = parse_oracle(f"SELECT {expression}")
        tree = parsed[0] if parsed else None
        if tree is None:
            return None
        folded = _fold_identifiers(tree)
        if _trunc_unit_guard(folded) is not None:
            # The postgres dialect normalizes unknown fields when it
            # re-reads its own output, so the check runs here, on the
            # Oracle-side tree, or not at all.
            return None
        select = folded.find(exp.Select)
        if select is None or not select.expressions:
            return None
        head = select.expressions[0]
        if isinstance(head, exp.Alias) or len(select.expressions) != 1:
            # An index expression is one expression; a trailing DESC or
            # a stray comma parses as an alias or a second column and
            # would ship as nonsense.
            return None
        return str(head.sql(dialect="postgres"))
    except SqlglotError:
        return None


def _fold_condition(condition: str) -> str | None:
    """A check condition with identifiers folded, or None to decline.

    Oracle stores conditions with quoted uppercase identifiers that
    would miss the lowercase columns this converter creates; the same
    folding the views get fixes them, through a throwaway SELECT.
    """
    try:
        parsed = parse_oracle(f"SELECT 1 WHERE {condition}")
        tree = parsed[0] if parsed else None
        if tree is None:
            return None
        folded = _fold_identifiers(tree)
        if _trunc_unit_guard(folded) is not None:
            return None
        where = folded.find(exp.Where)
        if where is None:
            return None
        return str(where.this.sql(dialect="postgres"))
    except SqlglotError:
        return None


_UNSUPPORTED_EXPR_FUNCS = {"SYS_GUID", "SYS_CONTEXT", "USERENV"}


def _func_name(node: Expr) -> str:
    """The call name of a function node, uppercased; '' otherwise."""
    if isinstance(node, exp.Anonymous):
        return str(node.this).upper()
    if isinstance(node, exp.Func):
        return node.sql_name().upper()
    return ""


def _reparse(folded: str) -> Expr | None:
    try:
        parsed = sqlglot.parse(f"SELECT {folded}", dialect="postgres")
        return parsed[0] if parsed else None
    except SqlglotError:
        return None


def _default_guard(folded: str) -> str | None:
    """Why a folded expression cannot ship, or None.

    The fold makes syntax valid; this walks the tree for calls
    PostgreSQL does not have. SYS_GUID and the context readers have
    no counterpart, and TO_DATE over a non-literal folds into a
    signature that does not exist. Walking nodes rather than text
    means a string literal that merely mentions SYS_GUID stays
    innocent.
    """
    tree = _reparse(folded)
    if tree is None:
        return "expression could not be re-checked; rewrite it by hand"
    unit_guard = _trunc_unit_guard(tree)
    if unit_guard is not None:
        return unit_guard
    for node in tree.walk():
        name = _func_name(node)
        if name in _UNSUPPORTED_EXPR_FUNCS or name.startswith("SYS_OP_"):
            return (
                f"{name} has no PostgreSQL counterpart here; choose a"
                " replacement by hand"
            )
        if name in ("TO_DATE", "STR_TO_DATE"):
            if isinstance(node, exp.Anonymous):
                first = node.expressions[0] if node.expressions else None
            else:
                first = node.args.get("this")
            if not (isinstance(first, exp.Literal) and first.is_string):
                return (
                    "TO_DATE over a non-literal has no matching"
                    " PostgreSQL signature; rewrite it by hand"
                )
    return None


_DATE_SOURCES = {
    "CURRENT_TIMESTAMP",
    "CURRENT_DATE",
    "NOW",
    "TO_DATE",
    "TO_TIMESTAMP",
    "STR_TO_DATE",
    "LOCALTIMESTAMP",
}


def _is_numeric_expr(node: Expr) -> bool:
    """A number the tree can prove: literals and arithmetic over them."""
    if isinstance(node, exp.Literal):
        return not node.is_string
    if isinstance(node, exp.Neg | exp.Paren | exp.Cast):
        return _is_numeric_expr(node.this)
    if isinstance(node, exp.Add | exp.Sub | exp.Mul | exp.Div):
        return _is_numeric_expr(node.this) and _is_numeric_expr(node.expression)
    return False


def _is_date_source(node: Expr) -> bool:
    """A value the tree knows is a date: the pseudo-columns and builders."""
    return (
        isinstance(node, exp.CurrentTimestamp | exp.CurrentDate)
        or _func_name(node) in _DATE_SOURCES
    )


def _days_as_interval(days: Expr) -> Expr:
    factor = days if isinstance(days, exp.Literal | exp.Paren) else exp.Paren(this=days)
    return exp.Mul(
        this=factor, expression=exp.Interval(this=exp.Literal.string("1 day"))
    )


def _fold_day_arithmetic(tree: Expr) -> None:
    """Rewrite date +/- number where the tree knows the date side.

    Oracle counts the number as days: SYSDATE - 1 is yesterday and
    SYSTIMESTAMP - 5/1440 is five minutes ago. PostgreSQL has no
    operator between a timestamp and a number and rejects the view or
    check at CREATE time, so the number becomes a multiple of one day.
    Over a TIMESTAMP Oracle hands back a DATE, dropping fractional
    seconds; the interval form keeps them, a difference visible only
    at sub-second resolution. A column on the date side is left alone
    here - its type is known only to callers, who guard it by name.
    """
    for node in list(tree.walk()):
        if not isinstance(node, exp.Add | exp.Sub):
            continue
        left, right = node.this, node.expression
        if _is_date_source(left) and _is_numeric_expr(right):
            node.set("expression", _days_as_interval(right))
        elif (
            isinstance(node, exp.Add)
            and _is_numeric_expr(left)
            and _is_date_source(right)
        ):
            node.set("this", _days_as_interval(left))


def _date_arithmetic_guard(
    tree: Expr, date_columns: set[str], number_columns: set[str] | None = None
) -> str | None:
    """Why date arithmetic over known columns cannot ship, or None.

    The fold rewrites SYSDATE + n because it knows SYSDATE is a date;
    a column's type reaches here only through the caller. A date
    column plus a bare number, or a date plus a number column, is a
    type error on PostgreSQL and Oracle's days-arithmetic in disguise.
    """
    numbers = number_columns or set()
    for node in tree.walk():
        if not isinstance(node, exp.Add | exp.Sub):
            continue
        pairs = ((node.this, node.expression), (node.expression, node.this))
        for side, other in pairs:
            if (
                isinstance(side, exp.Column)
                and side.name.upper() in date_columns
                and _is_numeric_expr(other)
            ):
                return (
                    f"{side.name.upper()} is a date column and the number means"
                    " days; rewrite the arithmetic with an interval by hand"
                )
            if (
                _is_date_source(side)
                and isinstance(other, exp.Column)
                and other.name.upper() in numbers
            ):
                return (
                    f"{other.name.upper()} is a number column that Oracle counts"
                    " as days; rewrite the arithmetic with an interval by hand"
                )
    return None


def _date_function_guard(folded: str, date_columns: set[str]) -> str | None:
    """Why a folded expression misuses a date, or None.

    Oracle TRUNC and ROUND accept dates; PostgreSQL's do not, and the
    fold cannot know a column's type. Callers pass the table's date
    and timestamp columns so TRUNC(created) declines by name instead
    of shipping DDL the server rejects; a date function as the
    argument declines the same way.
    """
    tree = _reparse(folded)
    if tree is None:
        return None
    for node in tree.walk():
        name = _func_name(node)
        if name not in ("TRUNC", "ROUND"):
            continue
        if isinstance(node, exp.Anonymous):
            first = node.expressions[0] if node.expressions else None
        else:
            first = node.args.get("this")
        if isinstance(first, exp.Column) and first.name.upper() in date_columns:
            return (
                f"{name} over date column {first.name.upper()} has no PostgreSQL"
                " counterpart; use date_trunc by hand"
            )
        if first is not None and (
            _func_name(first) in _DATE_SOURCES
            or isinstance(first, exp.CurrentTimestamp | exp.CurrentDate)
        ):
            return (
                f"{name} over a date expression has no PostgreSQL counterpart;"
                " use date_trunc by hand"
            )
    return _date_arithmetic_guard(tree, date_columns)


_TEXT_FUNCS = {
    "UPPER",
    "LOWER",
    "INITCAP",
    "TRIM",
    "LTRIM",
    "RTRIM",
    "LENGTH",
    "SUBSTR",
    "SUBSTRING",
    "INSTR",
    "STRPOS",
    "REPLACE",
    "LPAD",
    "RPAD",
    "TRANSLATE",
    "REGEXP_LIKE",
    "REGEXP_REPLACE",
    "REGEXP_SUBSTR",
}
_NUMBER_FUNCS = {"ABS", "FLOOR", "CEIL", "CEILING", "MOD", "POWER", "SQRT", "SIGN"}


def _first_argument(node: Expr) -> Expr | None:
    if isinstance(node, exp.Anonymous):
        return node.expressions[0] if node.expressions else None
    return node.args.get("this")


def _family_of(node: Expr, families: dict[str, str]) -> str | None:
    if isinstance(node, exp.Column):
        return families.get(node.name.upper())
    if isinstance(node, exp.Literal):
        return "text" if node.is_string else "number"
    return None


def _type_mismatch_guard(folded: str, families: dict[str, str]) -> str | None:
    """Why an expression leans on Oracle's implicit conversions, or None.

    Oracle upper-cases a NUMBER and coalesces a VARCHAR2 with 0 by
    converting silently; PostgreSQL refuses both. The callers pass the
    table's column families so the expression is checked where the
    types are known, and declines by name instead of shipping.
    """
    tree = _reparse(folded)
    if tree is None:
        return None
    for node in tree.walk():
        name = _func_name(node)
        if name in _TEXT_FUNCS or name in _NUMBER_FUNCS or name in ("TRUNC", "ROUND"):
            first = _first_argument(node)
            family = _family_of(first, families) if first is not None else None
            wanted = "text" if name in _TEXT_FUNCS else "number"
            if name in ("TRUNC", "ROUND") and family == "datetime":
                continue  # the date guard owns that case
            if (
                isinstance(first, exp.Column)
                and family is not None
                and family != wanted
            ):
                return (
                    f"{name} over {family} column {first.name.upper()} relies on"
                    " Oracle's implicit conversion; cast it explicitly by hand"
                )
        if isinstance(node, exp.Coalesce):
            seen = {
                f
                for f in (
                    _family_of(arg, families) for arg in [node.this, *node.expressions]
                )
                if f is not None
            }
            if len(seen) > 1:
                return (
                    "COALESCE mixes " + " and ".join(sorted(seen)) + "; Oracle"
                    " converted implicitly, PostgreSQL will not - cast by hand"
                )
    return None


def _default_column_guard(folded: str) -> str | None:
    """Why a column default cannot ship, or None.

    A default cannot read other columns on PostgreSQL, and every Oracle
    pseudo-column the fold did not translate - UID, ROWNUM, LEVEL -
    reaches here looking like one.
    """
    tree = _reparse(folded)
    if tree is None:
        return None
    for node in tree.walk():
        if isinstance(node, exp.Column):
            return (
                f"default refers to {node.name.upper()}, a column or Oracle"
                " pseudo-column; PostgreSQL defaults cannot - choose a"
                " replacement by hand"
            )
    return None


def _referenced_columns(folded: str) -> set[str] | None:
    """Column names a folded condition references, or None on reparse
    failure so the caller can fall back to a token scan."""
    tree = _reparse(f"1 WHERE {folded}")
    if tree is None:
        return None
    return {c.name.upper() for c in tree.find_all(exp.Column)}
