"""Device battery & charging state probe via pymobiledevice3."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

_BATTERY_PROBE_LOCK = threading.Lock()
_BATTERY_DOMAIN = "com.apple.mobile.battery"
_REMOTEPAIRING_PORT = 49152


class BatteryProbeError(RuntimeError):
    """Raised when querying device battery status fails or times out."""


@dataclass(frozen=True, slots=True)
class BatteryStatus:
    """Normalized iOS battery & external power state."""

    battery_percent: int | None
    is_charging: bool | None
    external_connected: bool | None
    source: str
    raw: dict[str, Any]


def parse_battery_status(raw: dict[str, Any], source: str) -> BatteryStatus:
    """Normalize com.apple.mobile.battery plist values into BatteryStatus.

    iOS reports BatteryIsCharging=False when plugged in at 100% or during
    optimized-charging holds while ExternalConnected/ExternalChargeCapable
    remain True, so any external charging capability counts as is_charging=True.
    """
    if not isinstance(raw, dict):
        raise BatteryProbeError(f"Unexpected battery payload type: {type(raw).__name__}")

    pct: int | None = None
    raw_cap = raw.get("BatteryCurrentCapacity")
    if isinstance(raw_cap, (int, float)) and not isinstance(raw_cap, bool):
        pct = max(0, min(100, int(raw_cap)))

    external_connected: bool | None = None
    if "ExternalConnected" in raw:
        external_connected = bool(raw["ExternalConnected"])
    elif "ExternalChargeCapable" in raw:
        external_connected = bool(raw["ExternalChargeCapable"])

    has_charge_key = any(
        k in raw for k in ("BatteryIsCharging", "ExternalConnected", "ExternalChargeCapable")
    )
    is_charging: bool | None = None
    if has_charge_key:
        is_charging = bool(
            raw.get("BatteryIsCharging")
            or raw.get("ExternalConnected")
            or raw.get("ExternalChargeCapable")
        )

    return BatteryStatus(
        battery_percent=pct,
        is_charging=is_charging,
        external_connected=external_connected,
        source=source,
        raw=dict(raw),
    )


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


async def _probe_usbmux_battery(udid: str, timeout: float) -> BatteryStatus | None:
    from pymobiledevice3 import usbmux
    from pymobiledevice3.lockdown import create_using_usbmux

    mux_timeout = min(max(0.5, timeout), 4.0)
    mux_devices = await asyncio.wait_for(_maybe_await(usbmux.list_devices()), timeout=mux_timeout)
    matched: list[tuple[int, str]] = []
    for dev in mux_devices:
        serial = str(getattr(dev, "serial", "") or "").strip()
        if serial != udid:
            continue
        conn = str(getattr(dev, "connection_type", "") or "USB").strip()
        priority = 0 if conn.upper() == "USB" else 1
        matched.append((priority, conn))
    if not matched:
        return None

    matched.sort(key=lambda item: item[0])
    _, conn_type = matched[0]
    source = "usb" if conn_type.upper() == "USB" else "usbmux_network"

    async def _read() -> BatteryStatus:
        async with contextlib.AsyncExitStack() as stack:
            kwargs: dict[str, Any] = {"serial": udid, "autopair": False}
            if conn_type.upper() != "USB":
                try:
                    sig = inspect.signature(create_using_usbmux)
                    if "connection_type" in sig.parameters:
                        kwargs["connection_type"] = conn_type
                except (TypeError, ValueError):
                    pass
            raw_lockdown = await _maybe_await(create_using_usbmux(**kwargs))
            lockdown = await _open_resource(stack, raw_lockdown)
            raw = await _maybe_await(lockdown.get_value(domain=_BATTERY_DOMAIN))
            if not isinstance(raw, dict):
                raise BatteryProbeError(f"Lockdown returned empty battery info for {udid}")
            return parse_battery_status(raw, source=source)

    return await asyncio.wait_for(_read(), timeout=max(0.5, timeout))


async def _probe_rsd_battery(
    udid: str,
    timeout: float,
    remotepairing_address: tuple[str, int] | None = None,
) -> BatteryStatus:
    from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel

    kwargs: dict[str, Any] = {
        "serial": udid,
        "autopair": False,
        "remotepairing": True,
    }
    if remotepairing_address is not None:
        kwargs["remotepairing_address"] = remotepairing_address

    async def _read() -> BatteryStatus:
        async with UserspaceRsdTunnel(**kwargs) as rsd:
            raw = await _maybe_await(rsd.get_value(domain=_BATTERY_DOMAIN))
            if not isinstance(raw, dict):
                raise BatteryProbeError(f"RSD returned empty battery info for {udid}")
            return parse_battery_status(raw, source="remotepairing")

    return await asyncio.wait_for(_read(), timeout=max(0.5, timeout))


async def _query_device_battery_async(
    udid: str,
    ip: str | None = None,
    timeout: float = 15.0,
) -> BatteryStatus:
    deadline = time.monotonic() + max(1.0, float(timeout))

    def _remaining() -> float:
        return max(0.5, deadline - time.monotonic())

    errors: list[str] = []

    try:
        usb_status = await _probe_usbmux_battery(udid, timeout=_remaining())
        if usb_status is not None:
            return usb_status
    except Exception as exc:
        logger.debug("usbmux battery probe failed for %s: %s", udid, exc)
        errors.append(f"usbmux: {exc}")

    try:
        return await _probe_rsd_battery(udid, timeout=_remaining())
    except Exception as exc:
        logger.debug("RemotePairing Bonjour battery probe failed for %s: %s", udid, exc)
        errors.append(f"remotepairing: {exc}")

    clean_ip = ip.strip() if isinstance(ip, str) and ip.strip() else None
    if clean_ip:
        try:
            return await _probe_rsd_battery(
                udid,
                timeout=_remaining(),
                remotepairing_address=(clean_ip, _REMOTEPAIRING_PORT),
            )
        except Exception as exc:
            logger.debug(
                "RemotePairing IP (%s) battery probe failed for %s: %s",
                clean_ip,
                udid,
                exc,
            )
            errors.append(f"remotepairing({clean_ip}): {exc}")

    detail = "; ".join(errors) if errors else "device unreachable"
    raise BatteryProbeError(f"Failed querying battery for {udid}: {detail}")


def query_device_battery(
    udid: str,
    ip: str | None = None,
    timeout: float = 15.0,
) -> BatteryStatus:
    """Query device battery level and charging status via USB or Wi-Fi RemotePairing."""
    clean_udid = udid.strip() if isinstance(udid, str) else ""
    if not clean_udid:
        raise ValueError("Device UDID cannot be empty")
    with _BATTERY_PROBE_LOCK:
        return asyncio.run(
            _query_device_battery_async(
                udid=clean_udid,
                ip=ip,
                timeout=timeout,
            )
        )


def evaluate_battery_guard(
    status: BatteryStatus | None,
    min_battery_percent: int,
    require_charging: bool,
    error: str | None = None,
) -> tuple[bool, str | None]:
    """Evaluate whether a scheduled backup should proceed under battery guard rules."""
    if min_battery_percent <= 0 and not require_charging:
        return (True, None)

    if status is None:
        return (False, f"Battery check skipped: {error or 'device unreachable'}")

    if min_battery_percent > 0:
        if status.battery_percent is None:
            return (False, "Battery level unavailable")
        if status.battery_percent < min_battery_percent:
            return (
                False,
                f"Battery {status.battery_percent}% below minimum {min_battery_percent}%",
            )

    if require_charging and status.is_charging is not True:
        return (False, "Device is not connected to power / charging")

    return (True, None)
