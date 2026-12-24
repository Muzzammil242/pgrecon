from pathlib import Path

import pytest
from typer.testing import CliRunner

from pgrecon.cli import app
from pgrecon.convert import Target, convert_schema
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
