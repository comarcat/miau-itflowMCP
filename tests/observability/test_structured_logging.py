"""What a structured log line may and may not carry (1.12).

The assertion that matters most in this file is
:func:`test_a_field_outside_the_allowlist_is_dropped_not_rewritten`. Everything else is
shape; that one is the safety property. A log file is the least guarded artefact this
project produces -- it is read by whoever has shell, shipped to collectors, and pasted
into tickets -- so the rule is that a field nobody listed does not reach it, whatever its
type and however it was passed.
"""

from __future__ import annotations

import io
import json
import logging

import pytest

from miautrix_itflow_mcp.observability import (
    CALL_LOGGER,
    LOG_FIELDS,
    LOG_FORMATS,
    JsonFormatter,
    allowed_fields,
    configure_logging,
    resolve_log_format,
)
from miautrix_itflow_mcp.observability import HANDLER_NAME as CALL_HANDLER_NAME


def _record(message: str = "tool.call", **fields: object) -> logging.LogRecord:
    record = logging.LogRecord(
        name="miautrix_itflow_mcp.runner",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=(),
        exc_info=None,
    )
    record.fields = fields  # type: ignore[attr-defined]
    return record


def _emitted(**fields: object) -> dict[str, object]:
    parsed = json.loads(JsonFormatter().format(_record(**fields)))
    assert isinstance(parsed, dict)
    return parsed


def test_a_field_outside_the_allowlist_is_dropped_not_rewritten() -> None:
    """The assertion that matters most in this file.

    Not truncated, not hashed, not replaced with a marker: absent. Truncation leaks a
    prefix and a marker tells a reader there is something to go and find.
    """
    line = _emitted(
        tool="update_work_package",
        payload={"ticket_subject": "Customer says the VPN is down"},
        token="s3cret-bearer-value",
        error_message="ITFlow said: ticket 17 belongs to Acme Ltd",
        intent="Investigating the VPN",
    )
    assert line["tool"] == "update_work_package"
    for forbidden in ("payload", "token", "error_message", "intent"):
        assert forbidden not in line
    serialised = json.dumps(line)
    for leaked in ("VPN", "s3cret", "Acme"):
        assert leaked not in serialised


def test_a_non_scalar_under_an_allowed_key_is_dropped_too() -> None:
    """An allowed key is not a licence to serialise a container under it."""
    assert allowed_fields({"tool": ["a", "b"], "reason": {"ticket": "secret"}}) == {}
    assert allowed_fields({"tool": "list_clients"}) == {"tool": "list_clients"}


def test_none_is_kept_because_absent_and_unrecorded_differ() -> None:
    kept = allowed_fields({"project_id": None, "client_id": 17})
    assert kept == {"project_id": None, "client_id": 17}


def test_the_allowlist_names_no_secret_or_content_field() -> None:
    """A guardrail against a future hand adding the convenient field."""
    for forbidden in (
        "payload",
        "payload_json",
        "result",
        "result_json",
        "token",
        "api_key",
        "password",
        "secret",
        "error_message",
        "message",
        "intent",
        "subject",
        "ticket_subject",
        "detail_json",
    ):
        assert forbidden not in LOG_FIELDS, forbidden


def test_a_line_is_one_json_object_with_the_fixed_keys() -> None:
    line = _emitted(tool="list_clients", outcome="ok", duration_ms=12)
    assert set(line) >= {"ts", "level", "logger", "message", "tool", "outcome", "duration_ms"}
    assert line["level"] == "INFO"
    assert line["logger"] == "miautrix_itflow_mcp.runner"
    assert line["message"] == "tool.call"
    assert "\n" not in JsonFormatter().format(_record(tool="list_clients"))


def test_an_exception_is_reported_by_type_and_never_by_traceback() -> None:
    """A traceback can quote a line of data that came from ITFlow."""
    try:
        raise ValueError("ticket 17 of Acme Ltd failed to parse")
    except ValueError:
        record = _record("tool.call")
        import sys

        record.exc_info = sys.exc_info()
        line = json.loads(JsonFormatter().format(record))
    assert line["exception"] == "ValueError"
    assert "Acme" not in json.dumps(line)
    assert "Traceback" not in json.dumps(line)


def test_a_record_without_fields_still_formats() -> None:
    """Every existing call site predates this module and passes no fields."""
    record = logging.LogRecord(
        name="miautrix_itflow_mcp.server",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg="Refused source address %s",
        args=("10.0.0.9",),
        exc_info=None,
    )
    line = json.loads(JsonFormatter().format(record))
    assert line["message"] == "Refused source address 10.0.0.9"
    assert line["level"] == "WARNING"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, "text"),
        ("json", "json"),
        ("JSON", "json"),
        ("  json  ", "json"),
        ("text", "text"),
        ("jsonl", "text"),
        ("", "text"),
        ("yaml", "text"),
    ],
)
def test_an_unknown_format_falls_back_to_text_instead_of_refusing_to_start(
    raw: str | None, expected: str
) -> None:
    """Logging is what explains a failed start; a typo here must not take that away."""
    assert resolve_log_format(raw) == expected


def test_the_accepted_formats_are_exactly_two() -> None:
    assert {"text", "json"} == LOG_FORMATS


def test_configure_logging_replaces_its_own_handler_and_leaves_others_alone() -> None:
    """Twice must not double every line -- and must not evict somebody else's handler.

    The second half is the one that bit: tearing out every root handler also removes the
    one ``pytest``'s ``caplog`` attaches, and three unrelated tests stopped seeing the
    lines they assert on. A library that replaces handlers it did not install breaks its
    host.
    """
    stream = io.StringIO()
    root = logging.getLogger()
    saved = list(root.handlers), root.level
    foreign = logging.StreamHandler(io.StringIO())
    root.addHandler(foreign)
    try:
        configure_logging(stream=stream, log_format="json")
        configure_logging(stream=stream, log_format="json")
        ours = [handler for handler in root.handlers if handler.get_name() == CALL_HANDLER_NAME]
        assert len(ours) == 1
        assert foreign in root.handlers, "a handler this module did not install was evicted"
        logging.getLogger("miautrix_itflow_mcp.test").info(
            "tool.call", extra={"fields": {"tool": "list_clients", "outcome": "ok"}}
        )
        lines = [line for line in stream.getvalue().splitlines() if line]
        assert len(lines) == 1
        assert json.loads(lines[0])["tool"] == "list_clients"
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved[0]:
            root.addHandler(handler)
        root.setLevel(saved[1])


def test_text_mode_does_not_emit_json() -> None:
    stream = io.StringIO()
    root = logging.getLogger()
    saved = list(root.handlers), root.level
    try:
        configure_logging(stream=stream, log_format="text")
        logging.getLogger("miautrix_itflow_mcp.test").warning("Refused source address 10.0.0.9")
        assert stream.getvalue().strip().endswith("Refused source address 10.0.0.9")
        assert not stream.getvalue().strip().startswith("{")
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved[0]:
            root.addHandler(handler)
        root.setLevel(saved[1])


def _with_logging(stream: io.StringIO, log_format: str) -> None:
    configure_logging(stream=stream, log_format=log_format)


def test_the_per_call_line_is_json_mode_only(tmp_path_factory: pytest.TempPathFactory) -> None:
    """In text mode there is no formatter, so a per-call line would be noise with no data.

    Two things are asserted together because they are the same decision: the informative
    line appears only where it can carry its fields, and the failure line appears in both
    modes. The second half is what makes ``audit.persist_failed`` reliable -- it is the
    only record left when the audit table is the thing that failed.
    """
    root = logging.getLogger()
    call_logger = logging.getLogger(CALL_LOGGER)
    saved = list(root.handlers), root.level, call_logger.level
    try:
        text = io.StringIO()
        configure_logging(stream=text, log_format="text")
        call_logger.info("tool.call", extra={"fields": {"tool": "list_clients"}})
        call_logger.error("audit.persist_failed", extra={"fields": {"tool": "list_clients"}})
        assert "tool.call" not in text.getvalue()
        assert "audit.persist_failed" in text.getvalue()

        js = io.StringIO()
        configure_logging(stream=js, log_format="json")
        call_logger.info("tool.call", extra={"fields": {"tool": "list_clients"}})
        lines = [json.loads(line) for line in js.getvalue().splitlines() if line]
        assert [line["message"] for line in lines] == ["tool.call"]
        assert lines[0]["tool"] == "list_clients"
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved[0]:
            root.addHandler(handler)
        root.setLevel(saved[1])
        call_logger.setLevel(saved[2])
