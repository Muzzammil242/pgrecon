"""Oracle column types to PostgreSQL, deterministically.

Every mapping is a documented decision, not a guess: where PostgreSQL
has an exact counterpart the mapping is silent, where semantics shift
the mapping carries a note that surfaces in the residue report, and
where no counterpart exists the type maps to None and the column
becomes a residue item instead of wrong DDL.
"""

import re
from dataclasses import dataclass

_TIMESTAMP = re.compile(r"^TIMESTAMP\((\d+)\)$")
_TIMESTAMP_TZ = re.compile(r"^TIMESTAMP\((\d+)\) WITH TIME ZONE$")
_TIMESTAMP_LTZ = re.compile(r"^TIMESTAMP\((\d+)\) WITH LOCAL TIME ZONE$")
# The dictionary writes both precisions (INTERVAL DAY(2) TO SECOND(6));
# PL/SQL source may omit either or space them (INTERVAL DAY TO SECOND).
_INTERVAL_YM = re.compile(r"^INTERVAL YEAR\s*(?:\(\s*(\d+)\s*\))?\s*TO MONTH$")
_INTERVAL_DS = re.compile(
    r"^INTERVAL DAY\s*(?:\(\s*(\d+)\s*\))?\s*TO SECOND\s*(?:\(\s*(\d+)\s*\))?$"
)


@dataclass(frozen=True)
class Mapped:
    """One column's mapping: the target type, or None plus the reason."""

    pg_type: str | None
    note: str | None = None


def _fractional(base: str, digits: str) -> Mapped:
    """A timestamp precision, clamped to PostgreSQL's ceiling of 6."""
    precision = int(digits)
    if precision > 6:
        return Mapped(
            f"{base}(6)",
            "fractional seconds beyond microseconds are truncated",
        )
    return Mapped(f"{base}({precision})")


def _interval(dtype: str) -> Mapped | None:
    """An Oracle INTERVAL type with its fields, or None if dtype is not one.

    PostgreSQL's interval takes the same field qualifiers (YEAR TO MONTH,
    DAY TO SECOND(n)), so they are carried over: the column keeps Oracle's
    fractional-second precision, the schema says which kind of interval it
    holds, and an Oracle-compatible target that refuses a bare INTERVAL
    accepts it. The qualifiers do not restrict values as Oracle does:
    PostgreSQL zeroes the fields after the last one named and keeps the
    ones before it, so YEAR TO MONTH silently drops days and time where
    Oracle raises an error, and DAY TO SECOND still stores years and
    months. PostgreSQL has no leading field precision (the 2 of DAY(2)),
    so that bound is lost too. Data read from Oracle never holds the
    refused fields; the notes are for values written after the move.
    """
    m = _INTERVAL_YM.match(dtype)
    if m:
        lead = m.group(1) or "2"
        return Mapped(
            "interval year to month",
            f"days and time written to it are silently dropped, not refused;"
            f" the leading precision YEAR({lead}) is not enforced",
        )
    m = _INTERVAL_DS.match(dtype)
    if m:
        lead = m.group(1) or "2"
        seconds = _fractional("interval day to second", m.group(2) or "6")
        notes = [
            "years and months written to it are kept, not refused;"
            f" the leading precision DAY({lead}) is not enforced"
        ]
        if seconds.note:
            notes.append(seconds.note)
        return Mapped(seconds.pg_type, "; ".join(notes))
    return None


def _char_width(dtype: str, length: int | None, char_length: int | None) -> int | None:
    """The declared width in characters, which PostgreSQL lengths count.

    CHAR_LENGTH is the declared width whatever the semantics were; a
    dump without it (older extraction scripts) falls back to the byte
    length, halved for the national types whose bytes are UTF-16.
    """
    if char_length:
        return char_length
    if length and dtype in ("NVARCHAR2", "NCHAR"):
        return max(length // 2, 1)
    return length


def map_type(
    data_type: str | None,
    length: int | None,
    precision: int | None,
    scale: int | None,
    char_length: int | None = None,
) -> Mapped:
    dtype = (data_type or "").strip().upper()

    if dtype == "NUMBER":
        if precision is None:
            return Mapped("numeric")
        if scale in (0, None):
            if precision <= 4:
                return Mapped("smallint")
            if precision <= 9:
                return Mapped("integer")
            if precision <= 18:
                return Mapped("bigint")
            return Mapped(f"numeric({precision})")
        return Mapped(f"numeric({precision},{scale})")
    if dtype == "FLOAT":
        return Mapped("double precision")
    if dtype == "BINARY_FLOAT":
        return Mapped("real")
    if dtype == "BINARY_DOUBLE":
        return Mapped("double precision")

    if dtype in ("VARCHAR2", "NVARCHAR2", "VARCHAR"):
        width = _char_width(dtype, length, char_length)
        return Mapped(f"varchar({width})" if width else "varchar")
    if dtype in ("CHAR", "NCHAR"):
        width = _char_width(dtype, length, char_length)
        return Mapped(f"char({width})" if width else "char")
    if dtype in ("CLOB", "NCLOB"):
        return Mapped("text")
    if dtype == "LONG":
        return Mapped(
            "text", "LONG survives as text; ordering and OCI semantics do not"
        )
    if dtype == "BLOB":
        return Mapped("bytea")
    if dtype in ("RAW", "LONG RAW"):
        return Mapped("bytea")

    if dtype == "DATE":
        return Mapped(
            "timestamp(0)",
            "Oracle DATE carries a time of day; date alone would lose it",
        )
    m = _TIMESTAMP.match(dtype)
    if m:
        return _fractional("timestamp", m.group(1))
    m = _TIMESTAMP_TZ.match(dtype)
    if m:
        return _fractional("timestamptz", m.group(1))
    m = _TIMESTAMP_LTZ.match(dtype)
    if m:
        clamped = _fractional("timestamptz", m.group(1))
        return Mapped(
            clamped.pg_type,
            "LOCAL TIME ZONE display semantics move to the client timezone setting",
        )
    interval = _interval(dtype)
    if interval:
        return interval

    if dtype == "XMLTYPE":
        return Mapped(
            "xml", "XMLType methods and schemas have no counterpart; storage only"
        )

    if dtype in ("ROWID", "UROWID"):
        return Mapped(None, "no stable row-address type exists; rework the access path")
    if dtype == "BFILE":
        return Mapped(None, "external file locators have no counterpart")
    if dtype == "SDO_GEOMETRY":
        return Mapped(None, "spatial columns need PostGIS and a dedicated migration")

    return Mapped(None, f"user-defined or unsupported type {dtype or '(unknown)'}")


_SIZED = re.compile(
    r"^([A-Z][A-Z_0-9 ]*?)\s*\(\s*(\d+)\s*(?:(CHAR|BYTE)\s*)?(?:,\s*(-?\d+)\s*)?\)$"
)

# PL/SQL-only scalar types on top of the column map. SIMPLE_INTEGER
# wraps on overflow and NATURAL/POSITIVE carry range constraints, so
# they are absent: losing those semantics silently is not a mapping.
_CODE_TYPES = {
    "PLS_INTEGER": "integer",
    "BINARY_INTEGER": "integer",
    "BOOLEAN": "boolean",
    "STRING": "varchar",
    "REAL": "double precision",
    "DOUBLE PRECISION": "double precision",
    "TIMESTAMP": "timestamp",
}


def map_code_type(text: str) -> Mapped:
    """A type as written in PL/SQL source to PostgreSQL.

    Source text carries forms the dictionary never shows - bare
    NUMBER, PLS_INTEGER, VARCHAR2(30 CHAR) - so this normalizes the
    spelling and reuses the column rules for everything they cover.
    """
    dtype = " ".join(text.strip().upper().split())
    if dtype in _CODE_TYPES:
        return Mapped(_CODE_TYPES[dtype])
    if dtype.startswith("INTERVAL"):
        interval = _interval(dtype)
        if interval:
            return interval
        return Mapped("interval", "interval precision constraints are not carried over")
    base, length, precision, scale = dtype, None, None, None
    m = _SIZED.match(dtype)
    if m:
        base = m.group(1).strip()
        if base == "TIMESTAMP":
            return _fractional("timestamp", m.group(2))
        if base in ("NUMBER", "DECIMAL", "NUMERIC", "FLOAT"):
            precision = int(m.group(2))
            scale = int(m.group(4)) if m.group(4) else None
        else:
            length = int(m.group(2))
    if base in ("DECIMAL", "NUMERIC"):
        base = "NUMBER"
    if base in ("INT", "INTEGER", "SMALLINT"):
        # ANSI aliases are unconstrained NUMBER(*,0) underneath; the
        # honest mapping is numeric, not a range-limited integer.
        return Mapped("numeric")
    return map_type(base, length, precision, scale)


def _type_family(pg_type: str) -> str:
    base = pg_type.split("(")[0].strip().lower()
    if base in ("smallint", "integer", "bigint"):
        return "integer"
    if base in ("numeric", "decimal"):
        return "numeric"
    if base in ("real", "double precision"):
        return "float"
    if base in ("varchar", "text", "character varying"):
        return "text"
    if base in ("char", "character", "bpchar"):
        return "char"
    if base in ("date", "timestamp", "timestamptz"):
        return "datetime"
    return base


def fk_compatible(child: str, parent: str) -> bool:
    """Whether a foreign key from the child type to the parent type can
    exist on PostgreSQL.

    The referencing column must compare through the referenced key's
    operator class, with implicit casts allowed: integers widen to
    numeric or float, numeric to float, and the date and time types
    share one class. Oracle lets VARCHAR2 reference CHAR and NUMBER
    reference NUMBER(10); PostgreSQL does neither once the types have
    landed on text against char, or numeric against bigint.
    """
    c, p = _type_family(child), _type_family(parent)
    if c == p:
        return True
    return (c, p) in {
        ("integer", "numeric"),
        ("integer", "float"),
        ("numeric", "float"),
    }


# Types with no default btree operator class: neither an index nor a
# unique key can be built on them without an expression.
UNINDEXABLE = {"xml", "json"}


def indexable(pg_type: str) -> bool:
    return pg_type.split("(")[0].strip().lower() not in UNINDEXABLE


def expression_family(pg_type: str) -> str:
    """The coarse family an expression checker reasons in: text, number,
    datetime, binary, or the bare type name."""
    family = _type_family(pg_type)
    if family in ("integer", "numeric", "float"):
        return "number"
    if family in ("text", "char"):
        return "text"
    if family == "bytea":
        return "binary"
    return family
