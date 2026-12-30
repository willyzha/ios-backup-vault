"""Restic snapshot browsing, Finder/Apple Devices staging, and guided USB restore."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import plistlib
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from iphone_backup_worker import onboarding
from iphone_backup_worker.config import (
    ConfigError,
    DeviceConfig,
    WorkerConfig,
    read_restic_password_file,
    validate_device_name,
)
from iphone_backup_worker.runner import (
    BackupJobError,
    BackupRunner,
    JobResult,
    chown_recursive,
    compute_dir_size,
    find_backup_udid_dir,
    utc_now_iso,
)

logger = logging.getLogger(__name__)

RESTORE_MODES = ("full", "messages", "contacts", "call_history")
_STAGE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SNAPSHOT_ID_RE = re.compile(r"^[A-Za-z0-9]{4,64}$")


class RestoreError(RuntimeError):
    """Raised when Restic snapshot staging or USB restore validation fails."""


def validate_stage_id(stage_id: str) -> str:
    if not isinstance(stage_id, str) or ".." in stage_id or not _STAGE_ID_RE.fullmatch(stage_id):
        raise ValueError(
            "Invalid stage_id: must match ^[A-Za-z0-9._-]{1,64}$ and must not contain '..'."
        )
    return stage_id


def validate_snapshot_id(snapshot_id: str) -> str:
    if not isinstance(snapshot_id, str) or not _SNAPSHOT_ID_RE.fullmatch(snapshot_id):
        raise ValueError("Invalid snapshot_id: expected short or full alphanumeric Restic ID.")
    return snapshot_id


def _restores_root(config: WorkerConfig, device_name: str) -> Path:
    return config.device_backup_root(device_name) / "restores"


def list_restic_snapshots(config: WorkerConfig, device_name: str) -> list[dict[str, Any]]:
    """Return Restic snapshots for a device sorted newest-first."""
    safe_name = validate_device_name(device_name)
    repo_dir = config.device_backup_root(safe_name) / "restic-repo"
    if not (repo_dir / "config").is_file():
        return []
    restic_pass = read_restic_password_file(config)
    cmd = [
        "restic",
        "-r",
        str(repo_dir),
        "--password-file",
        str(restic_pass),
        "snapshots",
        "--json",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RestoreError(f"Failed listing Restic snapshots: {exc}") from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        tail = detail.splitlines()[-1] if detail else f"rc={proc.returncode}"
        raise RestoreError(f"restic snapshots failed: {tail}")

    raw = proc.stdout.strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RestoreError(f"Malformed restic snapshots JSON: {exc}") from exc
    if not isinstance(parsed, list):
        return []

    out: list[dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        full_id = str(item.get("id") or "")
        short_id = str(item.get("short_id") or full_id[:8])
        if not short_id:
            continue
        out.append(
            {
                "id": full_id,
                "short_id": short_id,
                "time": str(item.get("time") or ""),
                "hostname": str(item.get("hostname") or ""),
                "paths": item.get("paths") if isinstance(item.get("paths"), list) else [],
                "tags": item.get("tags") if isinstance(item.get("tags"), list) else [],
            }
        )
    out.sort(key=lambda s: s["time"], reverse=True)
    return out


def list_staged_restores(config: WorkerConfig, device_name: str) -> list[dict[str, Any]]:
    """List staged Finder/Apple Devices restore folders under <device>/restores/."""
    safe_name = validate_device_name(device_name)
    root = _restores_root(config, safe_name)
    if not root.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name, reverse=True):
        if not child.is_dir():
            continue
        try:
            validate_stage_id(child.name)
        except ValueError:
            continue
        try:
            st = child.stat()
            created_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(st.st_mtime))
        except OSError:
            created_at = ""
        size_bytes = compute_dir_size(child)
        items.append(
            {
                "stage_id": child.name,
                "path": str(child),
                "size_bytes": size_bytes,
                "created_at": created_at,
            }
        )
    return items


def delete_staged_restore(config: WorkerConfig, device_name: str, stage_id: str) -> bool:
    """Safely delete a staged restore folder under <device>/restores/<stage_id>."""
    safe_name = validate_device_name(device_name)
    safe_stage = validate_stage_id(stage_id)
    root = _restores_root(config, safe_name).resolve()
    target = (root / safe_stage).resolve()
    if target.parent != root or target == root:
        raise ValueError("Refusing to delete path outside device restores directory")
    if not target.exists():
        return False
    shutil.rmtree(target)
    return True


def _verify_backup_password(backup_dir: Path, password: str) -> None:
    """Verify the supplied iOS backup password unlocks Manifest.plist keybag."""
    manifest_plist = backup_dir / "Manifest.plist"
    if not manifest_plist.is_file():
        raise RestoreError(f"Missing Manifest.plist in {backup_dir}")
    data = plistlib.loads(manifest_plist.read_bytes())
    if not isinstance(data, dict) or not data.get("IsEncrypted"):
        return

    from pyiosbackup.exceptions import PyIosBackupException
    from pyiosbackup.keybag import Keybag
    from pyiosbackup.manifest_plist import ManifestPlist

    try:
        manifest = ManifestPlist.from_path(manifest_plist)
        Keybag.from_manifest(manifest, password)
    except (PyIosBackupException, ValueError) as exc:
        raise RestoreError("Incorrect iOS backup password — cannot unlock backup.") from exc


def prepare_selective_clone(
    source_udid_dir: Path,
    clone_root: Path,
    udid: str,
    mode: str,
    password: str,
) -> Path:
    """Clone backup metadata + selected domain files into clone_root without mutating source.

    Returns ``clone_root`` (parent directory containing ``<udid>/``) suitable for
    ``Mobilebackup2Service.restore(backup_directory=clone_root, source=udid, ...)``.
    """
    if mode not in RESTORE_MODES or mode == "full":
        raise ValueError(f"Unsupported selective restore mode: {mode}")

    target_udid_dir = clone_root / udid
    shutil.copytree(source_udid_dir, target_udid_dir)

    from pymobiledevice3.services.mobilebackup2 import Mobilebackup2Service

    rules = Mobilebackup2Service.resolve_backup_selection([mode])
    flt = Mobilebackup2Service.selection_filter_callback(rules)
    Mobilebackup2Service.prune_backup_directory(
        target_udid_dir,
        flt,
        password=password,
    )

    status_path = target_udid_dir / "Status.plist"
    if status_path.is_file():
        status_data = plistlib.loads(status_path.read_bytes())
        if isinstance(status_data, dict):
            status_data["IsFullBackup"] = False
            status_path.write_bytes(plistlib.dumps(status_data))

    return clone_root


def stage_snapshot_for_finder(
    config: WorkerConfig,
    device: DeviceConfig,
    snapshot_id: str,
    job_id: str,
    cancel_event: threading.Event,
    stage_callback: Callable[[str], None] | None = None,
    progress_callback: Callable[[float | None, str | None], None] | None = None,
    log_callback: Callable[[str], None] | None = None,
) -> JobResult:
    """Restore a full Restic snapshot into <device>/restores/<short_id>/<udid>/."""
    started_at = utc_now_iso()
    start_mono = time.monotonic()

    def set_stage(stage: str) -> None:
        if stage_callback:
            stage_callback(stage)

    def report(pct: float | None, detail: str | None) -> None:
        if progress_callback:
            progress_callback(pct, detail)

    def emit(line: str) -> None:
        if log_callback:
            log_callback(line)

    try:
        clean_snap = validate_snapshot_id(snapshot_id)
        short_id = clean_snap[:8]
        restic_pass = read_restic_password_file(config)
        repo_dir = config.device_backup_root(device.name) / "restic-repo"
        if not (repo_dir / "config").is_file():
            raise RestoreError(f"No restic repository found for '{device.name}'")

        set_stage("stage")
        report(None, f"Restoring snapshot {short_id} for Finder / Apple Devices…")
        emit(f"Staging Restic snapshot {clean_snap} for {device.name}")

        dest_dir = _restores_root(config, device.name) / short_id
        tmp_dir = _restores_root(config, device.name) / f".tmp-{short_id}-{int(time.time())}"
        shutil.rmtree(tmp_dir, ignore_errors=True)
        tmp_dir.mkdir(parents=True, exist_ok=True)

        try:
            cmd = [
                "restic",
                "-r",
                str(repo_dir),
                "--password-file",
                str(restic_pass),
                "restore",
                clean_snap,
                "--target",
                str(tmp_dir),
            ]
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )
            output_lines: list[str] = []
            while proc.poll() is None:
                if cancel_event.is_set():
                    proc.terminate()
                    proc.wait(timeout=5)
                    raise BackupJobError("cancelled", "Staging cancelled by user", stage="stage")
                time.sleep(0.25)
            out = (proc.stdout.read() if proc.stdout else "") or ""
            output_lines.extend(line.strip() for line in out.splitlines() if line.strip())
            if proc.returncode != 0:
                tail = output_lines[-1] if output_lines else f"rc={proc.returncode}"
                raise RestoreError(f"restic restore failed: {tail}")

            found = list(tmp_dir.rglob("Manifest.db"))
            if not found:
                raise RestoreError("Staged snapshot did not contain Manifest.db")
            udid_src = found[0].parent
            for cand in found:
                if cand.parent.name == device.udid:
                    udid_src = cand.parent
                    break

            shutil.rmtree(dest_dir, ignore_errors=True)
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(udid_src), str(dest_dir / device.udid))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

        set_stage("cleanup")
        report(None, "Setting SMB ownership (PUID/PGID)…")
        emit(f"Setting ownership on {dest_dir}")
        chown_recursive(dest_dir, config.puid, config.pgid)
        staged_bytes = compute_dir_size(dest_dir)
        set_stage("done")
        emit(f"Staged snapshot ready at {dest_dir / device.udid}")
        return JobResult(
            job_id=job_id,
            device=device.name,
            status="succeeded",
            error_code=None,
            error_message=None,
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_seconds=max(0, int(time.monotonic() - start_mono)),
            stage="done",
            backup_bytes=staged_bytes,
            progress_percent=100.0,
            progress_detail=f"Staged at restores/{short_id}/{device.udid}",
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
            duration_seconds=max(0, int(time.monotonic() - start_mono)),
            stage=exc.stage,
            backup_bytes=None,
        )
    except (ConfigError, RestoreError, ValueError, OSError) as exc:
        return JobResult(
            job_id=job_id,
            device=device.name,
            status="failed",
            error_code="stage_failed",
            error_message=str(exc),
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_seconds=max(0, int(time.monotonic() - start_mono)),
            stage="stage",
            backup_bytes=None,
        )


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


async def _open_async_resource(stack: contextlib.AsyncExitStack, obj: Any) -> Any:
    if hasattr(obj, "__aenter__") and hasattr(obj, "__aexit__"):
        return await stack.enter_async_context(obj)
    if hasattr(obj, "__enter__") and hasattr(obj, "__exit__"):
        return stack.enter_context(obj)
    connect = getattr(obj, "connect", None)
    if callable(connect):
        await _maybe_await(connect())
    return obj


async def _execute_mobilebackup2_restore(
    udid: str,
    backup_root_parent: Path,
    mode: str,
    password: str,
    progress_callback: Callable[[float | None, str | None], None] | None = None,
) -> None:
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.mobilebackup2 import Mobilebackup2Service

    def _on_progress(pct: Any) -> None:
        if progress_callback is None:
            return
        try:
            val = round(min(100.0, max(0.0, float(pct))), 1)
            progress_callback(val, f"Restoring over USB ({val:.0f}%)")
        except (TypeError, ValueError):
            progress_callback(None, "Restoring over USB…")

    async with contextlib.AsyncExitStack() as stack:
        raw_lockdown = await _maybe_await(create_using_usbmux(serial=udid))
        lockdown = await _open_async_resource(stack, raw_lockdown)
        mb2 = await _open_async_resource(stack, Mobilebackup2Service(lockdown))

        if mode == "full":
            await _maybe_await(
                mb2.restore(
                    backup_directory=backup_root_parent,
                    system=True,
                    reboot=True,
                    copy=True,
                    settings=True,
                    remove=True,
                    password=password,
                    source=udid,
                    progress_callback=_on_progress,
                    skip_apps=False,
                )
            )
        else:
            await _maybe_await(
                mb2.restore(
                    backup_directory=backup_root_parent,
                    system=False,
                    reboot=True,
                    copy=True,
                    settings=False,
                    remove=False,
                    password=password,
                    source=udid,
                    progress_callback=_on_progress,
                    skip_apps=True,
                )
            )


def run_usb_restore_job(
    config: WorkerConfig,
    device: DeviceConfig,
    job_id: str,
    snapshot_id: str,
    mode: str,
    password: str,
    safety_backup: bool,
    cancel_event: threading.Event,
    stage_callback: Callable[[str], None] | None = None,
    progress_callback: Callable[[float | None, str | None], None] | None = None,
    log_callback: Callable[[str], None] | None = None,
) -> JobResult:
    """Guided USB restore (full or selective) with optional pre-restore safety backup."""
    started_at = utc_now_iso()
    start_mono = time.monotonic()
    current_stage = "prepare"
    temp_dirs: list[Path] = []

    def set_stage(stage: str) -> None:
        nonlocal current_stage
        current_stage = stage
        if stage_callback:
            stage_callback(stage)

    def report(pct: float | None, detail: str | None) -> None:
        if progress_callback:
            progress_callback(pct, detail)

    def emit(line: str) -> None:
        if log_callback:
            log_callback(line)

    try:
        if mode not in RESTORE_MODES:
            raise RestoreError(f"Unsupported restore mode: {mode!r}")
        if not password or not password.rstrip("\r\n"):
            raise RestoreError("iOS backup password is required for restore.")
        clean_pw = password.rstrip("\r\n")
        clean_snap = (snapshot_id or "latest").strip() or "latest"

        # Enforce USB-only connection before starting any restore operation.
        usb_devices = onboarding.list_usb_devices()
        usb_match = any(
            d.get("udid") == device.udid and d.get("connection_type", "").upper() == "USB"
            for d in usb_devices
        )
        if not usb_match:
            raise RestoreError(
                f"Device '{device.name}' ({device.udid}) is not connected over USB. "
                "Plug it in via USB, unlock it, and disable Find My iPhone before restoring."
            )

        if safety_backup:
            set_stage("safety_backup")
            report(None, "Running pre-restore USB safety backup…")
            emit("Starting mandatory pre-restore safety USB backup")
            safety_runner = BackupRunner(config)
            safety_res = safety_runner.run_backup_job(
                device=device,
                job_id=f"{job_id}-safety",
                cancel_event=cancel_event,
                usb_mode=True,
                progress_callback=report,
                log_callback=emit,
            )
            if safety_res.status != "succeeded":
                raise BackupJobError(
                    safety_res.error_code or "safety_backup_failed",
                    f"Safety backup did not succeed: {safety_res.error_message}",
                    stage="safety_backup",
                )

        if cancel_event.is_set():
            raise BackupJobError("cancelled", "Restore cancelled before transfer", stage="prepare")

        set_stage("prepare")
        report(None, "Preparing backup data for restore…")
        emit(f"Preparing {mode} restore from snapshot '{clean_snap}'")

        if clean_snap == "latest":
            latest_dir = config.device_backup_root(device.name) / "latest"
            source_udid_dir = find_backup_udid_dir(latest_dir, udid=device.udid)
            restore_root_parent = source_udid_dir.parent
        else:
            staged_root = Path(tempfile.mkdtemp(prefix="swm-restore-stage-"))
            temp_dirs.append(staged_root)
            restic_pass = read_restic_password_file(config)
            repo_dir = config.device_backup_root(device.name) / "restic-repo"
            proc = subprocess.run(
                [
                    "restic",
                    "-r",
                    str(repo_dir),
                    "--password-file",
                    str(restic_pass),
                    "restore",
                    validate_snapshot_id(clean_snap),
                    "--target",
                    str(staged_root),
                ],
                capture_output=True,
                text=True,
                timeout=3600,
                check=False,
            )
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout).strip()
                tail = detail.splitlines()[-1] if detail else f"rc={proc.returncode}"
                raise RestoreError(f"Failed restoring snapshot {clean_snap}: {tail}")
            matches = list(staged_root.rglob("Manifest.db"))
            if not matches:
                raise RestoreError(f"Snapshot {clean_snap} missing Manifest.db")
            source_udid_dir = matches[0].parent
            for cand in matches:
                if cand.parent.name == device.udid:
                    source_udid_dir = cand.parent
                    break
            restore_root_parent = source_udid_dir.parent

        _verify_backup_password(source_udid_dir, clean_pw)

        if mode != "full":
            emit(f"Cloning and pruning backup for selective '{mode}' restore (latest/ untouched)")
            clone_root = Path(tempfile.mkdtemp(prefix="swm-selective-"))
            temp_dirs.append(clone_root)
            restore_root_parent = prepare_selective_clone(
                source_udid_dir=source_udid_dir,
                clone_root=clone_root,
                udid=device.udid,
                mode=mode,
                password=clean_pw,
            )

        if cancel_event.is_set():
            raise BackupJobError("cancelled", "Restore cancelled before USB write", stage="restore")

        set_stage("restore")
        report(0.0, f"Starting {mode} USB restore — do not unplug device…")
        emit(f"Starting mobilebackup2 {mode} restore to {device.name} (USB)")
        asyncio.run(
            _execute_mobilebackup2_restore(
                udid=device.udid,
                backup_root_parent=restore_root_parent,
                mode=mode,
                password=clean_pw,
                progress_callback=report,
            )
        )

        set_stage("cleanup")
        report(None, "Cleaning up temporary restore files…")
        emit("USB restore completed; iPhone will reboot to finish applying data.")
        set_stage("done")
        return JobResult(
            job_id=job_id,
            device=device.name,
            status="succeeded",
            error_code=None,
            error_message=None,
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_seconds=max(0, int(time.monotonic() - start_mono)),
            stage="done",
            backup_bytes=None,
            progress_percent=100.0,
            progress_detail="Restore complete — iPhone is rebooting",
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
            duration_seconds=max(0, int(time.monotonic() - start_mono)),
            stage=exc.stage,
            backup_bytes=None,
        )
    except Exception as exc:
        logger.exception("USB restore job %s failed", job_id)
        return JobResult(
            job_id=job_id,
            device=device.name,
            status="failed",
            error_code="restore_failed",
            error_message=str(exc),
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_seconds=max(0, int(time.monotonic() - start_mono)),
            stage=current_stage,
            backup_bytes=None,
        )
    finally:
        for tdir in temp_dirs:
            shutil.rmtree(tdir, ignore_errors=True)
