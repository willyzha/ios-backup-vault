"""Command-line interface for iOS Backup Vault (ios-backup-vault)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import inspect
import logging
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from iphone_backup_worker import onboarding
from iphone_backup_worker.config import (
    ConfigError,
    DeviceConfig,
    JobLockError,
    WorkerConfig,
    acquire_job_lock,
    load_devices_json,
    read_restic_password_file,
    save_devices_json,
    validate_device_name,
    write_secret_file,
)
from iphone_backup_worker.inhibit import SleepInhibitManager
from iphone_backup_worker.runner import BackupRunner, make_job_id
from iphone_backup_worker.server import run_server

logger = logging.getLogger(__name__)


def _configure_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )


def _prompt_new_secret(prompt_label: str) -> str:
    first = getpass.getpass(f"Enter {prompt_label}: ")
    if not first:
        raise ConfigError(f"{prompt_label} cannot be empty")
    second = getpass.getpass(f"Confirm {prompt_label}: ")
    if first != second:
        raise ConfigError(f"{prompt_label} confirmation did not match")
    return first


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
    for entry in onboarding.list_usb_devices():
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


def _cmd_serve(args: argparse.Namespace, config: WorkerConfig) -> int:
    run_server(config=config, host=args.host, port=args.port)
    return 0


def _cmd_pair(args: argparse.Namespace, config: WorkerConfig) -> int:
    name = validate_device_name(args.name)
    known = config.devices.get(name)
    udid = args.udid or (known.udid if known else None)
    ip = args.ip or (known.ip if known else None)

    udid_args = ["--udid", udid] if udid else []
    steps = [
        ["pymobiledevice3", "lockdown", "pair", *udid_args],
        ["pymobiledevice3", "lockdown", "wifi-connections", *udid_args, "on"],
        ["pymobiledevice3", "lockdown", "remotepairing", *udid_args, "--pair"],
    ]

    for cmd in steps:
        logger.info("Running: %s", " ".join(cmd))
        proc = subprocess.run(cmd, check=False)
        if proc.returncode != 0:
            print(
                f"ERROR: Command failed (rc={proc.returncode}): {' '.join(cmd)}",
                file=sys.stderr,
            )
            return 1

    detected_udid = detect_usb_udid(udid)
    if not detected_udid:
        print(
            "Paired successfully, but could not auto-detect UDID. "
            "Pass --udid or update /config/devices.json manually.",
            file=sys.stderr,
        )
        return 1

    devices: dict[str, DeviceConfig] = {}
    if config.devices_json_path.exists():
        devices.update(load_devices_json(config.devices_json_path))
    devices.update(config.devices)
    devices[name] = DeviceConfig(name=name, udid=detected_udid, ip=ip)
    save_devices_json(config.devices_json_path, devices)

    print(f"Paired '{name}' (UDID={detected_udid}) and saved {config.devices_json_path}")
    if not config.restic_password_file.is_file():
        print(
            f"Reminder: initialize restic password file at {config.restic_password_file} "
            "(chmod 0600) or run `ios-backup-vault enable-encryption --name "
            f"{name}`."
        )
    return 0


def _cmd_enable_encryption(args: argparse.Namespace, config: WorkerConfig) -> int:
    name = validate_device_name(args.name)
    legacy_pass_path = config.device_pass_path(name)

    try:
        if args.no_init and not config.restic_password_file.is_file():
            raise ConfigError(f"Missing restic password file: {config.restic_password_file}")

        password = _prompt_new_secret(f"iOS backup encryption password for '{name}'")
        print("Note: iOS backup password is NOT saved on disk (zero-stored-password mode).")

        if legacy_pass_path.is_file() or legacy_pass_path.is_symlink():
            try:
                if legacy_pass_path.resolve() != config.restic_password_file.resolve():
                    legacy_pass_path.unlink()
                    print(f"Removed legacy password file: {legacy_pass_path}")
            except OSError as exc:
                logger.warning("Failed removing legacy password file %s: %s", legacy_pass_path, exc)

        if not config.restic_password_file.is_file():
            if args.no_init:
                raise ConfigError(f"Missing restic password file: {config.restic_password_file}")
            restic_pw = _prompt_new_secret("restic repository password")
            write_secret_file(config.restic_password_file, restic_pw)
            print(f"Saved {config.restic_password_file} (0600)")
        else:
            read_restic_password_file(config)
    except (ConfigError, EOFError, KeyboardInterrupt) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    known = config.devices.get(name)
    udid = args.udid or (known.udid if known else None)
    backup_dir = config.device_backup_root(name) / "latest"
    backup_dir.mkdir(parents=True, exist_ok=True)

    try:
        newly_enabled = enable_device_encryption(
            udid=udid,
            password=password,
            backup_directory=backup_dir,
        )
    except Exception as exc:
        print(f"ERROR: Failed to configure backup encryption over USB: {exc}", file=sys.stderr)
        return 1

    if known is not None:
        devices: dict[str, DeviceConfig] = {}
        if config.devices_json_path.exists():
            devices.update(load_devices_json(config.devices_json_path))
        devices.update(config.devices)
        updated = DeviceConfig(
            name=known.name,
            udid=known.udid,
            ip=known.ip,
            encryption_enabled=True,
        )
        devices[name] = updated
        save_devices_json(config.devices_json_path, devices)
        config.devices[name] = updated

    if newly_enabled:
        print(f"Enabled encrypted backups on '{name}'.")
    else:
        print(f"Encrypted backups are already enabled on '{name}'.")
    return 0


def _cmd_usb_backup(args: argparse.Namespace, config: WorkerConfig) -> int:
    name = validate_device_name(args.name)
    device = config.devices.get(name)
    if device is None:
        print(
            f"ERROR: Unknown device '{name}'. Run `ios-backup-vault pair --name {name}` "
            "or set DEVICES / /config/devices.json.",
            file=sys.stderr,
        )
        return 1

    try:
        read_restic_password_file(config)
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    job_id = make_job_id(name)
    try:
        with acquire_job_lock(
            config.job_lock_path,
            metadata={"holder": "usb-backup", "device": name, "job_id": job_id},
        ):
            inhibit = SleepInhibitManager(
                inhibit_path=config.inhibit_file,
                tag="iphone-backup",
                ttl_seconds=config.inhibit_ttl_seconds,
                refresh_seconds=config.inhibit_refresh_seconds,
            )
            runner = BackupRunner(config)
            cancel_event = threading.Event()
            inhibit.acquire()
            try:
                result = runner.run_backup_job(
                    device=device,
                    job_id=job_id,
                    cancel_event=cancel_event,
                    usb_mode=True,
                )
            finally:
                inhibit.release()
    except JobLockError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if result.status == "succeeded":
        print(
            f"USB backup succeeded for '{name}' ({result.duration_seconds}s, "
            f"{result.backup_bytes} bytes)."
        )
        return 0

    print(
        f"ERROR: USB backup failed ({result.error_code}): {result.error_message}",
        file=sys.stderr,
    )
    return 1


def _cmd_export_only(args: argparse.Namespace, config: WorkerConfig) -> int:
    name = validate_device_name(args.name)
    device = config.devices.get(name)
    udid = device.udid if device is not None else None
    output_dir = Path(args.output_dir) if args.output_dir else None

    try:
        password = getpass.getpass(f"Enter iOS backup encryption password for '{name}': ")
        if not password:
            raise ConfigError("iOS backup password cannot be empty")
        if args.with_restic:
            read_restic_password_file(config)
    except (ConfigError, EOFError, KeyboardInterrupt) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    job_id = make_job_id(name)
    try:
        with acquire_job_lock(
            config.job_lock_path,
            metadata={"holder": "export-only", "device": name, "job_id": job_id},
        ):
            inhibit = SleepInhibitManager(
                inhibit_path=config.inhibit_file,
                tag="iphone-backup",
                ttl_seconds=config.inhibit_ttl_seconds,
                refresh_seconds=config.inhibit_refresh_seconds,
            )
            runner = BackupRunner(config)
            cancel_event = threading.Event()
            inhibit.acquire()
            try:
                result = runner.run_export_only(
                    device_name=name,
                    job_id=job_id,
                    cancel_event=cancel_event,
                    password=password,
                    output_dir=output_dir,
                    with_restic=args.with_restic,
                    udid=udid,
                )
            finally:
                inhibit.release()
    except JobLockError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if result.status == "succeeded":
        print(f"Export succeeded for '{name}' ({result.duration_seconds}s).")
        return 0

    print(
        f"ERROR: Export failed ({result.error_code}): {result.error_message}",
        file=sys.stderr,
    )
    return 1


def _cmd_change_restic_password(args: argparse.Namespace, config: WorkerConfig) -> int:
    try:
        current_pw: str | None = None
        if args.prompt_current:
            entered = getpass.getpass("Enter current restic repository password: ")
            if not entered:
                raise ConfigError("Current restic password cannot be empty")
            current_pw = entered
        new_pw = _prompt_new_secret("new restic repository password")
    except (ConfigError, EOFError, KeyboardInterrupt) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    try:
        with acquire_job_lock(
            config.job_lock_path,
            metadata={"holder": "change-restic-password"},
        ):
            result = onboarding.rotate_restic_password(
                config,
                new_password=new_pw,
                current_password=current_pw,
            )
    except (JobLockError, ConfigError, ValueError, onboarding.OnboardingError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    repos = result.get("rotated_repos") or []
    if repos:
        print(
            f"Rotated restic password across {len(repos)} repo(s): {', '.join(repos)} "
            f"and updated {config.restic_password_file} (0600)."
        )
    else:
        print(f"Updated {config.restic_password_file} (0600) (no initialized restic repos found).")
    for warn in result.get("warnings") or []:
        print(f"WARNING: {warn}", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ios-backup-vault",
        description=(
            "iOS Backup Vault — automated encrypted iPhone/iPad backup, "
            "Messages viewer, and restic vault CLI"
        ),
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_p = subparsers.add_parser("serve", help="Run the worker HTTP API server")
    serve_p.add_argument("--host", default=None, help="Bind address override")
    serve_p.add_argument("--port", type=int, default=None, help="Bind port override")

    pair_p = subparsers.add_parser("pair", help="Pair a device over USB and enable Wi-Fi")
    pair_p.add_argument("--name", required=True, help="Configured device name")
    pair_p.add_argument("--ip", default=None, help="Optional static LAN IP for device")
    pair_p.add_argument("--udid", default=None, help="Optional explicit device UDID")

    enc_p = subparsers.add_parser(
        "enable-encryption",
        help="Enable encrypted backups over USB (password is never stored on disk)",
    )
    enc_p.add_argument("--name", required=True, help="Configured device name")
    enc_p.add_argument("--udid", default=None, help="Optional explicit device UDID")
    enc_p.add_argument(
        "--no-init",
        action="store_true",
        help="Fail instead of prompting if restic password file is missing",
    )

    usb_p = subparsers.add_parser(
        "usb-backup",
        help="Run encrypted full/incremental backup + restic snapshot over USB",
    )
    usb_p.add_argument("--name", required=True, help="Configured device name")

    exp_p = subparsers.add_parser(
        "export-only",
        help="Run on-demand imessage-exporter on existing latest backup (prompts for password)",
    )
    exp_p.add_argument("--name", required=True, help="Configured device name")
    exp_p.add_argument(
        "--output-dir",
        default=None,
        help="Optional explicit output directory (skips atomic swap)",
    )
    exp_p.add_argument(
        "--with-restic",
        action="store_true",
        help="Also snapshot refreshed archive into restic-repo",
    )

    rot_p = subparsers.add_parser(
        "change-restic-password",
        help="Safely rotate restic password across all repos and update 0600 restic.pass",
    )
    rot_p.add_argument(
        "--prompt-current",
        action="store_true",
        help="Prompt for the current restic password instead of reading restic.pass",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(verbose=args.verbose)

    try:
        config = WorkerConfig.from_env()
    except ConfigError as exc:
        print(f"ERROR: Invalid worker configuration: {exc}", file=sys.stderr)
        return 1

    try:
        if args.command == "serve":
            return _cmd_serve(args, config)
        if args.command == "pair":
            return _cmd_pair(args, config)
        if args.command == "enable-encryption":
            return _cmd_enable_encryption(args, config)
        if args.command == "usb-backup":
            return _cmd_usb_backup(args, config)
        if args.command == "export-only":
            return _cmd_export_only(args, config)
        if args.command == "change-restic-password":
            return _cmd_change_restic_password(args, config)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
