"""AI narrative for the report: prose from facts, never the reverse.

The model receives structured metadata only. With redaction on, which
is the default, no object names, no source code, and no finding
details leave the machine: rule titles, severities, counts, estate
totals, the grade, and the effort range. The returned prose is
presentation; every number a reader relies on stays deterministic in
the template, so the narrative can be wrong in tone but never in
fact.
"""

import json
from dataclasses import dataclass
from typing import Any

from pgrecon.ai.client import MODEL, AiUnavailable, ask, connect

SYSTEM = (
    "You write the narrative sections of an Oracle-to-PostgreSQL"
    " migration assessment for a decision-maker. Use ONLY the facts in"
    " the provided JSON; never invent numbers, object names, or"
    " findings. Formal, plain, consultative tone; no hype, no emoji,"
    " no headings. Return strict JSON with keys, each one string:"
    " executive (two paragraphs), risk_outlook (one paragraph),"
    " approach (one paragraph on phasing the work, referencing severity"
    " mix and hot spot concentration in general terms)."
)


@dataclass(frozen=True)
class Narrative:
    executive: str
    risk_outlook: str
    approach: str


def narrative_payload(
    context: dict[str, Any], redact_names: bool = True
) -> dict[str, Any]:
    """Reduce the report context to the facts the model may see."""
    groups = [
        {
            "rule": group.title,
            "severity": group.severity,
            "findings": len(group.items),
        }
        for group in context["groups"]
    ]
    hotspots: list[dict[str, Any]] = []
    for index, spot in enumerate(context["hotspots"], start=1):
        hotspots.append(
            {
                "object": f"object-{index}"
                if redact_names
                else f"{spot.owner}.{spot.name}",
                "findings": spot.findings,
                "weight": spot.weight,
            }
        )
    estimate = context["estimate"]
    return {
        "client": context["client"] if not redact_names else "the client",
        "grade": context["grade"],
        "grade_meaning": context["grade_meaning"],
        "oracle_version": context["oracle_version"],
        "objects_total": sum(count for _, count in context["object_counts"]),
        "plsql_lines": context["source_lines"],
        "findings_total": context["summary"]["findings"],
        "severity_mix": dict(context["by_severity"]),
        "rules": groups,
        "hotspots": hotspots,
        "effort_person_days": {
            "low": estimate.low,
            "expected": estimate.expected,
            "high": estimate.high,
        },
    }


def _read(data: dict[str, Any]) -> Narrative:
    parts = []
    for key in ("executive", "risk_outlook", "approach"):
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"the model's answer has no text for {key}")
        parts.append(value)
    return Narrative(*parts)


def generate_narrative(
    context: dict[str, Any],
    redact_names: bool = True,
    client: Any = None,
    model: str = MODEL,
) -> Narrative:
    """The prose sections, or AiUnavailable with the reason in words."""
    content = json.dumps(narrative_payload(context, redact_names))
    try:
        if client is None:
            client = connect("ai")
        narrative, _, _ = ask(
            client,
            SYSTEM,
            [{"role": "user", "content": content}],
            _read,
            model=model,
            effort="medium",
        )
    except AiUnavailable as exc:
        raise AiUnavailable(f"{exc}; without --ai the report can be made") from exc
    return narrative
