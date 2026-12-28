"""Assemble everything a report needs from a pgrecon inventory.

Findings come from the rule engine, ranges from the estimator, and
the estate's shape from the inventory tables.
This module only arranges; it never re-derives.
"""

import csv
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from pgrecon.assessment.license import build_license_exposure
from pgrecon.assessment.profiles import PROFILES, apply_profile
from pgrecon.effort import estimate, person_months
from pgrecon.rules import all_rules
from pgrecon.rules.engine import run_rules, summarize

SEVERITY_ORDER = ("blocker", "high", "medium", "low", "info")

GRADES = (
    (30.0, "A", "largely mechanical; a small focused effort"),
    (120.0, "B", "a real project with identified hot spots"),
    (400.0, "C", "a major program; phased delivery essential"),
    (float("inf"), "D", "estate-scale transformation; treat as a portfolio"),
)


@dataclass(frozen=True)
class RuleGroup:
    rule_id: str
    title: str
    severity: str
    remedy: str
    extension: str | None
    items: list[tuple[str, str]]


@dataclass(frozen=True)
class Hotspot:
    owner: str
    name: str
    findings: int
    weight: float
    drivers: str


def _grade(expected_person_days: float) -> tuple[str, str]:
    for ceiling, letter, meaning in GRADES:
        if expected_person_days <= ceiling:
            return letter, meaning
    raise AssertionError("unreachable")


def write_findings_csv(db: Path, out: Path) -> int:
    """Write the complete per-object findings list as a CSV companion.

    The rendered appendix shows each rule's first dozen objects so an
    estate with hundreds of repeats stays readable; this file carries
    every object with its evidence, for the client's engineers to
    filter and assign.
    """
    findings = run_rules(db)
    rules = {rule.id: rule for rule in all_rules()}
    order = {severity: i for i, severity in enumerate(SEVERITY_ORDER)}
    rows = sorted(
        findings, key=lambda f: (order[f.severity], f.rule_id, f.owner, f.name)
    )
    with out.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["rule", "severity", "title", "object", "evidence"])
        for f in rows:
            writer.writerow(
                [
                    f.rule_id,
                    f.severity,
                    rules[f.rule_id].title,
                    f"{f.owner}.{f.name}",
                    f.detail,
                ]
            )
    return len(rows)


def build_context(
    db: Path, client: str, profile_name: str = "default"
) -> dict[str, object]:
    findings = run_rules(db)
    summary = summarize(findings)
    result = apply_profile(estimate(db, findings), PROFILES[profile_name])
    rules = {rule.id: rule for rule in all_rules()}

    groups: list[RuleGroup] = []
    for severity in SEVERITY_ORDER:
        for rule_id in sorted({f.rule_id for f in findings if f.severity == severity}):
            rule = rules[rule_id]
            items = [
                (f"{f.owner}.{f.name}", f.detail)
                for f in findings
                if f.rule_id == rule_id
            ]
            groups.append(
                RuleGroup(
                    rule_id=rule_id,
                    title=rule.title,
                    severity=severity,
                    remedy=rule.remedy,
                    extension=rule.extension,
                    items=items,
                )
            )

    weights: dict[tuple[str, str], list[tuple[float, str]]] = {}
    for f in findings:
        weights.setdefault((f.owner, f.name), []).append(
            (rules[f.rule_id].effort, rules[f.rule_id].title)
        )

    def describe(ws: list[tuple[float, str]]) -> str:
        """Name the rules carrying an object's weight, heaviest first."""
        by_title: dict[str, float] = {}
        for effort, title in ws:
            by_title[title] = by_title.get(title, 0.0) + effort
        top = sorted(by_title.items(), key=lambda kv: kv[1], reverse=True)[:3]
        parts = [f"{title} ({total:g})" for title, total in top]
        if len(by_title) > 3:
            parts.append(f"+{len(by_title) - 3} more")
        return ", ".join(parts)

    hotspots = sorted(
        (
            Hotspot(
                owner,
                name,
                len(ws),
                round(sum(effort for effort, _ in ws), 1),
                describe(ws),
            )
            for (owner, name), ws in weights.items()
        ),
        key=lambda h: h.weight,
        reverse=True,
    )[:10]

    conn = sqlite3.connect(db)
    try:
        meta = dict(conn.execute("SELECT key, value FROM meta"))
        object_counts = conn.execute(
            "SELECT type, COUNT(*) FROM objects GROUP BY type ORDER BY COUNT(*) DESC"
        ).fetchall()
        source_lines = conn.execute("SELECT COUNT(*) FROM source").fetchone()[0]
        unit_stats = dict(
            conn.execute(
                "SELECT parse_mode, COUNT(*) FROM plsql_units GROUP BY parse_mode"
            ).fetchall()
        )
        top_tables = conn.execute(
            "SELECT table_name, num_rows FROM tables"
            " WHERE num_rows IS NOT NULL ORDER BY num_rows DESC LIMIT 10"
        ).fetchall()
        ddl_ok, ddl_total = conn.execute(
            "SELECT COALESCE(SUM(parse_ok), 0), COUNT(*) FROM ddl"
        ).fetchone()
    finally:
        conn.close()

    letter, meaning = _grade(result.expected)
    return {
        "license": build_license_exposure(db),
        "client": client,
        "profile": profile_name,
        "schema": meta.get("schema", "unknown"),
        "oracle_version": meta.get("version", "unknown"),
        "extracted_at": meta.get("extracted_at", "unknown"),
        "grade": letter,
        "grade_meaning": meaning,
        "summary": summary,
        "by_severity": [
            (severity, summary["by_severity"].get(severity, 0))
            for severity in SEVERITY_ORDER
            if summary["by_severity"].get(severity, 0)
        ],
        "groups": groups,
        "hotspots": hotspots,
        "estimate": result,
        "months_low": person_months(result.low),
        "months_high": person_months(result.high),
        "object_counts": object_counts,
        "source_lines": source_lines,
        "unit_stats": unit_stats,
        "top_tables": top_tables,
        "ddl_ok": ddl_ok,
        "ddl_total": ddl_total,
    }
