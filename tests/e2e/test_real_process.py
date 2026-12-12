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
import textwrap
from contextlib import suppress
from pathlib import Path

import httpx2
import mcp.client.stdio as stdio_module
import pytest
import trustme
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from tests.fakes.itflow import FakeITFlow

from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint
from miautrix_itflow_mcp.models import ToolName
from miautrix_itflow_mcp.storage import Database

PROJECT_ROOT = Path(__file__).resolve().parents[2]
API_KEY = "fake-test-key"
TOKEN = "E2E_FAKE_BEARER_TOKEN_NOT_REAL"


def _identity_file(path: Path, *, role: str = "reader") -> None:
    path.write_text(
        f"[[identity]]\nname='reader'\nrole='{role}'\n"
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
    role: str = "reader",
) -> dict[str, str]:
    identities = tmp_path / "identities.toml"
    _identity_file(identities, role=role)
    env = os.environ.copy()
    env.update(
        {
            "ITFLOW_BASE_URL": itflow_url,
            "ITFLOW_HOST_HEADER": "flow.miautrix.tech",
            "ITFLOW_API_KEY": API_KEY,
            "MCP_SECRET_KEY": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
            "ITFLOW_TIMEOUT_SECONDS": "60",
            "MCP_IDENTITIES_FILE": str(identities),
            "MCP_STDIO_IDENTITY": "reader",
            "MCP_ALLOWED_CLIENT_IDS": "0",
            "MCP_DB_PATH": str(tmp_path / "operations.sqlite3"),
            "MCP_TRANSPORT": transport,
            "MCP_READ_ONLY": "false" if role == "orchestrator" else "true",
            "MCP_BIND": "127.0.0.1",
            "MCP_ALLOWED_SOURCES": "",
        }
    )
    if port is not None:
        env.update(
            {
                "MCP_PORT": str(port),
                "MCP_ALLOWED_HOSTS": f"mcp-flow.miautrix.tech,127.0.0.1:{port}",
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


async def _create_and_read_project_and_task(client: Client, fake: FakeITFlow) -> None:
    ticket = fake.seed_ticket(ticket_id=701, ticket_client_id=0, ticket_project_id=None)
    project_result = await client.call_tool(
        "create_project",
        {
            "project_name": "Round Five E2E Project",
            "client_id": 0,
            "operation_id": "round5-project-operation-001",
        },
    )
    project = project_result.structured_content
    assert project is not None and project["ok"] is True
    project_id = project["entity_id"]
    read_project = await client.call_tool("get_project", {"project_id": project_id})
    assert read_project.structured_content["data"]["project_name"] == "Round Five E2E Project"

    task_result = await client.call_tool(
        "create_task",
        {
            "ticket_id": ticket["ticket_id"],
            "name": "Round Five E2E Task",
            "operation_id": "round5-task-operation-001",
        },
    )
    task = task_result.structured_content
    assert task is not None and task["ok"] is True, task.get("error")
    read_tasks = await client.call_tool("list_tasks", {"ticket_id": ticket["ticket_id"]})
    task_items = read_tasks.structured_content["data"]["items"]
    assert any(item["task_name"] == "Round Five E2E Task" for item in task_items)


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
@pytest.mark.parametrize("transport", ["stdio", "http"])
async def test_real_command_creates_and_reads_project_and_task_without_secrets(
    tmp_path: Path, transport: str
) -> None:
    fake = FakeITFlow()
    stdout_capture = tmp_path / f"{transport}-stdout.bin"
    ca = trustme.CA()
    cert = ca.issue_cert("127.0.0.1")
    cert_file = tmp_path / "round5-cert.pem"
    key_file = tmp_path / "round5-key.pem"
    cert.cert_chain_pems[0].write_to_path(cert_file)
    cert.private_key_pem.write_to_path(key_file)
    if os.name == "posix":
        key_file.chmod(0o600)

    async with fake.loopback() as base_url:
        port = _free_port() if transport == "http" else None
        env = _env(
            tmp_path,
            itflow_url=base_url,
            transport=transport,
            port=port,
            cert=cert_file if port else None,
            key=key_file if port else None,
            role="orchestrator",
        )
        process: subprocess.Popen[str] | None = None
        try:
            if transport == "stdio":
                env["MCP_E2E_STDOUT_CAPTURE"] = str(stdout_capture)
                wrapper = textwrap.dedent(
                    """
                    import os, subprocess, sys, threading
                    child_env = os.environ.copy()
                    capture_path = child_env.pop('MCP_E2E_STDOUT_CAPTURE')
                    server = subprocess.Popen(
                        [sys.executable, '-m', 'miautrix_itflow_mcp', 'run'],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        env=child_env, bufsize=0)
                    capture = open(capture_path, 'wb')
                    def copy(source, target, secondary=None):
                        while True:
                            chunk = os.read(source.fileno(), 4096)
                            if not chunk:
                                break
                            try:
                                target.write(chunk)
                                target.flush()
                            except OSError:
                                break
                            if secondary is not None:
                                secondary.write(chunk)
                                secondary.flush()
                    stdout_thread = threading.Thread(
                        target=copy, args=(server.stdout, sys.stdout.buffer, capture))
                    stderr_thread = threading.Thread(
                        target=copy, args=(server.stderr, sys.stderr.buffer))
                    stdin_thread = threading.Thread(
                        target=copy, args=(sys.stdin.buffer, server.stdin))
                    stdout_thread.start(); stderr_thread.start(); stdin_thread.start()
                    status = server.wait()
                    stdin_thread.join(); stdout_thread.join(); stderr_thread.join()
                    capture.close()
                    raise SystemExit(status)
                    """
                )
                with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as errlog:
                    params = StdioServerParameters(
                        command=sys.executable,
                        args=["-c", wrapper],
                        cwd=PROJECT_ROOT,
                        env=env,
                    )
                    try:
                        async with Client(stdio_client(params, errlog=errlog)) as client:
                            await _create_and_read_project_and_task(client, fake)
                    except BaseException as exc:
                        errlog.seek(0)
                        raise AssertionError(f"stdio command failed: {errlog.read()}") from exc
                    errlog.seek(0)
                    stderr = errlog.read()
                stdout = stdout_capture.read_bytes().decode("utf-8", errors="replace")
            else:
                assert port is not None
                process = _start_http_process(env)
                trust = ssl.create_default_context(cafile=None)
                trust.load_verify_locations(cadata=ca.cert_pem.bytes().decode("ascii"))
                base = f"https://127.0.0.1:{port}"
                await _wait_healthz(base, trust)
                async with (
                    httpx2.AsyncClient(
                        verify=trust, headers={"Authorization": f"Bearer {TOKEN}"}
                    ) as http_client,
                    Client(
                        streamable_http_client(f"{base}/mcp", http_client=http_client)
                    ) as client,
                ):
                    await _create_and_read_project_and_task(client, fake)
                _stop_signal(process)
                process.wait(timeout=15)
                stdout = process.stdout.read() if process.stdout else ""
                stderr = process.stderr.read() if process.stderr else ""
                stdout_capture.write_text(stdout, encoding="utf-8")

            _assert_no_secrets(stdout + stderr)
            database_bytes = (tmp_path / "operations.sqlite3").read_bytes()
            assert API_KEY.encode() not in database_bytes
            assert TOKEN.encode() not in database_bytes
            assert stdout_capture.exists()
        finally:
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()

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


@pytest.mark.anyio
async def test_real_stdio_shutdown_during_uncertain_write_releases_lock_and_replays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeITFlow()
    ticket = fake.seed_ticket(ticket_id=902, ticket_client_id=0, ticket_project_id=None)
    fake.inject_fault(WriteEndpoint.TASKS_CREATE, "read_timeout", after=True)
    async with fake.loopback() as base_url:
        env = _env(tmp_path, itflow_url=base_url, transport="stdio", role="orchestrator")
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "miautrix_itflow_mcp", "run"],
            cwd=PROJECT_ROOT,
            env=env,
        )
        original_create = stdio_module._create_platform_compatible_process
        processes = []

        async def capture_process(*args, **kwargs):
            process = await original_create(*args, **kwargs)
            processes.append(process)
            return process

        monkeypatch.setattr(stdio_module, "_create_platform_compatible_process", capture_process)
        arguments = {
            "ticket_id": ticket["ticket_id"],
            "name": "Round Five interrupted task",
            "operation_id": "round5-interrupted-task-operation",
        }
        async with Client(stdio_client(params)) as client:
            write_task = asyncio.create_task(client.call_tool("create_task", arguments))
            for _ in range(400):
                if fake.calls[WriteEndpoint.TASKS_CREATE.value] >= 1:
                    break
                await asyncio.sleep(0.025)
            else:
                write_task.cancel()
                raise AssertionError("The uncertain task write did not reach ITFlow.")
            assert len(processes) == 1
            processes[0].send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
            with suppress(BaseException):
                await asyncio.wait_for(write_task, timeout=15)
        assert fake.calls[WriteEndpoint.TASKS_CREATE.value] == 1
        # The in-flight write prevents the runner from draining in the graceful
        # window, so a bounded shutdown may report its documented failure code.
        assert processes[0].returncode in (0, 1)

        async with Client(stdio_client(params)) as client:
            replay = await client.call_tool("create_task", arguments)
            assert replay.structured_content is not None
            assert replay.structured_content["ok"] is True
        assert fake.calls[WriteEndpoint.TASKS_CREATE.value] == 1

    database = Database(tmp_path / "operations.sqlite3")
    await database.start()
    await database.close()
