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


_PARITAS_MARK = "paritas postgres enterprise server"

# Run by psql before the first CREATE of a Paritas script. A Paritas
# script on plain PostgreSQL fails statement by statement and leaves
# half a schema; stopping first leaves nothing.
PARITAS_GUARD = (
    "SELECT lower(version()) LIKE '%" + _PARITAS_MARK + "%' AS pgrecon_on_paritas",
    "\\gset",
    "\\if :pgrecon_on_paritas",
    "\\else",
    "  \\echo 'pgrecon: this script is for Paritas and this server is not one'",
    "  \\quit",
    "\\endif",
)


def classify_server(version_text: str) -> Target | None:
    """The target kind a server is, from what select version() returns.

    pgrecon does not connect, so the text is supplied by whoever does.
    Paritas reports itself as PostgreSQL with its product name in
    parentheses, so the product name is looked for first. None means
    the text is not a version line of either kind.
    """
    text = " ".join(version_text.split()).lower()
    if _PARITAS_MARK in text:
        return Target.PARITAS
    if text.startswith("postgresql "):
        return Target.POSTGRES
    return None
