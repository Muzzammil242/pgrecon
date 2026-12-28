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

# Run by psql before the first CREATE of a Paritas script, which is
# written for Oracle mode only. On plain PostgreSQL it fails statement
# by statement and leaves half a schema; stopping first leaves nothing.
# The setting is NULL where the server does not know it, and NULL would
# leave the psql variable unset, so it counts as no.
# The stop is an error, not \quit alone: psql then ends with status 3,
# and whoever runs the script sees that it was not applied.
# ON_ERROR_STOP is set in the refusing branch only, so a script that
# goes on keeps the caller's choice. \quit is for a script pasted into
# a session, where psql does not stop at an error.
PARITAS_GUARD = (
    "SELECT lower(version()) LIKE '%" + _PARITAS_MARK + "%'",
    "  AND coalesce(current_setting('paritas.compatible_mode', true), 'none')"
    " = 'oracle'",
    "  AS pgrecon_on_paritas",
    "\\gset",
    "\\if :pgrecon_on_paritas",
    "\\else",
    "  \\set ON_ERROR_STOP on",
    "  DO LANGUAGE plpgsql $$ BEGIN RAISE EXCEPTION 'pgrecon: this server is not"
    " Paritas in Oracle mode; nothing was created. Apply this script through the"
    " Oracle port of an Oracle-mode Paritas server.'; END $$;",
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
