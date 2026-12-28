"""Draft PostgreSQL rewrites for residue items, gated by a parser.

pgrecon convert refuses what it cannot prove; this module asks a
language model to draft the rewrite for a human to review. Three
fences keep it honest: every draft goes through PostgreSQL's own
parser, and one the parser could not read whole is marked as not
checked; drafts land in their own directory and are never appended to
the converted schema; and the command sends the selected objects'
Oracle source to the API, which is exactly why it is a separate,
deliberately loud command instead of an option on another one.
"""

import json
import re
import sqlite3
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pgrecon.ai.client import MODEL, AiUnavailable, BadAnswer, ask, connect
from pgrecon.ai.gate import NOT_PROVEN, check, load_parser
from pgrecon.convert import Residue, convert_schema

SYSTEM = (
    "You convert one Oracle database object to PostgreSQL 16. You"
    " receive JSON with the object's kind, name, its Oracle source,"
    " and the reason a mechanical converter refused it. Return strict"
    " JSON with keys: sql (a complete executable PostgreSQL statement"
    " or statements as one string, plpgsql for code, or null if no"
    " faithful conversion exists), notes (what a reviewer must check,"
    " and any behavior difference), confidence (high, medium, or"
    " low). Rules: never invent table, column, or object names that"
    " are not in the source; plain PostgreSQL only - if an extension"
    " is unavoidable, name it in notes and set confidence low; when"
    " the reason says the construct has no counterpart, prefer sql"
    " null with useful notes over a loose approximation."
)

_DRAFTABLE_KINDS = {"trigger", "function", "procedure", "view"}

_SOURCE_TYPES = {
    "trigger": "TRIGGER",
    "function": "FUNCTION",
    "procedure": "PROCEDURE",
}

# Reasons that are dependency or inventory problems, not rewrite
# problems; a model cannot fix a missing table by writing better SQL.
_UNDRAFTABLE_MARKS = (
    "not in the converted set",
    "column that was not converted",
    "no column facts",
    "did not parse cleanly",
)


@dataclass(frozen=True)
class Draft:
    item: Residue
    status: str  # one of the words _write() explains
    sql: str | None
    notes: str
    confidence: str
    error: str | None


def draftable(residue: tuple[Residue, ...]) -> list[Residue]:
    picked = []
    for r in residue:
        if r.kind not in _DRAFTABLE_KINDS:
            continue
        if any(mark in r.reason for mark in _UNDRAFTABLE_MARKS):
            continue
        picked.append(r)
    return picked


def _source_text(conn: sqlite3.Connection, item: Residue) -> str | None:
    if item.kind == "view":
        row = conn.execute(
            "SELECT ddl FROM ddl WHERE type = 'VIEW' AND owner = ? AND name = ?",
            (item.owner, item.object_name),
        ).fetchone()
        return row[0] if row and row[0] else None
    stype = _SOURCE_TYPES[item.kind]
    rows = conn.execute(
        "SELECT text FROM source WHERE owner = ? AND name = ? AND type = ?"
        " ORDER BY line",
        (item.owner, item.object_name, stype),
    ).fetchall()
    if not rows:
        return None
    return "".join(r[0] for r in rows)


def _read(data: dict[str, Any]) -> tuple[str | None, str, str]:
    # null is the model declining; no key at all is a broken answer.
    if "sql" not in data:
        raise ValueError("the model's answer has no sql")
    sql = data["sql"]
    if sql is not None and not isinstance(sql, str):
        raise ValueError("the model's sql is not text")
    return (
        sql or None,
        str(data.get("notes", "")),
        str(data.get("confidence", "low")),
    )


def _draft(client: Any, model: str, item: Residue, source: str) -> tuple[Draft, int]:
    """One item's draft and the tokens it took."""
    payload = {
        "kind": item.kind,
        "name": f"{item.owner}.{item.object_name}",
        "refusal_reason": item.reason,
        "oracle_source": source,
    }
    messages: list[dict[str, Any]] = [{"role": "user", "content": json.dumps(payload)}]
    try:
        (sql, notes, confidence), text, spent = ask(
            client, SYSTEM, messages, _read, model=model, effort="high"
        )
    except BadAnswer as exc:
        return Draft(item, "no_answer", None, "", "low", str(exc)), exc.spent
    if sql is None:
        return Draft(item, "declined", None, notes, confidence, None), spent
    verdict = check(sql)
    if verdict.status == "invalid":
        # One correction round: the parser's words go back in.
        refused = verdict.detail
        messages += [
            {"role": "assistant", "content": text},
            {
                "role": "user",
                "content": "Your SQL failed PostgreSQL's parser:"
                f" {refused}. Return corrected strict JSON.",
            },
        ]
        try:
            (sql, notes, confidence), _, used = ask(
                client, SYSTEM, messages, _read, model=model, effort="high"
            )
        except BadAnswer as exc:
            error = f"{refused}; asked to correct it: {exc}"
            return Draft(item, "invalid", None, "", "low", error), spent + exc.spent
        spent += used
        if sql is None:
            error = "the model withdrew the draft"
            return Draft(item, "invalid", None, notes, "low", error), spent
        verdict = check(sql)
    return Draft(item, verdict.status, sql, notes, confidence, verdict.detail), spent


def draft_items(
    db: Path,
    out_dir: Path,
    model: str = MODEL,
    max_items: int = 5,
    client: Any = None,
) -> tuple[list[Draft], int]:
    """Draft rewrites for up to max_items residue items.

    Returns the drafts and the total tokens spent. The caller owns
    consent: this function sends Oracle source text to the API. It
    stops before the first request when the parser is not installed.
    """
    load_parser()
    if client is None:
        client = connect("draft")
    residue = convert_schema(db).residue
    todo = draftable(residue)[:max_items]
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    drafts: list[Draft] = []
    spent = 0
    try:
        for item in todo:
            source = _source_text(conn, item)
            if source is None:
                drafts.append(
                    Draft(
                        item,
                        "no_source",
                        None,
                        "no source text in the inventory for this object",
                        "low",
                        None,
                    )
                )
                continue
            try:
                draft, used = _draft(client, model, item, source)
            except AiUnavailable as exc:
                if not drafts:
                    raise
                # What was drafted has been paid for, so it is kept.
                _write(out_dir, drafts)
                raise AiUnavailable(
                    f"{exc}; stopped at {item.owner}.{item.object_name},"
                    f" {len(drafts)} of {len(todo)} items are in {out_dir}"
                ) from exc
            drafts.append(draft)
            spent += used
    finally:
        conn.close()

    _write(out_dir, drafts)
    return drafts, spent


def _one_line(text: str) -> str:
    """Text fit for one comment line: a line break would end the comment."""
    return " ".join(text.split())


def _file_name(number: int, draft: Draft) -> str:
    name = f"{draft.item.owner}_{draft.item.object_name}".lower()
    # Not .sql: a script that applies every .sql file must not find it.
    suffix = "sql" if draft.status == "parsed" else "unchecked.txt"
    return f"{number:02d}_{re.sub(r'[^a-z0-9_$#-]', '_', name)}.{suffix}"


def _write(out_dir: Path, drafts: list[Draft]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        "Drafts: model-written rewrites for residue items. None of it is",
        "converted output: a human reviews and applies deliberately.",
        "",
        *textwrap.wrap(NOT_PROVEN, 70),
        "",
        "parsed     PostgreSQL's parser accepted all of it.",
        "unchecked  the parser could not read all of it; kept as .txt.",
        "invalid    the parser refused it twice; not kept.",
        "no_answer  the model gave no usable answer, twice.",
        "",
    ]
    for i, d in enumerate(drafts, 1):
        name = f"{d.item.owner}.{d.item.object_name}"
        lines.append(f"{d.status:10} {d.item.kind:10} {name}: {d.item.reason}")
        if d.notes:
            lines.append(f"{'':10} notes: {d.notes}")
        if d.error:
            label = "not checked" if d.status == "unchecked" else "error"
            lines.append(f"{'':10} {label}: {d.error}")
        if d.status in ("parsed", "unchecked") and d.sql:
            fname = _file_name(i, d)
            if d.status == "unchecked":
                checked = f"-- NOT CHECKED: {_one_line(d.error or '')}"
            else:
                checked = "-- parsed only: not run, and no name in it looked up"
            body = [
                checked,
                f"-- draft rewrite for {d.item.kind} {_one_line(name)}",
                f"-- refusal reason: {_one_line(d.item.reason)}",
                f"-- confidence: {_one_line(d.confidence)}",
            ]
            if d.notes:
                body.append(f"-- review notes: {_one_line(d.notes)}")
            body += ["", d.sql, ""]
            (out_dir / fname).write_text(
                "\n".join(body),
                encoding="utf-8",
                errors="backslashreplace",
                newline="\n",
            )
            lines.append(f"{'':10} file: {fname}")
        lines.append("")
    (out_dir / "drafts_report.txt").write_text(
        "\n".join(lines), encoding="utf-8", errors="backslashreplace", newline="\n"
    )
