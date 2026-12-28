"""The narrative: what it may see, and how it fails without a key."""

import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from pgrecon.ai import client as asking
from pgrecon.ai.client import MODEL, AiUnavailable, connect
from pgrecon.ai.narrative import generate_narrative, narrative_payload
from pgrecon.assessment.data import build_context
from pgrecon.cli import app
from pgrecon.inventory import open_db

KEY = "ANTHROPIC_API_KEY"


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
    conn.execute("INSERT INTO tables (owner, table_name) VALUES ('HR', 'NOTES')")
    conn.execute(
        "INSERT INTO columns (owner, table_name, column_name, data_type)"
        " VALUES ('HR', 'NOTES', 'BODY', 'LONG')"
    )
    conn.commit()
    conn.close()
    return db


def reply(text: str, stop_reason: str = "end_turn", **more: Any) -> Any:
    """A finished message as the library returns it."""
    return SimpleNamespace(
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=text),
        ],
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=100, output_tokens=50),
        **more,
    )


class FakeClient:
    """Answers with queued replies or errors, and records the requests."""

    def __init__(self, *answers: Any) -> None:
        self._answers = list(answers)
        self.requests: list[dict[str, Any]] = []
        self.messages = SimpleNamespace(stream=self._stream)

    @property
    def sent(self) -> list[str]:
        return [r["messages"][0]["content"] for r in self.requests]

    @contextmanager
    def _stream(self, **kwargs: Any) -> Iterator[Any]:
        self.requests.append(kwargs)
        answer = self._answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        message = reply(answer) if isinstance(answer, str) else answer
        yield SimpleNamespace(get_final_message=lambda: message)


def api_error(status: int, message: str = "no") -> Exception:
    """The library's own error for an HTTP status."""
    library = pytest.importorskip("anthropic")
    transport = pytest.importorskip("httpx2")
    request = transport.Request("POST", "https://api.invalid/v1/messages")
    names = {
        400: "BadRequestError",
        401: "AuthenticationError",
        403: "PermissionDeniedError",
        404: "NotFoundError",
        429: "RateLimitError",
        529: "OverloadedError",
    }
    kind = getattr(library, names.get(status, "APIStatusError"))
    response = transport.Response(status, request=request)
    error: Exception = kind(message, response=response, body=None)
    return error


ANSWER = json.dumps(
    {"executive": "One.\n\nTwo.", "risk_outlook": "Risk.", "approach": "Way."}
)


def test_payload_redacts_names_by_default(notes_db: Path) -> None:
    context = build_context(notes_db, "Testco")
    payload = narrative_payload(context)
    assert "NOTES" not in str(payload)
    assert "Testco" not in str(payload)
    assert payload["hotspots"][0]["object"] == "object-1"

    unredacted = narrative_payload(context, redact_names=False)
    assert unredacted["hotspots"][0]["object"] == "HR.NOTES.BODY"
    assert unredacted["client"] == "Testco"


def _without(key: str) -> str:
    return json.dumps({k: v for k, v in json.loads(ANSWER).items() if k != key})


BAD_ANSWERS = [
    ("Sorry.", "no JSON"),
    ("} {", "no JSON"),
    (ANSWER[:-20] + "}", "broken JSON"),
    (_without("approach"), "no text for approach"),
    (ANSWER.replace('"Risk."', "null"), "no text for risk_outlook"),
    (reply(ANSWER, "max_tokens"), "cut off"),
    (reply("", "max_tokens"), "cut off"),
    (reply(""), "empty"),
    (reply("", "refusal", stop_details=None), "refused the request"),
    (
        reply("", "refusal", stop_details=SimpleNamespace(category="cyber")),
        r"refused the request \(cyber\)",
    ),
]


@pytest.mark.parametrize(("bad", "reason"), BAD_ANSWERS)
def test_a_bad_answer_is_asked_for_once_more(
    notes_db: Path, bad: Any, reason: str
) -> None:
    context = build_context(notes_db, "Testco")
    client = FakeClient(bad, ANSWER)
    assert generate_narrative(context, client=client).risk_outlook == "Risk."
    assert len(client.sent) == 2
    assert not any("NOTES" in sent or "Testco" in sent for sent in client.sent)

    client = FakeClient(bad, bad)
    with pytest.raises(AiUnavailable, match=f"{reason}.*without --ai"):
        generate_narrative(context, client=client)
    assert len(client.sent) == 2


def test_request_leaves_room_for_thinking(notes_db: Path) -> None:
    client = FakeClient(ANSWER, ANSWER)
    context = build_context(notes_db, "Testco")
    generate_narrative(context, client=client)
    generate_narrative(context, client=client, model="other-model")
    first, second = client.requests
    assert first["model"] == MODEL and second["model"] == "other-model"
    assert first["thinking"] == {"type": "adaptive"}
    assert first["output_config"] == {"effort": "medium"}
    assert first["max_tokens"] >= 16000


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (400, "refused the request for the model .*: no"),
        (401, f"did not accept the key in {KEY}"),
        (403, "may not use the model"),
        (404, "does not know the model .*--model"),
        (429, "limit is reached"),
        (529, "the API failed: no"),
    ],
)
def test_api_errors_come_out_in_words(notes_db: Path, status: int, reason: str) -> None:
    client = FakeClient(api_error(status))
    with pytest.raises(AiUnavailable, match=f"{reason}.*without --ai"):
        generate_narrative(build_context(notes_db, "Testco"), client=client)
    # The library has already repeated what is worth repeating.
    assert len(client.sent) == 1


def test_broken_connections_are_tried_again(
    notes_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = pytest.importorskip("httpx2")
    monkeypatch.setattr(asking.time, "sleep", lambda seconds: None)
    context = build_context(notes_db, "Testco")
    dropped = transport.ReadError("cut off")
    # An error inside a started stream carries the stream's status 200.
    overloaded = api_error(200, "Overloaded")
    client = FakeClient(dropped, overloaded, ANSWER)
    assert generate_narrative(context, client=client).approach == "Way."

    with pytest.raises(AiUnavailable, match="kept failing: cut off.*without --ai"):
        generate_narrative(context, client=FakeClient(dropped, dropped, dropped))
    with pytest.raises(AiUnavailable, match="API failed: Overloaded.*without --ai"):
        generate_narrative(context, client=FakeClient(*[overloaded] * 3))


def test_key_comes_from_a_local_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = SimpleNamespace(Anthropic=lambda: "client")
    monkeypatch.setitem(sys.modules, "anthropic", library)
    monkeypatch.chdir(tmp_path)
    # Set first, so that monkeypatch also takes away what connect() sets.
    monkeypatch.setenv(KEY, "")
    with pytest.raises(AiUnavailable, match=KEY):
        connect("ai")
    (tmp_path / ".env").write_text(f'{KEY}="from-file"\n', encoding="utf-8")
    assert connect("ai") == "client"
    monkeypatch.setenv(KEY, "two words")
    with pytest.raises(AiUnavailable, match="copy the key again"):
        connect("ai")
    # A file some editors save as UTF-16 is no key, and no traceback.
    monkeypatch.setenv(KEY, "")
    (tmp_path / ".env").write_text(f"{KEY}=x\n", encoding="utf-16")
    with pytest.raises(AiUnavailable, match="is not set"):
        connect("ai")


def test_missing_library_names_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "anthropic", None)
    with pytest.raises(RuntimeError, match=r"pgrecon\[ai\]"):
        connect("ai")


def test_ai_report_without_a_key_writes_nothing(
    notes_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("jinja2")
    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(KEY, "")
    out = tmp_path / "x.html"
    result = CliRunner().invoke(
        app, ["assessment", "--db", str(notes_db), "--out", str(out), "--ai"]
    )
    assert result.exit_code == 1
    assert KEY in result.output
    assert "without --ai" in " ".join(result.output.split())
    assert not out.exists()


@pytest.mark.parametrize(
    ("args", "env", "expected"),
    [
        ([], "", MODEL),
        ([], "from-env", "from-env"),
        (["--model", "from-option"], "from-env", "from-option"),
    ],
)
def test_the_model_can_be_changed(
    notes_db: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    env: str,
    expected: str,
) -> None:
    pytest.importorskip("jinja2")
    client = FakeClient(ANSWER)
    monkeypatch.setattr("pgrecon.ai.narrative.connect", lambda extra: client)
    monkeypatch.setenv("PGRECON_MODEL", env)
    out = str(tmp_path / "x.html")
    command = ["assessment", "--db", str(notes_db), "--out", out, "--ai", *args]
    result = CliRunner().invoke(app, command)
    assert result.exit_code == 0, result.output
    assert client.requests[0]["model"] == expected


def test_report_carries_the_narrative(notes_db: Path) -> None:
    pytest.importorskip("jinja2")
    from pgrecon.assessment.render import render_html

    client = FakeClient(ANSWER)
    html = render_html(
        notes_db, "Testco", narrate=lambda c: generate_narrative(c, client=client)
    )
    assert "<p>One.</p>" in html and "<p>Two.</p>" in html
    assert "Risk outlook" in html and "Recommended approach" in html
