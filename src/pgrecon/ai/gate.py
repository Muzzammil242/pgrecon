"""PostgreSQL's own parser as the gate in front of every draft.

The parser is PostgreSQL's grammar as a library: it reads a statement
and never runs it, so a draft cannot do anything here.

A verdict is one of three. "parsed" means the grammar accepted every
statement and every function body. "invalid" carries the parser's
message. "unchecked" means the checker could not read some part,
through no known fault of the draft; the caller must never show it as
parsed.

"parsed" is about form only; NOT_PROVEN says what it leaves open.
"""

import json
from dataclasses import dataclass
from typing import Any

from pgrecon.extras import need

NOT_PROVEN = (
    "Parsed means well formed, nothing more. The check does not run the"
    " draft and does not look up tables, columns, functions, types, or"
    " variables used in expressions; it does not read SQL built as text"
    " for EXECUTE, notice a missing RETURN, or compare the draft with the"
    " Oracle source. It reads PostgreSQL 18 grammar, so an older server"
    " may still refuse the text."
)


@dataclass(frozen=True)
class Verdict:
    status: str  # parsed | invalid | unchecked
    detail: str | None = None


def load_parser() -> Any:
    """The parser library, or the extra that brings it."""
    return need("postgast", "postgast", "draft")


def _text(node: Any) -> str:
    """The first string of an option's value, which may be a list."""
    if node.WhichOneof("node") == "list":
        node = node.list.items[0]
    return str(node.string.sval)


def _check_plpgsql(parser: Any, sql: str, returns_trigger: bool) -> Verdict:
    """One statement whose body is PL/pgSQL."""
    try:
        read = parser.parse_plpgsql(sql)
    except parser.PgQueryError as exc:
        # An error in the body names the function being compiled.
        # Without that it comes from the library around the grammar,
        # which cannot look up some parameter types, x.y%TYPE among them.
        if exc.context and not exc.message.startswith("Not implemented"):
            return Verdict("invalid", f"plpgsql body: {exc}")
        return Verdict("unchecked", f"the plpgsql checker stopped: {exc}")
    except json.JSONDecodeError as exc:
        # The library raises a syntax error before it prints its tree,
        # and it prints a broken tree for every trigger function. Here
        # the grammar has accepted the body; elsewhere the cause is
        # not known.
        if returns_trigger:
            return Verdict("parsed")
        return Verdict("unchecked", f"the plpgsql checker failed: {exc}")
    except Exception as exc:
        return Verdict("unchecked", f"the plpgsql checker failed: {exc}")
    if len(read) != 1 or "action" not in read[0].get("PLpgSQL_function", {}):
        return Verdict("unchecked", "the plpgsql checker did not read the body")
    return Verdict("parsed")


def _check_body(parser: Any, statement: Any, sql: str) -> Verdict:
    """The body of one statement, where it has one."""
    kind = statement.WhichOneof("node")
    if kind == "do_stmt":
        options, language = statement.do_stmt.args, "plpgsql"
    elif kind == "create_function_stmt":
        options, language = statement.create_function_stmt.options, ""
    else:
        return Verdict("parsed")
    body: str | None = None
    for option in options:
        element = option.def_elem
        if element.defname == "language":
            language = _text(element.arg)
        elif element.defname == "as":
            body = _text(element.arg)
    if body is None:
        # BEGIN ATOMIC and RETURN: the statement's grammar read it.
        return Verdict("parsed")
    if not language:
        return Verdict("invalid", "no language specified")
    if language == "plpgsql":
        trigger = kind == "create_function_stmt" and [
            name.string.sval
            for name in statement.create_function_stmt.return_type.names
        ][-1:] == ["trigger"]
        return _check_plpgsql(parser, sql, trigger)
    if language != "sql":
        return Verdict("unchecked", f"no checker for a body in {language}")
    try:
        parser.parse(body)
    except parser.PgQueryError as exc:
        return Verdict("invalid", f"sql body: {exc}")
    return Verdict("parsed")


def check(sql: str) -> Verdict:
    """The parser's verdict on one draft."""
    parser = load_parser()
    # The library stops reading at a NUL and would pass what follows.
    if "\0" in sql:
        return Verdict("invalid", "the text holds a NUL character")
    try:
        data = sql.encode("utf-8")
    except UnicodeEncodeError:
        return Verdict("invalid", "the text is not valid Unicode")
    unchecked: Verdict | None = None
    try:
        tree = parser.parse(sql)
        if not tree.stmts:
            return Verdict("invalid", "the text holds no statement")
        for raw in tree.stmts:
            # Offsets count bytes; a length of 0 runs to the end.
            end = raw.stmt_location + raw.stmt_len if raw.stmt_len else len(data)
            one = data[raw.stmt_location : end].decode("utf-8")
            verdict = _check_body(parser, raw.stmt, one)
            if verdict.status == "invalid":
                return verdict
            if verdict.status == "unchecked":
                unchecked = unchecked or verdict
    except parser.PgQueryError as exc:
        return Verdict("invalid", f"statement grammar: {exc}")
    except Exception as exc:
        return Verdict("unchecked", f"the statement checker failed: {exc}")
    return unchecked or Verdict("parsed")
