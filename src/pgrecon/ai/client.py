"""The model client: the library, the key, and one way of asking.

Every request goes through ask(), so a refusal, an answer cut short,
or a failed connection ends the same way for each command: one more
try where that can help, then a message instead of a traceback.
"""

import json
import os
import time
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any, TypeVar

from pgrecon.extras import need

KEY = "ANTHROPIC_API_KEY"

# The model every command asks. --model or PGRECON_MODEL names another.
MODEL = "claude-opus-5-6"

# The model's thinking counts against this limit, so it is far above
# the length of any answer. Unused room costs nothing.
MAX_TOKENS = 32000

T = TypeVar("T")


class AiUnavailable(RuntimeError):
    """The model cannot be asked, or did not answer in the agreed form."""


class BadAnswer(AiUnavailable):
    """The model answered, twice, with something that cannot be used."""

    def __init__(self, reason: str, spent: int) -> None:
        super().__init__(reason)
        self.spent = spent


def _load_local_env() -> None:
    """Fill the key from a .env in the working directory.

    A real environment variable always wins. Keep the file out of
    version control.
    """
    if os.environ.get(KEY):
        return
    env = Path(".env")
    if not env.exists():
        return
    # A file in another encoding reads as one without the key.
    for line in env.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if line.startswith(KEY) and "=" in line:
            value = line.split("=", 1)[1].strip().strip('"').strip("'")
            if value:
                os.environ[KEY] = value
            return


def connect(extra: str) -> Any:
    """A client for the model, or the reason there is none."""
    library = need("anthropic", "the anthropic library", extra)
    _load_local_env()
    key = os.environ.get(KEY)
    if not key:
        raise AiUnavailable(
            f"{KEY} is not set; export it or put it in a .env file in the"
            " working directory"
        )
    # The key travels in a request header, which cannot carry these.
    if not key.isascii() or key.split() != [key]:
        raise AiUnavailable(
            f"{KEY} holds a space or a character no key has; copy the key again"
        )
    return library.Anthropic()


def _errors(*places: tuple[str, str]) -> tuple[type[Exception], ...]:
    """The named exception classes, from the libraries present."""
    found: list[type[Exception]] = []
    for module, name in places:
        try:
            found.append(getattr(import_module(module), name))
        except (ImportError, AttributeError):
            continue
    return tuple(found)


def connection_errors() -> tuple[type[Exception], ...]:
    """What a dropped connection raises."""
    # A body cut off mid-stream raises the transport's own error, and
    # the transport differs between versions of the model library.
    return _errors(
        ("anthropic", "APIConnectionError"),
        ("httpx2", "HTTPError"),
        ("httpx", "HTTPError"),
    )


def _one_line(value: object) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= 300 else text[:297] + "..."


def _explain(exc: Exception, model: str) -> str:
    """An error of the API in plain words."""
    status = getattr(exc, "status_code", None)
    detail = _one_line(getattr(exc, "message", None) or exc)
    if status == 401:
        return f"the API did not accept the key in {KEY}"
    if status == 402:
        return f"the API reports a billing problem: {detail}"
    if status == 403:
        return f"the key in {KEY} may not use the model {model}: {detail}"
    if status == 404:
        return f"the API does not know the model {model}; name another with --model"
    if status == 429:
        return f"the API's rate or spending limit is reached: {detail}"
    if status in (400, 413, 422):
        return f"the API refused the request for the model {model}: {detail}"
    return f"the API failed: {detail}"


def _send(client: Any, model: str, request: dict[str, Any]) -> Any:
    """One finished message, or AiUnavailable."""
    dropped = connection_errors()
    failed = _errors(("anthropic", "AnthropicError"))
    last = ""
    # The library repeats a request that fails before the answer
    # starts. An answer that breaks off is ours to ask for again.
    for attempt in range(3):
        if attempt:
            time.sleep(2 * attempt)
        try:
            with client.messages.stream(model=model, **request) as stream:
                return stream.get_final_message()
        except dropped as exc:
            last = f"the connection to the API kept failing: {_one_line(exc)}"
        except failed as exc:
            # An error sent inside a started answer has no error status.
            status = getattr(exc, "status_code", None)
            if status is None or status >= 400:
                raise AiUnavailable(_explain(exc, model)) from exc
            last = _explain(exc, model)
    raise AiUnavailable(last)


def _text(message: Any) -> str:
    """The answer's text; ValueError when it is not a whole answer."""
    reason = message.stop_reason
    if reason == "refusal":
        details = getattr(message, "stop_details", None)
        category = getattr(details, "category", None)
        raise ValueError(
            "the model refused the request" + (f" ({category})" if category else "")
        )
    if reason in ("max_tokens", "model_context_window_exceeded"):
        raise ValueError("the model's answer was cut off at the length limit")
    text = "".join(b.text for b in message.content if b.type == "text")
    if not text.strip():
        raise ValueError("the model's answer was empty")
    return text


def _json(text: str) -> dict[str, Any]:
    """The JSON object in an answer, without the prose around it."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("the model returned no JSON")
    try:
        data: dict[str, Any] = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"the model returned broken JSON: {exc}") from exc
    return data


def ask(
    client: Any,
    system: str,
    messages: list[dict[str, Any]],
    read: Callable[[dict[str, Any]], T],
    *,
    model: str,
    effort: str,
) -> tuple[T, str, int]:
    """Ask for one JSON object and read it: result, answer text, tokens.

    read() turns the object into the result and raises ValueError when
    something is missing. An answer that cannot be used is asked for
    once more, then BadAnswer says what was wrong with the last one.
    """
    request = {
        "max_tokens": MAX_TOKENS,
        "system": system,
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": effort},
        "messages": messages,
    }
    spent = 0
    reason = ""
    for _ in range(2):
        message = _send(client, model, request)
        spent += message.usage.input_tokens + message.usage.output_tokens
        try:
            text = _text(message)
            return read(_json(text)), text, spent
        except ValueError as exc:
            reason = str(exc)
    raise BadAnswer(f"{reason}, on the second try too", spent)
