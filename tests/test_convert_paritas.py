from pathlib import Path

import pytest
from typer.testing import CliRunner

from pgrecon.cli import app
from pgrecon.convert import Target, classify_server, convert_schema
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
        ("NVARCHAR2", (100, None, None, 50, "C"), "VARCHAR2(50 CHAR)"),
        ("NVARCHAR2", (100, None, None), "VARCHAR2(50 CHAR)"),
        ("CHAR", (3, None, None, 3, "B"), "CHAR(3 BYTE)"),
        ("NCHAR", (6, None, None, 3, "C"), "CHAR(3 CHAR)"),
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
    assert "in bytes" in (map_paritas_type("NCHAR", 6, None, None, 3).note or "")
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
    assert "    label VARCHAR2(20 CHAR)" in result.sql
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
