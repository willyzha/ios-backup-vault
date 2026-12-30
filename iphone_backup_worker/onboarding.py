"""Shared USB onboarding, device registry, and secret management helpers."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import os
import plistlib
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from iphone_backup_worker.config import (
    ConfigError,
    DeviceConfig,
    WorkerConfig,
    load_devices_json,
    read_restic_password_file,
    save_devices_json,
    validate_device_name,
    write_secret_file,
)
from iphone_backup_worker.runner import chown_recursive, compute_dir_size, has_existing_backup

logger = logging.getLogger(__name__)

_SIZE_CACHE_LOCK = threading.Lock()
_SIZE_CACHE: dict[Path, int] = {}
_SIZE_SCAN_IN_FLIGHT: set[Path] = set()
_LOCKED_DEVICE_PATTERNS = ("password protected", "passwordprotected", "passwordrequired")


def set_device_size_cache(latest_dir: Path, size_bytes: int) -> None:
    """Store a known backup directory size directly in the in-memory cache."""
    with _SIZE_CACHE_LOCK:
        _SIZE_CACHE[latest_dir] = max(0, int(size_bytes))


def invalidate_device_size_cache(latest_dir: Path | None = None) -> None:
    """Clear cached backup directory size for one device or all devices."""
    with _SIZE_CACHE_LOCK:
        if latest_dir is None:
            _SIZE_CACHE.clear()
        else:
            _SIZE_CACHE.pop(latest_dir, None)


def _schedule_dir_size_scan(latest_dir: Path) -> None:
    with _SIZE_CACHE_LOCK:
        if latest_dir in _SIZE_SCAN_IN_FLIGHT:
            return
        _SIZE_SCAN_IN_FLIGHT.add(latest_dir)

    def _scan() -> None:
        try:
            size = compute_dir_size(latest_dir)
            with _SIZE_CACHE_LOCK:
                _SIZE_CACHE[latest_dir] = size
        except Exception as exc:
            logger.debug("Background size scan failed for %s: %s", latest_dir, exc)
        finally:
            with _SIZE_CACHE_LOCK:
                _SIZE_SCAN_IN_FLIGHT.discard(latest_dir)

    threading.Thread(
        target=_scan,
        name=f"size-scan-{latest_dir.parent.name}",
        daemon=True,
    ).start()


def _cached_dir_size(
    latest_dir: Path,
    skip_walk: bool = False,
    persisted_bytes: int | None = None,
) -> tuple[int, bool]:
    """Return (bytes, size_pending) without blocking the HTTP request thread."""
    if not latest_dir.is_dir():
        invalidate_device_size_cache(latest_dir)
        return (0, False)
    with _SIZE_CACHE_LOCK:
        cached = _SIZE_CACHE.get(latest_dir)
    if cached is not None:
        return (cached, False)
    if persisted_bytes is not None and persisted_bytes > 0:
        size_val = int(persisted_bytes)
        with _SIZE_CACHE_LOCK:
            _SIZE_CACHE[latest_dir] = size_val
        return (size_val, False)
    if skip_walk:
        return (0, True)
    _schedule_dir_size_scan(latest_dir)
    return (0, True)


class OnboardingError(RuntimeError):
    """Raised when USB pairing, encryption setup, or device management fails."""


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


async def _close_maybe_async(obj: Any) -> None:
    if obj is None:
        return
    aclose = getattr(obj, "aclose", None)
    if callable(aclose):
        await _maybe_await(aclose())
        return
    close = getattr(obj, "close", None)
    if callable(close):
        await _maybe_await(close())


async def _open_resource(stack: contextlib.AsyncExitStack, obj: Any) -> Any:
    if obj is None:
        return None
    if hasattr(obj, "__aenter__") and hasattr(obj, "__aexit__"):
        return await stack.enter_async_context(obj)
    if hasattr(obj, "__enter__") and hasattr(obj, "__exit__"):
        return stack.enter_context(obj)
    connect = getattr(obj, "connect", None)
    if callable(connect):
        await _maybe_await(connect())
    stack.push_async_callback(_close_maybe_async, obj)
    return obj


def _has_apple_ios_usb_device(sys_usb_root: Path = Path("/sys/bus/usb/devices")) -> bool:
    """Return True if sysfs shows an attached Apple iPhone/iPad USB device (05ac:12xx)."""
    if not sys_usb_root.is_dir():
        return False
    for entry in sys_usb_root.iterdir():
        vendor_path = entry / "idVendor"
        product_path = entry / "idProduct"
        if not (vendor_path.is_file() and product_path.is_file()):
            continue
        try:
            vendor = vendor_path.read_text(encoding="utf-8").strip().lower()
            product = product_path.read_text(encoding="utf-8").strip().lower()
        except OSError:
            continue
        if vendor == "05ac" and product.startswith("12"):
            return True
    return False


def _nudge_idle_usbmuxd(wait_seconds: float = 3.5) -> bool:
    """Ask an idle usbmuxd (0 devices) to exit via -x so the supervisor restarts it."""
    pid_path = Path("/var/run/usbmuxd.pid")
    sock_path = Path("/var/run/usbmuxd")
    old_pid = ""
    try:
        if pid_path.is_file():
            old_pid = pid_path.read_text(encoding="utf-8").strip()
    except OSError:
        old_pid = ""

    try:
        subprocess.run(
            ["usbmuxd", "-x"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.debug("Failed nudging idle usbmuxd: %s", exc)
        return False

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        time.sleep(0.15)
        try:
            new_pid = pid_path.read_text(encoding="utf-8").strip() if pid_path.is_file() else ""
        except OSError:
            new_pid = ""
        if sock_path.is_socket() and new_pid and (not old_pid or new_pid != old_pid):
            time.sleep(0.35)
            return True
    return False


async def _list_usb_devices_async(timeout: float = 10.0) -> list[dict[str, str]]:
    """List attached usbmux devices directly via pymobiledevice3 Python API."""
    from pymobiledevice3 import usbmux
    from pymobiledevice3.lockdown import create_using_usbmux

    mux_devices = await asyncio.wait_for(_maybe_await(usbmux.list_devices()), timeout=timeout)
    per_device_timeout = min(float(timeout), 3.0)

    devices: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for dev in mux_devices:
        udid = str(getattr(dev, "serial", "") or "").strip()
        if not udid:
            continue
        conn = str(getattr(dev, "connection_type", "") or "USB").strip()
        key = (udid, conn)
        if key in seen:
            continue
        seen.add(key)

        item: dict[str, str] = {
            "udid": udid,
            "connection_type": conn,
        }
        try:
            async with contextlib.AsyncExitStack() as stack:
                raw_lockdown = await asyncio.wait_for(
                    _maybe_await(
                        create_using_usbmux(
                            serial=udid,
                            autopair=False,
                            connection_type=conn,
                        )
                    ),
                    timeout=per_device_timeout,
                )
                lockdown = await _open_resource(stack, raw_lockdown)
                info = getattr(lockdown, "short_info", None)
                if isinstance(info, dict):
                    for src_key, dst_key in (
                        ("DeviceName", "device_name"),
                        ("ProductType", "product_type"),
                        ("ProductVersion", "ios_version"),
                    ):
                        val = info.get(src_key)
                        if isinstance(val, str) and val.strip():
                            item[dst_key] = val.strip()
        except Exception as exc:
            logger.debug("Could not query lockdown info for %s (%s): %s", udid, conn, exc)

        devices.append(item)

    devices.sort(key=lambda d: (0 if d["connection_type"].upper() == "USB" else 1, d["udid"]))
    return devices


def _list_usb_devices_cli(timeout: int = 10) -> list[dict[str, str]]:
    """Fallback CLI listing via `pymobiledevice3 usbmux list`."""
    try:
        proc = subprocess.run(
            ["pymobiledevice3", "usbmux", "list"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("Failed listing usbmux devices via CLI: %s", exc)
        return []

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        logger.warning("pymobiledevice3 usbmux list failed (rc=%d): %s", proc.returncode, detail)
        return []

    if not proc.stdout.strip():
        return []

    try:
        entries = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return []

    if not isinstance(entries, list):
        return []

    devices: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        udid = str(entry.get("Identifier") or entry.get("UniqueDeviceID") or "").strip()
        if not udid:
            continue
        conn = str(entry.get("ConnectionType") or "USB").strip()
        key = (udid, conn)
        if key in seen:
            continue
        seen.add(key)
        item: dict[str, str] = {
            "udid": udid,
            "connection_type": conn,
        }
        for src_key, dst_key in (
            ("DeviceName", "device_name"),
            ("ProductType", "product_type"),
            ("ProductVersion", "ios_version"),
        ):
            val = entry.get(src_key)
            if isinstance(val, str) and val.strip():
                item[dst_key] = val.strip()
        devices.append(item)

    devices.sort(key=lambda d: (0 if d["connection_type"].upper() == "USB" else 1, d["udid"]))
    return devices


def list_usb_devices(timeout: int = 10, allow_rescan: bool = True) -> list[dict[str, str]]:
    """List currently attached USB/usbmux iOS devices via pymobiledevice3."""
    try:
        devices = asyncio.run(_list_usb_devices_async(timeout=float(timeout)))
    except ImportError:
        devices = _list_usb_devices_cli(timeout=timeout)
    except Exception as exc:
        logger.warning("Failed listing usbmux devices: %s", exc)
        devices = []

    if (
        allow_rescan
        and not any(d["connection_type"].upper() == "USB" for d in devices)
        and _has_apple_ios_usb_device()
    ):
        logger.info(
            "Apple iOS USB device detected in sysfs but not reported by usbmuxd; "
            "restarting idle usbmuxd to re-enumerate."
        )
        _nudge_idle_usbmuxd()
        return list_usb_devices(timeout=timeout, allow_rescan=False)

    return devices


async def _detect_usb_udid_async(preferred_udid: str | None = None) -> str | None:
    try:
        from pymobiledevice3.lockdown import create_using_usbmux
    except ImportError:
        return preferred_udid

    kwargs: dict[str, Any] = {}
    if preferred_udid:
        kwargs["serial"] = preferred_udid
    try:
        async with contextlib.AsyncExitStack() as stack:
            raw_lockdown = await _maybe_await(create_using_usbmux(**kwargs))
            lockdown = await _open_resource(stack, raw_lockdown)
            udid = getattr(lockdown, "udid", None)
            if not udid and hasattr(lockdown, "get_value"):
                udid = await _maybe_await(lockdown.get_value(key="UniqueDeviceID"))
            return str(udid).strip() if udid else preferred_udid
    except Exception:
        return preferred_udid


def detect_usb_udid(preferred_udid: str | None = None) -> str | None:
    """Detect connected USB device UDID via pymobiledevice3 Python API or usbmux CLI."""
    udid = asyncio.run(_detect_usb_udid_async(preferred_udid))
    if udid:
        return udid
    for entry in list_usb_devices():
        if entry.get("udid"):
            return entry["udid"]
    return preferred_udid


async def _enable_encryption_async(
    udid: str | None,
    password: str,
    backup_directory: Path | str = ".",
) -> bool:
    """Enable backup encryption in-process using pymobiledevice3 Python API.

    Returns True if encryption was newly enabled, False if already enabled.
    """
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.mobilebackup2 import Mobilebackup2Service

    kwargs: dict[str, Any] = {}
    if udid:
        kwargs["serial"] = udid

    async with contextlib.AsyncExitStack() as stack:
        raw_lockdown = await _maybe_await(create_using_usbmux(**kwargs))
        lockdown = await _open_resource(stack, raw_lockdown)
        mb2 = await _open_resource(stack, Mobilebackup2Service(lockdown))

        will_encrypt = getattr(mb2, "will_encrypt", None)
        if callable(will_encrypt):
            will_encrypt = await _maybe_await(will_encrypt())
        elif inspect.isawaitable(will_encrypt):
            will_encrypt = await will_encrypt

        if will_encrypt is None and hasattr(lockdown, "get_value"):
            will_encrypt = await _maybe_await(
                lockdown.get_value(domain="com.apple.mobile.backup", key="WillEncrypt")
            )

        if bool(will_encrypt):
            return False

        await _maybe_await(
            mb2.change_password(
                backup_directory=str(backup_directory),
                old="",
                new=password,
            )
        )
        return True


def enable_device_encryption(
    udid: str | None,
    password: str,
    backup_directory: Path | str = ".",
) -> bool:
    """Synchronously run in-process backup encryption setup over USB."""
    return asyncio.run(
        _enable_encryption_async(
            udid=udid,
            password=password,
            backup_directory=backup_directory,
        )
    )


def _manifest_is_encrypted(latest_dir: Path, udid: str) -> bool:
    """Return True if Manifest.plist under latest_dir reports IsEncrypted=True."""
    for candidate in (
        latest_dir / udid / "Manifest.plist",
        latest_dir / "Manifest.plist",
    ):
        if not candidate.is_file():
            continue
        try:
            data = plistlib.loads(candidate.read_bytes())
        except Exception:
            continue
        if isinstance(data, dict) and bool(data.get("IsEncrypted")):
            return True
    return False


def reload_devices_from_disk(config: WorkerConfig) -> dict[str, DeviceConfig]:
    """Merge persisted /config/devices.json into config.devices."""
    if config.devices_json_path.is_file():
        loaded = load_devices_json(config.devices_json_path)
        config.devices.update(loaded)
    return dict(config.devices)


def pair_usb_device(
    config: WorkerConfig,
    name: str,
    ip: str | None = None,
    udid: str | None = None,
    timeout: int = 120,
    unlock_retry_seconds: int = 45,
    unlock_retry_interval: float = 3.0,
) -> DeviceConfig:
    """Pair a USB-connected iOS device, enable Wi-Fi sync + RemotePairing, and persist."""
    safe_name = validate_device_name(name)
    known = config.devices.get(safe_name)
    target_udid = (udid or "").strip() or (known.udid if known else None)
    clean_ip = (ip.strip() if isinstance(ip, str) else None) or (known.ip if known else None)

    udid_args = ["--udid", target_udid] if target_udid else []
    steps = [
        ["pymobiledevice3", "lockdown", "pair", *udid_args],
        ["pymobiledevice3", "lockdown", "wifi-connections", *udid_args, "on"],
        ["pymobiledevice3", "lockdown", "remotepairing", *udid_args, "--pair"],
    ]

    for idx, cmd in enumerate(steps):
        retry_deadline = time.monotonic() + max(0, unlock_retry_seconds)
        attempt = 0
        while True:
            attempt += 1
            logger.info("Running onboarding step: %s (attempt %d)", " ".join(cmd), attempt)
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise OnboardingError(
                    f"Timed out running {' '.join(cmd)} — unlock the device and tap Trust"
                ) from exc
            except OSError as exc:
                raise OnboardingError(f"Failed executing {cmd[0]}: {exc}") from exc

            if proc.returncode == 0:
                break

            detail = (proc.stderr or proc.stdout or "").strip()
            is_locked = idx == 0 and any(pat in detail.lower() for pat in _LOCKED_DEVICE_PATTERNS)
            if is_locked and unlock_retry_seconds > 0:
                remaining = retry_deadline - time.monotonic()
                if remaining > 0:
                    logger.info(
                        "Device is locked during pairing; retrying in %.1fs (%.0fs left)",
                        min(unlock_retry_interval, remaining),
                        remaining,
                    )
                    time.sleep(min(unlock_retry_interval, remaining))
                    continue
                raise OnboardingError(
                    "Device is still locked (password protected). Unlock the iPhone to the "
                    "Home Screen, keep the screen awake, and retry pairing."
                )

            detail = detail[-400:] if len(detail) > 400 else detail
            hint = f": {detail}" if detail else ""
            raise OnboardingError(f"Step failed (rc={proc.returncode}): {' '.join(cmd)}{hint}")

    detected_udid = detect_usb_udid(target_udid)
    if not detected_udid:
        raise OnboardingError(
            "Paired successfully, but could not auto-detect UDID. Provide UDID explicitly."
        )

    devices: dict[str, DeviceConfig] = {}
    if config.devices_json_path.is_file():
        devices.update(load_devices_json(config.devices_json_path))
    devices.update(config.devices)
    enc_flag = known.encryption_enabled if known else False
    new_device = DeviceConfig(
        name=safe_name,
        udid=detected_udid,
        ip=clean_ip,
        encryption_enabled=enc_flag,
    )
    devices[safe_name] = new_device
    save_devices_json(config.devices_json_path, devices)
    config.devices[safe_name] = new_device
    return new_device


def update_device_ip(config: WorkerConfig, name: str, ip: str | None) -> DeviceConfig:
    """Update a configured device's static LAN IP in /config/devices.json."""
    safe_name = validate_device_name(name)
    reload_devices_from_disk(config)
    existing = config.devices.get(safe_name)
    if existing is None:
        raise KeyError(safe_name)

    clean_ip = ip.strip() if isinstance(ip, str) and ip.strip() else None
    updated = DeviceConfig(
        name=existing.name,
        udid=existing.udid,
        ip=clean_ip,
        encryption_enabled=existing.encryption_enabled,
    )

    devices: dict[str, DeviceConfig] = {}
    if config.devices_json_path.is_file():
        devices.update(load_devices_json(config.devices_json_path))
    devices.update(config.devices)
    devices[safe_name] = updated
    save_devices_json(config.devices_json_path, devices)
    config.devices[safe_name] = updated
    return updated


def delete_device(config: WorkerConfig, name: str) -> bool:
    """Remove a device from the registry without deleting backup data on disk."""
    safe_name = validate_device_name(name)
    reload_devices_from_disk(config)
    if safe_name not in config.devices:
        return False

    del config.devices[safe_name]
    devices: dict[str, DeviceConfig] = {}
    if config.devices_json_path.is_file():
        devices.update(load_devices_json(config.devices_json_path))
    devices.pop(safe_name, None)
    save_devices_json(config.devices_json_path, devices)
    return True


def save_restic_password(config: WorkerConfig, password: str, overwrite: bool = False) -> None:
    """Write 0600 /config/secrets/restic.pass with overwrite guard."""
    if not password or not password.strip():
        raise ValueError("Restic password cannot be empty")
    if config.restic_password_file.is_file() and not overwrite:
        raise ConfigError(
            "Restic password is already configured. Set overwrite=true to replace it."
        )
    write_secret_file(config.restic_password_file, password)


def discover_restic_repos(config: WorkerConfig) -> list[tuple[str, Path]]:
    """Return sorted unique (device_name, repo_dir) pairs for initialized restic repos."""
    repos: dict[str, Path] = {}
    if config.backup_root.is_dir():
        for child in sorted(config.backup_root.iterdir()):
            if not child.is_dir():
                continue
            repo_dir = child / "restic-repo"
            if (repo_dir / "config").is_file():
                repos[child.name] = repo_dir
    for name in sorted(config.devices):
        if name in repos:
            continue
        repo_dir = config.device_backup_root(name) / "restic-repo"
        if (repo_dir / "config").is_file():
            repos[name] = repo_dir
    return sorted(repos.items(), key=lambda item: item[0])


def _run_restic_key_cmd(
    repo_dir: Path,
    pass_file: Path,
    args: list[str],
    timeout: int = 60,
) -> subprocess.CompletedProcess[str]:
    cmd = ["restic", "-r", str(repo_dir), "--password-file", str(pass_file), "key", *args]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _parse_current_key_id(stdout: str, device_name: str) -> str:
    raw = (stdout or "").strip()
    if not raw:
        raise OnboardingError(f"Empty restic key list output for '{device_name}'.")
    try:
        entries = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise OnboardingError(f"Malformed restic key list JSON for '{device_name}': {exc}") from exc
    if not isinstance(entries, list):
        raise OnboardingError(f"Unexpected restic key list format for '{device_name}'.")
    for entry in entries:
        if isinstance(entry, dict) and entry.get("current") is True:
            key_id = entry.get("id")
            if isinstance(key_id, str) and key_id.strip():
                return key_id.strip()
    raise OnboardingError(f"Could not determine current restic key ID for '{device_name}'.")


def rotate_restic_password(
    config: WorkerConfig,
    new_password: str,
    current_password: str | None = None,
) -> dict[str, Any]:
    """Safely rotate the restic password across all repos and /config/secrets/restic.pass.

    Uses a 2-phase flow: pre-flight check all repos with old password, add & verify the new
    key on every repo (rolling back added keys on any failure), atomically swap restic.pass,
    then best-effort remove old keys and restore PUID/PGID ownership on ``keys/``.
    """
    if not isinstance(new_password, str) or not new_password.strip():
        raise ValueError("New Restic password cannot be empty")
    new_clean = new_password.rstrip("\r\n")

    if isinstance(current_password, str) and current_password.rstrip("\r\n"):
        old_clean = current_password.rstrip("\r\n")
    else:
        old_path = read_restic_password_file(config)
        old_clean = old_path.read_text(encoding="utf-8").rstrip("\r\n")

    if new_clean == old_clean:
        raise ValueError("New Restic password must be different from the current password.")

    repos = discover_restic_repos(config)
    if not repos:
        write_secret_file(config.restic_password_file, new_clean)
        return {"status": "rotated", "rotated_repos": [], "warnings": []}

    tmp_dir = Path(tempfile.mkdtemp(prefix="swm-restic-rot-"))
    warnings: list[str] = []
    try:
        os.chmod(tmp_dir, 0o700)
        old_file = tmp_dir / "old.pass"
        new_file = tmp_dir / "new.pass"
        write_secret_file(old_file, old_clean)
        write_secret_file(new_file, new_clean)

        # Pre-flight: verify old password unlocks every repo before making any mutation.
        repo_plans: list[tuple[str, Path, str]] = []
        for dev_name, repo_dir in repos:
            try:
                proc = _run_restic_key_cmd(repo_dir, old_file, ["list", "--json"])
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise OnboardingError(
                    f"Pre-flight failed for '{dev_name}' restic repo: {exc}"
                ) from exc
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout).strip()
                tail = detail.splitlines()[-1] if detail else f"rc={proc.returncode}"
                raise OnboardingError(
                    f"Pre-flight failed: could not unlock '{dev_name}' restic repo "
                    f"with current password ({tail}). No changes were made."
                )
            old_key_id = _parse_current_key_id(proc.stdout, dev_name)
            repo_plans.append((dev_name, repo_dir, old_key_id))

        # Phase 1: add and verify new key on every repo; roll back on any failure.
        added: list[tuple[str, Path, str]] = []
        try:
            for dev_name, repo_dir, _old_key_id in repo_plans:
                try:
                    add_proc = _run_restic_key_cmd(
                        repo_dir,
                        old_file,
                        ["add", "--new-password-file", str(new_file)],
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise OnboardingError(
                        f"Failed adding new restic key to '{dev_name}': {exc}"
                    ) from exc
                if add_proc.returncode != 0:
                    detail = (add_proc.stderr or add_proc.stdout).strip()
                    tail = detail.splitlines()[-1] if detail else f"rc={add_proc.returncode}"
                    raise OnboardingError(f"Failed adding new restic key to '{dev_name}' ({tail}).")

                try:
                    ver_proc = _run_restic_key_cmd(repo_dir, new_file, ["list", "--json"])
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise OnboardingError(
                        f"Failed verifying new restic key on '{dev_name}': {exc}"
                    ) from exc
                if ver_proc.returncode != 0:
                    detail = (ver_proc.stderr or ver_proc.stdout).strip()
                    tail = detail.splitlines()[-1] if detail else f"rc={ver_proc.returncode}"
                    raise OnboardingError(
                        f"Failed verifying new restic key on '{dev_name}' ({tail})."
                    )
                new_key_id = _parse_current_key_id(ver_proc.stdout, dev_name)
                added.append((dev_name, repo_dir, new_key_id))
        except Exception:
            for r_name, r_dir, r_new_id in reversed(added):
                try:
                    rb = _run_restic_key_cmd(r_dir, old_file, ["remove", r_new_id])
                    if rb.returncode != 0:
                        logger.warning(
                            "Rollback failed removing key %s from '%s': %s",
                            r_new_id,
                            r_name,
                            (rb.stderr or rb.stdout).strip()[:200],
                        )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    logger.warning(
                        "Rollback error removing key %s from '%s': %s", r_new_id, r_name, exc
                    )
            raise

        # Phase 2: atomically swap /config/secrets/restic.pass.
        write_secret_file(config.restic_password_file, new_clean)

        # Phase 3: remove old keys (best-effort) and restore SMB ownership on keys/.
        for dev_name, repo_dir, old_key_id in repo_plans:
            try:
                rm_proc = _run_restic_key_cmd(
                    repo_dir,
                    config.restic_password_file,
                    ["remove", old_key_id],
                )
                if rm_proc.returncode != 0:
                    detail = (rm_proc.stderr or rm_proc.stdout).strip()
                    tail = detail.splitlines()[-1] if detail else f"rc={rm_proc.returncode}"
                    warnings.append(
                        f"New password is active, but could not remove old key "
                        f"{old_key_id[:8]} from '{dev_name}': {tail}"
                    )
            except (OSError, subprocess.TimeoutExpired) as exc:
                warnings.append(
                    f"New password is active, but error removing old key "
                    f"{old_key_id[:8]} from '{dev_name}': {exc}"
                )
            chown_recursive(repo_dir / "keys", config.puid, config.pgid)

        return {
            "status": "rotated",
            "rotated_repos": [name for name, _, _ in repo_plans],
            "warnings": warnings,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def configure_device_encryption(
    config: WorkerConfig,
    name: str,
    password: str | None = None,
    overwrite: bool = False,
    udid: str | None = None,
) -> dict[str, Any]:
    """Enable encrypted backups over USB without persisting the iOS backup password."""
    _ = overwrite
    safe_name = validate_device_name(name)
    reload_devices_from_disk(config)

    if not isinstance(password, str) or not password.rstrip("\r\n"):
        raise ValueError(
            "A non-empty iOS backup password is required (passwords are never stored on disk)."
        )
    effective_password = password.rstrip("\r\n")

    legacy_pass_path = config.device_pass_path(safe_name)
    if legacy_pass_path.is_file() or legacy_pass_path.is_symlink():
        try:
            if legacy_pass_path.resolve() != config.restic_password_file.resolve():
                legacy_pass_path.unlink()
                logger.info("Removed legacy stored password file: %s", legacy_pass_path)
        except OSError as exc:
            logger.warning("Failed removing legacy password file %s: %s", legacy_pass_path, exc)

    known = config.devices.get(safe_name)
    target_udid = (udid or "").strip() or (known.udid if known else None)
    backup_dir = config.device_backup_root(safe_name) / "latest"
    backup_dir.mkdir(parents=True, exist_ok=True)

    try:
        newly_enabled = enable_device_encryption(
            udid=target_udid,
            password=effective_password,
            backup_directory=backup_dir,
        )
    except Exception as exc:
        raise OnboardingError(f"Failed enabling encryption on '{safe_name}': {exc}") from exc

    if known is not None:
        updated = DeviceConfig(
            name=known.name,
            udid=known.udid,
            ip=known.ip,
            encryption_enabled=True,
        )
        devices: dict[str, DeviceConfig] = {}
        if config.devices_json_path.is_file():
            devices.update(load_devices_json(config.devices_json_path))
        devices.update(config.devices)
        devices[safe_name] = updated
        save_devices_json(config.devices_json_path, devices)
        config.devices[safe_name] = updated

    return {
        "device": safe_name,
        "status": "enabled" if newly_enabled else "already_enabled",
        "newly_enabled": newly_enabled,
        "encryption_enabled": True,
    }


def describe_devices(
    config: WorkerConfig,
    active_device: str | None = None,
    last_jobs: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return non-secret readiness and disk-usage info for all configured devices."""
    reload_devices_from_disk(config)
    restic_configured = config.restic_password_file.is_file() and bool(
        config.restic_password_file.read_text(encoding="utf-8").strip()
    )

    items: list[dict[str, Any]] = []
    for name in sorted(config.devices):
        dev = config.devices[name]
        dev_root = config.device_backup_root(name)
        latest_dir = dev_root / "latest"
        restic_dir = dev_root / "restic-repo"
        has_backup = has_existing_backup(latest_dir, dev.udid)
        encryption_enabled = bool(
            dev.encryption_enabled or _manifest_is_encrypted(latest_dir, dev.udid)
        )
        job_info = (last_jobs or {}).get(dev.name) or {}
        raw_persisted = job_info.get("last_succeeded_bytes")
        persisted_bytes = (
            raw_persisted
            if (
                has_backup
                and isinstance(raw_persisted, int)
                and not isinstance(raw_persisted, bool)
            )
            else None
        )
        latest_bytes, size_pending = _cached_dir_size(
            latest_dir,
            skip_walk=(active_device == dev.name),
            persisted_bytes=persisted_bytes,
        )

        items.append(
            {
                "name": dev.name,
                "udid": dev.udid,
                "ip": dev.ip,
                "encryption_enabled": encryption_enabled,
                "has_backup_password": encryption_enabled,
                "has_latest_backup": has_backup,
                "has_imessage_archive": False,
                "has_restic_repo": (restic_dir / "config").is_file(),
                "latest_bytes": latest_bytes,
                "size_pending": size_pending,
                "last_backup_at": job_info.get("last_succeeded_at"),
                "last_job_at": job_info.get("last_job_at"),
                "last_job_status": job_info.get("last_job_status"),
                "last_job_duration": job_info.get("last_job_duration"),
            }
        )

    return {
        "restic_password_configured": restic_configured,
        "devices": items,
    }
