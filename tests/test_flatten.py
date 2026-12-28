"""Package flattening: schema-per-package, typed state, honest refusals."""

import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pgrecon.cli import app
from pgrecon.flatten import Flattening, flatten_packages
from pgrecon.inventory import open_db
from pgrecon.inventory.loader import _analyze_plsql

PKG_CALC_SPEC = """PACKAGE pkg_calc IS
  g_rate NUMBER := 1.5;
  c_max CONSTANT NUMBER := 100;
  FUNCTION fee(p NUMBER) RETURN NUMBER;
  PROCEDURE bump;
END pkg_calc;"""

PKG_CALC_BODY = """PACKAGE BODY pkg_calc IS
  g_count NUMBER := 0;

  PROCEDURE log_note IS
  BEGIN
    DBMS_OUTPUT.PUT_LINE('bumped at ' || SYSDATE);
  END log_note;

  FUNCTION fee(p NUMBER) RETURN NUMBER IS
  BEGIN
    IF p > c_max THEN
      RETURN c_max * g_rate;
    END IF;
    RETURN p * g_rate;
  END fee;

  PROCEDURE bump IS
  BEGIN
    g_count := g_count + fee(1);
    log_note;
  END bump;
BEGIN
  g_rate := 2.0;
END pkg_calc;"""

PKG_MIXED_SPEC = """PACKAGE pkg_mixed IS
  TYPE t_rows IS TABLE OF NUMBER;
  PROCEDURE clean;
  PROCEDURE hoard;
END pkg_mixed;"""

PKG_MIXED_BODY = """PACKAGE BODY pkg_mixed IS
  PROCEDURE clean IS
  BEGIN
    DELETE FROM t_fees WHERE fee IS NULL;
  END clean;

  PROCEDURE hoard IS
    v t_rows;
  BEGIN
    v := t_rows(1, 2);
  END hoard;
END pkg_mixed;"""

PKG_AUTON_BODY = """PACKAGE BODY pkg_auton IS
  PROCEDURE quiet IS
  BEGIN
    NULL;
  END quiet;

  PROCEDURE spooky IS
    PRAGMA AUTONOMOUS_TRANSACTION;
  BEGIN
    COMMIT;
  END spooky;

  PROCEDURE caller IS
  BEGIN
    spooky;
  END caller;
END pkg_auton;"""

PKG_AUTON_SPEC = """PACKAGE pkg_auton IS
  PROCEDURE quiet;
  PROCEDURE spooky;
  PROCEDURE caller;
END pkg_auton;"""

PKG_XCALL_SPEC = """PACKAGE pkg_xcall IS
  PROCEDURE reach;
END pkg_xcall;"""

PKG_PAGES_SPEC = """PACKAGE pkg_pages IS
  TYPE tp_settings IS RECORD (width NUMBER, height NUMBER);
  PROCEDURE set_width(p NUMBER);
  FUNCTION get_width RETURN NUMBER;
  PROCEDURE reset;
  PROCEDURE innocent;
END pkg_pages;"""

# The state variable is named settings on purpose: the lexer hands
# that word its own keyword token, and the rewriter must still see it.
PKG_PAGES_BODY = """PACKAGE BODY pkg_pages IS
  settings tp_settings;

  PROCEDURE set_width(p NUMBER) IS
  BEGIN
    settings.width := p;
  END set_width;

  FUNCTION get_width RETURN NUMBER IS
  BEGIN
    RETURN settings.width;
  END get_width;

  PROCEDURE reset IS
  BEGIN
    settings := NULL;
  END reset;

  PROCEDURE innocent IS
  BEGIN
    DELETE FROM t_fees WHERE fee IS NULL;
  END innocent;
END pkg_pages;"""

PKG_LEDG_SPEC = """PACKAGE pkg_ledg IS
  g_run_id NUMBER;
  g_batch CONSTANT PLS_INTEGER := 500;
  PROCEDURE post_sale(p_amount NUMBER);
  FUNCTION run_total RETURN NUMBER;
  PROCEDURE peek;
  PROCEDURE scan;
END pkg_ledg;"""

PKG_LEDG_BODY = """PACKAGE BODY pkg_ledg IS
  g_total NUMBER := 0;

  PROCEDURE post_sale(p_amount NUMBER) IS
  BEGIN
    INSERT INTO t_fees (fee) VALUES (p_amount);
    g_total := g_total + p_amount;
  END post_sale;

  FUNCTION run_total RETURN NUMBER IS
  BEGIN
    RETURN g_total;
  END run_total;

  PROCEDURE peek IS
  BEGIN
    SELECT MAX(fee) INTO g_run_id FROM t_fees;
  END peek;

  PROCEDURE scan IS
    CURSOR c IS SELECT fee FROM t_fees;
  BEGIN
    OPEN c;
    FETCH c INTO g_total;
    CLOSE c;
  END scan;
BEGIN
  SELECT NVL(MAX(fee), 0) + 1 INTO g_run_id FROM t_fees;
END pkg_ledg;"""

PKG_XCALL_BODY = """PACKAGE BODY pkg_xcall IS
  PROCEDURE reach IS
  BEGIN
    pkg_calc.bump;
  END reach;
END pkg_xcall;"""


def _add_unit(
    conn: sqlite3.Connection, owner: str, name: str, otype: str, text: str
) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO objects (owner, name, type, status)"
        " VALUES (?, ?, ?, 'VALID')",
        (owner, name, otype),
    )
    for i, line in enumerate(text.splitlines(keepends=True), start=1):
        conn.execute(
            "INSERT INTO source (owner, name, type, line, text) VALUES (?, ?, ?, ?, ?)",
            (owner, name, otype, i, line),
        )


@pytest.fixture
def pkg_db(tmp_path: Path) -> Path:
    db = tmp_path / "pkg.db"
    conn = open_db(db)
    conn.executescript(
        """
        INSERT INTO objects VALUES ('AX', 'T_FEES', 'TABLE', 'VALID', NULL, NULL);
        INSERT INTO tables (owner, table_name) VALUES ('AX', 'T_FEES');
        INSERT INTO columns (owner, table_name, column_name, position, data_type,
                             data_length, data_precision, data_scale, nullable)
          VALUES
            ('AX', 'T_FEES', 'FEE', 1, 'NUMBER', 22, 10, 2, 'Y');
        """
    )
    for name, otype, text in [
        ("PKG_CALC", "PACKAGE", PKG_CALC_SPEC),
        ("PKG_CALC", "PACKAGE BODY", PKG_CALC_BODY),
        ("PKG_MIXED", "PACKAGE", PKG_MIXED_SPEC),
        ("PKG_MIXED", "PACKAGE BODY", PKG_MIXED_BODY),
        ("PKG_AUTON", "PACKAGE", PKG_AUTON_SPEC),
        ("PKG_AUTON", "PACKAGE BODY", PKG_AUTON_BODY),
        ("PKG_XCALL", "PACKAGE", PKG_XCALL_SPEC),
        ("PKG_XCALL", "PACKAGE BODY", PKG_XCALL_BODY),
        ("PKG_LEDG", "PACKAGE", PKG_LEDG_SPEC),
        ("PKG_LEDG", "PACKAGE BODY", PKG_LEDG_BODY),
        ("PKG_PAGES", "PACKAGE", PKG_PAGES_SPEC),
        ("PKG_PAGES", "PACKAGE BODY", PKG_PAGES_BODY),
    ]:
        _add_unit(conn, "AX", name, otype, text)
    _analyze_plsql(conn)
    conn.commit()
    conn.close()
    return db


def _reasons(result: Flattening, needle: str) -> list[str]:
    return [r.reason for r in result.residue if needle in r.object_name]


def test_keyword_named_state_still_refuses_its_users(pkg_db: Path) -> None:
    result = flatten_packages(pkg_db)
    assert "settings." not in result.sql
    assert "set_settings" not in result.sql
    for member in ("SET_WIDTH", "GET_WIDTH", "RESET"):
        reasons = _reasons(result, f"PKG_PAGES.{member}")
        assert reasons and "SETTINGS" in reasons[0]
    assert "CREATE OR REPLACE PROCEDURE pkg_pages.innocent()" in result.sql


def test_everything_lands_schema_qualified(pkg_db: Path) -> None:
    result = flatten_packages(pkg_db)
    assert "CREATE SCHEMA IF NOT EXISTS pkg_calc;" in result.sql
    assert "search_path" not in result.sql
    assert "CREATE OR REPLACE FUNCTION pkg_calc.fee" in result.sql
    assert "CREATE OR REPLACE PROCEDURE pkg_calc.bump()" in result.sql


def test_state_becomes_typed_getters_and_setters(pkg_db: Path) -> None:
    result = flatten_packages(pkg_db)
    assert "FUNCTION pkg_calc.get_g_rate() RETURNS numeric" in result.sql
    assert "PROCEDURE pkg_calc.set_g_rate(p_value numeric)" in result.sql
    assert "FUNCTION pkg_calc.get_g_count() RETURNS numeric" in result.sql
    assert "current_setting('pkg_calc.g_rate', true)" in result.sql
    assert "COALESCE(p_value::text, '')" in result.sql


def test_init_shadows_state_then_flushes(pkg_db: Path) -> None:
    result = flatten_packages(pkg_db)
    assert "PROCEDURE pkg_calc.init()" in result.sql
    assert "g_rate numeric := 1.5;" in result.sql
    flag = result.sql.index("set_config('pkg_calc.initialized'")
    block = result.sql.index("g_rate := 2.0;")
    flush = result.sql.index("CALL pkg_calc.set_g_rate(g_rate);")
    assert flag < block < flush


def test_computed_init_runs_verbatim_on_shadow_locals(pkg_db: Path) -> None:
    result = flatten_packages(pkg_db)
    assert "INTO STRICT g_run_id" in result.sql
    assert "COALESCE(MAX(fee), 0) + 1" in result.sql
    assert "CALL pkg_ledg.set_g_run_id(g_run_id);" in result.sql
    assert "CALL pkg_ledg.set_g_total(pkg_ledg.get_g_total() + p_amount);" in result.sql


def test_member_select_into_state_uses_scratch(pkg_db: Path) -> None:
    result = flatten_packages(pkg_db)
    assert "g_run_id_pgr NUMBER;" in result.sql or "g_run_id_pgr numeric;" in result.sql
    assert "INTO STRICT g_run_id_pgr" in result.sql
    assert "CALL pkg_ledg.set_g_run_id(g_run_id_pgr);" in result.sql


def test_member_fetch_into_state_flushes_only_on_found(pkg_db: Path) -> None:
    result = flatten_packages(pkg_db)
    assert "FETCH c INTO g_total_pgr;" in result.sql
    assert "IF FOUND THEN CALL pkg_ledg.set_g_total(g_total_pgr); END IF;" in result.sql


def test_member_bodies_use_state_accessors(pkg_db: Path) -> None:
    result = flatten_packages(pkg_db)
    assert "pkg_calc.get_g_rate()" in result.sql
    assert "pkg_calc.get_c_max()" in result.sql
    assert (
        "CALL pkg_calc.set_g_count(pkg_calc.get_g_count() + pkg_calc.fee(1));"
        in result.sql
    )


def test_member_calls_are_qualified_and_called(pkg_db: Path) -> None:
    result = flatten_packages(pkg_db)
    assert "CALL pkg_calc.log_note();" in result.sql
    assert (
        "RAISE NOTICE '%', NULLIF(concat('bumped at ' , CURRENT_TIMESTAMP), '');"
        in result.sql
    )


def test_unflattenable_type_refuses_only_its_users(pkg_db: Path) -> None:
    result = flatten_packages(pkg_db)
    assert "DELETE FROM t_fees" in result.sql
    reasons = _reasons(result, "PKG_MIXED.HOARD")
    assert reasons and "T_ROWS" in reasons[0]


def test_semantic_member_refuses_and_cascades(pkg_db: Path) -> None:
    result = flatten_packages(pkg_db)
    assert "quiet" in result.sql
    assert "autonomous transaction" in _reasons(result, "PKG_AUTON.SPOOKY")[0]
    assert "was not flattened" in _reasons(result, "PKG_AUTON.CALLER")[0]


def test_cross_package_call_refuses_with_name(pkg_db: Path) -> None:
    result = flatten_packages(pkg_db)
    assert "PKG_CALC" in _reasons(result, "PKG_XCALL.REACH")[0]


def test_notes_cover_rollback_init_and_private_members(pkg_db: Path) -> None:
    result = flatten_packages(pkg_db)
    notes = [r.reason for r in result.residue if r.kind == "note"]
    assert any("roll back with it" in n for n in notes)
    assert any("first state access" in n for n in notes)
    private = [
        r.reason
        for r in result.residue
        if r.kind == "note" and r.object_name == "PKG_CALC.LOG_NOTE"
    ]
    assert private and "GRANT" in private[0]


def test_counts_reflect_emission(pkg_db: Path) -> None:
    result = flatten_packages(pkg_db)
    assert result.packages == 5
    assert result.members == 10
    assert result.state_vars == 6


def test_command_writes_both_files(pkg_db: Path, tmp_path: Path) -> None:
    out, residue = tmp_path / "p.sql", tmp_path / "p.txt"
    result = CliRunner().invoke(
        app,
        ["flatten", "--db", str(pkg_db), "--out", str(out), "--residue", str(residue)],
    )
    assert result.exit_code == 0, result.output
    assert "5 packages, 10 members, 6 state variables" in result.output
    assert "CREATE SCHEMA IF NOT EXISTS pkg_calc;" in out.read_text(encoding="utf-8")
    assert "PKG_XCALL.REACH" in residue.read_text(encoding="utf-8")
