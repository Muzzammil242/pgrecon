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

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from pgrecon.convert.code import (
    _CALL_REASONS,
    _DBMS_OUTPUT_SAFE,
    _REFUSE_FEATURES,
    _SAFE_CALLS,
)
from pgrecon.convert.plsql_rewrite import rewrite_unit
from pgrecon.convert.residue import Residue
from pgrecon.flatten.rewrite import (
    Member,
    PackageParts,
    dissect,
    member_shadowed,
    rewrite_span,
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


def _state_functions(parts: PackageParts) -> list[str]:
    pkg = parts.name.lower()
    out: list[str] = []
    for var in parts.state.values():
        if var.pg_type is None:
            continue
        v = var.name.lower()
        guc = f"{pkg}.{v}"
        out.append(
            f"CREATE OR REPLACE FUNCTION {pkg}.get_{v}() RETURNS {var.pg_type}\n"
            f"LANGUAGE plpgsql AS $$\n"
            f"BEGIN\n"
            f"  IF current_setting('{pkg}.initialized', true) IS NULL THEN\n"
            f"    CALL {pkg}.init();\n"
            f"  END IF;\n"
            f"  RETURN NULLIF(current_setting('{guc}', true), '');\n"
            f"END $$;\n"
        )
        out.append(
            f"CREATE OR REPLACE PROCEDURE {pkg}.set_{v}(p_value {var.pg_type})\n"
            f"LANGUAGE plpgsql AS $$\n"
            f"BEGIN\n"
            f"  IF current_setting('{pkg}.initialized', true) IS NULL THEN\n"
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
    pkg = parts.name.lower()
    lines = [f"PROCEDURE {pkg}.init IS"]
    for var in parts.state.values():
        if var.pg_type is None:
            continue
        default = f" := {var.default}" if var.default is not None else ""
        lines.append(f"  {var.name.lower()} {var.type_text}{default};")
    lines.append("BEGIN")
    if parts.init_span is not None:
        start, stop = parts.init_span
        lines.append(parts.text[start : stop + 1].rstrip())
    else:
        lines.append("  NULL;")
    for var in parts.state.values():
        if var.pg_type is None:
            continue
        v = var.name.lower()
        lines.append(f"  {pkg}.set_{v}({v});")
    lines.append("END init;")
    return "\n".join(lines)


def _flatten_init(
    parts: PackageParts,
    sequences: set[str],
    relations: set[str],
    procedures: frozenset[str],
) -> tuple[str | None, list[str]]:
    """The generated init procedure, or the reasons it refused."""
    from pgrecon.plsql import parse_source

    synthesized = _synthesize_init(parts)
    parse = parse_source(synthesized)
    if parse.tree is None or parse.errors:
        return None, ["the initialization block did not re-parse; flatten by hand"]
    synth_full = "CREATE OR REPLACE " + synthesized
    synth_parts = PackageParts(
        parts.name,
        synth_full,
        parts.state,
        parts.members,
        None,
        parts.unflattenable,
    )
    # State names are shadowed by the synthesized locals, so only
    # member calls get qualified here; the block itself runs verbatim.
    text, _, span_reasons = rewrite_span(
        synth_parts,
        parse.tree,
        parse.tokens,
        (len("CREATE OR REPLACE "), len(synth_full) - 1),
        set(parts.state),
    )
    if span_reasons:
        return None, [f"initialization: {r}" for r in span_reasons]
    result = rewrite_unit(text, "PROCEDURE", sequences, relations, procedures)
    if result.sql is None:
        return None, list(result.reasons)
    pkg = parts.name.lower()
    flag = f"BEGIN\n  PERFORM set_config('{pkg}.initialized', 'true', false);"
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

    rows = conn.execute(
        "SELECT owner, name FROM objects WHERE type = 'PACKAGE' ORDER BY owner, name"
    ).fetchall()
    for row in rows:
        owner, name = row["owner"], row["name"]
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

    accepted: dict[str, tuple[Member, str, set[str]]] = {}
    refused: set[str] = set()
    notes: list[tuple[str, str]] = []
    signatures: dict[tuple[str, tuple[str | None, ...]], str] = {}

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
                sig = (member.name, member.signature)
                if sig in signatures:
                    reasons.append(
                        "overload collapses to the same PostgreSQL signature"
                        f" as {signatures[sig]}"
                    )
                else:
                    signatures[sig] = member.name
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
                    accepted[member.name] = (member, result.sql, called)
                    continue
        refused.add(member.name)
        residue.append(
            Residue(
                owner, f"{name}.{member.name}", member.kind.lower(), "; ".join(reasons)
            )
        )

    changed = True
    while changed:
        changed = False
        for accepted_name in list(accepted):
            member, _, called = accepted[accepted_name]
            missing = sorted(called & refused)
            if missing:
                accepted.pop(accepted_name)
                refused.add(accepted_name)
                residue.append(
                    Residue(
                        owner,
                        f"{name}.{accepted_name}",
                        member.kind.lower(),
                        f"calls {missing[0]}, which was not flattened",
                    )
                )
                changed = True

    state_vars = [v for v in parts.state.values() if v.pg_type is not None]
    needs_init = bool(state_vars) or parts.init_span is not None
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
                parts, sequences, relations, qualified_procedures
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
    pkg = name.lower()
    out.append(f"-- package {pkg}")
    out.append(f"CREATE SCHEMA IF NOT EXISTS {pkg};")
    out.append("")
    for chunk in _state_functions(parts):
        out.append(chunk)
    if init_sql is not None:
        out.append(init_sql)
        out.append("")
    for member in parts.members:
        if member.name in accepted:
            out.append(accepted[member.name][1])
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
        if member.name in accepted and not member.in_spec:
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
