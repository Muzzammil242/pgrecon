"""Drafts: what is picked, what the gate says, and what is written."""

import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from pgrecon.ai import client as asking
from pgrecon.ai import drafts as drafting
from pgrecon.ai.client import AiUnavailable
from pgrecon.ai.drafts import draft_items, draftable
from pgrecon.ai.gate import Verdict, check
from pgrecon.cli import app
from pgrecon.convert import Residue


@pytest.fixture
def judge(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Queue verdicts in place of the parser library."""

    def install(*verdicts: Verdict) -> None:
        queue = list(verdicts)
        monkeypatch.setattr(drafting, "load_parser", lambda: None)
        monkeypatch.setattr(drafting, "check", lambda sql: queue.pop(0))

    return install


PARSED = Verdict("parsed")


def make_inventory(tmp_path: Path) -> Path:
    from pgrecon.inventory import open_db

    db = tmp_path / "inv.db"
    conn = open_db(db)
    conn.execute(
        "INSERT INTO meta (key, value) VALUES ('schema', 'HR'),"
        " ('version', '19.0.0.0.0'), ('extracted_at', '2026-01-01')"
    )
    conn.execute(
        "INSERT INTO objects (owner, name, type, status) VALUES"
        " ('HR', 'NOTES', 'TABLE', 'PARSED')"
    )
    conn.execute("INSERT INTO tables (owner, table_name) VALUES ('HR', 'NOTES')")
    conn.execute(
        "INSERT INTO columns (owner, table_name, column_name, position,"
        " data_type, nullable) VALUES"
        " ('HR', 'NOTES', 'ID', 1, 'NUMBER', 'N')"
    )
    conn.commit()
    conn.close()
    return db


def test_draftable_selects_rewrite_problems() -> None:
    residue = (
        Residue("HR", "TRG_A", "trigger", "compound triggers combine timing"),
        Residue(
            "HR", "V_B", "view", "references EMP, which is not in the converted set"
        ),
        Residue("HR", "PKG_C", "package", "packages need the flattener"),
        Residue("HR", "F_D", "function", "wrapped source did not parse cleanly"),
        Residue("HR", "V_E", "view", "uses JSON_TABLE; rewrite the view by hand"),
    )
    picked = {r.object_name for r in draftable(residue)}
    assert picked == {"TRG_A", "V_E"}


def test_gate_accepts_good_and_rejects_every_grammar() -> None:
    pytest.importorskip("postgast")
    assert check("CREATE VIEW v AS SELECT 1 AS x") == PARSED
    assert check("CREATE VIEW v AS SELEC 1").status == "invalid"
    assert check("-- nothing here").status == "invalid"
    head = "CREATE FUNCTION f() RETURNS int LANGUAGE"
    assert check(f"{head} plpgsql AS $$ BEGIN RETURN 1; END $$;") == PARSED
    refused = check(f"{head} plpgsql AS $$ BEGIN RETRN 1; END $$;")
    assert refused.status == "invalid" and "plpgsql" in (refused.detail or "")
    # The order of the clauses and the case of the name do not matter.
    late = "CREATE FUNCTION f() RETURNS int AS $$ BEGIN RETRN 1; END $$ LANGUAGE"
    assert check(f"{late} PLpgSQL").status == "invalid"
    assert check(f"{late} 'plpgsql'").status == "invalid"
    assert check(f"{head} sql AS $$ SELECT 1 $$;") == PARSED
    assert check(f"{head} sql AS $$ SELEC 1 $$;").status == "invalid"
    assert check("DO $$ BEGIN RETRN 1; END $$").status == "invalid"
    assert check(f"{head} plpython3u AS $$ return 1 $$;").status == "unchecked"


GOOD = "CREATE PROCEDURE p() LANGUAGE plpgsql AS $$ BEGIN NULL; END $$;"
BAD = "CREATE PROCEDURE q() LANGUAGE plpgsql AS $$ BEGIN NUL; END $$;"
TRIGGER = "CREATE FUNCTION t() RETURNS trigger LANGUAGE plpgsql AS"


def test_gate_reads_every_statement() -> None:
    pytest.importorskip("postgast")
    trigger = f"{TRIGGER} $$ BEGIN RETURN NEW; END $$;"
    # Multibyte text in front moves the byte offsets.
    text = "SELECT '\u1112\u1161';"
    assert check(text + GOOD + GOOD) == PARSED
    assert check(text + GOOD + BAD).status == "invalid"
    assert check(trigger + GOOD) == PARSED
    assert check(trigger + BAD).status == "invalid"
    assert check(BAD + trigger).status == "invalid"


@pytest.mark.parametrize("text", ["", " \n ", "-- x", ";;", "SELECT 1;\0 SELEC 2"])
def test_gate_refuses_text_it_would_not_read(text: str) -> None:
    pytest.importorskip("postgast")
    assert check(text).status == "invalid"
    assert check(GOOD + "\ud800").status == "invalid"


def test_gate_reads_trigger_functions() -> None:
    pytest.importorskip("postgast")
    assert check(f"{TRIGGER} $$ BEGIN NEW.x := OLD.x; RETURN NEW; END $$") == PARSED
    for body in ("RETRN NEW;", "x := 1; RETURN NEW;", "SELEC 1; RETURN NEW;"):
        assert check(f"{TRIGGER} $$ BEGIN {body} END $$").status == "invalid"


def test_gate_blames_the_checker_for_its_own_gaps() -> None:
    pytest.importorskip("postgast")
    rest = "RETURNS int LANGUAGE plpgsql AS $$ BEGIN RETURN 1; END $$"
    assert check(f"CREATE FUNCTION f(a emp.sal%TYPE) {rest}").status == "unchecked"
    assert check(f"CREATE FUNCTION f(a hr.emp) {rest}").status == "unchecked"
    body = "AS $$ BEGIN RETRN 1; END $$"
    head = "CREATE FUNCTION f() RETURNS int"
    assert check(f'{head} LANGUAGE "PLpgSQL" {body}').status == "unchecked"
    assert check(f"{head} {body}") == Verdict("invalid", "no language specified")


@pytest.mark.parametrize(
    "body",
    [
        "BEGIN DELETE FROM no_such_table; RETURN 1; END",
        "BEGIN RETURN no_such_variable; END",
        "BEGIN RETURN NVL(1, 2); END",
        "DECLARE a no_such_type; BEGIN RETURN 1; END",
        "BEGIN EXECUTE 'SELEC 1'; RETURN 1; END",
        "BEGIN NULL; END",
    ],
)
def test_what_parsed_does_not_prove(body: str) -> None:
    """The gaps NOT_PROVEN names; a parser that closes one shows up here."""
    pytest.importorskip("postgast")
    head = "CREATE FUNCTION f() RETURNS int LANGUAGE plpgsql AS"
    assert check(f"{head} $$ {body} $$") == PARSED


class _ParserError(Exception):
    pass


def _parser(parse_plpgsql: Any) -> Any:
    """A parser library that accepts one plpgsql function statement."""

    def text(value: str) -> Any:
        return SimpleNamespace(
            string=SimpleNamespace(sval=value), WhichOneof=lambda _: "string"
        )

    options = [
        SimpleNamespace(def_elem=SimpleNamespace(defname=name, arg=text(value)))
        for name, value in (("language", "plpgsql"), ("as", " BEGIN NULL; END "))
    ]
    statement = SimpleNamespace(
        WhichOneof=lambda _: "create_function_stmt",
        create_function_stmt=SimpleNamespace(
            options=options, return_type=SimpleNamespace(names=[text("int4")])
        ),
    )
    raw = SimpleNamespace(stmt=statement, stmt_location=0, stmt_len=0)
    return SimpleNamespace(
        parse=lambda sql: SimpleNamespace(stmts=[raw]),
        parse_plpgsql=parse_plpgsql,
        PgQueryError=_ParserError,
    )


def test_gate_says_unchecked_when_the_checker_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def crash(sql: str) -> list[Any]:
        raise json.JSONDecodeError("bad output", "", 0)

    def answer(*functions: dict[str, Any]) -> Any:
        return lambda sql: [{"PLpgSQL_function": f} for f in functions]

    monkeypatch.setitem(sys.modules, "postgast", _parser(crash))
    assert check("CREATE FUNCTION ...").status == "unchecked"
    monkeypatch.setitem(sys.modules, "postgast", _parser(answer()))
    assert check("CREATE FUNCTION ...").status == "unchecked"
    monkeypatch.setitem(sys.modules, "postgast", _parser(answer({"datums": []})))
    assert check("CREATE FUNCTION ...").status == "unchecked"
    monkeypatch.setitem(sys.modules, "postgast", _parser(answer({"action": {}})))
    assert check("CREATE FUNCTION ...") == PARSED


class _FakeStream:
    def __init__(self, message: object) -> None:
        self._message = message

    def __enter__(self) -> "_FakeStream":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def get_final_message(self) -> object:
        return self._message


class _Block:
    def __init__(self, text: str) -> None:
        self.type = "text"
        self.text = text


class _Usage:
    input_tokens = 100
    output_tokens = 50


class _Message:
    def __init__(self, text: str, stop_reason: str = "end_turn") -> None:
        self.content = [_Block(text)]
        self.stop_reason = stop_reason
        self.usage = _Usage()


class FakeClient:
    """Feeds queued answers to draft_items and records the calls."""

    def __init__(self, answers: list[Any]) -> None:
        self._answers = answers
        self.calls: list[list[dict[str, object]]] = []
        self.models: list[object] = []
        outer = self

        class _Messages:
            def stream(self, **kwargs: object) -> _FakeStream:
                outer.calls.append(list(kwargs["messages"]))  # type: ignore[arg-type]
                outer.models.append(kwargs["model"])
                answer = outer._answers.pop(0)
                if isinstance(answer, Exception):
                    raise answer
                if isinstance(answer, str):
                    answer = _Message(answer)
                return _FakeStream(answer)

        self.messages = _Messages()


def _inventory_with_compound_trigger(tmp_path: Path) -> Path:
    db = make_inventory(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO triggers (owner, trigger_name, trigger_type,"
        " triggering_event, table_name, status) VALUES"
        " ('HR', 'TRG_NOTES', 'COMPOUND', 'INSERT', 'NOTES', 'ENABLED')"
    )
    src = (
        "TRIGGER trg_notes FOR INSERT ON notes COMPOUND TRIGGER\n"
        " BEFORE EACH ROW IS BEGIN NULL; END BEFORE EACH ROW;\n"
        "END trg_notes;\n"
    )
    conn.executemany(
        "INSERT INTO source (owner, name, type, line, text) VALUES"
        " ('HR', 'TRG_NOTES', 'TRIGGER', ?, ?)",
        [(i + 1, line + "\n") for i, line in enumerate(src.splitlines())],
    )
    conn.commit()
    conn.close()
    return db


def test_draft_items_parsed_path_writes_gated_file(tmp_path: Path, judge: Any) -> None:
    judge(PARSED)
    db = _inventory_with_compound_trigger(tmp_path)
    answer = json.dumps(
        {
            "sql": "CREATE FUNCTION trg_notes_fn() RETURNS trigger"
            " LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$;",
            "notes": "split the compound timing points",
            "confidence": "medium",
        }
    )
    out = tmp_path / "drafts"
    drafts, spent = draft_items(db, out, client=FakeClient([answer]))
    statuses = {d.item.object_name: d.status for d in drafts}
    assert statuses["TRG_NOTES"] == "parsed"
    assert spent == 150
    files = list(out.glob("*_hr_trg_notes.sql"))
    assert len(files) == 1
    body = files[0].read_text(encoding="utf-8")
    assert "-- confidence: medium" in body
    assert "RETURN NEW" in body
    assert body.startswith("-- parsed only: not run")
    report = (out / "drafts_report.txt").read_text(encoding="utf-8")
    assert "parsed     trigger    HR.TRG_NOTES" in report
    assert "does not run the" in report and "does not look up" in report


def test_draft_items_retries_on_parser_failure(tmp_path: Path, judge: Any) -> None:
    judge(Verdict("invalid", "near SELEC"), PARSED)
    db = _inventory_with_compound_trigger(tmp_path)
    bad = json.dumps(
        {"sql": "CREATE VIEW v AS SELEC 1", "notes": "", "confidence": "high"}
    )
    good = json.dumps(
        {
            "sql": "CREATE VIEW v AS SELECT 1 AS x",
            "notes": "fixed",
            "confidence": "medium",
        }
    )
    client = FakeClient([bad, good])
    drafts, _ = draft_items(db, tmp_path / "d", client=client)
    assert drafts[0].status == "parsed"
    # The second call carried the parser's error back to the model.
    retry_turn = client.calls[1][-1]
    assert "failed PostgreSQL's parser: near SELEC" in str(retry_turn["content"])


def test_draft_items_records_declines(tmp_path: Path, judge: Any) -> None:
    judge()
    db = _inventory_with_compound_trigger(tmp_path)
    answer = json.dumps(
        {"sql": None, "notes": "no faithful counterpart", "confidence": "low"}
    )
    drafts, _ = draft_items(db, tmp_path / "d", client=FakeClient([answer]))
    assert drafts[0].status == "declined"
    report = (tmp_path / "d" / "drafts_report.txt").read_text(encoding="utf-8")
    assert "no faithful counterpart" in report


def test_unchecked_draft_never_looks_checked(tmp_path: Path, judge: Any) -> None:
    judge(Verdict("unchecked", "the plpgsql checker failed: bad output"))
    db = _inventory_with_compound_trigger(tmp_path)
    answer = json.dumps({"sql": "SELECT 1", "notes": "", "confidence": "high"})
    out = tmp_path / "d"
    client = FakeClient([answer])
    drafts, _ = draft_items(db, out, client=client)
    assert drafts[0].status == "unchecked"
    assert len(client.calls) == 1
    assert list(out.glob("*.sql")) == []
    body = next(out.glob("*.unchecked.txt")).read_text(encoding="utf-8")
    assert body.startswith("-- NOT CHECKED: the plpgsql checker failed")
    assert "parsed only" not in body
    report = (out / "drafts_report.txt").read_text(encoding="utf-8")
    assert "unchecked  trigger    HR.TRG_NOTES" in report
    assert "not checked: the plpgsql checker failed" in report


def test_notes_cannot_leave_the_comment(tmp_path: Path, judge: Any) -> None:
    judge(PARSED)
    db = _inventory_with_compound_trigger(tmp_path)
    answer = json.dumps(
        {"sql": "SELECT 1;", "notes": "check\nDROP TABLE notes;", "confidence": "low"}
    )
    out = tmp_path / "d"
    draft_items(db, out, client=FakeClient([answer]))
    body = next(out.glob("*.sql")).read_text(encoding="utf-8")
    code = [x for x in body.splitlines() if x and not x.startswith("--")]
    assert code == ["SELECT 1;"]


def test_invalid_twice_is_not_kept(tmp_path: Path, judge: Any) -> None:
    judge(Verdict("invalid", "first"), Verdict("invalid", "second"))
    db = _inventory_with_compound_trigger(tmp_path)
    bad = json.dumps({"sql": "SELEC 1", "notes": "", "confidence": "high"})
    out = tmp_path / "d"
    drafts, _ = draft_items(db, out, client=FakeClient([bad, bad]))
    assert (drafts[0].status, drafts[0].error) == ("invalid", "second")
    assert [p.name for p in out.iterdir()] == ["drafts_report.txt"]


def test_missing_parser_stops_before_anything_is_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "postgast", None)
    db = _inventory_with_compound_trigger(tmp_path)
    client = FakeClient([])
    with pytest.raises(RuntimeError, match=r"pgrecon\[draft\]"):
        draft_items(db, tmp_path / "d", client=client)
    assert client.calls == []

    result = CliRunner().invoke(
        app, ["draft", "--db", str(db), "--out-dir", str(tmp_path / "d")]
    )
    assert result.exit_code == 1
    assert 'pip install "pgrecon[draft]"' in result.output
    assert not (tmp_path / "d").exists()


GOOD_ANSWER = json.dumps({"sql": "SELECT 1", "notes": "", "confidence": "low"})


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        ("Sorry.", "no JSON"),
        ('{"sql": "SELECT 1"', "no JSON"),
        ('{"sql": "SELECT 1", }', "broken JSON"),
        ('{"notes": "x"}', "has no sql"),
        ('{"sql": ["SELECT 1"]}', "sql is not text"),
        (_Message(GOOD_ANSWER, "max_tokens"), "cut off"),
        (_Message("", "refusal"), "refused the request"),
        (_Message(""), "empty"),
    ],
)
def test_a_bad_answer_gets_one_more_try(
    tmp_path: Path, judge: Any, bad: Any, reason: str
) -> None:
    db = _inventory_with_compound_trigger(tmp_path)
    judge(PARSED)
    drafts, spent = draft_items(
        db, tmp_path / "a", client=FakeClient([bad, GOOD_ANSWER])
    )
    assert (drafts[0].status, spent) == ("parsed", 300)

    out = tmp_path / "b"
    drafts, spent = draft_items(db, out, client=FakeClient([bad, bad]))
    assert (drafts[0].status, spent) == ("no_answer", 300)
    assert reason in (drafts[0].error or "")
    assert [p.name for p in out.iterdir()] == ["drafts_report.txt"]
    assert reason in (out / "drafts_report.txt").read_text(encoding="utf-8")


def test_a_bad_correction_keeps_the_parser_verdict(tmp_path: Path, judge: Any) -> None:
    judge(Verdict("invalid", "near SELEC"))
    db = _inventory_with_compound_trigger(tmp_path)
    bad = json.dumps({"sql": "SELEC 1", "notes": "", "confidence": "high"})
    client = FakeClient([bad, "No.", "No."])
    drafts, spent = draft_items(db, tmp_path / "d", client=client)
    assert (drafts[0].status, spent) == ("invalid", 450)
    assert "near SELEC" in (drafts[0].error or "")
    assert "no JSON" in (drafts[0].error or "")


def _dropped(monkeypatch: pytest.MonkeyPatch) -> list[Exception]:
    """The library's own error for a lost connection, and its transport's."""
    errors = asking.connection_errors()
    if not errors:
        pytest.skip("the model library is not installed")
    assert len(errors) >= 2
    monkeypatch.setattr(asking.time, "sleep", lambda seconds: None)
    return [errors[-1]("cut off") for _ in range(3)]


def test_a_dropped_stream_is_retried(
    tmp_path: Path, judge: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    dropped = _dropped(monkeypatch)
    judge(PARSED)
    client = FakeClient([dropped[0], GOOD_ANSWER])
    db = _inventory_with_compound_trigger(tmp_path)
    drafts, _ = draft_items(db, tmp_path / "d", client=client)
    assert drafts[0].status == "parsed" and len(client.calls) == 2


def test_finished_drafts_outlive_a_lost_connection(
    tmp_path: Path, judge: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    dropped = _dropped(monkeypatch)
    db = _inventory_with_compound_trigger(tmp_path)
    with pytest.raises(AiUnavailable, match="kept failing: cut off"):
        draft_items(db, tmp_path / "none", client=FakeClient(list(dropped)))
    assert not (tmp_path / "none").exists()

    first = drafting.draftable(drafting.convert_schema(db).residue)[0]
    second = Residue("HR", "TRG_LATER", first.kind, first.reason)
    monkeypatch.setattr(drafting, "draftable", lambda residue: [first, second])
    monkeypatch.setattr(drafting, "_source_text", lambda conn, item: "source")
    judge(PARSED)
    out = tmp_path / "d"
    client = FakeClient([GOOD_ANSWER, *dropped])
    monkeypatch.setattr(drafting, "connect", lambda extra: client)
    result = CliRunner().invoke(
        app, ["draft", "--db", str(db), "--out-dir", str(out), "--model", "other"]
    )
    assert result.exit_code == 1
    said = " ".join(result.output.split())
    assert "stopped at HR.TRG_LATER, 1 of 2 items are in" in said
    assert "Traceback" not in result.output
    assert len(list(out.glob("*.sql"))) == 1
    assert client.models == ["other"] * 4
