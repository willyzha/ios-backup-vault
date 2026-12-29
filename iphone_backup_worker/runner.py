"""Backup, iMessage HTML export, and restic archival runner."""

from __future__ import annotations

import errno
import fcntl
import logging
import os
import pty
import re
import selectors
import shutil
import signal
import subprocess
import termios
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from iphone_backup_worker.config import (
    ConfigError,
    DeviceConfig,
    WorkerConfig,
    clamp_passcode_wait_timeout,
    read_device_passcode,
    read_restic_password_file,
    validate_device_name,
)

logger = logging.getLogger(__name__)

_TRANSFER_INDICATORS = (
    "downloading",
    "uploading",
    "sending file",
    "receiving file",
    "backupfile",
    "snapshot",
    "backup completed",
    "finished",
    "progress",
    "%",
)

_PAIRING_EXPIRED_PATTERNS = (
    "invalidhostid",
    "invalid host id",
    "pairingerror",
    "pairing error",
    "passwordrequired",
    "passwordprotected",
    "pairrecord",
    "pair record",
    "not paired",
    "untrusted",
    "trust this computer",
    "no remote pairing",
    "no pairing record",
)

_EXPLICIT_PAIRING_EXPIRED_PATTERNS = tuple(
    pat for pat in _PAIRING_EXPIRED_PATTERNS if pat not in ("passwordrequired", "passwordprotected")
)

_UNREACHABLE_PATTERNS = (
    "device not found",
    "devicenotfound",
    "no such device",
    "no devices found",
    "connection refused",
    "connection timed out",
    "timed out",
    "unreachable",
    "could not connect",
    "failed to connect",
    "no route to host",
    "bonjour",
    "mdns",
    "muxerror",
)

_PASSCODE_PROMPT_RE = re.compile(
    r"(enter\b[^\n]*\b(?:password|passcode)|(?:password|passcode)\s*:)",
    re.IGNORECASE,
)


class BackupJobError(RuntimeError):
    """Structured error raised with a canonical worker error_code."""

    def __init__(self, error_code: str, message: str, stage: str = "backup") -> None:
        super().__init__(message)
        self.error_code = error_code
        self.error_message = message
        self.stage = stage


@dataclass(slots=True)
class JobResult:
    """Completed job metadata matching GET /status current_job / last_job schema."""

    job_id: str
    device: str
    status: str
    error_code: str | None
    error_message: str | None
    started_at: str
    finished_at: str | None
    duration_seconds: int
    stage: str
    backup_bytes: int | None
    export_messages_count: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "job_id": self.job_id,
            "device": self.device,
            "status": self.status,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_seconds": self.duration_seconds,
            "stage": self.stage,
            "backup_bytes": self.backup_bytes,
            "export_messages_count": self.export_messages_count,
        }


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_job_id(device_name: str, now: datetime | None = None) -> str:
    safe_name = validate_device_name(device_name)
    ts = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    return f"{ts}-{safe_name}"


def find_backup_udid_dir(latest_dir: Path, udid: str | None = None) -> Path:
    """Locate the directory containing Manifest.db inside latest_dir."""
    if udid:
        candidate = latest_dir / udid
        if (candidate / "Manifest.db").is_file():
            return candidate
    if (latest_dir / "Manifest.db").is_file():
        return latest_dir
    if latest_dir.is_dir():
        for child in sorted(latest_dir.iterdir()):
            if child.is_dir() and (child / "Manifest.db").is_file():
                return child
    raise BackupJobError(
        "export_failed",
        f"No valid iOS backup (Manifest.db) found in {latest_dir}",
        stage="export",
    )


def has_existing_backup(latest_dir: Path, udid: str) -> bool:
    """Return True if an incremental backup baseline already exists."""
    return (latest_dir / udid / "Manifest.db").is_file() or (latest_dir / "Manifest.db").is_file()


def compute_dir_size(root: Path) -> int:
    """Compute total size in bytes of all regular files under root."""
    if not root.exists():
        return 0
    total = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for fname in filenames:
            fpath = Path(dirpath) / fname
            try:
                if not fpath.is_symlink():
                    total += fpath.stat().st_size
            except OSError:
                continue
    return total


def chown_recursive(root: Path, uid: int, gid: int) -> None:
    """Recursively set ownership to uid:gid, tolerating PermissionError in non-root runs."""
    if not root.exists():
        return
    try:
        os.chown(root, uid, gid)
    except PermissionError:
        logger.debug("Skipping chown %s:%s on %s (non-root)", uid, gid, root)
        return
    except OSError as exc:
        logger.warning("Failed chown on %s: %s", root, exc)
        return

    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            target = Path(dirpath) / name
            try:
                os.chown(target, uid, gid, follow_symlinks=False)
            except PermissionError:
                return
            except OSError as exc:
                logger.warning("Failed chown on %s: %s", target, exc)


def classify_backup_failure(output: str, returncode: int) -> tuple[str, str]:
    """Classify pymobiledevice3 backup2 failure output into canonical error_code."""
    lower = output.lower()
    for pat in _PAIRING_EXPIRED_PATTERNS:
        if pat in lower:
            # Distinguish missing remote pairing / untrusted from generic error
            return (
                "pairing_expired",
                f"Device pairing record invalid, missing, or untrusted (rc={returncode})",
            )
    for pat in _UNREACHABLE_PATTERNS:
        if pat in lower:
            return (
                "device_unreachable",
                f"Device unreachable over network/USB before backup started (rc={returncode})",
            )
    snippet = output.strip().splitlines()[-1] if output.strip() else f"exit code {returncode}"
    return ("backup_failed", f"pymobiledevice3 backup2 failed: {snippet}")


def _terminate_process_group(proc: subprocess.Popen[bytes] | subprocess.Popen[str]) -> None:
    """Cleanly terminate a subprocess and its entire process group."""
    if proc.poll() is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        try:
            proc.terminate()
        except OSError:
            return

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.1)

    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=2.0)
    except subprocess.SubprocessError:
        pass


class BackupRunner:
    """Executes backup, imessage-exporter, and restic stages for a device."""

    def __init__(
        self,
        config: WorkerConfig,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self._time_fn = time_fn

    def run_backup_job(
        self,
        device: DeviceConfig,
        job_id: str,
        cancel_event: threading.Event,
        passcode_wait_timeout: int | None = None,
        usb_mode: bool = False,
        stage_callback: Callable[[str], None] | None = None,
    ) -> JobResult:
        """Run full pipeline: backup2 -> imessage-exporter atomic swap -> restic."""
        started_at = utc_now_iso()
        start_mono = self._time_fn()
        hard_deadline = start_mono + max(1, self.config.job_hard_timeout)
        wait_timeout = (
            clamp_passcode_wait_timeout(passcode_wait_timeout)
            if passcode_wait_timeout is not None
            else self.config.passcode_wait_timeout
        )

        current_stage = "tunnel" if not usb_mode else "backup"
        device_root = self.config.device_backup_root(device.name)
        latest_dir = device_root / "latest"

        def set_stage(stage: str) -> None:
            nonlocal current_stage
            current_stage = stage
            if stage_callback:
                stage_callback(stage)

        try:
            set_stage(current_stage)
            try:
                password = read_device_passcode(self.config, device.name)
                restic_pass_file = read_restic_password_file(self.config)
            except ConfigError as exc:
                raise BackupJobError("config_error", str(exc), stage=current_stage) from exc

            latest_dir.mkdir(parents=True, exist_ok=True)
            self._run_backup_stage(
                device=device,
                latest_dir=latest_dir,
                usb_mode=usb_mode,
                passcode_wait_timeout=wait_timeout,
                hard_deadline=hard_deadline,
                cancel_event=cancel_event,
                on_transfer_start=lambda: set_stage("backup"),
            )

            set_stage("export")
            backup_udid_dir = find_backup_udid_dir(latest_dir, udid=device.udid)
            archive_dir = self._run_export_stage(
                device_root=device_root,
                backup_udid_dir=backup_udid_dir,
                password=password,
                job_id=job_id,
                hard_deadline=hard_deadline,
                cancel_event=cancel_event,
            )

            set_stage("restic")
            self._run_restic_stage(
                device_root=device_root,
                restic_pass_file=restic_pass_file,
                targets=[latest_dir, archive_dir],
                hard_deadline=hard_deadline,
                cancel_event=cancel_event,
            )

            set_stage("cleanup")
            chown_recursive(device_root, self.config.puid, self.config.pgid)
            backup_bytes = compute_dir_size(latest_dir)
            set_stage("done")
            return JobResult(
                job_id=job_id,
                device=device.name,
                status="succeeded",
                error_code=None,
                error_message=None,
                started_at=started_at,
                finished_at=utc_now_iso(),
                duration_seconds=max(0, int(self._time_fn() - start_mono)),
                stage="done",
                backup_bytes=backup_bytes,
                export_messages_count=None,
            )
        except BackupJobError as exc:
            status = "cancelled" if exc.error_code == "cancelled" else "failed"
            return JobResult(
                job_id=job_id,
                device=device.name,
                status=status,
                error_code=exc.error_code,
                error_message=exc.error_message,
                started_at=started_at,
                finished_at=utc_now_iso(),
                duration_seconds=max(0, int(self._time_fn() - start_mono)),
                stage=exc.stage,
                backup_bytes=None,
                export_messages_count=None,
            )
        except Exception as exc:
            logger.exception("Unexpected error during backup job %s", job_id)
            return JobResult(
                job_id=job_id,
                device=device.name,
                status="failed",
                error_code="backup_failed",
                error_message=str(exc),
                started_at=started_at,
                finished_at=utc_now_iso(),
                duration_seconds=max(0, int(self._time_fn() - start_mono)),
                stage=current_stage,
                backup_bytes=None,
                export_messages_count=None,
            )

    def run_export_only(
        self,
        device_name: str,
        job_id: str,
        cancel_event: threading.Event,
        with_restic: bool = False,
        udid: str | None = None,
    ) -> JobResult:
        """Run imessage-exporter atomic swap (and optional restic) on existing latest backup."""
        safe_name = validate_device_name(device_name)
        started_at = utc_now_iso()
        start_mono = self._time_fn()
        hard_deadline = start_mono + max(1, self.config.job_hard_timeout)
        device_root = self.config.device_backup_root(safe_name)
        latest_dir = device_root / "latest"

        try:
            try:
                password = read_device_passcode(self.config, safe_name)
                restic_pass_file = read_restic_password_file(self.config) if with_restic else None
            except ConfigError as exc:
                raise BackupJobError("config_error", str(exc), stage="export") from exc

            backup_udid_dir = find_backup_udid_dir(latest_dir, udid=udid)
            archive_dir = self._run_export_stage(
                device_root=device_root,
                backup_udid_dir=backup_udid_dir,
                password=password,
                job_id=job_id,
                hard_deadline=hard_deadline,
                cancel_event=cancel_event,
            )

            if with_restic and restic_pass_file is not None:
                targets = [p for p in (latest_dir, archive_dir) if p.exists()]
                self._run_restic_stage(
                    device_root=device_root,
                    restic_pass_file=restic_pass_file,
                    targets=targets,
                    hard_deadline=hard_deadline,
                    cancel_event=cancel_event,
                )

            chown_recursive(device_root, self.config.puid, self.config.pgid)
            return JobResult(
                job_id=job_id,
                device=safe_name,
                status="succeeded",
                error_code=None,
                error_message=None,
                started_at=started_at,
                finished_at=utc_now_iso(),
                duration_seconds=max(0, int(self._time_fn() - start_mono)),
                stage="done",
                backup_bytes=compute_dir_size(latest_dir),
                export_messages_count=None,
            )
        except BackupJobError as exc:
            status = "cancelled" if exc.error_code == "cancelled" else "failed"
            return JobResult(
                job_id=job_id,
                device=safe_name,
                status=status,
                error_code=exc.error_code,
                error_message=exc.error_message,
                started_at=started_at,
                finished_at=utc_now_iso(),
                duration_seconds=max(0, int(self._time_fn() - start_mono)),
                stage=exc.stage,
                backup_bytes=None,
                export_messages_count=None,
            )

    def _run_backup_stage(
        self,
        device: DeviceConfig,
        latest_dir: Path,
        usb_mode: bool,
        passcode_wait_timeout: int,
        hard_deadline: float,
        cancel_event: threading.Event,
        on_transfer_start: Callable[[], None],
    ) -> None:
        stage = "backup" if usb_mode else "tunnel"
        cmd = ["pymobiledevice3", "backup2", "backup"]
        if not has_existing_backup(latest_dir, device.udid):
            cmd.append("--full")
        if not usb_mode:
            cmd.append("--remotepairing")
        cmd.extend(["--udid", device.udid, str(latest_dir)])

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                bufsize=0,
            )
        except FileNotFoundError as exc:
            raise BackupJobError(
                "backup_failed", f"Executable not found: {exc}", stage=stage
            ) from exc

        output_chunks: list[str] = []
        transfer_started = False
        passcode_deadline = self._time_fn() + passcode_wait_timeout
        initial_dir_snapshot = self._snapshot_dir_state(latest_dir)

        sel = selectors.DefaultSelector()
        if proc.stdout is not None:
            os.set_blocking(proc.stdout.fileno(), False)
            sel.register(proc.stdout, selectors.EVENT_READ)

        try:
            while True:
                if cancel_event.is_set():
                    raise BackupJobError("cancelled", "Job cancelled by user", stage=stage)

                now = self._time_fn()
                if now >= hard_deadline:
                    raise BackupJobError(
                        "hard_timeout",
                        f"Job exceeded hard timeout ({self.config.job_hard_timeout}s)",
                        stage=stage,
                    )

                events = sel.select(timeout=0.25)
                for key, _ in events:
                    try:
                        chunk = key.fileobj.read(4096)  # type: ignore[union-attr]
                    except BlockingIOError:
                        chunk = b""
                    if chunk:
                        text = chunk.decode("utf-8", errors="replace")
                        output_chunks.append(text)
                        if not transfer_started and self._looks_like_transfer(text):
                            transfer_started = True
                            stage = "backup"
                            on_transfer_start()

                if not transfer_started:
                    if self._snapshot_dir_state(latest_dir) != initial_dir_snapshot:
                        transfer_started = True
                        stage = "backup"
                        on_transfer_start()

                rc = proc.poll()
                if rc is not None:
                    # Drain any remaining output
                    if proc.stdout is not None:
                        try:
                            rem = proc.stdout.read()
                            if rem:
                                output_chunks.append(rem.decode("utf-8", errors="replace"))
                        except (OSError, BlockingIOError):
                            pass
                    if rc == 0:
                        return
                    full_output = "".join(output_chunks)
                    code, msg = classify_backup_failure(full_output, rc)
                    raise BackupJobError(code, msg, stage=stage)

                if not transfer_started and self._time_fn() >= passcode_deadline:
                    full_output = "".join(output_chunks)
                    lower = full_output.lower()
                    if any(pat in lower for pat in _UNREACHABLE_PATTERNS):
                        raise BackupJobError(
                            "device_unreachable",
                            "Device unreachable before backup started",
                            stage=stage,
                        )
                    if any(pat in lower for pat in _EXPLICIT_PAIRING_EXPIRED_PATTERNS):
                        # PasswordProtected means locked device waiting on passcode unless
                        # explicitly untrusted/invalid host id
                        raise BackupJobError(
                            "pairing_expired",
                            "Device pairing invalid or untrusted",
                            stage=stage,
                        )
                    raise BackupJobError(
                        "passcode_timeout",
                        f"Backup did not start within {passcode_wait_timeout}s passcode timeout",
                        stage=stage,
                    )
        finally:
            sel.close()
            _terminate_process_group(proc)
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass

    @staticmethod
    def _looks_like_transfer(text: str) -> bool:
        lower = text.lower()
        return any(ind in lower for ind in _TRANSFER_INDICATORS)

    @staticmethod
    def _snapshot_dir_state(root: Path) -> tuple[int, int]:
        if not root.exists():
            return (0, 0)
        count = 0
        max_mtime_ns = 0
        try:
            for dirpath, _dirnames, filenames in os.walk(root):
                for fname in filenames:
                    count += 1
                    try:
                        st = (Path(dirpath) / fname).stat()
                        if st.st_mtime_ns > max_mtime_ns:
                            max_mtime_ns = st.st_mtime_ns
                    except OSError:
                        pass
        except OSError:
            pass
        return (count, max_mtime_ns)

    def _run_export_stage(
        self,
        device_root: Path,
        backup_udid_dir: Path,
        password: str,
        job_id: str,
        hard_deadline: float,
        cancel_event: threading.Event,
    ) -> Path:
        staging_dir = device_root / f"imessage-archive.staging.{job_id}"
        archive_dir = device_root / "imessage-archive"
        old_dir = device_root / f"imessage-archive.old.{job_id}"

        shutil.rmtree(staging_dir, ignore_errors=True)
        staging_dir.mkdir(parents=True, exist_ok=True)

        cmd = [
            "imessage-exporter",
            "-a",
            "iOS",
            "-p",
            str(backup_udid_dir),
            "-o",
            str(staging_dir),
            "-f",
            "html",
            "-c",
            "full",
        ]

        try:
            self._run_imessage_exporter_pty(
                cmd=cmd,
                password=password,
                hard_deadline=hard_deadline,
                cancel_event=cancel_event,
            )

            if not staging_dir.is_dir() or not any(staging_dir.rglob("*.html")):
                raise BackupJobError(
                    "export_failed",
                    "imessage-exporter finished without producing any HTML output",
                    stage="export",
                )

            chown_recursive(staging_dir, self.config.puid, self.config.pgid)

            shutil.rmtree(old_dir, ignore_errors=True)
            swapped_old = False
            try:
                if archive_dir.exists() or archive_dir.is_symlink():
                    archive_dir.rename(old_dir)
                    swapped_old = True
                staging_dir.rename(archive_dir)
            except Exception as exc:
                if swapped_old and not archive_dir.exists() and old_dir.exists():
                    try:
                        old_dir.rename(archive_dir)
                    except OSError:
                        pass
                raise BackupJobError(
                    "export_failed",
                    f"Atomic archive swap failed: {exc}",
                    stage="export",
                ) from exc
            finally:
                shutil.rmtree(old_dir, ignore_errors=True)

            return archive_dir
        finally:
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

    def _run_imessage_exporter_pty(
        self,
        cmd: list[str],
        password: str,
        hard_deadline: float,
        cancel_event: threading.Event,
    ) -> None:
        master_fd, slave_fd = pty.openpty()

        def _setup_controlling_tty() -> None:
            os.setsid()
            fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)

        proc: subprocess.Popen[bytes] | None = None
        sel = selectors.DefaultSelector()
        try:
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=slave_fd,
                    stdout=slave_fd,
                    stderr=slave_fd,
                    preexec_fn=_setup_controlling_tty,
                    close_fds=True,
                )
            except FileNotFoundError as exc:
                raise BackupJobError(
                    "export_failed", f"imessage-exporter not found: {exc}", stage="export"
                ) from exc
            finally:
                os.close(slave_fd)

            os.set_blocking(master_fd, False)
            sel.register(master_fd, selectors.EVENT_READ)

            output_buf = ""
            password_sent = False

            while True:
                if cancel_event.is_set():
                    raise BackupJobError("cancelled", "Job cancelled by user", stage="export")
                if self._time_fn() >= hard_deadline:
                    raise BackupJobError(
                        "hard_timeout",
                        f"Job exceeded hard timeout ({self.config.job_hard_timeout}s)",
                        stage="export",
                    )

                for key, _ in sel.select(timeout=0.2):
                    try:
                        chunk = os.read(key.fd, 4096)
                    except OSError as exc:
                        if exc.errno in (errno.EIO, errno.EAGAIN, errno.EWOULDBLOCK):
                            chunk = b""
                        else:
                            raise
                    if chunk:
                        text = chunk.decode("utf-8", errors="replace")
                        output_buf += text
                        if not password_sent and _PASSCODE_PROMPT_RE.search(output_buf):
                            os.write(master_fd, (password + "\n").encode("utf-8"))
                            password_sent = True

                rc = proc.poll()
                if rc is not None:
                    # Drain any buffered PTY bytes
                    while True:
                        try:
                            rem = os.read(master_fd, 4096)
                        except OSError:
                            rem = b""
                        if not rem:
                            break
                        output_buf += rem.decode("utf-8", errors="replace")
                    if rc != 0:
                        tail = output_buf.strip().splitlines()[-1] if output_buf.strip() else ""
                        raise BackupJobError(
                            "export_failed",
                            f"imessage-exporter failed (rc={rc}): {tail}",
                            stage="export",
                        )
                    return
        finally:
            sel.close()
            if proc is not None:
                _terminate_process_group(proc)
            try:
                os.close(master_fd)
            except OSError:
                pass

    def _run_restic_stage(
        self,
        device_root: Path,
        restic_pass_file: Path,
        targets: list[Path],
        hard_deadline: float,
        cancel_event: threading.Event,
    ) -> None:
        repo_dir = device_root / "restic-repo"
        repo_dir.mkdir(parents=True, exist_ok=True)
        base = ["restic", "-r", str(repo_dir), "--password-file", str(restic_pass_file)]

        snap_rc, _snap_out = self._run_simple_command(
            [*base, "snapshots"],
            stage="restic",
            hard_deadline=hard_deadline,
            cancel_event=cancel_event,
            check=False,
        )
        if snap_rc != 0:
            self._run_simple_command(
                [*base, "init"],
                stage="restic",
                hard_deadline=hard_deadline,
                cancel_event=cancel_event,
                check=True,
                error_code="restic_failed",
            )

        if not targets:
            raise BackupJobError(
                "restic_failed", "No backup paths exist to archive with restic", stage="restic"
            )

        self._run_simple_command(
            [*base, "backup", *[str(p) for p in targets]],
            stage="restic",
            hard_deadline=hard_deadline,
            cancel_event=cancel_event,
            check=True,
            error_code="restic_failed",
        )

        self._run_simple_command(
            [
                *base,
                "forget",
                "--prune",
                "--keep-daily",
                str(self.config.restic_keep_daily),
                "--keep-weekly",
                str(self.config.restic_keep_weekly),
                "--keep-monthly",
                str(self.config.restic_keep_monthly),
                "--keep-yearly",
                str(self.config.restic_keep_yearly),
            ],
            stage="restic",
            hard_deadline=hard_deadline,
            cancel_event=cancel_event,
            check=True,
            error_code="restic_failed",
        )

    def _run_simple_command(
        self,
        cmd: list[str],
        stage: str,
        hard_deadline: float,
        cancel_event: threading.Event,
        check: bool = True,
        error_code: str = "restic_failed",
    ) -> tuple[int, str]:
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except FileNotFoundError as exc:
            raise BackupJobError(error_code, f"Executable not found: {exc}", stage=stage) from exc

        output_chunks: list[str] = []
        sel = selectors.DefaultSelector()
        if proc.stdout is not None:
            os.set_blocking(proc.stdout.fileno(), False)
            sel.register(proc.stdout, selectors.EVENT_READ)

        try:
            while True:
                if cancel_event.is_set():
                    raise BackupJobError("cancelled", "Job cancelled by user", stage=stage)
                if self._time_fn() >= hard_deadline:
                    raise BackupJobError(
                        "hard_timeout",
                        f"Job exceeded hard timeout ({self.config.job_hard_timeout}s)",
                        stage=stage,
                    )

                for key, _ in sel.select(timeout=0.25):
                    try:
                        chunk = key.fileobj.read(4096)  # type: ignore[union-attr]
                    except BlockingIOError:
                        chunk = b""
                    if chunk:
                        output_chunks.append(chunk.decode("utf-8", errors="replace"))

                rc = proc.poll()
                if rc is not None:
                    if proc.stdout is not None:
                        try:
                            rem = proc.stdout.read()
                            if rem:
                                output_chunks.append(rem.decode("utf-8", errors="replace"))
                        except (OSError, BlockingIOError):
                            pass
                    out = "".join(output_chunks)
                    if check and rc != 0:
                        tail = out.strip().splitlines()[-1] if out.strip() else f"rc={rc}"
                        raise BackupJobError(
                            error_code, f"{cmd[0]} failed (rc={rc}): {tail}", stage=stage
                        )
                    return rc, out
        finally:
            sel.close()
            _terminate_process_group(proc)
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
