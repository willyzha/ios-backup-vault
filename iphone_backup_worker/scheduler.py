"""Built-in backup scheduler and overdue monitor (disabled by default)."""

from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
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
PAIRING_EXPIRED_BACKOFF_SECONDS = 24 * 3600
CANCELLED_COOLDOWN_SECONDS = 15 * 60
OVERDUE_ALERT_THROTTLE_SECONDS = 24 * 3600
WAKE_JUMP_THRESHOLD_SECONDS = 120.0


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


def next_window_open_ts(now: float, window_start: str, window_end: str, tz_name: str) -> float:
    """Return `now` if inside the active window, else the next epoch timestamp when it opens."""
    tz = ZoneInfo(tz_name)
    local_dt = datetime.fromtimestamp(now, tz=tz)
    if is_within_time_window(local_dt, window_start, window_end):
        return now
    start_h_str, start_m_str = window_start.split(":", 1)
    start_h, start_m = int(start_h_str), int(start_m_str)
    cand = local_dt.replace(hour=start_h, minute=start_m, second=0, microsecond=0)
    if cand.timestamp() <= now:
        next_day = local_dt.date() + timedelta(days=1)
        cand = datetime(
            next_day.year,
            next_day.month,
            next_day.day,
            start_h,
            start_m,
            0,
            tzinfo=tz,
        )
    return cand.timestamp()


def _empty_device_state(first_seen_at: float) -> dict[str, Any]:
    return {
        "first_seen_at": first_seen_at,
        "last_succeeded_at": None,
        "last_dispatched_at": None,
        "last_skip_reason": None,
        "last_skip_at": None,
        "last_battery_percent": None,
        "last_is_charging": None,
        "next_retry_at": None,
        "last_retry_reason": None,
        "consecutive_retries": 0,
        "last_failure_at": None,
        "failure_backoff_until": None,
        "last_overdue_alert_at": None,
    }


def _effective_last_succeeded_ts(
    dev_state: dict[str, Any], last_job_entry: dict[str, Any] | None
) -> float | None:
    candidates: list[float] = []
    hist_ts = _parse_iso_ts((last_job_entry or {}).get("last_succeeded_at"))
    if hist_ts is not None:
        candidates.append(hist_ts)
    state_ts = dev_state.get("last_succeeded_at")
    if isinstance(state_ts, (int, float)) and not isinstance(state_ts, bool):
        candidates.append(float(state_ts))
    return max(candidates) if candidates else None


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
        "window_enabled": bool(sched_cfg.get("window_enabled", True)),
        "window_start": str(sched_cfg.get("window_start", "09:00")),
        "window_end": str(sched_cfg.get("window_end", "22:30")),
        "timezone": str(sched_cfg.get("timezone", "America/Los_Angeles")),
        "battery_guard_enabled": bool(sched_cfg.get("battery_guard_enabled", True)),
        "min_battery_percent": int(sched_cfg.get("min_battery_percent", 20)),
        "require_charging": bool(sched_cfg.get("require_charging", False)),
        "passcode_wait_timeout": int(sched_cfg.get("passcode_wait_timeout", 300)),
        "passcode_retry_minutes": int(sched_cfg.get("passcode_retry_minutes", 15)),
        "unreachable_retry_minutes": int(sched_cfg.get("unreachable_retry_minutes", 10)),
    }
    per_device = sched_cfg.get("per_device") or {}
    if isinstance(per_device, dict):
        override = per_device.get(device_name)
        if isinstance(override, dict):
            for key in (
                "enabled",
                "interval_hours",
                "window_enabled",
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
        mono_fn: Callable[[], float] | None = None,
        tick_interval_seconds: float = 60.0,
        startup_delay_seconds: float = 5.0,
    ) -> None:
        self.config = config
        self.manager = manager
        self.dispatcher = dispatcher or NotificationDispatcher(config, now_fn=now_fn)
        self._battery_query = battery_query or query_device_battery
        self._now_fn = now_fn or time.time
        self._mono_fn = mono_fn or time.monotonic
        self.tick_interval_seconds = max(0.1, float(tick_interval_seconds))
        self.startup_delay_seconds = max(0.0, float(startup_delay_seconds))

        self._lock = threading.Lock()
        self._tick_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wakeup_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_tick_wall: float | None = None
        self._last_tick_mono: float | None = None
        self._last_wake_detected_at: float | None = None
        self._state: dict[str, Any] = _load_scheduler_state(config.scheduler_state_json_path)
        try:
            self._settings: dict[str, Any] = load_settings(config)
        except ConfigError as exc:
            logger.warning("Failed loading initial settings; using defaults: %s", exc)
            self._settings = default_settings()

    def trigger_immediate_check(self) -> None:
        """Wake the background scheduler loop immediately to re-evaluate due backups."""
        self._wakeup_event.set()

    def start(self) -> None:
        """Start the background scheduler loop thread (idempotent)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._wakeup_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="backup-scheduler",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Stop the background scheduler loop thread cleanly."""
        self._stop_event.set()
        self._wakeup_event.set()
        with self._lock:
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        with self._lock:
            if self._thread is thread:
                self._thread = None

    def _run_loop(self) -> None:
        if self.startup_delay_seconds > 0 and not self._stop_event.is_set():
            self._wakeup_event.wait(self.startup_delay_seconds)
        self._wakeup_event.clear()
        if not self._stop_event.is_set():
            try:
                self.tick_once()
            except Exception:
                logger.exception("Unhandled error in backup scheduler startup tick")

        while not self._stop_event.is_set():
            self._wakeup_event.wait(self.tick_interval_seconds)
            self._wakeup_event.clear()
            if self._stop_event.is_set():
                break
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
        """Update per-device retry/backoff state after a backup job finishes."""
        if job_type != "backup":
            return
        now = float(self._now_fn())
        with self._lock:
            sched_cfg = self._settings.get("scheduler") or default_settings()["scheduler"]
            dev_state = self._ensure_device_state_locked(result.device, now)
            if result.status == "succeeded":
                dev_state["last_succeeded_at"] = (
                    _parse_iso_ts(result.finished_at) or _parse_iso_ts(result.started_at) or now
                )
                dev_state["last_failure_at"] = None
                dev_state["failure_backoff_until"] = None
                dev_state["last_skip_reason"] = None
                dev_state["last_skip_at"] = None
                dev_state["next_retry_at"] = None
                dev_state["last_retry_reason"] = None
                dev_state["consecutive_retries"] = 0
            elif result.status == "cancelled":
                dev_state["next_retry_at"] = now + CANCELLED_COOLDOWN_SECONDS
                dev_state["last_retry_reason"] = "cancelled"
                dev_state["last_skip_reason"] = "Last backup was cancelled — cooling down"
                dev_state["last_skip_at"] = now
            elif result.status == "failed":
                dev_state["consecutive_retries"] = (
                    int(dev_state.get("consecutive_retries") or 0) + 1
                )
                err_code = result.error_code or "backup_failed"
                dev_state["last_failure_at"] = now
                dev_state["last_skip_at"] = now
                if err_code == "passcode_timeout":
                    retry_s = int(sched_cfg.get("passcode_retry_minutes", 15)) * 60
                    dev_state["next_retry_at"] = now + retry_s
                    dev_state["failure_backoff_until"] = None
                    dev_state["last_retry_reason"] = "passcode_timeout"
                    dev_state["last_skip_reason"] = "Passcode prompt timed out — retrying shortly"
                elif err_code == "device_unreachable":
                    retry_s = int(sched_cfg.get("unreachable_retry_minutes", 10)) * 60
                    dev_state["next_retry_at"] = now + retry_s
                    dev_state["failure_backoff_until"] = None
                    dev_state["last_retry_reason"] = "device_unreachable"
                    dev_state["last_skip_reason"] = "Device unreachable on Wi-Fi — retrying shortly"
                elif err_code == "pairing_expired":
                    dev_state["failure_backoff_until"] = now + PAIRING_EXPIRED_BACKOFF_SECONDS
                    dev_state["next_retry_at"] = None
                    dev_state["last_retry_reason"] = "pairing_expired"
                    dev_state["last_skip_reason"] = (
                        "Wi-Fi pairing expired — reconnect via USB to re-pair"
                    )
                else:
                    dev_state["failure_backoff_until"] = now + FAILURE_BACKOFF_SECONDS
                    dev_state["next_retry_at"] = None
                    dev_state["last_retry_reason"] = err_code
                    dev_state["last_skip_reason"] = f"Backup failed ({err_code}) — backing off"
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
            mono_now = float(self._mono_fn())

            with self._lock:
                if self._last_tick_wall is not None and self._last_tick_mono is not None:
                    wall_jump = (now - self._last_tick_wall) - (mono_now - self._last_tick_mono)
                    if wall_jump > WAKE_JUMP_THRESHOLD_SECONDS:
                        self._last_wake_detected_at = now
                        logger.info(
                            "Detected host wake/time jump of %.0fs; "
                            "evaluating due backups immediately",
                            wall_jump,
                        )
                self._last_tick_wall = now
                self._last_tick_mono = mono_now

                state_dirty = False
                for dev_name in sorted(devices):
                    devices_state = self._state.setdefault("devices", {})
                    if (
                        dev_name not in devices_state
                        or devices_state[dev_name].get("first_seen_at") is None
                    ):
                        self._ensure_device_state_locked(dev_name, now)
                        state_dirty = True
                    dev_state = self._ensure_device_state_locked(dev_name, now)
                    hist_ts = _parse_iso_ts(
                        (last_jobs.get(dev_name) or {}).get("last_succeeded_at")
                    )
                    cur_state_ts = dev_state.get("last_succeeded_at")
                    if hist_ts is not None and (
                        not isinstance(cur_state_ts, (int, float))
                        or isinstance(cur_state_ts, bool)
                        or hist_ts > float(cur_state_ts)
                    ):
                        dev_state["last_succeeded_at"] = hist_ts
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
                    with self._lock:
                        dev_state = self._ensure_device_state_locked(dev_name, now)
                        last_succeeded_ts = _effective_last_succeeded_ts(
                            dev_state, last_jobs.get(dev_name)
                        )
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
                if effective["window_enabled"] and not is_within_time_window(
                    local_dt, effective["window_start"], effective["window_end"]
                ):
                    continue

                with self._lock:
                    dev_state = self._ensure_device_state_locked(dev_name, now)
                    last_succeeded_ts = _effective_last_succeeded_ts(
                        dev_state, last_jobs.get(dev_name)
                    )
                    backoff_until = dev_state.get("failure_backoff_until")
                    next_retry_at = dev_state.get("next_retry_at")

                interval_seconds = float(effective["interval_hours"]) * 3600.0
                if last_succeeded_ts is not None and (now - last_succeeded_ts) < interval_seconds:
                    continue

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
                            if bat_status is None:
                                dev_state["next_retry_at"] = (
                                    now + int(effective["unreachable_retry_minutes"]) * 60
                                )
                                dev_state["last_retry_reason"] = "device_unreachable"
                            else:
                                dev_state["next_retry_at"] = now + BATTERY_SKIP_COOLDOWN_SECONDS
                                dev_state["last_retry_reason"] = "battery_guard"
                            self._persist_state_locked()
                            logger.info("Scheduled backup skipped for %s: %s", dev_name, reason)
                            continue
                        dev_state["last_skip_reason"] = None
                        dev_state["next_retry_at"] = None
                        dev_state["last_retry_reason"] = None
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
                    dev_state["last_retry_reason"] = None
                    self._persist_state_locked()
                break

            return self.get_status()

    def get_status(self) -> dict[str, Any]:
        """Return scheduler runtime status and per-device diagnostics for /api/settings."""
        now = float(self._now_fn())
        get_last_fn = getattr(self.manager, "get_last_job_by_device", None)
        last_jobs: dict[str, dict[str, Any]] = get_last_fn() if callable(get_last_fn) else {}
        get_status_fn = getattr(self.manager, "get_status", None)
        mgr_status: dict[str, Any] = get_status_fn() if callable(get_status_fn) else {}
        busy = bool(mgr_status.get("busy", False))

        with self._lock:
            sched_cfg = copy.deepcopy(
                self._settings.get("scheduler") or default_settings()["scheduler"]
            )
            running = bool(self._thread is not None and self._thread.is_alive())
            state_devices = self._state.get("devices") or {}
            all_names = sorted(set(self.config.devices) | set(state_devices))
            devices_copy: dict[str, dict[str, Any]] = {}
            for dev_name in all_names:
                raw_entry = state_devices.get(dev_name)
                item = dict(raw_entry) if isinstance(raw_entry, dict) else {}
                for ts_key in (
                    "last_succeeded_at",
                    "last_dispatched_at",
                    "last_skip_at",
                    "next_retry_at",
                    "last_failure_at",
                    "failure_backoff_until",
                    "last_overdue_alert_at",
                ):
                    item[f"{ts_key}_iso"] = _epoch_to_iso(item.get(ts_key))

                eff = _effective_device_scheduler(sched_cfg, dev_name)
                dev_enabled = bool(eff["enabled"])
                win_enabled = bool(eff["window_enabled"])
                win_start = str(eff["window_start"])
                win_end = str(eff["window_end"])
                tz_name = str(eff["timezone"])
                interval_hours = int(eff["interval_hours"])
                interval_seconds = float(interval_hours) * 3600.0
                battery_check_enabled = bool(eff["battery_guard_enabled"]) and (
                    int(eff["min_battery_percent"]) > 0 or bool(eff["require_charging"])
                )
                local_dt = datetime.fromtimestamp(now, tz=ZoneInfo(tz_name))
                in_active_window = (
                    True if not win_enabled else is_within_time_window(local_dt, win_start, win_end)
                )

                last_succeeded_ts = _effective_last_succeeded_ts(item, last_jobs.get(dev_name))
                if last_succeeded_ts is not None and not item.get("last_succeeded_at_iso"):
                    item["last_succeeded_at_iso"] = _epoch_to_iso(last_succeeded_ts)
                next_due_ts = (
                    (last_succeeded_ts + interval_seconds)
                    if last_succeeded_ts is not None
                    else None
                )
                is_overdue = bool(
                    dev_enabled
                    and (last_succeeded_ts is None or (now - last_succeeded_ts) >= interval_seconds)
                )

                raw_backoff = item.get("failure_backoff_until")
                backoff_until = (
                    float(raw_backoff)
                    if isinstance(raw_backoff, (int, float)) and not isinstance(raw_backoff, bool)
                    else None
                )
                raw_retry = item.get("next_retry_at")
                next_retry_at = (
                    float(raw_retry)
                    if isinstance(raw_retry, (int, float)) and not isinstance(raw_retry, bool)
                    else None
                )
                retry_reason = item.get("last_retry_reason")

                blocked_reason: str | None = None
                if dev_enabled:
                    if backoff_until is not None and backoff_until > now:
                        if retry_reason == "pairing_expired":
                            blocked_reason = "pairing_expired"
                        else:
                            blocked_reason = "failure_backoff"
                    elif next_retry_at is not None and next_retry_at > now:
                        blocked_reason = str(retry_reason or "retry_cooldown")
                    elif is_overdue and win_enabled and not in_active_window:
                        blocked_reason = "outside_window"
                    elif is_overdue and busy:
                        blocked_reason = "worker_busy"

                next_trigger_ts: float | None = None
                if dev_enabled and blocked_reason != "pairing_expired":
                    earliest = now if is_overdue else (next_due_ts if next_due_ts else now)
                    if backoff_until is not None and backoff_until > earliest:
                        earliest = backoff_until
                    if next_retry_at is not None and next_retry_at > earliest:
                        earliest = next_retry_at
                    if win_enabled:
                        earliest = next_window_open_ts(earliest, win_start, win_end, tz_name)
                    next_trigger_ts = earliest

                item["schedule_enabled"] = dev_enabled
                item["window_enabled"] = win_enabled
                item["window_start"] = win_start
                item["window_end"] = win_end
                item["timezone"] = tz_name
                item["interval_hours"] = interval_hours
                item["battery_check_enabled"] = battery_check_enabled
                item["in_active_window"] = in_active_window
                item["is_overdue"] = is_overdue
                item["next_due_at_iso"] = _epoch_to_iso(next_due_ts)
                item["blocked_reason"] = blocked_reason
                item["next_trigger_at_iso"] = _epoch_to_iso(next_trigger_ts)
                devices_copy[dev_name] = item

        return {
            "enabled": bool(sched_cfg.get("enabled", False)),
            "running": running,
            "timezone": sched_cfg.get("timezone", "America/Los_Angeles"),
            "window_enabled": bool(sched_cfg.get("window_enabled", True)),
            "window_start": sched_cfg.get("window_start", "09:00"),
            "window_end": sched_cfg.get("window_end", "22:30"),
            "interval_hours": sched_cfg.get("interval_hours", 24),
            "passcode_retry_minutes": int(sched_cfg.get("passcode_retry_minutes", 15)),
            "unreachable_retry_minutes": int(sched_cfg.get("unreachable_retry_minutes", 10)),
            "battery_guard_enabled": bool(sched_cfg.get("battery_guard_enabled", True)),
            "min_battery_percent": sched_cfg.get("min_battery_percent", 20),
            "require_charging": bool(sched_cfg.get("require_charging", False)),
            "last_wake_detected_at_iso": _epoch_to_iso(self._last_wake_detected_at),
            "devices": devices_copy,
        }
