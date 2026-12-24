from pathlib import Path

import pytest
from typer.testing import CliRunner

from pgrecon.cli import app
from pgrecon.convert import Target, classify_server, convert_schema
from pgrecon.inventory import open_db

runner = CliRunner()


@pytest.fixture
def staff_db(tmp_path: Path) -> Path:
    db = tmp_path / "inv.db"
    conn = open_db(db)
    conn.executescript(
        """
        INSERT INTO tables (owner, table_name, temporary) VALUES
          ('HR', 'EMP', 'N');
        INSERT INTO columns
          (owner, table_name, column_name, position, data_type,
           data_length, data_precision, data_scale, nullable,
           char_length, char_used) VALUES
          ('HR', 'EMP', 'EMP_ID', 1, 'NUMBER',   22, 10, 0, 'N', 0, NULL),
          ('HR', 'EMP', 'ENAME',  2, 'VARCHAR2', 50, NULL, NULL, 'Y', 50, 'B'),
          ('HR', 'EMP', 'HIRED',  3, 'DATE',     7,  NULL, NULL, 'Y', 0, NULL);
        """
    )
    conn.commit()
    conn.close()
    return db


def test_postgres_is_the_default_target(staff_db: Path) -> None:
    assert convert_schema(staff_db) == convert_schema(staff_db, Target.POSTGRES)
    assert "Paritas" not in convert_schema(staff_db).sql


def test_paritas_script_names_its_target(staff_db: Path) -> None:
    sql = convert_schema(staff_db, Target.PARITAS).sql
    assert "-- Target: Paritas. Do not apply to plain PostgreSQL." in sql


def test_cli_target_option(staff_db: Path, tmp_path: Path) -> None:
    out = tmp_path / "schema.sql"
    residue = tmp_path / "residue.txt"
    args = ["convert", "--db", str(staff_db), "--out", str(out)]
    args += ["--residue", str(residue)]
    assert runner.invoke(app, [*args, "--target", "paritas"]).exit_code == 0
    assert "-- Target: Paritas." in out.read_text(encoding="utf-8")
    assert runner.invoke(app, args).exit_code == 0
    assert "Paritas" not in out.read_text(encoding="utf-8")


def test_cli_refuses_an_unknown_target(staff_db: Path) -> None:
    result = runner.invoke(app, ["convert", "--db", str(staff_db), "--target", "db2"])
    assert result.exit_code != 0


# The Paritas line follows the format string in the server's build
# files; it has not been read off a running server.
_PARITAS_VERSION = (
    "PostgreSQL 18.7 (Paritas Postgres Enterprise Server 1.0.0) on"
    " x86_64-pc-linux-gnu, compiled by gcc (GCC) 13.2.0, 64-bit"
)
_POSTGRES_VERSION = (
    "PostgreSQL 18.1 (Debian 18.1-1.pgdg13+2) on x86_64-pc-linux-gnu,"
    " compiled by gcc (Debian 14.2.0-19) 14.2.0, 64-bit"
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (_PARITAS_VERSION, Target.PARITAS),
        ("  " + _PARITAS_VERSION.upper() + "\n", Target.PARITAS),
        (_POSTGRES_VERSION, Target.POSTGRES),
        ("PostgreSQL 16.4 on aarch64-unknown-linux-gnu, 64-bit", Target.POSTGRES),
        ("Oracle Database 21c Enterprise Edition Release 21.0.0.0.0", None),
        ("", None),
    ],
)
def test_server_kind_from_version_text(text: str, expected: Target | None) -> None:
    assert classify_server(text) is expected


def test_paritas_script_opens_with_a_server_guard(staff_db: Path) -> None:
    lines = convert_schema(staff_db, Target.PARITAS).sql.splitlines()
    guard = lines.index("\\if :pgrecon_on_paritas")
    assert lines[guard - 1] == "\\gset"
    assert "paritas postgres enterprise server" in lines[guard - 2]
    assert lines[guard + 3] == "  \\quit"
    first_create = next(i for i, x in enumerate(lines) if x.startswith("CREATE"))
    assert lines.index("\\endif") < first_create
    assert "\\if" not in convert_schema(staff_db).sql


def _convert_args(db: Path, tmp_path: Path) -> list[str]:
    return [
        "convert",
        "--db",
        str(db),
        "--out",
        str(tmp_path / "schema.sql"),
        "--residue",
        str(tmp_path / "residue.txt"),
    ]


def test_cli_picks_the_target_from_the_server_version(
    staff_db: Path, tmp_path: Path
) -> None:
    args = _convert_args(staff_db, tmp_path)
    result = runner.invoke(app, [*args, "--server-version", _PARITAS_VERSION])
    assert result.exit_code == 0
    assert "-- Target: Paritas." in (tmp_path / "schema.sql").read_text("utf-8")
    result = runner.invoke(app, [*args, "--server-version", _POSTGRES_VERSION])
    assert result.exit_code == 0
    assert "Paritas" not in (tmp_path / "schema.sql").read_text("utf-8")


@pytest.mark.parametrize(
    ("target", "version"),
    [
        ("paritas", _POSTGRES_VERSION),
        ("postgres", _PARITAS_VERSION),
        ("paritas", "not a version line"),
    ],
)
def test_cli_refuses_a_target_the_server_is_not(
    staff_db: Path, tmp_path: Path, target: str, version: str
) -> None:
    args = _convert_args(staff_db, tmp_path)
    args += ["--target", target, "--server-version", version]
    result = runner.invoke(app, args)
    assert result.exit_code != 0
    assert not (tmp_path / "schema.sql").exists()
