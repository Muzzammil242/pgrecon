"""Render a report context to a standalone HTML document."""

from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from pgrecon.assessment.data import build_context
from pgrecon.extras import need

PREPARED_BY = "Tech Style"
WEBSITE = "tech-style.co"


def render_html(
    db: Path,
    client: str,
    profile: str = "default",
    prepared_by: str = PREPARED_BY,
    website: str | None = None,
    narrate: Callable[[dict[str, Any]], object] | None = None,
) -> str:
    """Build the report for one inventory.

    The default author brings its own website; any other author's site
    is shown only when it is given. The caller may pass a function that
    writes the prose sections from the finished context; without one
    the report carries its fixed summary.
    """
    jinja2 = need("jinja2", "Jinja2", "report")
    env = jinja2.Environment(
        loader=jinja2.PackageLoader("pgrecon.assessment"),
        autoescape=jinja2.select_autoescape(["html", "html.j2"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    if website is None and prepared_by == PREPARED_BY:
        website = WEBSITE
    context = build_context(db, client, profile)
    context["report_date"] = date.today().isoformat()
    context["prepared_by"] = prepared_by
    context["website"] = website
    context["narrative"] = None if narrate is None else narrate(context)
    return str(env.get_template("report.html.j2").render(**context))
