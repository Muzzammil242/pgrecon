"""The assessment report: grade, context, calibration, HTML, and CSV."""

import csv
import sqlite3
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pgrecon.assessment.data import _grade, build_context, write_findings_csv
from pgrecon.assessment.license import build_license_exposure
from pgrecon.assessment.profiles import PROFILES, apply_profile
from pgrecon.cli import app
from pgrecon.effort import estimate
from pgrecon.inventory import open_db
from pgrecon.rules.engine import run_rules

runner = CliRunner()


@pytest.fixture
def notes_db(tmp_path: Path) -> Path:
    db = tmp_path / "inv.db"
    conn = open_db(db)
    conn.execute(
        "INSERT INTO meta (key, value) VALUES ('schema', 'HR'),"
        " ('version', '19.0.0.0.0'), ('extracted_at', '2026-01-01')"
    )
    conn.execute(
        "INSERT INTO objects (owner, name, type, status) VALUES"
        " ('HR', 'NOTES', 'TABLE', 'VALID')"
    )
    conn.execute(
        "INSERT INTO tables (owner, table_name, num_rows, avg_row_len)"
        " VALUES ('HR', 'NOTES', 120000, 90)"
    )
    conn.execute(
        "INSERT INTO columns (owner, table_name, column_name, data_type)"
        " VALUES ('HR', 'NOTES', 'BODY', 'LONG')"
    )
    conn.commit()
    conn.close()
    return db


def _build(db: Path, *options: str) -> tuple[int, str]:
    result = runner.invoke(app, ["assessment", "--db", str(db), *options])
    return result.exit_code, result.output


def test_grade_boundaries() -> None:
    assert _grade(10.0)[0] == "A"
    assert _grade(30.0)[0] == "A"
    assert _grade(30.1)[0] == "B"
    assert _grade(120.0)[0] == "B"
    assert _grade(400.0)[0] == "C"
    assert _grade(400.1)[0] == "D"


def test_context_carries_findings_and_estate(notes_db: Path) -> None:
    context = build_context(notes_db, "Testco")
    assert context["schema"] == "HR"
    assert "R-TYPE-01" in [g.rule_id for g in context["groups"]]
    assert context["top_tables"][0] == ("NOTES", 120000)
    hotspots = context["hotspots"]
    assert hotspots and hotspots[0].owner == "HR"
    assert "(" in hotspots[0].drivers


def test_enterprise_profile_reprices_components(notes_db: Path) -> None:
    base = estimate(notes_db, run_rules(notes_db))
    calibrated = apply_profile(base, PROFILES["enterprise"])

    by_label_base = {c.label: c.person_days for c in base.components}
    by_label = {c.label: c.person_days for c in calibrated.components}
    # 200 default lines/day -> 120: volume grows by 5/3.
    assert by_label["PL/SQL porting by volume"] == round(
        by_label_base["PL/SQL porting by volume"] * (200.0 / 120.0), 1
    )
    assert by_label["baseline and environment"] == round(
        by_label_base["baseline and environment"] * 1.4, 1
    )
    # Remediation is untouched: a profile refines the estimate and
    # never contradicts it.
    assert by_label["finding remediation"] == round(
        by_label_base["finding remediation"], 1
    )
    assert calibrated.expected == round(calibrated.development * 1.9, 1)
    assert any("enterprise" in line for line in calibrated.assumptions)


def test_default_profile_agrees_with_the_estimate(notes_db: Path) -> None:
    # A profile prices the rounded components, so a tenth of a day of
    # rounding is all that may lie between the two.
    base = estimate(notes_db, run_rules(notes_db))
    same = apply_profile(base, PROFILES["default"])
    assert same.low == pytest.approx(base.low, abs=0.11)
    assert same.expected == pytest.approx(base.expected, abs=0.11)
    assert same.high == pytest.approx(base.high, abs=0.11)


def test_csv_carries_every_finding(notes_db: Path, tmp_path: Path) -> None:
    out = tmp_path / "all.csv"
    count = write_findings_csv(notes_db, out)
    with out.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == ["rule", "severity", "title", "object", "evidence"]
    assert len(rows) - 1 == count == len(run_rules(notes_db))


def test_unknown_profile_is_refused(notes_db: Path, tmp_path: Path) -> None:
    out = tmp_path / "x.html"
    code, output = _build(notes_db, "--out", str(out), "--profile", "cowboy")
    assert code == 2
    assert "cowboy" in output
    assert not out.exists()


def test_missing_jinja2_names_the_extra(
    notes_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "jinja2", None)
    out = tmp_path / "x.html"
    code, output = _build(notes_db, "--out", str(out))
    assert code == 1
    assert 'pip install "pgrecon[report]"' in output
    assert not out.exists()


def test_missing_playwright_names_the_extra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pgrecon.assessment.pdf import html_to_pdf
    from pgrecon.extras import MissingExtra

    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    with pytest.raises(MissingExtra, match=r"pgrecon\[pdf\]"):
        html_to_pdf("<p>x</p>", tmp_path / "x.pdf")


def test_existing_commands_do_not_import_the_extras() -> None:
    import subprocess

    code = (
        "import sys, pgrecon.cli;"
        "print([m for m in ('jinja2', 'playwright') if m in sys.modules])"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert done.stdout.strip() == "[]"


def test_report_is_written_as_html(notes_db: Path, tmp_path: Path) -> None:
    pytest.importorskip("jinja2")
    out = tmp_path / "r.html"
    code, output = _build(notes_db, "--client", "Testco", "--out", str(out))
    assert code == 0, output
    html = out.read_text(encoding="utf-8")
    assert "Testco" in html
    assert "migration grade" in html
    assert "LONG" in html
    assert "Appendix: findings detail" in html
    assert "Prepared by Tech Style" in html
    assert "Tech Style &middot; tech-style.co" in html
    assert (tmp_path / "r.findings.csv").exists()


def test_report_carries_another_author(notes_db: Path, tmp_path: Path) -> None:
    pytest.importorskip("jinja2")
    out = tmp_path / "r.html"
    code, output = _build(notes_db, "--out", str(out), "--prepared-by", "Acme Ltd")
    assert code == 0, output
    html = out.read_text(encoding="utf-8")
    assert "Prepared by Acme Ltd" in html
    assert "Tech Style" not in html
    assert "tech-style.co" not in html

    code, output = _build(
        notes_db,
        *("--out", str(out), "--prepared-by", "Acme Ltd", "--website", "acme.example"),
    )
    assert code == 0, output
    assert "Acme Ltd &middot; acme.example" in out.read_text(encoding="utf-8")


def test_report_escapes_text_from_the_dump(notes_db: Path, tmp_path: Path) -> None:
    pytest.importorskip("jinja2")
    conn = sqlite3.connect(notes_db)
    conn.execute("UPDATE meta SET value = '<b>HR</b>' WHERE key = 'schema'")
    conn.commit()
    conn.close()
    out = tmp_path / "r.html"
    code, output = _build(notes_db, "--client", "A <i> & Co", "--out", str(out))
    assert code == 0, output
    html = out.read_text(encoding="utf-8")
    assert "A &lt;i&gt; &amp; Co" in html
    assert "<b>HR</b>" not in html


def _with_license_facts(db: Path, banner: str) -> Path:
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO license_facts (key, value) VALUES (?, ?)",
        [
            ("banner", banner),
            ("cpu_count", "16"),
            ("num_cpu_cores", "16"),
            ("num_cpus", "32"),
        ],
    )
    conn.executemany(
        "INSERT INTO feature_usage"
        " (name, version, detected_usages, currently_used, last_usage)"
        " VALUES (?, ?, ?, ?, ?)",
        [
            ("Partitioning (user)", "19.0.0.0.0", 40, "TRUE", "2026-08-01"),
            ("AWR Report", "19.0.0.0.0", 12, "FALSE", "2025-11-02"),
            ("Job Scheduler", "19.0.0.0.0", 900, "TRUE", "2026-08-01"),
        ],
    )
    conn.commit()
    conn.close()
    return db


def test_license_exposure_maps_options_and_counts_processors(notes_db: Path) -> None:
    db = _with_license_facts(
        notes_db, "Oracle Database 19c Enterprise Edition Release 19.0.0.0.0"
    )
    lic = build_license_exposure(db)
    assert lic.available and lic.edition == "Enterprise"
    assert lic.cpu_cores == 16 and lic.processor_licenses == 8
    by_option = {o.option: o for o in lic.options}
    # Partitioning is in use now; AWR only historically; the scheduler
    # is a base feature and must not appear at all.
    assert by_option["Partitioning"].currently_used is True
    assert by_option["Diagnostics Pack"].currently_used is False
    assert "Job Scheduler" not in {o.feature for o in lic.options}
    assert lic.conflicts == ()


def test_license_conflict_fires_on_standard_edition(notes_db: Path) -> None:
    db = _with_license_facts(
        notes_db, "Oracle Database 19c Standard Edition 2 Release 19.0.0.0.0"
    )
    lic = build_license_exposure(db)
    assert lic.edition == "Standard 2"
    assert lic.processor_licenses is None
    assert len(lic.conflicts) == 1 and "Partitioning" in lic.conflicts[0]


def test_license_exposure_is_absent_without_facts(notes_db: Path) -> None:
    assert build_license_exposure(notes_db).available is False


def test_license_exposure_survives_an_older_inventory(notes_db: Path) -> None:
    conn = sqlite3.connect(notes_db)
    conn.executescript("DROP TABLE license_facts; DROP TABLE feature_usage;")
    conn.close()
    assert build_license_exposure(notes_db).available is False


def test_report_carries_the_license_section(notes_db: Path, tmp_path: Path) -> None:
    pytest.importorskip("jinja2")
    db = _with_license_facts(
        notes_db, "Oracle Database 19c Enterprise Edition Release 19.0.0.0.0"
    )
    out = tmp_path / "r.html"
    code, output = _build(db, "--out", str(out))
    assert code == 0, output
    html = out.read_text(encoding="utf-8")
    assert "License exposure" in html
    assert "Partitioning" in html
    assert "processor licenses" in html
    # The section states facts and never a price.
    assert "$" not in html.split("License exposure")[1].split("<h2>")[0]
