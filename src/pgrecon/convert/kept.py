"""Stored units a Paritas server runs as Oracle wrote them.

Packages and object types have no PostgreSQL form, so the PostgreSQL
target leaves them in the residue. A Paritas server takes the Oracle
statement itself: the source the dictionary holds, behind CREATE OR
REPLACE and closed by a line that holds only a slash. Nothing inside
the unit is rewritten; the server is the judge of it.
"""

import re
import sqlite3

from pgrecon.convert.code import _unit_text
from pgrecon.convert.residue import Residue

# The dictionary stores a unit from its kind onwards: PACKAGE BODY
# name ..., TYPE name ..., TRIGGER name ...
_HEADER = re.compile(
    r"(PACKAGE\s+BODY|PACKAGE|TYPE\s+BODY|TYPE|TRIGGER)\s+", re.IGNORECASE
)
_BODY_START = re.compile(r"\b(?:DECLARE|BEGIN)\b", re.IGNORECASE)

_RESIDUE_KIND = {
    "PACKAGE": "package",
    "PACKAGE BODY": "package",
    "TYPE": "type",
    "TYPE BODY": "type",
    "TRIGGER": "trigger",
}


def _owner_prefix(owner: str) -> str:
    # A quoted owner must match as written; a bare one in any case.
    bare = "".join(
        f"[{c.lower()}{c.upper()}]" if c.isalpha() else re.escape(c) for c in owner
    )
    return rf'(?:"{re.escape(owner)}"|{bare})\s*\.\s*'


def _without_owner(text: str, owner: str, otype: str) -> str:
    """The unit with its own owner taken out of the header.

    The script creates everything in one schema, the one it is applied
    in, so OWNER.NAME in a header would point at a schema that may not
    exist. Names inside the body are left alone.
    """
    head = _HEADER.match(text)
    if head is None:
        return text
    prefix = _owner_prefix(owner)
    named = re.match(prefix, text[head.end() :])
    if named is not None:
        text = text[: head.end()] + text[head.end() + named.end() :]
    if otype == "TRIGGER":
        body = _BODY_START.search(text)
        end = body.start() if body is not None else len(text)
        header = re.sub(
            rf"(\bON\s+){prefix}", r"\1", text[:end], count=1, flags=re.IGNORECASE
        )
        text = header + text[end:]
    return text


def kept_statement(
    conn: sqlite3.Connection, owner: str, name: str, otype: str
) -> tuple[str | None, str]:
    """The Oracle statement for one stored unit, or why there is none."""
    unit = conn.execute(
        "SELECT parse_mode FROM plsql_units WHERE owner = ? AND name = ? AND type = ?",
        (owner, name, otype),
    ).fetchone()
    text = _unit_text(conn, owner, name, otype).strip()
    if unit is None or not text:
        return None, "no source was extracted, so there is nothing to keep"
    if unit["parse_mode"] == "wrapped":
        return None, "its source is wrapped; the server needs the readable source"
    if unit["parse_mode"] == "generated":
        return None, "it is Oracle's own generated code, not code to keep"
    evolved = conn.execute(
        "SELECT 1 FROM plsql_features WHERE owner = ? AND name = ? AND type = ?"
        " AND feature = 'type_evolution'",
        (owner, name, otype),
    ).fetchone()
    if evolved is not None:
        return None, (
            "it was changed by ALTER TYPE after it was created, so its"
            " source holds more than one statement; write the present"
            " definition by hand"
        )
    return "CREATE OR REPLACE " + _without_owner(text, owner, otype) + "\n/", ""


def _ordered(conn: sqlite3.Connection, otype: str) -> list[tuple[str, str]]:
    """Units of one kind, each after the units of that kind it uses."""
    units = [
        (r["owner"], r["name"])
        for r in conn.execute(
            "SELECT owner, name FROM objects WHERE type = ? ORDER BY owner, name",
            (otype,),
        )
    ]
    known = {(o.upper(), n.upper()): (o, n) for o, n in units}
    needs: dict[tuple[str, str], set[tuple[str, str]]] = {u: set() for u in units}
    for r in conn.execute(
        "SELECT DISTINCT owner, name, ref_owner, ref_name FROM dependencies"
        " WHERE type = ? AND ref_type = ?",
        (otype, otype),
    ):
        unit = known.get(((r["owner"] or "").upper(), (r["name"] or "").upper()))
        used = known.get(
            ((r["ref_owner"] or "").upper(), (r["ref_name"] or "").upper())
        )
        if unit is not None and used is not None and used != unit:
            needs[unit].add(used)
    order: list[tuple[str, str]] = []
    placed: set[tuple[str, str]] = set()
    while len(order) < len(units):
        ready = [u for u in units if u not in placed and needs[u] <= placed]
        if not ready:
            # Units that use each other: keep the dictionary's order
            # and let the server answer.
            ready = [u for u in units if u not in placed]
        for u in ready:
            order.append(u)
            placed.add(u)
    return order


def _needs(conn: sqlite3.Connection, owner: str, name: str, otype: str) -> list[str]:
    return [
        (r["ref_name"] or "").upper()
        for r in conn.execute(
            "SELECT DISTINCT ref_name FROM dependencies WHERE owner = ?"
            " AND name = ? AND type = ? AND ref_type = ? ORDER BY ref_name",
            (owner, name, otype, otype),
        )
    ]


def _emit_units(
    conn: sqlite3.Connection,
    out: list[str],
    residue: list[Residue],
    otype: str,
) -> set[str]:
    """Emit every unit of one kind; the upper-case names that went out."""
    kept: set[str] = set()
    declined: set[str] = set()
    for owner, name in _ordered(conn, otype):
        statement, reason = kept_statement(conn, owner, name, otype)
        if statement is not None:
            missing = [n for n in _needs(conn, owner, name, otype) if n in declined]
            if missing:
                statement = None
                reason = (
                    f"it uses {_RESIDUE_KIND[otype]} {missing[0]}, which was not kept"
                )
        if statement is None:
            declined.add(name.upper())
            residue.append(Residue(owner, name, _RESIDUE_KIND[otype], reason))
            continue
        kept.add(name.upper())
        out.append(statement)
        out.append("")
    return kept


def _emit_bodies(
    conn: sqlite3.Connection,
    out: list[str],
    residue: list[Residue],
    otype: str,
    specs: set[str] | frozenset[str],
) -> None:
    """Emit the bodies of the units whose specification went out."""
    for r in conn.execute(
        "SELECT owner, name FROM objects WHERE type = ? ORDER BY owner, name",
        (otype,),
    ).fetchall():
        owner, name = r["owner"], r["name"]
        if name.upper() not in specs:
            continue
        statement, reason = kept_statement(conn, owner, name, otype)
        if statement is None:
            residue.append(
                Residue(owner, name, _RESIDUE_KIND[otype], f"its body: {reason}")
            )
            continue
        out.append(statement)
        out.append("")


def emit_type_specs(
    conn: sqlite3.Connection, out: list[str], residue: list[Residue]
) -> frozenset[str]:
    """Object and collection types, ahead of the tables that use them."""
    return frozenset(_emit_units(conn, out, residue, "TYPE"))


def emit_packages(
    conn: sqlite3.Connection,
    out: list[str],
    residue: list[Residue],
    kept_types: frozenset[str],
) -> int:
    """Package specifications, then type and package bodies.

    Every specification goes out before any body, so a body may name
    what another package or type declares. Returns how many packages
    were kept.
    """
    packages = _emit_units(conn, out, residue, "PACKAGE")
    _emit_bodies(conn, out, residue, "TYPE BODY", kept_types)
    _emit_bodies(conn, out, residue, "PACKAGE BODY", packages)
    return len(packages)
