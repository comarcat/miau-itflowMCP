from __future__ import annotations

import asyncio
import hashlib
import os
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

import httpx2
import pytest
import trustme
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from tests.fakes.itflow import FakeITFlow

from miautrix_itflow_mcp.endpoints import ReadEndpoint
from miautrix_itflow_mcp.models import ToolName
from miautrix_itflow_mcp.storage import Database

PROJECT_ROOT = Path(__file__).resolve().parents[2]
API_KEY = "fake-test-key"
TOKEN = "E2E_FAKE_BEARER_TOKEN_NOT_REAL"


def _identity_file(path: Path) -> None:
    path.write_text(
        "[[identity]]\nname='reader'\nrole='reader'\n"
        f"token_sha256='{hashlib.sha256(TOKEN.encode()).hexdigest()}'\nclient_ids=[0]\n",
        encoding="utf-8",
    )


def _env(
    tmp_path: Path,
    *,
    itflow_url: str,
    transport: str,
    port: int | None = None,
    cert: Path | None = None,
    key: Path | None = None,
) -> dict[str, str]:
    identities = tmp_path / "identities.toml"
    _identity_file(identities)
    env = os.environ.copy()
    env.update(
        {
            "ITFLOW_BASE_URL": itflow_url,
            "ITFLOW_API_KEY": API_KEY,
            "ITFLOW_TIMEOUT_SECONDS": "60",
            "MCP_IDENTITIES_FILE": str(identities),
            "MCP_STDIO_IDENTITY": "reader",
            "MCP_ALLOWED_CLIENT_IDS": "0",
            "MCP_DB_PATH": str(tmp_path / "operations.sqlite3"),
            "MCP_TRANSPORT": transport,
            "MCP_BIND": "127.0.0.1",
            "MCP_ALLOWED_SOURCES": "",
        }
    )
    if port is not None:
        env.update(
            {
                "MCP_PORT": str(port),
                "MCP_ALLOWED_HOSTS": f"127.0.0.1:{port}",
                "MCP_ALLOWED_ORIGINS": "",
                "MCP_TLS_CERT_FILE": str(cert),
                "MCP_TLS_KEY_FILE": str(key),
            }
        )
    return env


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _start_http_process(env: dict[str, str]) -> subprocess.Popen[str]:
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    return subprocess.Popen(
        [sys.executable, "-m", "miautrix_itflow_mcp", "run"],
        cwd=PROJECT_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=flags,
    )


async def _wait_healthz(url: str, verify: ssl.SSLContext) -> None:
    async with httpx2.AsyncClient(verify=verify) as raw:
        for _ in range(200):
            try:
                response = await raw.get(f"{url}/healthz", timeout=0.25)
                if response.status_code == 200:
                    return
            except httpx2.HTTPError:
                await asyncio.sleep(0.05)
    raise AssertionError("The MCP subprocess did not start in time.")


def _assert_no_secrets(output: str) -> None:
    for secret in (API_KEY, TOKEN, "?limit=1", "?task_id=1"):
        assert secret not in output


def _stop_signal(process: subprocess.Popen[str]) -> None:
    process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)


@pytest.mark.anyio
async def test_real_stdio_process_uses_real_composition_and_emits_only_protocol(
    tmp_path: Path,
) -> None:
    fake = FakeITFlow()
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as errlog:
        async with fake.loopback() as base_url:
            env = _env(tmp_path, itflow_url=base_url, transport="stdio")
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "miautrix_itflow_mcp", "run"],
                cwd=PROJECT_ROOT,
                env=env,
            )
            async with Client(stdio_client(params, errlog=errlog)) as client:
                listed = await client.list_tools()
                names = [tool.name for tool in listed.tools]
                assert "itflow_health" in names
                assert len(names) == len(set(names))
                assert set(names) <= {tool.value for tool in ToolName}
                result = await client.call_tool("itflow_health", {})
                assert result.structured_content["ok"] is True
                assert result.structured_content["data"]["transport"] == "stdio"
                assert len(fake.requests) == len(ReadEndpoint)
        errlog.seek(0)
        _assert_no_secrets(errlog.read())
    database = Database(tmp_path / "operations.sqlite3")
    await database.start()
    await database.close()


@pytest.mark.anyio
async def test_real_https_process_shutdown_during_call_releases_database_lock(
    tmp_path: Path,
) -> None:
    fake = FakeITFlow()
    ca = trustme.CA()
    cert = ca.issue_cert("127.0.0.1")
    cert_file, key_file, ca_file = (
        tmp_path / "mcp-cert.pem",
        tmp_path / "mcp-key.pem",
        tmp_path / "mcp-ca.pem",
    )
    cert.cert_chain_pems[0].write_to_path(cert_file)
    cert.private_key_pem.write_to_path(key_file)
    ca.cert_pem.write_to_path(ca_file)
    if os.name == "posix":
        key_file.chmod(0o600)
    trust = ssl.create_default_context(cafile=str(ca_file))
    async with fake.loopback() as base_url:
        port = _free_port()
        env = _env(
            tmp_path,
            itflow_url=base_url,
            transport="http",
            port=port,
            cert=cert_file,
            key=key_file,
        )
        process = _start_http_process(env)
        call_task: asyncio.Task[object] | None = None
        try:
            mcp_url = f"https://127.0.0.1:{port}/mcp"
            await _wait_healthz(f"https://127.0.0.1:{port}", trust)
            assert fake.requests == []  # Startup did not contact ITFlow.

            # A competing real process must fail before it can serve on its own port.
            competing_env = dict(env)
            competing_env["MCP_PORT"] = str(_free_port())
            competing_env["MCP_ALLOWED_HOSTS"] = f"127.0.0.1:{competing_env['MCP_PORT']}"
            competing = _start_http_process(competing_env)
            _, competing_stderr = competing.communicate(timeout=10)
            assert competing.returncode == 1
            assert "database is already in use" in competing_stderr.lower()

            with suppress(ExceptionGroup):
                async with (
                    httpx2.AsyncClient(
                        verify=trust, headers={"Authorization": f"Bearer {TOKEN}"}
                    ) as http_client,
                    Client(streamable_http_client(mcp_url, http_client=http_client)) as client,
                ):
                    health = await client.call_tool("itflow_health", {})
                    assert health.structured_content["ok"] is True
                    assert health.structured_content["data"]["transport"] == "http"

                    fake.inject_fault(ReadEndpoint.CLIENTS, "read_timeout")
                    call_task = asyncio.create_task(client.call_tool("itflow_health", {}))
                    for _ in range(200):
                        if fake.calls[ReadEndpoint.CLIENTS.value] >= 2:
                            break
                        await asyncio.sleep(0.025)
                    else:
                        raise AssertionError(
                            f"The slow read did not start; calls={dict(fake.calls)!r}, "
                            f"requests={fake.requests!r}."
                        )

                    _stop_signal(process)
                    with suppress(Exception):
                        await asyncio.wait_for(call_task, timeout=15)
                    stdout, stderr = process.communicate(timeout=20)
                    assert process.returncode == 0, stderr
                    _assert_no_secrets(stdout + stderr)
        finally:
            if call_task is not None and not call_task.done():
                call_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await call_task
            if process.poll() is None:
                process.kill()
                process.wait()

    database = Database(tmp_path / "operations.sqlite3")
    await database.start()
    await database.close()
