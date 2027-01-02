"""HTTP API server and single-flight job manager for iphone-backup-worker."""

from __future__ import annotations

import hmac
import inspect
import ipaddress
import json
import logging
import os
import re
import shutil
import signal
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import parse_qs, unquote, urlparse

from iphone_backup_worker import messages, onboarding, restore
from iphone_backup_worker.config import (
    ConfigError,
    DeviceConfig,
    JobFileLock,
    WorkerConfig,
    clamp_passcode_wait_timeout,
    cleanup_legacy_plaintext,
    load_settings,
    merge_settings_update,
    redact_settings,
    save_settings,
    validate_device_name,
)
from iphone_backup_worker.notifications import (
    NotificationDispatcher,
    NotificationError,
    collect_secrets,
    sanitize_error_message,
)
from iphone_backup_worker.runner import BackupRunner, JobResult, make_job_id, utc_now_iso
from iphone_backup_worker.scheduler import BackupScheduler
from iphone_backup_worker.webui import render_index_html

_T = TypeVar("_T")

logger = logging.getLogger(__name__)

_MAX_BODY_BYTES = 65536
_MAX_HISTORY_ENTRIES = 20
_MAX_JOB_LOG_LINES = 80
_TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")

_ASSET_ROUTES: dict[str, tuple[str, str]] = {
    "/favicon.ico": ("favicon.ico", "image/x-icon"),
    "/favicon.svg": ("icon.svg", "image/svg+xml; charset=utf-8"),
    "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
    "/assets/icon.png": ("icon.png", "image/png"),
}


def _load_asset_bytes(filename: str) -> bytes | None:
    clean = Path(filename).name
    if not clean or clean != filename:
        return None
    pkg_root = Path(__file__).resolve().parent
    for candidate in (pkg_root / "assets" / clean, pkg_root.parent / "assets" / clean):
        if candidate.is_file():
            try:
                return candidate.read_bytes()
            except OSError as exc:
                logger.warning("Failed reading asset %s: %s", candidate, exc)
                return None
    return None


def _load_history(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed loading job history from %s: %s", path, exc)
        return []
    if not isinstance(data, list):
        logger.warning("Invalid job history format in %s (expected list)", path)
        return []
    return [dict(item) for item in data if isinstance(item, dict)][:_MAX_HISTORY_ENTRIES]


def _save_history(path: Path, entries: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp_path.write_text(
        json.dumps(entries[:_MAX_HISTORY_ENTRIES], indent=2) + "\n", encoding="utf-8"
    )
    os.replace(tmp_path, path)


def _is_private_or_loopback(ip_str: str) -> bool:
    """Return True if ip_str is a private LAN, loopback, or Tailscale CGNAT address."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return bool(
        addr.is_private
        or addr.is_loopback
        or (isinstance(addr, ipaddress.IPv4Address) and addr in _TAILSCALE_CGNAT)
    )


class InvalidRequestError(ValueError):
    """Raised on malformed POST /backup payloads."""


class UnknownDeviceError(KeyError):
    """Raised when POST /backup targets an unconfigured device."""


class JobConflictError(RuntimeError):
    """Raised when a backup or CLI job is already running."""

    def __init__(self, current_device: str | None, job_id: str | None) -> None:
        super().__init__("Job already running")
        self.current_device = current_device
        self.job_id = job_id


class JobManager:
    """Thread-safe, single-flight job coordinator backed by cross-process flock."""

    def __init__(
        self,
        config: WorkerConfig,
        runner: BackupRunner | None = None,
        on_job_finished: Callable[[JobResult, str], None] | None = None,
    ) -> None:
        self.config = config
        self.runner = runner or BackupRunner(config)
        self._on_job_finished = on_job_finished
        self._server_job_hook: Callable[[JobResult, str], None] | None = None

        self._lock = threading.Lock()
        self._current_job: JobResult | None = None
        self._current_job_type: str | None = None
        self._last_job: JobResult | None = None
        self._cancel_event: threading.Event | None = None
        self._worker_thread: threading.Thread | None = None
        self._active_file_lock: JobFileLock | None = None
        self._onboarding_active: str | None = None
        self._job_started_mono: float | None = None
        self._history: list[dict[str, Any]] = _load_history(config.history_json_path)
        self._job_logs: deque[dict[str, str]] = deque(maxlen=_MAX_JOB_LOG_LINES)
        self._job_log_id: str | None = None

    def set_server_job_hook(
        self,
        hook: Callable[[JobResult, str], None] | None,
    ) -> None:
        with self._lock:
            self._server_job_hook = hook

    def _invoke_job_finished(self, result: JobResult | None, job_type: str) -> None:
        if result is None:
            return
        with self._lock:
            callbacks = (self._on_job_finished, self._server_job_hook)
        for cb in callbacks:
            if cb is None:
                continue
            try:
                cb(result, job_type)
            except Exception:
                logger.exception(
                    "Unhandled error in job_finished callback for %s (%s)",
                    result.job_id,
                    job_type,
                )

    def current_device_name(self) -> str | None:
        with self._lock:
            return self._current_job.device if self._current_job is not None else None

    def get_history(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._history]

    def get_last_job_by_device(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            summary: dict[str, dict[str, Any]] = {}
            for entry in self._history:
                dev_name = entry.get("device")
                if not isinstance(dev_name, str) or not dev_name:
                    continue
                info = summary.setdefault(
                    dev_name,
                    {
                        "last_job_at": None,
                        "last_job_status": None,
                        "last_job_duration": None,
                        "last_succeeded_at": None,
                        "last_succeeded_bytes": None,
                    },
                )
                if info["last_job_at"] is None:
                    info["last_job_at"] = entry.get("finished_at") or entry.get("started_at")
                    info["last_job_status"] = entry.get("status")
                    info["last_job_duration"] = entry.get("duration_seconds")
                if info["last_succeeded_at"] is None and entry.get("status") == "succeeded":
                    info["last_succeeded_at"] = entry.get("finished_at") or entry.get("started_at")
                    raw_bytes = entry.get("backup_bytes")
                    if (
                        isinstance(raw_bytes, int)
                        and not isinstance(raw_bytes, bool)
                        and raw_bytes > 0
                    ):
                        info["last_succeeded_bytes"] = raw_bytes
            return summary

    def get_job_log(self) -> dict[str, Any]:
        with self._lock:
            return {"job_id": self._job_log_id, "lines": list(self._job_logs)}

    def _append_job_log(self, job_id: str, line: str, stage: str | None = None) -> None:
        cleaned = line.strip()
        if not cleaned:
            return
        with self._lock:
            if self._job_log_id != job_id:
                return
            eff_stage = stage
            if eff_stage is None:
                if self._current_job is not None and self._current_job.job_id == job_id:
                    eff_stage = self._current_job.stage
                else:
                    eff_stage = "done"
            self._job_logs.append(
                {
                    "ts": utc_now_iso(),
                    "stage": eff_stage,
                    "line": cleaned[:300],
                }
            )

    def reload_devices(self) -> None:
        with self._lock:
            onboarding.reload_devices_from_disk(self.config)

    def run_onboarding_action(self, action_name: str, fn: Callable[[], _T]) -> _T:
        with self._lock:
            if self._current_job is not None:
                raise JobConflictError(self._current_job.device, self._current_job.job_id)
            if self._onboarding_active is not None:
                raise JobConflictError(None, self._onboarding_active)

            file_lock = JobFileLock(self.config.job_lock_path)
            if not file_lock.acquire():
                holder = file_lock.read_metadata()
                raise JobConflictError(holder.get("device"), holder.get("job_id"))

            file_lock.write_metadata(
                {
                    "holder": action_name,
                    "pid": str(os.getpid()),
                }
            )
            self._onboarding_active = action_name
            self._active_file_lock = file_lock

        try:
            return fn()
        finally:
            try:
                file_lock.release()
            finally:
                with self._lock:
                    self._onboarding_active = None
                    self._active_file_lock = None

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            try:
                onboarding.reload_devices_from_disk(self.config)
            except ConfigError as exc:
                logger.warning("Failed reloading devices.json during status: %s", exc)
            current = self._current_job.to_dict() if self._current_job is not None else None
            if current is not None and self._job_started_mono is not None:
                current["duration_seconds"] = max(0, int(time.monotonic() - self._job_started_mono))
            last = (
                self._last_job.to_dict()
                if self._last_job is not None
                else (dict(self._history[0]) if self._history else None)
            )
            busy = self._current_job is not None or self._onboarding_active is not None
            devices = self.config.configured_device_names()
        return {
            "state": "running" if busy else "idle",
            "busy": busy,
            "current_job": current,
            "last_job": last,
            "configured_devices": devices,
        }

    def get_activity(self) -> dict[str, Any]:
        """Return non-sensitive activity status for external sleep inhibitors and monitors."""
        with self._lock:
            if self._current_job is not None:
                elapsed = (
                    max(0, int(time.monotonic() - self._job_started_mono))
                    if self._job_started_mono is not None
                    else self._current_job.duration_seconds
                )
                return {
                    "active": True,
                    "state": "busy",
                    "activity": self._current_job_type or "backup",
                    "stage": self._current_job.stage,
                    "started_at": self._current_job.started_at,
                    "duration_seconds": elapsed,
                }
            if self._onboarding_active is not None:
                return {
                    "active": True,
                    "state": "busy",
                    "activity": "onboarding",
                    "stage": self._onboarding_active,
                    "started_at": None,
                    "duration_seconds": None,
                }

        flock = JobFileLock(self.config.job_lock_path)
        if flock.acquire():
            flock.release()
            return {
                "active": False,
                "state": "idle",
                "activity": None,
                "stage": None,
                "started_at": None,
                "duration_seconds": None,
            }
        holder = str(flock.read_metadata().get("holder") or "external").strip() or "external"
        return {
            "active": True,
            "state": "busy",
            "activity": holder,
            "stage": None,
            "started_at": None,
            "duration_seconds": None,
        }

    def start_backup(
        self,
        device_name: str,
        ip_hint: str | None = None,
        passcode_wait_timeout: int | None = None,
        usb_mode: bool = False,
        export_only: bool = False,
        with_restic: bool = False,
    ) -> dict[str, str]:
        try:
            safe_name = validate_device_name(device_name)
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from exc

        if passcode_wait_timeout is not None:
            try:
                wait_timeout = clamp_passcode_wait_timeout(passcode_wait_timeout)
            except ValueError as exc:
                raise InvalidRequestError(str(exc)) from exc
        else:
            wait_timeout = self.config.passcode_wait_timeout

        with self._lock:
            onboarding.reload_devices_from_disk(self.config)
            device = self.config.devices.get(safe_name)
        if device is None:
            raise UnknownDeviceError(safe_name)

        if ip_hint is not None:
            stripped_ip = ip_hint.strip()
            device = DeviceConfig(
                name=device.name,
                udid=device.udid,
                ip=stripped_ip if stripped_ip else device.ip,
            )

        with self._lock:
            if self._current_job is not None:
                raise JobConflictError(self._current_job.device, self._current_job.job_id)
            if self._onboarding_active is not None:
                raise JobConflictError(None, self._onboarding_active)

            file_lock = JobFileLock(self.config.job_lock_path)
            if not file_lock.acquire():
                holder = file_lock.read_metadata()
                raise JobConflictError(holder.get("device"), holder.get("job_id"))

            job_id = make_job_id(device.name)
            file_lock.write_metadata(
                {
                    "holder": "server",
                    "device": device.name,
                    "job_id": job_id,
                    "pid": str(os.getpid()),
                }
            )

            initial_stage = "export" if export_only else ("backup" if usb_mode else "tunnel")
            initial_detail = (
                "Exporting iMessage HTML archive…"
                if export_only
                else (
                    "Waiting for device unlock / backup start…"
                    if usb_mode
                    else "Connecting to device over Wi-Fi…"
                )
            )
            cancel_event = threading.Event()
            self._cancel_event = cancel_event
            self._active_file_lock = file_lock
            self._job_started_mono = time.monotonic()
            self._job_logs.clear()
            self._job_log_id = job_id
            mode_label = (
                "iMessage HTML export"
                if export_only
                else ("USB backup" if usb_mode else "Wi-Fi backup")
            )
            self._job_logs.append(
                {
                    "ts": utc_now_iso(),
                    "stage": initial_stage,
                    "line": f"Queued {mode_label} for {device.name}",
                }
            )
            self._current_job_type = "export" if export_only else "backup"
            self._current_job = JobResult(
                job_id=job_id,
                device=device.name,
                status="running",
                error_code=None,
                error_message=None,
                started_at=utc_now_iso(),
                finished_at=None,
                duration_seconds=0,
                stage=initial_stage,
                backup_bytes=None,
                export_messages_count=None,
                progress_percent=None,
                progress_detail=initial_detail,
            )

            thread = threading.Thread(
                target=self._run_job_thread,
                args=(
                    device,
                    job_id,
                    cancel_event,
                    wait_timeout,
                    file_lock,
                    usb_mode,
                    export_only,
                    with_restic,
                ),
                name=f"backup-job-{job_id}",
                daemon=True,
            )
            self._worker_thread = thread
            thread.start()

        return {
            "status": "accepted",
            "job_id": job_id,
            "device": device.name,
        }

    def start_stage_snapshot(self, device_name: str, snapshot_id: str) -> dict[str, str]:
        try:
            safe_name = validate_device_name(device_name)
            clean_snap = restore.validate_snapshot_id(snapshot_id)
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from exc

        with self._lock:
            onboarding.reload_devices_from_disk(self.config)
            device = self.config.devices.get(safe_name)
        if device is None:
            raise UnknownDeviceError(safe_name)

        with self._lock:
            if self._current_job is not None:
                raise JobConflictError(self._current_job.device, self._current_job.job_id)
            if self._onboarding_active is not None:
                raise JobConflictError(None, self._onboarding_active)

            file_lock = JobFileLock(self.config.job_lock_path)
            if not file_lock.acquire():
                holder = file_lock.read_metadata()
                raise JobConflictError(holder.get("device"), holder.get("job_id"))

            job_id = make_job_id(device.name)
            file_lock.write_metadata(
                {
                    "holder": "stage-snapshot",
                    "device": device.name,
                    "job_id": job_id,
                    "pid": str(os.getpid()),
                }
            )
            cancel_event = threading.Event()
            self._cancel_event = cancel_event
            self._active_file_lock = file_lock
            self._job_started_mono = time.monotonic()
            self._job_logs.clear()
            self._job_log_id = job_id
            self._job_logs.append(
                {
                    "ts": utc_now_iso(),
                    "stage": "stage",
                    "line": (
                        f"Queued Finder/Apple Devices staging for {device.name} ({clean_snap[:8]})"
                    ),
                }
            )
            self._current_job_type = "stage"
            self._current_job = JobResult(
                job_id=job_id,
                device=device.name,
                status="running",
                error_code=None,
                error_message=None,
                started_at=utc_now_iso(),
                finished_at=None,
                duration_seconds=0,
                stage="stage",
                backup_bytes=None,
                export_messages_count=None,
                progress_percent=None,
                progress_detail=f"Staging snapshot {clean_snap[:8]}…",
            )
            thread = threading.Thread(
                target=self._run_custom_job_thread,
                args=(
                    device,
                    job_id,
                    file_lock,
                    False,
                    "stage",
                    lambda: restore.stage_snapshot_for_finder(
                        config=self.config,
                        device=device,
                        snapshot_id=clean_snap,
                        job_id=job_id,
                        cancel_event=cancel_event,
                        stage_callback=lambda st: self._update_stage(job_id, st),
                        progress_callback=lambda pct, detail: self._update_progress(
                            job_id, pct, detail
                        ),
                        log_callback=lambda line: self._append_job_log(job_id, line),
                    ),
                ),
                name=f"stage-job-{job_id}",
                daemon=True,
            )
            self._worker_thread = thread
            thread.start()

        return {"status": "accepted", "job_id": job_id, "device": device.name}

    def start_restore(
        self,
        device_name: str,
        snapshot_id: str,
        mode: str,
        password: str,
        safety_backup: bool = True,
    ) -> dict[str, str]:
        try:
            safe_name = validate_device_name(device_name)
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from exc
        if mode not in restore.RESTORE_MODES:
            raise InvalidRequestError(
                f"Invalid restore mode {mode!r}; expected one of {restore.RESTORE_MODES}"
            )
        if not isinstance(password, str) or not password.rstrip("\r\n"):
            raise InvalidRequestError("A non-empty iOS backup password is required.")
        clean_snap = (snapshot_id or "latest").strip() or "latest"
        if clean_snap != "latest":
            try:
                clean_snap = restore.validate_snapshot_id(clean_snap)
            except ValueError as exc:
                raise InvalidRequestError(str(exc)) from exc

        with self._lock:
            onboarding.reload_devices_from_disk(self.config)
            device = self.config.devices.get(safe_name)
        if device is None:
            raise UnknownDeviceError(safe_name)

        with self._lock:
            if self._current_job is not None:
                raise JobConflictError(self._current_job.device, self._current_job.job_id)
            if self._onboarding_active is not None:
                raise JobConflictError(None, self._onboarding_active)

            file_lock = JobFileLock(self.config.job_lock_path)
            if not file_lock.acquire():
                holder = file_lock.read_metadata()
                raise JobConflictError(holder.get("device"), holder.get("job_id"))

            job_id = make_job_id(device.name)
            file_lock.write_metadata(
                {
                    "holder": "restore",
                    "device": device.name,
                    "job_id": job_id,
                    "pid": str(os.getpid()),
                }
            )
            initial_stage = "safety_backup" if safety_backup else "prepare"
            initial_detail = (
                "Running pre-restore USB safety backup…"
                if safety_backup
                else f"Preparing {mode} USB restore…"
            )
            cancel_event = threading.Event()
            self._cancel_event = cancel_event
            self._active_file_lock = file_lock
            self._job_started_mono = time.monotonic()
            self._job_logs.clear()
            self._job_log_id = job_id
            self._job_logs.append(
                {
                    "ts": utc_now_iso(),
                    "stage": initial_stage,
                    "line": f"Queued {mode} USB restore for {device.name} from '{clean_snap}'",
                }
            )
            self._current_job_type = "restore"
            self._current_job = JobResult(
                job_id=job_id,
                device=device.name,
                status="running",
                error_code=None,
                error_message=None,
                started_at=utc_now_iso(),
                finished_at=None,
                duration_seconds=0,
                stage=initial_stage,
                backup_bytes=None,
                export_messages_count=None,
                progress_percent=None,
                progress_detail=initial_detail,
            )
            thread = threading.Thread(
                target=self._run_custom_job_thread,
                args=(
                    device,
                    job_id,
                    file_lock,
                    False,
                    "restore",
                    lambda: restore.run_usb_restore_job(
                        config=self.config,
                        device=device,
                        job_id=job_id,
                        snapshot_id=clean_snap,
                        mode=mode,
                        password=password,
                        safety_backup=safety_backup,
                        cancel_event=cancel_event,
                        stage_callback=lambda st: self._update_stage(job_id, st),
                        progress_callback=lambda pct, detail: self._update_progress(
                            job_id, pct, detail
                        ),
                        log_callback=lambda line: self._append_job_log(job_id, line),
                    ),
                ),
                name=f"restore-job-{job_id}",
                daemon=True,
            )
            self._worker_thread = thread
            thread.start()

        return {"status": "accepted", "job_id": job_id, "device": device.name}

    def _run_custom_job_thread(
        self,
        device: DeviceConfig,
        job_id: str,
        file_lock: JobFileLock,
        update_size_cache: bool,
        job_type: str,
        fn: Callable[[], JobResult],
    ) -> None:
        result: JobResult | None = None
        try:
            result = fn()
        except Exception as exc:
            logger.exception("Unhandled error in worker thread for %s", job_id)
            with self._lock:
                started_at = self._current_job.started_at if self._current_job else utc_now_iso()
            result = JobResult(
                job_id=job_id,
                device=device.name,
                status="failed",
                error_code="job_failed",
                error_message=str(exc),
                started_at=started_at,
                finished_at=utc_now_iso(),
                duration_seconds=0,
                stage="cleanup",
                backup_bytes=None,
                export_messages_count=None,
            )
        finally:
            if update_size_cache:
                try:
                    dev_latest = self.config.device_backup_root(device.name) / "latest"
                    if result is not None and result.backup_bytes is not None:
                        onboarding.set_device_size_cache(dev_latest, result.backup_bytes)
                    else:
                        onboarding.invalidate_device_size_cache(dev_latest)
                except Exception:
                    pass
            try:
                file_lock.release()
            finally:
                history_snapshot: list[dict[str, Any]] | None = None
                with self._lock:
                    if result is not None:
                        self._last_job = result
                        self._history = [result.to_dict(), *self._history][:_MAX_HISTORY_ENTRIES]
                        history_snapshot = [dict(item) for item in self._history]
                        if self._job_log_id == job_id:
                            summary = f"Job {result.status}"
                            if result.error_code:
                                summary += f" ({result.error_code})"
                            if result.error_message:
                                summary += f": {result.error_message}"
                            self._job_logs.append(
                                {
                                    "ts": utc_now_iso(),
                                    "stage": result.stage,
                                    "line": summary[:300],
                                }
                            )
                    self._current_job = None
                    self._current_job_type = None
                    self._cancel_event = None
                    self._active_file_lock = None
                    self._worker_thread = None
                    self._job_started_mono = None
                if history_snapshot is not None:
                    try:
                        _save_history(self.config.history_json_path, history_snapshot)
                    except OSError as exc:
                        logger.warning(
                            "Failed saving job history to %s: %s",
                            self.config.history_json_path,
                            exc,
                        )
                self._invoke_job_finished(result, job_type)

    def _update_stage(self, job_id: str, stage: str) -> None:
        stage_defaults = {
            "tunnel": "Connecting to device over Wi-Fi…",
            "backup": "Backing up device…",
            "export": "Exporting iMessage HTML archive…",
            "restic": "Creating restic snapshot…",
            "stage": "Staging Restic snapshot…",
            "safety_backup": "Running pre-restore USB safety backup…",
            "prepare": "Preparing restore data…",
            "restore": "Restoring over USB — do not unplug device…",
            "cleanup": "Finalizing backup and permissions…",
            "done": "Completed",
        }
        with self._lock:
            if (
                self._current_job is not None
                and self._current_job.job_id == job_id
                and self._current_job.stage != stage
            ):
                self._current_job = replace(
                    self._current_job,
                    stage=stage,
                    progress_percent=None,
                    progress_detail=stage_defaults.get(stage, stage),
                )

    def _update_progress(
        self,
        job_id: str,
        percent: float | None,
        detail: str | None,
    ) -> None:
        with self._lock:
            if self._current_job is not None and self._current_job.job_id == job_id:
                updates: dict[str, object] = {"progress_percent": percent}
                if detail is not None:
                    updates["progress_detail"] = detail
                self._current_job = replace(self._current_job, **updates)  # type: ignore[arg-type]

    @staticmethod
    def _accepts_kwarg(fn: Callable[..., Any], name: str) -> bool:
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return False
        return name in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )

    def _run_job_thread(
        self,
        device: DeviceConfig,
        job_id: str,
        cancel_event: threading.Event,
        wait_timeout: int,
        file_lock: JobFileLock,
        usb_mode: bool = False,
        export_only: bool = False,
        with_restic: bool = False,
    ) -> None:
        result: JobResult | None = None
        try:
            if export_only:
                exp_kwargs: dict[str, Any] = {
                    "device_name": device.name,
                    "job_id": job_id,
                    "cancel_event": cancel_event,
                    "with_restic": with_restic,
                    "udid": device.udid,
                }
                if self._accepts_kwarg(self.runner.run_export_only, "stage_callback"):
                    exp_kwargs["stage_callback"] = lambda stage: self._update_stage(job_id, stage)
                if self._accepts_kwarg(self.runner.run_export_only, "progress_callback"):
                    exp_kwargs["progress_callback"] = lambda pct, detail: self._update_progress(
                        job_id, pct, detail
                    )
                if self._accepts_kwarg(self.runner.run_export_only, "log_callback"):
                    exp_kwargs["log_callback"] = lambda line: self._append_job_log(job_id, line)
                result = self.runner.run_export_only(**exp_kwargs)
            else:
                bak_kwargs: dict[str, Any] = {
                    "device": device,
                    "job_id": job_id,
                    "cancel_event": cancel_event,
                    "passcode_wait_timeout": wait_timeout,
                    "usb_mode": usb_mode,
                    "stage_callback": lambda stage: self._update_stage(job_id, stage),
                }
                if self._accepts_kwarg(self.runner.run_backup_job, "progress_callback"):
                    bak_kwargs["progress_callback"] = lambda pct, detail: self._update_progress(
                        job_id, pct, detail
                    )
                if self._accepts_kwarg(self.runner.run_backup_job, "log_callback"):
                    bak_kwargs["log_callback"] = lambda line: self._append_job_log(job_id, line)
                result = self.runner.run_backup_job(**bak_kwargs)
        except Exception as exc:
            logger.exception("Unhandled error in backup thread for %s", job_id)
            with self._lock:
                started_at = self._current_job.started_at if self._current_job else utc_now_iso()
            result = JobResult(
                job_id=job_id,
                device=device.name,
                status="failed",
                error_code="backup_failed",
                error_message=str(exc),
                started_at=started_at,
                finished_at=utc_now_iso(),
                duration_seconds=0,
                stage="cleanup",
                backup_bytes=None,
                export_messages_count=None,
            )
        finally:
            try:
                dev_latest = self.config.device_backup_root(device.name) / "latest"
                if result is not None and result.backup_bytes is not None:
                    onboarding.set_device_size_cache(dev_latest, result.backup_bytes)
                else:
                    onboarding.invalidate_device_size_cache(dev_latest)
            except Exception:
                pass
            try:
                file_lock.release()
            finally:
                history_snapshot: list[dict[str, Any]] | None = None
                with self._lock:
                    if result is not None:
                        self._last_job = result
                        self._history = [result.to_dict(), *self._history][:_MAX_HISTORY_ENTRIES]
                        history_snapshot = [dict(item) for item in self._history]
                        if self._job_log_id == job_id:
                            summary = f"Job {result.status}"
                            if result.error_code:
                                summary += f" ({result.error_code})"
                            if result.error_message:
                                summary += f": {result.error_message}"
                            self._job_logs.append(
                                {
                                    "ts": utc_now_iso(),
                                    "stage": result.stage,
                                    "line": summary[:300],
                                }
                            )
                    self._current_job = None
                    self._current_job_type = None
                    self._cancel_event = None
                    self._active_file_lock = None
                    self._worker_thread = None
                    self._job_started_mono = None
                if history_snapshot is not None:
                    try:
                        _save_history(self.config.history_json_path, history_snapshot)
                    except OSError as exc:
                        logger.warning(
                            "Failed saving job history to %s: %s",
                            self.config.history_json_path,
                            exc,
                        )
                self._invoke_job_finished(result, "export" if export_only else "backup")

    def cancel_active_job(self) -> tuple[int, dict[str, Any]]:
        with self._lock:
            if self._current_job is None or self._cancel_event is None:
                return HTTPStatus.OK, {"status": "idle", "message": "no active job"}
            self._cancel_event.set()
            job_id = self._current_job.job_id
        return HTTPStatus.ACCEPTED, {"status": "cancelling", "job_id": job_id}

    def shutdown(self, wait_timeout: float = 10.0) -> None:
        thread: threading.Thread | None
        with self._lock:
            if self._cancel_event is not None:
                self._cancel_event.set()
            thread = self._worker_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=wait_timeout)


class WorkerHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer holding WorkerConfig, JobManager, and background services."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        config: WorkerConfig,
        manager: JobManager,
        message_sessions: messages.MessageSessionManager | None = None,
        dispatcher: NotificationDispatcher | None = None,
        scheduler: BackupScheduler | None = None,
    ) -> None:
        self.config = config
        self.manager = manager
        self.message_sessions = message_sessions or messages.MessageSessionManager()
        self.dispatcher = dispatcher or NotificationDispatcher(config)
        self.scheduler = scheduler or BackupScheduler(
            config,
            manager,
            dispatcher=self.dispatcher,
        )

        def _on_server_job_finished(result: JobResult, job_type: str) -> None:
            try:
                self.scheduler.on_job_finished(result, job_type=job_type)
            except Exception:
                logger.exception("Scheduler on_job_finished failed for %s", result.job_id)
            try:
                self.dispatcher.notify_job_result(result, job_type=job_type)
            except Exception:
                logger.exception("Dispatcher notify_job_result failed for %s", result.job_id)

        if hasattr(self.manager, "set_server_job_hook"):
            self.manager.set_server_job_hook(_on_server_job_finished)
        super().__init__(server_address, WorkerRequestHandler)


class WorkerRequestHandler(BaseHTTPRequestHandler):
    """HTTP/1.1 handler for /health, /status, /backup, and /cancel."""

    server: WorkerHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        logger.info("%s - %s", self.address_string(), format % args)

    def _send_cached_asset(self, filename: str, content_type: str) -> None:
        data = _load_asset_bytes(filename)
        if data is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
        except BrokenPipeError:
            pass

    def _send_html(self, status: int, html: str) -> None:
        body = html.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    @staticmethod
    def _safe_disposition_name(filename: str) -> str:
        base = Path(filename or "download").name
        return re.sub(r'[\r\n"\\]+', "_", base) or "download"

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        filename: str | None = None,
        download: bool = False,
    ) -> None:
        total = len(data)
        start = 0
        end = total - 1
        out_status = status
        range_header = self.headers.get("Range")
        if range_header and total > 0 and status == HTTPStatus.OK:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            if match:
                raw_start, raw_end = match.group(1), match.group(2)
                if raw_start and raw_end:
                    start = int(raw_start)
                    end = min(total - 1, int(raw_end))
                elif raw_start:
                    start = int(raw_start)
                    end = total - 1
                elif raw_end:
                    suffix = int(raw_end)
                    start = max(0, total - suffix)
                    end = total - 1
                if start >= total or start > end:
                    try:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{total}")
                        self.send_header("Content-Length", "0")
                        self.send_header("Connection", "close")
                        self.end_headers()
                    except BrokenPipeError:
                        pass
                    return
                out_status = HTTPStatus.PARTIAL_CONTENT

        slice_bytes = data[start : end + 1] if total > 0 else b""
        try:
            self.send_response(out_status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Accept-Ranges", "bytes")
            if out_status == HTTPStatus.PARTIAL_CONTENT:
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            if filename:
                disp = "attachment" if download else "inline"
                safe_name = self._safe_disposition_name(filename)
                self.send_header("Content-Disposition", f'{disp}; filename="{safe_name}"')
            self.send_header("Content-Length", str(len(slice_bytes)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(slice_bytes)
        except BrokenPipeError:
            pass

    def _send_file_download(self, file_path: Path, content_type: str, filename: str) -> None:
        size = file_path.stat().st_size
        safe_name = self._safe_disposition_name(filename)
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
            self.send_header("Content-Length", str(size))
            self.send_header("Connection", "close")
            self.end_headers()
            with file_path.open("rb") as fh:
                shutil.copyfileobj(fh, self.wfile, length=65536)
        except BrokenPipeError:
            pass

    def _extract_messages_session(self, qs: dict[str, list[str]]) -> str:
        header = self.headers.get("X-Messages-Session", "").strip()
        if header:
            return header
        vals = qs.get("session") or []
        return vals[0].strip() if vals else ""

    def _is_local_bypass_allowed(self) -> bool:
        if not self.server.config.bypass_local_auth:
            return False
        client_ip = self.client_address[0] if self.client_address else ""
        return _is_private_or_loopback(client_ip)

    def _require_bearer_auth(self) -> bool:
        if self._is_local_bypass_allowed():
            return True

        expected = self.server.config.worker_auth_token
        if not expected:
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return False

        header = self.headers.get("Authorization", "")
        prefix = "Bearer "
        if not header.startswith(prefix):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return False

        provided = header[len(prefix) :]
        if not hmac.compare_digest(provided, expected):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return False
        return True

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            raise InvalidRequestError("Missing Content-Length header")
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise InvalidRequestError("Invalid Content-Length header") from exc
        if length <= 0 or length > _MAX_BODY_BYTES:
            raise InvalidRequestError("Request body length out of bounds")

        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InvalidRequestError(f"Malformed JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise InvalidRequestError("JSON body must be an object")
        return data

    def _read_optional_json_body(self) -> dict[str, Any] | None:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return None
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise InvalidRequestError("Invalid Content-Length header") from exc
        if length == 0:
            return None
        if length < 0 or length > _MAX_BODY_BYTES:
            raise InvalidRequestError("Request body length out of bounds")
        raw = self.rfile.read(length)
        if not raw.strip():
            return None
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InvalidRequestError(f"Malformed JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise InvalidRequestError("JSON body must be an object")
        return data

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        if path in _ASSET_ROUTES:
            filename, content_type = _ASSET_ROUTES[path]
            self._send_cached_asset(filename, content_type)
            return

        if path in ("/", "/index.html"):
            self._send_html(HTTPStatus.OK, render_index_html())
            return

        if path == "/health":
            self._send_json(HTTPStatus.OK, {"status": "ok"})
            return

        if path == "/api/activity":
            self._send_json(HTTPStatus.OK, self.server.manager.get_activity())
            return

        if path == "/api/auth-info":
            self._send_json(
                HTTPStatus.OK,
                {"auth_required": not self._is_local_bypass_allowed()},
            )
            return

        if path == "/api/settings":
            if not self._require_bearer_auth():
                return
            try:
                current = load_settings(self.server.config)
            except ConfigError as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "config_error", "message": sanitize_error_message(str(exc))},
                )
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "settings": redact_settings(current),
                    "scheduler_status": self.server.scheduler.get_status(),
                },
            )
            return

        if path == "/status":
            if not self._require_bearer_auth():
                return
            self._send_json(HTTPStatus.OK, self.server.manager.get_status())
            return

        if path == "/api/devices":
            if not self._require_bearer_auth():
                return
            try:
                payload = onboarding.describe_devices(
                    self.server.config,
                    active_device=self.server.manager.current_device_name(),
                    last_jobs=self.server.manager.get_last_job_by_device(),
                )
            except ConfigError as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "config_error", "message": str(exc)},
                )
                return
            self._send_json(HTTPStatus.OK, payload)
            return

        if path == "/api/job-log":
            if not self._require_bearer_auth():
                return
            self._send_json(HTTPStatus.OK, self.server.manager.get_job_log())
            return

        if path == "/api/history":
            if not self._require_bearer_auth():
                return
            self._send_json(HTTPStatus.OK, {"jobs": self.server.manager.get_history()})
            return

        if path == "/api/usb-devices":
            if not self._require_bearer_auth():
                return
            self._send_json(HTTPStatus.OK, {"devices": onboarding.list_usb_devices()})
            return

        if path == "/api/messages/chats":
            if not self._require_bearer_auth():
                return
            sid = self._extract_messages_session(qs)
            q = (qs.get("q") or [""])[0]
            try:
                payload = self.server.message_sessions.list_chats(sid, query=q)
            except messages.SessionNotFoundError as exc:
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "session_locked", "message": str(exc)},
                )
                return
            self._send_json(HTTPStatus.OK, payload)
            return

        if path.startswith("/api/messages/chats/"):
            if not self._require_bearer_auth():
                return
            sid = self._extract_messages_session(qs)
            raw_id = unquote(path[len("/api/messages/chats/") :])
            try:
                chat_id = int(raw_id)
                limit = int((qs.get("limit") or ["80"])[0])
                raw_before = (qs.get("before_id") or [""])[0].strip()
                before_id = int(raw_before) if raw_before else None
            except ValueError:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "invalid_request", "message": "Invalid chat_id or pagination param"},
                )
                return
            try:
                payload = self.server.message_sessions.get_chat_messages(
                    sid, chat_id=chat_id, limit=limit, before_id=before_id
                )
            except messages.SessionNotFoundError as exc:
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "session_locked", "message": str(exc)},
                )
                return
            except KeyError:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                return
            self._send_json(HTTPStatus.OK, payload)
            return

        if path == "/api/messages/search":
            if not self._require_bearer_auth():
                return
            sid = self._extract_messages_session(qs)
            q = (qs.get("q") or [""])[0]
            try:
                limit = int((qs.get("limit") or ["50"])[0])
            except ValueError:
                limit = 50
            try:
                payload = self.server.message_sessions.search_messages(sid, query=q, limit=limit)
            except messages.SessionNotFoundError as exc:
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "session_locked", "message": str(exc)},
                )
                return
            self._send_json(HTTPStatus.OK, payload)
            return

        if path.startswith("/api/messages/attachments/"):
            if not self._require_bearer_auth():
                return
            sid = self._extract_messages_session(qs)
            raw_att = unquote(path[len("/api/messages/attachments/") :])
            try:
                att_id = int(raw_att)
            except ValueError:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "invalid_request", "message": "Invalid attachment_id"},
                )
                return
            download = (qs.get("download") or ["0"])[0].lower() in ("1", "true", "yes")
            try:
                data, ctype, fname = self.server.message_sessions.read_attachment(
                    self.server.config, sid, attachment_id=att_id, download=download
                )
            except messages.SessionNotFoundError as exc:
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "session_locked", "message": str(exc)},
                )
                return
            except (KeyError, FileNotFoundError) as exc:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "not_found", "message": str(exc)},
                )
                return
            except Exception as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "attachment_error", "message": str(exc)},
                )
                return
            self._send_bytes(
                HTTPStatus.OK, data, content_type=ctype, filename=fname, download=download
            )
            return

        snap_match = re.fullmatch(r"/api/devices/([^/]+)/snapshots", path)
        if snap_match:
            if not self._require_bearer_auth():
                return
            try:
                safe_name = validate_device_name(unquote(snap_match.group(1)))
            except ValueError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "invalid_request", "message": str(exc)},
                )
                return
            if safe_name not in self.server.config.devices:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "unknown_device", "device": safe_name},
                )
                return
            try:
                snaps = restore.list_restic_snapshots(self.server.config, safe_name)
            except (ConfigError, restore.RestoreError) as exc:
                self._send_json(
                    HTTPStatus.UNPROCESSABLE_ENTITY,
                    {"error": "restic_error", "message": str(exc)},
                )
                return
            self._send_json(HTTPStatus.OK, {"device": safe_name, "snapshots": snaps})
            return

        restores_match = re.fullmatch(r"/api/devices/([^/]+)/restores", path)
        if restores_match:
            if not self._require_bearer_auth():
                return
            try:
                safe_name = validate_device_name(unquote(restores_match.group(1)))
            except ValueError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "invalid_request", "message": str(exc)},
                )
                return
            if safe_name not in self.server.config.devices:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "unknown_device", "device": safe_name},
                )
                return
            staged = restore.list_staged_restores(self.server.config, safe_name)
            self._send_json(HTTPStatus.OK, {"device": safe_name, "restores": staged})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_DELETE(self) -> None:
        path = self.path.split("?", 1)[0]

        staged_del_match = re.fullmatch(r"/api/devices/([^/]+)/restores/([^/]+)", path)
        if staged_del_match:
            if not self._require_bearer_auth():
                return
            try:
                safe_name = validate_device_name(unquote(staged_del_match.group(1)))
                safe_stage = restore.validate_stage_id(unquote(staged_del_match.group(2)))
            except ValueError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "invalid_request", "message": str(exc)},
                )
                return
            try:
                removed = restore.delete_staged_restore(self.server.config, safe_name, safe_stage)
            except ValueError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "invalid_request", "message": str(exc)},
                )
                return
            if not removed:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                return
            self._send_json(HTTPStatus.OK, {"deleted": safe_stage, "device": safe_name})
            return

        prefix = "/api/devices/"
        if not path.startswith(prefix):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return

        if not self._require_bearer_auth():
            return

        raw_name = unquote(path[len(prefix) :])
        try:
            safe_name = validate_device_name(raw_name)
        except ValueError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid_request", "message": str(exc)},
            )
            return

        try:
            deleted = self.server.manager.run_onboarding_action(
                f"delete:{safe_name}",
                lambda: onboarding.delete_device(self.server.config, safe_name),
            )
        except JobConflictError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": "job_already_running",
                    "current_device": exc.current_device,
                    "job_id": exc.job_id,
                },
            )
            return
        except ConfigError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid_request", "message": str(exc)},
            )
            return

        if not deleted:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "unknown_device", "device": safe_name},
            )
            return
        self._send_json(HTTPStatus.OK, {"deleted": safe_name})

    def _handle_restic_password(self) -> None:
        try:
            body = self._read_json_body()
            password = body.get("password")
            if not isinstance(password, str) or not password.strip():
                raise InvalidRequestError("Missing or empty 'password' field")
            overwrite = body.get("overwrite", False)
            if not isinstance(overwrite, bool):
                raise InvalidRequestError("'overwrite' field must be a boolean")
            onboarding.save_restic_password(
                self.server.config, password=password, overwrite=overwrite
            )
            self._send_json(HTTPStatus.OK, {"status": "saved"})
        except InvalidRequestError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid_request", "message": str(exc)},
            )
        except ConfigError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {"error": "already_configured", "message": str(exc)},
            )
        except ValueError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid_request", "message": str(exc)},
            )

    def _handle_rotate_restic_password(self) -> None:
        try:
            body = self._read_json_body()
            new_password = body.get("new_password")
            if not isinstance(new_password, str) or not new_password.strip():
                raise InvalidRequestError("Missing or empty 'new_password' field")
            current_password = body.get("current_password")
            if current_password is not None and not isinstance(current_password, str):
                raise InvalidRequestError("'current_password' field must be a string")

            result = self.server.manager.run_onboarding_action(
                "rotate-restic-password",
                lambda: onboarding.rotate_restic_password(
                    self.server.config,
                    new_password=new_password,
                    current_password=current_password,
                ),
            )
            self._send_json(HTTPStatus.OK, result)
        except (InvalidRequestError, ValueError, ConfigError) as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid_request", "message": str(exc)},
            )
        except JobConflictError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": "job_already_running",
                    "current_device": exc.current_device,
                    "job_id": exc.job_id,
                },
            )
        except onboarding.OnboardingError as exc:
            self._send_json(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                {"error": "rotation_failed", "message": str(exc)},
            )

    def _handle_pair(self) -> None:
        try:
            body = self._read_json_body()
            name = body.get("name")
            if not isinstance(name, str):
                raise InvalidRequestError("Missing or non-string 'name' field")
            ip = body.get("ip")
            if ip is not None and not isinstance(ip, str):
                raise InvalidRequestError("'ip' field must be a string")
            udid = body.get("udid")
            if udid is not None and not isinstance(udid, str):
                raise InvalidRequestError("'udid' field must be a string")

            device = self.server.manager.run_onboarding_action(
                f"pair:{name}",
                lambda: onboarding.pair_usb_device(self.server.config, name=name, ip=ip, udid=udid),
            )
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "paired",
                    "device": {"name": device.name, "udid": device.udid, "ip": device.ip},
                },
            )
        except (InvalidRequestError, ValueError) as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid_request", "message": str(exc)},
            )
        except JobConflictError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": "job_already_running",
                    "current_device": exc.current_device,
                    "job_id": exc.job_id,
                },
            )
        except onboarding.OnboardingError as exc:
            self._send_json(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                {"error": "onboarding_failed", "message": str(exc)},
            )

    def _handle_enable_encryption(self) -> None:
        try:
            body = self._read_json_body()
            name = body.get("name")
            if not isinstance(name, str):
                raise InvalidRequestError("Missing or non-string 'name' field")
            password = body.get("password")
            if password is not None and not isinstance(password, str):
                raise InvalidRequestError("'password' field must be a string")
            overwrite = body.get("overwrite", False)
            if not isinstance(overwrite, bool):
                raise InvalidRequestError("'overwrite' field must be a boolean")
            udid = body.get("udid")
            if udid is not None and not isinstance(udid, str):
                raise InvalidRequestError("'udid' field must be a string")

            result = self.server.manager.run_onboarding_action(
                f"enable-encryption:{name}",
                lambda: onboarding.configure_device_encryption(
                    self.server.config,
                    name=name,
                    password=password,
                    overwrite=overwrite,
                    udid=udid,
                ),
            )
            self._send_json(HTTPStatus.OK, result)
        except (InvalidRequestError, ValueError) as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid_request", "message": str(exc)},
            )
        except ConfigError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {"error": "config_conflict", "message": str(exc)},
            )
        except JobConflictError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": "job_already_running",
                    "current_device": exc.current_device,
                    "job_id": exc.job_id,
                },
            )
        except onboarding.OnboardingError as exc:
            self._send_json(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                {"error": "onboarding_failed", "message": str(exc)},
            )

    def _handle_update_ip(self) -> None:
        try:
            body = self._read_json_body()
            name = body.get("name")
            if not isinstance(name, str):
                raise InvalidRequestError("Missing or non-string 'name' field")
            ip = body.get("ip")
            if ip is not None and not isinstance(ip, str):
                raise InvalidRequestError("'ip' field must be a string")

            device = self.server.manager.run_onboarding_action(
                f"update-ip:{name}",
                lambda: onboarding.update_device_ip(self.server.config, name=name, ip=ip),
            )
            self._send_json(
                HTTPStatus.OK,
                {
                    "device": {"name": device.name, "udid": device.udid, "ip": device.ip},
                },
            )
        except (InvalidRequestError, ValueError, ConfigError) as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid_request", "message": str(exc)},
            )
        except KeyError as exc:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "unknown_device", "device": exc.args[0]},
            )
        except JobConflictError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": "job_already_running",
                    "current_device": exc.current_device,
                    "job_id": exc.job_id,
                },
            )

    def _handle_messages_unlock(self) -> None:
        try:
            body = self._read_json_body()
            device = body.get("device")
            password = body.get("password")
            snapshot_id = body.get("snapshot_id", "latest")
            if not isinstance(device, str):
                raise InvalidRequestError("Missing or non-string 'device' field")
            if not isinstance(password, str) or not password.rstrip("\r\n"):
                raise InvalidRequestError("Missing or empty 'password' field")
            if not isinstance(snapshot_id, str):
                raise InvalidRequestError("'snapshot_id' field must be a string")

            onboarding.reload_devices_from_disk(self.server.config)
            payload = self.server.message_sessions.unlock(
                config=self.server.config,
                device_name=device,
                password=password,
                snapshot_id=snapshot_id,
            )
            self._send_json(HTTPStatus.OK, payload)
        except (InvalidRequestError, ValueError) as exc:
            if isinstance(exc, messages.InvalidPasswordError):
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "invalid_password", "message": str(exc)},
                )
            else:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "invalid_request", "message": str(exc)},
                )
        except KeyError as exc:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "unknown_device", "device": str(exc.args[0])},
            )
        except (ConfigError, messages.ArchiveError) as exc:
            self._send_json(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                {"error": "archive_error", "message": str(exc)},
            )

    def _handle_messages_lock(self) -> None:
        sid = self.headers.get("X-Messages-Session", "").strip()
        if not sid:
            try:
                body = self._read_json_body()
                raw = body.get("session_id")
                if isinstance(raw, str):
                    sid = raw.strip()
            except InvalidRequestError:
                pass
        locked = self.server.message_sessions.lock(sid) if sid else False
        self._send_json(HTTPStatus.OK, {"status": "locked", "removed": locked})

    def _handle_messages_export_zip(self) -> None:
        sid = self.headers.get("X-Messages-Session", "").strip()
        cleanup_dir: Path | None = None
        try:
            zip_path, cleanup_dir, download_name = self.server.message_sessions.build_html_zip(
                self.server.config, sid
            )
            self._send_file_download(zip_path, "application/zip", download_name)
        except messages.SessionNotFoundError as exc:
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "session_locked", "message": str(exc)},
            )
        except messages.ArchiveError as exc:
            self._send_json(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                {"error": "export_failed", "message": str(exc)},
            )
        except Exception as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "export_failed", "message": str(exc)},
            )
        finally:
            if cleanup_dir is not None:
                shutil.rmtree(cleanup_dir, ignore_errors=True)

    def _handle_stage_snapshot(self, device_name: str) -> None:
        try:
            body = self._read_json_body()
            snapshot_id = body.get("snapshot_id")
            if not isinstance(snapshot_id, str) or not snapshot_id.strip():
                raise InvalidRequestError("Missing or empty 'snapshot_id' field")
            payload = self.server.manager.start_stage_snapshot(
                device_name=device_name,
                snapshot_id=snapshot_id.strip(),
            )
            self._send_json(HTTPStatus.ACCEPTED, payload)
        except InvalidRequestError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid_request", "message": str(exc)},
            )
        except UnknownDeviceError as exc:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "unknown_device", "device": exc.args[0]},
            )
        except JobConflictError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": "job_already_running",
                    "current_device": exc.current_device,
                    "job_id": exc.job_id,
                },
            )

    def _handle_restore(self) -> None:
        try:
            body = self._read_json_body()
            device = body.get("device")
            confirm_device = body.get("confirm_device")
            password = body.get("password")
            snapshot_id = body.get("snapshot_id", "latest")
            mode = body.get("mode", "full")
            safety_backup = body.get("safety_backup", True)

            if not isinstance(device, str) or not device.strip():
                raise InvalidRequestError("Missing or non-string 'device' field")
            if not isinstance(confirm_device, str) or confirm_device.strip() != device.strip():
                raise InvalidRequestError(
                    "Confirmation mismatch: type the exact device name in 'confirm_device'."
                )
            if not isinstance(password, str) or not password.rstrip("\r\n"):
                raise InvalidRequestError("Missing or empty 'password' field")
            if not isinstance(snapshot_id, str):
                raise InvalidRequestError("'snapshot_id' field must be a string")
            if not isinstance(mode, str):
                raise InvalidRequestError("'mode' field must be a string")
            if not isinstance(safety_backup, bool):
                raise InvalidRequestError("'safety_backup' field must be a boolean")

            payload = self.server.manager.start_restore(
                device_name=device.strip(),
                snapshot_id=snapshot_id,
                mode=mode,
                password=password,
                safety_backup=safety_backup,
            )
            self._send_json(HTTPStatus.ACCEPTED, payload)
        except InvalidRequestError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid_request", "message": str(exc)},
            )
        except UnknownDeviceError as exc:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "unknown_device", "device": exc.args[0]},
            )
        except JobConflictError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": "job_already_running",
                    "current_device": exc.current_device,
                    "job_id": exc.job_id,
                },
            )

    def _handle_save_settings(self) -> None:
        existing_secrets: list[str] = []
        try:
            existing = load_settings(self.server.config)
            existing_secrets = collect_secrets(existing)
        except ConfigError as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "config_error", "message": sanitize_error_message(str(exc))},
            )
            return

        body: dict[str, Any] | None = None
        try:
            body = self._read_json_body()
            merged = merge_settings_update(existing, body)
            saved = save_settings(self.server.config, merged)
            self.server.scheduler.reload_settings()
            if saved["scheduler"].get("enabled"):
                self.server.scheduler.trigger_immediate_check()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "saved",
                    "settings": redact_settings(saved),
                    "scheduler_status": self.server.scheduler.get_status(),
                },
            )
        except (InvalidRequestError, ValueError) as exc:
            all_secrets = list(existing_secrets)
            if isinstance(body, dict):
                all_secrets.extend(collect_secrets(body))
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {
                    "error": "invalid_settings",
                    "message": sanitize_error_message(str(exc), all_secrets),
                },
            )
        except ConfigError as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {
                    "error": "config_error",
                    "message": sanitize_error_message(str(exc), existing_secrets),
                },
            )

    def _handle_test_notification(self) -> None:
        body: dict[str, Any] | None = None
        try:
            body = self._read_optional_json_body()
            result = self.server.dispatcher.send_test(settings_override=body)
            self._send_json(HTTPStatus.OK, result)
        except InvalidRequestError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid_request", "message": sanitize_error_message(str(exc))},
            )
        except NotificationError as exc:
            extra_secrets: list[str] = []
            if isinstance(body, dict):
                extra_secrets.extend(collect_secrets(body))
                extra_secrets.extend(collect_secrets({"notifications": body}))
            self._send_json(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                {
                    "error": "notification_failed",
                    "message": sanitize_error_message(str(exc), extra_secrets),
                },
            )
        except ConfigError as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "config_error", "message": sanitize_error_message(str(exc))},
            )

    def do_PUT(self) -> None:
        path = self.path.split("?", 1)[0]
        if path != "/api/settings":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return
        if not self._require_bearer_auth():
            return
        self._handle_save_settings()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]

        stage_match = re.fullmatch(r"/api/devices/([^/]+)/restores/stage", path)
        if stage_match:
            if not self._require_bearer_auth():
                return
            self._handle_stage_snapshot(unquote(stage_match.group(1)))
            return

        known_posts = (
            "/backup",
            "/cancel",
            "/api/restic-password",
            "/api/restic-password/rotate",
            "/api/pair",
            "/api/enable-encryption",
            "/api/devices/update-ip",
            "/api/messages/unlock",
            "/api/messages/lock",
            "/api/messages/export-zip",
            "/api/restore",
            "/api/settings",
            "/api/notifications/test",
        )
        if path not in known_posts:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return

        if not self._require_bearer_auth():
            return

        if path == "/api/settings":
            self._handle_save_settings()
            return

        if path == "/api/notifications/test":
            self._handle_test_notification()
            return

        if path == "/cancel":
            status, payload = self.server.manager.cancel_active_job()
            self._send_json(status, payload)
            return

        if path == "/api/restic-password":
            self._handle_restic_password()
            return

        if path == "/api/restic-password/rotate":
            self._handle_rotate_restic_password()
            return

        if path == "/api/pair":
            self._handle_pair()
            return

        if path == "/api/enable-encryption":
            self._handle_enable_encryption()
            return

        if path == "/api/devices/update-ip":
            self._handle_update_ip()
            return

        if path == "/api/messages/unlock":
            self._handle_messages_unlock()
            return

        if path == "/api/messages/lock":
            self._handle_messages_lock()
            return

        if path == "/api/messages/export-zip":
            self._handle_messages_export_zip()
            return

        if path == "/api/restore":
            self._handle_restore()
            return

        try:
            body = self._read_json_body()
            device = body.get("device")
            if not isinstance(device, str):
                raise InvalidRequestError("Missing or non-string 'device' field")

            ip_hint = body.get("ip")
            if ip_hint is not None and not isinstance(ip_hint, str):
                raise InvalidRequestError("'ip' field must be a string")

            usb_mode = body.get("usb_mode", False)
            if not isinstance(usb_mode, bool):
                raise InvalidRequestError("'usb_mode' field must be a boolean")

            export_only = body.get("export_only", False)
            if not isinstance(export_only, bool):
                raise InvalidRequestError("'export_only' field must be a boolean")

            with_restic = body.get("with_restic", False)
            if not isinstance(with_restic, bool):
                raise InvalidRequestError("'with_restic' field must be a boolean")

            timeout = body.get("passcode_wait_timeout")
            payload = self.server.manager.start_backup(
                device_name=device,
                ip_hint=ip_hint,
                passcode_wait_timeout=timeout,
                usb_mode=usb_mode,
                export_only=export_only,
                with_restic=with_restic,
            )
            self._send_json(HTTPStatus.ACCEPTED, payload)
        except InvalidRequestError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid_request", "message": str(exc)},
            )
        except UnknownDeviceError as exc:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "unknown_device", "device": exc.args[0]},
            )
        except JobConflictError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": "job_already_running",
                    "current_device": exc.current_device,
                    "job_id": exc.job_id,
                },
            )


def create_server(
    config: WorkerConfig,
    host: str | None = None,
    port: int | None = None,
    manager: JobManager | None = None,
    dispatcher: NotificationDispatcher | None = None,
    scheduler: BackupScheduler | None = None,
) -> WorkerHTTPServer:
    """Create configured WorkerHTTPServer without starting its loop."""
    if not config.worker_auth_token:
        logger.warning(
            "WORKER_AUTH_TOKEN is empty/unset; all authenticated API routes will fail closed (401)."
        )
    bind_host = host if host is not None else config.worker_host
    bind_port = port if port is not None else config.worker_port
    job_manager = manager or JobManager(config)
    return WorkerHTTPServer(
        (bind_host, bind_port),
        config,
        job_manager,
        dispatcher=dispatcher,
        scheduler=scheduler,
    )


def run_server(
    config: WorkerConfig,
    host: str | None = None,
    port: int | None = None,
) -> None:
    """Run WorkerHTTPServer with clean SIGINT/SIGTERM shutdown."""
    removed = cleanup_legacy_plaintext(config)
    if removed["pass_files_removed"] or removed["archive_dirs_removed"]:
        logger.info(
            "Startup zero-stored-password cleanup removed %d legacy .pass file(s) "
            "and %d legacy imessage-archive path(s).",
            removed["pass_files_removed"],
            removed["archive_dirs_removed"],
        )

    server = create_server(config=config, host=host, port=port)

    def _handle_signal(signum: int, _frame: object) -> None:
        logger.info("Received signal %s; shutting down worker server", signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    prev_sigint = signal.signal(signal.SIGINT, _handle_signal)
    prev_sigterm = signal.signal(signal.SIGTERM, _handle_signal)

    server.scheduler.start()
    logger.info("Listening on %s:%s", server.server_address[0], server.server_address[1])
    try:
        server.serve_forever()
    finally:
        server.scheduler.stop()
        server.message_sessions.close_all()
        server.manager.shutdown()
        server.server_close()
        signal.signal(signal.SIGINT, prev_sigint)
        signal.signal(signal.SIGTERM, prev_sigterm)
