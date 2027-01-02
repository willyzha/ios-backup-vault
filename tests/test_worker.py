"""Comprehensive unit tests for iphone-backup-worker."""

from __future__ import annotations

import http.client
import io
import json
import re
import shutil
import stat
import subprocess
import sys
import threading
import types
from pathlib import Path
from unittest import mock

import pytest

from iphone_backup_worker import cli, config, runner, server, webui


def _make_config(tmp_path: Path, **overrides: object) -> config.WorkerConfig:
    cfg_dir = tmp_path / "config"
    backup_root = tmp_path / "backups"
    restic_pass = cfg_dir / "secrets" / "restic.pass"
    devices = {
        "willy-iphone": config.DeviceConfig(
            name="willy-iphone",
            udid="00008130-0011223344556677",
            ip="192.168.1.50",
        )
    }
    defaults: dict[str, object] = {
        "config_dir": cfg_dir,
        "backup_root": backup_root,
        "restic_password_file": restic_pass,
        "worker_host": "127.0.0.1",
        "worker_port": 0,
        "worker_auth_token": "test-bearer-token",
        "devices": devices,
        "puid": 99,
        "pgid": 100,
        "passcode_wait_timeout": 300,
        "job_hard_timeout": 5400,
    }
    defaults.update(overrides)
    return config.WorkerConfig(**defaults)  # type: ignore[arg-type]


def _seed_secrets(cfg: config.WorkerConfig, device: str = "willy-iphone") -> None:
    config.write_secret_file(cfg.device_pass_path(device), "ios-backup-secret")
    config.write_secret_file(cfg.restic_password_file, "restic-repo-secret")


class _FakeStdout:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)
        self.closed = False

    def fileno(self) -> int:
        return 99

    def read(self, _n: int = -1) -> bytes:
        if not self._chunks:
            return b""
        if _n == -1:
            rem = b"".join(self._chunks)
            self._chunks.clear()
            return rem
        return self._chunks.pop(0)

    def close(self) -> None:
        self.closed = True


class _FakeSelector:
    def __init__(self) -> None:
        self.keys: list[types.SimpleNamespace] = []

    def register(self, fileobj: object, _events: int) -> None:
        fd = fileobj if isinstance(fileobj, int) else getattr(fileobj, "fileno", lambda: 0)()
        self.keys.append(types.SimpleNamespace(fileobj=fileobj, fd=fd))

    def select(self, timeout: float = 0.0) -> list[tuple[types.SimpleNamespace, int]]:
        _ = timeout
        return [(k, 1) for k in self.keys]

    def close(self) -> None:
        pass


class _FakePopen:
    def __init__(
        self,
        chunks: list[bytes] | None = None,
        returncode: int | None = 0,
        polls_before_exit: int = 1,
    ) -> None:
        self.pid = 424242
        self.stdout = _FakeStdout(chunks or [])
        self._returncode = returncode
        self._polls_before_exit = polls_before_exit
        self._poll_calls = 0

    def poll(self) -> int | None:
        self._poll_calls += 1
        if self._returncode is None:
            return None
        if self._poll_calls >= self._polls_before_exit:
            return self._returncode
        return None

    def terminate(self) -> None:
        if self._returncode is None:
            self._returncode = -15

    def kill(self) -> None:
        if self._returncode is None:
            self._returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        _ = timeout
        return self._returncode if self._returncode is not None else 0


# ---------------------------------------------------------------------------
# 1. config.py tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "valid"),
    [
        ("willy-iphone", True),
        ("ipad_pro.1", True),
        ("A" * 64, True),
        ("..", False),
        (".", False),
        ("/", False),
        ("foo/bar", False),
        ("foo..bar", False),
        ("", False),
        ("A" * 65, False),
        (".hidden", False),
        ("-leading-dash", False),
        ("bad name", False),
    ],
)
def test_validate_device_name(name: str, valid: bool) -> None:
    if valid:
        assert config.validate_device_name(name) == name
    else:
        with pytest.raises(ValueError):
            config.validate_device_name(name)


def test_devices_env_and_json_roundtrip(tmp_path: Path) -> None:
    parsed = config.parse_devices_env("willy-iphone=UDID1@192.168.1.50, ipad=UDID2")
    assert parsed["willy-iphone"].udid == "UDID1"
    assert parsed["willy-iphone"].ip == "192.168.1.50"
    assert parsed["ipad"].udid == "UDID2"
    assert parsed["ipad"].ip is None

    with pytest.raises(config.ConfigError):
        config.parse_devices_env("missing-equals")

    json_path = tmp_path / "config" / "devices.json"
    config.save_devices_json(json_path, parsed)
    loaded = config.load_devices_json(json_path)
    assert loaded == parsed

    cfg = config.WorkerConfig.from_env(
        {
            "CONFIG_DIR": str(tmp_path / "config"),
            "BACKUP_ROOT": str(tmp_path / "backups"),
            "DEVICES": "willy-iphone=UDID1",
        }
    )
    # Preserves IP from devices.json when UDID matches and env omits @ip
    assert cfg.devices["willy-iphone"].ip == "192.168.1.50"


def test_secret_files_and_permissions(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    with pytest.raises(config.ConfigError):
        config.read_device_passcode(cfg, "willy-iphone")
    with pytest.raises(config.ConfigError):
        config.read_restic_password_file(cfg)

    pass_path = cfg.device_pass_path("willy-iphone")
    config.write_secret_file(pass_path, "my-secret-pw\n")
    config.write_secret_file(cfg.restic_password_file, "restic-secret")

    assert stat.S_IMODE(pass_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(pass_path.parent.stat().st_mode) == 0o700
    assert config.read_device_passcode(cfg, "willy-iphone") == "my-secret-pw"
    assert config.read_restic_password_file(cfg) == cfg.restic_password_file


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (5, 30),
        (30, 30),
        (450, 450),
        (1800, 1800),
        (9999, 1800),
    ],
)
def test_clamp_passcode_wait_timeout_bounds(value: int, expected: int) -> None:
    assert config.clamp_passcode_wait_timeout(value) == expected


def test_clamp_passcode_wait_timeout_rejects_non_int() -> None:
    with pytest.raises(ValueError):
        config.clamp_passcode_wait_timeout(True)  # type: ignore[arg-type]


def test_job_file_lock_contention(tmp_path: Path) -> None:
    lock_path = tmp_path / "config" / ".job.lock"
    with config.acquire_job_lock(lock_path, metadata={"holder": "cli", "device": "willy-iphone"}):
        with pytest.raises(config.JobLockError, match="already running"):
            with config.acquire_job_lock(lock_path):
                pass
    # Released after exiting context
    with config.acquire_job_lock(lock_path):
        assert lock_path.exists()


# ---------------------------------------------------------------------------
# 2. runner.py tests
# ---------------------------------------------------------------------------


def test_runner_full_vs_incremental_and_usb_vs_remotepairing(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    _seed_secrets(cfg)
    device = cfg.devices["willy-iphone"]
    r = runner.BackupRunner(cfg)

    latest_dir = cfg.device_backup_root(device.name) / "latest"
    latest_dir.mkdir(parents=True, exist_ok=True)

    captured_cmds: list[list[str]] = []

    def fake_popen(cmd: list[str], **_kwargs: object) -> _FakePopen:
        captured_cmds.append(cmd)
        return _FakePopen(chunks=[b"Downloading backup files 50%\n"], returncode=0)

    with (
        mock.patch.object(runner.subprocess, "Popen", side_effect=fake_popen),
        mock.patch.object(runner.selectors, "DefaultSelector", _FakeSelector),
        mock.patch.object(runner.os, "set_blocking"),
        mock.patch.object(runner, "_terminate_process_group"),
    ):
        # No Manifest.db -> --full + --remotepairing
        r._run_backup_stage(
            device=device,
            latest_dir=latest_dir,
            usb_mode=False,
            passcode_wait_timeout=300,
            hard_deadline=1e12,
            cancel_event=threading.Event(),
            on_transfer_start=lambda: None,
        )
        assert "--full" in captured_cmds[0]
        assert "--remotepairing" in captured_cmds[0]

        # Manifest.db present + usb_mode=True -> no --full, no --remotepairing
        udid_dir = latest_dir / device.udid
        udid_dir.mkdir(parents=True, exist_ok=True)
        (udid_dir / "Manifest.db").write_bytes(b"sqlite")

        r._run_backup_stage(
            device=device,
            latest_dir=latest_dir,
            usb_mode=True,
            passcode_wait_timeout=300,
            hard_deadline=1e12,
            cancel_event=threading.Event(),
            on_transfer_start=lambda: None,
        )
        assert "--full" not in captured_cmds[1]
        assert "--remotepairing" not in captured_cmds[1]


@pytest.mark.parametrize(
    ("stderr_line", "expected_code"),
    [
        (b"pymobiledevice3.exceptions.InvalidHostIDError: bad host\n", "pairing_expired"),
        (b"PairingError: untrusted device\n", "pairing_expired"),
        (b"PasswordRequiredError: locked\n", "pairing_expired"),
        (b"DeviceNotFoundError: could not connect\n", "device_unreachable"),
        (b"Unexpected IO failure\n", "backup_failed"),
    ],
)
def test_runner_error_classifications(
    tmp_path: Path, stderr_line: bytes, expected_code: str
) -> None:
    cfg = _make_config(tmp_path)
    _seed_secrets(cfg)
    device = cfg.devices["willy-iphone"]
    r = runner.BackupRunner(cfg)
    latest_dir = cfg.device_backup_root(device.name) / "latest"
    latest_dir.mkdir(parents=True, exist_ok=True)

    with (
        mock.patch.object(
            runner.subprocess,
            "Popen",
            return_value=_FakePopen(chunks=[stderr_line], returncode=1),
        ),
        mock.patch.object(runner.selectors, "DefaultSelector", _FakeSelector),
        mock.patch.object(runner.os, "set_blocking"),
        mock.patch.object(runner, "_terminate_process_group"),
    ):
        with pytest.raises(runner.BackupJobError) as exc_info:
            r._run_backup_stage(
                device=device,
                latest_dir=latest_dir,
                usb_mode=False,
                passcode_wait_timeout=300,
                hard_deadline=1e12,
                cancel_event=threading.Event(),
                on_transfer_start=lambda: None,
            )
    assert exc_info.value.error_code == expected_code


@pytest.mark.parametrize(
    ("output", "expected_code"),
    [
        ("RemotePairing connection timed out", "device_unreachable"),
        ("RemotePairing: could not connect to device", "device_unreachable"),
        ("RemotePairing bonjour discovery unreachable", "device_unreachable"),
        ("No remote pairing record found for device", "pairing_expired"),
    ],
)
def test_classify_remotepairing_network_errors_as_device_unreachable(
    output: str, expected_code: str
) -> None:
    code, _ = runner.classify_backup_failure(output, 1)
    assert code == expected_code


def test_runner_passcode_timeout_hard_timeout_and_cancelled(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, job_hard_timeout=500)
    _seed_secrets(cfg)
    device = cfg.devices["willy-iphone"]
    latest_dir = cfg.device_backup_root(device.name) / "latest"
    latest_dir.mkdir(parents=True, exist_ok=True)

    # 1. passcode_timeout when stalled before transfer
    clock = {"t": 100.0}

    def fake_time() -> float:
        val = clock["t"]
        clock["t"] += 20.0
        return val

    r = runner.BackupRunner(cfg, time_fn=fake_time)
    with (
        mock.patch.object(
            runner.subprocess,
            "Popen",
            return_value=_FakePopen(chunks=[b"Waiting for unlock...\n"], returncode=None),
        ),
        mock.patch.object(runner.selectors, "DefaultSelector", _FakeSelector),
        mock.patch.object(runner.os, "set_blocking"),
        mock.patch.object(runner, "_terminate_process_group"),
    ):
        with pytest.raises(runner.BackupJobError) as exc_info:
            r._run_backup_stage(
                device=device,
                latest_dir=latest_dir,
                usb_mode=False,
                passcode_wait_timeout=30,
                hard_deadline=10_000.0,
                cancel_event=threading.Event(),
                on_transfer_start=lambda: None,
            )
    assert exc_info.value.error_code == "passcode_timeout"

    # 2. hard_timeout
    r_hard = runner.BackupRunner(cfg, time_fn=lambda: 9999.0)
    with (
        mock.patch.object(
            runner.subprocess,
            "Popen",
            return_value=_FakePopen(chunks=[], returncode=None),
        ),
        mock.patch.object(runner.selectors, "DefaultSelector", _FakeSelector),
        mock.patch.object(runner.os, "set_blocking"),
        mock.patch.object(runner, "_terminate_process_group"),
    ):
        with pytest.raises(runner.BackupJobError) as exc_info:
            r_hard._run_backup_stage(
                device=device,
                latest_dir=latest_dir,
                usb_mode=False,
                passcode_wait_timeout=300,
                hard_deadline=5000.0,
                cancel_event=threading.Event(),
                on_transfer_start=lambda: None,
            )
    assert exc_info.value.error_code == "hard_timeout"

    # 3. cancelled
    cancel_ev = threading.Event()
    cancel_ev.set()
    with (
        mock.patch.object(
            runner.subprocess,
            "Popen",
            return_value=_FakePopen(chunks=[], returncode=None),
        ),
        mock.patch.object(runner.selectors, "DefaultSelector", _FakeSelector),
        mock.patch.object(runner.os, "set_blocking"),
        mock.patch.object(runner, "_terminate_process_group"),
    ):
        res = r.run_backup_job(device=device, job_id="job-cancel", cancel_event=cancel_ev)
    assert res.status == "cancelled"
    assert res.error_code == "cancelled"


def test_runner_imessage_exporter_pty_and_atomic_swap(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    _seed_secrets(cfg)
    device = cfg.devices["willy-iphone"]
    r = runner.BackupRunner(cfg)

    device_root = cfg.device_backup_root(device.name)
    backup_udid_dir = device_root / "latest" / device.udid
    backup_udid_dir.mkdir(parents=True, exist_ok=True)
    (backup_udid_dir / "Manifest.db").write_bytes(b"db")

    # Pre-existing archive that must survive if staging fails
    archive_dir = device_root / "imessage-archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    (archive_dir / "index.html").write_text("old-archive", encoding="utf-8")

    pty_calls: list[dict[str, object]] = []
    written_to_pty: list[bytes] = []

    class _FakePtyProc:
        def __init__(self, cmd: list[str], create_html: bool, rc: int) -> None:
            self.pid = 5151
            self.cmd = cmd
            self._create_html = create_html
            self._rc = rc
            self._polled = 0

        def poll(self) -> int | None:
            self._polled += 1
            if self._polled == 1:
                return None
            if self._create_html:
                out_idx = self.cmd.index("-o") + 1
                out_dir = Path(self.cmd[out_idx])
                (out_dir / "index.html").write_text("new-archive", encoding="utf-8")
            return self._rc

    def run_export_case(create_html: bool, rc: int, job_id: str) -> Path:
        read_chunks = [b"Enter backup password: ", b""]

        def fake_popen(cmd: list[str], **kwargs: object) -> _FakePtyProc:
            assert "ios-backup-secret" not in " ".join(cmd)
            assert "env" not in kwargs or kwargs["env"] is None
            pty_calls.append({"cmd": cmd, "kwargs": kwargs})
            return _FakePtyProc(cmd, create_html=create_html, rc=rc)

        def fake_os_read(fd: int, _n: int) -> bytes:
            assert fd == 1001
            return read_chunks.pop(0) if read_chunks else b""

        def fake_os_write(fd: int, data: bytes) -> int:
            assert fd == 1001
            written_to_pty.append(data)
            return len(data)

        with (
            mock.patch.object(runner.pty, "openpty", return_value=(1001, 1002)),
            mock.patch.object(runner.subprocess, "Popen", side_effect=fake_popen),
            mock.patch.object(runner.selectors, "DefaultSelector", _FakeSelector),
            mock.patch.object(runner.os, "set_blocking"),
            mock.patch.object(runner.os, "read", side_effect=fake_os_read),
            mock.patch.object(runner.os, "write", side_effect=fake_os_write),
            mock.patch.object(runner.os, "close"),
            mock.patch.object(runner, "_terminate_process_group"),
            mock.patch.object(runner, "chown_recursive") as m_chown,
        ):
            res = r._run_export_stage(
                device_root=device_root,
                backup_udid_dir=backup_udid_dir,
                password="ios-backup-secret",
                job_id=job_id,
                hard_deadline=1e12,
                cancel_event=threading.Event(),
            )
            m_chown.assert_called_once()
            return res

    # Failure in staging leaves existing imessage-archive completely intact
    with pytest.raises(runner.BackupJobError, match="without producing any HTML output"):
        run_export_case(create_html=False, rc=0, job_id="job-fail")
    assert (archive_dir / "index.html").read_text(encoding="utf-8") == "old-archive"
    assert not (device_root / "imessage-archive.staging.job-fail").exists()

    # Success atomically swaps staging -> imessage-archive
    written_to_pty.clear()
    pty_calls.clear()
    out_path = run_export_case(create_html=True, rc=0, job_id="job-ok")
    assert out_path == archive_dir
    assert (archive_dir / "index.html").read_text(encoding="utf-8") == "new-archive"
    assert b"ios-backup-secret\n" in written_to_pty
    cmd = pty_calls[0]["cmd"]
    assert cmd[:4] == ["imessage-exporter", "-a", "iOS", "-p"]  # type: ignore[index]
    assert "-f" in cmd and "html" in cmd  # type: ignore[operator]
    assert "-c" in cmd and "full" in cmd  # type: ignore[operator]


def test_chown_recursive_tolerates_permission_error(tmp_path: Path) -> None:
    target = tmp_path / "dir"
    target.mkdir()
    (target / "file.txt").write_text("x", encoding="utf-8")
    with mock.patch.object(runner.os, "chown", side_effect=PermissionError("not root")):
        runner.chown_recursive(target, 99, 100)


def test_runner_restic_init_backup_and_forget(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    _seed_secrets(cfg)
    r = runner.BackupRunner(cfg)
    device_root = cfg.device_backup_root("willy-iphone")
    latest_dir = device_root / "latest"
    archive_dir = device_root / "imessage-archive"
    latest_dir.mkdir(parents=True, exist_ok=True)
    archive_dir.mkdir(parents=True, exist_ok=True)

    calls: list[list[str]] = []

    def fake_simple(cmd: list[str], **_kwargs: object) -> tuple[int, str]:
        calls.append(cmd)
        if "snapshots" in cmd:
            return (1, "not initialized")
        return (0, "")

    with mock.patch.object(r, "_run_simple_command", side_effect=fake_simple):
        r._run_restic_stage(
            device_root=device_root,
            restic_pass_file=cfg.restic_password_file,
            targets=[latest_dir, archive_dir],
            hard_deadline=1e12,
            cancel_event=threading.Event(),
        )

    assert len(calls) == 4
    assert calls[0][:5] == [
        "restic",
        "-r",
        str(device_root / "restic-repo"),
        "--password-file",
        str(cfg.restic_password_file),
    ]
    assert calls[0][-1] == "snapshots"
    assert calls[1][-1] == "init"
    assert "backup" in calls[2]
    assert calls[3][5:] == [
        "forget",
        "--prune",
        "--keep-daily",
        "7",
        "--keep-weekly",
        "4",
        "--keep-monthly",
        "12",
        "--keep-yearly",
        "3",
    ]


# ---------------------------------------------------------------------------
# 4. server.py tests
# ---------------------------------------------------------------------------


def _http_req(
    port: int,
    method: str,
    path: str,
    token: str | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, object]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    headers: dict[str, str] = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=body, headers=headers)
    resp = conn.getresponse()
    raw = resp.read().decode("utf-8")
    conn.close()
    return resp.status, json.loads(raw)


def test_server_auth_and_routes(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    gate = threading.Event()
    started = threading.Event()
    captured_timeouts: list[int | None] = []

    class _MockRunner:
        def run_backup_job(
            self,
            device: config.DeviceConfig,
            job_id: str,
            cancel_event: threading.Event,
            passcode_wait_timeout: int | None = None,
            usb_mode: bool = False,
            stage_callback: object = None,
        ) -> runner.JobResult:
            _ = (usb_mode, stage_callback)
            captured_timeouts.append(passcode_wait_timeout)
            started.set()
            gate.wait(timeout=2.0)
            status = "cancelled" if cancel_event.is_set() else "succeeded"
            return runner.JobResult(
                job_id=job_id,
                device=device.name,
                status=status,
                error_code="cancelled" if cancel_event.is_set() else None,
                error_message=None,
                started_at="2026-12-29T06:00:00Z",
                finished_at="2026-12-29T06:00:01Z",
                duration_seconds=1,
                stage="done",
                backup_bytes=123,
            )

    mgr = server.JobManager(cfg, runner=_MockRunner())  # type: ignore[arg-type]
    srv = server.create_server(cfg, host="127.0.0.1", port=0, manager=mgr)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    try:
        # GET /health needs no auth
        code, body = _http_req(port, "GET", "/health")
        assert code == 200
        assert body == {"status": "ok"}

        # Protected routes require valid Bearer token
        for method, path, payload in (
            ("GET", "/status", None),
            ("POST", "/backup", b'{"device":"willy-iphone"}'),
            ("POST", "/cancel", None),
        ):
            c_no, _ = _http_req(port, method, path, body=payload)
            c_bad, _ = _http_req(port, method, path, token="wrong", body=payload)
            assert c_no == 401
            assert c_bad == 401

        # GET /status idle
        code, body = _http_req(port, "GET", "/status", token="test-bearer-token")
        assert code == 200
        assert body["state"] == "idle"
        assert body["configured_devices"] == ["willy-iphone"]

        # POST /cancel when idle -> 200
        code, body = _http_req(port, "POST", "/cancel", token="test-bearer-token")
        assert code == 200
        assert body["status"] == "idle"

        # POST /backup validation (400 / 404)
        for bad_payload in (b"{bad", b'{"device":"../bad"}', b"{}"):
            code, _ = _http_req(
                port, "POST", "/backup", token="test-bearer-token", body=bad_payload
            )
            assert code == 400

        code, body = _http_req(
            port,
            "POST",
            "/backup",
            token="test-bearer-token",
            body=b'{"device":"unknown-ipad"}',
        )
        assert code == 404
        assert body["error"] == "unknown_device"

        # POST /backup valid -> 202 and clamps passcode_wait_timeout=10 -> 30
        code, body = _http_req(
            port,
            "POST",
            "/backup",
            token="test-bearer-token",
            body=b'{"device":"willy-iphone","passcode_wait_timeout":10}',
        )
        assert code == 202
        assert body["status"] == "accepted"
        assert started.wait(timeout=2.0)

        # Single-flight conflict -> 409
        code, body = _http_req(
            port,
            "POST",
            "/backup",
            token="test-bearer-token",
            body=b'{"device":"willy-iphone"}',
        )
        assert code == 409
        assert body["error"] == "job_already_running"

        # POST /cancel while running -> 202
        code, body = _http_req(port, "POST", "/cancel", token="test-bearer-token")
        assert code == 202
        assert body["status"] == "cancelling"

        gate.set()
        mgr.shutdown(wait_timeout=2.0)
        assert captured_timeouts == [30]

        # External /config/.job.lock held -> 409
        with config.acquire_job_lock(
            cfg.job_lock_path, metadata={"holder": "usb-backup", "device": "willy-iphone"}
        ):
            code, body = _http_req(
                port,
                "POST",
                "/backup",
                token="test-bearer-token",
                body=b'{"device":"willy-iphone"}',
            )
            assert code == 409
            assert body["error"] == "job_already_running"
    finally:
        srv.shutdown()
        srv.server_close()


def test_server_fail_closed_when_token_empty(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, worker_auth_token="")
    srv = server.create_server(cfg, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        code, _ = _http_req(port, "GET", "/health")
        assert code == 200
        code, _ = _http_req(port, "GET", "/status", token="")
        assert code == 401
        code, _ = _http_req(port, "POST", "/backup", token="", body=b'{"device":"willy-iphone"}')
        assert code == 401
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# 5. cli.py tests
# ---------------------------------------------------------------------------


def test_cli_pair_saves_devices_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_config(tmp_path, devices={})
    monkeypatch.setattr(cli.WorkerConfig, "from_env", classmethod(lambda cls: cfg))

    cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    monkeypatch.setattr(cli, "detect_usb_udid", lambda _u: "00008130-NEWUDID")

    rc = cli.main(["pair", "--name", "willy-iphone", "--ip", "192.168.1.50"])
    assert rc == 0
    assert cmds == [
        ["pymobiledevice3", "lockdown", "pair"],
        ["pymobiledevice3", "lockdown", "wifi-connections", "on"],
        ["pymobiledevice3", "lockdown", "remotepairing", "--pair"],
    ]
    loaded = config.load_devices_json(cfg.devices_json_path)
    assert loaded["willy-iphone"].udid == "00008130-NEWUDID"
    assert loaded["willy-iphone"].ip == "192.168.1.50"


def test_cli_enable_encryption_in_process_no_argv_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_config(tmp_path)
    monkeypatch.setattr(cli.WorkerConfig, "from_env", classmethod(lambda cls: cfg))

    prompts = iter(["top-secret-ios", "top-secret-ios", "top-secret-restic", "top-secret-restic"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda _p: next(prompts))

    # Fail if any subprocess is invoked during enable-encryption
    def forbid_subprocess(*args: object, **kwargs: object) -> object:
        raise AssertionError(f"Unexpected subprocess call: {args} {kwargs}")

    monkeypatch.setattr(cli.subprocess, "run", forbid_subprocess)
    monkeypatch.setattr(cli.subprocess, "Popen", forbid_subprocess)

    # Mock pymobiledevice3 Python API modules used inside _enable_encryption_async
    changed_passwords: list[tuple[str, str, str]] = []
    lifecycle: dict[str, bool] = {
        "lockdown_entered": False,
        "lockdown_exited": False,
        "mb2_entered": False,
        "mb2_exited": False,
    }

    class _FakeLockdown:
        async def __aenter__(self) -> _FakeLockdown:
            lifecycle["lockdown_entered"] = True
            return self

        async def __aexit__(self, *_exc: object) -> None:
            lifecycle["lockdown_exited"] = True

    class _FakeMb2:
        def __init__(self, _lockdown: object) -> None:
            self.will_encrypt = False

        async def __aenter__(self) -> _FakeMb2:
            lifecycle["mb2_entered"] = True
            return self

        async def __aexit__(self, *_exc: object) -> None:
            lifecycle["mb2_exited"] = True

        async def change_password(
            self, backup_directory: str = ".", old: str = "", new: str = ""
        ) -> None:
            assert lifecycle["lockdown_entered"] is True
            assert lifecycle["mb2_entered"] is True
            assert backup_directory
            changed_passwords.append((backup_directory, old, new))

    fake_pmd3 = types.ModuleType("pymobiledevice3")
    fake_lockdown_mod = types.ModuleType("pymobiledevice3.lockdown")
    fake_lockdown_mod.create_using_usbmux = lambda **_kw: _FakeLockdown()  # type: ignore[attr-defined]
    fake_services = types.ModuleType("pymobiledevice3.services")
    fake_mb2_mod = types.ModuleType("pymobiledevice3.services.mobilebackup2")
    fake_mb2_mod.Mobilebackup2Service = _FakeMb2  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "pymobiledevice3", fake_pmd3)
    monkeypatch.setitem(sys.modules, "pymobiledevice3.lockdown", fake_lockdown_mod)
    monkeypatch.setitem(sys.modules, "pymobiledevice3.services", fake_services)
    monkeypatch.setitem(sys.modules, "pymobiledevice3.services.mobilebackup2", fake_mb2_mod)

    rc = cli.main(["enable-encryption", "--name", "willy-iphone"])
    assert rc == 0
    expected_dir = str(cfg.device_backup_root("willy-iphone") / "latest")
    assert changed_passwords == [(expected_dir, "", "top-secret-ios")]
    assert lifecycle == {
        "lockdown_entered": True,
        "lockdown_exited": True,
        "mb2_entered": True,
        "mb2_exited": True,
    }
    # Zero-stored-password model: device .pass file must NOT be saved on disk
    assert not cfg.device_pass_path("willy-iphone").exists()
    assert stat.S_IMODE(cfg.restic_password_file.stat().st_mode) == 0o600
    saved_devices = config.load_devices_json(cfg.devices_json_path)
    assert saved_devices["willy-iphone"].encryption_enabled is True


def test_cli_usb_backup_and_export_only_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_config(tmp_path)
    _seed_secrets(cfg)
    monkeypatch.setattr(cli.WorkerConfig, "from_env", classmethod(lambda cls: cfg))
    monkeypatch.setattr(cli.getpass, "getpass", lambda _p: "ephemeral-ios-pw")

    class _FakeCliRunner:
        def __init__(self, _cfg: config.WorkerConfig) -> None:
            pass

        def run_backup_job(self, **_kwargs: object) -> runner.JobResult:
            # Lock must be held while running
            assert not config.JobFileLock(cfg.job_lock_path).acquire()
            return runner.JobResult(
                job_id="usb-1",
                device="willy-iphone",
                status="failed",
                error_code="backup_failed",
                error_message="boom",
                started_at="2026-12-29T06:00:00Z",
                finished_at="2026-12-29T06:00:01Z",
                duration_seconds=1,
                stage="backup",
                backup_bytes=None,
            )

        def run_export_only(self, **kwargs: object) -> runner.JobResult:
            assert kwargs["with_restic"] is True
            assert not config.JobFileLock(cfg.job_lock_path).acquire()
            return runner.JobResult(
                job_id="exp-1",
                device="willy-iphone",
                status="succeeded",
                error_code=None,
                error_message=None,
                started_at="2026-12-29T06:00:00Z",
                finished_at="2026-12-29T06:00:01Z",
                duration_seconds=1,
                stage="done",
                backup_bytes=555,
            )

    monkeypatch.setattr(cli, "BackupRunner", _FakeCliRunner)

    # Even on failure, lock is released cleanly
    rc_usb = cli.main(["usb-backup", "--name", "willy-iphone"])
    assert rc_usb == 1
    with config.acquire_job_lock(cfg.job_lock_path):
        pass

    rc_exp = cli.main(["export-only", "--name", "willy-iphone", "--with-restic"])
    assert rc_exp == 0
    with config.acquire_job_lock(cfg.job_lock_path):
        pass

    # Contention check: external lock blocks export-only cleanly
    stderr_buf = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stderr_buf)
    with config.acquire_job_lock(cfg.job_lock_path):
        rc_busy = cli.main(["export-only", "--name", "willy-iphone"])
    assert rc_busy == 1
    assert "already running" in stderr_buf.getvalue()


def test_webui_index_and_onboarding_auth_required(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, worker_auth_token="super-secret-api-token")
    srv = server.create_server(cfg, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
        conn.request("GET", "/")
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        conn.close()

        assert resp.status == 200
        assert "text/html" in (resp.getheader("Content-Type") or "")
        assert resp.getheader("Cache-Control") == "no-store"
        assert "iOS Backup Vault" in body
        assert "iPhone Backup Worker" not in body
        assert "super-secret-api-token" not in body

        for method, path, payload in (
            ("GET", "/api/devices", None),
            ("GET", "/api/usb-devices", None),
            ("POST", "/api/restic-password", b'{"password":"pw"}'),
            ("POST", "/api/pair", b'{"name":"new-phone"}'),
            ("POST", "/api/enable-encryption", b'{"name":"willy-iphone","password":"pw"}'),
            ("POST", "/api/devices/update-ip", b'{"name":"willy-iphone","ip":"192.168.1.55"}'),
            ("DELETE", "/api/devices/willy-iphone", None),
        ):
            status, _ = _http_req(port, method, path, token=None, body=payload)
            assert status == 401, f"{method} {path} should require Bearer token"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_onboarding_api_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from iphone_backup_worker import onboarding

    cfg = _make_config(tmp_path, devices={})
    token = cfg.worker_auth_token

    # Seed existing backup folder to prove DELETE does not remove disk data
    preserved = cfg.device_backup_root("ipad-air") / "latest" / "keep.txt"
    preserved.parent.mkdir(parents=True, exist_ok=True)
    preserved.write_text("keep-me", encoding="utf-8")

    # Mock USB listing via direct pymobiledevice3 Python API
    import pymobiledevice3.lockdown as real_lockdown
    import pymobiledevice3.usbmux as real_usbmux

    async def _fake_list_devices() -> list[types.SimpleNamespace]:
        return [
            types.SimpleNamespace(serial="00008130-1111222233334444", connection_type="Network"),
            types.SimpleNamespace(serial="00008130-AAAABBBBCCCCDDDD", connection_type="USB"),
        ]

    class _FakeScanLockdown:
        def __init__(self, info: dict[str, object]) -> None:
            self.short_info = info

        async def __aenter__(self) -> _FakeScanLockdown:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            pass

    async def _fake_create_usbmux(
        serial: str | None = None,
        autopair: bool = True,
        connection_type: str | None = None,
    ) -> _FakeScanLockdown:
        _ = (autopair, connection_type)
        if serial == "00008130-AAAABBBBCCCCDDDD":
            return _FakeScanLockdown(
                {
                    "Identifier": serial,
                    "DeviceName": "Family iPad",
                    "ProductType": "iPad14,8",
                    "ProductVersion": "18.2",
                }
            )
        return _FakeScanLockdown({"Identifier": serial, "DeviceName": "Old Net"})

    monkeypatch.setattr(real_usbmux, "list_devices", _fake_list_devices)
    monkeypatch.setattr(real_lockdown, "create_using_usbmux", _fake_create_usbmux)
    monkeypatch.setattr(onboarding, "_has_apple_ios_usb_device", lambda: False)

    def _fake_subprocess_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(onboarding.subprocess, "run", _fake_subprocess_run)
    monkeypatch.setattr(
        onboarding,
        "detect_usb_udid",
        lambda preferred=None: preferred or "00008130-AAAABBBBCCCCDDDD",
    )
    monkeypatch.setattr(onboarding, "enable_device_encryption", lambda **_kwargs: True)

    recorded_jobs: list[tuple[str, bool, bool]] = []

    class _MockOnboardingRunner:
        def run_backup_job(
            self,
            device: config.DeviceConfig,
            job_id: str,
            cancel_event: threading.Event,
            passcode_wait_timeout: int | None = None,
            usb_mode: bool = False,
            stage_callback: object = None,
        ) -> runner.JobResult:
            _ = (cancel_event, passcode_wait_timeout, stage_callback)
            recorded_jobs.append(("backup", usb_mode, False))
            return runner.JobResult(
                job_id=job_id,
                device=device.name,
                status="succeeded",
                error_code=None,
                error_message=None,
                started_at="2026-12-29T06:00:00Z",
                finished_at="2026-12-29T06:00:01Z",
                duration_seconds=1,
                stage="done",
                backup_bytes=7,
            )

        def run_export_only(
            self,
            device_name: str,
            job_id: str,
            cancel_event: threading.Event,
            with_restic: bool = False,
            udid: str | None = None,
        ) -> runner.JobResult:
            _ = (cancel_event, udid)
            recorded_jobs.append(("export", False, with_restic))
            return runner.JobResult(
                job_id=job_id,
                device=device_name,
                status="succeeded",
                error_code=None,
                error_message=None,
                started_at="2026-12-29T06:00:00Z",
                finished_at="2026-12-29T06:00:01Z",
                duration_seconds=1,
                stage="done",
                backup_bytes=7,
            )

    mgr = server.JobManager(cfg, runner=_MockOnboardingRunner())  # type: ignore[arg-type]
    srv = server.create_server(cfg, host="127.0.0.1", port=0, manager=mgr)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        # 1. USB scan sorts USB before Network
        st, data = _http_req(port, "GET", "/api/usb-devices", token=token)
        assert st == 200
        usb_list = data["devices"]
        assert isinstance(usb_list, list) and len(usb_list) == 2
        assert usb_list[0]["connection_type"] == "USB"
        assert usb_list[0]["udid"] == "00008130-AAAABBBBCCCCDDDD"

        # 2. Restic password write (0600) + overwrite guard
        st, _ = _http_req(
            port, "POST", "/api/restic-password", token=token, body=b'{"password":"restic-pw-1"}'
        )
        assert st == 200
        assert stat.S_IMODE(cfg.restic_password_file.stat().st_mode) == 0o600

        st, _ = _http_req(
            port, "POST", "/api/restic-password", token=token, body=b'{"password":"restic-pw-2"}'
        )
        assert st == 409

        st, _ = _http_req(
            port,
            "POST",
            "/api/restic-password",
            token=token,
            body=b'{"password":"restic-pw-2","overwrite":true}',
        )
        assert st == 200

        # 3. Pair persists devices.json and hot-reloads without restart
        st, data = _http_req(
            port,
            "POST",
            "/api/pair",
            token=token,
            body=b'{"name":"ipad-air","ip":"192.168.1.51"}',
        )
        assert st == 200
        assert data["status"] == "paired"
        assert cfg.devices_json_path.is_file()
        assert "ipad-air" in cfg.devices

        # 4. Pair returns 409 while job lock is held externally
        with config.acquire_job_lock(cfg.job_lock_path):
            st, _ = _http_req(
                port, "POST", "/api/pair", token=token, body=b'{"name":"other-phone"}'
            )
            assert st == 409

        # 5. Enable encryption does NOT store device .pass on disk & marks encryption_enabled
        st, data = _http_req(
            port,
            "POST",
            "/api/enable-encryption",
            token=token,
            body=b'{"name":"ipad-air","password":"ios-secret-never-leak"}',
        )
        assert st == 200
        assert data["newly_enabled"] is True
        assert data["encryption_enabled"] is True
        assert not cfg.device_pass_path("ipad-air").exists()

        st, data = _http_req(port, "GET", "/api/devices", token=token)
        assert st == 200
        raw_devices = json.dumps(data)
        assert "ios-secret-never-leak" not in raw_devices
        assert "restic-pw-2" not in raw_devices
        assert data["restic_password_configured"] is True
        dev_entry = data["devices"][0]  # type: ignore[index]
        assert dev_entry["name"] == "ipad-air"
        assert dev_entry["encryption_enabled"] is True
        assert dev_entry["has_backup_password"] is True
        assert dev_entry["has_imessage_archive"] is False

        # 6. Update IP
        st, data = _http_req(
            port,
            "POST",
            "/api/devices/update-ip",
            token=token,
            body=b'{"name":"ipad-air","ip":"192.168.1.61"}',
        )
        assert st == 200
        assert data["device"]["ip"] == "192.168.1.61"  # type: ignore[index]

        # 7. POST /backup supports usb_mode and export_only
        st, _ = _http_req(
            port,
            "POST",
            "/backup",
            token=token,
            body=b'{"device":"ipad-air","usb_mode":true}',
        )
        assert st == 202
        mgr.shutdown(wait_timeout=2.0)

        st, _ = _http_req(
            port,
            "POST",
            "/backup",
            token=token,
            body=b'{"device":"ipad-air","export_only":true,"with_restic":true}',
        )
        assert st == 202
        mgr.shutdown(wait_timeout=2.0)
        assert recorded_jobs == [("backup", True, False), ("export", False, True)]

        # 8. DELETE removes registry entry without deleting backup files on disk
        st, data = _http_req(port, "DELETE", "/api/devices/ipad-air", token=token)
        assert st == 200
        assert data == {"deleted": "ipad-air"}
        assert "ipad-air" not in cfg.devices
        assert preserved.read_text(encoding="utf-8") == "keep-me"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


@pytest.mark.parametrize(
    ("ip_str", "expected"),
    [
        ("127.0.0.1", True),
        ("192.168.1.50", True),
        ("::ffff:192.168.1.50", True),
        ("::1", True),
        ("100.64.1.2", True),
        ("::ffff:100.100.1.5", True),
        ("fd7a:115c:a1e0::1", True),
        ("8.8.8.8", False),
        ("1.1.1.1", False),
        ("not-an-ip", False),
    ],
)
def test_is_private_or_loopback(ip_str: str, expected: bool) -> None:
    assert server._is_private_or_loopback(ip_str) is expected


def test_bypass_local_auth_allows_lan_and_blocks_public(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        server.onboarding,
        "list_usb_devices",
        lambda timeout=10: [],
    )

    cfg = _make_config(tmp_path, worker_auth_token="secret-token", bypass_local_auth=True)
    srv = server.create_server(cfg, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        st, info = _http_req(port, "GET", "/api/auth-info", token=None)
        assert st == 200
        assert info == {"auth_required": False}

        st, _ = _http_req(port, "GET", "/status", token=None)
        assert st == 200

        st, _ = _http_req(port, "GET", "/api/devices", token=None)
        assert st == 200

        st, _ = _http_req(port, "GET", "/api/usb-devices", token=None)
        assert st == 200

        st, _ = _http_req(
            port,
            "POST",
            "/api/restic-password",
            token=None,
            body=b'{"password":"lan-pw"}',
        )
        assert st == 200
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)

    # Also verify empty token still works on LAN when bypass_local_auth=True
    cfg_empty = _make_config(tmp_path / "empty", worker_auth_token="", bypass_local_auth=True)
    srv_empty = server.create_server(cfg_empty, host="127.0.0.1", port=0)
    port_empty = srv_empty.server_address[1]
    thread_empty = threading.Thread(target=srv_empty.serve_forever, daemon=True)
    thread_empty.start()
    try:
        st, _ = _http_req(port_empty, "GET", "/status", token=None)
        assert st == 200
    finally:
        srv_empty.shutdown()
        srv_empty.server_close()
        thread_empty.join(timeout=2.0)

    # Simulate a public remote IP — bypass MUST be denied
    orig_client_check = server.WorkerRequestHandler._is_local_bypass_allowed
    monkeypatch.setattr(
        server.WorkerRequestHandler,
        "_is_local_bypass_allowed",
        lambda self: (
            False
            if server._is_private_or_loopback(self.client_address[0])
            else orig_client_check(self)
        ),
    )
    srv_pub = server.create_server(cfg, host="127.0.0.1", port=0)
    port_pub = srv_pub.server_address[1]
    thread_pub = threading.Thread(target=srv_pub.serve_forever, daemon=True)
    thread_pub.start()
    try:
        st, info = _http_req(port_pub, "GET", "/api/auth-info", token=None)
        assert st == 200
        assert info == {"auth_required": True}

        st, _ = _http_req(port_pub, "GET", "/status", token=None)
        assert st == 401

        st, _ = _http_req(port_pub, "GET", "/status", token="secret-token")
        assert st == 200
    finally:
        srv_pub.shutdown()
        srv_pub.server_close()
        thread_pub.join(timeout=2.0)


def test_bypass_local_auth_from_env() -> None:
    assert config.WorkerConfig.from_env({}).bypass_local_auth is False
    assert config.WorkerConfig.from_env({"BYPASS_LOCAL_AUTH": "true"}).bypass_local_auth is True
    assert config.WorkerConfig.from_env({"BYPASS_LOCAL_AUTH": "1"}).bypass_local_auth is True
    assert config.WorkerConfig.from_env({"BYPASS_LOCAL_AUTH": "false"}).bypass_local_auth is False
    with pytest.raises(config.ConfigError):
        config.WorkerConfig.from_env({"BYPASS_LOCAL_AUTH": "maybe"})


def _assert_valid_js_string_escapes(script: str, label: str) -> None:
    i = 0
    n = len(script)
    line = 1
    prev_sig = ""
    while i < n:
        ch = script[i]
        if ch == "/" and i + 1 < n and script[i + 1] == "/":
            i += 2
            while i < n and script[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and script[i + 1] == "*":
            end = script.find("*/", i + 2)
            assert end != -1, f"[{label}] Unterminated block comment at line {line}"
            line += script.count("\n", i, end + 2)
            i = end + 2
            continue
        if ch == "/" and (prev_sig == "" or prev_sig in "(,=:[!&|?;{\n"):
            i += 1
            in_char_class = False
            while i < n:
                rch = script[i]
                assert rch not in ("\n", "\r"), (
                    f"[{label}] Unterminated regex literal at line {line}"
                )
                if rch == "\\":
                    i += 2
                    continue
                if rch == "[":
                    in_char_class = True
                elif rch == "]":
                    in_char_class = False
                elif rch == "/" and not in_char_class:
                    i += 1
                    break
                i += 1
            else:
                pytest.fail(f"[{label}] Unterminated regex literal at line {line}")
            prev_sig = "/"
            continue
        if ch in ("'", '"'):
            quote = ch
            start_line = line
            i += 1
            while i < n:
                sch = script[i]
                if sch == "\\":
                    i += 2
                    continue
                if sch in ("\n", "\r"):
                    pytest.fail(
                        f"[{label}] Raw newline inside {quote} string starting at line {start_line}"
                    )
                if sch == quote:
                    i += 1
                    break
                i += 1
            else:
                pytest.fail(f"[{label}] Unterminated {quote} string starting at line {start_line}")
            prev_sig = quote
            continue
        if ch == "`":
            start_line = line
            i += 1
            while i < n:
                tch = script[i]
                if tch == "\\":
                    if i + 1 < n and script[i + 1] == "\n":
                        line += 1
                    i += 2
                    continue
                if tch == "\n":
                    line += 1
                if tch == "`":
                    i += 1
                    break
                i += 1
            else:
                pytest.fail(
                    f"[{label}] Unterminated template literal starting at line {start_line}"
                )
            prev_sig = "`"
            continue
        if ch == "\n":
            line += 1
            prev_sig = "\n"
        elif ch not in (" ", "\t", "\r"):
            prev_sig = ch
        i += 1


def test_webui_embedded_javascript_has_valid_string_escapes(tmp_path: Path) -> None:
    html = webui.render_index_html()
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script>", html, re.S)
    assert len(scripts) >= 2
    combined_script = "\n".join(scripts)

    assert r'\\\n  -H "Authorization: Bearer <WORKER_AUTH_TOKEN>"' in combined_script
    assert r'}).join("\n\n");' in combined_script

    for idx, script in enumerate(scripts):
        _assert_valid_js_string_escapes(script, f"script[{idx}]")
        if shutil.which("node") is not None:
            js_file = tmp_path / f"webui_{idx}.js"
            js_file.write_text(script, encoding="utf-8")
            subprocess.run(
                ["node", "--check", str(js_file)],
                check=True,
                capture_output=True,
                text=True,
            )


def test_list_usb_devices_python_api_and_locked_device_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pymobiledevice3.lockdown as real_lockdown
    import pymobiledevice3.usbmux as real_usbmux

    from iphone_backup_worker import onboarding

    async def _fake_list_devices() -> list[types.SimpleNamespace]:
        return [
            types.SimpleNamespace(serial="00008130-NET", connection_type="Network"),
            types.SimpleNamespace(serial="00008130-USB", connection_type="USB"),
        ]

    class _FakeLockdown:
        def __init__(self, info: dict[str, object]) -> None:
            self.short_info = info

        async def __aenter__(self) -> _FakeLockdown:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            pass

    async def _fake_create_usbmux(
        serial: str | None = None,
        autopair: bool = True,
        connection_type: str | None = None,
    ) -> _FakeLockdown:
        _ = (autopair, connection_type)
        if serial == "00008130-USB":
            raise RuntimeError("locked")
        # Deliberately omit ConnectionType to match pymobiledevice3 11.x short_info
        return _FakeLockdown(
            {
                "Identifier": serial,
                "DeviceName": "Living Room iPad",
                "ProductType": "iPad14,8",
                "ProductVersion": "18.2",
            }
        )

    monkeypatch.setattr(real_usbmux, "list_devices", _fake_list_devices)
    monkeypatch.setattr(real_lockdown, "create_using_usbmux", _fake_create_usbmux)
    monkeypatch.setattr(onboarding, "_has_apple_ios_usb_device", lambda: False)

    devices = onboarding.list_usb_devices()
    assert devices == [
        {
            "udid": "00008130-USB",
            "connection_type": "USB",
        },
        {
            "udid": "00008130-NET",
            "connection_type": "Network",
            "device_name": "Living Room iPad",
            "product_type": "iPad14,8",
            "ios_version": "18.2",
        },
    ]


def test_list_usb_devices_rescan_when_apple_usb_present_in_sysfs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pymobiledevice3.usbmux as real_usbmux

    from iphone_backup_worker import onboarding

    usb_root = tmp_path / "usb"
    non_ios = usb_root / "1-1"
    non_ios.mkdir(parents=True)
    (non_ios / "idVendor").write_text("1d6b\n", encoding="utf-8")
    (non_ios / "idProduct").write_text("0002\n", encoding="utf-8")
    apple_kbd = usb_root / "1-2"
    apple_kbd.mkdir()
    (apple_kbd / "idVendor").write_text("05ac\n", encoding="utf-8")
    (apple_kbd / "idProduct").write_text("024f\n", encoding="utf-8")
    assert onboarding._has_apple_ios_usb_device(usb_root) is False

    iphone = usb_root / "1-5"
    iphone.mkdir()
    (iphone / "idVendor").write_text("05AC\n", encoding="utf-8")
    (iphone / "idProduct").write_text("12a8\n", encoding="utf-8")
    assert onboarding._has_apple_ios_usb_device(usb_root) is True

    attempts = 0
    nudges = 0

    async def _fake_list_devices() -> list[types.SimpleNamespace]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return []
        return [types.SimpleNamespace(serial="00008130-AFTER", connection_type="USB")]

    def _fake_nudge() -> bool:
        nonlocal nudges
        nudges += 1
        return True

    monkeypatch.setattr(real_usbmux, "list_devices", _fake_list_devices)
    monkeypatch.setattr(onboarding, "_has_apple_ios_usb_device", lambda: True)
    monkeypatch.setattr(onboarding, "_nudge_idle_usbmuxd", _fake_nudge)

    devices = onboarding.list_usb_devices()
    assert attempts == 2
    assert nudges == 1
    assert devices == [{"udid": "00008130-AFTER", "connection_type": "USB"}]


def test_list_usb_devices_cli_fallback_omits_no_color(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from iphone_backup_worker import onboarding

    captured: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        captured.append(cmd)
        payload = json.dumps(
            [
                {
                    "Identifier": "00008130-CLI",
                    "ConnectionType": "USB",
                    "DeviceName": "CLI iPhone",
                }
            ]
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=payload, stderr="")

    monkeypatch.setattr(onboarding.subprocess, "run", _fake_run)
    devices = onboarding._list_usb_devices_cli()
    assert captured == [["pymobiledevice3", "usbmux", "list"]]
    assert "--no-color" not in captured[0]
    assert devices == [
        {
            "udid": "00008130-CLI",
            "connection_type": "USB",
            "device_name": "CLI iPhone",
        }
    ]

    pkg_dir = Path(onboarding.__file__).parent
    for fname in ("onboarding.py", "cli.py"):
        assert "--no-color" not in (pkg_dir / fname).read_text(encoding="utf-8")


def test_cli_detect_usb_udid_falls_back_to_onboarding_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from iphone_backup_worker import onboarding

    async def _return_none(_preferred: str | None = None) -> str | None:
        return None

    monkeypatch.setattr(cli, "_detect_usb_udid_async", _return_none)
    monkeypatch.setattr(
        onboarding,
        "list_usb_devices",
        lambda: [{"udid": "00008130-FALLBACK", "connection_type": "USB"}],
    )
    assert cli.detect_usb_udid() == "00008130-FALLBACK"


def test_progress_parsers() -> None:
    rich_frame = (
        "\r\x1b[2Kbackup \x1b[38;5;197m━━\x1b[0m "
        "\x1b[35m 45%\x1b[0m \x1b[32m 45/100\x1b[0m  \x1b[36m0:03:12\x1b[0m"
    )
    assert runner.parse_backup_progress(rich_frame) == (45.0, "0:03:12")

    zero_frame = (
        "\r\x1b[2Kbackup \x1b[35m  0%\x1b[0m \x1b[32m  0/100\x1b[0m  \x1b[36m-:--:--\x1b[0m"
    )
    assert runner.parse_backup_progress(zero_frame) == (0.0, None)
    assert runner.parse_backup_progress("Starting backup...") == (None, None)

    assert runner.parse_export_progress("Exporting chats 64%") == (
        64.0,
        "Exporting iMessage archive (64%)",
    )
    assert runner.parse_export_progress("Processing 1200/2000") == (
        60.0,
        "Exporting iMessage archive (1,200 / 2,000)",
    )
    assert runner.parse_export_progress("Enter password:") == (None, None)

    status_line = json.dumps(
        {
            "message_type": "status",
            "percent_done": 0.5,
            "bytes_done": 512 * 1024 * 1024,
            "total_bytes": 1024 * 1024 * 1024,
            "seconds_remaining": 125,
        }
    )
    pct, detail = runner.parse_restic_progress(status_line)
    assert pct == 50.0
    assert detail == "Archiving snapshot (50% · 512.0 MB / 1.0 GB · ETA 2m 05s)"

    summary_line = json.dumps({"message_type": "summary", "total_files_processed": 42})
    assert runner.parse_restic_progress(summary_line) == (100.0, "Restic snapshot complete")
    assert runner.parse_restic_progress("not json") == (None, None)


def test_backup_stage_reports_live_progress_and_ignores_zero_percent_for_transfer_start(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path)
    _seed_secrets(cfg)
    device = cfg.devices["willy-iphone"]
    latest_dir = cfg.device_backup_root(device.name) / "latest"
    latest_dir.mkdir(parents=True, exist_ok=True)

    # 1. Stalling at Rich's initial 0% frame MUST still trigger passcode_timeout
    clock = {"t": 100.0}

    def fake_time() -> float:
        val = clock["t"]
        clock["t"] += 20.0
        return val

    r_stall = runner.BackupRunner(cfg, time_fn=fake_time)
    zero_chunk = b"\r\x1b[2Kbackup \x1b[35m  0%\x1b[0m \x1b[32m  0/100\x1b[0m  -:--:--"
    with (
        mock.patch.object(
            runner.subprocess,
            "Popen",
            return_value=_FakePopen(chunks=[zero_chunk], returncode=None),
        ),
        mock.patch.object(runner.selectors, "DefaultSelector", _FakeSelector),
        mock.patch.object(runner.os, "set_blocking"),
        mock.patch.object(runner, "_terminate_process_group"),
    ):
        with pytest.raises(runner.BackupJobError) as exc_info:
            r_stall._run_backup_stage(
                device=device,
                latest_dir=latest_dir,
                usb_mode=True,
                passcode_wait_timeout=30,
                hard_deadline=10_000.0,
                cancel_event=threading.Event(),
                on_transfer_start=lambda: None,
            )
    assert exc_info.value.error_code == "passcode_timeout"

    # 2. 0% -> 25% -> 75% sets TTY env, triggers on_transfer_start at 25%, and reports progress
    captured_envs: list[dict[str, str]] = []
    progress_events: list[tuple[float | None, str | None]] = []
    transfer_starts = 0

    def fake_popen(_cmd: list[str], **kwargs: object) -> _FakePopen:
        captured_envs.append(kwargs["env"])  # type: ignore[arg-type]
        return _FakePopen(
            chunks=[
                b"\r\x1b[2Kbackup   0%   0/100  -:--:--",
                b"\r\x1b[2Kbackup  25%  25/100  0:04:00",
                b"\r\x1b[2Kbackup  75%  75/100  0:01:10",
            ],
            returncode=0,
            polls_before_exit=4,
        )

    def on_start() -> None:
        nonlocal transfer_starts
        transfer_starts += 1

    r_ok = runner.BackupRunner(cfg)
    with (
        mock.patch.object(runner.subprocess, "Popen", side_effect=fake_popen),
        mock.patch.object(runner.selectors, "DefaultSelector", _FakeSelector),
        mock.patch.object(runner.os, "set_blocking"),
        mock.patch.object(runner, "_terminate_process_group"),
    ):
        r_ok._run_backup_stage(
            device=device,
            latest_dir=latest_dir,
            usb_mode=False,
            passcode_wait_timeout=300,
            hard_deadline=1e12,
            cancel_event=threading.Event(),
            on_transfer_start=on_start,
            progress_callback=lambda pct, detail: progress_events.append((pct, detail)),
        )

    assert transfer_starts == 1
    assert [p for p, _ in progress_events] == [0.0, 25.0, 75.0]
    assert "Waiting for device unlock" in (progress_events[0][1] or "")
    assert progress_events[1][1] == "Backing up device (25% · ETA 0:04:00)"
    assert progress_events[2][1] == "Backing up device (75% · ETA 0:01:10)"
    assert captured_envs[0]["TTY_COMPATIBLE"] == "1"
    assert captured_envs[0]["TTY_INTERACTIVE"] == "1"
    assert captured_envs[0]["TERM"] == "xterm-256color"


def test_restic_stage_streams_json_progress(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    _seed_secrets(cfg)
    r = runner.BackupRunner(cfg)
    device_root = cfg.device_backup_root("willy-iphone")
    latest_dir = device_root / "latest"
    latest_dir.mkdir(parents=True, exist_ok=True)

    captured_cmds: list[list[str]] = []
    captured_envs: list[dict[str, str] | None] = []
    progress_events: list[tuple[float | None, str | None]] = []

    status_json = (
        json.dumps(
            {
                "message_type": "status",
                "percent_done": 0.4,
                "bytes_done": 400 * 1024 * 1024,
                "total_bytes": 1000 * 1024 * 1024,
                "seconds_remaining": 60,
            }
        )
        + "\n"
    ).encode("utf-8")
    summary_json = (json.dumps({"message_type": "summary"}) + "\n").encode("utf-8")

    def fake_popen(cmd: list[str], **kwargs: object) -> _FakePopen:
        captured_cmds.append(cmd)
        captured_envs.append(kwargs.get("env"))  # type: ignore[arg-type]
        if "backup" in cmd:
            return _FakePopen(chunks=[status_json, summary_json], returncode=0, polls_before_exit=3)
        return _FakePopen(chunks=[], returncode=0)

    with (
        mock.patch.object(runner.subprocess, "Popen", side_effect=fake_popen),
        mock.patch.object(runner.selectors, "DefaultSelector", _FakeSelector),
        mock.patch.object(runner.os, "set_blocking"),
        mock.patch.object(runner, "_terminate_process_group"),
    ):
        r._run_restic_stage(
            device_root=device_root,
            restic_pass_file=cfg.restic_password_file,
            targets=[latest_dir],
            hard_deadline=1e12,
            cancel_event=threading.Event(),
            progress_callback=lambda pct, detail: progress_events.append((pct, detail)),
        )

    backup_idx = next(i for i, c in enumerate(captured_cmds) if "backup" in c)
    assert "--json" in captured_cmds[backup_idx]
    assert captured_envs[backup_idx] is not None
    assert captured_envs[backup_idx]["RESTIC_PROGRESS_FPS"] == "1"  # type: ignore[index]
    assert (40.0, "Archiving snapshot (40% · 400.0 MB / 1000.0 MB · ETA 1m 00s)") in progress_events
    assert (100.0, "Restic snapshot complete") in progress_events


def test_server_status_exposes_live_progress_and_duration(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    started = threading.Event()
    gate = threading.Event()

    class _ProgressRunner:
        def run_backup_job(
            self,
            device: config.DeviceConfig,
            job_id: str,
            cancel_event: threading.Event,
            passcode_wait_timeout: int | None = None,
            usb_mode: bool = False,
            stage_callback: object = None,
            progress_callback: object = None,
        ) -> runner.JobResult:
            _ = (cancel_event, passcode_wait_timeout, usb_mode)
            stage_callback("backup")  # type: ignore[operator]
            progress_callback(42.5, "Backing up device (42% · ETA 0:03:10)")  # type: ignore[operator]
            started.set()
            gate.wait(timeout=2.0)
            return runner.JobResult(
                job_id=job_id,
                device=device.name,
                status="succeeded",
                error_code=None,
                error_message=None,
                started_at="2026-12-30T10:00:00Z",
                finished_at="2026-12-30T10:00:05Z",
                duration_seconds=5,
                stage="done",
                backup_bytes=1024,
            )

    mgr = server.JobManager(cfg, runner=_ProgressRunner())  # type: ignore[arg-type]
    srv = server.create_server(cfg, host="127.0.0.1", port=0, manager=mgr)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        st, _ = _http_req(
            port,
            "POST",
            "/backup",
            token=cfg.worker_auth_token,
            body=b'{"device":"willy-iphone","usb_mode":true}',
        )
        assert st == 202
        assert started.wait(timeout=2.0)

        st, body = _http_req(port, "GET", "/status", token=cfg.worker_auth_token)
        assert st == 200
        current = body["current_job"]
        assert isinstance(current, dict)
        assert current["stage"] == "backup"
        assert current["progress_percent"] == 42.5
        assert current["progress_detail"] == "Backing up device (42% · ETA 0:03:10)"
        assert isinstance(current["duration_seconds"], int)
        assert current["duration_seconds"] >= 0
    finally:
        gate.set()
        mgr.shutdown(wait_timeout=2.0)
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_describe_devices_size_cache_active_skip_and_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iphone_backup_worker import onboarding

    onboarding.invalidate_device_size_cache()
    cfg = _make_config(tmp_path)
    latest_dir = cfg.device_backup_root("willy-iphone") / "latest"
    latest_dir.mkdir(parents=True, exist_ok=True)
    (latest_dir / "blob.bin").write_bytes(b"0123456789")

    calls = 0
    scan_done = threading.Event()

    def _counting_size(root: Path) -> int:
        nonlocal calls
        calls += 1
        size = runner.compute_dir_size(root)
        scan_done.set()
        return size

    monkeypatch.setattr(onboarding, "compute_dir_size", _counting_size)

    # 1. Uncached + active_device skips background scan completely
    pending_active = onboarding.describe_devices(cfg, active_device="willy-iphone")
    assert calls == 0
    assert pending_active["devices"][0]["latest_bytes"] == 0
    assert pending_active["devices"][0]["size_pending"] is True

    # 2. Cold idle call returns immediately and runs a deduplicated background scan
    cold = onboarding.describe_devices(cfg)
    assert cold["devices"][0]["latest_bytes"] == 0
    assert cold["devices"][0]["size_pending"] is True
    assert scan_done.wait(timeout=3.0)
    # Wait briefly for thread to store cached value after event set
    deadline = threading.Event()
    for _ in range(50):
        res = onboarding.describe_devices(cfg)
        if not res["devices"][0]["size_pending"]:
            break
        deadline.wait(0.01)
    assert calls == 1
    assert res["devices"][0]["latest_bytes"] == 10
    assert res["devices"][0]["size_pending"] is False

    # 3. set_device_size_cache primes cache directly without walking
    onboarding.set_device_size_cache(latest_dir, 999)
    primed = onboarding.describe_devices(cfg)
    assert calls == 1
    assert primed["devices"][0]["latest_bytes"] == 999
    assert primed["devices"][0]["size_pending"] is False

    # 4. Persisted last_succeeded_bytes seeds cache on cold start when Manifest.db exists
    (latest_dir / "Manifest.db").write_bytes(b"sqlite")
    onboarding.invalidate_device_size_cache(latest_dir)
    seeded = onboarding.describe_devices(
        cfg,
        last_jobs={"willy-iphone": {"last_succeeded_bytes": 555}},
    )
    assert calls == 1
    assert seeded["devices"][0]["latest_bytes"] == 555
    assert seeded["devices"][0]["size_pending"] is False

    # 5. Invalidation clears cached entry cleanly and schedules a fresh background scan
    scan_done.clear()
    onboarding.invalidate_device_size_cache(latest_dir)
    re_cold = onboarding.describe_devices(cfg)
    assert re_cold["devices"][0]["size_pending"] is True
    assert scan_done.wait(timeout=3.0)


def test_pair_usb_device_retries_password_protected_then_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iphone_backup_worker import onboarding

    cfg = _make_config(tmp_path, devices={})
    attempts: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        attempts.append(cmd)
        if cmd[:3] == ["pymobiledevice3", "lockdown", "pair"] and len(attempts) < 3:
            return subprocess.CompletedProcess(
                cmd,
                1,
                stdout="",
                stderr="ERROR Device is password protected. Please unlock and retry.",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(onboarding.subprocess, "run", _fake_run)
    monkeypatch.setattr(onboarding, "detect_usb_udid", lambda _u: "00008130-UNLOCKED")
    monkeypatch.setattr(onboarding.time, "sleep", lambda _s: None)

    dev = onboarding.pair_usb_device(
        cfg,
        name="willy-iphone",
        ip="192.168.1.50",
        unlock_retry_seconds=45,
        unlock_retry_interval=3.0,
    )
    assert dev.udid == "00008130-UNLOCKED"
    assert len(attempts) == 5
    assert config.load_devices_json(cfg.devices_json_path)["willy-iphone"].udid == (
        "00008130-UNLOCKED"
    )

    # Retry window expiry returns actionable locked-device error
    clock = {"t": 100.0}

    def _fake_mono() -> float:
        val = clock["t"]
        clock["t"] += 25.0
        return val

    def _always_locked(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            cmd,
            1,
            stdout="",
            stderr="ERROR Device is password protected. Please unlock and retry.",
        )

    monkeypatch.setattr(onboarding.subprocess, "run", _always_locked)
    monkeypatch.setattr(onboarding.time, "monotonic", _fake_mono)
    with pytest.raises(onboarding.OnboardingError, match="still locked"):
        onboarding.pair_usb_device(
            cfg,
            name="locked-phone",
            unlock_retry_seconds=30,
            unlock_retry_interval=3.0,
        )


def test_job_log_and_persisted_history_endpoints(tmp_path: Path) -> None:
    cleaned = runner.sanitize_log_lines(
        "\x1b[32mStarting backup\x1b[0m\nEnter backup password:\nsecret123 leaked\nDone\n",
        redact_secret="secret123",
    )
    assert cleaned == ["Starting backup", "Done"]

    cfg = _make_config(tmp_path)

    class _LogRunner:
        def run_backup_job(
            self,
            device: config.DeviceConfig,
            job_id: str,
            cancel_event: threading.Event,
            passcode_wait_timeout: int | None = None,
            usb_mode: bool = False,
            stage_callback: object = None,
            progress_callback: object = None,
            log_callback: object = None,
        ) -> runner.JobResult:
            _ = (cancel_event, passcode_wait_timeout, usb_mode)
            stage_callback("backup")  # type: ignore[operator]
            progress_callback(10.0, "Backing up device (10%)")  # type: ignore[operator]
            log_callback("Backing up 10%")  # type: ignore[operator]
            return runner.JobResult(
                job_id=job_id,
                device=device.name,
                status="succeeded",
                error_code=None,
                error_message=None,
                started_at="2026-12-30T10:00:00Z",
                finished_at="2026-12-30T10:02:00Z",
                duration_seconds=120,
                stage="done",
                backup_bytes=2048,
            )

    mgr = server.JobManager(cfg, runner=_LogRunner())  # type: ignore[arg-type]
    srv = server.create_server(cfg, host="127.0.0.1", port=0, manager=mgr)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        # Both endpoints require Bearer auth when BYPASS_LOCAL_AUTH is false
        for path in ("/api/job-log", "/api/history"):
            st_unauth, _ = _http_req(port, "GET", path, token=None)
            assert st_unauth == 401

        st, _ = _http_req(
            port,
            "POST",
            "/backup",
            token=cfg.worker_auth_token,
            body=b'{"device":"willy-iphone","usb_mode":true}',
        )
        assert st == 202
        mgr.shutdown(wait_timeout=2.0)

        st, log_data = _http_req(port, "GET", "/api/job-log", token=cfg.worker_auth_token)
        assert st == 200
        lines = [entry["line"] for entry in log_data["lines"]]  # type: ignore[union-attr]
        assert "Backing up 10%" in lines
        assert any("Job succeeded" in line for line in lines)

        st, hist_data = _http_req(port, "GET", "/api/history", token=cfg.worker_auth_token)
        assert st == 200
        assert len(hist_data["jobs"]) == 1  # type: ignore[arg-type]
        assert cfg.history_json_path.is_file()

        # Simulate container restart — fresh JobManager reloads /config/history.json
        mgr2 = server.JobManager(cfg)
        st2 = mgr2.get_status()
        assert st2["last_job"]["status"] == "succeeded"  # type: ignore[index]
        assert st2["last_job"]["finished_at"] == "2026-12-30T10:02:00Z"  # type: ignore[index]
        devs = _http_req(port, "GET", "/api/devices", token=cfg.worker_auth_token)[1]
        assert devs["devices"][0]["last_backup_at"] == "2026-12-30T10:02:00Z"  # type: ignore[index]
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


# ---------------------------------------------------------------------------
# 6. Zero-stored-password cleanup, messages.py & restore.py tests
# ---------------------------------------------------------------------------


def test_cleanup_legacy_plaintext_preserves_restic_and_latest(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    config.write_secret_file(cfg.restic_password_file, "keep-restic")
    config.write_secret_file(cfg.device_pass_path("willy-iphone"), "delete-me-1")
    config.write_secret_file(cfg.secrets_dir / "other-ipad.pass", "delete-me-2")

    dev_root = cfg.device_backup_root("willy-iphone")
    latest_keep = dev_root / "latest" / "Manifest.db"
    latest_keep.parent.mkdir(parents=True, exist_ok=True)
    latest_keep.write_bytes(b"encrypted-manifest")
    restic_keep = dev_root / "restic-repo" / "config"
    restic_keep.parent.mkdir(parents=True, exist_ok=True)
    restic_keep.write_text("restic-cfg", encoding="utf-8")

    for legacy_name in (
        "imessage-archive",
        "imessage-archive.staging.job1",
        "imessage-archive.old.job2",
    ):
        legacy_dir = dev_root / legacy_name
        legacy_dir.mkdir(parents=True, exist_ok=True)
        (legacy_dir / "index.html").write_text("plaintext", encoding="utf-8")

    summary = config.cleanup_legacy_plaintext(cfg)
    assert summary == {"pass_files_removed": 2, "archive_dirs_removed": 3}
    assert cfg.restic_password_file.is_file()
    assert not cfg.device_pass_path("willy-iphone").exists()
    assert not (cfg.secrets_dir / "other-ipad.pass").exists()
    assert latest_keep.is_file()
    assert restic_keep.is_file()
    assert not (dev_root / "imessage-archive").exists()
    assert not (dev_root / "imessage-archive.staging.job1").exists()
    assert not (dev_root / "imessage-archive.old.job2").exists()


def test_devices_json_encryption_enabled_backwards_compat(tmp_path: Path) -> None:
    path = tmp_path / "devices.json"
    path.write_text(
        json.dumps(
            {
                "legacy-str": "00008130-LEGACY",
                "old-obj": {"udid": "00008130-OLD", "ip": "192.168.1.40"},
                "new-obj": {
                    "udid": "00008130-NEW",
                    "ip": "192.168.1.41",
                    "encryption_enabled": True,
                },
            }
        ),
        encoding="utf-8",
    )
    loaded = config.load_devices_json(path)
    assert loaded["legacy-str"].encryption_enabled is False
    assert loaded["old-obj"].encryption_enabled is False
    assert loaded["new-obj"].encryption_enabled is True

    config.save_devices_json(path, loaded)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert "encryption_enabled" not in raw["old-obj"]
    assert raw["new-obj"]["encryption_enabled"] is True


def test_messages_decode_attributed_body_and_contacts(tmp_path: Path) -> None:
    import sqlite3

    from iphone_backup_worker import messages

    sample = "Hello from iOS 18!"
    blob = b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x08NSString\x01\x94\x84\x01+"
    blob += bytes([len(sample.encode("utf-8"))]) + sample.encode("utf-8") + b"\x86"
    assert messages.decode_attributed_body(blob) == sample

    ab_path = tmp_path / "AddressBook.sqlitedb"
    conn = sqlite3.connect(str(ab_path))
    conn.execute(
        "CREATE TABLE ABPerson (ROWID INTEGER PRIMARY KEY, First TEXT, "
        "Last TEXT, Organization TEXT)"
    )
    conn.execute("CREATE TABLE ABMultiValue (record_id INTEGER, property INTEGER, value TEXT)")
    conn.execute("INSERT INTO ABPerson VALUES (1, 'Alice', 'Smith', NULL)")
    conn.execute("INSERT INTO ABMultiValue VALUES (1, 3, '+1 (555) 123-4567')")
    conn.execute("INSERT INTO ABMultiValue VALUES (1, 4, 'Alice@Example.com')")
    conn.commit()
    conn.close()

    cmap = messages.load_contacts_map(ab_path)
    assert cmap["5551234567"] == "Alice Smith"
    assert cmap["alice@example.com"] == "Alice Smith"


def test_messages_transcode_attachment_heic_to_jpeg() -> None:
    from PIL import Image

    from iphone_backup_worker import messages

    messages._ensure_heif_registered()
    img = Image.new("RGB", (8, 8), color=(10, 120, 220))
    buf = io.BytesIO()
    img.save(buf, format="HEIF")
    heic_bytes = buf.getvalue()

    out_bytes, out_mime, transcoded = messages.transcode_attachment_bytes(
        heic_bytes, "photo.HEIC", "image/heic"
    )
    assert transcoded is True
    assert out_mime == "image/jpeg"
    assert out_bytes[:2] == b"\xff\xd8"


def _build_fake_ios_backup(backup_dir: Path) -> None:
    """Create a minimal unencrypted iOS backup fixture with sms.db, contacts & attachment."""
    import hashlib
    import plistlib
    import sqlite3

    backup_dir.mkdir(parents=True, exist_ok=True)
    (backup_dir / "Manifest.plist").write_bytes(
        plistlib.dumps(
            {
                "IsEncrypted": False,
                "Version": "10.0",
                "Lockdown": {"ProductVersion": "18.2", "DeviceName": "Test iPhone"},
                "Applications": {},
            }
        )
    )
    (backup_dir / "Info.plist").write_bytes(
        plistlib.dumps({"Product Version": "18.2", "Last Backup Date": "2026-12-30T10:00:00Z"})
    )
    (backup_dir / "Status.plist").write_bytes(plistlib.dumps({"IsFullBackup": True}))

    sms_db = backup_dir / "_tmp_sms.db"
    sc = sqlite3.connect(str(sms_db))
    sc.execute(
        "CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, chat_identifier TEXT, "
        "display_name TEXT, service_name TEXT)"
    )
    sc.execute("CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT)")
    sc.execute(
        "CREATE TABLE message (ROWID INTEGER PRIMARY KEY, text TEXT, attributedBody BLOB, "
        "date INTEGER, is_from_me INTEGER, service TEXT, handle_id INTEGER)"
    )
    sc.execute("CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER)")
    sc.execute("CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER)")
    sc.execute(
        "CREATE TABLE attachment (ROWID INTEGER PRIMARY KEY, filename TEXT, mime_type TEXT, "
        "transfer_name TEXT, uti TEXT, total_bytes INTEGER)"
    )
    sc.execute("CREATE TABLE message_attachment_join (message_id INTEGER, attachment_id INTEGER)")

    sc.execute("INSERT INTO handle VALUES (1, '+15551234567')")
    sc.execute("INSERT INTO chat VALUES (1, '+15551234567', '', 'iMessage')")
    sc.execute("INSERT INTO chat_handle_join VALUES (1, 1)")

    attr_text = "Decoded body match!"
    attr_blob = (
        b"\x04\x0bstreamtyped\x00NSString\x01+"
        + bytes([len(attr_text)])
        + attr_text.encode("utf-8")
    )
    sc.execute(
        "INSERT INTO message VALUES "
        "(1, 'First message', NULL, 788918400000000000, 0, 'iMessage', 1)"
    )
    sc.execute(
        "INSERT INTO message VALUES (2, NULL, ?, 788918460000000000, 1, 'iMessage', 0)",
        (attr_blob,),
    )
    sc.execute("INSERT INTO chat_message_join VALUES (1, 1)")
    sc.execute("INSERT INTO chat_message_join VALUES (1, 2)")
    att_rel = "Library/SMS/Attachments/ab/Willy's photo.txt"
    sc.execute(
        "INSERT INTO attachment VALUES (7, ?, 'text/plain', ?, 'public.plain-text', 11)",
        (f"~/{att_rel}", "Willy's photo.txt"),
    )
    sc.execute("INSERT INTO message_attachment_join VALUES (2, 7)")
    sc.commit()
    sc.close()

    ab_db = backup_dir / "_tmp_ab.db"
    ac = sqlite3.connect(str(ab_db))
    ac.execute(
        "CREATE TABLE ABPerson (ROWID INTEGER PRIMARY KEY, First TEXT, "
        "Last TEXT, Organization TEXT)"
    )
    ac.execute("CREATE TABLE ABMultiValue (record_id INTEGER, property INTEGER, value TEXT)")
    ac.execute("INSERT INTO ABPerson VALUES (1, 'Alice', 'Wonder', NULL)")
    ac.execute("INSERT INTO ABMultiValue VALUES (1, 3, '+15551234567')")
    ac.commit()
    ac.close()

    def _mbfile_blob(size: int) -> bytes:
        meta = {
            "$version": 100000,
            "$archiver": "NSKeyedArchiver",
            "$top": {"root": plistlib.UID(1)},
            "$objects": [
                "$null",
                {
                    "$class": plistlib.UID(2),
                    "LastModified": 1700000000,
                    "Birth": 1700000000,
                    "LastStatusChange": 1700000000,
                    "Size": size,
                    "Mode": 0o100644,
                    "GroupID": 501,
                    "UserID": 501,
                },
                {
                    "$classname": "MBFile",
                    "$classes": ["MBFile", "NSObject"],
                },
            ],
        }
        return plistlib.dumps(meta, fmt=plistlib.FMT_BINARY)

    mdb = sqlite3.connect(str(backup_dir / "Manifest.db"))
    mdb.execute(
        "CREATE TABLE Files (fileID TEXT PRIMARY KEY, domain TEXT, "
        "relativePath TEXT, flags INTEGER, file BLOB)"
    )

    entries = [
        (
            "3d0d7e5fb2ce288813306e4d4636395e047a3d28",
            "HomeDomain",
            "Library/SMS/sms.db",
            sms_db.read_bytes(),
        ),
        (
            "31bb7ba8914766d4ba40d6dfb6113c8b614be442",
            "HomeDomain",
            "Library/AddressBook/AddressBook.sqlitedb",
            ab_db.read_bytes(),
        ),
        (
            hashlib.sha1(f"MediaDomain-{att_rel}".encode()).hexdigest(),
            "MediaDomain",
            att_rel,
            b"hello world",
        ),
    ]
    for fid, domain, relpath, content in entries:
        dest = backup_dir / fid[:2] / fid
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        mdb.execute(
            "INSERT INTO Files VALUES (?, ?, ?, 1, ?)",
            (fid, domain, relpath, _mbfile_blob(len(content))),
        )
    mdb.commit()
    mdb.close()
    sms_db.unlink()
    ab_db.unlink()


def test_messages_session_manager_and_http_api(tmp_path: Path) -> None:
    from iphone_backup_worker import messages

    cfg = _make_config(tmp_path)
    dev = cfg.devices["willy-iphone"]
    backup_dir = cfg.device_backup_root(dev.name) / "latest" / dev.udid
    _build_fake_ios_backup(backup_dir)

    mgr = server.JobManager(cfg)
    sess_mgr = messages.MessageSessionManager(ttl_seconds=60)
    srv = server.WorkerHTTPServer(("127.0.0.1", 0), cfg, mgr, message_sessions=sess_mgr)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        # Unlock
        st, unlock = _http_req(
            port,
            "POST",
            "/api/messages/unlock",
            token=cfg.worker_auth_token,
            body=json.dumps(
                {"device": dev.name, "password": "any-pw", "snapshot_id": "latest"}
            ).encode(),
        )
        assert st == 200
        sid = str(unlock["session_id"])

        # Missing session header returns 401 session_locked (distinct from worker auth)
        st, locked_err = _http_req(port, "GET", "/api/messages/chats", token=cfg.worker_auth_token)
        assert st == 401
        assert locked_err["error"] == "session_locked"

        def _msg_get(
            path: str, headers_extra: dict[str, str] | None = None
        ) -> tuple[int, bytes, dict[str, str]]:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
            hdrs = {"Authorization": f"Bearer {cfg.worker_auth_token}", "X-Messages-Session": sid}
            if headers_extra:
                hdrs.update(headers_extra)
            conn.request("GET", path, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            out_hdrs = {k.lower(): v for k, v in resp.getheaders()}
            conn.close()
            return resp.status, data, out_hdrs

        # Chats resolved against AddressBook
        st, raw, _ = _msg_get("/api/messages/chats")
        assert st == 200
        chats = json.loads(raw)["chats"]
        assert len(chats) == 1
        assert chats[0]["title"] == "Alice Wonder"

        # Messages include decoded attributedBody + apostrophe attachment
        st, raw, _ = _msg_get("/api/messages/chats/1?limit=10")
        assert st == 200
        msgs = json.loads(raw)["messages"]
        assert len(msgs) == 2
        assert msgs[1]["text"] == "Decoded body match!"
        assert msgs[1]["attachments"][0]["filename"] == "Willy's photo.txt"

        # Search hits attributedBody
        st, raw, _ = _msg_get("/api/messages/search?q=Decoded")
        assert st == 200
        hits = json.loads(raw)["results"]
        assert len(hits) == 1
        assert hits[0]["message_id"] == 2

        # Attachment with apostrophe serves full & Range 206
        st, raw, _ = _msg_get("/api/messages/attachments/7")
        assert st == 200
        assert raw == b"hello world"
        st, raw, hdrs = _msg_get("/api/messages/attachments/7", {"Range": "bytes=0-4"})
        assert st == 206
        assert raw == b"hello"
        assert hdrs["content-range"] == "bytes 0-4/11"

        # Lock wipes session dir and subsequent read returns 401 session_locked
        session_dir = sess_mgr._sessions[sid].session_dir
        assert session_dir.is_dir()
        st, _ = _http_req(
            port,
            "POST",
            "/api/messages/lock",
            token=cfg.worker_auth_token,
            body=json.dumps({"session_id": sid}).encode(),
        )
        assert st == 200
        assert not session_dir.exists()
        st, raw, _ = _msg_get("/api/messages/chats")
        assert st == 401
        assert json.loads(raw)["error"] == "session_locked"

        # Idle TTL eviction wipes session dir and returns 401 session_locked
        st, unlock2 = _http_req(
            port,
            "POST",
            "/api/messages/unlock",
            token=cfg.worker_auth_token,
            body=json.dumps(
                {"device": dev.name, "password": "any-pw", "snapshot_id": "latest"}
            ).encode(),
        )
        assert st == 200
        sid2 = str(unlock2["session_id"])
        sess2_dir = sess_mgr._sessions[sid2].session_dir
        assert sess2_dir.is_dir()
        sess_mgr._sessions[sid2].last_access -= 120
        sess_mgr._evict_expired()
        assert not sess2_dir.exists()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
        conn.request(
            "GET",
            "/api/messages/chats",
            headers={
                "Authorization": f"Bearer {cfg.worker_auth_token}",
                "X-Messages-Session": sid2,
            },
        )
        resp = conn.getresponse()
        body_raw = resp.read()
        conn.close()
        assert resp.status == 401
        assert json.loads(body_raw)["error"] == "session_locked"
    finally:
        sess_mgr.close_all()
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_restore_module_snapshots_staged_and_selective_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import plistlib

    from iphone_backup_worker import onboarding, restore

    cfg = _make_config(tmp_path)
    dev = cfg.devices["willy-iphone"]
    config.write_secret_file(cfg.restic_password_file, "restic-secret")

    # 1. list_restic_snapshots parses and sorts newest-first
    repo_dir = cfg.device_backup_root(dev.name) / "restic-repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "config").write_text("ok", encoding="utf-8")
    fake_snaps = [
        {"id": "1111aaaa2222bbbb", "short_id": "1111aaaa", "time": "2026-12-01T01:00:00Z"},
        {"id": "9999cccc8888dddd", "short_id": "9999cccc", "time": "2026-12-30T01:00:00Z"},
    ]
    monkeypatch.setattr(
        restore.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(
            [], 0, stdout=json.dumps(fake_snaps), stderr=""
        ),
    )
    snaps = restore.list_restic_snapshots(cfg, dev.name)
    assert [s["short_id"] for s in snaps] == ["9999cccc", "1111aaaa"]

    # 2. Staged list/delete + traversal guard
    staged_dir = cfg.device_backup_root(dev.name) / "restores" / "9999cccc"
    (staged_dir / dev.udid).mkdir(parents=True, exist_ok=True)
    (staged_dir / dev.udid / "Manifest.db").write_bytes(b"12345")
    listed = restore.list_staged_restores(cfg, dev.name)
    assert len(listed) == 1
    assert listed[0]["stage_id"] == "9999cccc"
    assert listed[0]["size_bytes"] == 5
    with pytest.raises(ValueError):
        restore.delete_staged_restore(cfg, dev.name, "../latest")
    assert restore.delete_staged_restore(cfg, dev.name, "9999cccc") is True
    assert not staged_dir.exists()

    # 3. confirm_device mismatch returns 400 on POST /api/restore
    srv = server.create_server(cfg, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        st, err = _http_req(
            port,
            "POST",
            "/api/restore",
            token=cfg.worker_auth_token,
            body=json.dumps(
                {
                    "device": dev.name,
                    "confirm_device": "wrong-name",
                    "password": "pw",
                    "mode": "full",
                }
            ).encode(),
        )
        assert st == 400
        assert err["error"] == "invalid_request"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)

    # 4. Non-USB device rejected cleanly
    monkeypatch.setattr(
        onboarding,
        "list_usb_devices",
        lambda: [{"udid": dev.udid, "connection_type": "Network"}],
    )
    res_net = restore.run_usb_restore_job(
        config=cfg,
        device=dev,
        job_id="rst-net",
        snapshot_id="latest",
        mode="full",
        password="pw",
        safety_backup=False,
        cancel_event=threading.Event(),
    )
    assert res_net.status == "failed"
    assert "not connected over USB" in (res_net.error_message or "")

    # 5. Selective clone does NOT mutate latest/ and sets IsFullBackup=False
    latest_udid = cfg.device_backup_root(dev.name) / "latest" / dev.udid
    _build_fake_ios_backup(latest_udid)
    clone_root = tmp_path / "clone"
    restore.prepare_selective_clone(
        source_udid_dir=latest_udid,
        clone_root=clone_root,
        udid=dev.udid,
        mode="messages",
        password="",
    )
    orig_status = plistlib.loads((latest_udid / "Status.plist").read_bytes())
    clone_status = plistlib.loads((clone_root / dev.udid / "Status.plist").read_bytes())
    assert orig_status["IsFullBackup"] is True
    assert clone_status["IsFullBackup"] is False
    assert (latest_udid / "31" / "31bb7ba8914766d4ba40d6dfb6113c8b614be442").is_file()
    assert not (clone_root / dev.udid / "31" / "31bb7ba8914766d4ba40d6dfb6113c8b614be442").exists()
    assert (clone_root / dev.udid / "3d" / "3d0d7e5fb2ce288813306e4d4636395e047a3d28").is_file()


# ---------------------------------------------------------------------------
# 7. Restic password rotation tests
# ---------------------------------------------------------------------------


def _seed_restic_repo(cfg: config.WorkerConfig, device_name: str) -> Path:
    repo_dir = cfg.device_backup_root(device_name) / "restic-repo"
    (repo_dir / "keys").mkdir(parents=True, exist_ok=True)
    (repo_dir / "config").write_text("restic-repo-config", encoding="utf-8")
    return repo_dir


def test_rotate_restic_password_rekeys_all_repos_and_updates_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iphone_backup_worker import onboarding

    cfg = _make_config(tmp_path)
    config.write_secret_file(cfg.restic_password_file, "old-restic-pw")
    repo_a = _seed_restic_repo(cfg, "alpha-iphone")
    repo_b = _seed_restic_repo(cfg, "beta-ipad")

    calls: list[tuple[Path, str, list[str]]] = []
    chown_calls: list[Path] = []

    def fake_key_cmd(
        repo_dir: Path,
        pass_file: Path,
        args: list[str],
        timeout: int = 60,
    ) -> subprocess.CompletedProcess[str]:
        _ = timeout
        pw = pass_file.read_text(encoding="utf-8").rstrip("\r\n")
        assert "old-restic-pw" not in " ".join(args)
        assert "new-restic-pw" not in " ".join(args)
        calls.append((repo_dir, pw, args))
        dev_tag = repo_dir.parent.name
        if args == ["list", "--json"]:
            if pw == "old-restic-pw":
                return subprocess.CompletedProcess(
                    [], 0, stdout=json.dumps([{"id": f"old-{dev_tag}", "current": True}]), stderr=""
                )
            return subprocess.CompletedProcess(
                [], 0, stdout=json.dumps([{"id": f"new-{dev_tag}", "current": True}]), stderr=""
            )
        if args[:2] == ["add", "--new-password-file"]:
            assert Path(args[2]).read_text(encoding="utf-8").rstrip("\r\n") == "new-restic-pw"
            return subprocess.CompletedProcess([], 0, stdout="", stderr="")
        if args[0] == "remove":
            return subprocess.CompletedProcess([], 0, stdout="", stderr="")
        raise AssertionError(f"Unexpected restic key args: {args}")

    monkeypatch.setattr(onboarding, "_run_restic_key_cmd", fake_key_cmd)
    monkeypatch.setattr(onboarding, "chown_recursive", lambda p, _u, _g: chown_calls.append(p))

    res = onboarding.rotate_restic_password(cfg, new_password="new-restic-pw")
    assert res == {
        "status": "rotated",
        "rotated_repos": ["alpha-iphone", "beta-ipad"],
        "warnings": [],
    }
    assert cfg.restic_password_file.read_text(encoding="utf-8").rstrip("\r\n") == "new-restic-pw"
    assert stat.S_IMODE(cfg.restic_password_file.stat().st_mode) == 0o600
    assert sorted(chown_calls) == sorted([repo_a / "keys", repo_b / "keys"])

    # Verify ordering: pre-flight list both, add+verify both, then remove old keys.
    ops = [(r.parent.name, pw, a[0]) for r, pw, a in calls]
    assert ops[:2] == [
        ("alpha-iphone", "old-restic-pw", "list"),
        ("beta-ipad", "old-restic-pw", "list"),
    ]
    assert ops[2:6] == [
        ("alpha-iphone", "old-restic-pw", "add"),
        ("alpha-iphone", "new-restic-pw", "list"),
        ("beta-ipad", "old-restic-pw", "add"),
        ("beta-ipad", "new-restic-pw", "list"),
    ]
    assert ops[6:] == [
        ("alpha-iphone", "new-restic-pw", "remove"),
        ("beta-ipad", "new-restic-pw", "remove"),
    ]


def test_rotate_restic_password_rolls_back_on_partial_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iphone_backup_worker import onboarding

    cfg = _make_config(tmp_path)
    config.write_secret_file(cfg.restic_password_file, "old-restic-pw")
    _seed_restic_repo(cfg, "alpha-iphone")
    _seed_restic_repo(cfg, "beta-ipad")

    removed_keys: list[tuple[str, str]] = []

    def fake_key_cmd(
        repo_dir: Path,
        pass_file: Path,
        args: list[str],
        timeout: int = 60,
    ) -> subprocess.CompletedProcess[str]:
        _ = timeout
        pw = pass_file.read_text(encoding="utf-8").rstrip("\r\n")
        dev_tag = repo_dir.parent.name
        if args == ["list", "--json"]:
            key_id = f"old-{dev_tag}" if pw == "old-restic-pw" else f"new-{dev_tag}"
            return subprocess.CompletedProcess(
                [], 0, stdout=json.dumps([{"id": key_id, "current": True}]), stderr=""
            )
        if args[:2] == ["add", "--new-password-file"]:
            if dev_tag == "beta-ipad":
                return subprocess.CompletedProcess([], 1, stdout="", stderr="disk full")
            return subprocess.CompletedProcess([], 0, stdout="", stderr="")
        if args[0] == "remove":
            removed_keys.append((dev_tag, args[1]))
            return subprocess.CompletedProcess([], 0, stdout="", stderr="")
        raise AssertionError(f"Unexpected restic key args: {args}")

    monkeypatch.setattr(onboarding, "_run_restic_key_cmd", fake_key_cmd)

    with pytest.raises(onboarding.OnboardingError, match="beta-ipad"):
        onboarding.rotate_restic_password(cfg, new_password="new-restic-pw")

    # Rolled back the key added to alpha-iphone and left restic.pass untouched.
    assert removed_keys == [("alpha-iphone", "new-alpha-iphone")]
    assert cfg.restic_password_file.read_text(encoding="utf-8").rstrip("\r\n") == "old-restic-pw"


def test_rotate_restic_password_preflight_failure_touches_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iphone_backup_worker import onboarding

    cfg = _make_config(tmp_path)
    config.write_secret_file(cfg.restic_password_file, "wrong-pw")
    _seed_restic_repo(cfg, "alpha-iphone")

    seen_ops: list[str] = []

    def fake_key_cmd(
        repo_dir: Path,
        pass_file: Path,
        args: list[str],
        timeout: int = 60,
    ) -> subprocess.CompletedProcess[str]:
        _ = (repo_dir, pass_file, timeout)
        seen_ops.append(args[0])
        return subprocess.CompletedProcess([], 1, stdout="", stderr="wrong password")

    monkeypatch.setattr(onboarding, "_run_restic_key_cmd", fake_key_cmd)

    with pytest.raises(onboarding.OnboardingError, match="Pre-flight failed.*alpha-iphone"):
        onboarding.rotate_restic_password(cfg, new_password="new-restic-pw")

    assert seen_ops == ["list"]
    assert cfg.restic_password_file.read_text(encoding="utf-8").rstrip("\r\n") == "wrong-pw"


def test_rotate_restic_password_http_endpoint_and_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iphone_backup_worker import onboarding

    cfg = _make_config(tmp_path)
    config.write_secret_file(cfg.restic_password_file, "old-pw")
    monkeypatch.setattr(
        onboarding,
        "rotate_restic_password",
        lambda _cfg, new_password, current_password=None: {
            "status": "rotated",
            "rotated_repos": ["willy-iphone"],
            "warnings": [],
        },
    )

    srv = server.create_server(cfg, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        st, _ = _http_req(
            port,
            "POST",
            "/api/restic-password/rotate",
            token=cfg.worker_auth_token,
            body=b'{"new_password":"   "}',
        )
        assert st == 400

        with config.acquire_job_lock(cfg.job_lock_path):
            st, _ = _http_req(
                port,
                "POST",
                "/api/restic-password/rotate",
                token=cfg.worker_auth_token,
                body=b'{"new_password":"brand-new-pw"}',
            )
            assert st == 409

        st, data = _http_req(
            port,
            "POST",
            "/api/restic-password/rotate",
            token=cfg.worker_auth_token,
            body=b'{"new_password":"brand-new-pw","current_password":"old-pw"}',
        )
        assert st == 200
        assert data == {
            "status": "rotated",
            "rotated_repos": ["willy-iphone"],
            "warnings": [],
        }
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_cli_change_restic_password(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_config(tmp_path)
    config.write_secret_file(cfg.restic_password_file, "old-pw")
    monkeypatch.setattr(cli.WorkerConfig, "from_env", classmethod(lambda cls: cfg))

    prompts = iter(["override-old-pw", "brand-new-pw", "brand-new-pw"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda _p: next(prompts))

    captured: dict[str, object] = {}

    def fake_rotate(
        _cfg: config.WorkerConfig,
        new_password: str,
        current_password: str | None = None,
    ) -> dict[str, object]:
        captured["new_password"] = new_password
        captured["current_password"] = current_password
        return {"status": "rotated", "rotated_repos": ["willy-iphone"], "warnings": []}

    monkeypatch.setattr(cli.onboarding, "rotate_restic_password", fake_rotate)
    rc = cli.main(["change-restic-password", "--prompt-current"])
    assert rc == 0
    assert captured == {
        "new_password": "brand-new-pw",
        "current_password": "override-old-pw",
    }


# ---------------------------------------------------------------------------
# 8. Branding, Packaging, Assets, Web UI, Settings, Scheduler, Battery & Notifications
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parent.parent


def test_branding_packaging_and_templates() -> None:
    import tomllib
    import xml.etree.ElementTree as ET

    pyproject_data = tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject_data["project"]
    assert project["name"] == "ios-backup-vault"
    assert project["scripts"]["ios-backup-vault"] == "iphone_backup_worker.cli:main"
    assert project["scripts"]["iphone-backup"] == "iphone_backup_worker.cli:main"

    force_include = pyproject_data["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert force_include["assets"] == "iphone_backup_worker/assets"

    parser = cli.build_parser()
    assert parser.prog == "ios-backup-vault"
    subparsers_actions = [
        a for a in parser._actions if isinstance(a, cli.argparse._SubParsersAction)
    ]
    assert len(subparsers_actions) == 1
    assert {
        "serve",
        "pair",
        "enable-encryption",
        "usb-backup",
        "export-only",
        "change-restic-password",
    }.issubset(set(subparsers_actions[0].choices.keys()))

    assert not (_REPO_ROOT / "iphone-backup-worker.xml").exists()
    xml_path = _REPO_ROOT / "ios-backup-vault.xml"
    assert xml_path.is_file()
    tree = ET.fromstring(xml_path.read_text(encoding="utf-8"))
    assert tree.findtext("Name") == "ios-backup-vault"
    assert "ghcr.io/willyzha/ios-backup-vault" in (tree.findtext("Repository") or "")
    icon_url = tree.findtext("Icon") or ""
    assert icon_url.startswith("https://") and icon_url.endswith("assets/icon.png")
    overview = tree.findtext("Overview") or ""
    assert "iOS Backup Vault" in overview
    assert "zero-stored-password" in overview
    cfg_entries = [
        elem.text or "" for elem in tree.findall("Config") if elem.attrib.get("Target") == "/config"
    ]
    assert cfg_entries == ["/mnt/user/appdata/ios-backup-vault"]

    compose_path = _REPO_ROOT / "docker-compose.yml"
    assert compose_path.is_file()
    compose_txt = compose_path.read_text(encoding="utf-8")
    assert "ghcr.io/willyzha/ios-backup-vault:latest" in compose_txt
    assert "container_name: ios-backup-vault" in compose_txt


def test_assets_geometry_dimensions_and_unauthenticated_routes(tmp_path: Path) -> None:
    import xml.etree.ElementTree as ET

    from PIL import Image

    assets_dir = _REPO_ROOT / "assets"
    svg_text = (assets_dir / "icon.svg").read_text(encoding="utf-8")
    svg_root = ET.fromstring(svg_text)
    assert svg_root.tag.endswith("svg")
    assert svg_root.attrib.get("viewBox") == "0 0 512 512"
    svg_without_ns = svg_text.replace("http://www.w3.org/2000/svg", "")
    assert "http://" not in svg_without_ns.lower()
    assert "https://" not in svg_without_ns.lower()
    assert "<image" not in svg_text.lower()
    assert "href=" not in svg_text.lower()
    assert len(list(svg_root)) >= 4

    with Image.open(assets_dir / "icon.png") as png_img:
        assert png_img.size == (512, 512)
        assert png_img.mode == "RGBA"
        for corner in ((0, 0), (511, 0), (0, 511), (511, 511)):
            pixel = png_img.getpixel(corner)
            assert isinstance(pixel, tuple) and pixel[3] == 0

    with Image.open(assets_dir / "apple-touch-icon.png") as touch_img:
        assert touch_img.size == (180, 180)
        rgb = touch_img.convert("RGB")
        for corner in ((0, 0), (179, 0), (0, 179), (179, 179)):
            assert rgb.getpixel(corner) == (15, 23, 42)

    with Image.open(assets_dir / "favicon.ico") as ico_img:
        ico_sizes = set(ico_img.info.get("sizes") or ())
        assert {(16, 16), (32, 32)}.issubset(ico_sizes)

    cfg = _make_config(tmp_path, worker_auth_token="strict-token", bypass_local_auth=False)
    srv = server.create_server(cfg, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        for route, expected_ctype, file_name in (
            ("/favicon.ico", "image/x-icon", "favicon.ico"),
            ("/favicon.svg", "image/svg+xml", "icon.svg"),
            ("/apple-touch-icon.png", "image/png", "apple-touch-icon.png"),
            ("/assets/icon.png", "image/png", "icon.png"),
        ):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
            conn.request("GET", route)
            resp = conn.getresponse()
            data = resp.read()
            conn.close()
            assert resp.status == 200, f"Expected 200 for unauthenticated {route}"
            assert resp.getheader("Cache-Control") == "public, max-age=86400"
            assert expected_ctype in (resp.getheader("Content-Type") or "")
            assert data == (assets_dir / file_name).read_bytes()
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_webui_branding_invariants_forms_and_offline_safety() -> None:
    webui_src = (_REPO_ROOT / "iphone_backup_worker" / "webui.py").read_text(encoding="utf-8")
    assert '_INDEX_HTML = r"""<!doctype html>' in webui_src

    html = webui.render_index_html()
    assert "<title>iOS Backup Vault</title>" in html
    assert '<link rel="icon" href="/favicon.svg" type="image/svg+xml">' in html
    assert '<link rel="icon" href="/favicon.ico" sizes="any">' in html
    assert '<link rel="apple-touch-icon" href="/apple-touch-icon.png">' in html
    assert '<svg class="brand-icon"' in html
    assert "<h1>iOS Backup Vault</h1>" in html
    assert 'details id="api-snippets-details"' in html
    for removed in ("kir-pi", "kir-router", "rpi-set-iphone-backup", "Pikachu", "dhcp.nix"):
        assert removed not in html

    # Zero external CDN links in head/markup
    assert not re.search(r"<(?:script|link|img)\b[^>]+https?://", html, re.IGNORECASE)

    # Plain-HTTP copyText() fallback
    assert 'document.createElement("textarea")' in html
    assert 'document.execCommand("copy")' in html

    # Every form containing a password input has a hidden .sr-only autocomplete="username" input
    forms = re.findall(r"<form\b[^>]*>.*?</form>", html, re.DOTALL)
    pw_forms = [f for f in forms if 'type="password"' in f]
    assert len(pw_forms) == 6
    for form_html in pw_forms:
        assert 'autocomplete="username"' in form_html
        assert 'class="sr-only"' in form_html
    for expected_form_id in (
        "auth-form",
        "msg-unlock-form",
        "restore-form",
        "enc-form",
        "restic-form",
        "notif-form",
    ):
        form_match = re.search(rf'<form id="{expected_form_id}".*?</form>', html, re.DOTALL)
        assert form_match is not None, f"Missing password form #{expected_form_id}"
        assert 'autocomplete="username"' in form_match.group(0)

    # Light/Dark themes, FOUC-free theme init, header toggle, and auth-hidden nav invariants
    assert '[data-theme="light"]' in html
    assert '[data-theme="dark"]' in html
    assert '<script id="theme-init">' in html
    assert 'id="theme-toggle-btn"' in html
    assert re.search(r'<nav id="main-nav" class="tabs hidden"', html) is not None


def test_settings_persistence_permissions_and_cleanup_preservation(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    cfg.config_dir.mkdir(parents=True, exist_ok=True)
    cfg.config_dir.chmod(0o755)

    defaults = config.load_settings(cfg)
    assert defaults["scheduler"]["enabled"] is False
    assert defaults["notifications"]["enabled"] is False

    updated = config.merge_settings_update(
        defaults,
        {
            "scheduler": {"enabled": True, "timezone": "UTC"},
            "notifications": {
                "enabled": True,
                "provider": "discord",
                "discord_webhook_url": "https://discord.com/api/webhooks/12345/secret-token",
            },
        },
    )
    config.save_settings(cfg, updated)

    assert stat.S_IMODE(cfg.settings_json_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(cfg.config_dir.stat().st_mode) == 0o755

    # Seed legacy pass file, restic.pass, and scheduler_state.json, then run cleanup
    config.write_secret_file(cfg.restic_password_file, "keep-restic")
    config.write_secret_file(cfg.device_pass_path("willy-iphone"), "legacy-ios-pass")
    cfg.scheduler_state_json_path.write_text('{"devices":{}}\n', encoding="utf-8")

    summary = config.cleanup_legacy_plaintext(cfg)
    assert summary["pass_files_removed"] == 1
    assert not cfg.device_pass_path("willy-iphone").exists()
    assert cfg.restic_password_file.is_file()
    assert cfg.settings_json_path.is_file()
    assert cfg.scheduler_state_json_path.is_file()


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"scheduler": {"timezone": "Mars/Olympus_Mons"}},
        {"scheduler": {"timezone": ""}},
        {"scheduler": {"window_start": "25:00"}},
        {"scheduler": {"window_end": "9:00"}},
        {"notifications": {"discord_webhook_url": "file:///etc/passwd"}},
        {"notifications": {"ntfy_url": "ftp://example.com/topic"}},
        {"notifications": {"generic_webhook_url": "https:///missing-host"}},
    ],
)
def test_settings_api_rejects_invalid_inputs_with_400(
    tmp_path: Path, bad_payload: dict[str, object]
) -> None:
    cfg = _make_config(tmp_path)
    srv = server.create_server(cfg, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        for method in ("POST", "PUT"):
            st, err = _http_req(
                port,
                method,
                "/api/settings",
                token=cfg.worker_auth_token,
                body=json.dumps(bad_payload).encode("utf-8"),
            )
            assert st == 400
            assert err["error"] == "invalid_settings"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


@pytest.mark.parametrize(
    ("raw_battery", "min_pct", "req_chg", "error_str", "expected_ok", "expected_substr"),
    [
        (
            {"BatteryCurrentCapacity": 55, "BatteryIsCharging": True, "ExternalConnected": True},
            20,
            True,
            None,
            True,
            None,
        ),
        (
            {"BatteryCurrentCapacity": 100, "BatteryIsCharging": False, "ExternalConnected": True},
            20,
            True,
            None,
            True,
            None,
        ),
        (
            {
                "BatteryCurrentCapacity": 100,
                "BatteryIsCharging": False,
                "ExternalChargeCapable": True,
            },
            20,
            True,
            None,
            True,
            None,
        ),
        (
            {"BatteryCurrentCapacity": 15, "BatteryIsCharging": True, "ExternalConnected": True},
            20,
            False,
            None,
            False,
            "below minimum 20%",
        ),
        (
            {"BatteryCurrentCapacity": 85, "BatteryIsCharging": False, "ExternalConnected": False},
            20,
            True,
            None,
            False,
            "not connected to power",
        ),
        (
            None,
            20,
            False,
            "RemotePairing timeout",
            False,
            "RemotePairing timeout",
        ),
        (
            None,
            0,
            False,
            None,
            True,
            None,
        ),
    ],
)
def test_battery_parse_and_evaluate_guard(
    raw_battery: dict[str, object] | None,
    min_pct: int,
    req_chg: bool,
    error_str: str | None,
    expected_ok: bool,
    expected_substr: str | None,
) -> None:
    from iphone_backup_worker import battery

    status = (
        battery.parse_battery_status(raw_battery, source="remotepairing")
        if raw_battery is not None
        else None
    )
    ok, reason = battery.evaluate_battery_guard(
        status,
        min_battery_percent=min_pct,
        require_charging=req_chg,
        error=error_str,
    )
    assert ok is expected_ok
    if expected_substr is None:
        assert reason is None
    else:
        assert reason is not None and expected_substr in reason


def test_scheduler_disabled_by_default_window_cooldowns_single_flight_and_manual_bypass(
    tmp_path: Path,
) -> None:
    from datetime import datetime, timezone

    from iphone_backup_worker import battery, scheduler

    cfg = _make_config(tmp_path)
    clock = {"t": datetime(2026, 12, 30, 18, 0, tzinfo=timezone.utc).timestamp()}
    started_jobs: list[tuple[str, bool]] = []
    battery_calls: list[str] = []
    overdue_alerts: list[tuple[str, float]] = []

    class _FakeDispatcher:
        def notify_overdue(self, device: str, hours: float) -> bool:
            overdue_alerts.append((device, hours))
            return True

    class _FakeManager:
        def __init__(self) -> None:
            self.busy = False
            self.last_jobs: dict[str, dict[str, object]] = {}

        def reload_devices(self) -> None:
            pass

        def get_status(self) -> dict[str, object]:
            return {"busy": self.busy}

        def get_last_job_by_device(self) -> dict[str, dict[str, object]]:
            return self.last_jobs

        def start_backup(
            self,
            device_name: str,
            ip_hint: str | None = None,
            passcode_wait_timeout: int | None = None,
            usb_mode: bool = False,
        ) -> dict[str, str]:
            _ = (ip_hint, passcode_wait_timeout)
            started_jobs.append((device_name, usb_mode))
            return {"status": "accepted", "job_id": "sched-1", "device": device_name}

    def fake_battery_query(udid: str, ip: str | None = None) -> battery.BatteryStatus:
        _ = ip
        battery_calls.append(udid)
        if len(battery_calls) == 1:
            return battery.BatteryStatus(
                battery_percent=10,
                is_charging=False,
                external_connected=False,
                source="remotepairing",
                raw={},
            )
        return battery.BatteryStatus(
            battery_percent=80,
            is_charging=True,
            external_connected=True,
            source="remotepairing",
            raw={},
        )

    mgr = _FakeManager()
    sched = scheduler.BackupScheduler(
        cfg,
        mgr,
        dispatcher=_FakeDispatcher(),  # type: ignore[arg-type]
        battery_query=fake_battery_query,
        now_fn=lambda: clock["t"],
    )

    # 1. Disabled by default: never polls battery or dispatches jobs
    sched.tick_once()
    assert battery_calls == []
    assert started_jobs == []

    # 2. Enable scheduler in UTC window 09:00-22:30; outside window (03:00 UTC) skips
    config.save_settings(
        cfg,
        {
            "scheduler": {
                "enabled": True,
                "timezone": "UTC",
                "window_start": "09:00",
                "window_end": "22:30",
                "interval_hours": 24,
                "battery_guard_enabled": True,
                "min_battery_percent": 50,
                "require_charging": True,
            },
            "notifications": {
                "enabled": True,
                "provider": "generic",
                "generic_webhook_url": "https://hooks.example.com/hook",
                "overdue_days": 2,
                "events": {"overdue": True},
            },
        },
    )
    clock["t"] = datetime(2026, 12, 31, 3, 0, tzinfo=timezone.utc).timestamp()
    sched.tick_once()
    assert battery_calls == []
    assert started_jobs == []

    # 3. Inside window (12:00 UTC): low battery skips and sets 15m cooldown
    clock["t"] = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc).timestamp()
    status = sched.tick_once()
    assert len(battery_calls) == 1
    assert started_jobs == []
    dev_st = status["devices"]["willy-iphone"]
    assert "below minimum 50%" in dev_st["last_skip_reason"]
    assert dev_st["next_retry_at"] == clock["t"] + scheduler.BATTERY_SKIP_COOLDOWN_SECONDS

    # 5m later: still in 15m cooldown, does not re-poll battery
    clock["t"] += 300
    sched.tick_once()
    assert len(battery_calls) == 1

    # After 15m cooldown while manager is busy: skips without polling battery
    clock["t"] += 700
    mgr.busy = True
    sched.tick_once()
    assert len(battery_calls) == 1

    # Manager idle + external lock held: skips without polling battery or dispatching
    mgr.busy = False
    with config.acquire_job_lock(cfg.job_lock_path):
        sched.tick_once()
    assert len(battery_calls) == 1
    assert started_jobs == []

    # Lock free + battery 80% charging -> dispatches scheduled backup
    sched.tick_once()
    assert len(battery_calls) == 2
    assert started_jobs == [("willy-iphone", False)]

    # 4. General failure 60m backoff, cleared on succeeded
    fail_res = runner.JobResult(
        job_id="j-fail",
        device="willy-iphone",
        status="failed",
        error_code="backup_failed",
        error_message="backup error",
        started_at="2026-12-31T12:17:00Z",
        finished_at="2026-12-31T12:18:00Z",
        duration_seconds=60,
        stage="backup",
        backup_bytes=None,
    )
    sched.on_job_finished(fail_res, job_type="backup")
    clock["t"] += 1800  # 30m < 60m backoff
    sched.tick_once()
    assert len(started_jobs) == 1

    ok_res = runner.JobResult(
        job_id="j-ok",
        device="willy-iphone",
        status="succeeded",
        error_code=None,
        error_message=None,
        started_at="2026-12-31T12:48:00Z",
        finished_at="2026-12-31T12:50:00Z",
        duration_seconds=120,
        stage="done",
        backup_bytes=5000,
    )
    sched.on_job_finished(ok_res, job_type="backup")
    # Interval check blocks immediate rerun once last_succeeded_at is recent
    mgr.last_jobs["willy-iphone"] = {"last_succeeded_at": "2026-12-31T12:50:00Z"}
    sched.tick_once()
    assert len(started_jobs) == 1

    # 5. Overdue 24h throttling (overdue_days=2 => 48h after last_succeeded_at)
    clock["t"] = datetime(2027, 1, 2, 13, 0, tzinfo=timezone.utc).timestamp()
    sched.tick_once()
    assert len(overdue_alerts) == 1
    clock["t"] += 3600  # 1h later < 24h throttle
    sched.tick_once()
    assert len(overdue_alerts) == 1
    clock["t"] += 24 * 3600
    sched.tick_once()
    assert len(overdue_alerts) == 2

    # 6. Manual POST /backup bypasses battery guard even when scheduler requires 99% battery
    config.save_settings(
        cfg,
        {
            "scheduler": {
                "enabled": True,
                "battery_guard_enabled": True,
                "min_battery_percent": 99,
                "require_charging": True,
            }
        },
    )
    manual_started = threading.Event()

    class _ManualRunner:
        def run_backup_job(self, device: config.DeviceConfig, job_id: str, **_kw: object) -> object:
            manual_started.set()
            return runner.JobResult(
                job_id=job_id,
                device=device.name,
                status="succeeded",
                error_code=None,
                error_message=None,
                started_at="2027-01-03T13:00:00Z",
                finished_at="2027-01-03T13:00:01Z",
                duration_seconds=1,
                stage="done",
                backup_bytes=42,
            )

    manual_mgr = server.JobManager(cfg, runner=_ManualRunner())  # type: ignore[arg-type]
    srv = server.create_server(cfg, host="127.0.0.1", port=0, manager=manual_mgr)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        st, body = _http_req(
            port,
            "POST",
            "/backup",
            token=cfg.worker_auth_token,
            body=b'{"device":"willy-iphone"}',
        )
        assert st == 202
        assert body["status"] == "accepted"
        assert manual_started.wait(timeout=2.0)
        manual_mgr.shutdown(wait_timeout=2.0)
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_settings_secret_masking_partial_update_and_clear(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    srv = server.create_server(cfg, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        st_unauth, _ = _http_req(port, "GET", "/api/settings")
        assert st_unauth == 401

        secrets_payload = {
            "notifications": {
                "enabled": True,
                "provider": "discord",
                "discord_webhook_url": "https://discord.com/api/webhooks/111/secret-discord",
                "telegram_bot_token": "999999:secret-telegram-token",
                "telegram_chat_id": "-100123456",
                "ntfy_url": "https://ntfy.sh/secret-topic-name",
                "ntfy_token": "tk_secret_ntfy_token",
                "generic_webhook_url": "https://hooks.example.com/secret-endpoint",
                "generic_webhook_secret": "hmac-super-secret",
            }
        }
        st, saved_resp = _http_req(
            port,
            "POST",
            "/api/settings",
            token=cfg.worker_auth_token,
            body=json.dumps(secrets_payload).encode("utf-8"),
        )
        assert st == 200
        raw_saved_resp = json.dumps(saved_resp)
        for secret_val in (
            "secret-discord",
            "secret-telegram-token",
            "secret-topic-name",
            "tk_secret_ntfy_token",
            "secret-endpoint",
            "hmac-super-secret",
        ):
            assert secret_val not in raw_saved_resp

        st, get_resp = _http_req(port, "GET", "/api/settings", token=cfg.worker_auth_token)
        assert st == 200
        notif_get = get_resp["settings"]["notifications"]  # type: ignore[index]
        for field in config.SECRET_FIELDS:
            assert notif_get[f"has_{field}"] is True
            assert "••••" in notif_get[field]

        # Partial update omitting secrets or sending blank preserves all saved secrets
        st, _ = _http_req(
            port,
            "PUT",
            "/api/settings",
            token=cfg.worker_auth_token,
            body=json.dumps(
                {
                    "notifications": {
                        "overdue_days": 10,
                        "discord_webhook_url": "",
                        "telegram_bot_token": notif_get["telegram_bot_token"],
                    }
                }
            ).encode("utf-8"),
        )
        assert st == 200
        disk_settings = config.load_settings(cfg)
        assert disk_settings["notifications"]["overdue_days"] == 10
        assert (
            disk_settings["notifications"]["discord_webhook_url"]
            == "https://discord.com/api/webhooks/111/secret-discord"
        )
        assert (
            disk_settings["notifications"]["telegram_bot_token"] == "999999:secret-telegram-token"
        )

        # Explicit clear_discord_webhook_url clears only that field
        st, clr_resp = _http_req(
            port,
            "POST",
            "/api/settings",
            token=cfg.worker_auth_token,
            body=json.dumps({"notifications": {"clear_discord_webhook_url": True}}).encode("utf-8"),
        )
        assert st == 200
        assert clr_resp["settings"]["notifications"]["has_discord_webhook_url"] is False  # type: ignore[index]
        assert clr_resp["settings"]["notifications"]["has_telegram_bot_token"] is True  # type: ignore[index]
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_notification_dispatcher_providers_events_and_secret_scrubbing(tmp_path: Path) -> None:
    import hashlib
    import hmac as hmac_mod

    from iphone_backup_worker import notifications

    cfg = _make_config(tmp_path)
    clock = {"t": 1_700_000_000.0}
    sent_posts: list[tuple[str, bytes, dict[str, str]]] = []

    def fake_post(
        url: str, body: bytes, headers: dict[str, str], _timeout: float
    ) -> tuple[int, str]:
        sent_posts.append((url, body, headers))
        return (200, "ok")

    disp = notifications.NotificationDispatcher(cfg, http_post=fake_post, now_fn=lambda: clock["t"])

    def _job(
        status: str = "succeeded",
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> runner.JobResult:
        return runner.JobResult(
            job_id="j1",
            device="willy-iphone",
            status=status,
            error_code=error_code,
            error_message=error_message,
            started_at="2026-12-31T00:00:00Z",
            finished_at="2026-12-31T00:01:00Z",
            duration_seconds=60,
            stage="done" if status == "succeeded" else "backup",
            backup_bytes=2048 if status == "succeeded" else None,
        )

    # 1. Discord embed
    config.save_settings(
        cfg,
        {
            "notifications": {
                "enabled": True,
                "provider": "discord",
                "discord_webhook_url": "https://discord.com/api/webhooks/1/tok-abc",
            }
        },
    )
    assert disp.notify_job_result(_job("succeeded"), job_type="backup") is True
    url, body, headers = sent_posts[-1]
    assert url == "https://discord.com/api/webhooks/1/tok-abc"
    assert headers["Content-Type"] == "application/json"
    embed = json.loads(body.decode("utf-8"))["embeds"][0]
    assert "Backup Succeeded" in embed["title"]
    assert embed["color"] == 0x22C55E

    # Non-backup jobs (stage/export) and cancelled jobs never notify
    prev_count = len(sent_posts)
    assert disp.notify_job_result(_job("succeeded"), job_type="stage") is False
    assert disp.notify_job_result(_job("succeeded"), job_type="export") is False
    assert disp.notify_job_result(_job("cancelled", "cancelled"), job_type="backup") is False
    assert len(sent_posts) == prev_count

    # 2. Telegram + pairing_expired re-pair hint + 24h dedup + reset on success
    config.save_settings(
        cfg,
        {
            "notifications": {
                "enabled": True,
                "provider": "telegram",
                "telegram_bot_token": "12345:tg-secret",
                "telegram_chat_id": "-10042",
            }
        },
    )
    assert (
        disp.notify_job_result(
            _job("failed", "pairing_expired", "InvalidHostIDError"), job_type="backup"
        )
        is True
    )
    url, body, _ = sent_posts[-1]
    assert url == "https://api.telegram.org/bot12345:tg-secret/sendMessage"
    tg_payload = json.loads(body.decode("utf-8"))
    assert tg_payload["chat_id"] == "-10042"
    assert "ios-backup-vault pair --name willy-iphone" in tg_payload["text"]

    # Duplicate failure within 24h is suppressed, then reset after a succeeded backup
    assert (
        disp.notify_job_result(
            _job("failed", "pairing_expired", "InvalidHostIDError"), job_type="backup"
        )
        is False
    )
    assert disp.notify_job_result(_job("succeeded"), job_type="backup") is True
    assert (
        disp.notify_job_result(
            _job("failed", "pairing_expired", "InvalidHostIDError"), job_type="backup"
        )
        is True
    )

    # 3. ntfy headers + Bearer token + overdue alert
    config.save_settings(
        cfg,
        {
            "notifications": {
                "enabled": True,
                "provider": "ntfy",
                "ntfy_url": "https://ntfy.sh/my-secret-topic",
                "ntfy_token": "ntfy-bearer-tok",
            }
        },
    )
    assert disp.notify_overdue("willy-iphone", hours=192.0) is True
    url, body, headers = sent_posts[-1]
    assert url == "https://ntfy.sh/my-secret-topic"
    assert headers["Authorization"] == "Bearer ntfy-bearer-tok"
    assert "Overdue" in headers["Title"]
    assert b"8.0 days" in body

    # 4. Generic JSON + HMAC X-Webhook-Signature
    config.save_settings(
        cfg,
        {
            "notifications": {
                "enabled": True,
                "provider": "generic",
                "generic_webhook_url": "https://hooks.example.com/vault",
                "generic_webhook_secret": "hmac-key-xyz",
            }
        },
    )
    assert disp.notify_job_result(_job("failed", "backup_failed", "disk full"), job_type="backup")
    url, body, headers = sent_posts[-1]
    assert url == "https://hooks.example.com/vault"
    expected_sig = hmac_mod.new(b"hmac-key-xyz", body, hashlib.sha256).hexdigest()
    assert headers["X-Webhook-Signature"] == f"sha256={expected_sig}"
    gen_json = json.loads(body.decode("utf-8"))
    assert gen_json["event"] == "failure"
    assert gen_json["error_code"] == "backup_failed"

    # 5. POST /api/notifications/test scrubs secret URLs/tokens from 422 error responses
    def failing_post(
        url: str, _body: bytes, headers: dict[str, str], _timeout: float
    ) -> tuple[int, str]:
        raise RuntimeError(
            f"POST {url} failed with {headers.get('Authorization', '')} bot987654:XYZ_SECRET"
        )

    fail_disp = notifications.NotificationDispatcher(cfg, http_post=failing_post)
    srv = server.create_server(cfg, host="127.0.0.1", port=0, dispatcher=fail_disp)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        st, err = _http_req(
            port,
            "POST",
            "/api/notifications/test",
            token=cfg.worker_auth_token,
            body=json.dumps(
                {
                    "notifications": {
                        "enabled": True,
                        "provider": "ntfy",
                        "ntfy_url": "https://ntfy.sh/super-secret-room-name",
                        "ntfy_token": "super-secret-ntfy-token",
                    }
                }
            ).encode("utf-8"),
        )
        assert st == 422
        assert err["error"] == "notification_failed"
        err_msg = str(err["message"])
        assert "super-secret-room-name" not in err_msg
        assert "super-secret-ntfy-token" not in err_msg
        assert "XYZ_SECRET" not in err_msg
        assert "[REDACTED]" in err_msg
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_notification_default_http_post_supports_url_userinfo(tmp_path: Path) -> None:
    import base64
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from iphone_backup_worker import notifications

    received: list[tuple[str, str | None, bytes]] = []

    class _CaptureHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            received.append((self.path, self.headers.get("Authorization"), body))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_args: object) -> None:
            return

    cap_srv = HTTPServer(("127.0.0.1", 0), _CaptureHandler)
    cap_port = cap_srv.server_address[1]
    cap_thread = threading.Thread(target=cap_srv.serve_forever, daemon=True)
    cap_thread.start()
    try:
        cfg = _make_config(tmp_path)
        config.save_settings(
            cfg,
            {
                "notifications": {
                    "enabled": True,
                    "provider": "ntfy",
                    "ntfy_url": f"http://alice:hunter2@127.0.0.1:{cap_port}/mytopic",
                }
            },
        )
        redacted = config.redact_settings(config.load_settings(cfg))
        assert "alice" not in redacted["notifications"]["ntfy_url"]
        assert "hunter2" not in redacted["notifications"]["ntfy_url"]

        disp = notifications.NotificationDispatcher(cfg)
        res = disp.send_test()
        assert res == {"status": "sent", "provider": "ntfy"}
        assert len(received) == 1
        req_path, auth_header, _ = received[0]
        assert req_path == "/mytopic"
        expected_auth = "Basic " + base64.b64encode(b"alice:hunter2").decode("ascii")
        assert auth_header == expected_auth
    finally:
        cap_srv.shutdown()
        cap_srv.server_close()
        cap_thread.join(timeout=2.0)


def test_webui_mobile_topbar_no_overlap_with_status_and_lock(tmp_path: Path) -> None:
    """Regression: 390x844 mobile topbar brand and action pills must never overlap."""
    chrome = shutil.which("google-chrome")
    if chrome is None:
        pytest.skip("google-chrome not installed")

    import html as html_mod

    fetch_stub = r"""<script>
window.fetch = async (url) => {
  const path = String(url).split("?")[0];
  let data = {};
  if (path === "/health") {
    data = { status: "ok" };
  } else if (path === "/api/auth-info") {
    data = { auth_required: false };
  } else if (path === "/status") {
    data = {
      state: "busy",
      busy: true,
      configured_devices: ["willy-iphone"],
      current_job: {
        job_id: "job-1",
        device: "willy-iphone",
        status: "running",
        stage: "backup",
        started_at: "2026-12-31T00:00:00Z",
        duration_seconds: 60,
        progress_percent: 50,
        progress_detail: "Transferring",
      },
      last_job: null,
    };
  } else if (path === "/api/devices") {
    data = { restic_password_configured: true, devices: [] };
  } else if (path === "/api/history") {
    data = { jobs: [] };
  } else if (path === "/api/settings") {
    data = {
      settings: { scheduler: {}, notifications: {} },
      scheduler_status: { enabled: false, devices: {} },
    };
  }
  return new Response(JSON.stringify(data), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
};
</script>"""

    probe_script = r"""<script>
window.addEventListener("load", () => {
  setTimeout(() => {
    const rect = (sel) => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const cs = getComputedStyle(el);
      if (cs.display === "none" || cs.visibility === "hidden" || el.classList.contains("hidden")) {
        return null;
      }
      const b = el.getBoundingClientRect();
      return { left: b.left, right: b.right, top: b.top, bottom: b.bottom };
    };
    const overlaps = (a, b) => (
      a && b && !(
        a.right <= b.left + 1 ||
        b.right <= a.left + 1 ||
        a.bottom <= b.top + 1 ||
        b.bottom <= a.top + 1
      )
    );
    const check = () => {
      const brand = rect(".brand-lockup");
      const items = ["#health-pill", "#theme-toggle-btn", "#lock-btn"];
      const hits = [];
      for (const sel of items) {
        const box = rect(sel);
        if (overlaps(brand, box)) hits.push([sel, brand, box]);
      }
      return {
        overflowX: document.documentElement.scrollWidth > window.innerWidth,
        hits,
        version: (document.getElementById("app-version-badge") || {}).textContent || "",
      };
    };
    const res1 = check();
    document.getElementById("lock-btn").classList.remove("hidden");
    const res2 = check();
    const out = document.createElement("pre");
    out.id = "mobile-topbar-probe";
    out.textContent = JSON.stringify({ res1, res2 });
    document.body.appendChild(out);
  }, 500);
});
</script>"""

    # Note: use file:// URL (not http://127.0.0.1) so Chrome runs deterministically in CI/sandboxes.
    page_html = (
        webui.render_index_html()
        .replace("</head>", fetch_stub + "</head>", 1)
        .replace("</body>", probe_script + "</body>", 1)
    )
    html_path = tmp_path / "mobile_topbar.html"
    html_path.write_text(page_html, encoding="utf-8")

    chrome_dir = tmp_path / "chrome_profile"
    chrome_dir.mkdir()
    proc = subprocess.run(
        [
            chrome,
            "--headless",
            "--no-sandbox",
            "--disable-gpu",
            f"--user-data-dir={chrome_dir}",
            "--window-size=390,844",
            "--virtual-time-budget=3500",
            "--dump-dom",
            html_path.as_uri(),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    match = re.search(r'<pre id="mobile-topbar-probe">(.*?)</pre>', proc.stdout, re.S)
    assert match is not None, f"Probe output not found in DOM (len={len(proc.stdout)})"
    data = json.loads(html_mod.unescape(match.group(1)))
    res1 = data["res1"]
    res2 = data["res2"]
    from iphone_backup_worker import __version__

    assert not res1["overflowX"]
    assert res1["version"] == f"v{__version__}"
    assert res1["hits"] == [], f"Mobile topbar overlap with status pill: {res1['hits']}"
    assert not res2["overflowX"]
    assert res2["hits"] == [], f"Mobile topbar overlap with status + lock: {res2['hits']}"


def test_smart_scheduler_wake_catchup_retry_loops_and_notifications(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    from iphone_backup_worker import battery, notifications, scheduler

    cfg = _make_config(tmp_path)
    wall = {"t": datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc).timestamp()}
    mono = {"t": 100.0}
    started_jobs: list[str] = []
    battery_calls: list[str] = []

    class _FakeManager:
        def __init__(self) -> None:
            self.busy = False
            self.last_jobs: dict[str, dict[str, object]] = {
                "willy-iphone": {"last_succeeded_at": "2026-12-30T11:00:00Z"}
            }

        def reload_devices(self) -> None:
            pass

        def get_status(self) -> dict[str, object]:
            return {"busy": self.busy}

        def get_last_job_by_device(self) -> dict[str, dict[str, object]]:
            return self.last_jobs

        def start_backup(
            self,
            device_name: str,
            ip_hint: str | None = None,
            passcode_wait_timeout: int | None = None,
            usb_mode: bool = False,
        ) -> dict[str, str]:
            _ = (ip_hint, passcode_wait_timeout, usb_mode)
            started_jobs.append(device_name)
            return {
                "status": "accepted",
                "job_id": f"sched-{len(started_jobs)}",
                "device": device_name,
            }

    mgr = _FakeManager()
    battery_mode = {"reachable": True}

    def fake_battery_query(udid: str, ip: str | None = None) -> battery.BatteryStatus:
        _ = ip
        battery_calls.append(udid)
        if not battery_mode["reachable"]:
            raise battery.BatteryProbeError("device unreachable")
        return battery.BatteryStatus(
            battery_percent=85,
            is_charging=True,
            external_connected=True,
            source="remotepairing",
            raw={},
        )

    config.save_settings(
        cfg,
        {
            "scheduler": {
                "enabled": True,
                "window_enabled": False,
                "window_start": "09:00",
                "window_end": "22:30",
                "timezone": "UTC",
                "interval_hours": 24,
                "passcode_retry_minutes": 12,
                "unreachable_retry_minutes": 8,
                "battery_guard_enabled": True,
                "min_battery_percent": 20,
                "require_charging": False,
            },
            "notifications": {
                "enabled": True,
                "provider": "generic",
                "generic_webhook_url": "https://hooks.example.com/hook",
                "events": {"success": True, "failure": True, "pairing_expired": True},
            },
        },
    )

    sched = scheduler.BackupScheduler(
        cfg,
        mgr,
        battery_query=fake_battery_query,
        now_fn=lambda: wall["t"],
        mono_fn=lambda: mono["t"],
        tick_interval_seconds=3600.0,
        startup_delay_seconds=0.0,
    )

    # 1. Recent backup -> not due yet
    sched.tick_once()
    assert started_jobs == []

    # 2. Simulate 2-day host S3 sleep (wall jumps +48h while mono advances +5s) at 03:00 UTC
    wall["t"] = datetime(2027, 1, 1, 3, 0, tzinfo=timezone.utc).timestamp()
    mono["t"] += 5.0
    st = sched.tick_once()
    assert st["last_wake_detected_at_iso"] == "2027-01-01T03:00:00Z"
    assert st["window_enabled"] is False
    # window_enabled=False catches up immediately even at 03:00 UTC
    assert started_jobs == ["willy-iphone"]

    # 3. passcode_timeout uses passcode_retry_minutes (12m) and increments consecutive_retries
    def _res(status: str, error_code: str | None = None) -> runner.JobResult:
        return runner.JobResult(
            job_id="j-smart",
            device="willy-iphone",
            status=status,
            error_code=error_code,
            error_message=error_code,
            started_at="2027-01-01T03:00:00Z",
            finished_at="2027-01-01T03:05:00Z",
            duration_seconds=300,
            stage="backup",
            backup_bytes=1024 if status == "succeeded" else None,
        )

    sched.on_job_finished(_res("failed", "passcode_timeout"), job_type="backup")
    dev_st = sched.get_status()["devices"]["willy-iphone"]
    assert dev_st["last_retry_reason"] == "passcode_timeout"
    assert dev_st["consecutive_retries"] == 1
    assert dev_st["failure_backoff_until"] is None
    assert dev_st["next_retry_at"] == wall["t"] + 12 * 60

    wall["t"] += 11 * 60
    mono["t"] += 11 * 60
    sched.tick_once()
    assert len(started_jobs) == 1
    wall["t"] += 60
    mono["t"] += 60
    sched.tick_once()
    assert len(started_jobs) == 2

    # 4. device_unreachable job failure uses unreachable_retry_minutes (8m)
    sched.on_job_finished(_res("failed", "device_unreachable"), job_type="backup")
    dev_st = sched.get_status()["devices"]["willy-iphone"]
    assert dev_st["last_retry_reason"] == "device_unreachable"
    assert dev_st["consecutive_retries"] == 2
    assert dev_st["next_retry_at"] == wall["t"] + 8 * 60

    # After 8m, unreachable battery probe also sets unreachable_retry_minutes (8m)
    wall["t"] += 8 * 60
    mono["t"] += 8 * 60
    battery_mode["reachable"] = False
    sched.tick_once()
    assert len(started_jobs) == 2
    dev_st = sched.get_status()["devices"]["willy-iphone"]
    assert dev_st["last_retry_reason"] == "device_unreachable"
    assert dev_st["next_retry_at"] == wall["t"] + 8 * 60
    battery_mode["reachable"] = True

    # 5. cancelled sets 15m cooldown
    sched.on_job_finished(_res("cancelled", "cancelled"), job_type="backup")
    dev_st = sched.get_status()["devices"]["willy-iphone"]
    assert dev_st["last_retry_reason"] == "cancelled"
    assert dev_st["next_retry_at"] == wall["t"] + scheduler.CANCELLED_COOLDOWN_SECONDS

    # 6. pairing_expired sets 24h backoff
    sched.on_job_finished(_res("failed", "pairing_expired"), job_type="backup")
    dev_st = sched.get_status()["devices"]["willy-iphone"]
    assert dev_st["last_retry_reason"] == "pairing_expired"
    assert dev_st["failure_backoff_until"] == wall["t"] + scheduler.PAIRING_EXPIRED_BACKOFF_SECONDS
    assert dev_st["next_retry_at"] is None

    # 7. succeeded clears retry counters & backoff and enforces 24h interval
    #    even if history.json evicts the succeeded entry
    sched.on_job_finished(_res("succeeded"), job_type="backup")
    dev_st = sched.get_status()["devices"]["willy-iphone"]
    assert dev_st["consecutive_retries"] == 0
    assert dev_st["last_retry_reason"] is None
    assert dev_st["failure_backoff_until"] is None
    assert dev_st["next_retry_at"] is None
    assert dev_st["last_succeeded_at_iso"] == "2027-01-01T03:05:00Z"
    mgr.last_jobs.clear()
    sched.tick_once()
    assert len(started_jobs) == 2

    # 8. Notifications suppressed for benign retries when scheduler enabled, sent when disabled
    sent: list[dict[str, object]] = []

    def fake_post(
        _url: str, body: bytes, _headers: dict[str, str], _timeout: float
    ) -> tuple[int, str]:
        sent.append(json.loads(body.decode("utf-8")))
        return (200, "ok")

    disp = notifications.NotificationDispatcher(cfg, http_post=fake_post, now_fn=lambda: wall["t"])
    assert disp.notify_job_result(_res("failed", "passcode_timeout"), job_type="backup") is False
    assert disp.notify_job_result(_res("failed", "device_unreachable"), job_type="backup") is False
    assert sent == []
    assert disp.notify_job_result(_res("failed", "backup_failed"), job_type="backup") is True
    assert disp.notify_job_result(_res("failed", "pairing_expired"), job_type="backup") is True
    assert len(sent) == 2

    # With scheduler disabled, passcode_timeout still notifies
    config.save_settings(
        cfg,
        config.merge_settings_update(config.load_settings(cfg), {"scheduler": {"enabled": False}}),
    )
    assert disp.notify_job_result(_res("failed", "passcode_timeout"), job_type="backup") is True
    assert len(sent) == 3

    # 9. Immediate startup tick and trigger_immediate_check wake background thread promptly
    tick_called = threading.Event()
    tick_count = {"n": 0}
    orig_tick = sched.tick_once

    def counting_tick() -> dict[str, object]:
        tick_count["n"] += 1
        if tick_count["n"] >= 1:
            tick_called.set()
        return orig_tick()

    sched.tick_once = counting_tick  # type: ignore[method-assign]
    sched.start()
    try:
        assert tick_called.wait(timeout=2.0), "Expected immediate startup tick"
        before = tick_count["n"]
        tick_called.clear()
        sched.trigger_immediate_check()
        assert tick_called.wait(timeout=2.0), "Expected trigger_immediate_check wake tick"
        assert tick_count["n"] > before
    finally:
        sched.stop(timeout=2.0)

    # 10. /api/settings GET/PUT round-trip for new scheduler fields + clamping
    srv = server.create_server(cfg, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        st_code, payload = _http_req(
            port,
            "PUT",
            "/api/settings",
            token=cfg.worker_auth_token,
            body=json.dumps(
                {
                    "scheduler": {
                        "enabled": True,
                        "window_enabled": False,
                        "passcode_retry_minutes": 1,  # clamped to 2
                        "unreachable_retry_minutes": 999,  # clamped to 180
                    }
                }
            ).encode("utf-8"),
        )
        assert st_code == 200
        saved_sched = payload["settings"]["scheduler"]
        assert saved_sched["window_enabled"] is False
        assert saved_sched["passcode_retry_minutes"] == 2
        assert saved_sched["unreachable_retry_minutes"] == 180
        assert payload["scheduler_status"]["window_enabled"] is False
        assert payload["scheduler_status"]["passcode_retry_minutes"] == 2
        assert payload["scheduler_status"]["unreachable_retry_minutes"] == 180

        st_get, get_payload = _http_req(port, "GET", "/api/settings", token=cfg.worker_auth_token)
        assert st_get == 200
        assert get_payload["settings"]["scheduler"]["window_enabled"] is False
        assert get_payload["settings"]["scheduler"]["passcode_retry_minutes"] == 2
        assert get_payload["settings"]["scheduler"]["unreachable_retry_minutes"] == 180
    finally:
        srv.scheduler.stop(timeout=2.0)
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_activity_api_unauthenticated_idle_busy_onboarding_and_external_lock(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path, bypass_local_auth=False)
    job_started = threading.Event()
    release_job = threading.Event()

    class _BlockingRunner:
        def run_backup_job(self, device: config.DeviceConfig, job_id: str, **_kw: object) -> object:
            job_started.set()
            release_job.wait(timeout=5.0)
            return runner.JobResult(
                job_id=job_id,
                device=device.name,
                status="succeeded",
                error_code=None,
                error_message=None,
                started_at="2027-01-02T00:00:00Z",
                finished_at="2027-01-02T00:00:05Z",
                duration_seconds=5,
                stage="done",
                backup_bytes=1234,
            )

    mgr = server.JobManager(cfg, runner=_BlockingRunner())  # type: ignore[arg-type]
    srv = server.create_server(cfg, host="127.0.0.1", port=0, manager=mgr)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    def _get_activity() -> tuple[int, str | None, dict[str, object]]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", "/api/activity")
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, resp.getheader("Cache-Control"), json.loads(raw)
        finally:
            conn.close()

    try:
        # 1. GET /status still requires auth while GET /api/activity is unauthenticated & no-store
        st_status_unauth, _ = _http_req(port, "GET", "/status", token=None)
        assert st_status_unauth == 401

        st_status, status_body = _http_req(port, "GET", "/status", token=cfg.worker_auth_token)
        assert st_status == 200
        assert "inhibit_active" not in status_body

        code, cc, act = _get_activity()
        assert code == 200
        assert cc == "no-store"
        assert act == {
            "active": False,
            "state": "idle",
            "activity": None,
            "stage": None,
            "started_at": None,
            "duration_seconds": None,
        }

        # 2. Active backup job reports busy without leaking device name or job_id
        st_bak, bak_body = _http_req(
            port,
            "POST",
            "/backup",
            token=cfg.worker_auth_token,
            body=json.dumps({"device": "willy-iphone"}).encode("utf-8"),
        )
        assert st_bak == 202
        assert job_started.wait(timeout=3.0)

        code, cc, act = _get_activity()
        assert code == 200
        assert cc == "no-store"
        assert act["active"] is True
        assert act["state"] == "busy"
        assert act["activity"] == "backup"
        assert isinstance(act["stage"], str)
        assert isinstance(act["started_at"], str)
        assert isinstance(act["duration_seconds"], int) and act["duration_seconds"] >= 0
        raw_act = json.dumps(act)
        assert "willy-iphone" not in raw_act
        assert str(bak_body["job_id"]) not in raw_act

        release_job.set()
        mgr.shutdown(wait_timeout=5.0)

        # 3. Onboarding action reports activity="onboarding" and stage=action_name
        onb_entered = threading.Event()
        onb_release = threading.Event()

        def _hold_onboarding() -> None:
            onb_entered.set()
            onb_release.wait(timeout=5.0)

        onb_thread = threading.Thread(
            target=mgr.run_onboarding_action,
            args=("pair", _hold_onboarding),
            daemon=True,
        )
        onb_thread.start()
        assert onb_entered.wait(timeout=3.0)
        code, _, act = _get_activity()
        assert code == 200
        assert act == {
            "active": True,
            "state": "busy",
            "activity": "onboarding",
            "stage": "pair",
            "started_at": None,
            "duration_seconds": None,
        }
        onb_release.set()
        onb_thread.join(timeout=3.0)

        # 4. External /config/.job.lock holder reports holder name without leaking device/job_id
        with config.acquire_job_lock(
            cfg.job_lock_path,
            metadata={"holder": "usb-backup", "device": "willy-iphone", "job_id": "secret-job"},
        ):
            code, _, act = _get_activity()
            assert code == 200
            assert act == {
                "active": True,
                "state": "busy",
                "activity": "usb-backup",
                "stage": None,
                "started_at": None,
                "duration_seconds": None,
            }
            assert "willy-iphone" not in json.dumps(act)
            assert "secret-job" not in json.dumps(act)

        code, _, act = _get_activity()
        assert code == 200
        assert act["active"] is False
        assert act["state"] == "idle"
    finally:
        release_job.set()
        srv.scheduler.stop(timeout=2.0)
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_webui_scheduler_simplified_ux_progressive_disclosure_and_mobile(tmp_path: Path) -> None:
    """Verify progressive disclosure, live preview text, and zero horizontal overflow on 390x844."""
    chrome = shutil.which("google-chrome")
    if chrome is None:
        pytest.skip("google-chrome not installed")

    import html as html_mod

    fetch_stub = r"""<script>
window.fetch = async (url) => {
  const path = String(url).split("?")[0];
  let data = {};
  if (path === "/health") {
    data = { status: "ok" };
  } else if (path === "/api/auth-info") {
    data = { auth_required: false };
  } else if (path === "/status") {
    data = {
      state: "idle",
      busy: false,
      configured_devices: ["my-iphone"],
      current_job: null,
      last_job: null,
    };
  } else if (path === "/api/devices") {
    data = {
      restic_password_configured: true,
      devices: [{ name: "my-iphone", udid: "u1", encryption_enabled: true }],
    };
  } else if (path === "/api/history") {
    data = { jobs: [] };
  } else if (path === "/api/settings") {
    data = {
      settings: {
        scheduler: {
          enabled: false,
          interval_hours: 24,
          window_enabled: true,
          window_start: "09:00",
          window_end: "22:30",
          timezone: "America/Los_Angeles",
          battery_guard_enabled: true,
          min_battery_percent: 20,
          require_charging: false,
          passcode_wait_timeout: 300,
          passcode_retry_minutes: 15,
          unreachable_retry_minutes: 10,
          per_device: {},
        },
        notifications: { enabled: false, provider: "none", events: {} },
      },
      scheduler_status: { enabled: false, window_enabled: true, interval_hours: 24, devices: {} },
    };
  }
  return new Response(JSON.stringify(data), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
};
</script>"""

    probe_script = r"""<script>
window.addEventListener("load", () => {
  setTimeout(() => {
    const isHidden = (id) => document.getElementById(id).classList.contains("hidden");
    const fire = (id) => document.getElementById(id).dispatchEvent(new Event("change"));
    document.getElementById("tab-btn-settings").click();

    const initial = {
      bodyHidden: isHidden("sched-config-body"),
      hintHidden: isHidden("sched-disabled-hint"),
      pill: document.getElementById("sched-state-pill").textContent,
    };

    document.getElementById("sched-enabled").checked = true;
    fire("sched-enabled");
    const enabledState = {
      bodyHidden: isHidden("sched-config-body"),
      hintHidden: isHidden("sched-disabled-hint"),
      windowHidden: isHidden("sched-window-fields"),
      preview: document.getElementById("sched-live-preview").textContent,
      overflowX: document.documentElement.scrollWidth > window.innerWidth,
    };

    document.getElementById("sched-when-anytime").checked = true;
    document.getElementById("sched-when-window").checked = false;
    fire("sched-when-anytime");
    const anytimeState = {
      windowHidden: isHidden("sched-window-fields"),
      preview: document.getElementById("sched-live-preview").textContent,
    };

    document.getElementById("sched-when-window").checked = true;
    document.getElementById("sched-when-anytime").checked = false;
    fire("sched-when-window");
    const windowState = {
      windowHidden: isHidden("sched-window-fields"),
    };

    document.getElementById("sched-freq-preset").value = "custom";
    fire("sched-freq-preset");
    const customHidden = isHidden("sched-custom-interval-wrap");

    document.getElementById("sched-battery-guard").checked = false;
    fire("sched-battery-guard");
    const batHidden = isHidden("sched-battery-fields");

    const out = document.createElement("pre");
    out.id = "sched-ux-probe";
    out.textContent = JSON.stringify({
      initial,
      enabledState,
      anytimeState,
      windowState,
      customHidden,
      batHidden,
    });
    document.body.appendChild(out);
  }, 500);
});
</script>"""

    page_html = (
        webui.render_index_html()
        .replace("</head>", fetch_stub + "</head>", 1)
        .replace("</body>", probe_script + "</body>", 1)
    )
    html_path = tmp_path / "sched_ux.html"
    html_path.write_text(page_html, encoding="utf-8")

    chrome_dir = tmp_path / "chrome_profile"
    chrome_dir.mkdir()
    proc = subprocess.run(
        [
            chrome,
            "--headless",
            "--no-sandbox",
            "--disable-gpu",
            f"--user-data-dir={chrome_dir}",
            "--window-size=390,844",
            "--virtual-time-budget=3500",
            "--dump-dom",
            html_path.as_uri(),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    match = re.search(r'<pre id="sched-ux-probe">(.*?)</pre>', proc.stdout, re.S)
    assert match is not None, f"Probe output not found in DOM (len={len(proc.stdout)})"
    data = json.loads(html_mod.unescape(match.group(1)))

    assert data["initial"] == {"bodyHidden": True, "hintHidden": False, "pill": "Off"}
    assert data["enabledState"]["bodyHidden"] is False
    assert data["enabledState"]["hintHidden"] is True
    assert data["enabledState"]["windowHidden"] is False
    assert "every day" in data["enabledState"]["preview"]
    assert not data["enabledState"]["overflowX"]
    assert data["anytimeState"]["windowHidden"] is True
    assert "anytime" in data["anytimeState"]["preview"]
    assert data["windowState"]["windowHidden"] is False
    assert data["customHidden"] is False
    assert data["batHidden"] is True


def test_scheduler_status_overdue_window_blocker_and_battery_flag(tmp_path: Path) -> None:
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    from iphone_backup_worker import scheduler

    cfg = _make_config(tmp_path)
    tz = ZoneInfo("America/Los_Angeles")
    # 2027-01-02 01:53 PST — outside 09:00-23:35 window
    now_dt = datetime(2027, 1, 2, 1, 53, tzinfo=tz)
    clock = {"t": now_dt.timestamp()}

    class _FakeManager:
        def get_status(self) -> dict[str, object]:
            return {"busy": False}

        def get_last_job_by_device(self) -> dict[str, dict[str, object]]:
            # Over 24h ago
            return {"willy-iphone": {"last_succeeded_at": "2026-12-31T20:48:00Z"}}

    config.save_settings(
        cfg,
        {
            "scheduler": {
                "enabled": True,
                "window_enabled": True,
                "window_start": "09:00",
                "window_end": "23:35",
                "timezone": "America/Los_Angeles",
                "interval_hours": 24,
                "battery_guard_enabled": False,
                "min_battery_percent": 20,
                "require_charging": False,
            }
        },
    )

    sched = scheduler.BackupScheduler(cfg, _FakeManager(), now_fn=lambda: clock["t"])
    dev_st = sched.get_status()["devices"]["willy-iphone"]
    assert dev_st["schedule_enabled"] is True
    assert dev_st["is_overdue"] is True
    assert dev_st["blocked_reason"] == "outside_window"
    assert dev_st["battery_check_enabled"] is False
    expected_today_9am = datetime(2027, 1, 2, 9, 0, tzinfo=tz).astimezone(timezone.utc)
    assert dev_st["next_trigger_at_iso"] == expected_today_9am.strftime("%Y-%m-%dT%H:%M:%SZ")

    # 2027-01-02 23:50 PST — after window close -> snaps to tomorrow 09:00 PST
    clock["t"] = datetime(2027, 1, 2, 23, 50, tzinfo=tz).timestamp()
    dev_st = sched.get_status()["devices"]["willy-iphone"]
    assert dev_st["blocked_reason"] == "outside_window"
    expected_tomorrow_9am = datetime(2027, 1, 3, 9, 0, tzinfo=tz).astimezone(timezone.utc)
    assert dev_st["next_trigger_at_iso"] == expected_tomorrow_9am.strftime("%Y-%m-%dT%H:%M:%SZ")

    # Enabling battery guard with min_battery_percent > 0 flips battery_check_enabled to True
    config.save_settings(
        cfg,
        config.merge_settings_update(
            config.load_settings(cfg),
            {"scheduler": {"battery_guard_enabled": True, "min_battery_percent": 20}},
        ),
    )
    sched.reload_settings()
    dev_st = sched.get_status()["devices"]["willy-iphone"]
    assert dev_st["battery_check_enabled"] is True


def test_webui_overdue_blocker_hidden_battery_and_dashboard_schedule(tmp_path: Path) -> None:
    """Verify Overdue pill, blocker text, hidden Last battery, version badge & dashboard strip."""
    chrome = shutil.which("google-chrome")
    if chrome is None:
        pytest.skip("google-chrome not installed")

    import html as html_mod

    from iphone_backup_worker import __version__

    fetch_stub = r"""<script>
window.fetch = async (url) => {
  const path = String(url).split("?")[0];
  let data = {};
  if (path === "/health") {
    data = { status: "ok" };
  } else if (path === "/api/auth-info") {
    data = { auth_required: false };
  } else if (path === "/status") {
    data = {
      state: "idle",
      busy: false,
      configured_devices: ["my-ipad"],
      current_job: null,
      last_job: null,
    };
  } else if (path === "/api/devices") {
    data = {
      restic_password_configured: true,
      devices: [
        {
          name: "my-ipad",
          udid: "u1",
          encryption_enabled: true,
          has_backup_password: true,
          has_latest_backup: true,
          has_restic_repo: true,
          latest_bytes: 1024,
          last_backup_at: "2026-12-31T20:48:00Z",
        },
      ],
    };
  } else if (path === "/api/history") {
    data = { jobs: [] };
  } else if (path === "/api/settings") {
    data = {
      settings: {
        scheduler: {
          enabled: true,
          interval_hours: 24,
          window_enabled: true,
          window_start: "09:00",
          window_end: "23:35",
          timezone: "America/Los_Angeles",
          battery_guard_enabled: false,
          min_battery_percent: 20,
          require_charging: false,
          passcode_wait_timeout: 300,
          passcode_retry_minutes: 15,
          unreachable_retry_minutes: 10,
          per_device: {},
        },
        notifications: { enabled: false, provider: "none", events: {} },
      },
      scheduler_status: {
        enabled: true,
        running: true,
        window_enabled: true,
        window_start: "09:00",
        window_end: "23:35",
        timezone: "America/Los_Angeles",
        interval_hours: 24,
        battery_guard_enabled: false,
        min_battery_percent: 20,
        require_charging: false,
        devices: {
          "my-ipad": {
            schedule_enabled: true,
            window_enabled: true,
            window_start: "09:00",
            window_end: "23:35",
            timezone: "America/Los_Angeles",
            interval_hours: 24,
            battery_check_enabled: false,
            in_active_window: false,
            is_overdue: true,
            blocked_reason: "outside_window",
            next_trigger_at_iso: "2027-01-02T17:00:00Z",
            last_battery_percent: null,
            last_is_charging: null,
          },
        },
      },
    };
  }
  return new Response(JSON.stringify(data), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
};
</script>"""

    probe_script = r"""<script>
window.addEventListener("load", () => {
  setTimeout(() => {
    const dashBar = document.getElementById("dash-sched-text").textContent;
    const dashCardText = document.getElementById("devices-list").textContent;
    const version = document.getElementById("app-version-badge").textContent;
    document.getElementById("tab-btn-settings").click();
    const schedListText = document.getElementById("sched-status-list").textContent;
    const out = document.createElement("pre");
    out.id = "overdue-probe";
    out.textContent = JSON.stringify({ version, dashBar, dashCardText, schedListText });
    document.body.appendChild(out);
  }, 600);
});
</script>"""

    page_html = (
        webui.render_index_html()
        .replace("</head>", fetch_stub + "</head>", 1)
        .replace("</body>", probe_script + "</body>", 1)
    )
    html_path = tmp_path / "overdue_ux.html"
    html_path.write_text(page_html, encoding="utf-8")

    chrome_dir = tmp_path / "chrome_profile"
    chrome_dir.mkdir()
    proc = subprocess.run(
        [
            chrome,
            "--headless",
            "--no-sandbox",
            "--disable-gpu",
            f"--user-data-dir={chrome_dir}",
            "--window-size=390,844",
            "--virtual-time-budget=3500",
            "--dump-dom",
            html_path.as_uri(),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    match = re.search(r'<pre id="overdue-probe">(.*?)</pre>', proc.stdout, re.S)
    assert match is not None, f"Probe output not found in DOM (len={len(proc.stdout)})"
    data = json.loads(html_mod.unescape(match.group(1)))

    assert data["version"] == f"v{__version__}"
    assert "Automatic backups:" in data["dashBar"]
    assert "1 overdue" in data["dashBar"]
    assert "Overdue" in data["dashCardText"]
    assert "Overdue" in data["schedListText"]
    assert "Waiting for active hours" in data["schedListText"]
    assert "Last battery" not in data["schedListText"]
