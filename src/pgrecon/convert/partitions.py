"""Partitioning facts and child partition emission."""

import re
import sqlite3
from dataclasses import dataclass

from pgrecon.convert.identifiers import _quoted, ident
from pgrecon.convert.namespace import NameRegistry
from pgrecon.convert.residue import Residue


@dataclass(frozen=True)
class _PartMeta:
    clause: str
    ptype: str
    subtype: str
    interval: str | None
    subkeys: str


_BOUND_DATE = re.compile(
    r"TO_(?:DATE|TIMESTAMP)\(\s*'([^']*)'\s*,\s*'[^']*'(?:\s*,\s*'[^']*')?\s*\)",
    re.IGNORECASE,
)


def _bound_to_pg(value: str | None, typed_dates: bool = False) -> str | None:
    """One partition bound as a PostgreSQL literal, or None to decline.

    A date bound is written as a bare string, which PostgreSQL reads in
    the key column's type. With typed_dates it is a TIMESTAMP literal
    instead, for a server whose DATE reads a bare string by a date
    format and refuses the time of day in it.
    """
    v = (value or "").strip()
    if not v:
        return None
    if v.upper() == "MAXVALUE":
        return "MAXVALUE"
    prefix = "TIMESTAMP '" if typed_dates else "'"
    v = _BOUND_DATE.sub(lambda m: prefix + m.group(1).strip() + "'", v)
    if "TO_DATE" in v.upper() or "TO_TIMESTAMP" in v.upper():
        return None
    return v


def _key_count(
    conn: sqlite3.Connection, owner: str, table: str, fact_table: str
) -> int:
    row = conn.execute(
        f"SELECT COUNT(*) FROM {fact_table} WHERE owner = ? AND table_name = ?",
        (owner, table),
    ).fetchone()
    return max(int(row[0]) if row else 1, 1)


def _widen_maxvalue(high_value: str | None, key_count: int) -> str | None:
    """Oracle spells a multi-column open upper bound per column; a bare
    MAXVALUE against several key columns needs one per column."""
    if high_value and high_value.strip().upper() == "MAXVALUE" and key_count > 1:
        return ", ".join(["MAXVALUE"] * key_count)
    return high_value


def _key_names(
    conn: sqlite3.Connection, owner: str, table: str, fact_table: str
) -> list[str]:
    return [
        r["column_name"] or ""
        for r in conn.execute(
            f"SELECT column_name FROM {fact_table}"
            " WHERE owner = ? AND table_name = ? ORDER BY position",
            (owner, table),
        )
    ]


def _part_keys(
    conn: sqlite3.Connection, owner: str, table: str, fact_table: str
) -> str:
    return ", ".join(ident(name) for name in _key_names(conn, owner, table, fact_table))


def _partition_meta(
    conn: sqlite3.Connection, owner: str, table: str
) -> tuple[_PartMeta | None, str | None]:
    """Partitioning facts for one table, or a residue reason."""
    part = conn.execute(
        "SELECT partitioning_type, subpartitioning_type, interval"
        " FROM part_tables WHERE owner = ? AND table_name = ?",
        (owner, table),
    ).fetchone()
    if part is None:
        return None, None
    ptype = (part["partitioning_type"] or "").upper()
    subtype = (part["subpartitioning_type"] or "NONE").upper()
    keys = _part_keys(conn, owner, table, "part_key_columns")
    if ptype not in ("RANGE", "LIST", "HASH") or not keys:
        return None, f"{ptype or 'unknown'} partitioning needs a hand-designed layout"
    subkeys = ""
    if subtype in ("RANGE", "LIST", "HASH"):
        subkeys = _part_keys(conn, owner, table, "part_subkey_columns")
        if not subkeys:
            subtype = "NONE"
    return (
        _PartMeta(
            clause=f" PARTITION BY {ptype} ({keys})",
            ptype=ptype,
            subtype=subtype,
            interval=part["interval"],
            subkeys=subkeys,
        ),
        None,
    )


_IDENTITY_KEY = "its key {key} is written as bigint, the type of an identity column"


def _no_oracle_form(
    conn: sqlite3.Connection,
    owner: str,
    table: str,
    meta: _PartMeta,
    key_types: dict[str, str],
) -> str | None:
    """Why a Paritas server would refuse Oracle's partition list here."""
    levels = [(meta.ptype, "part_key_columns")]
    if meta.subtype != "NONE":
        if meta.ptype == "HASH":
            return "the server takes no subpartitions below hash partitions"
        levels.append((meta.subtype, "part_subkey_columns"))
    for ptype, fact_table in levels:
        keys = _key_names(conn, owner, table, fact_table)
        if ptype == "LIST" and len(keys) > 1:
            return "the server takes one key column for list partitions"
        for key in keys:
            written = key_types.get(key.upper(), "")
            if ptype == "HASH" and written.startswith(("NCHAR", "NVARCHAR2")):
                return f"its hash key {key} has a national character type"
            if written == "bigint" and (
                ptype == "HASH" or (meta.interval and fact_table == "part_key_columns")
            ):
                return _IDENTITY_KEY.format(key=key)
    return None


def _oracle_entry(
    kind: str, ptype: str, name: str, high_value: str | None, truncated: int | None
) -> str | None:
    """One PARTITION or SUBPARTITION of Oracle's list, or None.

    The bound is the text the dictionary holds, which is Oracle's own
    expression. The name is quoted, as Oracle's generated DDL has it:
    a partition name may be a word the server reserves.
    """
    entry = f"{kind} {_quoted(name)}"
    if ptype == "HASH":
        return entry
    bound = (high_value or "").strip()
    if truncated or not bound:
        return None
    if ptype == "LIST":
        return f"{entry} VALUES ({bound})"
    return f"{entry} VALUES LESS THAN ({bound})"


_BOUND_MISSING = (
    "a partition bound is missing from this dump; write the partition"
    " clause by hand, as Oracle has it, to keep it"
)


def _interval_not_written(
    conn: sqlite3.Connection,
    owner: str,
    table: str,
    cause: str,
    residue: list[Residue],
) -> None:
    """Say that a table lost its INTERVAL with its partitions.

    Another line names the bound or the key at fault; that line alone
    does not tell that the table made its own partitions.
    """
    row = conn.execute(
        "SELECT interval FROM part_tables WHERE owner = ? AND table_name = ?",
        (owner, table),
    ).fetchone()
    interval = ((row["interval"] if row else None) or "").strip()
    if interval:
        residue.append(
            Residue(
                owner,
                table,
                "note",
                f"INTERVAL ({interval}) is not in the script, because {cause}",
            )
        )


def _oracle_clause(
    conn: sqlite3.Connection,
    owner: str,
    table: str,
    meta: _PartMeta,
    key_types: dict[str, str],
    residue: list[Residue],
) -> tuple[str, int] | None:
    """Oracle's own partition clause for a Paritas table, and its size.

    Only what PostgreSQL's words cannot say is written this way: an
    INTERVAL, whose partitions the server then makes itself, and hash
    partitions, which hold the rows Oracle puts in them. None leaves
    the table to the PostgreSQL form, with a note where that differs.
    """
    hashed = "HASH" in (meta.ptype, meta.subtype)
    if not meta.interval and not hashed:
        return None
    reason = _no_oracle_form(conn, owner, table, meta, key_types)
    if reason is not None:
        lost = []
        if meta.interval:
            lost.append(
                "the INTERVAL is lost and a row past the last partition is refused"
            )
        if hashed:
            lost.append("a row may stand in another hash partition than on Oracle")
        residue.append(
            Residue(
                owner,
                table,
                "note",
                f"partitions are written in PostgreSQL's words, because {reason};"
                f" {' and '.join(lost)}",
            )
        )
        return None
    parts = conn.execute(
        "SELECT partition_name, high_value, truncated FROM part_partitions"
        " WHERE owner = ? AND table_name = ? ORDER BY position",
        (owner, table),
    ).fetchall()
    key_count = _key_count(conn, owner, table, "part_key_columns")
    sub_keys = _key_count(conn, owner, table, "part_subkey_columns")
    entries: list[str] = []
    count = 0
    for p in parts:
        entry = _oracle_entry(
            "PARTITION",
            meta.ptype,
            p["partition_name"],
            _widen_maxvalue(p["high_value"], key_count),
            p["truncated"],
        )
        subs: list[str | None] = []
        if meta.subtype != "NONE":
            subs = [
                _oracle_entry(
                    "SUBPARTITION",
                    meta.subtype,
                    s["subpartition_name"],
                    _widen_maxvalue(s["high_value"], sub_keys),
                    s["truncated"],
                )
                for s in conn.execute(
                    "SELECT subpartition_name, high_value, truncated"
                    " FROM part_subpartitions"
                    " WHERE owner = ? AND table_name = ? AND partition_name = ?"
                    " ORDER BY position",
                    (owner, table, p["partition_name"]),
                )
            ]
        if entry is None or None in subs or (meta.subtype != "NONE" and not subs):
            # The PostgreSQL form names the partition at fault.
            _interval_not_written(conn, owner, table, _BOUND_MISSING, residue)
            return None
        if subs:
            listed = ",\n".join(f"        {s}" for s in subs)
            entry += f" (\n{listed}\n    )"
        entries.append(f"    {entry}")
        count += 1 + len(subs)
    if not entries:
        _interval_not_written(conn, owner, table, _BOUND_MISSING, residue)
        return None
    clause = meta.clause
    if meta.interval:
        clause += f" INTERVAL ({meta.interval.strip()})"
    if meta.subtype != "NONE":
        clause += f" SUBPARTITION BY {meta.subtype} ({meta.subkeys})"
    if meta.interval and meta.subtype != "NONE":
        residue.append(
            Residue(
                owner,
                table,
                "note",
                "a partition the server makes by the interval gets one"
                " subpartition for every value; a subpartition template is"
                " not in this dump, so set it by hand where the table had one",
            )
        )
    return clause + " (\n" + ",\n".join(entries) + "\n)", count


def _child_spec(
    ptype: str,
    high_value: str | None,
    truncated: int | None,
    position: int,
    total: int,
    prev: str,
    typed_dates: bool = False,
) -> tuple[str | None, str]:
    """One child's FOR VALUES spec and the next range floor."""
    if ptype == "HASH":
        return f"FOR VALUES WITH (MODULUS {total}, REMAINDER {position - 1})", prev
    if truncated:
        return None, prev
    if ptype == "LIST":
        hv = (high_value or "").strip()
        if hv.upper() == "DEFAULT":
            return "DEFAULT", prev
        bound = _bound_to_pg(hv, typed_dates)
        return (f"FOR VALUES IN ({bound})" if bound else None), prev
    bound = _bound_to_pg(high_value, typed_dates)
    if bound is None:
        return None, prev
    return f"FOR VALUES FROM ({prev}) TO ({bound})", bound


def _emit_partition_children(
    conn: sqlite3.Connection,
    owner: str,
    table: str,
    meta: _PartMeta,
    out: list[str],
    residue: list[Residue],
    names: NameRegistry,
    typed_dates: bool = False,
) -> int:
    parts = conn.execute(
        "SELECT partition_name, position, high_value, truncated"
        " FROM part_partitions WHERE owner = ? AND table_name = ?"
        " ORDER BY position",
        (owner, table),
    ).fetchall()
    if not parts:
        residue.append(
            Residue(
                owner,
                table,
                "partitioning",
                "partition bounds are not in this dump (older extraction"
                " script); child partitions must be defined by hand",
            )
        )
        return 0

    statements: list[str] = []
    # A range floor names one value per key column.
    key_count = _key_count(conn, owner, table, "part_key_columns")
    prev = ", ".join(["MINVALUE"] * key_count)
    for p in parts:
        child = f"{table}_{p['partition_name']}"
        if len(child) > 63:
            residue.append(
                Residue(
                    owner,
                    table,
                    "partitioning",
                    f"child name {child} exceeds PostgreSQL's 63-character"
                    " limit; children omitted, name them by hand",
                )
            )
            return 0
        holder = names.peek(child)
        if holder is not None:
            residue.append(
                Residue(
                    owner,
                    table,
                    "partitioning",
                    f"child name {child} collides with {holder[1]}"
                    f" {holder[0]} in PostgreSQL's relation namespace;"
                    " children omitted, name them by hand",
                )
            )
            return 0
        names.claim(child, "partition child", owner, residue)
        spec, prev = _child_spec(
            meta.ptype,
            _widen_maxvalue(p["high_value"], key_count),
            p["truncated"],
            p["position"] or 1,
            len(parts),
            prev,
            typed_dates,
        )
        if spec is None:
            residue.append(
                Residue(
                    owner,
                    table,
                    "partitioning",
                    f"bound of partition {p['partition_name']} could not be"
                    " converted faithfully; children omitted",
                )
            )
            return 0
        stmt = f"CREATE TABLE {ident(child)} PARTITION OF {ident(table)} {spec}"
        if meta.subtype != "NONE":
            stmt += f" PARTITION BY {meta.subtype} ({meta.subkeys})"
        statements.append(stmt + ";")
        if meta.subtype != "NONE":
            subs = conn.execute(
                "SELECT subpartition_name, position, high_value, truncated"
                " FROM part_subpartitions"
                " WHERE owner = ? AND table_name = ? AND partition_name = ?"
                " ORDER BY position",
                (owner, table, p["partition_name"]),
            ).fetchall()
            if not subs:
                residue.append(
                    Residue(
                        owner,
                        table,
                        "partitioning",
                        f"subpartitions of {p['partition_name']} are not in"
                        " the dump; children omitted",
                    )
                )
                return 0
            sub_keys = _key_count(conn, owner, table, "part_subkey_columns")
            sub_prev = ", ".join(["MINVALUE"] * sub_keys)
            for s in subs:
                sub_child = f"{table}_{p['partition_name']}_{s['subpartition_name']}"
                if len(sub_child) > 63:
                    residue.append(
                        Residue(
                            owner,
                            table,
                            "partitioning",
                            f"child name {sub_child} exceeds PostgreSQL's"
                            " 63-character limit; children omitted",
                        )
                    )
                    return 0
                sub_holder = names.peek(sub_child)
                if sub_holder is not None:
                    residue.append(
                        Residue(
                            owner,
                            table,
                            "partitioning",
                            f"child name {sub_child} collides with"
                            f" {sub_holder[1]} {sub_holder[0]} in"
                            " PostgreSQL's relation namespace; children"
                            " omitted, name them by hand",
                        )
                    )
                    return 0
                names.claim(sub_child, "partition child", owner, residue)
                sub_spec, sub_prev = _child_spec(
                    meta.subtype,
                    _widen_maxvalue(s["high_value"], sub_keys),
                    s["truncated"],
                    s["position"] or 1,
                    len(subs),
                    sub_prev,
                    typed_dates,
                )
                if sub_spec is None:
                    residue.append(
                        Residue(
                            owner,
                            table,
                            "partitioning",
                            f"bound of subpartition {s['subpartition_name']}"
                            " could not be converted; children omitted",
                        )
                    )
                    return 0
                statements.append(
                    f"CREATE TABLE {ident(sub_child)} PARTITION OF"
                    f" {ident(child)} {sub_spec};"
                )

    out.extend(statements)
    out.append("")
    if meta.interval and not typed_dates:
        residue.append(
            Residue(
                owner,
                table,
                "note",
                "existing partitions are emitted; Oracle was creating new"
                " ones automatically by interval, which needs scheduled"
                " creation on PostgreSQL (for example pg_partman)",
            )
        )
    return len(statements)
