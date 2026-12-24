"""Schema conversion: inventory facts in, PostgreSQL DDL out.

Offline like everything else - the converter consumes the SQLite
inventory and emits DDL plus a residue report; it never connects to
either database.
"""

from pgrecon.convert.schema import (
    Conversion,
    Residue,
    convert_schema,
    residue_report,
)
from pgrecon.convert.target import Target

__all__ = ["Conversion", "Residue", "Target", "convert_schema", "residue_report"]
