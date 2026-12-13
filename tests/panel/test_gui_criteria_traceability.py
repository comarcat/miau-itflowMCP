"""Traceability from the 30 panel acceptance criteria (G01-G30) to the tests that measure them.

Why this file exists
--------------------
``docs/GUI-1.5.md`` declares thirty acceptance criteria for the administration panel.
Fifteen of them already carried their identifier inside a test name (``test_g07_...``),
and the other fifteen were measured by tests whose names never mentioned the criterion.
The coverage existed; the *traceability* did not, so nobody could answer "which test
proves G17?" without reading every panel test.

Renaming would not have solved it either: several criteria share one test, and one test
covers several criteria, which a function name cannot express. So the map lives here, and
it is executable. If a mapped test is renamed or deleted, this file fails, which is the
whole point: a traceability table that cannot go stale.

Criteria whose evidence is a live production measurement rather than a test are listed in
``PRODUCTION_ONLY`` with the document that records the measurement. They are not pretended
to be covered by the suite.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

TESTS_ROOT = Path(__file__).resolve().parent.parent

# criterion -> the tests that measure it, as "<path under tests/>::<function>"
GUI_CRITERIA: dict[str, tuple[str, ...]] = {
    "G01": (
        "server/test_sources.py::test_disabled_gui_adds_no_routes_and_preserves_current_route_table",
    ),
    "G02": (
        "panel/test_panel.py::test_panel_auth_cookie_sessions_csrf_and_restart",
        "panel/test_panel.py::test_a_bodiless_delete_is_refused_because_csrf_needs_the_body_token",
    ),
    "G03": ("panel/test_panel.py::test_panel_auth_cookie_sessions_csrf_and_restart",),
    "G04": (
        "panel/test_panel.py::test_sixth_failed_login_is_blocked_without_password_or_length_audit",
        "panel/test_panel.py::test_user_view_shows_safe_last_failed_attempt_and_memory_counter",
    ),
    "G05": ("panel/test_panel.py::test_panel_auth_cookie_sessions_csrf_and_restart",),
    "G06": ("panel/test_panel.py::test_process_restart_discards_sessions",),
    "G07": ("panel/test_round4.py::test_g07_identity_token_is_returned_once_and_never_audited",),
    "G08": ("panel/test_round4.py::test_g08_revocation_reloads_runtime_and_removes_identity",),
    "G09": ("panel/test_panel.py::test_panel_and_mcp_authentication_are_independent",),
    "G10": (
        "panel/test_panel.py::test_panel_and_mcp_authentication_are_independent",
        "server/test_sources.py::test_panel_routes_share_host_origin_checks_and_ignore_mcp_bearer_tokens",
    ),
    "G11": ("panel/test_round4.py::test_g11_allowlist_above_environment_ceiling_changes_nothing",),
    "G12": ("panel/test_round4.py::test_g12_environment_read_only_cannot_be_opened",),
    "G13": ("panel/test_round4.py::test_g13_empty_and_wide_source_networks_are_rejected",),
    "G14": (
        "panel/test_round4.py::test_g14_invalid_settings_leave_database_and_active_generation_unchanged",
    ),
    "G15": ("panel/test_round4.py::test_g15_database_failure_rolls_back_settings_and_audit",),
    "G16": (
        "panel/test_round4.py::test_g16_simultaneous_settings_requests_conflict_instead_of_merging",
    ),
    "G17": (
        "panel/test_panel.py::test_email_change_is_audited_and_user_data_has_no_hash",
        "panel/test_panel.py::test_password_reset_invalidates_all_sessions_and_is_audited",
        "panel/test_round4.py::test_g07_identity_token_is_returned_once_and_never_audited",
    ),
    "G18": ("panel/test_panel.py::test_source_filter_rejects_panel_request_before_authentication",),
    "G19": (
        "deploy/test_mcp_deploy.py::test_installer_migrates_legacy_inputs_and_generates_secret_key",
    ),
    "G20": (
        "deploy/test_mcp_deploy.py::test_upgrade_does_not_activate_15_when_legacy_verification_fails",
    ),
    "G21": (
        "deploy/test_mcp_deploy.py::test_rollback_refuses_a_pre_15_release_before_database_restore",
    ),
    "G22": (
        "storage/test_admin.py::test_envelope_binds_key_type_and_row_and_fails_without_leaking_key",
    ),
    "G23": (
        "panel/test_round4.py::test_g23_missing_encryption_key_names_variable_without_echoing_it",
        "panel/test_round4.py::test_g23_missing_key_prevents_server_context_start",
    ),
    "G24": (
        "panel/test_round4.py::test_g24_secret_rotation_reencrypts_and_rejects_old_key",
        "panel/test_round4.py::test_g24_rotation_cli_reciphers_secret_for_new_environment_key",
    ),
    "G25": ("panel/test_round4.py::test_g25_itflow_address_change_requires_a_reentered_key",),
    "G26": ("panel/test_panel.py::test_password_reset_invalidates_all_sessions_and_is_audited",),
    "G27": (
        "panel/test_panel.py::test_delete_self_last_admin_and_concurrent_last_admin_guard",
        "panel/test_panel.py::test_no_http_verb_creates_a_panel_user",
    ),
    "G28": (
        "panel/test_panel.py::test_audit_view_is_paginated_and_never_returns_itflow_content",
        "panel/test_panel.py::test_audit_search_filters_both_sources_before_server_pagination",
    ),
    "G29": (),
    "G30": (
        "server/test_sources.py::test_disabled_gui_adds_no_routes_and_preserves_current_route_table",
    ),
}

# Criteria the automated suite cannot settle, with the record that does.
PRODUCTION_ONLY: dict[str, str] = {
    "G29": (
        "Dependency review is a comparison of uv.lock between branches, not a runtime "
        "property. Recorded in docs/GUI-1.5.md and commit 396d67a."
    ),
}


def _functions_in(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }


def test_every_gui_criterion_from_g01_to_g30_is_accounted_for() -> None:
    expected = {f"G{number:02d}" for number in range(1, 31)}
    assert set(GUI_CRITERIA) == expected


def test_every_criterion_has_either_a_test_or_a_named_production_record() -> None:
    unmapped = sorted(
        criterion
        for criterion, tests in GUI_CRITERIA.items()
        if not tests and criterion not in PRODUCTION_ONLY
    )
    assert unmapped == [], f"criteria with neither a test nor a production record: {unmapped}"


@pytest.mark.parametrize("criterion", sorted(GUI_CRITERIA))
def test_each_mapped_test_exists_in_the_repository(criterion: str) -> None:
    for reference in GUI_CRITERIA[criterion]:
        relative, _, function = reference.partition("::")
        path = TESTS_ROOT / relative
        assert path.is_file(), f"{criterion} points at a missing file: {relative}"
        assert function in _functions_in(path), (
            f"{criterion} points at {function}, which no longer exists in {relative}"
        )


def test_the_map_names_no_test_twice_for_the_same_criterion() -> None:
    for criterion, tests in GUI_CRITERIA.items():
        assert len(set(tests)) == len(tests), f"{criterion} repeats a test"
