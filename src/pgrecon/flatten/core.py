"""Per-package orchestration: gates, member conversion through the
mechanical rewriter, typed state emission, and guaranteed
initialization - with a named residue line for everything refused.

pgrecon convert refuses packages whole; this command takes them
apart. Schema-per-package keeps every call site's
syntax valid, generated getters and setters carry the state with the
declared types, and the lazy guard makes initialization impossible to
forget. A member that cannot be proven flattens to residue, never to
wrong SQL.
"""

import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from pgrecon.convert.code import (
    _CALL_REASONS,
    _DBMS_OUTPUT_SAFE,
    _REFUSE_FEATURES,
    _SAFE_CALLS,
)
from pgrecon.convert.identifiers import ident
from pgrecon.convert.plsql_rewrite import rewrite_unit
from pgrecon.convert.residue import Residue
from pgrecon.convert.typemap import map_type
from pgrecon.flatten.rewrite import (
    INIT,
    INITIALIZED,
    Member,
    PackageParts,
    dissect,
    getter,
    member_shadowed,
    rewrite_span,
    setter,
    setting,
    stored,
    type_key,
)


@dataclass(frozen=True)
class Flattening:
    sql: str
    residue: tuple[Residue, ...]
    packages: int
    members: int
    state_vars: int


def flatten_packages(db: Path) -> Flattening:
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        return _flatten(conn)
    finally:
        conn.close()


def _unit_text(conn: sqlite3.Connection, owner: str, name: str, otype: str) -> str:
    lines = []
    for r in conn.execute(
        "SELECT text FROM source WHERE owner = ? AND name = ? AND type = ?"
        " ORDER BY line",
        (owner, name, otype),
    ):
        line = r["text"] or "\n"
        if not line.endswith("\n"):
            line += "\n"
        lines.append(line)
    return "".join(lines)


def _unit_row(
    conn: sqlite3.Connection, owner: str, name: str, otype: str
) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT parse_mode, error_count, first_error FROM plsql_units"
        " WHERE owner = ? AND name = ? AND type = ?",
        (owner, name, otype),
    ).fetchone()
    return row


def _rows_in_lines(rows: list[sqlite3.Row], first: int, last: int) -> list[sqlite3.Row]:
    return [r for r in rows if first <= r["line"] <= last]


def _gate(
    features: list[sqlite3.Row],
    calls: list[sqlite3.Row],
    kind: str,
    package: str,
    member_names: set[str],
    callables: set[str],
    packages: set[str],
    owners: set[str],
) -> tuple[list[str], list[str]]:
    """Refusal reasons and notes for one member's line range."""
    reasons: list[str] = []
    notes: list[str] = []
    for r in features:
        feature = r["feature"]
        if feature in _REFUSE_FEATURES:
            reasons.append(f"{_REFUSE_FEATURES[feature]} (line {r['line']})")
        elif feature == "collection_type":
            detail = r["detail"] or "collection"
            reasons.append(
                f"declares a {detail}; redesign with arrays or a"
                f" temporary table (line {r['line']})"
            )
        elif feature in ("commit", "rollback"):
            if kind == "FUNCTION":
                reasons.append(
                    "transaction control inside a function is impossible;"
                    f" move {feature.upper()} to the caller (line {r['line']})"
                )
            else:
                notes.append(
                    "transaction control requires a top-level CALL on"
                    " PostgreSQL; invocations inside an open transaction"
                    " will fail"
                )
    seen: set[str] = set()
    for r in calls:
        callee = (r["callee"] or "").upper()
        if not callee or callee in seen:
            continue
        seen.add(callee)
        parts = [p for p in callee.split(".") if p]
        if len(parts) > 1 and parts[0] in owners:
            parts = parts[1:]
        if len(parts) > 1 and parts[0] == package:
            parts = parts[1:]
        head = parts[0]
        if len(parts) == 1:
            if head in _SAFE_CALLS or head in member_names or head in callables:
                continue
            if head in packages:
                reasons.append(
                    f"calls into package {head}; flatten it in the same"
                    f" engagement and revisit (line {r['line']})"
                )
            elif head in _CALL_REASONS:
                reasons.append(f"{_CALL_REASONS[head]} (line {r['line']})")
            else:
                reasons.append(
                    f"calls {head}, which the converter cannot prove"
                    f" equivalent (line {r['line']})"
                )
        elif head == "DBMS_OUTPUT" and parts[1] in _DBMS_OUTPUT_SAFE:
            continue
        elif head in packages:
            reasons.append(
                f"calls into package {head}; flatten it in the same"
                f" engagement and revisit (line {r['line']})"
            )
        else:
            reasons.append(
                f"calls {callee}; map it to a PostgreSQL equivalent"
                f" by hand (line {r['line']})"
            )
    return reasons, notes


def _generated(parts: PackageParts, needs_init: bool) -> dict[str, str]:
    """The names flatten adds to the schema, and what each is."""
    names: dict[str, str] = {}
    for var in parts.state.values():
        if var.pg_type is not None:
            names[stored(getter(var.name))] = f"getter of package variable {var.name}"
            names[stored(setter(var.name))] = f"setter of package variable {var.name}"
    if needs_init:
        names[INIT] = "initialization procedure"
    return names


def _column_key(conn: sqlite3.Connection, anchor: str) -> str | None:
    """The type of T.C%TYPE as type_key() has it, or None if not known."""
    path = anchor.removesuffix("%TYPE").replace('"', "").split(".")
    if len(path) < 2:
        return None
    rows = conn.execute(
        "SELECT data_type, data_length, data_precision, data_scale, char_length"
        " FROM columns WHERE upper(table_name) = ? AND upper(column_name) = ?",
        (path[-2], path[-1]),
    )
    keys = {type_key(map_type(*tuple(r)).pg_type) for r in rows}
    return keys.pop() if len(keys) == 1 else None


def _identity(conn: sqlite3.Connection, member: Member) -> tuple[str | None, ...]:
    """The signature with column types looked up; None is not known."""
    return tuple(
        _column_key(conn, t) if t is not None and t.endswith("%TYPE") else t
        for t in member.signature
    )


def _overload_clash(
    signature: tuple[str | None, ...],
    earlier: list[tuple[str, tuple[str | None, ...]]],
) -> str | None:
    """Why PostgreSQL would take a member for an earlier one, if so."""
    for name, other in earlier:
        if len(other) != len(signature):
            continue
        pairs = list(zip(signature, other, strict=True))
        if all(a == b for a, b in pairs):
            return f"overload collapses to the same PostgreSQL signature as {name}"
        if all(a is None or b is None or a == b for a, b in pairs):
            return (
                "a parameter type is not known, and the overload may collapse"
                f" to the same PostgreSQL signature as {name}"
            )
    return None


def _state_functions(parts: PackageParts) -> list[str]:
    pkg = parts.schema
    flag = setting(parts.name, INITIALIZED)
    out: list[str] = []
    for var in parts.state.values():
        if var.pg_type is None:
            continue
        guc = setting(parts.name, var.name)
        get, put = ident(getter(var.name)), ident(setter(var.name))
        out.append(
            f"CREATE OR REPLACE FUNCTION {pkg}.{get}() RETURNS {var.pg_type}\n"
            f"LANGUAGE plpgsql AS $$\n"
            f"BEGIN\n"
            f"  IF current_setting('{flag}', true) IS NULL THEN\n"
            f"    CALL {pkg}.init();\n"
            f"  END IF;\n"
            f"  RETURN NULLIF(current_setting('{guc}', true), '');\n"
            f"END $$;\n"
        )
        out.append(
            f"CREATE OR REPLACE PROCEDURE {pkg}.{put}(p_value {var.pg_type})\n"
            f"LANGUAGE plpgsql AS $$\n"
            f"BEGIN\n"
            f"  IF current_setting('{flag}', true) IS NULL THEN\n"
            f"    CALL {pkg}.init();\n"
            f"  END IF;\n"
            f"  PERFORM set_config('{guc}', COALESCE(p_value::text, ''), false);\n"
            f"END $$;\n"
        )
    return out


def _synthesize_init(parts: PackageParts) -> str:
    """The init procedure: local shadows, the original block, a flush.

    Every state variable becomes a local of the same name, declared
    with its Oracle type and default, so the initialization block runs
    verbatim against them - assignments, SELECT INTO, whatever shape
    it took. The flush then writes each local through its setter. In a
    fresh session the locals are the state at that moment, so the
    semantics are exact.
    """
    pkg = parts.schema
    lines = [f"PROCEDURE {pkg}.init IS"]
    for var in parts.state.values():
        if var.pg_type is None:
            continue
        default = f" := {var.default}" if var.default is not None else ""
        lines.append(f"  {ident(var.name)} {var.type_text}{default};")
    lines.append("BEGIN")
    if parts.init_span is not None:
        start, stop = parts.init_span
        lines.append(parts.text[start : stop + 1].rstrip())
    else:
        lines.append("  NULL;")
    for var in parts.state.values():
        if var.pg_type is None:
            continue
        lines.append(f"  {pkg}.{ident(setter(var.name))}({ident(var.name)});")
    lines.append("END init;")
    return "\n".join(lines)


def _flatten_init(
    parts: PackageParts,
    sequences: set[str],
    relations: set[str],
    procedures: frozenset[str],
    refused: set[str],
) -> tuple[str | None, list[str]]:
    """The generated init procedure, or the reasons it refused."""
    from pgrecon.plsql import parse_source

    # A member that has a generated name is refused, and the init built
    # here calls the generated routine; only the package's own text can
    # mean the member.
    generated = _generated(parts, needs_init=True)
    own = [v.default or "" for v in parts.state.values()]
    if parts.init_span is not None:
        start, stop = parts.init_span
        own.append(parts.text[start : stop + 1])
    meant = {
        name
        for name in refused
        if stored(name) in generated
        and re.search(rf"\b{re.escape(name)}\b", "\n".join(own), re.IGNORECASE)
    }
    synthesized = _synthesize_init(parts)
    parse = parse_source(synthesized)
    if parse.tree is None or parse.errors:
        return None, ["the initialization block did not re-parse; flatten by hand"]
    synth_full = "CREATE OR REPLACE " + synthesized
    synth_parts = PackageParts(
        parts.name,
        synth_full,
        parts.state,
        [m for m in parts.members if stored(m.name) not in generated],
        None,
        parts.unflattenable,
    )
    # State names are shadowed by the synthesized locals, so only
    # member calls get qualified here; the block itself runs verbatim.
    text, called, span_reasons = rewrite_span(
        synth_parts,
        parse.tree,
        parse.tokens,
        (len("CREATE OR REPLACE "), len(synth_full) - 1),
        set(parts.state),
        init=True,
    )
    span_reasons += [
        f"calls {name}, which was not flattened"
        for name in sorted(called & refused | meant)
    ]
    if span_reasons:
        return None, [f"initialization: {r}" for r in span_reasons]
    result = rewrite_unit(text, "PROCEDURE", sequences, relations, procedures)
    if result.sql is None:
        return None, list(result.reasons)
    name = setting(parts.name, INITIALIZED)
    flag = f"BEGIN\n  PERFORM set_config('{name}', 'true', false);"
    return result.sql.replace("BEGIN", flag, 1), []


def _flatten(conn: sqlite3.Connection) -> Flattening:
    owners = {
        (r["owner"] or "").upper()
        for r in conn.execute("SELECT DISTINCT owner FROM objects")
    }
    sequences = {
        (r["sequence_name"] or "").upper()
        for r in conn.execute("SELECT sequence_name FROM sequences")
    }
    relations = {
        (r["table_name"] or "").upper()
        for r in conn.execute("SELECT table_name FROM tables")
    }
    relations |= {
        (r["name"] or "").upper()
        for r in conn.execute("SELECT name FROM objects WHERE type = 'VIEW'")
    }
    relations |= {
        (r["synonym_name"] or "").upper()
        for r in conn.execute("SELECT synonym_name FROM synonyms")
    }
    callables = {
        (r["name"] or "").upper()
        for r in conn.execute(
            "SELECT name FROM objects WHERE type IN ('FUNCTION', 'PROCEDURE')"
        )
    }
    standalone_procedures = {
        (r["name"] or "").upper()
        for r in conn.execute("SELECT name FROM objects WHERE type = 'PROCEDURE'")
    }
    package_names = {
        (r["name"] or "").upper()
        for r in conn.execute("SELECT name FROM objects WHERE type = 'PACKAGE'")
    }

    out: list[str] = []
    residue: list[Residue] = []
    package_count = 0
    member_count = 0
    state_count = 0
    schemas: dict[str, str] = {}

    rows = conn.execute(
        "SELECT owner, name FROM objects WHERE type = 'PACKAGE' ORDER BY owner, name"
    ).fetchall()
    for row in rows:
        owner, name = row["owner"], row["name"]
        if stored(name).startswith("pg_"):
            residue.append(
                Residue(
                    owner,
                    name,
                    "package",
                    "PostgreSQL keeps schema names that begin with pg_ for"
                    " itself; rename the package",
                )
            )
            continue
        taken = schemas.get(stored(name))
        if taken is not None:
            residue.append(
                Residue(
                    owner,
                    name,
                    "package",
                    f"package {taken} already has the schema {stored(name)};"
                    " rename one of the two packages",
                )
            )
            continue
        emitted = _flatten_package(
            conn,
            owner,
            name,
            owners,
            sequences,
            relations,
            callables,
            standalone_procedures,
            package_names,
            residue,
            out,
        )
        if emitted is not None:
            schemas[stored(name)] = f"{owner}.{name}"
            package_count += 1
            member_count += emitted[0]
            state_count += emitted[1]

    return Flattening(
        "\n".join(out), tuple(residue), package_count, member_count, state_count
    )


def _flatten_package(
    conn: sqlite3.Connection,
    owner: str,
    name: str,
    owners: set[str],
    sequences: set[str],
    relations: set[str],
    callables: set[str],
    standalone_procedures: set[str],
    package_names: set[str],
    residue: list[Residue],
    out: list[str],
) -> tuple[int, int] | None:
    body_row = _unit_row(conn, owner, name, "PACKAGE BODY")
    if body_row is None:
        residue.append(Residue(owner, name, "package", "no package body was extracted"))
        return None
    if body_row["parse_mode"] == "generated":
        return None
    if body_row["parse_mode"] == "wrapped":
        residue.append(
            Residue(
                owner, name, "package", "source is wrapped; obtain the original source"
            )
        )
        return None
    if body_row["error_count"]:
        residue.append(
            Residue(
                owner,
                name,
                "package",
                f"body did not parse cleanly ({body_row['first_error']});"
                " flatten it by hand",
            )
        )
        return None

    spec_row = _unit_row(conn, owner, name, "PACKAGE")
    spec_text = (
        _unit_text(conn, owner, name, "PACKAGE")
        if spec_row is not None
        and not spec_row["error_count"]
        and spec_row["parse_mode"] not in ("wrapped", "generated")
        else None
    )
    body_text = _unit_text(conn, owner, name, "PACKAGE BODY")
    parts = dissect(spec_text, body_text, name.upper())
    if parts.refusals:
        residue.append(Residue(owner, name, "package", "; ".join(parts.refusals)))
        return None

    features = conn.execute(
        "SELECT feature, line, detail FROM plsql_features"
        " WHERE owner = ? AND name = ? AND type = 'PACKAGE BODY' ORDER BY line",
        (owner, name),
    ).fetchall()
    calls = conn.execute(
        "SELECT callee, line FROM plsql_calls"
        " WHERE owner = ? AND name = ? AND type = 'PACKAGE BODY' ORDER BY line",
        (owner, name),
    ).fetchall()

    member_names = {m.name for m in parts.members}
    # The rewriter must CALL-prefix member procedures and the
    # generated setters alike; both arrive schema-qualified.
    qualified_procedures = frozenset(
        {f"{name.upper()}.{m.name}" for m in parts.members if m.kind == "PROCEDURE"}
        | {m.name for m in parts.members if m.kind == "PROCEDURE"}
        | {f"{name.upper()}.SET_{v.name}" for v in parts.state.values()}
        | standalone_procedures
    )
    other_packages = package_names - {name.upper()}

    state_vars = [v for v in parts.state.values() if v.pg_type is not None]
    needs_init = bool(state_vars) or parts.init_span is not None
    generated = _generated(parts, needs_init)

    # Overloads share a name, so what is emitted is kept by member. A
    # call names no overload: the names in refused decide about callers.
    accepted: dict[Member, tuple[str, set[str]]] = {}
    refused: set[str] = set()
    notes: list[tuple[str, str]] = []
    signatures: dict[str, list[tuple[str, tuple[str | None, ...]]]] = {}
    overloaded = {
        n for n, times in Counter(m.name for m in parts.members).items() if times > 1
    }

    def refuse(member: Member, reasons: list[str]) -> None:
        refused.add(member.name)
        which = (
            f"the overload at line {member.line_start}: "
            if member.name in overloaded
            else ""
        )
        residue.append(
            Residue(
                owner,
                f"{name}.{member.name}",
                member.kind.lower(),
                which + "; ".join(reasons),
            )
        )

    for member in parts.members:
        reasons, member_notes = _gate(
            _rows_in_lines(features, member.line_start, member.line_end),
            _rows_in_lines(calls, member.line_start, member.line_end),
            member.kind,
            name.upper(),
            member_names,
            callables,
            other_packages,
            owners,
        )
        if stored(member.name) in generated:
            reasons.append(
                f"has the name of the generated {generated[stored(member.name)]};"
                " rename one of them"
            )
        if not reasons:
            shadowed = member_shadowed(parts, member)
            text, called, span_reasons = rewrite_span(
                parts,
                parts.tree,
                parts.tokens,
                (member.start, member.stop),
                shadowed,
            )
            reasons += span_reasons
            if not reasons:
                identity = _identity(conn, member)
                earlier = signatures.setdefault(stored(member.name), [])
                clash = _overload_clash(identity, earlier)
                if clash is not None:
                    reasons.append(clash)
                else:
                    which = f"{member.name} at line {member.line_start}"
                    earlier.append((which, identity))
            if not reasons:
                result = rewrite_unit(
                    text, member.kind, sequences, relations, qualified_procedures
                )
                reasons += list(result.reasons)
                for note in result.notes:
                    notes.append((member.name, note))
                for note in member_notes:
                    notes.append((member.name, note))
                if result.sql is not None and not reasons:
                    accepted[member] = (result.sql, called)
                    continue
        refuse(member, reasons)

    changed = True
    while changed:
        changed = False
        for member in list(accepted):
            missing = sorted(accepted[member][1] & refused)
            if missing:
                accepted.pop(member)
                refuse(member, [f"calls {missing[0]}, which was not flattened"])
                changed = True

    init_sql: str | None = None
    if needs_init:
        init_reasons: list[str] = []
        init_notes: list[str] = []
        if parts.init_span is not None:
            first = parts.text.count("\n", 0, parts.init_span[0]) + 1
            last = parts.text.count("\n", 0, parts.init_span[1]) + 1
            init_reasons, init_notes = _gate(
                _rows_in_lines(features, first, last),
                _rows_in_lines(calls, first, last),
                "PROCEDURE",
                name.upper(),
                member_names,
                callables,
                other_packages,
                owners,
            )
        if not init_reasons:
            init_sql, more = _flatten_init(
                parts, sequences, relations, qualified_procedures, refused
            )
            init_reasons += more
        for note in init_notes:
            notes.append(("init", note))
        if init_sql is None:
            residue.append(
                Residue(
                    owner,
                    name,
                    "package",
                    "state initialization did not flatten"
                    f" ({'; '.join(init_reasons) or 'unknown'});"
                    " the package was not emitted",
                )
            )
            return None

    if not accepted and not state_vars:
        return None

    # Everything is schema-qualified explicitly - the member names by
    # the rewrite pass, state and init by their templates - so no
    # search_path frame is needed and none leaks past this section.
    pkg = parts.schema
    out.append(f"-- package {pkg}")
    out.append(f"CREATE SCHEMA IF NOT EXISTS {pkg};")
    out.append("")
    for chunk in _state_functions(parts):
        out.append(chunk)
    if init_sql is not None:
        out.append(init_sql)
        out.append("")
    for member in parts.members:
        if member in accepted:
            out.append(accepted[member][0])
            out.append("")

    if state_vars:
        residue.append(
            Residue(
                owner,
                name,
                "note",
                "package state lives in session settings; unlike Oracle"
                " package variables, values assigned inside a transaction"
                " roll back with it - review code that relies on state"
                " surviving a rollback",
            )
        )
    if parts.init_span is not None:
        residue.append(
            Residue(
                owner,
                name,
                "note",
                "initialization runs on first state access in each"
                " session, not on first member call; review the block"
                " for side effects beyond state",
            )
        )
    for member in parts.members:
        if member in accepted and not member.in_spec:
            residue.append(
                Residue(
                    owner,
                    f"{name}.{member.name}",
                    "note",
                    "package-private member becomes an ordinary schema"
                    " function; restrict with GRANT if needed",
                )
            )
    for member_name, note in dict.fromkeys(notes):
        residue.append(Residue(owner, f"{name}.{member_name}", "note", note))

    return len(accepted), len(state_vars)
