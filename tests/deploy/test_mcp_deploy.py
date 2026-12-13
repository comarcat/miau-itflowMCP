from __future__ import annotations

import argparse
import ast
import contextlib
import hashlib
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from deploy.database_helper import _HASH_CHUNK_SIZE, _sha256_file  # noqa: E402
from deploy.database_helper import _parser as database_helper_parser  # noqa: E402
from deploy.mcp_deploy import (  # noqa: E402
    BootGuardDenied,
    DeployError,
    Paths,
    System,
    backup,
    boot_guard,
    bundle_schema,
    cleanup_tls_after_commit,
    dispatch,
    isolation_paths,
    migrate_database,
    migrate_legacy_configuration,
    parse_env,
    parser,
    prune_tls_generations,
    read_database_schema,
    release_unit,
    remove_legacy_tls_files,
    rollback_plan,
    service_check,
    start_service,
    upgrade,
    verify_bundle,
)

sys.path.insert(0, str(ROOT / "src"))
from miautrix_itflow_mcp.__main__ import _parser as server_parser  # noqa: E402


def test_database_hash_streams_a_large_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = tmp_path / "large-backup.sqlite3"
    payload.write_bytes(os.urandom(_HASH_CHUNK_SIZE * 3 + 17))
    read_sizes: list[int] = []
    expected = hashlib.sha256(payload.read_bytes()).hexdigest()
    original_open = Path.open

    class TrackingReader:
        def __init__(self, wrapped: Any) -> None:
            self.wrapped = wrapped

        def __enter__(self) -> TrackingReader:
            return self

        def __exit__(self, *args: Any) -> Any:
            return self.wrapped.__exit__(*args)

        def read(self, size: int) -> bytes:
            read_sizes.append(size)
            return self.wrapped.read(size)

    def tracked_open(path: Path, *args: Any, **kwargs: Any) -> Any:
        stream = original_open(path, *args, **kwargs)
        return TrackingReader(stream) if path == payload else stream

    monkeypatch.setattr(Path, "open", tracked_open)
    assert _sha256_file(payload) == expected
    assert read_sizes and max(read_sizes) == _HASH_CHUNK_SIZE


def test_env_parser_accepts_values_and_rejects_shell_syntax() -> None:
    assert parse_env(b"MCP_BIND=127.0.0.1\n# note\nMCP_PORT=8765\n") == {
        "MCP_BIND": "127.0.0.1",
        "MCP_PORT": "8765",
    }
    with pytest.raises(DeployError):
        parse_env(b"MCP_BIND=$(touch /tmp/no)\n")


def test_installer_migrates_legacy_inputs_and_generates_secret_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from deploy import mcp_deploy
    from miautrix_itflow_mcp.storage.admin import decrypt_secret, secret_key_from_environment

    etc = tmp_path / "etc"
    etc.mkdir()
    state = tmp_path / "state"
    db_path = state / "mcp.sqlite3"
    identities = etc / "identities.toml"
    token = "FAKE-installer-migration-token"
    identities.write_text(
        "[[identity]]\nname='legacy-reader'\nrole='reader'\n"
        f"token_sha256='{hashlib.sha256(token.encode()).hexdigest()}'\nclient_ids=[0]\n",
        encoding="utf-8",
    )
    identity_source = identities.read_bytes()
    key_file = etc / "itflow-key"
    key_file.write_text("FAKE-installer-api-key", encoding="utf-8")
    key_source = key_file.read_bytes()
    (etc / "server.env").write_text(
        f"MCP_DB_PATH={db_path.as_posix()}\nMCP_IDENTITIES_FILE={identities.as_posix()}\n"
        f"ITFLOW_API_KEY_FILE={key_file.as_posix()}\nITFLOW_BASE_URL=https://legacy.invalid\n"
        "ITFLOW_HOST_HEADER=legacy.invalid\nMCP_STDIO_IDENTITY=legacy-reader\n"
        "MCP_GUI_ENABLED=false\n",
        encoding="utf-8",
    )
    (etc / "network.env").write_text(
        "MCP_ALLOWED_CLIENT_IDS=0\nMCP_READ_ONLY=true\n", encoding="utf-8"
    )
    system = System(Paths(etc=etc, state=state))
    calls: list[list[str]] = []
    system.write = lambda path, data, _mode=0o644: path.write_bytes(data)  # type: ignore[method-assign]

    def run(argv, *, env=None, **_kwargs):
        calls.append(list(argv))
        script = argv[-1]
        source = f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r});\n" + script
        with patch.dict(os.environ, dict(env or {}), clear=True):
            exec(compile(source, "migration-test", "exec"), {})  # noqa: S102 -- exercise installer script.
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    system.run = run  # type: ignore[method-assign]
    release = tmp_path / "release"
    release.mkdir()
    monkeypatch.setattr(mcp_deploy, "USER", "fake-service-user")
    migrate_legacy_configuration(system, release)

    env_data = parse_env((etc / "server.env").read_bytes())
    master = secret_key_from_environment(env_data["MCP_SECRET_KEY"])
    assert len(master) == 32
    assert (etc / "server.env").read_text().count("MCP_SECRET_KEY=") == 1
    assert "# MCP 1.5: active value is in SQLite; retained seed: ITFLOW_BASE_URL=" in (
        (etc / "server.env").read_text()
    )
    assert "# MCP 1.5: active value is in SQLite; retained seed: ITFLOW_HOST_HEADER=" in (
        (etc / "server.env").read_text()
    )
    assert not identities.exists() and not key_file.exists()
    assert Path(f"{identities}.migrated").is_file()
    assert Path(f"{key_file}.migrated").is_file()
    assert Path(f"{identities}.migrated").read_bytes() == identity_source
    assert Path(f"{key_file}.migrated").read_bytes() == key_source
    import sqlite3

    with sqlite3.connect(db_path) as connection:
        identity = connection.execute(
            "SELECT token_sha256,client_ids_json FROM identities WHERE name='legacy-reader'"
        ).fetchone()
        envelope = connection.execute(
            "SELECT algorithm,version,key_id,nonce,ciphertext FROM mcp_secrets "
            "WHERE key='itflow_api_key' AND identity_name IS NULL"
        ).fetchone()
        settings = dict(connection.execute("SELECT key,value_json FROM mcp_settings"))
        raw = db_path.read_bytes()
    assert identity == (hashlib.sha256(token.encode()).hexdigest(), "[0]")
    assert decrypt_secret(master, "itflow_api_key", "primary", tuple(envelope)) == (
        "FAKE-installer-api-key"
    )
    assert b"FAKE-installer-api-key" not in raw
    assert master not in raw
    assert env_data["MCP_SECRET_KEY"].encode("ascii") not in raw
    assert settings["read_only"] == "true"
    assert json.loads(settings["itflow_base_url"]) == "https://legacy.invalid"
    assert json.loads(settings["itflow_host_header"]) == "legacy.invalid"
    boot_environment = parse_env((etc / "server.env").read_bytes())
    boot_environment.update(parse_env((etc / "network.env").read_bytes()))
    Path(f"{identities}.migrated").unlink()
    Path(f"{key_file}.migrated").unlink()
    with patch.dict(os.environ, boot_environment, clear=True):
        from miautrix_itflow_mcp.__main__ import _legacy_import_complete, _settings_from_database

        assert _legacy_import_complete(str(db_path))
        active = _settings_from_database()
    assert active.itflow_base_url == "https://legacy.invalid"
    assert active.itflow_api_key.reveal() == "FAKE-installer-api-key"
    output = capsys.readouterr()
    assert "FAKE-installer-api-key" not in output.out + output.err
    assert all("FAKE-installer-api-key" not in str(call) for call in calls)


def test_secret_key_is_preserved_when_already_present() -> None:
    from deploy.mcp_deploy import ensure_secret_key

    encoded = "QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUE="
    value, generated = ensure_secret_key(f"MCP_SECRET_KEY={encoded}\n".encode())
    assert value == f"MCP_SECRET_KEY={encoded}\n".encode()
    assert generated is False


def test_rollback_refuses_a_pre_15_release_before_database_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deploy import mcp_deploy

    base = tmp_path / "opt"
    current = base / "current"
    previous = base / "releases" / "release-0123456789abcdef"
    current.mkdir(parents=True)
    previous.mkdir(parents=True)
    etc = tmp_path / "etc"
    deploy_dir = tmp_path / "deploy"
    deploy_dir.mkdir()
    (deploy_dir / "rollback.json").write_text(
        json.dumps({"previous": previous.name, "schema": 4}), encoding="utf-8"
    )
    system = System(Paths(base=base, etc=etc, deploy=deploy_dir))
    monkeypatch.setattr(mcp_deploy, "bundle_schema", lambda release: 5 if release == current else 4)
    monkeypatch.setattr(
        mcp_deploy,
        "database_helper",
        lambda *_args, **_kwargs: pytest.fail("database restore planning must not run"),
    )
    with pytest.raises(DeployError, match=r"anterior a 1\.5\.0"):
        rollback_plan(system, yes=True)


def test_upgrade_does_not_activate_15_when_legacy_verification_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deploy import mcp_deploy

    base = tmp_path / "opt"
    current = base / "current"
    current.mkdir(parents=True)
    releases = base / "releases"
    new = releases / "release-0123456789abcdef"
    new.mkdir(parents=True)
    system = System(Paths(base=base, etc=tmp_path / "etc", state=tmp_path / "state"))
    activated: list[Path] = []
    backups: list[bool] = []

    def take_backup(*_args: Any) -> dict[str, object]:
        backups.append(True)
        return {"name": "saved.sqlite", "schema": 4, "sha256": "a" * 64}

    monkeypatch.setattr(mcp_deploy, "require_root", lambda _system: None)
    monkeypatch.setattr(mcp_deploy, "install", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(mcp_deploy, "verify_bundle", lambda _bundle: "digest")
    monkeypatch.setattr(mcp_deploy, "release_name", lambda *_args: new.name)
    monkeypatch.setattr(mcp_deploy, "bundle_schema", lambda _release: 5)
    monkeypatch.setattr(mcp_deploy, "migrate_database", lambda *_args: None)
    monkeypatch.setattr(
        mcp_deploy,
        "backup",
        take_backup,
    )
    monkeypatch.setattr(
        mcp_deploy,
        "migrate_legacy_configuration",
        lambda *_args: (_ for _ in ()).throw(DeployError("verification failed")),
    )
    monkeypatch.setattr(mcp_deploy, "restore_database", lambda *_args: None)
    monkeypatch.setattr(mcp_deploy, "activate", lambda _system, release: activated.append(release))
    monkeypatch.setattr(system, "active", lambda: False)
    monkeypatch.setattr(system, "stop_and_drain", lambda *_args: None)
    with pytest.raises(DeployError, match="verification failed"):
        upgrade(system, tmp_path / "bundle", was_active=False)
    assert backups == [True]
    assert activated == [current]
    assert new not in activated


@pytest.mark.skipif(os.name == "nt", reason="deployment symlinks are POSIX paths")
def test_boot_guard_checks_release_unit_and_database_not_interruption_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deploy import mcp_deploy

    etc = tmp_path / "etc"
    base = tmp_path / "opt"
    release = base / "releases" / "release-0123456789abcdef"
    release.mkdir(parents=True)
    etc.mkdir()
    (etc / "operation-interrupted").write_text("interrupted\n")
    (base / "current").symlink_to(release)
    paths = Paths(base=base, etc=etc, unit=tmp_path / "unit.service")
    unit_bytes = b"expected unit"
    paths.unit.write_bytes(unit_bytes)
    (release / "unit.sha256").write_text(hashlib.sha256(unit_bytes).hexdigest() + "\n")
    system = System(paths)
    monkeypatch.setattr(mcp_deploy, "bundle_schema", lambda _: 4)
    monkeypatch.setattr(mcp_deploy, "read_database_schema", lambda _path: 4)
    monkeypatch.setenv("MCP_DB_PATH", "/var/lib/fake.sqlite")
    boot_guard(system)

    paths.unit.write_bytes(b"old unit")
    with pytest.raises(BootGuardDenied):
        boot_guard(system)
    paths.unit.write_bytes(unit_bytes)
    monkeypatch.setattr(mcp_deploy, "read_database_schema", lambda _path: 3)
    with pytest.raises(BootGuardDenied, match="por detrás"):
        boot_guard(system)


def test_start_on_active_service_checks_health_without_restarting_or_stopping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deploy import mcp_deploy

    system = System(Paths(etc=tmp_path / "etc", state=tmp_path / "state"))
    calls: list[list[str]] = []
    monkeypatch.setattr(mcp_deploy, "service_check", lambda _system: None)
    monkeypatch.setattr(system, "active", lambda: True)
    monkeypatch.setattr(system, "health", lambda _path: None)
    monkeypatch.setattr(system, "run", lambda argv, **_kwargs: calls.append(list(argv)))
    start_service(system)
    assert calls == [["systemctl", "enable", mcp_deploy.SERVICE]]


def test_start_reports_pending_operation_after_confirming_healthy_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from deploy import mcp_deploy

    system = System(Paths(etc=tmp_path / "etc", state=tmp_path / "state"))
    calls: list[list[str]] = []
    monkeypatch.setattr(mcp_deploy, "service_check", lambda _system: None)
    monkeypatch.setattr(system, "active", lambda: True)
    monkeypatch.setattr(system, "health", lambda _path: None)
    monkeypatch.setattr(system, "operation_record", lambda: {"operation": "upgrade"})
    monkeypatch.setattr(system, "run", lambda argv, **_kwargs: calls.append(list(argv)))

    start_service(system)

    assert calls == [["systemctl", "enable", mcp_deploy.SERVICE]]
    output = capsys.readouterr().out
    assert "servicio ya está sano" in output
    assert "upgrade" in output
    assert "Repita el comando upgrade" in output


@pytest.mark.skipif(os.name == "nt", reason="deployment symlinks are POSIX paths")
def test_same_bundle_upgrade_reports_actual_state_and_rejects_intent_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from deploy import mcp_deploy

    base = tmp_path / "opt"
    release = base / "releases" / "release-0123456789abcdef"
    release.mkdir(parents=True)
    (base / "current").symlink_to(release)
    etc = tmp_path / "etc"
    etc.mkdir()
    unit = tmp_path / "unit.service"
    expected_unit = b"unit"
    unit.write_bytes(expected_unit)
    system = System(Paths(base=base, etc=etc, unit=unit))
    bundle = tmp_path / "bundle"

    monkeypatch.setattr(mcp_deploy, "require_root", lambda _system: None)
    monkeypatch.setattr(mcp_deploy, "install", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(mcp_deploy, "verify_bundle", lambda _bundle: "digest")
    monkeypatch.setattr(mcp_deploy, "release_name", lambda *_args: release.name)
    monkeypatch.setattr(mcp_deploy, "bundle_schema", lambda _bundle: 4)
    monkeypatch.setattr(mcp_deploy, "database_helper", lambda *_args: {"schema": 4})
    monkeypatch.setattr(mcp_deploy, "release_unit", lambda *_args: expected_unit)

    def run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        output = str(unit).encode() if "FragmentPath" in argv[2] else b"no"
        return subprocess.CompletedProcess(argv, 0, output)

    monkeypatch.setattr(
        system,
        "run",
        run,
    )

    states = iter([True, True])
    health_calls: list[Path] = []
    monkeypatch.setattr(system, "active", lambda: next(states))
    monkeypatch.setattr(system, "health", lambda path: health_calls.append(path))
    with pytest.raises(DeployError, match="estado real del servicio"):
        upgrade(system, bundle, was_active=False)
    assert not health_calls

    states = iter([True, True, True])
    monkeypatch.setattr(system, "active", lambda: next(states))
    upgrade(system, bundle, was_active=True)
    assert health_calls == [etc / "network.env"]
    assert capsys.readouterr().out.strip() == (
        f"Upgrade completado: {release.name}; servicio=activo."
    )


@pytest.mark.skipif(os.name == "nt", reason="deployment symlinks are POSIX paths")
def test_same_bundle_upgrade_rechecks_service_after_health_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from deploy import mcp_deploy

    base = tmp_path / "opt"
    release = base / "releases" / "release-0123456789abcdef"
    release.mkdir(parents=True)
    (base / "current").symlink_to(release)
    etc = tmp_path / "etc"
    etc.mkdir()
    unit = tmp_path / "unit.service"
    unit.write_bytes(b"unit")
    system = System(Paths(base=base, etc=etc, unit=unit))
    bundle = tmp_path / "bundle"
    monkeypatch.setattr(mcp_deploy, "require_root", lambda _system: None)
    monkeypatch.setattr(mcp_deploy, "install", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(mcp_deploy, "verify_bundle", lambda _bundle: "digest")
    monkeypatch.setattr(mcp_deploy, "release_name", lambda *_args: release.name)
    monkeypatch.setattr(mcp_deploy, "bundle_schema", lambda _bundle: 4)
    monkeypatch.setattr(mcp_deploy, "database_helper", lambda *_args: {"schema": 4})
    monkeypatch.setattr(mcp_deploy, "release_unit", lambda *_args: b"unit")
    monkeypatch.setattr(
        system,
        "run",
        lambda argv, **_kwargs: subprocess.CompletedProcess(
            argv, 0, str(unit).encode() if "FragmentPath" in argv[2] else b"no"
        ),
    )
    states = iter([True, False])
    monkeypatch.setattr(system, "active", lambda: next(states))
    health_calls: list[Path] = []
    monkeypatch.setattr(system, "health", lambda path: health_calls.append(path))

    with pytest.raises(DeployError, match="Tras comprobar la salud"):
        upgrade(system, bundle, was_active=True)
    assert health_calls == [etc / "network.env"]
    assert "Upgrade completado" not in capsys.readouterr().out


def test_start_cli_does_not_recover_other_pending_operation_before_health_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from deploy import mcp_deploy

    system = System(Paths(etc=tmp_path / "etc", state=tmp_path / "state"))
    calls: list[list[str]] = []
    monkeypatch.setattr(mcp_deploy, "System", lambda: system)
    monkeypatch.setattr(mcp_deploy, "require_root", lambda _system: None)
    monkeypatch.setattr(mcp_deploy, "isolation_paths", lambda *_args: {})
    monkeypatch.setattr(mcp_deploy, "preflight", lambda *_args: None)
    monkeypatch.setattr(system, "lock", lambda: contextlib.nullcontext())
    monkeypatch.setattr(system, "active", lambda: True)
    monkeypatch.setattr(system, "operation_record", lambda: {"operation": "upgrade"})
    monkeypatch.setattr(mcp_deploy, "service_check", lambda _system: None)
    monkeypatch.setattr(system, "health", lambda _path: None)
    monkeypatch.setattr(system, "run", lambda argv, **_kwargs: calls.append(list(argv)))

    assert mcp_deploy.main(["start"]) == 0
    assert calls == [["systemctl", "enable", mcp_deploy.SERVICE]]
    output = capsys.readouterr().out
    assert "servicio ya está sano" in output
    assert "Repita el comando upgrade" in output


@pytest.mark.skipif(os.name == "nt", reason="deployment symlinks are POSIX paths")
def test_service_check_rejects_unprepared_configured_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deploy import mcp_deploy

    paths = Paths(base=tmp_path / "opt", etc=tmp_path / "etc")
    paths.etc.mkdir()
    release = paths.base / "releases" / "release-0123456789abcdef"
    release.mkdir(parents=True)
    (paths.base / "current").symlink_to(release)
    (paths.etc / "server.env").write_text("MCP_DB_PATH=/var/lib/other.sqlite3\n")
    (paths.etc / "network.env").write_text("MCP_BIND=127.0.0.1\nMCP_PORT=8765\n")
    system = System(paths)
    monkeypatch.setattr(mcp_deploy, "bundle_schema", lambda _release: 4)
    monkeypatch.setattr(mcp_deploy, "read_database_schema", lambda _path: None)

    with pytest.raises(DeployError, match=r"base SQLite configurada.*install o upgrade"):
        service_check(system)


@pytest.mark.skipif(os.name == "nt", reason="secure unlink uses POSIX directory descriptors")
def test_secure_key_removal_overwrites_open_inode_before_unlink(tmp_path: Path) -> None:
    key = tmp_path / "old-key.pem"
    original = b"fake-private-key-material"
    key.write_bytes(original)
    descriptor = os.open(key, os.O_RDONLY)
    try:
        System.secure_remove_key(key)
        assert not key.exists()
        assert os.read(descriptor, len(original)) == b"\0" * len(original)
    finally:
        os.close(descriptor)


@pytest.mark.skipif(os.name == "nt", reason="secure unlink uses POSIX directory descriptors")
def test_legacy_and_generation_keys_are_zeroed_through_open_descriptors(tmp_path: Path) -> None:
    paths = Paths(state=tmp_path / "state", deploy=tmp_path / "deploy", etc=tmp_path / "etc")
    paths.state.mkdir()
    paths.deploy.mkdir()
    paths.tls_root.mkdir(parents=True)
    legacy = paths.state / "mcp-server-key.pem"
    previous = paths.deploy / "tls-previous-key.pem"
    generation = paths.tls_root / "gen-old"
    generation.mkdir()
    generation_key = generation / "server-key.pem"
    originals = (
        b"legacy fake private key",
        b"previous fake private key",
        b"generation fake private key",
    )
    legacy.write_bytes(originals[0])
    previous.write_bytes(originals[1])
    generation_key.write_bytes(originals[2])
    descriptors = [os.open(path, os.O_RDONLY) for path in (legacy, previous, generation_key)]
    try:
        remove_legacy_tls_files(System(paths))
        prune_tls_generations(System(paths), keep=None)
        for descriptor, original in zip(descriptors, originals, strict=True):
            assert os.read(descriptor, len(original)) == b"\0" * len(original)
    finally:
        for descriptor in descriptors:
            os.close(descriptor)


@pytest.mark.skipif(os.name == "nt", reason="secure unlink uses POSIX directory descriptors")
def test_legacy_tls_conversion_zeroes_current_and_old_generation_keys(
    tmp_path: Path,
) -> None:
    paths = Paths(state=tmp_path / "state", deploy=tmp_path / "deploy", etc=tmp_path / "etc")
    paths.state.mkdir()
    paths.deploy.mkdir()
    current = paths.state / "tls" / "current"
    generation = paths.state / "tls" / "gen-old"
    generation.mkdir(parents=True)
    current.symlink_to(generation)
    keys = [generation / "server-key.pem"]
    keys[0].write_bytes(b"old generation key")
    flat = paths.state / "mcp-server-key.pem"
    flat.write_bytes(b"flat legacy key")
    descriptors = [os.open(key, os.O_RDONLY) for key in (*keys, flat)]
    originals = [key.stat().st_size for key in (*keys, flat)]
    try:
        remove_legacy_tls_files(System(paths))
        assert not (paths.state / "tls").exists()
        assert not flat.exists()
        for descriptor, size in zip(descriptors, originals, strict=True):
            assert os.read(descriptor, size) == b"\0" * size
    finally:
        for descriptor in descriptors:
            os.close(descriptor)


def test_tls_cleanup_failure_after_commit_is_reported_without_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from deploy import mcp_deploy

    system = System(
        Paths(etc=tmp_path / "etc", state=tmp_path / "state", deploy=tmp_path / "deploy")
    )
    system.p.etc.mkdir()
    system.p.state.mkdir()
    system.p.deploy.mkdir()

    def fail_prune(_system: System, _keep: str | None) -> None:
        raise PermissionError("injected cleanup failure")

    monkeypatch.setattr(mcp_deploy, "prune_tls_generations", fail_prune)
    cleanup_tls_after_commit(system, "gen-current")
    assert "posterior a la confirmación" in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="TLS generations use POSIX symlinks")
def test_tls_prune_interruption_after_deleting_old_generation_keeps_confirmed_listener(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from deploy import mcp_deploy

    paths = Paths(etc=tmp_path / "etc", state=tmp_path / "state", deploy=tmp_path / "deploy")
    paths.etc.mkdir()
    paths.state.mkdir()
    paths.deploy.mkdir()
    system = System(paths)
    old = paths.tls_root / "gen-old"
    old.mkdir(parents=True)
    (old / "fullchain.pem").write_bytes(b"old certificate")
    (old / "server-key.pem").write_bytes(b"old fake key")
    paths.tls_current.symlink_to(old)
    (paths.etc / "network.env").write_text(
        f"MCP_BIND=10.1.2.3\nMCP_PORT=8765\nMCP_TLS_CERT_FILE={paths.tls_chain}\n"
        f"MCP_TLS_KEY_FILE={paths.tls_key}\n"
    )
    cert = tmp_path / "new-cert.pem"
    key = tmp_path / "new-key.pem"
    cert.write_bytes(b"new certificate")
    key.write_bytes(b"new fake key")

    def prepare(_system: System, cert_data: bytes, key_data: bytes) -> Path:
        generation = paths.tls_root / f"gen-{len(list(paths.tls_root.glob('gen-*')))}"
        generation.mkdir(parents=True)
        (generation / "fullchain.pem").write_bytes(cert_data)
        (generation / "server-key.pem").write_bytes(key_data)
        return generation

    def interrupt_after_pruning(_system: System, keep: str | None) -> None:
        assert keep == paths.tls_current.resolve().name
        mcp_deploy.System.remove(system, old)
        raise KeyboardInterrupt("injected prune interruption")

    monkeypatch.setattr(mcp_deploy, "require_root", lambda _system: None)
    monkeypatch.setattr(mcp_deploy, "validate_bind_address", lambda *_args: None)
    monkeypatch.setattr(mcp_deploy, "validate_public_certificate", lambda *_args: None)
    monkeypatch.setattr(mcp_deploy, "prepare_tls_generation", prepare)
    monkeypatch.setattr(mcp_deploy, "tls_previous_pair", lambda *_args: (b"old cert", b"old key"))
    monkeypatch.setattr(mcp_deploy, "service_check", lambda _system: None)
    monkeypatch.setattr(mcp_deploy, "reset_failed_if_needed", lambda _system: None)
    monkeypatch.setattr(mcp_deploy, "ensure_serving_certificate", lambda *_args: None)
    monkeypatch.setattr(mcp_deploy, "prune_tls_generations", interrupt_after_pruning)
    monkeypatch.setattr(system, "user_exists", lambda: True)
    monkeypatch.setattr(system, "active", lambda: True)
    monkeypatch.setattr(system, "owner", lambda *_args: None)
    monkeypatch.setattr(system, "mode", lambda *_args: None)
    monkeypatch.setattr(
        system, "run", lambda argv, **_kwargs: subprocess.CompletedProcess(argv, 0, b"", b"")
    )
    health_checks: list[Path] = []
    monkeypatch.setattr(system, "health", lambda path: health_checks.append(path))

    mcp_deploy.configure_public_tls(
        system,
        argparse.Namespace(
            bind="10.1.2.3",
            allowed_sources="10.1.0.0/16",
            cert=cert,
            key=key,
        ),
    )

    confirmed = paths.tls_current.resolve(strict=True)
    assert confirmed.is_dir() and confirmed.name != old.name
    assert not old.exists()
    assert health_checks == [paths.etc / "network.env"]
    assert "limpieza TLS posterior a la confirmación" in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="TLS generations use POSIX symlinks")
def test_tls_health_failure_rolls_back_without_pruning_previous_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deploy import mcp_deploy

    paths = Paths(etc=tmp_path / "etc", state=tmp_path / "state", deploy=tmp_path / "deploy")
    paths.etc.mkdir()
    paths.state.mkdir()
    paths.deploy.mkdir()
    system = System(paths)
    old = paths.tls_root / "gen-old"
    old.mkdir(parents=True)
    (old / "fullchain.pem").write_bytes(b"old cert")
    (old / "server-key.pem").write_bytes(b"old key")
    paths.tls_current.symlink_to(old)
    network = paths.etc / "network.env"
    network.write_text(
        f"MCP_BIND=10.1.2.3\nMCP_TLS_CERT_FILE={paths.tls_chain}\nMCP_TLS_KEY_FILE={paths.tls_key}\n"
    )
    cert, key = tmp_path / "cert", tmp_path / "key"
    cert.write_bytes(b"new cert")
    key.write_bytes(b"new key")

    prepared_generations: list[Path] = []

    def prepare(_system: System, cert_data: bytes, key_data: bytes) -> Path:
        name = "gen-previous-copy" if not prepared_generations else "gen-new"
        generation = paths.tls_root / name
        generation.mkdir(parents=True)
        (generation / "fullchain.pem").write_bytes(cert_data)
        (generation / "server-key.pem").write_bytes(key_data)
        prepared_generations.append(generation)
        return generation

    monkeypatch.setattr(mcp_deploy, "require_root", lambda _system: None)
    monkeypatch.setattr(mcp_deploy, "validate_bind_address", lambda *_args: None)
    monkeypatch.setattr(mcp_deploy, "validate_public_certificate", lambda *_args: None)
    monkeypatch.setattr(mcp_deploy, "prepare_tls_generation", prepare)
    monkeypatch.setattr(mcp_deploy, "tls_previous_pair", lambda *_args: (b"old cert", b"old key"))
    monkeypatch.setattr(mcp_deploy, "service_check", lambda _system: None)
    monkeypatch.setattr(mcp_deploy, "reset_failed_if_needed", lambda _system: None)
    monkeypatch.setattr(mcp_deploy, "ensure_serving_certificate", lambda *_args: None)
    monkeypatch.setattr(system, "user_exists", lambda: True)
    monkeypatch.setattr(system, "active", lambda: True)
    monkeypatch.setattr(system, "owner", lambda *_args: None)
    monkeypatch.setattr(system, "mode", lambda *_args: None)
    monkeypatch.setattr(
        system, "run", lambda argv, **_kwargs: subprocess.CompletedProcess(argv, 0, b"", b"")
    )
    health = iter((DeployError("first verification failed"), None, None))
    monkeypatch.setattr(
        system,
        "health",
        lambda _path: (lambda result: (_ for _ in ()).throw(result) if result else None)(
            next(health)
        ),
    )
    prune_calls: list[str | None] = []
    monkeypatch.setattr(
        mcp_deploy, "prune_tls_generations", lambda _system, keep: prune_calls.append(keep)
    )

    with pytest.raises(DeployError, match="first verification failed"):
        mcp_deploy.configure_public_tls(
            system,
            argparse.Namespace(bind="10.1.2.3", allowed_sources="10.1.0.0/16", cert=cert, key=key),
        )

    restored = paths.tls_current.resolve(strict=True)
    assert restored == paths.tls_root / "gen-previous-copy"
    assert (restored / "fullchain.pem").is_file()
    assert not (paths.tls_root / "gen-new").exists()
    assert not prune_calls


def test_deploy_migrates_schema_as_service_user_before_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deploy import mcp_deploy

    release = tmp_path / "release"
    release.mkdir()
    system = System(Paths(state=tmp_path / "state"))
    calls: list[list[str]] = []
    monkeypatch.setattr(system, "run", lambda argv, **_kwargs: calls.append(list(argv)))
    monkeypatch.setattr(mcp_deploy, "database_path", lambda _system: "/state/operations.sqlite3")
    monkeypatch.setattr(mcp_deploy, "database_helper", lambda *args: {"schema": 3})
    monkeypatch.setattr(mcp_deploy, "bundle_schema", lambda _release: 3)
    migrate_database(system, release)
    assert len(calls) == 1
    assert calls[0][:5] == [
        "runuser",
        "-u",
        mcp_deploy.USER,
        "--",
        str(release / "venv/bin/python"),
    ]
    assert calls[0][-1] == "/state/operations.sqlite3"


def test_bundle_schema_reads_migrations_from_installed_release(tmp_path: Path) -> None:
    migrations = (
        tmp_path / "venv/lib/python3.13/site-packages/miautrix_itflow_mcp/storage/migrations"
    )
    migrations.mkdir(parents=True)
    (migrations / "001_initial.sql").write_text("SELECT 1;")
    (migrations / "004_audit.sql").write_text("SELECT 1;")
    assert bundle_schema(tmp_path) == 4


def test_guard_reads_sqlite_schema_without_writing(tmp_path: Path) -> None:
    database = tmp_path / "operations.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA user_version=4")
    assert read_database_schema(database) == 4


@pytest.mark.skipif(os.name == "nt", reason="server isolation paths are POSIX paths")
def test_isolation_paths_positive_control_and_release_unit_render(tmp_path: Path) -> None:
    config = tmp_path / "itflow/config.php"
    uploads = tmp_path / "itflow/uploads"
    sockets = tmp_path / "run/mysqld"
    config.parent.mkdir(parents=True)
    config.write_text("fake config")
    uploads.mkdir()
    sockets.mkdir(parents=True)
    raw = (
        f"WEB_CONFIG_FILE={config}\nWEB_UPLOADS_DIR={uploads}\nMARIADB_SOCKET_DIR={sockets}\n"
    ).encode()
    paths = Paths(
        base=tmp_path / "opt",
        etc=tmp_path / "etc",
        state=tmp_path / "state",
        deploy=tmp_path / "deploy",
        unit=tmp_path / "unit.service",
    )
    paths.etc.mkdir()
    (paths.etc / "server.env").write_bytes(raw)
    release = paths.base / "releases" / "release-0123456789abcdef"
    release.mkdir(parents=True)
    (release / "unit.service").write_text(
        "InaccessiblePaths=@WEB_CONFIG_FILE@ @WEB_UPLOADS_DIR@ @MARIADB_SOCKET_DIR@\n"
    )
    assert isolation_paths(System(paths), raw) == (str(config), str(uploads), str(sockets))
    rendered = release_unit(System(paths), release).decode()
    assert f"InaccessiblePaths={config} {uploads} {sockets}" in rendered
    assert "# Miautrix release: release-0123456789abcdef" in rendered
    assert Paths(etc=tmp_path / "etc", state=tmp_path / "state").tls_root == tmp_path / "etc/tls"
    unit_template = (ROOT / "deploy/assemble-release.sh").read_text()
    assert "RestartPreventExitStatus=78" in unit_template
    assert "ExecStart=/usr/bin/python3 -I" in unit_template and "guarded-run" in unit_template
    config.unlink()
    with pytest.raises(DeployError):
        isolation_paths(System(paths), raw)


def test_isolation_check_rejects_missing_configured_paths(tmp_path: Path) -> None:
    config = tmp_path / "itflow/config.php"
    uploads = tmp_path / "itflow/uploads"
    sockets = tmp_path / "run/mysqld"
    config.parent.mkdir(parents=True)
    config.write_text("fake config")
    uploads.mkdir()
    sockets.mkdir(parents=True)
    helper = ROOT / "deploy/check-isolation.py"
    base_env = os.environ.copy()
    base_env.update(
        {
            "WEB_CONFIG_FILE": str(config),
            "WEB_UPLOADS_DIR": str(uploads),
            "MARIADB_SOCKET_DIR": str(sockets),
        }
    )

    config.rename(config.with_name("config.php.missing"))
    result = subprocess.run(  # noqa: S603 -- fixed checked-in helper and interpreter.
        [sys.executable, str(helper)],
        env=base_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "does not exist" in result.stderr


def test_isolation_check_rejects_visible_itflow_paths(tmp_path: Path) -> None:
    config = tmp_path / "itflow/config.php"
    uploads = tmp_path / "itflow/uploads"
    sockets = tmp_path / "run/mysqld"
    config.parent.mkdir(parents=True)
    config.write_text("fake config")
    uploads.mkdir()
    sockets.mkdir(parents=True)
    result = subprocess.run(  # noqa: S603 -- fixed checked-in helper.
        [sys.executable, str(ROOT / "deploy/check-isolation.py")],
        env={
            **os.environ,
            "WEB_CONFIG_FILE": str(config),
            "WEB_UPLOADS_DIR": str(uploads),
            "MARIADB_SOCKET_DIR": str(sockets),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "readable" in result.stderr


def test_bundle_rejects_empty_changed_missing_and_unlisted_files(tmp_path: Path) -> None:
    payload = tmp_path / "payload.txt"
    payload.write_text("immutable")
    checksum = hashlib.sha256(payload.read_bytes()).hexdigest()
    (tmp_path / "SHA256SUMS").write_text(f"{checksum}  payload.txt\n")
    assert verify_bundle(tmp_path)
    payload.write_text("tampered")
    with pytest.raises(DeployError):
        verify_bundle(tmp_path)
    payload.unlink()
    with pytest.raises(DeployError):
        verify_bundle(tmp_path)
    (tmp_path / "SHA256SUMS").write_text("")
    with pytest.raises(DeployError):
        verify_bundle(tmp_path)


def test_bundle_accepts_sha256sum_binary_marker(tmp_path: Path) -> None:
    payload = tmp_path / "payload.whl"
    payload.write_bytes(b"wheel bytes")
    checksum = hashlib.sha256(payload.read_bytes()).hexdigest()
    (tmp_path / "SHA256SUMS").write_text(f"{checksum} *payload.whl\n")
    assert verify_bundle(tmp_path)


def test_cli_subcommands_and_arguments_parse() -> None:
    cli = parser()
    for argv in (
        ["install", "--bundle", "bundle"],
        ["upgrade", "--bundle", "bundle"],
        ["rollback", "--yes"],
        ["set-network", "--loopback"],
        [
            "set-network",
            "--bind",
            "10.0.0.5",
            "--allowed-sources",
            "10.0.0.0/24",
            "--cert",
            "server.crt",
            "--key",
            "server.key",
        ],
        ["start"],
        ["status"],
        ["backup"],
        ["check"],
        ["guarded-run"],
        ["admin-create", "first-admin", "admin@example.test"],
        ["preflight"],
        ["uninstall", "--yes"],
        [
            "configure-public-tls",
            "--bind",
            "10.11.1.30",
            "--allowed-sources",
            "10.11.1.0/24",
            "--cert",
            "origin.pem",
            "--key",
            "origin-key.pem",
        ],
    ):
        assert cli.parse_args(argv).command
    with pytest.raises(SystemExit):
        cli.parse_args(["configure"])
    with pytest.raises(SystemExit):
        cli.parse_args(["upgrade", "--bundle", "x", "--mistyped"])


def test_deploy_admin_create_delegates_to_venv_interpreter_without_password_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = Paths(base=tmp_path / "opt", etc=tmp_path / "etc")
    paths.etc.mkdir(parents=True)
    (paths.etc / "server.env").write_text(
        "MCP_DB_PATH=/var/lib/fake/state.sqlite3\nMCP_SECRET_KEY=FAKE-secret-key-value\n",
        encoding="utf-8",
    )
    captured: list[str] = []

    def execv(_path: str, argv: list[str]) -> None:
        captured.extend(argv)

    monkeypatch.setattr(os, "execv", execv)
    args = parser().parse_args(["admin-create", "first-admin", "admin@example.test"])
    dispatch(System(paths), args)
    assert captured[-3:] == ["admin-create", "first-admin", "admin@example.test"]
    assert "FAKE-secret-key-value" not in captured


def test_runbook_deployment_commands_parse_with_real_parsers() -> None:
    runbook = (ROOT / "docs/RUNBOOK.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```[^\n]*\n(.*?)```", runbook, flags=re.DOTALL)
    assert blocks
    deployment_commands = 0
    server_commands = 0
    helper_commands = 0
    for block in blocks:
        for line in block.splitlines():
            deploy_match = re.search(r"python3\s+-I\s+([^\s'\"]*mcp_deploy\.py)([^\n;&|]*)", line)
            if deploy_match:
                arguments = shlex.split(deploy_match.group(2).strip())
                parser().parse_args(arguments)
                deployment_commands += 1

            server_match = re.search(
                r"([^\s'\"]*/miautrix-itflow-mcp)\s+(new-token|check|run)(?:\s|$)",
                line,
            )
            if server_match:
                server_parser().parse_args([server_match.group(2)])
                server_commands += 1

            helper_match = re.search(
                r"database_helper\.py\s+(backup|restore|integrity|list)([^\n;&|]*)", line
            )
            if helper_match:
                arguments = [helper_match.group(1), *shlex.split(helper_match.group(2).strip())]
                database_helper_parser().parse_args(arguments)
                helper_commands += 1

    assert deployment_commands >= 10
    assert server_commands >= 1
    assert helper_commands == 3


def test_health_uses_public_host_for_tls_sni(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = Paths(etc=tmp_path / "etc")
    paths.etc.mkdir()
    network = paths.etc / "network.env"
    network.write_text(
        "MCP_BIND=10.11.1.30\n"
        "MCP_PORT=8765\n"
        "MCP_ALLOWED_HOSTS=mcp-flow.miautrix.tech\n"
        "MCP_TLS_CERT_FILE=/etc/mcp/fullchain.pem\n"
    )
    system = System(paths)
    monkeypatch.setattr(system, "active", lambda: True)
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(argv)
        output = b"notAfter=Dec 12 00:00:00 2027 GMT\n" if "-enddate" in argv else b"ok"
        return subprocess.CompletedProcess(argv, 0, output, b"")

    monkeypatch.setattr(system, "run", fake_run)
    system.health(network)

    curl = [c for c in calls if c and c[0] == "curl"]
    assert len(curl) == 1
    assert "--resolve" in curl[0]
    assert "mcp-flow.miautrix.tech:8765:10.11.1.30" in curl[0]
    assert "--insecure" not in curl[0]
    assert "--cacert" in curl[0]
    assert curl[0][-1] == "https://mcp-flow.miautrix.tech:8765/healthz"


def test_service_check_uses_the_unit_environment(tmp_path: Path) -> None:
    paths = Paths(
        base=tmp_path / "opt",
        etc=tmp_path / "etc",
        state=tmp_path / "state",
        deploy=tmp_path / "deploy",
        unit=tmp_path / "unit.service",
    )
    paths.etc.mkdir()
    (paths.etc / "server.env").write_text(
        "ITFLOW_BASE_URL=https://192.0.2.123\nMCP_BIND=127.0.0.1\n"
    )
    (paths.etc / "network.env").write_text("MCP_PORT=8765\nMCP_BIND=127.0.0.2\n")
    system = System(paths)
    calls: list[tuple[list[str], dict[str, str] | None]] = []

    def record(argv: list[str], *, env: dict[str, str] | None = None) -> None:
        calls.append((argv, env))

    system.run = record  # type: ignore[method-assign]
    service_check(system)
    assert len(calls) == 1
    argv, environment = calls[0]
    assert argv[0:4] == ["runuser", "--preserve-environment", "-u", "miautrix-itflow-mcp"]
    assert environment is not None
    assert environment["ITFLOW_BASE_URL"] == "https://192.0.2.123"
    assert environment["MCP_BIND"] == "127.0.0.2"
    assert environment["MCP_PORT"] == "8765"
    assert environment["PATH"].startswith("/usr/local/sbin:")


def test_service_check_prints_local_confirmation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = Paths(etc=tmp_path / "etc", base=tmp_path / "opt")
    paths.etc.mkdir()
    (paths.etc / "server.env").write_text("ITFLOW_BASE_URL=https://example.invalid\n")
    (paths.etc / "network.env").write_text("MCP_BIND=127.0.0.1\nMCP_PORT=8765\n")
    system = System(paths)
    system.run = lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, b"", b"")  # type: ignore[method-assign]

    service_check(system)

    assert capsys.readouterr().out == "Configuración válida; no se contactó ITFlow.\n"


def test_backup_pruning_preserves_the_rollback_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = Paths(
        base=tmp_path / "opt",
        etc=tmp_path / "etc",
        state=tmp_path / "state",
        deploy=tmp_path / "deploy",
    )
    paths.deploy.mkdir()
    (paths.deploy / "rollback.json").write_text('{"backup":"database-schema-3.sqlite3"}')
    names = [f"database-{index:02}.sqlite3" for index in range(15)]
    names[14] = "database-schema-3.sqlite3"
    names.append("database-obsolete.sqlite3")
    deleted: list[str] = []

    def helper(
        _system: System,
        _release: Path,
        operation: str,
        _database: str,
        name: str | None = None,
        _digest: str | None = None,
    ) -> dict[str, object]:
        if operation == "backup":
            return {"name": "database-current.sqlite3"}
        if operation == "list":
            return {"backups": names}
        if operation == "delete":
            assert name is not None
            deleted.append(name)
            return {}
        raise AssertionError(operation)

    monkeypatch.setattr("deploy.mcp_deploy.database_helper", helper)
    result = backup(System(paths), tmp_path / "release")

    assert result["name"] == "database-current.sqlite3"
    assert "database-schema-3.sqlite3" not in deleted
    assert deleted == ["database-obsolete.sqlite3"]


@pytest.mark.skipif(os.name == "nt", reason="deployment symlinks are POSIX paths")
def test_status_reports_a_missing_rollback_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = Paths(
        base=tmp_path / "opt",
        etc=tmp_path / "etc",
        state=tmp_path / "state",
        deploy=tmp_path / "deploy",
        unit=tmp_path / "unit.service",
    )
    current = paths.base / "releases" / "release-0123456789abcdef"
    previous = paths.base / "releases" / "release-fedcba9876543210"
    current.mkdir(parents=True)
    previous.mkdir(parents=True)
    (paths.base / "current").symlink_to(current, target_is_directory=True)
    paths.etc.mkdir()
    paths.deploy.mkdir()
    (paths.deploy / "rollback.json").write_text(
        '{"backup":"database-schema-3.sqlite3","previous":"release-fedcba9876543210"}'
    )
    system = System(paths)
    monkeypatch.setattr(system, "active", lambda: False)
    system.run = lambda argv, **_kwargs: subprocess.CompletedProcess(  # type: ignore[method-assign]
        argv, 0, b"/unit.service\n", b""
    )
    monkeypatch.setattr(
        "deploy.mcp_deploy.database_helper", lambda *_args, **_kwargs: {"backups": []}
    )

    from deploy.mcp_deploy import status

    status(system)

    assert "rollback-target-backup=missing\n" in capsys.readouterr().out


def test_status_reports_15_backup_as_forensic_only_without_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = Paths(
        base=tmp_path / "opt",
        etc=tmp_path / "etc",
        state=tmp_path / "state",
        deploy=tmp_path / "deploy",
        unit=tmp_path / "unit.service",
    )
    current = paths.base / "current"
    previous = paths.base / "releases" / "release-0123456789abcdef"
    current.mkdir(parents=True)
    previous.mkdir(parents=True)
    paths.etc.mkdir()
    paths.deploy.mkdir()
    (paths.deploy / "rollback.json").write_text(
        json.dumps({"backup": "backup.sqlite3", "previous": previous.name}), encoding="utf-8"
    )
    system = System(paths)
    monkeypatch.setattr(system, "active", lambda: False)
    system.run = lambda argv, **_kwargs: subprocess.CompletedProcess(  # type: ignore[method-assign]
        argv, 0, b"", b""
    )
    monkeypatch.setattr(
        "deploy.mcp_deploy.bundle_schema", lambda release: 5 if release == current else 4
    )
    monkeypatch.setattr(
        "deploy.mcp_deploy.database_helper",
        lambda *_args, **_kwargs: {"backups": ["backup.sqlite3"]},
    )

    from deploy.mcp_deploy import status

    status(system)

    output = capsys.readouterr().out
    assert "rollback=unavailable-before-1.5\n" in output
    assert "rollback-target-backup=available-forensic-only\n" in output


@pytest.mark.skipif(os.name == "nt", reason="release scripts use POSIX shebangs")
def test_venv_console_scripts_use_the_stable_current_path(tmp_path: Path) -> None:
    paths = Paths(base=tmp_path / "opt")
    venv = tmp_path / "building/venv"
    scripts = venv / "bin"
    scripts.mkdir(parents=True)
    executable = scripts / "miautrix-itflow-mcp"
    executable.write_text(f"#!{venv}/bin/python\nprint('ok')\n")
    executable.chmod(0o755)

    System(paths).stabilize_venv_scripts(venv)

    assert executable.read_text().startswith(f"#!{paths.base}/current/venv/bin/python\n")
    assert executable.stat().st_mode & 0o777 == 0o755


def test_system_commands_use_argument_vectors_without_shell() -> None:
    tree = ast.parse((ROOT / "deploy/mcp_deploy.py").read_text())
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "subprocess"
    ]
    assert calls
    assert all(call.func.attr == "run" for call in calls)
    assert all(
        not any(
            k.arg == "shell" and isinstance(k.value, ast.Constant) and k.value.value
            for k in call.keywords
        )
        for call in calls
    )


def _completed(argv: list[str], returncode: int = 0, stdout: bytes = b"") -> Any:
    return subprocess.CompletedProcess(argv, returncode, stdout, b"")


def test_tls_material_refuses_missing_pems_without_touching_openssl(tmp_path: Path) -> None:
    """ERR-042: set-network --bind without PEMs must refuse, not raise TypeError."""
    from deploy import mcp_deploy

    system = System(Paths(etc=tmp_path / "etc", state=tmp_path / "state"))
    calls: list[list[str]] = []
    system.run = lambda argv, **_kwargs: calls.append(list(argv))  # type: ignore[method-assign]
    for cert, key in ((None, None), ("cert.pem", None), (None, "key.pem")):
        with pytest.raises(DeployError, match="certificado servidor y clave"):
            mcp_deploy.validate_tls_material(system, "10.0.0.5", cert, key)
    assert calls == []


def test_tls_material_accepts_a_dns_only_certificate_for_the_public_host(
    tmp_path: Path,
) -> None:
    """ERR-043: the D-23 origin certificate carries no IP SAN and must still pass."""
    from deploy import mcp_deploy

    system = System(Paths(etc=tmp_path / "etc", state=tmp_path / "state"))
    calls: list[list[str]] = []

    def run(argv: list[str], **_kwargs: Any) -> Any:
        calls.append(list(argv))
        if "-checkhost" in argv:
            return _completed(argv)
        if "-checkip" in argv:
            return _completed(argv, returncode=1)
        return _completed(argv, stdout=b"PUBKEY")

    system.run = run  # type: ignore[method-assign]
    mcp_deploy.validate_tls_material(system, "10.0.0.5", "cert.pem", "key.pem")
    assert not any("-checkip" in call for call in calls)
    assert any("-checkhost" in call for call in calls)


def test_tls_material_refuses_a_certificate_covering_neither_name_nor_address(
    tmp_path: Path,
) -> None:
    from deploy import mcp_deploy

    system = System(Paths(etc=tmp_path / "etc", state=tmp_path / "state"))

    def run(argv: list[str], **_kwargs: Any) -> Any:
        if "-checkhost" in argv or "-checkip" in argv:
            return _completed(argv, returncode=1)
        return _completed(argv, stdout=b"PUBKEY")

    system.run = run  # type: ignore[method-assign]
    with pytest.raises(DeployError, match="no cubre ni"):
        mcp_deploy.validate_tls_material(system, "10.0.0.5", "cert.pem", "key.pem")


def test_step_by_step_guide_deployment_commands_parse_with_real_parsers() -> None:
    """The owner-facing guide must never print a command the installer would reject."""
    guide = (ROOT / "docs/GUIA-PASO-A-PASO.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```[^\n]*\n(.*?)```", guide, flags=re.DOTALL)
    assert blocks
    deployment_commands = 0
    server_commands = 0
    for block in blocks:
        for line in block.splitlines():
            deploy_match = re.search(r"python3\s+-I\s+([^\s'\"]*mcp_deploy\.py)([^\n;&|]*)", line)
            if deploy_match:
                parser().parse_args(shlex.split(deploy_match.group(2).strip()))
                deployment_commands += 1
            server_match = re.search(
                r"([^\s'\"]*/miautrix-itflow-mcp)\s+(new-token|check|run)(?:\s|$)",
                line,
            )
            if server_match:
                server_parser().parse_args([server_match.group(2)])
                server_commands += 1
    # The guide prints nine installer invocations in fenced blocks; the day-to-day
    # table in section 11 uses inline code, which this contract deliberately skips.
    assert deployment_commands >= 9
    assert server_commands >= 1
