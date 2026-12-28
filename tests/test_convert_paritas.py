import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pgrecon.cli import app
from pgrecon.convert import Target, classify_server, convert_schema
from pgrecon.convert.identifiers import (
    ident,
    ident_written,
    stored_case,
    writing_for,
)
from pgrecon.convert.typemap import map_type
from pgrecon.convert.typemap_paritas import map_paritas_type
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
    result = runner.invoke(app, [*args, "--target", "paritas"])
    assert result.exit_code == 0
    assert "PRE-RELEASE" in result.output
    sql = out.read_text(encoding="utf-8")
    assert "-- Target: Paritas." in sql
    assert "PRE-RELEASE" not in sql
    result = runner.invoke(app, args)
    assert result.exit_code == 0
    assert "PRE-RELEASE" not in result.output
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
    # The product and its mode are both looked at, and a server that
    # does not know the setting answers NULL, which is not Oracle mode.
    sql = convert_schema(staff_db, Target.PARITAS).sql
    assert (
        "SELECT lower(version()) LIKE '%paritas postgres enterprise server%'\n"
        "  AND coalesce(current_setting('paritas.compatible_mode', true),"
        " 'none') = 'oracle'\n"
        "  AS pgrecon_on_paritas\n"
        "\\gset\n"
        "\\if :pgrecon_on_paritas\n"
        "\\else\n" in sql
    )
    lines = sql.splitlines()
    otherwise = lines[lines.index("\\else") + 1 : lines.index("\\endif")]
    # It ends in an error, so that psql does not report success, and only
    # the refusing branch touches the caller's ON_ERROR_STOP.
    assert otherwise[0] == "  \\set ON_ERROR_STOP on"
    assert otherwise[1].startswith("  DO LANGUAGE plpgsql $$ BEGIN RAISE EXCEPTION")
    assert "through the Oracle port of an Oracle-mode Paritas server" in otherwise[1]
    assert otherwise[2:] == ["  \\quit"]
    assert sql.count("ON_ERROR_STOP") == 1
    # Nothing but comments and the guard comes before the first CREATE.
    first = next(i for i, x in enumerate(lines) if x.startswith("CREATE"))
    assert lines.index("\\endif") < first
    assert not any(lines[lines.index("\\endif") + 1 : first])
    plain = convert_schema(staff_db).sql
    assert "\\if" not in plain and "current_setting" not in plain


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


# What the Paritas target writes for each Oracle type. The right-hand
# side is the Oracle spelling of the same type, so nothing here is an
# expected server result; that the server accepts each is not measured.
@pytest.mark.parametrize(
    ("oracle", "args", "expected"),
    [
        ("NUMBER", (22, None, None), "NUMBER"),
        ("NUMBER", (22, None, 0), "NUMBER(*,0)"),
        ("NUMBER", (22, 4, 0), "NUMBER(4)"),
        ("NUMBER", (22, 10, 0), "NUMBER(10)"),
        ("NUMBER", (22, 38, 0), "NUMBER(38)"),
        ("NUMBER", (22, 8, 2), "NUMBER(8,2)"),
        ("NUMBER", (22, 5, -2), "NUMBER(5,-2)"),
        ("FLOAT", (22, 126, None), "FLOAT"),
        ("FLOAT", (22, 53, None), "FLOAT(53)"),
        ("BINARY_FLOAT", (4, None, None), "BINARY_FLOAT"),
        ("BINARY_DOUBLE", (8, None, None), "BINARY_DOUBLE"),
        ("VARCHAR2", (50, None, None, 50, "B"), "VARCHAR2(50 BYTE)"),
        ("VARCHAR2", (200, None, None, 50, "C"), "VARCHAR2(50 CHAR)"),
        ("VARCHAR2", (50, None, None), "VARCHAR2(50)"),
        ("NVARCHAR2", (100, None, None, 50, "C"), "NVARCHAR2(50)"),
        ("NVARCHAR2", (100, None, None), "NVARCHAR2(50)"),
        ("CHAR", (3, None, None, 3, "B"), "CHAR(3 BYTE)"),
        ("NCHAR", (6, None, None, 3, "C"), "NCHAR(3)"),
        ("CLOB", (4000, None, None), "CLOB"),
        ("NCLOB", (4000, None, None), "NCLOB"),
        ("BLOB", (4000, None, None), "BLOB"),
        ("RAW", (16, None, None), "RAW(16)"),
        ("LONG", (0, None, None), "LONG"),
        ("LONG RAW", (0, None, None), "LONG RAW"),
        ("DATE", (7, None, None), "DATE"),
        ("TIMESTAMP(6)", (11, None, 6), "TIMESTAMP(6)"),
        ("TIMESTAMP(9)", (11, None, 9), "TIMESTAMP(6)"),
        ("TIMESTAMP(3) WITH TIME ZONE", (13, None, 3), "TIMESTAMP(3) WITH TIME ZONE"),
        (
            "TIMESTAMP(6) WITH LOCAL TIME ZONE",
            (11, None, 6),
            "TIMESTAMP(6) WITH LOCAL TIME ZONE",
        ),
        ("INTERVAL YEAR(2) TO MONTH", (5, 2, 0), "INTERVAL YEAR(2) TO MONTH"),
        (
            "INTERVAL DAY(2) TO SECOND(9)",
            (11, 2, 9),
            "INTERVAL DAY(2) TO SECOND(6)",
        ),
        ("XMLTYPE", (2000, None, None), "XMLTYPE"),
        ("ROWID", (10, None, None), None),
        ("UROWID", (4000, None, None), None),
        ("BFILE", (530, None, None), None),
        ("SDO_GEOMETRY", (1, None, None), None),
        ("ADDRESS_T", (1, None, None), None),
    ],
)
def test_paritas_type_mapping(
    oracle: str, args: tuple[int | str | None, ...], expected: str | None
) -> None:
    assert map_paritas_type(oracle, *args).pg_type == expected


def test_paritas_type_notes() -> None:
    assert map_paritas_type("DATE", 7, None, None).note is None
    assert map_paritas_type("VARCHAR2", 50, None, None, 50, "B").note is None
    assert "national" in (map_paritas_type("NVARCHAR2", 100, None, None).note or "")
    assert "rounds" in (map_paritas_type("TIMESTAMP(9)", 11, None, 9).note or "")
    assert "national" in (map_paritas_type("NCHAR", 6, None, None, 3).note or "")
    tz = map_paritas_type("TIMESTAMP(9) WITH TIME ZONE", 13, None, 9).note or ""
    assert "offset" in tz and "rounds" in tz
    assert "x.getStringVal()" in (
        map_paritas_type("XMLTYPE", 2000, None, None).note or ""
    )
    # A LONG column needs no warning: the server takes it in conditions.
    assert map_paritas_type("LONG", 0, None, None).note is None
    assert map_paritas_type("LONG RAW", 0, None, None).note is None
    # What was seen on a server is stated as a fact. Only what was not
    # seen is worded as a thing to check, and XML schemas are the one
    # such thing left in the type notes.
    unchecked = "not yet checked on a Paritas server"
    for oracle, args in (
        ("NVARCHAR2", (100, None, None)),
        ("NCHAR", (6, None, None, 3)),
        ("TIMESTAMP(9)", (11, None, 9)),
        ("TIMESTAMP(6) WITH TIME ZONE", (13, None, 6)),
    ):
        assert unchecked not in (map_paritas_type(oracle, *args).note or ""), oracle
    assert unchecked in (map_paritas_type("XMLTYPE", 2000, None, None).note or "")
    assert map_paritas_type("BFILE", 530, None, None).note == (
        map_type("BFILE", 530, None, None).note
    )


@pytest.fixture
def docs_db(tmp_path: Path) -> Path:
    db = tmp_path / "inv.db"
    conn = open_db(db)
    conn.executescript(
        """
        INSERT INTO nls_params (key, value) VALUES
          ('NLS_CHARACTERSET', 'AL32UTF8');
        INSERT INTO tables (owner, table_name, temporary) VALUES
          ('HR', 'DOCS', 'N');
        INSERT INTO columns
          (owner, table_name, column_name, position, data_type,
           data_length, data_precision, data_scale, nullable,
           char_length, char_used) VALUES
          ('HR', 'DOCS', 'DOC_ID', 1, 'NUMBER',    22, 10, 0, 'N', 0, NULL),
          ('HR', 'DOCS', 'TITLE',  2, 'VARCHAR2',  80, NULL, NULL, 'N', 80, 'B'),
          ('HR', 'DOCS', 'LABEL',  3, 'NVARCHAR2', 40, NULL, NULL, 'Y', 20, 'C'),
          ('HR', 'DOCS', 'PRICE',  4, 'NUMBER',    22, 8, 2, 'Y', 0, NULL),
          ('HR', 'DOCS', 'FILED',  5, 'DATE',      7, NULL, NULL, 'Y', 0, NULL),
          ('HR', 'DOCS', 'BODY',   6, 'CLOB',      4000, NULL, NULL, 'Y', 0, NULL),
          ('HR', 'DOCS', 'SCAN',   7, 'BFILE',     530, NULL, NULL, 'Y', 0, NULL);
        INSERT INTO column_defaults
          (owner, table_name, column_name, default_text, virtual, truncated)
          VALUES ('HR', 'DOCS', 'BODY', 'EMPTY_CLOB()', 'NO', 0),
                 ('HR', 'DOCS', 'PRICE', '0', 'NO', 0);
        """
    )
    conn.commit()
    conn.close()
    return db


def test_paritas_table_keeps_oracle_types(docs_db: Path) -> None:
    result = convert_schema(docs_db, Target.PARITAS)
    assert "    doc_id NUMBER(10) NOT NULL" in result.sql
    assert "    title VARCHAR2(80 BYTE) NOT NULL" in result.sql
    assert "    label NVARCHAR2(20)" in result.sql
    assert "    price NUMBER(8,2) DEFAULT 0" in result.sql
    assert "    filed DATE" in result.sql
    assert "    body CLOB" in result.sql
    assert "    scan " not in result.sql
    reasons = {r.object_name: r.reason for r in result.residue}
    assert "external file locators" in reasons["DOCS.SCAN"]
    assert "national" in reasons["DOCS.LABEL"]
    assert "DOCS.FILED" not in reasons
    assert not [r for r in result.residue if "BYTE semantics" in r.reason]


def test_paritas_drops_an_empty_lob_default(docs_db: Path) -> None:
    result = convert_schema(docs_db, Target.PARITAS)
    assert "body CLOB DEFAULT" not in result.sql
    notes = [r for r in result.residue if r.object_name == "DOCS.BODY"]
    assert len(notes) == 1
    assert "EMPTY_CLOB()" in notes[0].reason


def test_postgres_output_for_the_same_inventory(docs_db: Path) -> None:
    result = convert_schema(docs_db)
    assert "    doc_id bigint NOT NULL" in result.sql
    assert "    title varchar(80) NOT NULL" in result.sql
    assert "    filed timestamp(0)" in result.sql
    assert "    body text DEFAULT ''" in result.sql
    assert [r for r in result.residue if "BYTE semantics" in r.reason]


@pytest.fixture
def sales_db(tmp_path: Path) -> Path:
    db = tmp_path / "inv.db"
    conn = open_db(db)
    conn.executescript(
        """
        INSERT INTO tables (owner, table_name, temporary) VALUES
          ('HR', 'SALES', 'N');
        INSERT INTO columns
          (owner, table_name, column_name, position, data_type,
           data_length, data_precision, data_scale, nullable) VALUES
          ('HR', 'SALES', 'SALE_ID',   1, 'NUMBER', 22, 10, 0, 'N'),
          ('HR', 'SALES', 'SALE_DATE', 2, 'DATE',   7, NULL, NULL, 'N');
        INSERT INTO part_tables (owner, table_name, partitioning_type,
                                 subpartitioning_type, partition_count, interval)
          VALUES ('HR', 'SALES', 'RANGE', 'NONE', 2, NULL);
        INSERT INTO part_key_columns (owner, table_name, column_name, position)
          VALUES ('HR', 'SALES', 'SALE_DATE', 1);
        INSERT INTO part_partitions (owner, table_name, partition_name, position,
                                     high_value, truncated)
          VALUES ('HR', 'SALES', 'P_2024', 1,
                  'TO_DATE('' 2025-01-01 00:00:00'', ''SYYYY-MM-DD HH24:MI:SS'','
                  || ' ''NLS_CALENDAR=GREGORIAN'')', 0),
                 ('HR', 'SALES', 'P_REST', 2, 'MAXVALUE', 0);
        """
    )
    conn.commit()
    conn.close()
    return db


def test_paritas_date_partition_bounds_are_timestamp_literals(
    sales_db: Path,
) -> None:
    # Measured on a Paritas server: a DATE key refuses the bare string
    # '2025-01-01 00:00:00' as a bound (ORA-01830) and takes the
    # TIMESTAMP literal, routing rows by the time of day as well.
    sql = convert_schema(sales_db, Target.PARITAS).sql
    assert (
        "CREATE TABLE sales_p_2024 PARTITION OF sales FOR VALUES"
        " FROM (MINVALUE) TO (TIMESTAMP '2025-01-01 00:00:00');" in sql
    )
    assert (
        "CREATE TABLE sales_p_rest PARTITION OF sales FOR VALUES"
        " FROM (TIMESTAMP '2025-01-01 00:00:00') TO (MAXVALUE);" in sql
    )
    plain = convert_schema(sales_db).sql
    assert "FROM (MINVALUE) TO ('2025-01-01 00:00:00');" in plain
    assert "TIMESTAMP '" not in plain


@pytest.fixture
def names_db(tmp_path: Path) -> Path:
    """A table named with a reserved word, columns that need quotes on
    one target or both, a lower-case column, and expressions that
    divide."""
    db = tmp_path / "inv.db"
    conn = open_db(db)
    conn.executescript(
        """
        INSERT INTO objects (owner, name, type) VALUES
          ('HR', 'ORDER', 'TABLE'), ('HR', 'MixedDept', 'TABLE'),
          ('HR', 'V_ORDER', 'VIEW'), ('HR', 'V_TREE', 'VIEW');
        INSERT INTO tables (owner, table_name, temporary) VALUES
          ('HR', 'ORDER', 'N'), ('HR', 'MixedDept', 'N');
        INSERT INTO columns
          (owner, table_name, column_name, position, data_type,
           data_length, data_precision, data_scale, nullable,
           char_length, char_used) VALUES
          ('HR', 'ORDER', 'ID',    1, 'NUMBER',   22, 10, 0, 'N', 0, NULL),
          ('HR', 'ORDER', 'LEFT',  2, 'NUMBER',   22, 8, 2, 'Y', 0, NULL),
          ('HR', 'ORDER', 'NET',   3, 'NUMBER',   22, 10, 2, 'Y', 0, NULL),
          ('HR', 'ORDER', 'RATE',  4, 'NUMBER',   22, 5, 2, 'Y', 0, NULL),
          ('HR', 'ORDER', 'note',  5, 'VARCHAR2', 20, NULL, NULL, 'Y', 20, 'B'),
          ('HR', 'ORDER', 'GROSS', 6, 'NUMBER',   22, NULL, NULL, 'Y', 0, NULL),
          ('HR', 'MixedDept', 'ID',    1, 'NUMBER', 22, 10, 0, 'N', 0, NULL),
          ('HR', 'MixedDept', 'LIMIT', 2, 'NUMBER', 22, 5,  0, 'Y', 0, NULL);
        INSERT INTO column_defaults
          (owner, table_name, column_name, default_text, virtual, truncated)
          VALUES ('HR', 'ORDER', 'GROSS', '"NET"*(1+"RATE"/100)', 'YES', 0);
        INSERT INTO constraints (owner, constraint_name, table_name, type) VALUES
          ('HR', 'ORDER_PK', 'ORDER', 'P'),
          ('HR', 'ORDER_CK', 'ORDER', 'C');
        INSERT INTO constraint_columns
          (owner, constraint_name, column_name, position)
          VALUES ('HR', 'ORDER_PK', 'ID', 1);
        INSERT INTO check_conditions
          (owner, constraint_name, condition, truncated)
          VALUES ('HR', 'ORDER_CK', '"LEFT" / 2 > 0', 0);
        INSERT INTO indexes (owner, index_name, table_name, index_type,
                             uniqueness, generated) VALUES
          ('HR', 'ORDER_NOTE_IX', 'ORDER', 'NORMAL', 'NONUNIQUE', 'N'),
          ('HR', 'ORDER_HALF_IX', 'ORDER', 'FUNCTION-BASED NORMAL',
           'NONUNIQUE', 'N');
        INSERT INTO index_columns (owner, index_name, column_name, position)
          VALUES ('HR', 'ORDER_NOTE_IX', 'note', 1),
                 ('HR', 'ORDER_HALF_IX', 'SYS_NC00007$', 1);
        INSERT INTO index_expressions
          (owner, index_name, position, expression, truncated)
          VALUES ('HR', 'ORDER_HALF_IX', 1, '"NET"/2', 0);
        INSERT INTO table_comments (owner, table_name, comments)
          VALUES ('HR', 'ORDER', 'Sales orders');
        INSERT INTO column_comments (owner, table_name, column_name, comments)
          VALUES ('HR', 'ORDER', 'note', 'Free text');
        INSERT INTO grants (grantee, owner, table_name, privilege, grantable)
          VALUES ('APP_RO', 'HR', 'ORDER', 'SELECT', 'NO'),
                 ('reader', 'HR', 'MixedDept', 'SELECT', 'NO');
        INSERT INTO ddl (owner, name, type, ddl, parse_ok, parse_quality) VALUES
          ('HR', 'V_ORDER', 'VIEW',
           'CREATE OR REPLACE VIEW "HR"."V_ORDER" ("ID", "Share", "LIMIT") AS'
           || ' SELECT o."ID", o."NET" / o."LEFT", o."note"'
           || ' FROM "HR"."ORDER" o WHERE o.rate / 100 < 1', 1, 'full'),
          ('HR', 'V_TREE', 'VIEW',
           'CREATE OR REPLACE VIEW "HR"."V_TREE" AS SELECT "ID", "LIMIT",'
           || ' LEVEL AS "Depth" FROM "HR"."MixedDept"'
           || ' START WITH "LIMIT" / 2 > 1 CONNECT BY PRIOR "ID" = "LIMIT"',
           1, 'full');
        """
    )
    conn.commit()
    conn.close()
    return db


def test_paritas_writes_quoted_names_in_their_oracle_spelling(
    names_db: Path,
) -> None:
    # Measured on a Paritas server: a table created as "order" is not
    # found by "ORDER", the spelling an application written for Oracle
    # sends, and one created as "ORDER" is.
    result = convert_schema(names_db, Target.PARITAS)
    sql = result.sql
    assert 'CREATE TABLE "ORDER" (' in sql
    assert '    "LEFT" NUMBER(8,2)' in sql
    assert '    "note" VARCHAR2(20 BYTE)' in sql
    assert "    net NUMBER(10,2)" in sql
    assert 'ALTER TABLE "ORDER" ADD CONSTRAINT order_pk PRIMARY KEY (id);' in sql
    assert 'CREATE INDEX order_note_ix ON "ORDER" ("note");' in sql
    assert "COMMENT ON TABLE \"ORDER\" IS 'Sales orders';" in sql
    assert 'COMMENT ON COLUMN "ORDER"."note" IS \'Free text\';' in sql
    assert 'GRANT SELECT ON "ORDER" TO app_ro;' in sql
    assert 'CREATE TABLE "MixedDept" (' in sql
    assert '    "LIMIT" NUMBER(5)' in sql
    for wrong in ('"order"', '"left"', '"limit"', '"NOTE"', " note "):
        assert wrong not in sql
    assert not [r for r in result.residue if r.kind != "note"]


def test_paritas_views_spell_names_as_the_tables_do(names_db: Path) -> None:
    sql = convert_schema(names_db, Target.PARITAS).sql
    assert 'CREATE OR REPLACE VIEW v_order (\n  id,\n  "Share",\n  "LIMIT"\n)' in sql
    assert '  o."note"\nFROM "ORDER" AS o' in sql
    assert 'WITH RECURSIVE hierarchy (id, "LIMIT", "Depth", pgr_key) AS (' in sql
    assert '  SELECT c.id, c."LIMIT", h."Depth" + 1, c.id' in sql
    assert '  JOIN hierarchy AS h ON c."LIMIT" = h.pgr_key' in sql


def test_paritas_division_is_written_without_a_cast(names_db: Path) -> None:
    # Measured on a Paritas server: 7 / 2 is 3.5 for every numeric
    # type tried, and CAST(7.5 AS DECIMAL) is 8, so the cast that
    # PostgreSQL needs would round the numerator there.
    sql = convert_schema(names_db, Target.PARITAS).sql
    assert "    gross NUMBER GENERATED ALWAYS AS (net * (1 + rate / 100)) STORED" in sql
    assert 'ADD CONSTRAINT order_ck CHECK ("LEFT" / 2 > 0);' in sql
    assert 'CREATE INDEX order_half_ix ON "ORDER" ((net / 2));' in sql
    assert '  o.net / o."LEFT",' in sql
    assert "  o.rate / 100 < 1;" in sql
    assert '  WHERE "LIMIT" / 2 > 1' in sql
    assert "AS DECIMAL" not in sql
    assert "DOUBLE PRECISION" not in sql


def test_paritas_role_check_uses_the_stored_spelling(names_db: Path) -> None:
    # Measured on a Paritas server with its own login role: a quoted
    # upper-case role name finds the role stored in lower case, and
    # a quoted lower-case one does not.
    sql = convert_schema(names_db, Target.PARITAS).sql
    assert "WHERE rolname = 'app_ro') THEN\n    CREATE ROLE app_ro;" in sql
    assert "WHERE rolname = 'READER') THEN\n    CREATE ROLE \"reader\";" in sql
    assert 'GRANT SELECT ON "MixedDept" TO "reader";' in sql


def test_postgres_spelling_and_cast_are_as_before(names_db: Path) -> None:
    before = convert_schema(names_db).sql
    assert 'CREATE TABLE "order" (' in before
    assert '    "limit" integer' in before
    assert "    note varchar(20)" in before
    assert "(net * (1 + CAST(rate AS DECIMAL) / 100)) STORED" in before
    assert 'CREATE INDEX order_half_ix ON "order" ((CAST(net AS DECIMAL) / 2));' in (
        before
    )
    assert "WHERE rolname = 'reader') THEN\n    CREATE ROLE reader;" in before
    for wrong in ('"ORDER"', '"LIMIT"', '"LEFT"', '"note"'):
        assert wrong not in before
    # A Paritas conversion in between leaves nothing behind.
    convert_schema(names_db, Target.PARITAS)
    assert convert_schema(names_db).sql == before


@pytest.mark.parametrize(
    ("oracle", "paritas", "postgres"),
    [
        ("EMP", "emp", "emp"),
        ("ORDER", '"ORDER"', '"order"'),
        ("lower", '"lower"', "lower"),
        ("My Table", '"My Table"', '"My Table"'),
        ("A$B", '"A$B"', '"a$b"'),
        ("ROWNUM", '"ROWNUM"', "rownum"),
        ("LEVEL", "level", "level"),
        ("DATE", "date", "date"),
    ],
)
def test_ident_follows_the_target(oracle: str, paritas: str, postgres: str) -> None:
    assert ident(oracle) == postgres
    with writing_for(Target.PARITAS):
        assert ident(oracle) == paritas
    assert ident(oracle) == postgres


@pytest.mark.parametrize(
    "word",
    ["LEFT", "RIGHT", "FULL", "JOIN", "LIKE", "IS", "VALUES", "SYSDATE", "MINUS"],
)
def test_paritas_quotes_the_words_its_server_refuses_bare(word: str) -> None:
    # Each was refused unquoted, and taken quoted in upper case, as a
    # table name and as a column name on a Paritas server.
    with writing_for(Target.PARITAS):
        assert ident(word) == f'"{word}"'


def test_a_name_from_source_text_is_read_as_oracle_reads_it() -> None:
    with writing_for(Target.PARITAS):
        assert ident_written("emp") == "emp"
        assert ident_written("Emp") == "emp"
        assert ident_written('"emp"') == '"emp"'
        assert ident_written('"EMP"') == "emp"
        assert ident_written("order") == '"ORDER"'
    assert ident_written('"EMP"') == "emp"
    assert ident_written("emp") == "emp"


def test_stored_case_is_what_the_catalog_holds() -> None:
    with writing_for(Target.PARITAS):
        assert stored_case("APP") == "app"
        assert stored_case("app") == "APP"
        assert stored_case("App") == "App"
    assert stored_case("APP") == "app"
    assert stored_case("App") == "App"


_PAY_SPEC = """PACKAGE hr.pay AS
  g_calls NUMBER := 0;
  FUNCTION net(p_gross NUMBER) RETURN NUMBER;
END pay;
"""
_PAY_BODY = """PACKAGE BODY "HR"."PAY" AS
  FUNCTION net(p_gross NUMBER) RETURN NUMBER IS
  BEGIN
    g_calls := g_calls + 1;
    RETURN p_gross * 0.8;
  END net;
END pay;
"""
_SECRET_SPEC = "PACKAGE secret_pkg wrapped \na000000\n1\nabcd\n"
_T_ADDR = "TYPE t_addr AS OBJECT (city VARCHAR2(30), zip VARCHAR2(10))\n"
_T_TAGS = "TYPE t_tags AS VARRAY(5) OF VARCHAR2(10)\n"
# Named to sort ahead of the type it is built on.
_A_PERSON = """TYPE a_person AS OBJECT (
  name VARCHAR2(30),
  addr t_addr,
  MEMBER FUNCTION label RETURN VARCHAR2
)
"""
_A_PERSON_BODY = """TYPE BODY a_person AS
  MEMBER FUNCTION label RETURN VARCHAR2 IS
  BEGIN
    RETURN self.name || ' of ' || self.addr.city;
  END;
END;
"""
_T_OLD = """TYPE t_old AS OBJECT
  (id NUMBER(2))
  NOT FINAL
ALTER TYPE t_old
 ADD ATTRIBUTE (parent_id NUMBER(2)) CASCADE
"""
_T_OLD_USER = "TYPE t_old_user AS OBJECT (old t_old)\n"
_ACCT_AUD = """TRIGGER "HR"."ACCT_AUD"
AFTER INSERT ON hr.acct
FOR EACH ROW
DECLARE
  PRAGMA AUTONOMOUS_TRANSACTION;
BEGIN
  INSERT INTO acct_log VALUES (:new.id, 'on hr.acct');
  COMMIT;
END;
"""
_ACCT_OFF = """TRIGGER acct_off
BEFORE DELETE ON acct
DECLARE
  PRAGMA AUTONOMOUS_TRANSACTION;
BEGIN
  INSERT INTO acct_log VALUES (0, 'del');
  COMMIT;
END;
"""
_NET_OF = """FUNCTION net_of(p NUMBER) RETURN NUMBER IS
BEGIN
  RETURN pay.net(p);
END;
"""


@pytest.fixture
def kept_db(tmp_path: Path) -> Path:
    from pgrecon.inventory.loader import _analyze_plsql

    db = tmp_path / "inv.db"
    conn = open_db(db)
    conn.executescript(
        """
        INSERT INTO tables (owner, table_name, temporary) VALUES
          ('HR', 'ACCT', 'N'), ('HR', 'ACCT_LOG', 'N'), ('HR', 'CUST', 'N'),
          ('HR', 'WORK_ROWS', 'Y');
        INSERT INTO columns
          (owner, table_name, column_name, position, data_type,
           data_length, data_precision, data_scale, nullable,
           char_length, char_used) VALUES
          ('HR', 'ACCT', 'ID',  1, 'NUMBER', 22, 6, 0, 'N', 0, NULL),
          ('HR', 'ACCT_LOG', 'ID',  1, 'NUMBER', 22, 6, 0, 'Y', 0, NULL),
          ('HR', 'ACCT_LOG', 'NOTE', 2, 'VARCHAR2', 40, NULL, NULL, 'Y', 40, 'B'),
          ('HR', 'CUST', 'ID',   1, 'NUMBER', 22, 6, 0, 'N', 0, NULL),
          ('HR', 'CUST', 'ADDR', 2, 'T_ADDR', 1, NULL, NULL, 'Y', 0, NULL),
          ('HR', 'CUST', 'TAGS', 3, 'T_TAGS', 1, NULL, NULL, 'Y', 0, NULL),
          ('HR', 'CUST', 'OLD',  4, 'T_OLD', 1, NULL, NULL, 'Y', 0, NULL),
          ('HR', 'WORK_ROWS', 'ID', 1, 'NUMBER', 22, 6, 0, 'Y', 0, NULL);
        INSERT INTO triggers VALUES
          ('HR', 'ACCT_AUD', 'AFTER EACH ROW', 'INSERT', 'ACCT', 'ENABLED'),
          ('HR', 'ACCT_OFF', 'BEFORE STATEMENT', 'DELETE', 'ACCT', 'DISABLED');
        INSERT INTO dependencies VALUES
          ('HR', 'A_PERSON', 'TYPE', 'HR', 'T_ADDR', 'TYPE'),
          ('HR', 'T_OLD_USER', 'TYPE', 'HR', 'T_OLD', 'TYPE'),
          ('HR', 'NET_OF', 'FUNCTION', 'HR', 'PAY', 'PACKAGE');
        """
    )
    units = [
        ("PAY", "PACKAGE", _PAY_SPEC),
        ("PAY", "PACKAGE BODY", _PAY_BODY),
        ("SECRET_PKG", "PACKAGE", _SECRET_SPEC),
        ("T_ADDR", "TYPE", _T_ADDR),
        ("T_TAGS", "TYPE", _T_TAGS),
        ("A_PERSON", "TYPE", _A_PERSON),
        ("A_PERSON", "TYPE BODY", _A_PERSON_BODY),
        ("T_OLD", "TYPE", _T_OLD),
        ("T_OLD_USER", "TYPE", _T_OLD_USER),
        ("ACCT_AUD", "TRIGGER", _ACCT_AUD),
        ("ACCT_OFF", "TRIGGER", _ACCT_OFF),
        ("NET_OF", "FUNCTION", _NET_OF),
    ]
    for name, otype, text in units:
        conn.execute(
            "INSERT INTO objects (owner, name, type, status)"
            " VALUES ('HR', ?, ?, 'VALID')",
            (name, otype),
        )
        for i, line in enumerate(text.splitlines(keepends=True), start=1):
            conn.execute(
                "INSERT INTO source (owner, name, type, line, text)"
                " VALUES ('HR', ?, ?, ?, ?)",
                (name, otype, i, line),
            )
    _analyze_plsql(conn)
    conn.commit()
    conn.close()
    return db


def _reasons(result: object, name: str) -> list[str]:
    return [r.reason for r in result.residue if r.object_name == name]  # type: ignore[attr-defined]


def test_paritas_keeps_a_package_as_oracle_wrote_it(kept_db: Path) -> None:
    # Measured on a development build of Paritas, December 2026: a
    # package specification and body in Oracle's own words, each closed
    # by a line holding a slash, are created and keep session state.
    result = convert_schema(kept_db, Target.PARITAS)
    spec = (
        "CREATE OR REPLACE PACKAGE pay AS\n"
        "  g_calls NUMBER := 0;\n"
        "  FUNCTION net(p_gross NUMBER) RETURN NUMBER;\n"
        "END pay;\n/\n"
    )
    body = 'CREATE OR REPLACE PACKAGE BODY "PAY" AS\n  FUNCTION net('
    assert spec in result.sql
    assert body in result.sql
    assert "    RETURN p_gross * 0.8;\n  END net;\nEND pay;\n/\n" in result.sql
    assert result.sql.index(spec) < result.sql.index(body)
    assert result.sql.index("CREATE TABLE acct ") < result.sql.index(spec)
    assert result.packages == 1
    assert _reasons(result, "PAY") == []
    # A wrapped unit has no words to keep.
    assert _reasons(result, "SECRET_PKG") == [
        "its source is wrapped; the server needs the readable source"
    ]
    assert "secret_pkg" not in result.sql
    # A caller is not rewritten yet, and is told why in this target's
    # terms.
    assert _reasons(result, "NET_OF") == [
        "calls into package PAY, which is kept as Oracle wrote it;"
        " its callers are not converted yet (line 3);"
        " calls into package PAY, which is kept as Oracle wrote it;"
        " its callers are not converted yet"
    ]


def test_paritas_keeps_object_types_as_oracle_wrote_them(kept_db: Path) -> None:
    # Measured on a development build of Paritas, December 2026: object
    # types, varrays and nested table types are created from Oracle's
    # statement, a type body too, and a table column may be of one.
    result = convert_schema(kept_db, Target.PARITAS)
    addr = (
        "CREATE OR REPLACE TYPE t_addr AS OBJECT"
        " (city VARCHAR2(30), zip VARCHAR2(10))\n/\n"
    )
    person = "CREATE OR REPLACE TYPE a_person AS OBJECT (\n"
    body = "CREATE OR REPLACE TYPE BODY a_person AS\n"
    for statement in (addr, person, body):
        assert statement in result.sql
    assert "CREATE OR REPLACE TYPE t_tags AS VARRAY(5) OF VARCHAR2(10)\n/\n" in (
        result.sql
    )
    # A type goes out after the type it is built on, whatever the names,
    # ahead of the tables, and its body after every specification.
    sql = result.sql
    assert sql.index(addr) < sql.index(person) < sql.index("CREATE TABLE cust (")
    assert sql.index("CREATE OR REPLACE PACKAGE pay") < sql.index(body)
    assert "    addr t_addr,\n    tags t_tags\n" in sql
    assert result.types == 3
    # A type changed by ALTER TYPE holds more than one statement, so it
    # is left to a person, and so is what is built on it.
    assert _reasons(result, "T_OLD") == [
        "it was changed by ALTER TYPE after it was created, so its source"
        " holds more than one statement; write the present definition by hand"
    ]
    assert _reasons(result, "T_OLD_USER") == ["it uses type T_OLD, which was not kept"]
    assert "t_old" not in sql.lower()
    assert [r.kind for r in result.residue if r.object_name == "CUST.OLD"] == ["column"]


def test_paritas_keeps_an_autonomous_trigger_as_oracle_wrote_it(
    kept_db: Path,
) -> None:
    # The Oracle form of a trigger was measured on a development build
    # of Paritas, December 2026; that build did not run the pragma, so
    # the autonomous part is not measured.
    result = convert_schema(kept_db, Target.PARITAS)
    trigger = (
        'CREATE OR REPLACE TRIGGER "ACCT_AUD"\n'
        "AFTER INSERT ON acct\n"
        "FOR EACH ROW\n"
        "DECLARE\n"
        "  PRAGMA AUTONOMOUS_TRANSACTION;\n"
        "BEGIN\n"
        "  INSERT INTO acct_log VALUES (:new.id, 'on hr.acct');\n"
        "  COMMIT;\n"
        "END;\n/\n"
    )
    assert trigger in result.sql
    assert _reasons(result, "ACCT_AUD") == [
        "kept as Oracle wrote it, autonomous transaction included;"
        " check that the server build runs the pragma in a trigger"
    ]
    # A disabled trigger is created and then switched off.
    assert (
        "INSERT INTO acct_log VALUES (0, 'del');\n  COMMIT;\nEND;\n/\n"
        "ALTER TABLE acct DISABLE TRIGGER acct_off;\n"
    ) in result.sql
    assert result.triggers == 2


def test_paritas_global_temporary_table_stays_a_plain_table(kept_db: Path) -> None:
    # Measured on a development build of Paritas, December 2026: CREATE
    # GLOBAL TEMPORARY TABLE ... ON COMMIT DELETE ROWS is taken with
    # "WARNING:  GLOBAL is deprecated in temporary table creation" and
    # a second session answers "relation ... does not exist". Keeping
    # the statement would leave no table behind, so it is not kept.
    result = convert_schema(kept_db, Target.PARITAS)
    assert "CREATE TABLE work_rows (\n    id NUMBER(6)\n);" in result.sql
    assert "TEMPORARY" not in result.sql.upper()
    assert _reasons(result, "WORK_ROWS") == [
        "global temporary table emitted as a plain table: the server takes"
        " CREATE GLOBAL TEMPORARY TABLE but the table it makes is gone when"
        " the session that created it ends, so the definition would not"
        " outlive the script; per-session rows need a redesign"
    ]


def test_postgres_still_declines_what_paritas_keeps(kept_db: Path) -> None:
    before = convert_schema(kept_db)
    assert "PACKAGE" not in before.sql
    assert "CREATE OR REPLACE TYPE" not in before.sql
    assert "AUTONOMOUS" not in before.sql
    assert (before.packages, before.types, before.triggers) == (0, 0, 0)
    assert _reasons(before, "PAY") == [
        "packages carry session state, overloads, and initialization;"
        " flattening them is a redesign, not a mechanical rewrite"
    ]
    assert _reasons(before, "T_ADDR") == [
        "object types have no mechanical counterpart; redesign as tables and functions"
    ]
    assert _reasons(before, "ACCT_AUD") == [
        "runs an autonomous transaction; redesign with dblink or a queue (line 5)"
    ]
    assert _reasons(before, "WORK_ROWS") == [
        "global temporary table emitted as a plain table; per-session"
        " semantics need pgtt or a redesign"
    ]
    assert _reasons(before, "NET_OF") == [
        "calls into package PAY; flatten the package first (line 3);"
        " calls into package PAY; flatten the package first"
    ]
    assert [r.kind for r in before.residue if r.object_name == "CUST.ADDR"] == [
        "column"
    ]
    convert_schema(kept_db, Target.PARITAS)
    assert convert_schema(kept_db) == before


def test_cli_counts_what_was_kept(kept_db: Path, tmp_path: Path) -> None:
    args = _convert_args(kept_db, tmp_path)
    kept = runner.invoke(app, [*args, "--target", "paritas"])
    assert kept.exit_code == 0
    assert "Kept as Oracle wrote them: 1 packages, 3 object types" in kept.output
    plain = runner.invoke(app, args)
    assert plain.exit_code == 0
    assert "Kept as Oracle wrote them" not in plain.output


# What a cast of each value to NUMBER answered. The Paritas column was
# measured on a development build of Paritas, December 2026, through a
# view that holds the cast as the converter writes it. Oracle 21c
# answers 7.5 for the first; its other answers are not measured, so
# none is written here.
_NUMBER_CASTS = [
    ("7.5", "7.5"),
    ("-7.5", "-7.5"),
    ("0.5", "0.5"),
    (
        "12345678901234567890123456789012345678",
        "12345678901234567890123456789012345678",
    ),
    ("NULL", "NULL"),
]


def _cast_db(tmp_path: Path, value: str) -> Path:
    db = tmp_path / "inv.db"
    conn = open_db(db)
    conn.executescript(
        """
        INSERT INTO objects (owner, name, type) VALUES
          ('HR', 'PRICE', 'TABLE'), ('HR', 'V_CAST', 'VIEW'),
          ('HR', 'V_PRICE', 'VIEW');
        INSERT INTO tables (owner, table_name, temporary) VALUES
          ('HR', 'PRICE', 'N');
        INSERT INTO columns
          (owner, table_name, column_name, position, data_type,
           data_length, data_precision, data_scale, nullable,
           char_length, char_used) VALUES
          ('HR', 'PRICE', 'ID',  1, 'NUMBER',   22, 10, 0, 'N', 0, NULL),
          ('HR', 'PRICE', 'NET', 2, 'NUMBER',   22, 10, 2, 'Y', 0, NULL),
          ('HR', 'PRICE', 'TAG', 3, 'VARCHAR2', 20, NULL, NULL, 'Y', 20, 'B');
        INSERT INTO constraints (owner, constraint_name, table_name, type) VALUES
          ('HR', 'PRICE_CK', 'PRICE', 'C');
        INSERT INTO check_conditions
          (owner, constraint_name, condition, truncated)
          VALUES ('HR', 'PRICE_CK', 'CAST("NET" AS NUMBER) > 0.5', 0);
        INSERT INTO indexes (owner, index_name, table_name, index_type,
                             uniqueness, generated) VALUES
          ('HR', 'PRICE_NET_IX', 'PRICE', 'FUNCTION-BASED NORMAL',
           'NONUNIQUE', 'N');
        INSERT INTO index_columns (owner, index_name, column_name, position)
          VALUES ('HR', 'PRICE_NET_IX', 'SYS_NC00004$', 1);
        INSERT INTO index_expressions
          (owner, index_name, position, expression, truncated)
          VALUES ('HR', 'PRICE_NET_IX', 1, 'CAST("NET" AS number)', 0);
        INSERT INTO ddl (owner, name, type, ddl, parse_ok, parse_quality) VALUES
          ('HR', 'V_PRICE', 'VIEW',
           'CREATE OR REPLACE VIEW "HR"."V_PRICE" ("WHOLE", "STAR", "TWO",'
           || ' "PLAIN", "WORDS") AS SELECT CAST(p.net AS NUMBER),'
           || ' CAST(p.net AS NUMBER(*)), CAST(p.net AS NUMBER(10,2)),'
           || ' CAST(p.net AS DECIMAL), ''CAST(x AS NUMBER)'''
           || ' FROM "HR"."PRICE" p', 1, 'full');
        """
    )
    conn.execute(
        "INSERT INTO ddl (owner, name, type, ddl, parse_ok, parse_quality)"
        " VALUES ('HR', 'V_CAST', 'VIEW', ?, 1, 'full')",
        (
            'CREATE OR REPLACE VIEW "HR"."V_CAST" ("ID", "N") AS'
            f' SELECT p.id, CAST({value} AS NUMBER) FROM "HR"."PRICE" p',
        ),
    )
    conn.commit()
    conn.close()
    return db


@pytest.mark.parametrize(("value", "on_paritas"), _NUMBER_CASTS)
def test_paritas_cast_to_number_keeps_the_value_whole(
    tmp_path: Path, value: str, on_paritas: str
) -> None:
    # NUMBER without digits holds any number as it is. Written as
    # DECIMAL, the PostgreSQL spelling, a Paritas server reads a whole
    # number type: measured there, CAST(7.5 AS DECIMAL) is 8,
    # CAST(-7.5 AS DECIMAL) is -8 and CAST(0.5 AS DECIMAL) is 1.
    db = _cast_db(tmp_path, value)
    sql = convert_schema(db, Target.PARITAS).sql
    assert f"  CAST({value} AS NUMBER)\nFROM price AS p;" in sql
    # The cast is the same statement the measurement ran, so what the
    # view answers is the value itself.
    assert on_paritas == value
    plain = convert_schema(db).sql
    assert f"  CAST({value} AS DECIMAL)\nFROM price AS p;" in plain


def test_paritas_keeps_number_wherever_an_expression_is_written(
    tmp_path: Path,
) -> None:
    db = _cast_db(tmp_path, "7.5")
    result = convert_schema(db, Target.PARITAS)
    sql = result.sql
    assert "CHECK (CAST(net AS NUMBER) > 0.5)" in sql
    assert "CREATE INDEX price_net_ix ON price ((CAST(net AS NUMBER)));" in sql
    # NUMBER(*) has no digits either; a NUMBER with digits and the
    # words DECIMAL and NUMERIC are written as before, and the word
    # inside a string literal is not a type.
    assert (
        "  CAST(p.net AS NUMBER),\n"
        "  CAST(p.net AS NUMBER),\n"
        "  CAST(p.net AS DECIMAL(10, 2)),\n"
        "  CAST(p.net AS DECIMAL),\n"
        "  'CAST(x AS NUMBER)'\n"
    ) in sql
    assert "PGRECON" not in sql
    assert not [r for r in result.residue if r.kind != "note"]


def test_postgres_cast_to_number_is_unchanged(tmp_path: Path) -> None:
    db = _cast_db(tmp_path, "7.5")
    sql = convert_schema(db).sql
    assert "CHECK (CAST(net AS DECIMAL) > 0.5)" in sql
    assert "CREATE INDEX price_net_ix ON price ((CAST(net AS DECIMAL)));" in sql
    assert (
        "  CAST(p.net AS DECIMAL),\n"
        "  CAST(p.net AS DECIMAL(*)),\n"
        "  CAST(p.net AS DECIMAL(10, 2)),\n"
        "  CAST(p.net AS DECIMAL),\n"
        "  'CAST(x AS NUMBER)'\n"
    ) in sql
    assert "AS NUMBER)" not in sql.replace("'CAST(x AS NUMBER)'", "")


def test_a_text_that_fails_with_the_mark_is_parsed_as_it_was() -> None:
    from pgrecon.convert.identifiers import (
        _BARE_NUMBER,
        _mark_bare_number,
        parse_oracle,
        writing_for,
    )

    marked = _mark_bare_number("SELECT CAST(a AS NUMBER), 'NUMBER', \"NUMBER\" FROM t")
    assert marked == f"SELECT CAST(a AS {_BARE_NUMBER}), 'NUMBER', \"NUMBER\" FROM t"
    with writing_for(Target.PARITAS):
        # NUMBER where the parser takes no user-defined type name.
        trees = parse_oracle("SELECT NUMBER '7.5' FROM dual")
        assert trees and trees[0] is not None
        assert "PGRECON" not in trees[0].sql(dialect="oracle")


def _partitioned_db(
    tmp_path: Path,
    ptype: str,
    interval: str | None = None,
    *,
    key: str = "K",
    subtype: str = "NONE",
    parts: tuple[tuple[str, str | None], ...] = (("P1", "10"), ("DATA", "20")),
    subs: tuple[tuple[str, str, str | None], ...] = (),
) -> Path:
    """One table EV, partitioned by one column."""
    db = tmp_path / "inv.db"
    conn = open_db(db)
    conn.executescript(
        """
        INSERT INTO tables (owner, table_name, temporary) VALUES ('HR', 'EV', 'N');
        INSERT INTO columns
          (owner, table_name, column_name, position, data_type,
           data_length, data_precision, data_scale, nullable, char_length) VALUES
          ('HR', 'EV', 'ID', 1, 'NUMBER', 22, 10, 0, 'N', 0),
          ('HR', 'EV', 'K',  2, 'NUMBER', 22, 10, 0, 'N', 0),
          ('HR', 'EV', 'N',  3, 'NVARCHAR2', 20, NULL, NULL, 'Y', 10);
        INSERT INTO column_defaults
          (owner, table_name, column_name, default_text, virtual, truncated)
          VALUES ('HR', 'EV', 'ID', '"HR"."ISEQ$$_1".nextval', 'NO', 0);
        """
    )
    conn.execute(
        "INSERT INTO part_tables (owner, table_name, partitioning_type,"
        " subpartitioning_type, partition_count, interval)"
        " VALUES ('HR', 'EV', ?, ?, ?, ?)",
        (ptype, subtype, len(parts), interval),
    )
    for fact_table, column in (("part_key_columns", key), ("part_subkey_columns", "K")):
        conn.execute(
            f"INSERT INTO {fact_table} (owner, table_name, column_name, position)"
            " VALUES ('HR', 'EV', ?, 1)",
            (column,),
        )
    for i, (name, bound) in enumerate(parts, start=1):
        conn.execute(
            "INSERT INTO part_partitions (owner, table_name, partition_name,"
            " position, high_value, truncated) VALUES ('HR', 'EV', ?, ?, ?, 0)",
            (name, i, bound),
        )
    for i, (part, name, bound) in enumerate(subs, start=1):
        conn.execute(
            "INSERT INTO part_subpartitions (owner, table_name, partition_name,"
            " subpartition_name, position, high_value, truncated)"
            " VALUES ('HR', 'EV', ?, ?, ?, ?, 0)",
            (part, name, i, bound),
        )
    conn.commit()
    conn.close()
    return db


def test_paritas_keeps_the_interval_clause(tmp_path: Path) -> None:
    # The server makes the next partition itself, so the table is
    # written with Oracle's partition list and its INTERVAL.
    db = _partitioned_db(tmp_path, "RANGE", "10")
    result = convert_schema(db, Target.PARITAS)
    assert (
        ") PARTITION BY RANGE (k) INTERVAL (10) (\n"
        '    PARTITION "P1" VALUES LESS THAN (10),\n'
        '    PARTITION "DATA" VALUES LESS THAN (20)\n'
        ");\n" in result.sql
    )
    assert "PARTITION OF" not in result.sql
    assert result.partitions == 2
    assert not [r for r in result.residue if "pg_partman" in r.reason]
    plain = convert_schema(db)
    assert "CREATE TABLE ev_p1 PARTITION OF ev FOR VALUES" in plain.sql
    assert "INTERVAL" not in plain.sql
    assert [r for r in plain.residue if "pg_partman" in r.reason]


def test_paritas_keeps_the_dictionary_bound_of_an_interval_table(
    sales_db: Path,
) -> None:
    conn = sqlite3.connect(sales_db)
    conn.execute("UPDATE part_tables SET interval = 'NUMTOYMINTERVAL(1, ''MONTH'')'")
    conn.execute("DELETE FROM part_partitions WHERE partition_name = 'P_REST'")
    conn.commit()
    conn.close()
    sql = convert_schema(sales_db, Target.PARITAS).sql
    assert (
        ") PARTITION BY RANGE (sale_date)"
        " INTERVAL (NUMTOYMINTERVAL(1, 'MONTH')) (\n"
        "    PARTITION \"P_2024\" VALUES LESS THAN (TO_DATE(' 2025-01-01 00:00:00',"
        " 'SYYYY-MM-DD HH24:MI:SS', 'NLS_CALENDAR=GREGORIAN'))\n);" in sql
    )


def test_paritas_interval_table_with_subpartitions(tmp_path: Path) -> None:
    db = _partitioned_db(
        tmp_path,
        "RANGE",
        "10",
        subtype="LIST",
        parts=(("P1", "10"),),
        subs=(("P1", "S1", "1, 2"), ("P1", "S2", "DEFAULT")),
    )
    result = convert_schema(db, Target.PARITAS)
    assert (
        ") PARTITION BY RANGE (k) INTERVAL (10) SUBPARTITION BY LIST (k) (\n"
        '    PARTITION "P1" VALUES LESS THAN (10) (\n'
        '        SUBPARTITION "S1" VALUES (1, 2),\n'
        '        SUBPARTITION "S2" VALUES (DEFAULT)\n'
        "    )\n);" in result.sql
    )
    assert result.partitions == 3
    # The dump does not hold the subpartition template.
    assert any("one subpartition" in r for r in _reasons(result, "EV"))


def test_paritas_writes_hash_partitions_in_oracles_words(tmp_path: Path) -> None:
    # Oracle's placement of rows comes with Oracle's words only.
    db = _partitioned_db(tmp_path, "HASH", parts=(("H1", None), ("H2", None)))
    sql = convert_schema(db, Target.PARITAS).sql
    assert (
        ') PARTITION BY HASH (k) (\n    PARTITION "H1",\n    PARTITION "H2"\n);' in sql
    )
    assert "MODULUS 2, REMAINDER 1" in convert_schema(db).sql


@pytest.mark.parametrize(
    ("ptype", "interval", "key", "subtype", "reason"),
    [
        ("HASH", None, "ID", "NONE", "written as bigint"),
        ("HASH", None, "N", "NONE", "national character type"),
        ("HASH", None, "K", "LIST", "no subpartitions below hash"),
        ("RANGE", "10", "ID", "NONE", "the INTERVAL is lost"),
    ],
)
def test_paritas_falls_back_to_the_postgres_partition_form(
    tmp_path: Path,
    ptype: str,
    interval: str | None,
    key: str,
    subtype: str,
    reason: str,
) -> None:
    db = _partitioned_db(
        tmp_path,
        ptype,
        interval,
        key=key,
        subtype=subtype,
        parts=(("P1", "10"),),
        subs=(("P1", "S1", "1"),) if subtype != "NONE" else (),
    )
    result = convert_schema(db, Target.PARITAS)
    assert "CREATE TABLE ev_p1 PARTITION OF ev FOR VALUES" in result.sql
    reasons = _reasons(result, "EV")
    assert len(reasons) == 1
    assert "PostgreSQL's words" in reasons[0] and reason in reasons[0]


_ONE_SUB = (("P1", "S1", "1"),)


@pytest.mark.parametrize(
    ("subtype", "parts", "subs", "change", "fault"),
    [
        pytest.param(
            "NONE",
            (("P1", "10"), ("P2", "2")),
            (),
            "UPDATE part_partitions SET truncated = 1 WHERE position = 2",
            "bound of partition P2",
            id="bound cut off",
        ),
        pytest.param(
            "NONE", (("P1", None),), (), "", "bound of partition P1", id="no bound"
        ),
        pytest.param(
            "NONE", (), (), "", "bounds are not in this dump", id="no partitions"
        ),
        pytest.param(
            "LIST",
            (("P1", "10"),),
            _ONE_SUB,
            "UPDATE part_subpartitions SET truncated = 1",
            "bound of subpartition S1",
            id="subpartition bound cut off",
        ),
        pytest.param(
            "LIST",
            (("P1", "10"),),
            (),
            "",
            "subpartitions of P1 are not in the dump",
            id="no subpartitions",
        ),
        pytest.param(
            "NONE",
            (("P1", "10"),),
            (),
            "INSERT INTO column_defaults (owner, table_name, column_name,"
            " default_text, virtual, truncated)"
            " VALUES ('HR', 'EV', 'K', '\"ID\"+1', 'YES', 0)",
            "partition key K is a virtual column",
            id="virtual key",
        ),
        pytest.param(
            "NONE",
            (("P1", "10"),),
            (),
            "UPDATE part_key_columns SET column_name = 'GONE'",
            "partition key GONE was not converted",
            id="key not converted",
        ),
        pytest.param(
            "NONE",
            (("P1", "10"),),
            (),
            "DELETE FROM part_key_columns",
            "needs a hand-designed layout",
            id="no key",
        ),
    ],
)
def test_paritas_names_an_interval_lost_with_the_partitions(
    tmp_path: Path,
    subtype: str,
    parts: tuple[tuple[str, str | None], ...],
    subs: tuple[tuple[str, str, str | None], ...],
    change: str,
    fault: str,
) -> None:
    # The table is written without partitions. The residue names what
    # is at fault, and also the INTERVAL that went with it.
    db = _partitioned_db(
        tmp_path, "RANGE", "10", subtype=subtype, parts=parts, subs=subs
    )
    conn = sqlite3.connect(db)
    conn.execute(change)
    conn.commit()
    conn.close()
    result = convert_schema(db, Target.PARITAS)
    assert "INTERVAL" not in result.sql
    assert "PARTITION OF" not in result.sql
    reasons = _reasons(result, "EV")
    assert len([r for r in reasons if fault in r]) == 1
    assert len([r for r in reasons if r.startswith("INTERVAL (10) is not")]) == 1


@pytest.mark.parametrize(
    ("subtype", "change", "reason"),
    [
        ("HASH", "UPDATE part_subkey_columns SET column_name = 'N'", "national"),
        (
            "LIST",
            "INSERT INTO part_subkey_columns (owner, table_name, column_name,"
            " position) VALUES ('HR', 'EV', 'ID', 2)",
            "one key column for list",
        ),
    ],
)
def test_paritas_names_an_interval_lost_with_the_subpartition_key(
    tmp_path: Path, subtype: str, change: str, reason: str
) -> None:
    db = _partitioned_db(
        tmp_path,
        "RANGE",
        "10",
        subtype=subtype,
        parts=(("P1", "10"),),
        subs=_ONE_SUB,
    )
    conn = sqlite3.connect(db)
    conn.execute(change)
    conn.commit()
    conn.close()
    result = convert_schema(db, Target.PARITAS)
    assert "INTERVAL" not in result.sql
    (said,) = _reasons(result, "EV")
    assert reason in said and "the INTERVAL is lost" in said


def _units_db(tmp_path: Path, units: tuple[tuple[str, str, str], ...]) -> Path:
    from pgrecon.inventory.loader import _analyze_plsql

    db = tmp_path / "inv.db"
    conn = open_db(db)
    for name, otype, text in units:
        conn.execute(
            "INSERT INTO objects (owner, name, type, status)"
            " VALUES ('HR', ?, ?, 'VALID')",
            (name, otype),
        )
        for i, line in enumerate(text.splitlines(keepends=True), start=1):
            conn.execute(
                "INSERT INTO source (owner, name, type, line, text)"
                " VALUES ('HR', ?, ?, ?, ?)",
                (name, otype, i, line),
            )
    _analyze_plsql(conn)
    conn.commit()
    conn.close()
    return db


_WRITE_LOG = """PROCEDURE hr.write_log(p_text VARCHAR2) IS
  f UTL_FILE.FILE_TYPE;
BEGIN
  f := UTL_FILE.FOPEN('LOGS', 'a.log', 'a');
  UTL_FILE.PUT_LINE(f, p_text);
  UTL_FILE.FCLOSE(f);
END;
"""
_SHOW_ROWS = """PROCEDURE show_rows(p_c INTEGER) IS
BEGIN
  DBMS_SQL.RETURN_RESULT(p_c);
END;
"""
_TRY_SAVE = """PROCEDURE try_save(p_id NUMBER) IS
BEGIN
  INSERT INTO acct VALUES (p_id);
  COMMIT;
EXCEPTION
  WHEN OTHERS THEN
    ROLLBACK;
END;
"""
_SAVE_ONE = """PROCEDURE save_one(p_id NUMBER) IS
BEGIN
  INSERT INTO acct VALUES (p_id);
  COMMIT;
END;
"""
_NAME_OF = """FUNCTION name_of(p_id NUMBER) RETURN VARCHAR2 IS
  v VARCHAR2(10);
BEGIN
  SELECT name INTO v FROM acct WHERE id = p_id;
  RETURN v;
END;
"""
_ADD_ONE = """FUNCTION add_one(p NUMBER) RETURN NUMBER IS
BEGIN
  RETURN p + 1;
END;
"""


@pytest.fixture
def units_db(tmp_path: Path) -> Path:
    return _units_db(
        tmp_path,
        (
            ("WRITE_LOG", "PROCEDURE", _WRITE_LOG),
            ("SHOW_ROWS", "PROCEDURE", _SHOW_ROWS),
            ("TRY_SAVE", "PROCEDURE", _TRY_SAVE),
            ("SAVE_ONE", "PROCEDURE", _SAVE_ONE),
            ("NAME_OF", "FUNCTION", _NAME_OF),
            ("ADD_ONE", "FUNCTION", _ADD_ONE),
        ),
    )


def test_paritas_keeps_a_unit_that_calls_a_supplied_package(units_db: Path) -> None:
    result = convert_schema(units_db, Target.PARITAS)
    assert (
        "CREATE OR REPLACE PROCEDURE write_log(p_text VARCHAR2) IS\n"
        "  f UTL_FILE.FILE_TYPE;\n" in result.sql
    )
    assert "  UTL_FILE.FCLOSE(f);\nEND;\n/\n" in result.sql
    kept, needs = _reasons(result, "WRITE_LOG")
    assert "UTL_FILE.FOPEN" in kept and "which the server has" in kept
    assert "DIRECTORY" in needs
    # A member the server lacks stays with the reader, by its name.
    assert "show_rows" not in result.sql.lower()
    assert _reasons(result, "SHOW_ROWS") == [
        "calls DBMS_SQL.RETURN_RESULT, which the server does not run (line 3)"
    ]


def test_paritas_keeps_a_commit_beside_an_exception_handler(units_db: Path) -> None:
    result = convert_schema(units_db, Target.PARITAS)
    assert "CREATE OR REPLACE PROCEDURE try_save(p_id NUMBER) IS\n" in result.sql
    assert any("exception handler" in r for r in _reasons(result, "TRY_SAVE"))
    # Without a handler the PL/pgSQL form does the same work.
    save_one = result.sql[result.sql.index("save_one") :]
    assert "plpgsql" in save_one.split("COMMIT")[0]


def test_paritas_keeps_a_function_that_can_miss_its_row(units_db: Path) -> None:
    # From SQL the unhandled NO_DATA_FOUND of a function is NULL.
    result = convert_schema(units_db, Target.PARITAS)
    assert "CREATE OR REPLACE FUNCTION name_of(p_id NUMBER) RETURN VARCHAR2 IS\n" in (
        result.sql
    )
    assert any("NO_DATA_FOUND" in r for r in _reasons(result, "NAME_OF"))
    assert "FUNCTION add_one(p NUMBER) RETURN" not in result.sql


def test_postgres_units_do_not_change(units_db: Path) -> None:
    result = convert_schema(units_db)
    assert "INTO STRICT" in result.sql
    assert "\n/\n" not in result.sql
    assert any("by hand" in r for r in _reasons(result, "WRITE_LOG"))
