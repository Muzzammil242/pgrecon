"""Tree and token work for one package: dissect the spec and body,
collect state, and rewrite member text to its flattened form.

Everything here operates on exact character spans from the same ANTLR
parse the assessment ran. State references become calls to generated,
schema-qualified getters and setters - which are themselves valid
PL/SQL call syntax, so the rewritten member text stays parseable and
flows through the mechanical rewriter unchanged.
"""

import re
from dataclasses import dataclass, field, replace
from typing import Any

from pgrecon.convert.identifiers import ident, pg_truncate
from pgrecon.convert.plsql_rewrite import _apply
from pgrecon.convert.typemap import map_code_type
from pgrecon.plsql import parse_source
from pgrecon.plsql._generated.PlSqlLexer import PlSqlLexer as L


@dataclass(frozen=True)
class StateVar:
    name: str
    type_text: str
    pg_type: str | None
    reason: str | None
    default: str | None
    constant: bool
    line: int


@dataclass(frozen=True)
class Member:
    name: str
    kind: str
    start: int
    stop: int
    line_start: int
    line_end: int
    signature: tuple[str | None, ...]
    in_spec: bool


@dataclass
class PackageParts:
    name: str
    text: str
    state: dict[str, StateVar] = field(default_factory=dict)
    members: list[Member] = field(default_factory=list)
    init_span: tuple[int, int] | None = None
    unflattenable: dict[str, str] = field(default_factory=dict)
    refusals: list[str] = field(default_factory=list)
    tree: Any = None
    tokens: Any = None

    @property
    def schema(self) -> str:
        """The package's schema as a script writes it."""
        return ident(self.name)


def stored(name: str) -> str:
    """The name PostgreSQL stores: folded, and cut at its length limit."""
    return pg_truncate(name.lower())


def getter(var: str) -> str:
    return f"get_{var.lower()}"


def setter(var: str) -> str:
    return f"set_{var.lower()}"


INIT = "init"
# The session setting that says a package has been initialized.
INITIALIZED = "initialized"


def setting(package: str, var: str) -> str:
    """The session setting that holds a package variable.

    PostgreSQL takes only plain words as setting names, so any other
    character is written as its code.
    """
    return ".".join(
        re.sub(r"[^a-z0-9_]", lambda m: f"${ord(m.group()):x}", name.lower())
        for name in (package, var)
    )


def _kind(node: Any) -> str:
    return type(node).__name__.replace("Context", "")


def _walk(node: Any, names: set[str], stop: set[str]) -> list[Any]:
    """Descendant contexts by class name, not crossing stop classes."""
    found: list[Any] = []
    for i in range(node.getChildCount()):
        child = node.getChild(i)
        if not hasattr(child, "getChildCount"):
            continue
        kind = _kind(child)
        if kind in names:
            found.append(child)
        if kind in stop:
            continue
        found.extend(_walk(child, names, stop))
    return found


def _span_text(text: str, ctx: Any) -> str:
    return text[ctx.start.start : ctx.stop.stop + 1]


def _norm(name: str) -> str:
    return name.strip().strip('"').upper()


_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_$#]*\Z")


def _identifier_token(tok: Any) -> bool:
    """Whether a token can name a variable or member.

    The lexer hands hundreds of soft keywords their own token types,
    and Oracle happily uses those words as identifiers - a state
    variable named settings arrives as a SETTINGS token, not a
    REGULAR_ID. Every use of this test is gated on membership in the
    package's own name tables, so admitting word-shaped keyword
    tokens cannot misread real syntax.
    """
    if tok.type in (L.REGULAR_ID, L.DELIMITED_ID):
        return True
    return bool(_WORD.match(tok.text or ""))


def _line_of(text: str, position: int) -> int:
    return text.count("\n", 0, position) + 1


def _state_from_declaration(text: str, ctx: Any) -> StateVar | None:
    identifier = ctx.identifier()
    if identifier is None:
        return None
    name = _norm(identifier.getText())
    constant = any(
        getattr(c, "symbol", None) is not None and c.symbol.type == L.CONSTANT
        for c in getattr(ctx, "children", None) or []
    )
    type_spec = ctx.type_spec()
    line = _line_of(text, ctx.start.start)
    if type_spec is None:
        return StateVar(name, "", None, "declaration has no type", None, constant, line)
    if type_spec.PERCENT_TYPE() is not None:
        type_name = type_spec.type_name()
        anchor = _span_text(text, type_name).lower() if type_name else ""
        pg_type: str | None = f"{anchor}%TYPE"
        reason = None
    elif type_spec.datatype() is not None:
        mapped = map_code_type(_span_text(text, type_spec.datatype()))
        pg_type = mapped.pg_type
        reason = mapped.note if mapped.pg_type is None else None
    else:
        pg_type = None
        reason = f"type {type_spec.getText()} has no mechanical mapping"
    default = None
    default_part = ctx.default_value_part()
    if default_part is not None:
        expressions = _walk(default_part, {"Expression"}, set())
        if expressions:
            default = _span_text(text, expressions[0]).strip()
        else:
            default = _span_text(text, default_part).lstrip(":= \t").strip()
    return StateVar(
        name, _span_text(text, type_spec), pg_type, reason, default, constant, line
    )


def type_key(pg_type: str | None) -> str | None:
    """What of a type PostgreSQL tells overloads apart by.

    Lengths, precisions, and interval fields are not kept for a
    parameter: f(timestamp(0)) and f(timestamp) are one function.
    """
    if pg_type is None:
        return None
    base = " ".join(re.sub(r"\([^)]*\)", "", pg_type).split())
    return "interval" if base.startswith("interval") else base


def _member_signature(text: str, ctx: Any) -> tuple[str | None, ...]:
    """The input parameters' types, which PostgreSQL knows a routine by.

    An anchored type stays as written, T.C%TYPE; None is a type with
    no mapping. OUT parameters are not part of the identity.
    """
    types: list[str | None] = []
    for parameter in _walk(ctx, {"Parameter"}, {"Seq_of_declare_specs", "Body"}):
        modes = {
            c.symbol.type
            for c in parameter.children or []
            if getattr(c, "symbol", None) is not None
        }
        if L.OUT in modes and L.IN not in modes:
            continue
        spec = parameter.type_spec()
        if spec is None:
            types.append(None)
        elif spec.datatype() is None:
            types.append("".join(_span_text(text, spec).upper().split()))
        else:
            mapped = map_code_type(_span_text(text, spec.datatype()))
            types.append(type_key(mapped.pg_type))
    return tuple(types)


def _refuse_clashing_state(parts: PackageParts) -> None:
    """Take the mapping from a variable whose generated names are taken."""
    owners: dict[str, str] = {}
    for var in list(parts.state.values()):
        if var.pg_type is None:
            continue
        if var.name.lower() == INITIALIZED:
            reason = "the generated code marks an initialized package by this name"
        else:
            names = {stored(getter(var.name)), stored(setter(var.name))}
            other = next((owners[n] for n in names if n in owners), None)
            if other is None:
                owners.update(dict.fromkeys(names, var.name))
                continue
            reason = f"PostgreSQL's 63-byte limit makes its getter that of {other}"
        parts.state[var.name] = replace(var, pg_type=None, reason=reason)


_UNFLATTENABLE_KINDS = {
    "Type_declaration": "declares a package-level type",
    "Subtype_declaration": "declares a package-level subtype",
    "Cursor_declaration": "declares a package-level cursor",
    "Exception_declaration": "declares a package-level exception",
    "Pragma_declaration": "carries a package-level pragma",
}


def dissect(spec_text: str | None, body_text: str, package: str) -> PackageParts:
    """Spec and body into state, members, init block, and refusals."""
    full = "CREATE OR REPLACE " + body_text.rstrip()
    parts = PackageParts(package, full)
    spec_members: set[tuple[str, tuple[str | None, ...]]] = set()

    if spec_text is not None:
        spec_full = "CREATE OR REPLACE " + spec_text.rstrip()
        spec_parse = parse_source(spec_text.rstrip())
        if spec_parse.tree is None or spec_parse.errors:
            parts.refusals.append("package spec did not parse cleanly")
            return parts
        for obj in _walk(spec_parse.tree, {"Package_obj_spec"}, set()):
            for i in range(obj.getChildCount()):
                child = obj.getChild(i)
                if not hasattr(child, "getChildCount"):
                    continue
                kind = _kind(child)
                if kind == "Variable_declaration":
                    var = _state_from_declaration(spec_full, child)
                    if var is not None:
                        parts.state[var.name] = var
                elif kind in ("Function_spec", "Procedure_spec"):
                    identifiers = _walk(child, {"Identifier"}, set())
                    if identifiers:
                        name = _norm(identifiers[0].getText())
                        spec_members.add((name, _member_signature(spec_full, child)))
                elif kind in _UNFLATTENABLE_KINDS:
                    label = _first_declared_name(child) or kind
                    parts.unflattenable[label] = _UNFLATTENABLE_KINDS[kind]

    parse = parse_source(body_text.rstrip())
    if parse.tree is None or parse.errors:
        parts.refusals.append("package body did not parse cleanly")
        return parts
    bodies = _walk(parse.tree, {"Create_package_body"}, set())
    if not bodies:
        parts.refusals.append("no package body found in the stored source")
        return parts
    body = bodies[0]
    for obj in _walk(body, {"Package_obj_body"}, set()):
        for i in range(obj.getChildCount()):
            child = obj.getChild(i)
            if not hasattr(child, "getChildCount"):
                continue
            kind = _kind(child)
            if kind == "Variable_declaration":
                var = _state_from_declaration(full, child)
                if var is not None and var.name not in parts.state:
                    parts.state[var.name] = var
            elif kind in ("Function_body", "Procedure_body"):
                identifier = child.identifier()
                if identifier is None:
                    continue
                name = _norm(identifier.getText())
                signature = _member_signature(full, child)
                parts.members.append(
                    Member(
                        name,
                        "FUNCTION" if kind == "Function_body" else "PROCEDURE",
                        child.start.start,
                        child.stop.stop,
                        _line_of(full, child.start.start),
                        _line_of(full, child.stop.stop),
                        signature,
                        (name, signature) in spec_members,
                    )
                )
            elif kind in ("Function_spec", "Procedure_spec"):
                continue  # forward declarations; the body follows
            elif kind in _UNFLATTENABLE_KINDS:
                label = _first_declared_name(child) or kind
                parts.unflattenable[label] = _UNFLATTENABLE_KINDS[kind]
    inits = [
        c
        for c in _walk(body, {"Seq_of_statements"}, {"Function_body", "Procedure_body"})
    ]
    if inits:
        parts.init_span = (inits[0].start.start, inits[0].stop.stop)
    parts.tree = body
    parts.tokens = parse.tokens
    _refuse_clashing_state(parts)
    for var in parts.state.values():
        if var.pg_type is None:
            parts.unflattenable[var.name] = (
                var.reason or "state variable type has no mapping"
            )
    return parts


def _first_declared_name(ctx: Any) -> str | None:
    identifiers = _walk(ctx, {"Identifier"}, set())
    return _norm(identifiers[0].getText()) if identifiers else None


def _shadowed(ctx: Any) -> set[str]:
    names: set[str] = set()
    for found in _walk(
        ctx,
        {"Parameter", "Variable_declaration", "Cursor_declaration"},
        {"Function_body", "Procedure_body"},
    ):
        if _kind(found) == "Parameter":
            pname = found.parameter_name()
            if pname is not None:
                names.add(_norm(pname.getText()))
        else:
            identifier = found.identifier()
            if identifier is not None:
                names.add(_norm(identifier.getText()))
    return names


def rewrite_span(
    parts: PackageParts,
    tree: Any,
    tokens: Any,
    span: tuple[int, int],
    extra_shadowed: set[str],
    init: bool = False,
) -> tuple[str, set[str], list[str]]:
    """One member's (or the init block's) text with state references
    turned into getter/setter calls and member calls schema-qualified.

    Returns the rewritten text, the member names it calls, and the
    refusal reasons it discovered.
    """
    pkg = parts.schema
    start, stop = span
    state = parts.state
    members = {m.name for m in parts.members}
    functions = {m.name for m in parts.members if m.kind == "FUNCTION"}
    shadowed = extra_shadowed
    edits: list[tuple[int, int, str]] = []
    calls: set[str] = set()
    reasons: list[str] = []

    stream = [t for t in tokens.tokens if t.channel == 0]

    # INTO targets write without an assignment. A state variable there
    # gets a scratch local: the statement fills the scratch, and a
    # setter call right after it carries the value into state - after
    # a FETCH only when a row arrived, matching Oracle's untouched
    # variable on an exhausted cursor. The scratch declarations are
    # inserted at the member's IS.
    into_spans = [
        (c.start.start, c.stop.stop, c.parentCtx)
        for c in _walk(tree, {"Into_clause"}, set())
        if start <= c.start.start and c.stop.stop <= stop
    ]
    for fetch in _walk(tree, {"Fetch_statement"}, set()):
        if not (start <= fetch.start.start and fetch.stop.stop <= stop):
            continue
        into = next(
            (
                t
                for t in stream
                if t.type == L.INTO and fetch.start.start <= t.start <= fetch.stop.stop
            ),
            None,
        )
        if into is not None:
            into_spans.append((into.start, fetch.stop.stop, fetch))

    scratch_declares: list[str] = []
    for into_start, into_stop, holder in into_spans:
        state_targets = [
            t
            for t in stream
            if into_start <= t.start <= into_stop
            and _identifier_token(t)
            and _norm(t.text or "") in state
            and _norm(t.text or "") not in shadowed
        ]
        if not state_targets:
            continue
        statement_stop = holder.stop.stop
        semicolon = next(
            (t for t in stream if t.type == L.SEMICOLON and t.start > statement_stop),
            None,
        )
        if semicolon is None:
            reasons.append(
                "a state variable is a SELECT INTO target with no"
                " statement end; flatten this member by hand"
            )
            continue
        is_fetch = _kind(holder) == "Fetch_statement"
        flushes: list[str] = []
        for target in state_targets:
            name = _norm(target.text or "")
            var = state[name]
            if var.pg_type is None:
                reasons.append(
                    f"state variable {name} has no mapped type; flatten"
                    " this member by hand"
                )
                continue
            scratch = ident(f"{name}_PGR")
            declaration = f"{scratch} {var.type_text};"
            if declaration not in scratch_declares:
                scratch_declares.append(declaration)
            edits.append((target.start, target.stop, scratch))
            call = f"{pkg}.{ident(setter(name))}({scratch});"
            if is_fetch:
                call = f"IF FOUND THEN {call} END IF;"
            flushes.append(call)
        if flushes:
            edits.append((semicolon.start, semicolon.stop, "; " + " ".join(flushes)))

    if scratch_declares:
        header_is = next(
            (t for t in stream if t.type in (L.IS, L.AS) and start <= t.start <= stop),
            None,
        )
        if header_is is None:
            reasons.append(
                "no IS marker found for scratch declarations; flatten"
                " this member by hand"
            )
        else:
            joined = "\n    ".join(scratch_declares)
            edits.append(
                (header_is.start, header_is.stop, f"{header_is.text}\n    {joined}")
            )
    assign_spans: list[tuple[int, int, int]] = []
    for statement in _walk(tree, {"Assignment_statement"}, set()):
        if not (start <= statement.start.start and statement.stop.stop <= stop):
            continue
        target = statement.general_element()
        if isinstance(target, list):
            target = target[0] if target else None
        if target is None:
            continue
        target_parts = [p for p in _norm(target.getText()).split(".") if p]
        if len(target_parts) == 2 and target_parts[0] == parts.name:
            target_parts = target_parts[1:]
        if len(target_parts) != 1:
            continue
        name = target_parts[0]
        if name not in state or name in shadowed:
            continue
        if state[name].pg_type is None:
            reasons.append(
                f"state variable {name} has no mapped type; flatten this member by hand"
            )
            continue
        assign = next(
            (
                t
                for t in stream
                if t.type == L.ASSIGN_OP
                and statement.start.start <= t.start <= statement.stop.stop
            ),
            None,
        )
        semicolon = next(
            (
                t
                for t in stream
                if t.type == L.SEMICOLON and t.start > statement.stop.stop
            ),
            None,
        )
        if assign is None or semicolon is None:
            continue
        after = next((t for t in stream if t.start > assign.stop), None)
        head_end = after.start - 1 if after is not None else assign.stop
        call = f"{pkg}.{ident(setter(name))}("
        edits.append((statement.start.start, head_end, call))
        edits.append((semicolon.start, semicolon.stop, ");"))
        assign_spans.append((statement.start.start, head_end, 0))

    for i, tok in enumerate(stream):
        if not (start <= tok.start <= stop):
            continue
        if not _identifier_token(tok):
            continue
        if any(s <= tok.start <= e for s, e, _ in assign_spans):
            continue
        name = _norm(tok.text or "")
        prev = stream[i - 1] if i > 0 else None
        nxt = stream[i + 1] if i + 1 < len(stream) else None
        before = stream[i - 2] if i > 1 else None
        edit_start = tok.start
        if prev is not None and prev.type == L.PERIOD:
            if (
                before is not None
                and _norm(before.text or "") == parts.name
                and before.start >= start
            ):
                edit_start = before.start
            else:
                continue
        if name in parts.unflattenable:
            reasons.append(
                f"uses package-level {name}, which does not flatten mechanically"
            )
            continue
        if name in shadowed:
            if init and name in state and tok.type != L.DELIMITED_ID:
                # The init block reads the synthesized local, which is
                # declared in quotes when its name needs them.
                spelled = ident(name)
                if spelled != name.lower():
                    edits.append((tok.start, tok.stop, spelled))
            continue
        if name in state:
            if any(s <= tok.start <= e for s, e, _ in into_spans):
                # The scratch machinery above already rewrote it.
                continue
            edits.append((edit_start, tok.stop, f"{pkg}.{ident(getter(name))}()"))
        elif name in members:
            if prev is not None and prev.type == L.END:
                # The END label names the member without calling it;
                # the mechanical rewriter blanks it.
                continue
            spelled = f"{pkg}.{ident(name)}"
            if prev is not None and prev.type in (L.FUNCTION, L.PROCEDURE):
                # The declaration site: qualify the name so creation
                # lands in the package schema; the mechanical rewriter
                # supplies empty parentheses where they belong.
                edits.append((edit_start, tok.stop, spelled))
                continue
            calls.add(name)
            if nxt is not None and nxt.type == L.LEFT_PAREN:
                edits.append((edit_start, tok.stop, spelled))
            elif name in functions:
                edits.append((edit_start, tok.stop, f"{spelled}()"))
            else:
                edits.append((edit_start, tok.stop, spelled))

    text = parts.text[start : stop + 1]
    shifted = [(s - start, e - start, r) for s, e, r in edits]
    applied = _apply(text, shifted)
    if applied is None:
        return text, calls, ["state rewrites collided; flatten this member by hand"]
    return applied, calls, list(dict.fromkeys(reasons))


def member_shadowed(parts: PackageParts, member: Member) -> set[str]:
    for ctx in _walk(parts.tree, {"Function_body", "Procedure_body"}, set()):
        if ctx.start.start == member.start:
            return _shadowed(ctx)
    return set()
