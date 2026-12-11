"""Escaping and HTML-to-text behaviour."""

from __future__ import annotations

import pytest

from miautrix_itflow_mcp.models import Identity, Role
from miautrix_itflow_mcp.text import (
    contains_ref,
    from_itflow_html,
    operation_ref,
    strip_operation_refs,
    to_itflow_html,
)

SAMPLES = [
    "plain text",
    "a < b && c > d",
    '<script>alert("x")</script>',
    "line one\nline two\n\nline four",
    'it\'s "quoted" & <b>bold</b>',
    "&amp; stays literal &lt;",
    "unicode: ñ é 日本語",
]


def test_escaping_removes_markup() -> None:
    out = to_itflow_html('<img src=x onerror="alert(1)">\nnext')
    assert "<img" not in out
    assert "<" not in out.replace("<br>", "")
    assert out.endswith("<br>next")


@pytest.mark.parametrize("sample", SAMPLES)
def test_round_trip(sample: str) -> None:
    assert from_itflow_html(to_itflow_html(sample)) == sample


def test_crlf_is_normalised() -> None:
    assert from_itflow_html(to_itflow_html("a\r\nb")) == "a\nb"


def test_script_and_style_content_is_dropped() -> None:
    html = "<p>keep</p><script>steal()</script><style>p{x:y}</style><p>this</p>"
    assert from_itflow_html(html) == "keep\nthis"


def test_unterminated_script_is_dropped() -> None:
    assert "alert" not in from_itflow_html("before<script>alert(1)")


def test_block_tags_and_entities() -> None:
    assert from_itflow_html("<p>a &amp; b</p><div>c<br>d</div>") == "a & b\nc\nd"


@pytest.mark.parametrize(
    "bad",
    ["<", "<<<>>>", "<a href=", "</p></div>", "<!-- x", "&#xZZ; &bogus;", "<p><b>x", "\x00<\x00"],
)
def test_malformed_html_never_raises(bad: str) -> None:
    assert isinstance(from_itflow_html(bad), str)


def test_none_and_empty() -> None:
    assert from_itflow_html(None) == ""
    assert from_itflow_html("") == ""


def test_operation_ref_is_stable_and_per_identity() -> None:
    a = Identity("a", Role.READER, frozenset({0}))
    b = Identity("b", Role.READER, frozenset({0}))
    secret = b"s" * 32
    ref = operation_ref(a, "op-12345678", secret)
    assert ref == operation_ref(a, "op-12345678", secret)
    assert ref != operation_ref(b, "op-12345678", secret)
    assert ref != operation_ref(a, "op-87654321", secret)
    assert ref != operation_ref(a, "op-12345678", b"t" * 32)
    assert ref.startswith("MCP-REF:") and len(ref) == len("MCP-REF:") + 16


def test_contains_ref_survives_html_round_trip() -> None:
    ref = operation_ref(Identity("a", Role.READER, frozenset({0})), "op-12345678", b"s" * 32)
    stored = to_itflow_html(f"details\n{ref}")
    assert contains_ref(stored, ref)
    assert contains_ref(from_itflow_html(stored), ref)
    assert not contains_ref(stored + "0", ref)
    assert not contains_ref("nothing here", ref)


def test_caller_supplied_references_are_removed_case_insensitively() -> None:
    assert strip_operation_refs("a MCP-REF:deadbeef and mCp-ReF:anything z") == "a  and  z"
