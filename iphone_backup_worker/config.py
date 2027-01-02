"""Configuration, secret management, device validation, and cross-process locking."""

from __future__ import annotations

import copy
import errno
import fcntl
import json
import logging
import os
import re
import shutil
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

DEVICE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class ConfigError(ValueError):
    """Raised when configuration or secrets are missing or invalid."""


class JobLockError(RuntimeError):
    """Raised when the cross-process job lock is already held."""


def validate_device_name(name: str) -> str:
    """Validate a configured or requested device name against strict safe characters."""
    if not isinstance(name, str) or ".." in name or not DEVICE_NAME_RE.fullmatch(name):
        raise ValueError(
            "Invalid device name: must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ "
            "and must not contain '..'."
        )
    return name


def clamp_passcode_wait_timeout(value: int, default: int = 300) -> int:
    """Validate and clamp passcode_wait_timeout to [30, 1800] seconds."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("passcode_wait_timeout must be an integer")
    if value < 30:
        return 30
    if value > 1800:
        return 1800
    return value


@dataclass(slots=True)
class DeviceConfig:
    """Configured iOS device entry."""

    name: str
    udid: str
    ip: str | None = None
    encryption_enabled: bool = False

    def __post_init__(self) -> None:
        self.name = validate_device_name(self.name)
        self.udid = self.udid.strip()
        if not self.udid:
            raise ValueError(f"Device '{self.name}' must have a non-empty UDID")
        if self.ip is not None:
            stripped = self.ip.strip()
            self.ip = stripped if stripped else None
        self.encryption_enabled = bool(self.encryption_enabled)


@dataclass(slots=True)
class WorkerConfig:
    """Runtime configuration for iphone-backup-worker."""

    config_dir: Path = Path("/config")
    backup_root: Path = Path("/mnt/user/backups/iphone")
    inhibit_file: Path = Path("/var/run/sleep.wake.manager/inhibit")
    restic_password_file: Path = Path("/config/secrets/restic.pass")
    worker_host: str = "0.0.0.0"
    worker_port: int = 9872
    worker_auth_token: str = ""
    bypass_local_auth: bool = False
    devices: dict[str, DeviceConfig] = field(default_factory=dict)
    puid: int = 99
    pgid: int = 100
    passcode_wait_timeout: int = 300
    job_hard_timeout: int = 5400
    inhibit_ttl_seconds: int = 1800
    inhibit_refresh_seconds: int = 60
    restic_keep_daily: int = 7
    restic_keep_weekly: int = 4
    restic_keep_monthly: int = 12
    restic_keep_yearly: int = 3

    @property
    def secrets_dir(self) -> Path:
        return self.config_dir / "secrets"

    @property
    def devices_json_path(self) -> Path:
        return self.config_dir / "devices.json"

    @property
    def history_json_path(self) -> Path:
        return self.config_dir / "history.json"

    @property
    def settings_json_path(self) -> Path:
        return self.config_dir / "settings.json"

    @property
    def scheduler_state_json_path(self) -> Path:
        return self.config_dir / "scheduler_state.json"

    @property
    def job_lock_path(self) -> Path:
        return self.config_dir / ".job.lock"

    @property
    def lockdown_dir(self) -> Path:
        return self.config_dir / "lockdown"

    @property
    def home_dir(self) -> Path:
        env_home = os.environ.get("HOME", "").strip()
        return Path(env_home) if env_home else (self.config_dir / "home")

    def device_pass_path(self, device_name: str) -> Path:
        safe_name = validate_device_name(device_name)
        return self.secrets_dir / f"{safe_name}.pass"

    def device_backup_root(self, device_name: str) -> Path:
        safe_name = validate_device_name(device_name)
        return self.backup_root / safe_name

    def configured_device_names(self) -> list[str]:
        return sorted(self.devices.keys())

    @classmethod
    def from_env(cls, environ: dict[str, str] | None = None) -> WorkerConfig:
        env = environ if environ is not None else os.environ
        config_dir = Path(env.get("CONFIG_DIR", "/config"))
        backup_root = Path(env.get("BACKUP_ROOT", "/mnt/user/backups/iphone"))
        inhibit_file = Path(env.get("INHIBIT_FILE", "/var/run/sleep.wake.manager/inhibit"))
        default_restic_pass = config_dir / "secrets" / "restic.pass"
        restic_password_file = Path(env.get("RESTIC_PASSWORD_FILE", str(default_restic_pass)))

        devices_json_path = config_dir / "devices.json"
        devices: dict[str, DeviceConfig] = {}
        if devices_json_path.exists():
            devices.update(load_devices_json(devices_json_path))

        raw_devices = env.get("DEVICES", "").strip()
        if raw_devices:
            for name, dev in parse_devices_env(raw_devices).items():
                existing = devices.get(name)
                if existing is not None and existing.udid == dev.udid:
                    dev = DeviceConfig(
                        name=name,
                        udid=dev.udid,
                        ip=dev.ip if dev.ip is not None else existing.ip,
                        encryption_enabled=existing.encryption_enabled,
                    )
                devices[name] = dev

        return cls(
            config_dir=config_dir,
            backup_root=backup_root,
            inhibit_file=inhibit_file,
            restic_password_file=restic_password_file,
            worker_host=env.get("WORKER_HOST", "0.0.0.0"),
            worker_port=_env_int(env, "WORKER_PORT", 9872),
            worker_auth_token=env.get("WORKER_AUTH_TOKEN", ""),
            bypass_local_auth=_env_bool(env, "BYPASS_LOCAL_AUTH", False),
            devices=devices,
            puid=_env_int(env, "PUID", 99),
            pgid=_env_int(env, "PGID", 100),
            passcode_wait_timeout=_env_int(env, "PASSCODE_WAIT_TIMEOUT", 300),
            job_hard_timeout=_env_int(env, "JOB_HARD_TIMEOUT", 5400),
            inhibit_ttl_seconds=_env_int(env, "INHIBIT_TTL_SECONDS", 1800),
            inhibit_refresh_seconds=_env_int(env, "INHIBIT_REFRESH_SECONDS", 60),
            restic_keep_daily=_env_int(env, "RESTIC_KEEP_DAILY", 7),
            restic_keep_weekly=_env_int(env, "RESTIC_KEEP_WEEKLY", 4),
            restic_keep_monthly=_env_int(env, "RESTIC_KEEP_MONTHLY", 12),
            restic_keep_yearly=_env_int(env, "RESTIC_KEEP_YEARLY", 3),
        )


def _env_int(env: dict[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        return int(str(raw).strip())
    except ValueError as exc:
        raise ConfigError(f"Invalid integer for {key}: {raw!r}") from exc


def _env_bool(env: dict[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or not str(raw).strip():
        return default
    val = str(raw).strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"Invalid boolean for {key}: {raw!r}")


def parse_devices_env(raw: str) -> dict[str, DeviceConfig]:
    """Parse DEVICES env string: 'name=udid[@ip],name2=udid2'."""
    parsed: dict[str, DeviceConfig] = {}
    for entry in raw.split(","):
        item = entry.strip()
        if not item:
            continue
        if "=" not in item:
            raise ConfigError(f"Invalid DEVICES entry {item!r}: expected 'name=udid[@ip]'")
        name_part, target_part = item.split("=", 1)
        name = validate_device_name(name_part.strip())
        target = target_part.strip()
        if "@" in target:
            udid, ip = target.split("@", 1)
        else:
            udid, ip = target, None
        parsed[name] = DeviceConfig(name=name, udid=udid, ip=ip)
    return parsed


def load_devices_json(path: Path) -> dict[str, DeviceConfig]:
    """Load device mappings from /config/devices.json."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Failed to load {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Invalid {path}: root JSON value must be an object")

    parsed: dict[str, DeviceConfig] = {}
    for name, value in data.items():
        safe_name = validate_device_name(name)
        if isinstance(value, str):
            parsed[safe_name] = DeviceConfig(name=safe_name, udid=value)
        elif isinstance(value, dict):
            udid = value.get("udid")
            if not isinstance(udid, str) or not udid.strip():
                raise ConfigError(f"Device '{safe_name}' in {path} missing string 'udid'")
            ip = value.get("ip")
            if ip is not None and not isinstance(ip, str):
                raise ConfigError(f"Device '{safe_name}' in {path} has non-string 'ip'")
            enc = value.get("encryption_enabled", False)
            if not isinstance(enc, bool):
                raise ConfigError(
                    f"Device '{safe_name}' in {path} has non-boolean 'encryption_enabled'"
                )
            parsed[safe_name] = DeviceConfig(
                name=safe_name,
                udid=udid,
                ip=ip,
                encryption_enabled=enc,
            )
        else:
            raise ConfigError(f"Device '{safe_name}' in {path} must be object or UDID string")
    return parsed


def save_devices_json(path: Path, devices: dict[str, DeviceConfig]) -> None:
    """Atomically write device mappings to /config/devices.json."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, dict[str, object]] = {}
    for name in sorted(devices):
        dev = devices[name]
        entry: dict[str, object] = {"udid": dev.udid}
        if dev.ip:
            entry["ip"] = dev.ip
        if dev.encryption_enabled:
            entry["encryption_enabled"] = True
        payload[dev.name] = entry

    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, path)


def cleanup_legacy_plaintext(config: WorkerConfig) -> dict[str, int]:
    """Delete legacy stored device passwords and unencrypted iMessage HTML archives.

    Always preserves ``config.restic_password_file`` and all encrypted ``latest/``
    and ``restic-repo/`` directories.
    """
    pass_removed = 0
    archive_removed = 0

    restic_resolved: Path | None = None
    try:
        restic_resolved = config.restic_password_file.resolve()
    except OSError:
        restic_resolved = config.restic_password_file

    secrets_dir = config.secrets_dir
    if secrets_dir.is_dir():
        for entry in sorted(secrets_dir.glob("*.pass")):
            try:
                if entry.resolve() == restic_resolved:
                    continue
            except OSError:
                if entry.name == config.restic_password_file.name:
                    continue
            if entry.is_file() or entry.is_symlink():
                try:
                    entry.unlink()
                    pass_removed += 1
                    logger.info("Removed legacy stored device password file: %s", entry)
                except OSError as exc:
                    logger.warning("Failed removing legacy password file %s: %s", entry, exc)

    backup_root = config.backup_root
    if backup_root.is_dir():
        for dev_dir in sorted(backup_root.iterdir()):
            if not dev_dir.is_dir():
                continue
            for child in sorted(dev_dir.iterdir()):
                name = child.name
                is_legacy_archive = (
                    name == "imessage-archive"
                    or name.startswith("imessage-archive.staging.")
                    or name.startswith("imessage-archive.old.")
                )
                if not is_legacy_archive:
                    continue
                try:
                    if child.is_symlink() or child.is_file():
                        child.unlink()
                    else:
                        shutil.rmtree(child)
                    archive_removed += 1
                    logger.info("Removed legacy unencrypted archive path: %s", child)
                except OSError as exc:
                    logger.warning("Failed removing legacy archive %s: %s", child, exc)

    return {
        "pass_files_removed": pass_removed,
        "archive_dirs_removed": archive_removed,
    }


def read_device_passcode(config: WorkerConfig, device_name: str) -> str:
    """Read the per-device backup encryption password from /config/secrets/<device>.pass."""
    pass_path = config.device_pass_path(device_name)
    if not pass_path.is_file():
        raise ConfigError(f"Missing device backup password file: {pass_path}")
    raw = pass_path.read_text(encoding="utf-8")
    password = raw.rstrip("\r\n")
    if not password:
        raise ConfigError(f"Device backup password file is empty: {pass_path}")
    return password


def read_restic_password_file(config: WorkerConfig) -> Path:
    """Verify restic password file exists and is non-empty, returning its Path."""
    pass_path = config.restic_password_file
    if not pass_path.is_file():
        raise ConfigError(f"Missing restic password file: {pass_path}")
    if not pass_path.read_text(encoding="utf-8").strip():
        raise ConfigError(f"Restic password file is empty: {pass_path}")
    return pass_path


def write_secret_file(path: Path, secret: str) -> None:
    """Atomically write a secret file with 0600 permissions inside a 0700 directory."""
    if not secret:
        raise ValueError("Secret content cannot be empty")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(secret.rstrip("\r\n") + "\n")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class JobFileLock:
    """Non-blocking cross-process advisory flock on /config/.job.lock."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fd: int | None = None

    def acquire(self) -> bool:
        if self._fd is not None:
            return True
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                return False
            raise
        self._fd = fd
        return True

    def write_metadata(self, metadata: dict[str, str]) -> None:
        if self._fd is None:
            return
        try:
            os.lseek(self._fd, 0, os.SEEK_SET)
            os.ftruncate(self._fd, 0)
            payload = json.dumps(metadata).encode("utf-8")
            os.write(self._fd, payload)
        except OSError:
            pass

    def read_metadata(self) -> dict[str, str]:
        try:
            raw = self.lock_path.read_text(encoding="utf-8").strip()
            if raw:
                data = json.loads(raw)
                if isinstance(data, dict):
                    return {str(k): str(v) for k, v in data.items()}
        except (OSError, json.JSONDecodeError):
            pass
        return {}

    def release(self) -> None:
        fd = self._fd
        if fd is None:
            return
        self._fd = None
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
        except OSError:
            pass
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


@contextmanager
def acquire_job_lock(
    lock_path: Path, metadata: dict[str, str] | None = None
) -> Iterator[JobFileLock]:
    """Acquire cross-process job lock or raise JobLockError."""
    lock = JobFileLock(lock_path)
    if not lock.acquire():
        holder = lock.read_metadata()
        detail = f" (held by {holder})" if holder else ""
        raise JobLockError(f"Another backup/export job is already running{detail}")
    try:
        if metadata:
            lock.write_metadata(metadata)
        yield lock
    finally:
        lock.release()


# ---------------------------------------------------------------------------
# Settings & secret-safe redaction helpers (/config/settings.json)
# ---------------------------------------------------------------------------

SECRET_FIELDS: tuple[str, ...] = (
    "discord_webhook_url",
    "telegram_bot_token",
    "ntfy_url",
    "ntfy_token",
    "generic_webhook_secret",
    "generic_webhook_url",
)

URL_SECRET_FIELDS: tuple[str, ...] = (
    "discord_webhook_url",
    "ntfy_url",
    "generic_webhook_url",
)

NOTIFICATION_PROVIDERS: tuple[str, ...] = (
    "none",
    "discord",
    "telegram",
    "ntfy",
    "generic",
)

NOTIFICATION_EVENTS: tuple[str, ...] = (
    "success",
    "failure",
    "pairing_expired",
    "overdue",
)

_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")

DEFAULT_SETTINGS: dict[str, Any] = {
    "scheduler": {
        "enabled": False,
        "interval_hours": 24,
        "window_enabled": True,
        "window_start": "09:00",
        "window_end": "22:30",
        "timezone": "America/Los_Angeles",
        "battery_guard_enabled": True,
        "min_battery_percent": 20,
        "require_charging": False,
        "passcode_wait_timeout": 300,
        "passcode_retry_minutes": 15,
        "unreachable_retry_minutes": 10,
        "per_device": {},
    },
    "notifications": {
        "enabled": False,
        "provider": "none",
        "discord_webhook_url": "",
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "ntfy_url": "",
        "ntfy_token": "",
        "generic_webhook_url": "",
        "generic_webhook_secret": "",
        "overdue_days": 7,
        "events": {
            "success": True,
            "failure": True,
            "pairing_expired": True,
            "overdue": True,
        },
    },
}


def default_settings() -> dict[str, Any]:
    """Return a fresh deep copy of DEFAULT_SETTINGS with TZ env fallback."""
    data = copy.deepcopy(DEFAULT_SETTINGS)
    env_tz = os.environ.get("TZ", "").strip()
    if env_tz:
        try:
            ZoneInfo(env_tz)
            data["scheduler"]["timezone"] = env_tz
        except (ZoneInfoNotFoundError, ValueError, KeyError):
            pass
    return data


def validate_timezone(tz_name: object) -> str:
    """Validate an IANA timezone name via zoneinfo.ZoneInfo."""
    if not isinstance(tz_name, str) or not tz_name.strip():
        raise ValueError("scheduler.timezone must be a non-empty IANA timezone string")
    clean = tz_name.strip()
    try:
        ZoneInfo(clean)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValueError(f"Invalid IANA timezone: {clean!r}") from exc
    return clean


def validate_hhmm(value: object, field_name: str = "window") -> str:
    """Validate a 24-hour 'HH:MM' time window string (00:00-23:59)."""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a 'HH:MM' string")
    clean = value.strip()
    if not _HHMM_RE.fullmatch(clean):
        raise ValueError(f"{field_name} must be in 24-hour 'HH:MM' format (00:00-23:59)")
    return clean


def validate_http_url(url: object, field_name: str = "url") -> str:
    """Validate that non-empty URL uses http:// or https:// with a non-empty host."""
    if not isinstance(url, str):
        raise ValueError(f"{field_name} must be a string")
    clean = url.strip()
    if not clean:
        return ""
    if any(ch.isspace() for ch in clean):
        raise ValueError(f"{field_name} must not contain whitespace")
    parsed = urlsplit(clean)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError(f"{field_name} must use http:// or https:// scheme")
    if not parsed.netloc or not parsed.hostname:
        raise ValueError(f"{field_name} must include a non-empty hostname")
    return clean


def _clamp_int(value: object, minimum: int, maximum: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer")
    return max(minimum, min(maximum, value))


def _clamp_overdue_days(value: object) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("notifications.overdue_days must be a number")
    if value != value:  # NaN check
        raise ValueError("notifications.overdue_days must be a finite number")
    clamped = max(1.0, min(365.0, float(value)))
    if clamped.is_integer():
        return int(clamped)
    return round(clamped, 2)


def _require_bool(value: object, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field_name} must be a boolean")
    return value


def mask_secret(value: str, is_url: bool = False) -> str:
    """Return a masked display string preserving only non-sensitive prefix/suffix."""
    if not value:
        return ""
    suffix = value[-4:] if len(value) >= 4 else ""
    if is_url:
        try:
            parsed = urlsplit(value)
            scheme = parsed.scheme.lower() or "https"
            host = parsed.hostname or ""
            if ":" in host:
                host = f"[{host}]"
            port = f":{parsed.port}" if parsed.port else ""
            if host:
                return f"{scheme}://{host}{port}/••••{suffix}"
        except ValueError:
            pass
    return f"••••{suffix}"


def _is_masked_sentinel(incoming: str, existing: str, is_url: bool) -> bool:
    if incoming.startswith("••••"):
        return True
    if is_url and "/••••" in incoming:
        return True
    if existing and incoming == mask_secret(existing, is_url=is_url):
        return True
    return False


def _normalize_per_device_entry(
    dev_name: str,
    entry: object,
    base_scheduler: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise ValueError(f"scheduler.per_device['{dev_name}'] must be an object")
    enabled = _require_bool(
        entry.get("enabled", True),
        f"scheduler.per_device['{dev_name}'].enabled",
    )
    interval_hours = _clamp_int(
        entry.get("interval_hours", base_scheduler["interval_hours"]),
        1,
        720,
        f"scheduler.per_device['{dev_name}'].interval_hours",
    )
    window_start = validate_hhmm(
        entry.get("window_start", base_scheduler["window_start"]),
        f"scheduler.per_device['{dev_name}'].window_start",
    )
    window_end = validate_hhmm(
        entry.get("window_end", base_scheduler["window_end"]),
        f"scheduler.per_device['{dev_name}'].window_end",
    )
    min_battery = _clamp_int(
        entry.get("min_battery_percent", base_scheduler["min_battery_percent"]),
        0,
        100,
        f"scheduler.per_device['{dev_name}'].min_battery_percent",
    )
    require_charging = _require_bool(
        entry.get("require_charging", base_scheduler["require_charging"]),
        f"scheduler.per_device['{dev_name}'].require_charging",
    )
    window_enabled = _require_bool(
        entry.get("window_enabled", base_scheduler["window_enabled"]),
        f"scheduler.per_device['{dev_name}'].window_enabled",
    )
    return {
        "enabled": enabled,
        "interval_hours": interval_hours,
        "window_enabled": window_enabled,
        "window_start": window_start,
        "window_end": window_end,
        "min_battery_percent": min_battery,
        "require_charging": require_charging,
    }


def merge_settings_update(
    existing: dict[str, Any],
    incoming: dict[str, Any],
) -> dict[str, Any]:
    """Validate and merge incoming settings onto existing settings, preserving stored secrets."""
    if not isinstance(existing, dict):
        raise ValueError("existing settings must be an object")
    if not isinstance(incoming, dict):
        raise ValueError("settings payload must be an object")

    base = default_settings()
    ex_sched = existing.get("scheduler")
    if isinstance(ex_sched, dict):
        for key in (
            "enabled",
            "interval_hours",
            "window_enabled",
            "window_start",
            "window_end",
            "timezone",
            "battery_guard_enabled",
            "min_battery_percent",
            "require_charging",
            "passcode_wait_timeout",
            "passcode_retry_minutes",
            "unreachable_retry_minutes",
            "per_device",
        ):
            if key in ex_sched:
                base["scheduler"][key] = copy.deepcopy(ex_sched[key])

    ex_notif = existing.get("notifications")
    if isinstance(ex_notif, dict):
        for key in (
            "enabled",
            "provider",
            "discord_webhook_url",
            "telegram_bot_token",
            "telegram_chat_id",
            "ntfy_url",
            "ntfy_token",
            "generic_webhook_url",
            "generic_webhook_secret",
            "overdue_days",
        ):
            if key in ex_notif:
                base["notifications"][key] = ex_notif[key]
        ex_events = ex_notif.get("events")
        if isinstance(ex_events, dict):
            for ev in NOTIFICATION_EVENTS:
                if ev in ex_events and isinstance(ex_events[ev], bool):
                    base["notifications"]["events"][ev] = ex_events[ev]

    inc_sched = incoming.get("scheduler")
    if inc_sched is not None:
        if not isinstance(inc_sched, dict):
            raise ValueError("scheduler must be an object")
        sched = base["scheduler"]
        if "enabled" in inc_sched:
            sched["enabled"] = _require_bool(inc_sched["enabled"], "scheduler.enabled")
        if "interval_hours" in inc_sched:
            sched["interval_hours"] = _clamp_int(
                inc_sched["interval_hours"], 1, 720, "scheduler.interval_hours"
            )
        if "window_enabled" in inc_sched:
            sched["window_enabled"] = _require_bool(
                inc_sched["window_enabled"], "scheduler.window_enabled"
            )
        if "window_start" in inc_sched:
            sched["window_start"] = validate_hhmm(
                inc_sched["window_start"], "scheduler.window_start"
            )
        if "window_end" in inc_sched:
            sched["window_end"] = validate_hhmm(inc_sched["window_end"], "scheduler.window_end")
        if "timezone" in inc_sched:
            sched["timezone"] = validate_timezone(inc_sched["timezone"])
        if "battery_guard_enabled" in inc_sched:
            sched["battery_guard_enabled"] = _require_bool(
                inc_sched["battery_guard_enabled"], "scheduler.battery_guard_enabled"
            )
        if "min_battery_percent" in inc_sched:
            sched["min_battery_percent"] = _clamp_int(
                inc_sched["min_battery_percent"], 0, 100, "scheduler.min_battery_percent"
            )
        if "require_charging" in inc_sched:
            sched["require_charging"] = _require_bool(
                inc_sched["require_charging"], "scheduler.require_charging"
            )
        if "passcode_wait_timeout" in inc_sched:
            sched["passcode_wait_timeout"] = clamp_passcode_wait_timeout(
                inc_sched["passcode_wait_timeout"]
            )
        if "passcode_retry_minutes" in inc_sched:
            sched["passcode_retry_minutes"] = _clamp_int(
                inc_sched["passcode_retry_minutes"],
                2,
                180,
                "scheduler.passcode_retry_minutes",
            )
        if "unreachable_retry_minutes" in inc_sched:
            sched["unreachable_retry_minutes"] = _clamp_int(
                inc_sched["unreachable_retry_minutes"],
                2,
                180,
                "scheduler.unreachable_retry_minutes",
            )
        if "per_device" in inc_sched:
            raw_per_dev = inc_sched["per_device"]
            if not isinstance(raw_per_dev, dict):
                raise ValueError("scheduler.per_device must be an object")
            sched["per_device"] = raw_per_dev

    # Normalize & validate full scheduler section (including existing per_device entries)
    sched = base["scheduler"]
    sched["enabled"] = _require_bool(sched["enabled"], "scheduler.enabled")
    sched["interval_hours"] = _clamp_int(
        sched["interval_hours"], 1, 720, "scheduler.interval_hours"
    )
    sched["window_enabled"] = _require_bool(sched["window_enabled"], "scheduler.window_enabled")
    sched["window_start"] = validate_hhmm(sched["window_start"], "scheduler.window_start")
    sched["window_end"] = validate_hhmm(sched["window_end"], "scheduler.window_end")
    sched["timezone"] = validate_timezone(sched["timezone"])
    sched["battery_guard_enabled"] = _require_bool(
        sched["battery_guard_enabled"], "scheduler.battery_guard_enabled"
    )
    sched["min_battery_percent"] = _clamp_int(
        sched["min_battery_percent"], 0, 100, "scheduler.min_battery_percent"
    )
    sched["require_charging"] = _require_bool(
        sched["require_charging"], "scheduler.require_charging"
    )
    sched["passcode_wait_timeout"] = clamp_passcode_wait_timeout(sched["passcode_wait_timeout"])
    sched["passcode_retry_minutes"] = _clamp_int(
        sched["passcode_retry_minutes"],
        2,
        180,
        "scheduler.passcode_retry_minutes",
    )
    sched["unreachable_retry_minutes"] = _clamp_int(
        sched["unreachable_retry_minutes"],
        2,
        180,
        "scheduler.unreachable_retry_minutes",
    )

    raw_per_device = sched.get("per_device") or {}
    if not isinstance(raw_per_device, dict):
        raise ValueError("scheduler.per_device must be an object")
    normalized_per_device: dict[str, dict[str, Any]] = {}
    for dev_name, dev_entry in sorted(raw_per_device.items()):
        safe_dev = validate_device_name(dev_name)
        normalized_per_device[safe_dev] = _normalize_per_device_entry(safe_dev, dev_entry, sched)
    sched["per_device"] = normalized_per_device

    inc_notif = incoming.get("notifications")
    notif = base["notifications"]
    if inc_notif is not None:
        if not isinstance(inc_notif, dict):
            raise ValueError("notifications must be an object")
        if "enabled" in inc_notif:
            notif["enabled"] = _require_bool(inc_notif["enabled"], "notifications.enabled")
        if "provider" in inc_notif:
            raw_prov = inc_notif["provider"]
            if not isinstance(raw_prov, str) or raw_prov.strip() not in NOTIFICATION_PROVIDERS:
                raise ValueError(f"notifications.provider must be one of {NOTIFICATION_PROVIDERS}")
            notif["provider"] = raw_prov.strip()
        if "telegram_chat_id" in inc_notif:
            chat_id = inc_notif["telegram_chat_id"]
            if not isinstance(chat_id, str):
                raise ValueError("notifications.telegram_chat_id must be a string")
            notif["telegram_chat_id"] = chat_id.strip()
        if "overdue_days" in inc_notif:
            notif["overdue_days"] = _clamp_overdue_days(inc_notif["overdue_days"])
        if "events" in inc_notif:
            inc_events = inc_notif["events"]
            if not isinstance(inc_events, dict):
                raise ValueError("notifications.events must be an object")
            for ev in NOTIFICATION_EVENTS:
                if ev in inc_events:
                    notif["events"][ev] = _require_bool(
                        inc_events[ev], f"notifications.events.{ev}"
                    )

        for field_name in SECRET_FIELDS:
            existing_val = str(notif.get(field_name) or "")
            is_url = field_name in URL_SECRET_FIELDS
            if inc_notif.get(f"clear_{field_name}") is True:
                notif[field_name] = ""
                continue
            if field_name not in inc_notif or inc_notif[field_name] is None:
                continue
            raw_val = inc_notif[field_name]
            if not isinstance(raw_val, str):
                raise ValueError(f"notifications.{field_name} must be a string")
            stripped = raw_val.strip()
            if stripped == "":
                if inc_notif.get(f"keep_{field_name}") is False:
                    notif[field_name] = ""
                else:
                    notif[field_name] = existing_val
                continue
            if _is_masked_sentinel(stripped, existing_val, is_url=is_url):
                notif[field_name] = existing_val
                continue
            if is_url:
                notif[field_name] = validate_http_url(stripped, f"notifications.{field_name}")
            else:
                notif[field_name] = stripped

    # Final validation of notifications section
    notif["enabled"] = _require_bool(notif["enabled"], "notifications.enabled")
    if not isinstance(notif["provider"], str) or notif["provider"] not in NOTIFICATION_PROVIDERS:
        raise ValueError(f"notifications.provider must be one of {NOTIFICATION_PROVIDERS}")
    if not isinstance(notif["telegram_chat_id"], str):
        raise ValueError("notifications.telegram_chat_id must be a string")
    notif["overdue_days"] = _clamp_overdue_days(notif["overdue_days"])
    for url_field in URL_SECRET_FIELDS:
        val = str(notif.get(url_field) or "").strip()
        notif[url_field] = validate_http_url(val, f"notifications.{url_field}") if val else ""
    for tok_field in ("telegram_bot_token", "ntfy_token", "generic_webhook_secret"):
        val = notif.get(tok_field) or ""
        if not isinstance(val, str):
            raise ValueError(f"notifications.{tok_field} must be a string")
        notif[tok_field] = val.strip()

    return base


def redact_settings(data: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of settings with all webhook/token secrets masked."""
    redacted = merge_settings_update(default_settings(), data)
    notif = redacted["notifications"]
    for field_name in SECRET_FIELDS:
        raw = str(notif.get(field_name) or "")
        is_url = field_name in URL_SECRET_FIELDS
        notif[field_name] = mask_secret(raw, is_url=is_url)
        notif[f"has_{field_name}"] = bool(raw)
    return redacted


def load_settings(cfg: WorkerConfig) -> dict[str, Any]:
    """Load and normalize /config/settings.json, returning defaults if absent."""
    path = cfg.settings_json_path
    if not path.is_file():
        return default_settings()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Failed to load {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"Invalid {path}: root JSON value must be an object")
    try:
        return merge_settings_update(default_settings(), raw)
    except ValueError as exc:
        raise ConfigError(f"Invalid settings in {path}: {exc}") from exc


def save_settings(cfg: WorkerConfig, data: dict[str, Any]) -> dict[str, Any]:
    """Validate and atomically save /config/settings.json with 0600 permissions.

    Does NOT chmod cfg.config_dir itself so host-mounted /config permissions stay intact.
    """
    normalized = merge_settings_update(default_settings(), data)
    path = cfg.settings_json_path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{os.urandom(4).hex()}")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(normalized, indent=2) + "\n")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return normalized
