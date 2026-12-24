"""The kind of server a conversion is written for.

PostgreSQL is the default and the only target whose output is applied
in CI. Paritas is an Oracle-compatible PostgreSQL: it takes Oracle
type names and Oracle SQL, so a script for it keeps Oracle forms the
PostgreSQL script has to rewrite.
"""

from enum import StrEnum


class Target(StrEnum):
    POSTGRES = "postgres"
    PARITAS = "paritas"
