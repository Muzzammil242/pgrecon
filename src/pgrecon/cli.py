"""Command-line interface."""

import json
import logging
import sqlite3
import sys
import textwrap
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Annotated

import typer

from pgrecon import __version__
from pgrecon.effort import estimate as build_estimate
from pgrecon.effort import person_months
from pgrecon.extract import needs_legacy, script_text
from pgrecon.inventory import load_dump
from pgrecon.rules import Rule, all_rules
from pgrecon.rules.engine import run_rules, summarize

# sqlglot logs a warning whenever exotic syntax makes it fall back to an
# opaque statement; the outcome is already recorded in the inventory, so
# the console noise helps nobody.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

_PARITAS_PRE_RELEASE = (
    "pgrecon: warning: the Paritas target is PRE-RELEASE. It is not part of"
    " a pgrecon release, its output may change, and it is not yet checked"
    " against Oracle 21c. See docs/paritas-target.md."
)

app = typer.Typer(
    help="Migration reconnaissance for PostgreSQL.",
    no_args_is_help=True,
    add_completion=False,
)


def _show_version(value: bool) -> None:
    if value:
        typer.echo(f"pgrecon {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_show_version,
            is_eager=True,
            help="Print the version and exit.",
        ),
    ] = False,
    verbose: Annotated[
        int,
        typer.Option(
            "--verbose",
            "-v",
            count=True,
            help="Log progress to stderr; repeat for debug detail.",
        ),
    ] = 0,
) -> None:
    # Logs go to stderr and never carry PL/SQL body text, so stdout
    # stays clean for reports and the log stays safe to share.
    logging.basicConfig(
        level=logging.WARNING - 10 * min(verbose, 2),
        stream=sys.stderr,
        format="%(levelname)s: %(message)s",
    )


@app.command()
def script(
    out: Annotated[
        Path, typer.Option(help="Where to write the extraction script.")
    ] = Path("pgrecon_extract.sql"),
    source_version: Annotated[
        str | None,
        typer.Option(
            "--source-version",
            help="Oracle version of the source, e.g. 9.2, 11.2, 19."
            " Picks the right script variant.",
        ),
    ] = None,
    legacy: Annotated[
        bool,
        typer.Option(
            "--legacy",
            help="Force the variant for Oracle 9.2-11.1 or old clients.",
        ),
    ] = False,
) -> None:
    """Write the offline SQL*Plus extraction script for the client DBA."""
    if source_version is not None:
        try:
            legacy = legacy or needs_legacy(source_version)
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
    if legacy and out.name == "pgrecon_extract.sql":
        out = out.with_name("pgrecon_extract_legacy.sql")
    out.write_text(script_text(legacy), encoding="ascii", newline="\n")
    typer.echo(f"Wrote {out}" + (" (legacy variant)" if legacy else ""))
    typer.echo("Run it as: sqlplus readonly_user@service @" + out.name + " SCHEMA")


@app.command()
def load(
    dump_dir: Annotated[
        Path,
        typer.Argument(exists=True, file_okay=False, help="Extraction dump folder."),
    ],
    db: Annotated[
        Path,
        typer.Option(
            help="Inventory database to create. Replaces the file if it already exists."
        ),
    ] = Path("inventory.db"),
    encoding: Annotated[
        str,
        typer.Option(
            help="Encoding of the dump files, e.g. cp949 for a Korean"
            " Windows client. Defaults to UTF-8."
        ),
    ] = "utf-8-sig",
) -> None:
    """Load an extraction dump into a local SQLite inventory."""
    counts = load_dump(dump_dir, db, encoding)
    width = max(len(name) for name in counts)
    for name, count in sorted(counts.items()):
        typer.echo(f"{name:<{width}}  {count}")
    typer.echo(f"Inventory written to {db}")


@app.command()
def report(
    db: Annotated[
        Path,
        typer.Option(exists=True, dir_okay=False, help="Inventory database."),
    ] = Path("inventory.db"),
    fmt: Annotated[
        str, typer.Option("--format", help="Output format: text or json.")
    ] = "text",
    remedies: Annotated[
        bool,
        typer.Option(
            "--remedies",
            help="Append each fired rule's remedy to the text report.",
        ),
    ] = False,
) -> None:
    """Run the assessment rules and print the findings."""
    findings = run_rules(db)
    summary = summarize(findings)
    by_id = {rule.id: rule for rule in all_rules()}
    fired = {f.rule_id: by_id[f.rule_id] for f in findings}

    if fmt == "json":
        payload = {
            "summary": summary,
            "findings": [asdict(f) for f in findings],
            "rules": {
                rule_id: _rule_meta(rule) for rule_id, rule in sorted(fired.items())
            },
        }
        typer.echo(json.dumps(payload, indent=2))
        return
    if fmt != "text":
        raise typer.BadParameter("format must be text or json")

    if not findings:
        typer.echo("No findings.")
        return
    widths = (
        max(len(f.severity.value) for f in findings),
        max(len(f.rule_id) for f in findings),
        max(len(f.name) for f in findings),
    )
    for f in findings:
        typer.echo(
            f"{f.severity.value:<{widths[0]}}  {f.rule_id:<{widths[1]}}"
            f"  {f.name:<{widths[2]}}  {f.detail}"
        )
    typer.echo("")
    parts = [f"{n} {sev}" for sev, n in summary["by_severity"].items()]
    typer.echo(
        f"{summary['findings']} findings ({', '.join(parts)});"
        f" effort points {summary['effort_points']}"
    )

    if remedies:
        counts = Counter(f.rule_id for f in findings)
        typer.echo("")
        typer.echo("Remedies:")
        for rule_id in dict.fromkeys(f.rule_id for f in findings):
            rule = fired[rule_id]
            n = counts[rule_id]
            tags = [rule.severity.value, f"{n} finding" + ("s" if n != 1 else "")]
            if rule.extension:
                tags.append(f"extension {rule.extension}")
            typer.echo("")
            typer.echo(f"{rule.id}  {rule.title}  [{', '.join(tags)}]")
            typer.echo(_wrap(rule.remedy))


def _rule_meta(rule: Rule) -> dict[str, object]:
    return {
        "title": rule.title,
        "category": rule.category,
        "severity": rule.severity.value,
        "effort": rule.effort,
        "remedy": rule.remedy,
        "extension": rule.extension,
    }


def _wrap(text: str) -> str:
    return textwrap.fill(text, width=76, initial_indent="  ", subsequent_indent="  ")


@app.command()
def estimate(
    db: Annotated[
        Path,
        typer.Option(exists=True, dir_okay=False, help="Inventory database."),
    ] = Path("inventory.db"),
    fmt: Annotated[
        str, typer.Option("--format", help="Output format: text or json.")
    ] = "text",
) -> None:
    """Estimate migration effort in person-days, as a range."""
    findings = run_rules(db)
    result = build_estimate(db, findings)

    if fmt == "json":
        payload = {
            "components": {c.label: c.person_days for c in result.components},
            "development_person_days": result.development,
            "person_days": {
                "low": result.low,
                "expected": result.expected,
                "high": result.high,
            },
            "person_months": {
                "low": person_months(result.low),
                "expected": person_months(result.expected),
                "high": person_months(result.high),
            },
            "assumptions": list(result.assumptions),
        }
        typer.echo(json.dumps(payload, indent=2))
        return
    if fmt != "text":
        raise typer.BadParameter("format must be text or json")

    typer.echo("Migration effort estimate (person-days)")
    typer.echo("")
    width = max(len(c.label) for c in result.components)
    for c in result.components:
        typer.echo(f"  {c.label:<{width}}  {c.person_days:8.1f}")
    typer.echo(f"  {'development subtotal':<{width}}  {result.development:8.1f}")
    typer.echo("")
    typer.echo("With testing and stabilization:")
    typer.echo(
        f"  low {result.low:.0f}, expected {result.expected:.0f},"
        f" high {result.high:.0f} person-days"
        f" ({person_months(result.low):.1f} to"
        f" {person_months(result.high):.1f} person-months)"
    )
    typer.echo("")
    typer.echo("Assumptions:")
    for line in result.assumptions:
        typer.echo(_wrap("- " + line))


@app.command()
def assessment(
    db: Annotated[
        Path,
        typer.Option(exists=True, dir_okay=False, help="Inventory database."),
    ] = Path("inventory.db"),
    out: Annotated[Path, typer.Option(help="Where to write the HTML report.")] = Path(
        "assessment-report.html"
    ),
    pdf: Annotated[
        Path | None,
        typer.Option(
            help="Also print the report to this PDF path (needs the pdf extra)."
        ),
    ] = None,
    client: Annotated[
        str, typer.Option(help="Client name printed on the cover.")
    ] = "Confidential client",
    profile: Annotated[
        str,
        typer.Option(help="Calibration profile: default, enterprise, or nimble."),
    ] = "default",
    prepared_by: Annotated[
        str | None,
        typer.Option(
            help="Name on the cover and in the footer. Defaults to Tech Style."
        ),
    ] = None,
    website: Annotated[
        str | None,
        typer.Option(help="Website in the footer, next to --prepared-by."),
    ] = None,
    ai: Annotated[
        bool,
        typer.Option(
            "--ai/--no-ai",
            help="Let a language model write the prose sections. Sends counts,"
            " rule titles, the grade, and the effort range to its API; needs"
            " the ai extra and an API key.",
        ),
    ] = False,
    redact_names: Annotated[
        bool,
        typer.Option(
            "--redact-names/--no-redact-names",
            help="Keep object names and the client name out of what --ai sends.",
        ),
    ] = True,
    model: Annotated[
        str | None,
        typer.Option(envvar="PGRECON_MODEL", help="Model that --ai asks."),
    ] = None,
) -> None:
    """Write the assessment as a graded HTML report, optionally a PDF.

    The complete findings list goes to a CSV file beside the report.
    Needs the report extra: pip install "pgrecon[report]".
    """
    from pgrecon.ai.client import AiUnavailable
    from pgrecon.assessment.data import write_findings_csv
    from pgrecon.assessment.profiles import PROFILES
    from pgrecon.assessment.render import PREPARED_BY, render_html
    from pgrecon.extras import MissingExtra

    if profile not in PROFILES:
        raise typer.BadParameter(
            f"unknown profile {profile!r}; choose from {', '.join(PROFILES)}",
            param_hint="--profile",
        )
    narrate = None
    if ai:
        from functools import partial

        from pgrecon.ai.client import MODEL
        from pgrecon.ai.narrative import generate_narrative

        narrate = partial(
            generate_narrative, redact_names=redact_names, model=model or MODEL
        )
    try:
        html = render_html(
            db,
            client,
            profile=profile,
            prepared_by=PREPARED_BY if prepared_by is None else prepared_by,
            website=website,
            narrate=narrate,
        )
        out.write_text(html, encoding="utf-8")
        typer.echo(f"Wrote {out}")
        csv_path = out.parent / (out.stem + ".findings.csv")
        count = write_findings_csv(db, csv_path)
        typer.echo(f"Wrote {csv_path} ({count} findings)")
        if pdf is not None:
            from pgrecon.assessment.pdf import html_to_pdf

            html_to_pdf(html, pdf)
            typer.echo(f"Wrote {pdf}")
    except (MissingExtra, AiUnavailable) as exc:
        typer.echo(f"pgrecon: {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command()
def convert(
    db: Annotated[
        Path,
        typer.Option(exists=True, dir_okay=False, help="Inventory database."),
    ] = Path("inventory.db"),
    out: Annotated[
        Path, typer.Option(help="Where to write the PostgreSQL schema DDL.")
    ] = Path("schema_pg.sql"),
    residue: Annotated[
        Path,
        typer.Option(help="Where to write the residue report."),
    ] = Path("schema_residue.txt"),
    target: Annotated[
        str | None,
        typer.Option(
            help="Kind of server the DDL is for: postgres or paritas."
            " Defaults to postgres, or to what --server-version shows."
            " paritas is PRE-RELEASE: not part of a pgrecon release, its"
            " output may change, and it is not yet checked against Oracle"
            " 21c; see docs/paritas-target.md."
        ),
    ] = None,
    server_version: Annotated[
        str | None,
        typer.Option(
            help="What 'select version()' returns on the target server;"
            " pgrecon checks it against --target without connecting."
        ),
    ] = None,
) -> None:
    """Convert schema structure to PostgreSQL DDL, offline.

    Tables, columns, keys, checks, and foreign keys come from the
    inventory's dictionary facts. Everything the converter cannot
    port faithfully lands in the residue report instead of the DDL.
    """
    from pgrecon.convert import (
        Target,
        classify_server,
        convert_schema,
        residue_report,
    )

    kind = None
    if target is not None:
        try:
            kind = Target(target.lower())
        except ValueError:
            raise typer.BadParameter(
                f"{target!r} is not a target; choose postgres or paritas",
                param_hint="--target",
            ) from None
    if server_version is not None:
        seen = classify_server(server_version)
        if seen is None:
            raise typer.BadParameter(
                "not the version text of a PostgreSQL or Paritas server",
                param_hint="--server-version",
            )
        if kind is not None and kind is not seen:
            raise typer.BadParameter(
                f"the server is {seen.value}, but --target says {kind.value}",
                param_hint="--server-version",
            )
        kind = seen
    kind = kind or Target.POSTGRES
    if kind is Target.PARITAS:
        # On stderr, so what is written to the files and to stdout is
        # the same with and without the warning.
        typer.echo(_PARITAS_PRE_RELEASE, err=True)
    result = convert_schema(db, kind)
    out.write_text(result.sql, encoding="utf-8", newline="\n")
    residue.write_text(residue_report(result.residue), encoding="utf-8", newline="\n")
    typer.echo(
        f"Wrote {out} ({result.tables} tables, {result.partitions} partition"
        f" children, {result.constraints} constraints, {result.indexes} indexes,"
        f" {result.views} views, {result.mviews} materialized views,"
        f" {result.sequences} sequences,"
        f" {result.synonyms} synonyms, {result.db_links} db links,"
        f" {result.routines} routines, {result.triggers} triggers)"
    )
    if kind is Target.PARITAS:
        typer.echo(
            f"Kept as Oracle wrote them: {result.packages} packages,"
            f" {result.types} object types"
        )
    typer.echo(f"Wrote {residue} ({len(result.residue)} residue items)")


@app.command()
def flatten(
    db: Annotated[
        Path,
        typer.Option(exists=True, dir_okay=False, help="Inventory database."),
    ] = Path("inventory.db"),
    out: Annotated[
        Path, typer.Option(help="Where to write the flattened package DDL.")
    ] = Path("packages.sql"),
    residue: Annotated[
        Path, typer.Option(help="Where to write the residue report.")
    ] = Path("packages_residue.txt"),
) -> None:
    """Flatten Oracle packages to PostgreSQL schemas, offline.

    Members convert through the same mechanical rewriter as standalone
    code; package state becomes typed session settings behind
    generated getters and setters with guaranteed initialization.
    Everything unprovable lands in the residue report by member.
    """
    from pgrecon.convert import residue_report
    from pgrecon.flatten import flatten_packages

    result = flatten_packages(db)
    out.write_text(result.sql, encoding="utf-8", newline="\n")
    residue.write_text(residue_report(result.residue), encoding="utf-8", newline="\n")
    typer.echo(
        f"Wrote {out} ({result.packages} packages, {result.members} members,"
        f" {result.state_vars} state variables)"
    )
    typer.echo(f"Wrote {residue} ({len(result.residue)} residue items)")


@app.command()
def draft(
    db: Annotated[
        Path,
        typer.Option(exists=True, dir_okay=False, help="Inventory database."),
    ] = Path("inventory.db"),
    out_dir: Annotated[
        Path, typer.Option(help="Directory for the draft files and report.")
    ] = Path("drafts"),
    model: Annotated[
        str | None,
        typer.Option(envvar="PGRECON_MODEL", help="Model for the rewrites."),
    ] = None,
    max_items: Annotated[
        int, typer.Option(min=1, help="Most residue items to draft in one run.")
    ] = 5,
) -> None:
    """Draft rewrites for residue items with a language model.

    This command SENDS the selected objects' Oracle source to the
    model's API; it needs the draft extra and an API key. Drafts are
    review material, never converted output: they land in their own
    directory with a report. PostgreSQL's parser reads each one and
    never runs it. Parsed means well formed, nothing more: names,
    types, and behavior are not checked. A draft the parser could not
    read whole is marked unchecked and gets no .sql file.
    """
    from pgrecon.ai.client import MODEL, AiUnavailable
    from pgrecon.ai.drafts import draft_items
    from pgrecon.ai.gate import NOT_PROVEN
    from pgrecon.extras import MissingExtra

    try:
        drafts, spent = draft_items(
            db, out_dir, model=model or MODEL, max_items=max_items
        )
    except (MissingExtra, AiUnavailable) as exc:
        typer.echo(f"pgrecon: {exc}", err=True)
        raise typer.Exit(1) from None
    by_status: dict[str, int] = {}
    for d in drafts:
        by_status[d.status] = by_status.get(d.status, 0) + 1
    summary = ", ".join(f"{n} {s}" for s, n in sorted(by_status.items()))
    typer.echo(f"Drafted {len(drafts)} items ({summary}); tokens spent {spent}")
    typer.echo(f"Wrote {out_dir / 'drafts_report.txt'}")
    typer.echo(NOT_PROVEN)


@app.command()
def runbook(
    db: Annotated[
        Path,
        typer.Option(exists=True, dir_okay=False, help="Inventory database."),
    ] = Path("inventory.db"),
    out_dir: Annotated[
        Path,
        typer.Option(help="Directory for the runbook artifacts."),
    ] = Path("runbook"),
) -> None:
    """Generate the data-movement runbook, offline.

    pgrecon does not move rows; it writes the artifacts the move
    needs: a data-only mover configuration, row-count and spot-sum
    validation SQL for both engines, the post-load sequence and
    materialized view steps, and the cutover checklist.
    """
    from pgrecon.runbook import write_runbook

    for name in write_runbook(db, out_dir):
        typer.echo(f"Wrote {out_dir / name}")


@app.command()
def explain(
    rule_id: Annotated[
        str | None,
        typer.Argument(help="Rule id, e.g. R-SRC-18. Omit to list the catalog."),
    ] = None,
) -> None:
    """Show one rule's remedy, or list the whole catalog."""
    rules = all_rules()
    if rule_id is None:
        width = max(len(rule.id) for rule in rules)
        for rule in sorted(rules, key=lambda r: r.id):
            typer.echo(f"{rule.id:<{width}}  {rule.severity.value:<7}  {rule.title}")
        typer.echo("")
        typer.echo(f"{len(rules)} rules")
        return
    match = {rule.id: rule for rule in rules}.get(rule_id.upper())
    if match is None:
        raise typer.BadParameter(f"unknown rule id: {rule_id}")
    typer.echo(f"{match.id}: {match.title}")
    line = (
        f"severity: {match.severity.value}  effort: {match.effort}"
        f"  category: {match.category}"
    )
    if match.extension:
        line += f"  extension: {match.extension}"
    typer.echo(line)
    typer.echo("")
    typer.echo(_wrap(match.remedy))


@app.command()
def info(
    db: Annotated[
        Path,
        typer.Option(exists=True, dir_okay=False, help="Inventory database."),
    ] = Path("inventory.db"),
) -> None:
    """Summarize an inventory database."""
    conn = sqlite3.connect(db)
    try:
        for key, value in conn.execute("SELECT key, value FROM meta ORDER BY key"):
            typer.echo(f"{key}: {value}")
        rows = conn.execute(
            "SELECT type, COUNT(*) FROM objects GROUP BY type ORDER BY type"
        ).fetchall()
        if rows:
            typer.echo("objects:")
            for obj_type, count in rows:
                typer.echo(f"  {obj_type}: {count}")
        failed = conn.execute("SELECT COUNT(*) FROM ddl WHERE parse_ok = 0").fetchone()[
            0
        ]
        total = conn.execute("SELECT COUNT(*) FROM ddl").fetchone()[0]
        typer.echo(f"ddl parsed: {total - failed}/{total}")
    finally:
        conn.close()
