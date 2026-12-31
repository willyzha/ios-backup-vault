"""Built-in backup scheduler and overdue monitor (disabled by default)."""

from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from iphone_backup_worker.battery import BatteryStatus, evaluate_battery_guard, query_device_battery
from iphone_backup_worker.config import (
    ConfigError,
    JobFileLock,
    WorkerConfig,
    default_settings,
    load_devices_json,
    load_settings,
)
from iphone_backup_worker.notifications import NotificationDispatcher
from iphone_backup_worker.runner import JobResult

logger = logging.getLogger(__name__)

BATTERY_SKIP_COOLDOWN_SECONDS = 15 * 60
FAILURE_BACKOFF_SECONDS = 60 * 60
OVERDUE_ALERT_THROTTLE_SECONDS = 24 * 3600


def _parse_iso_ts(value: object) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _epoch_to_iso(ts: object) -> str | None:
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return None
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hhmm_to_minutes(hhmm: str) -> int:
    hour_str, minute_str = hhmm.split(":", 1)
    return int(hour_str) * 60 + int(minute_str)


def is_within_time_window(local_dt: datetime, window_start: str, window_end: str) -> bool:
    """Return True if local_dt falls within [window_start, window_end)."""
    start_min = _hhmm_to_minutes(window_start)
    end_min = _hhmm_to_minutes(window_end)
    if start_min == end_min:
        return True
    cur_min = local_dt.hour * 60 + local_dt.minute
    if start_min < end_min:
        return start_min <= cur_min < end_min
    return cur_min >= start_min or cur_min < end_min


def _empty_device_state(first_seen_at: float) -> dict[str, Any]:
    return {
        "first_seen_at": first_seen_at,
        "last_dispatched_at": None,
        "last_skip_reason": None,
        "last_skip_at": None,
        "last_battery_percent": None,
        "last_is_charging": None,
        "next_retry_at": None,
        "last_failure_at": None,
        "failure_backoff_until": None,
        "last_overdue_alert_at": None,
    }


def _load_scheduler_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"devices": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed loading scheduler state from %s: %s", path, exc)
        return {"devices": {}}
    if not isinstance(raw, dict):
        return {"devices": {}}
    raw_devices = raw.get("devices")
    if not isinstance(raw_devices, dict):
        return {"devices": {}}
    cleaned: dict[str, dict[str, Any]] = {}
    for dev_name, entry in raw_devices.items():
        if isinstance(dev_name, str) and isinstance(entry, dict):
            cleaned[dev_name] = dict(entry)
    return {"devices": cleaned}


def _save_scheduler_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{os.urandom(4).hex()}")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(state, indent=2) + "\n")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _effective_device_scheduler(sched_cfg: dict[str, Any], device_name: str) -> dict[str, Any]:
    effective = {
        "enabled": bool(sched_cfg.get("enabled", False)),
        "interval_hours": int(sched_cfg.get("interval_hours", 24)),
        "window_start": str(sched_cfg.get("window_start", "09:00")),
        "window_end": str(sched_cfg.get("window_end", "22:30")),
        "timezone": str(sched_cfg.get("timezone", "America/Los_Angeles")),
        "battery_guard_enabled": bool(sched_cfg.get("battery_guard_enabled", True)),
        "min_battery_percent": int(sched_cfg.get("min_battery_percent", 20)),
        "require_charging": bool(sched_cfg.get("require_charging", False)),
        "passcode_wait_timeout": int(sched_cfg.get("passcode_wait_timeout", 300)),
    }
    per_device = sched_cfg.get("per_device") or {}
    if isinstance(per_device, dict):
        override = per_device.get(device_name)
        if isinstance(override, dict):
            for key in (
                "enabled",
                "interval_hours",
                "window_start",
                "window_end",
                "min_battery_percent",
                "require_charging",
            ):
                if key in override:
                    effective[key] = override[key]
    return effective


class BackupScheduler:
    """Periodic backup scheduler with battery guard, failure backoff, and overdue alerts."""

    def __init__(
        self,
        config: WorkerConfig,
        manager: Any,
        dispatcher: NotificationDispatcher | None = None,
        battery_query: Callable[..., BatteryStatus] | None = None,
        now_fn: Callable[[], float] | None = None,
        tick_interval_seconds: float = 60.0,
    ) -> None:
        self.config = config
        self.manager = manager
        self.dispatcher = dispatcher or NotificationDispatcher(config, now_fn=now_fn)
        self._battery_query = battery_query or query_device_battery
        self._now_fn = now_fn or time.time
        self.tick_interval_seconds = max(0.1, float(tick_interval_seconds))

        self._lock = threading.Lock()
        self._tick_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = _load_scheduler_state(config.scheduler_state_json_path)
        try:
            self._settings: dict[str, Any] = load_settings(config)
        except ConfigError as exc:
            logger.warning("Failed loading initial settings; using defaults: %s", exc)
            self._settings = default_settings()

    def start(self) -> None:
        """Start the background scheduler loop thread (idempotent)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="backup-scheduler",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Stop the background scheduler loop thread cleanly."""
        self._stop_event.set()
        with self._lock:
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        with self._lock:
            if self._thread is thread:
                self._thread = None

    def _run_loop(self) -> None:
        while not self._stop_event.wait(self.tick_interval_seconds):
            try:
                self.tick_once()
            except Exception:
                logger.exception("Unhandled error in backup scheduler tick")

    def reload_settings(self) -> dict[str, Any]:
        """Reload /config/settings.json into memory."""
        loaded = load_settings(self.config)
        with self._lock:
            self._settings = loaded
        return copy.deepcopy(loaded)

    def _persist_state_locked(self) -> None:
        try:
            _save_scheduler_state(self.config.scheduler_state_json_path, self._state)
        except OSError as exc:
            logger.warning(
                "Failed saving scheduler state to %s: %s",
                self.config.scheduler_state_json_path,
                exc,
            )

    def _ensure_device_state_locked(self, device_name: str, now: float) -> dict[str, Any]:
        devices_state = self._state.setdefault("devices", {})
        entry = devices_state.get(device_name)
        if not isinstance(entry, dict):
            entry = _empty_device_state(now)
            devices_state[device_name] = entry
        elif entry.get("first_seen_at") is None:
            entry["first_seen_at"] = now
        return entry

    def on_job_finished(self, result: JobResult, job_type: str = "backup") -> None:
        """Update per-device failure backoff state after a job finishes."""
        if job_type != "backup":
            return
        now = float(self._now_fn())
        with self._lock:
            dev_state = self._ensure_device_state_locked(result.device, now)
            if result.status == "succeeded":
                dev_state["last_failure_at"] = None
                dev_state["failure_backoff_until"] = None
                dev_state["last_skip_reason"] = None
                dev_state["next_retry_at"] = None
            elif result.status == "failed":
                dev_state["last_failure_at"] = now
                dev_state["failure_backoff_until"] = now + FAILURE_BACKOFF_SECONDS
            self._persist_state_locked()

    def _reload_devices(self) -> dict[str, Any]:
        reload_fn = getattr(self.manager, "reload_devices", None)
        if callable(reload_fn):
            reload_fn()
        elif self.config.devices_json_path.is_file():
            self.config.devices.update(load_devices_json(self.config.devices_json_path))
        return dict(self.config.devices)

    def _is_job_lock_free(self) -> bool:
        flock = JobFileLock(self.config.job_lock_path)
        if not flock.acquire():
            return False
        flock.release()
        return True

    def tick_once(self) -> dict[str, Any]:
        """Run one scheduler evaluation pass (overdue checks + optional scheduled backup)."""
        with self._tick_lock:
            try:
                settings = self.reload_settings()
            except ConfigError as exc:
                logger.warning("Scheduler tick skipped settings reload: %s", exc)
                with self._lock:
                    settings = copy.deepcopy(self._settings)

            devices = self._reload_devices()
            last_jobs = self.manager.get_last_job_by_device()
            now = float(self._now_fn())

            with self._lock:
                state_dirty = False
                for dev_name in sorted(devices):
                    devices_state = self._state.setdefault("devices", {})
                    if (
                        dev_name not in devices_state
                        or devices_state[dev_name].get("first_seen_at") is None
                    ):
                        self._ensure_device_state_locked(dev_name, now)
                        state_dirty = True
                if state_dirty:
                    self._persist_state_locked()

            # Pass 1: Overdue detection (runs regardless of scheduler.enabled)
            notif_cfg = settings["notifications"]
            if (
                notif_cfg.get("enabled")
                and notif_cfg.get("provider") != "none"
                and (notif_cfg.get("events") or {}).get("overdue", True)
            ):
                overdue_seconds = float(notif_cfg.get("overdue_days", 7)) * 86400.0
                for dev_name in sorted(devices):
                    last_succeeded_ts = _parse_iso_ts(
                        (last_jobs.get(dev_name) or {}).get("last_succeeded_at")
                    )
                    with self._lock:
                        dev_state = self._ensure_device_state_locked(dev_name, now)
                        baseline_ts = (
                            last_succeeded_ts
                            if last_succeeded_ts is not None
                            else float(dev_state["first_seen_at"])
                        )
                        last_alert = dev_state.get("last_overdue_alert_at")
                        elapsed = now - baseline_ts
                        should_alert = elapsed >= overdue_seconds and (
                            last_alert is None
                            or (now - float(last_alert)) >= OVERDUE_ALERT_THROTTLE_SECONDS
                        )
                    if should_alert and self.dispatcher.notify_overdue(dev_name, elapsed / 3600.0):
                        with self._lock:
                            dev_state = self._ensure_device_state_locked(dev_name, now)
                            dev_state["last_overdue_alert_at"] = now
                            self._persist_state_locked()

            # Pass 2: Scheduled backups (strictly gated on scheduler.enabled)
            sched_cfg = settings["scheduler"]
            if not sched_cfg.get("enabled", False):
                return self.get_status()

            if self.manager.get_status().get("busy"):
                return self.get_status()

            for dev_name in sorted(devices):
                device = devices[dev_name]
                effective = _effective_device_scheduler(sched_cfg, dev_name)
                if not effective["enabled"]:
                    continue

                tz = ZoneInfo(effective["timezone"])
                local_dt = datetime.fromtimestamp(now, tz=tz)
                if not is_within_time_window(
                    local_dt, effective["window_start"], effective["window_end"]
                ):
                    continue

                last_succeeded_ts = _parse_iso_ts(
                    (last_jobs.get(dev_name) or {}).get("last_succeeded_at")
                )
                interval_seconds = float(effective["interval_hours"]) * 3600.0
                if last_succeeded_ts is not None and (now - last_succeeded_ts) < interval_seconds:
                    continue

                with self._lock:
                    dev_state = self._ensure_device_state_locked(dev_name, now)
                    backoff_until = dev_state.get("failure_backoff_until")
                    next_retry_at = dev_state.get("next_retry_at")

                if backoff_until is not None and now < float(backoff_until):
                    continue
                if next_retry_at is not None and now < float(next_retry_at):
                    continue

                if self.manager.get_status().get("busy") or not self._is_job_lock_free():
                    break

                needs_battery = bool(effective["battery_guard_enabled"]) and (
                    int(effective["min_battery_percent"]) > 0 or bool(effective["require_charging"])
                )
                if needs_battery:
                    bat_status: BatteryStatus | None = None
                    probe_err: str | None = None
                    try:
                        bat_status = self._battery_query(device.udid, ip=device.ip)
                    except Exception as exc:
                        probe_err = str(exc)

                    allowed, reason = evaluate_battery_guard(
                        bat_status,
                        min_battery_percent=int(effective["min_battery_percent"]),
                        require_charging=bool(effective["require_charging"]),
                        error=probe_err,
                    )
                    with self._lock:
                        dev_state = self._ensure_device_state_locked(dev_name, now)
                        if bat_status is not None:
                            dev_state["last_battery_percent"] = bat_status.battery_percent
                            dev_state["last_is_charging"] = bat_status.is_charging
                        if not allowed:
                            dev_state["last_skip_reason"] = reason
                            dev_state["last_skip_at"] = now
                            dev_state["next_retry_at"] = now + BATTERY_SKIP_COOLDOWN_SECONDS
                            self._persist_state_locked()
                            logger.info("Scheduled backup skipped for %s: %s", dev_name, reason)
                            continue
                        dev_state["last_skip_reason"] = None
                        dev_state["next_retry_at"] = None
                        self._persist_state_locked()

                try:
                    self.manager.start_backup(
                        device_name=dev_name,
                        ip_hint=device.ip,
                        passcode_wait_timeout=int(effective["passcode_wait_timeout"]),
                        usb_mode=False,
                    )
                except Exception as exc:
                    if type(exc).__name__ == "JobConflictError":
                        logger.debug("Scheduled backup deferred for %s (busy)", dev_name)
                        break
                    logger.warning("Scheduled backup dispatch failed for %s: %s", dev_name, exc)
                    continue

                with self._lock:
                    dev_state = self._ensure_device_state_locked(dev_name, now)
                    dev_state["last_dispatched_at"] = now
                    dev_state["last_skip_reason"] = None
                    dev_state["next_retry_at"] = None
                    self._persist_state_locked()
                break

            return self.get_status()

    def get_status(self) -> dict[str, Any]:
        """Return scheduler runtime status and per-device state for /api/settings."""
        with self._lock:
            sched_cfg = copy.deepcopy(
                self._settings.get("scheduler") or default_settings()["scheduler"]
            )
            running = bool(self._thread is not None and self._thread.is_alive())
            devices_copy: dict[str, dict[str, Any]] = {}
            for dev_name, entry in sorted((self._state.get("devices") or {}).items()):
                item = dict(entry)
                for ts_key in (
                    "last_dispatched_at",
                    "last_skip_at",
                    "next_retry_at",
                    "last_failure_at",
                    "failure_backoff_until",
                    "last_overdue_alert_at",
                ):
                    item[f"{ts_key}_iso"] = _epoch_to_iso(item.get(ts_key))
                devices_copy[dev_name] = item

        return {
            "enabled": bool(sched_cfg.get("enabled", False)),
            "running": running,
            "timezone": sched_cfg.get("timezone", "America/Los_Angeles"),
            "window_start": sched_cfg.get("window_start", "09:00"),
            "window_end": sched_cfg.get("window_end", "22:30"),
            "interval_hours": sched_cfg.get("interval_hours", 24),
            "battery_guard_enabled": bool(sched_cfg.get("battery_guard_enabled", True)),
            "min_battery_percent": sched_cfg.get("min_battery_percent", 20),
            "require_charging": bool(sched_cfg.get("require_charging", False)),
            "devices": devices_copy,
        }
