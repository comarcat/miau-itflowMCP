"""Drive the administration panel in a real Chromium, not a mocked DOM.

``tests/panel/panel_ui_harness.cjs`` exercises ``panel.js`` against a hand-written fake
DOM. That harness can pass while the real page is broken: a missing element, a stylesheet
that hides a section, a ``fetch`` the browser refuses, a cookie the browser declines to
store. None of those are visible to a fake DOM, and all of them have cost this project a
login (ERR-063).

So this file starts the real Starlette application on a real loopback listener and drives
it with a real browser engine. It is the only test in the suite that can fail for a reason
a browser invents.

Dependencies, reported and not hidden
-------------------------------------
Needs the ``playwright`` package (dev dependency group) **and** its Chromium build, which
is not a Python package and is not downloaded by ``uv sync``::

    uv run playwright install chromium

When Chromium is absent these tests skip with that command in the reason, so the gap shows
in the suite output instead of passing silently. A skip here is a hole in RG16, not a pass.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from starlette.applications import Starlette

from miautrix_itflow_mcp.config import load_settings
from miautrix_itflow_mcp.panel import Panel, password_hash
from miautrix_itflow_mcp.runtime import RuntimeSnapshot
from miautrix_itflow_mcp.server import _RequestGenerationMiddleware
from miautrix_itflow_mcp.storage import Database
from miautrix_itflow_mcp.storage.admin import AdminStorage

playwright_api = pytest.importorskip(
    "playwright.async_api",
    reason="playwright is a dev dependency: run `uv sync --group dev`",
)

KEY = b"0123456789abcdef0123456789abcdef"
PASSWORD = "FAKE-browser-panel-password-long"
ADMIN = "browser-admin"
TOKEN = "FAKE-browser-existing-reader-token"
CHROMIUM_HINT = "Chromium is missing: run `uv run playwright install chromium`"

pytestmark = pytest.mark.anyio


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@asynccontextmanager
async def _served_panel(tmp_path: Path) -> AsyncIterator[tuple[str, AdminStorage]]:
    """Serve the real panel over HTTP on loopback and yield its origin."""
    identities = tmp_path / "identities.toml"
    identities.write_text(
        "[[identity]]\nname='reader'\nrole='reader'\n"
        f"token_sha256='{hashlib.sha256(TOKEN.encode()).hexdigest()}'\nclient_ids=[0]\n",
        encoding="utf-8",
    )
    environment = {
        "ITFLOW_BASE_URL": "https://itflow.example.invalid",
        "ITFLOW_HOST_HEADER": "itflow.example.invalid",
        "ITFLOW_API_KEY": "FAKE-browser-process-api-key",
        "MCP_IDENTITIES_FILE": str(identities),
        "MCP_STDIO_IDENTITY": "reader",
        "MCP_ALLOWED_CLIENT_IDS": "0,1",
        "MCP_ALLOWED_SOURCES": "10.20.0.0/16",
        "MCP_DB_PATH": str(tmp_path / "browser.sqlite3"),
        "MCP_TRANSPORT": "http",
        "MCP_READ_ONLY": "false",
    }
    settings = load_settings(environment)
    database = Database(settings.db_path)
    await database.start()
    runtime: RuntimeSnapshot | None = None
    server: uvicorn.Server | None = None
    task: asyncio.Task[None] | None = None
    try:
        admin = AdminStorage(database, KEY)
        await admin.import_legacy(settings, identities, None)
        await admin.create_admin(ADMIN, "browser@example.test", password_hash(PASSWORD))
        runtime = RuntimeSnapshot(settings)
        admin.snapshot = runtime
        admin.boot_settings = settings
        admin.boot_environment = environment
        await admin.reload()

        port = _free_port()
        origin = f"http://127.0.0.1:{port}"
        panel_app = Starlette(routes=Panel(admin).routes())
        # 127.0.0.1 is a trustworthy origin in Chromium, so the Secure session
        # cookie is still stored even though the scheme here is plain http.
        panel_app.state.allowed_origins = (origin,)
        app = _RequestGenerationMiddleware(panel_app, runtime)
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        )
        task = asyncio.create_task(server.serve())
        deadline = asyncio.get_running_loop().time() + 20
        while not server.started:
            if task.done():  # surface a startup failure instead of hanging
                task.result()
                raise RuntimeError("the panel listener stopped before it started")
            if asyncio.get_running_loop().time() > deadline:
                raise TimeoutError("the panel listener did not start within 20 seconds")
            await asyncio.sleep(0.05)
        yield origin, admin
    finally:
        if server is not None:
            server.should_exit = True
        if task is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(task, timeout=20)
        if runtime is not None:
            await runtime.close()
        await database.close()


@asynccontextmanager
async def _browser_page(origin: str) -> AsyncIterator[Any]:
    async with playwright_api.async_playwright() as driver:
        try:
            browser = await driver.chromium.launch()
        except playwright_api.Error as exc:  # pragma: no cover - environment dependent
            pytest.skip(f"{CHROMIUM_HINT} ({exc})")
        try:
            context = await browser.new_context(base_url=origin)
            page = await context.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on(
                "console",
                lambda message: errors.append(message.text) if message.type == "error" else None,
            )
            page.console_errors = errors  # type: ignore[attr-defined]
            yield page
        finally:
            await browser.close()


async def _sign_in(page: Any, password: str = PASSWORD) -> None:
    await page.goto("/login")
    await page.fill('input[name="username"]', ADMIN)
    await page.fill('input[name="password"]', password)
    await page.click('form[action="/login"] button')


async def _token_digest(page: Any) -> str:
    """Return only a browser-computed digest, never the one-time token itself."""
    return await page.eval_on_selector(
        "#new-token",
        """async el => {
          const bytes = await crypto.subtle.digest(
            "SHA-256", new TextEncoder().encode(el.value.trim()));
          return Array.from(new Uint8Array(bytes),
            byte => byte.toString(16).padStart(2, "0")).join("");
        }""",
    )


async def test_the_real_browser_signs_in_and_every_section_renders(tmp_path: Path) -> None:
    """G02, G03 and the 1.6.0 screens, measured in a browser instead of a fake DOM."""
    async with _served_panel(tmp_path) as (origin, _admin), _browser_page(origin) as page:
        await _sign_in(page)
        await page.wait_for_url(f"{origin}/")
        # Every section the panel claims to have must actually be in the document
        # and visible; a hidden section is the failure the fake DOM cannot see.
        for section in (
            "#identities-section",
            "#settings-section",
            "#users-section",
            "#audit-section",
        ):
            assert await page.is_visible(section), f"{section} did not render in the browser"

        # The three screens have to be populated by panel.js, not merely present.
        await page.wait_for_selector("#identities table", timeout=10_000)
        await page.wait_for_selector("#users table", timeout=10_000)
        await page.wait_for_selector("#admin-audit table", timeout=10_000)
        assert await page.input_value("#allowed-client-ids") != ""
        assert await page.is_visible("#ceilings")

        # The migrated identity is listed, and its token is not.
        identities_text = await page.inner_text("#identities")
        assert "reader" in identities_text
        assert TOKEN not in await page.content()
        assert page.console_errors == []


async def test_the_browser_stores_a_session_cookie_that_javascript_cannot_read(
    tmp_path: Path,
) -> None:
    """G03: HttpOnly and SameSite=Strict as the browser itself reports them."""
    async with _served_panel(tmp_path) as (origin, _admin), _browser_page(origin) as page:
        await _sign_in(page)
        await page.wait_for_url(f"{origin}/")
        cookies = await page.context.cookies()
        session_cookies = [cookie for cookie in cookies if cookie["value"]]
        assert session_cookies, "the browser stored no session cookie"
        for cookie in session_cookies:
            assert cookie["httpOnly"] is True
            assert cookie["secure"] is True
            assert cookie["sameSite"] == "Strict"
        # HttpOnly is only real if script cannot read it.
        assert await page.evaluate("document.cookie") == ""


async def test_a_wrong_password_keeps_the_browser_on_the_sign_in_page(tmp_path: Path) -> None:
    """The panel must not advertise which half of the credential was wrong."""
    async with _served_panel(tmp_path) as (origin, _admin), _browser_page(origin) as page:
        await _sign_in(page, password="FAKE-browser-wrong-password-xx")
        # ERR-064 was found right here: 1.6.0 wrote this message to #status, an
        # element the sign-in page does not have, so the page said nothing at all
        # and threw a TypeError. The fake DOM harness never noticed.
        await page.wait_for_function(
            "() => document.querySelector('#error').textContent.length > 0",
            timeout=10_000,
        )
        assert "Sign-in failed" in await page.inner_text("#error")
        assert page.url.endswith("/login")
        body = await page.content()
        assert "FAKE-browser-wrong-password-xx" not in body
        # A browser exception here means the page is broken even if the text shows.
        assert page.console_errors == [
            "Failed to load resource: the server responded with a status of 401 (Unauthorized)"
        ], page.console_errors


async def test_the_audit_grid_searches_and_pages_in_the_browser(tmp_path: Path) -> None:
    """G28 and the 1.6.0 audit grid: a real submit, a real server round trip."""
    async with _served_panel(tmp_path) as (origin, _admin), _browser_page(origin) as page:
        await _sign_in(page)
        await page.wait_for_selector("#admin-audit table", timeout=10_000)
        before = await page.inner_text("#admin-audit")
        assert "login_succeeded" in before

        await page.fill("#audit-query", "login_succeeded")
        await page.click("#audit-search button")
        await page.wait_for_function(
            "() => !document.querySelector('#admin-audit').innerText.includes('logout')",
            timeout=10_000,
        )
        filtered = await page.inner_text("#admin-audit")
        assert "login_succeeded" in filtered

        await page.click("#clear-audit-search")
        await page.wait_for_function(
            "() => document.querySelector('#audit-query').value === ''", timeout=10_000
        )
        assert page.console_errors == []


async def test_creating_an_identity_shows_its_token_once_in_the_browser(
    tmp_path: Path,
) -> None:
    """G07 through the real page: the token appears once and leaves no copy behind."""
    async with _served_panel(tmp_path) as (origin, admin), _browser_page(origin) as page:
        await page.add_init_script(
            """window.fakeClipboardProbe = { mode: "success", wrote: false };
            Object.defineProperty(navigator, "clipboard", {
              configurable: true,
              get() {
                const probe = window.fakeClipboardProbe;
                if (probe.mode === "absent") return undefined;
                return { writeText: async () => {
                  if (probe.mode === "denied") throw new Error("Clipboard denied.");
                  probe.wrote = true;
                } };
              },
            });"""
        )
        await _sign_in(page)
        await page.wait_for_selector("#identities table", timeout=10_000)

        await page.fill('#create-identity input[name="name"]', "browser-made")
        await page.select_option('#create-identity select[name="role"]', "reader")
        await page.fill('#create-identity input[name="client_ids"]', "0")
        await page.click("#create-identity button[type=submit]")

        await page.wait_for_function(
            "() => document.querySelector('#status').textContent === 'Identity created.' "
            "&& Array.from(document.querySelectorAll('#identities tbody tr'))"
            ".some(row => row.innerText.includes('browser-made'))",
            timeout=10_000,
        )
        token_facts = await page.eval_on_selector(
            "#new-token",
            """async el => {
              const bytes = await crypto.subtle.digest(
                "SHA-256", new TextEncoder().encode(el.value.trim()));
              const sha256 = Array.from(new Uint8Array(bytes),
                byte => byte.toString(16).padStart(2, "0")).join("");
              return {length: el.value.trim().length,
                markupLeak: document.documentElement.outerHTML.includes(el.value), sha256};
            }""",
        )
        assert token_facts["length"] >= 32, "no token was shown to the administrator"
        assert token_facts["markupLeak"] is False
        geometry = await page.eval_on_selector(
            "#token-notice",
            "el => { const r = el.getBoundingClientRect(); return {"
            "top: r.top, bottom: r.bottom, viewport: innerHeight, open: el.open}; }",
        )
        assert geometry["open"] is True
        assert 0 <= geometry["top"] <= geometry["bottom"] <= geometry["viewport"]
        focused_on_token = await page.eval_on_selector(
            "#new-token", "el => document.activeElement === el"
        )
        assert focused_on_token is True

        assert await page.evaluate("window.fakeClipboardProbe.wrote") is False
        await page.evaluate("window.fakeClipboardProbe.mode = 'success'")
        await page.click("#copy-token")
        await page.wait_for_function(
            "() => document.querySelector('#token-status').textContent === 'Token copied.'",
            timeout=10_000,
        )
        assert await page.evaluate("window.fakeClipboardProbe.wrote") is True
        assert await page.inner_text("#status") == "Identity created."

        await page.evaluate("window.fakeClipboardProbe.mode = 'denied'")
        await page.click("#copy-token")
        fallback = "Clipboard unavailable or blocked. The token is selected; copy it manually."
        await page.wait_for_function(
            "() => document.querySelector('#token-status').textContent "
            ".includes('Clipboard unavailable')",
            timeout=10_000,
        )
        assert await page.inner_text("#token-status") == fallback
        fallback_facts = await page.eval_on_selector(
            "#new-token",
            """el => { const r = document.querySelector('#token-notice').getBoundingClientRect();
              const status = document.querySelector('#token-status');
              const sr = status.getBoundingClientRect();
              return {focused: document.activeElement === el,
                selected: el.selectionStart === 0 && el.selectionEnd === el.value.length,
                inViewport: r.top >= 0 && r.bottom <= innerHeight,
                statusInDialog: status.closest('#token-notice')?.open === true,
                statusVisible: getComputedStyle(status).visibility !== 'hidden'
                  && getComputedStyle(status).display !== 'none',
                statusInViewport: sr.top >= 0 && sr.bottom <= innerHeight}; }""",
        )
        assert fallback_facts == {
            "focused": True,
            "selected": True,
            "inViewport": True,
            "statusInDialog": True,
            "statusVisible": True,
            "statusInViewport": True,
        }
        assert await page.inner_text("#status") == "Identity created."

        await page.evaluate("window.fakeClipboardProbe.mode = 'absent'")
        await page.click("#copy-token")
        await page.wait_for_function(
            "() => document.querySelector('#token-status').textContent "
            ".includes('Clipboard unavailable')",
            timeout=10_000,
        )
        assert await page.inner_text("#token-status") == fallback
        await page.click("#select-token")
        selection = await page.eval_on_selector(
            "#new-token",
            "el => { const selected = el.selectionStart === 0 && "
            "el.selectionEnd === el.value.length; "
            "return {focused: document.activeElement === el, selected}; }",
        )
        assert selection == {"focused": True, "selected": True}
        assert await page.inner_text("#token-status") == "Token selected; copy it manually."

        await page.click("#close-token")
        await page.wait_for_selector("#token-notice", state="hidden", timeout=10_000)
        assert await page.input_value("#new-token") == ""
        assert await page.inner_text("#token-status") == ""

        # And the database kept only its digest.
        rows = await admin.database.admin_read(
            lambda db: [
                row[0]
                for row in db.execute(
                    "SELECT token_sha256 FROM identities WHERE name='browser-made'"
                )
            ]
        )
        assert rows == [token_facts["sha256"]]
        assert page.console_errors == []


async def test_sign_out_in_the_browser_ends_the_session_for_good(tmp_path: Path) -> None:
    """G05 and G06 seen from the client: after sign-out the page cannot come back."""
    async with _served_panel(tmp_path) as (origin, _admin), _browser_page(origin) as page:
        await _sign_in(page)
        await page.wait_for_selector("#users table", timeout=10_000)
        await page.fill('#create-identity input[name="name"]', "signout-token")
        await page.fill('#create-identity input[name="client_ids"]', "0")
        await page.click("#create-identity button[type=submit]")
        await page.wait_for_selector("#token-notice", state="visible", timeout=10_000)
        assert await page.eval_on_selector("#new-token", "el => el.value.length >= 32")
        # Invoke the logout handler directly: a native modal correctly makes the
        # background inert, while this assertion targets the handler's cleanup path.
        await page.eval_on_selector("#logout", "el => el.click()")
        await page.wait_for_url(f"{origin}/login", timeout=10_000)
        assert await page.locator("#token-notice").count() == 0

        # Going back to the dashboard must bounce, not render stale data.
        await page.goto("/")
        await page.wait_for_url(f"{origin}/login", timeout=10_000)
        assert await page.is_visible('input[name="password"]')


async def test_rotating_and_reinstating_work_from_the_real_page(tmp_path: Path) -> None:
    """1.7 steps I04 and I05 through the browser, buttons and confirm dialog included."""
    async with _served_panel(tmp_path) as (origin, admin), _browser_page(origin) as page:
        await _sign_in(page)
        await page.wait_for_selector("#identities table", timeout=10_000)

        await page.fill('#create-identity input[name="name"]', "browser-cycle")
        await page.select_option('#create-identity select[name="role"]', "reader")
        await page.fill('#create-identity input[name="client_ids"]', "0")
        await page.click("#create-identity button[type=submit]")
        await page.wait_for_selector("#token-notice", state="visible", timeout=10_000)
        first_digest = await _token_digest(page)
        await page.click("#close-token")

        row = page.locator("#identities tbody tr", has_text="browser-cycle")
        await row.wait_for(timeout=10_000)
        # The stable agent id is on the row, shortened, with the whole value in the title.
        shown_id = await row.locator("code").get_attribute("title")
        assert shown_id is not None
        assert len(shown_id) == 32

        # Rotating the MCP token asks before it breaks the current one.
        page.once("dialog", lambda dialog: dialog.accept())
        await row.get_by_role("button", name="Rotate MCP token").click()
        await page.wait_for_selector("#token-notice", state="visible", timeout=10_000)
        second_digest = await _token_digest(page)
        assert second_digest != first_digest
        await page.click("#select-token")
        selected = await page.eval_on_selector(
            "#new-token", "el => el.selectionStart === 0 && el.selectionEnd === el.value.length"
        )
        assert selected is True
        await page.click("#close-token")
        assert await page.input_value("#new-token") == ""

        # Reopening immediately must survive a queued close event from the old dialog.
        page.once("dialog", lambda dialog: dialog.accept())
        await row.get_by_role("button", name="Rotate MCP token").click()
        await page.wait_for_function(
            "() => document.querySelector('#token-notice').open "
            "&& document.activeElement === document.querySelector('#new-token')",
            timeout=10_000,
        )
        await page.keyboard.press("Escape")
        await page.wait_for_function(
            "() => !document.querySelector('#token-notice').open "
            "&& document.querySelector('#new-token').value === ''",
            timeout=10_000,
        )
        # Reopening immediately must survive a queued close event from the old dialog.
        page.once("dialog", lambda dialog: dialog.accept())
        await row.get_by_role("button", name="Rotate MCP token").click()
        await page.wait_for_function(
            "() => document.querySelector('#token-notice').open "
            "&& document.activeElement === document.querySelector('#new-token')",
            timeout=10_000,
        )
        await page.click("#close-token")

        # Revoke, then bring it back, and check the row says so both times.
        page.once("dialog", lambda dialog: dialog.accept())
        await row.get_by_role("button", name="Revoke").click()
        await page.wait_for_function(
            "() => Array.from(document.querySelectorAll('#identities tbody tr'))"
            ".some((tr) => tr.innerText.includes('browser-cycle')"
            " && tr.innerText.includes('Revoked'))",
            timeout=10_000,
        )
        await (
            page.locator("#identities tbody tr", has_text="browser-cycle")
            .get_by_role("button", name="Reinstate")
            .click()
        )
        await page.wait_for_function(
            "() => Array.from(document.querySelectorAll('#identities tbody tr'))"
            ".some((tr) => tr.innerText.includes('browser-cycle')"
            " && tr.innerText.includes('Enabled'))",
            timeout=10_000,
        )

        # Same identity, not a lookalike: the agent id did not move.
        after = await (
            page.locator("#identities tbody tr", has_text="browser-cycle")
            .locator("code")
            .get_attribute("title")
        )
        assert after == shown_id

        stored = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT enabled,agent_id FROM identities WHERE name='browser-cycle'"
            ).fetchone()
        )
        assert stored[0] == 1
        assert stored[1] == shown_id
        assert await page.input_value("#new-token") == ""
        assert await page.inner_text("#token-status") == ""
        assert page.console_errors == []


async def test_rotating_a_lower_row_keeps_the_one_time_token_in_the_viewport(
    tmp_path: Path,
) -> None:
    """The real browser must keep a rotated fake token actionable below the fold."""
    async with _served_panel(tmp_path) as (origin, admin), _browser_page(origin) as page:
        # Seed only this disposable database. Names sort before the target so its row
        # is below the fold, like an owner rotating an identity in a populated panel.
        for index in range(24):
            await admin.create_identity(
                f"aaa-filler-{index:02d}",
                "reader",
                [0],
                None,
                None,
                ADMIN,
                "127.0.0.1",
            )
        await admin.create_identity(
            "codex-orchestrator",
            "orchestrator",
            [0],
            None,
            None,
            ADMIN,
            "127.0.0.1",
        )
        await _sign_in(page)
        await page.set_viewport_size({"width": 1280, "height": 640})
        row = page.locator("#identities tbody tr", has_text="codex-orchestrator")
        await row.wait_for(timeout=10_000)
        await row.scroll_into_view_if_needed()
        page.once("dialog", lambda dialog: dialog.accept())
        await row.get_by_role("button", name="Rotate MCP token").click()

        # Rotation renders the notice and status without refreshing the identity list.
        # The one-time secret is never copied into Python, logs, or assertion messages.
        await page.wait_for_function(
            "() => document.querySelector('#token-notice').open "
            "&& document.querySelector('#new-token').value.length >= 32 "
            "&& document.querySelector('#status').textContent.includes("
            "'New token issued for codex-orchestrator')",
            timeout=10_000,
        )
        geometry = await page.eval_on_selector(
            "#token-notice",
            "el => { const r = el.getBoundingClientRect(); return {"
            "top: r.top, bottom: r.bottom, height: r.height, "
            "viewport: window.innerHeight, display: getComputedStyle(el).display, "
            "visibility: getComputedStyle(el).visibility}; }",
        )
        assert (
            geometry["display"] != "none"
            and geometry["visibility"] != "hidden"
            and geometry["top"] >= 0
            and geometry["bottom"] <= geometry["viewport"]
        ), "the rotated token notice is not fully visible in the viewport"
        focused = await page.eval_on_selector("#new-token", "el => document.activeElement === el")
        assert focused is True, "the rotated token field did not receive focus"
        await page.click("#select-token")
        selected = await page.eval_on_selector(
            "#new-token",
            "el => document.activeElement === el && el.selectionStart === 0 "
            "&& el.selectionEnd === el.value.length",
        )
        assert selected is True, "the rotated token was not selected for immediate manual copy"
        await page.keyboard.press("Escape")
        await page.wait_for_function(
            "() => !document.querySelector('#token-notice').open "
            "&& document.querySelector('#new-token').value === ''",
            timeout=10_000,
        )
        page.once("dialog", lambda dialog: dialog.accept())
        await row.get_by_role("button", name="Rotate MCP token").click()
        await page.wait_for_function(
            "() => document.querySelector('#token-notice').open "
            "&& document.activeElement === document.querySelector('#new-token')",
            timeout=10_000,
        )
        assert await page.inner_text("#token-status") == ""
        await page.click("#close-token")
        assert await page.input_value("#new-token") == ""
        assert page.console_errors == []


async def test_the_never_expires_checkbox_warns_and_can_be_cancelled(tmp_path: Path) -> None:
    """I06 through the real page: the warning is a gate, and Cancel really cancels.

    The owner asked for the checkbox to carry a security warning that can be confirmed or
    cancelled. A warning nobody can refuse is decoration, so the cancel path is the half
    worth proving: the identity must not be created at all.
    """
    async with _served_panel(tmp_path) as (origin, admin), _browser_page(origin) as page:
        await _sign_in(page)
        await page.wait_for_selector("#identities table", timeout=10_000)

        # The default term is on the form before anybody types anything.
        assert await page.input_value('#create-identity input[name="expires_in_days"]') == "90"

        await page.fill('#create-identity input[name="name"]', "never-cancelled")
        await page.fill('#create-identity input[name="client_ids"]', "0")
        # Ticking "never" makes the checkbox win outright: the term field is not even
        # read, so a stale 90 in it cannot turn into a contradiction the server refuses.
        await page.check('#create-identity input[name="never_expires"]')

        seen: list[str] = []
        pending: list[asyncio.Task[None]] = []

        def refuse(dialog: Any) -> None:
            seen.append(dialog.message)
            # The async API returns a coroutine; it has to be scheduled or the dialog
            # stays open and the click never completes. The task is kept so it cannot be
            # collected before it runs.
            pending.append(asyncio.ensure_future(dialog.dismiss()))

        page.once("dialog", refuse)
        await page.click("#create-identity button[type=submit]")
        await page.wait_for_function(
            "() => document.querySelector('#status') && !document.querySelector('#status').hidden",
            timeout=10_000,
        )
        assert seen and "never expires" in seen[0]
        assert "revoke" in seen[0].lower(), seen[0]
        created = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT count(*) FROM identities WHERE name='never-cancelled'"
            ).fetchone()[0]
        )
        assert created == 0, "cancelling the warning still enrolled the agent"

        # Confirming the same warning does create it, with no deadline at all.
        await page.fill('#create-identity input[name="name"]', "never-confirmed")
        await page.fill('#create-identity input[name="client_ids"]', "0")
        await page.check('#create-identity input[name="never_expires"]')
        page.once("dialog", lambda dialog: pending.append(asyncio.ensure_future(dialog.accept())))
        await page.click("#create-identity button[type=submit]")
        await page.wait_for_selector("#token-notice", state="visible", timeout=10_000)
        await page.click("#close-token")

        stored = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT expires_at FROM identities WHERE name='never-confirmed'"
            ).fetchone()[0]
        )
        assert stored is None
        row = page.locator("#identities tbody tr", has_text="never-confirmed")
        await row.wait_for(timeout=10_000)
        assert "Never" in await row.inner_text()
        assert page.console_errors == []


async def test_a_chosen_term_shows_as_a_date_on_the_row(tmp_path: Path) -> None:
    """The table has to say when a token dies, or the expiry is invisible until it bites."""
    async with _served_panel(tmp_path) as (origin, _admin), _browser_page(origin) as page:
        await _sign_in(page)
        await page.wait_for_selector("#identities table", timeout=10_000)
        await page.fill('#create-identity input[name="name"]', "short-lived")
        await page.fill('#create-identity input[name="client_ids"]', "0")
        await page.fill('#create-identity input[name="expires_in_days"]', "5")
        await page.click("#create-identity button[type=submit]")
        await page.wait_for_selector("#token-notice", state="visible", timeout=10_000)
        await page.click("#close-token")

        row = page.locator("#identities tbody tr", has_text="short-lived")
        await row.wait_for(timeout=10_000)
        text = await row.inner_text()
        assert "(5d)" in text or "(4d)" in text, text
        assert page.console_errors == []


async def test_a_narrowed_identity_shows_its_tool_rule_on_the_row(tmp_path: Path) -> None:
    """I07 through the real page: the narrowing is typed, stored and visible."""
    async with _served_panel(tmp_path) as (origin, admin), _browser_page(origin) as page:
        await _sign_in(page)
        await page.wait_for_selector("#identities table", timeout=10_000)

        await page.fill('#create-identity input[name="name"]', "no-closing")
        await page.select_option('#create-identity select[name="role"]', "orchestrator")
        await page.fill('#create-identity input[name="client_ids"]', "0")
        await page.fill(
            '#create-identity input[name="denied_tools"]',
            "resolve_work_package, complete_task",
        )
        await page.click("#create-identity button[type=submit]")
        await page.wait_for_selector("#token-notice", state="visible", timeout=10_000)
        await page.click("#close-token")

        row = page.locator("#identities tbody tr", has_text="no-closing")
        await row.wait_for(timeout=10_000)
        text = await row.inner_text()
        assert "never resolve_work_package, complete_task" in text, text

        stored = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT denied_tools_json FROM identities WHERE name='no-closing'"
            ).fetchone()[0]
        )
        assert stored == '["resolve_work_package", "complete_task"]'
        assert page.console_errors == []


async def test_editing_a_scope_from_the_real_page_keeps_the_token(tmp_path: Path) -> None:
    """Step 6 through the browser: the same form edits, and the credential survives."""
    async with _served_panel(tmp_path) as (origin, admin), _browser_page(origin) as page:
        await _sign_in(page)
        await page.wait_for_selector("#identities table", timeout=10_000)

        await page.fill('#create-identity input[name="name"]', "editable")
        await page.select_option('#create-identity select[name="role"]', "orchestrator")
        await page.fill('#create-identity input[name="client_ids"]', "0")
        await page.click("#create-identity button[type=submit]")
        await page.wait_for_selector("#token-notice", state="visible", timeout=10_000)
        token_digest = await _token_digest(page)
        await page.click("#close-token")

        row = page.locator("#identities tbody tr", has_text="editable")
        await row.wait_for(timeout=10_000)
        await row.get_by_role("button", name="Edit scopes").click()

        # The form is now an edit form: the name is locked and the button says so.
        assert (
            await page.get_attribute('#create-identity input[name="name"]', "readonly") is not None
        )
        assert await page.inner_text("#create-identity button[type=submit]") == "Save changes"

        await page.fill('#create-identity input[name="project_ids"]', "7")
        await page.fill('#create-identity input[name="denied_tools"]', "resolve_work_package")
        await page.click("#create-identity button[type=submit]")
        await page.wait_for_function(
            "() => Array.from(document.querySelectorAll('#identities tbody tr'))"
            ".some((tr) => tr.innerText.includes('editable')"
            " && tr.innerText.includes('resolve_work_package'))",
            timeout=10_000,
        )

        stored = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT token_sha256,project_ids_json FROM identities WHERE name='editable'"
            ).fetchone()
        )
        assert stored[0] == token_digest, "the edit reissued the token"
        assert stored[1] == "[7]"
        # And the form went back to enrolling, rather than silently staying in edit mode.
        assert await page.inner_text("#create-identity button[type=submit]") == "Create identity"
        assert page.console_errors == []
