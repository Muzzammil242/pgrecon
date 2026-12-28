"""Oracle column types for a Paritas target.

Paritas takes Oracle type names, so a column keeps the type it was
declared with instead of the nearest PostgreSQL one: NUMBER stays
NUMBER, DATE keeps its time of day, and a string keeps its BYTE or
CHAR length semantics. The exceptions are fractional seconds past six
digits, and the types that mean nothing outside the source database.
"""

from pgrecon.convert.typemap import (
    _INTERVAL_DS,
    _INTERVAL_YM,
    _TIMESTAMP,
    _TIMESTAMP_LTZ,
    _TIMESTAMP_TZ,
    Mapped,
    _char_width,
    map_type,
)

# A note states what was seen on a Paritas server. What was not seen is
# worded as a thing to check, so a reader does not take it for a fact.
_UNCHECKED = "not yet checked on a Paritas server: "
_ROUNDED = (
    "the precision is written as 6; a Paritas server rounds fractional"
    " seconds beyond microseconds to the nearest microsecond"
)
_NATIONAL = (
    "a Paritas server keeps a national string in the database character"
    " set, so that set must hold its characters; the width counts"
    " characters"
)
_OFFSET = (
    "a Paritas server keeps the instant of a value but not the zone"
    " offset it was written with; the value reads back in the session"
    " time zone"
)
_XMLTYPE = (
    "a Paritas server refuses an XMLType method called on a column, such"
    " as x.getStringVal(); it takes the functions EXTRACT, EXTRACTVALUE"
    " and EXISTSNODE, and it stores text that is not well-formed XML"
    " without an error; " + _UNCHECKED + "XML schemas"
)


def _sized(name: str, width: int | None, char_used: str | None) -> Mapped:
    """A string type with its length semantics written out.

    The unit is explicit so the column does not depend on the server's
    default length semantics. A dump that predates the CHAR_USED fact
    has no unit to write, and the server's default then decides.
    """
    used = (char_used or "").strip().upper()
    unit = " CHAR" if used == "C" else " BYTE" if used == "B" else ""
    return Mapped(f"{name}({width}{unit})" if width else name)


def _precision(digits: str | None) -> tuple[str, str | None]:
    """A fractional-seconds suffix clamped to 6, and the note if clamped."""
    if digits is None:
        return "", None
    if int(digits) > 6:
        return "(6)", _ROUNDED
    return f"({int(digits)})", None


def map_paritas_type(
    data_type: str | None,
    length: int | None,
    precision: int | None,
    scale: int | None,
    char_length: int | None = None,
    char_used: str | None = None,
) -> Mapped:
    dtype = (data_type or "").strip().upper()

    if dtype == "NUMBER":
        if precision is None:
            return Mapped("NUMBER" if scale is None else f"NUMBER(*,{scale})")
        if scale in (0, None):
            return Mapped(f"NUMBER({precision})")
        return Mapped(f"NUMBER({precision},{scale})")
    if dtype == "FLOAT":
        # The dictionary reports an undeclared FLOAT as its maximum,
        # 126 binary digits, which is also what a bare FLOAT means.
        return Mapped("FLOAT" if precision in (None, 126) else f"FLOAT({precision})")
    if dtype in ("BINARY_FLOAT", "BINARY_DOUBLE", "CLOB", "NCLOB", "BLOB", "DATE"):
        return Mapped(dtype)
    if dtype in ("LONG", "LONG RAW"):
        # Kept as declared: a Paritas server takes both, and a LONG
        # column there can be compared, searched, sorted and indexed.
        return Mapped(dtype)

    if dtype in ("VARCHAR2", "VARCHAR", "CHAR"):
        width = _char_width(dtype, length, char_length)
        name = "CHAR" if dtype == "CHAR" else "VARCHAR2"
        return _sized(name, width, char_used)
    if dtype in ("NVARCHAR2", "NCHAR"):
        # The width of a national type is a number of characters on
        # Oracle and takes no unit.
        width = _char_width(dtype, length, char_length)
        return Mapped(f"{dtype}({width})" if width else dtype, _NATIONAL)
    if dtype == "RAW":
        return Mapped(f"RAW({length})" if length else "RAW")

    m = _TIMESTAMP.match(dtype)
    if m:
        digits, note = _precision(m.group(1))
        return Mapped(f"TIMESTAMP{digits}", note)
    m = _TIMESTAMP_TZ.match(dtype)
    if m:
        digits, note = _precision(m.group(1))
        return Mapped(
            f"TIMESTAMP{digits} WITH TIME ZONE",
            f"{_OFFSET}; {note}" if note else _OFFSET,
        )
    m = _TIMESTAMP_LTZ.match(dtype)
    if m:
        digits, note = _precision(m.group(1))
        return Mapped(f"TIMESTAMP{digits} WITH LOCAL TIME ZONE", note)
    m = _INTERVAL_YM.match(dtype)
    if m:
        lead = f"({int(m.group(1))})" if m.group(1) else ""
        return Mapped(f"INTERVAL YEAR{lead} TO MONTH")
    m = _INTERVAL_DS.match(dtype)
    if m:
        lead = f"({int(m.group(1))})" if m.group(1) else ""
        digits, note = _precision(m.group(2))
        return Mapped(f"INTERVAL DAY{lead} TO SECOND{digits}", note)

    if dtype == "XMLTYPE":
        return Mapped("XMLTYPE", _XMLTYPE)

    # What is left has no counterpart on either target: row addresses,
    # external file locators, spatial and user-defined types.
    return Mapped(None, map_type(dtype, length, precision, scale).note)
