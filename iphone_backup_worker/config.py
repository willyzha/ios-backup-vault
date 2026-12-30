"""Configuration, secret management, device validation, and cross-process locking."""

from __future__ import annotations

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
from typing import Iterator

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
