"""Webhook & push notification dispatcher with secret-safe error scrubbing."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from typing import Any
from urllib.parse import unquote, urlsplit, urlunsplit

from iphone_backup_worker.config import (
    SECRET_FIELDS,
    URL_SECRET_FIELDS,
    ConfigError,
    WorkerConfig,
    load_settings,
    merge_settings_update,
    validate_http_url,
)
from iphone_backup_worker.runner import JobResult, _fmt_bytes, _fmt_duration, utc_now_iso

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 10.0
_FAILURE_DEDUP_SECONDS = 24 * 3600
_USER_AGENT = "ios-backup-vault/1.0"

_DISCORD_COLORS: dict[str, int] = {
    "success": 0x22C55E,
    "failure": 0xEF4444,
    "pairing_expired": 0xEF4444,
    "overdue": 0xF59E0B,
    "test": 0x38BDF8,
}

_TELEGRAM_TOKEN_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")
_DISCORD_WEBHOOK_RE = re.compile(
    r"https?://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/\S+",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"Bearer\s+\S+", re.IGNORECASE)
_BASIC_RE = re.compile(r"Basic\s+[A-Za-z0-9+/=]+", re.IGNORECASE)
_URL_USERINFO_RE = re.compile(r"://[^/\s@]+@")


class NotificationError(RuntimeError):
    """Raised when sending a notification fails."""


def collect_secrets(settings: dict[str, Any]) -> list[str]:
    """Collect all configured notification secret strings for scrubbing."""
    notif = settings.get("notifications")
    if not isinstance(notif, dict):
        return []
    secrets: list[str] = []
    for field_name in SECRET_FIELDS:
        val = notif.get(field_name)
        if isinstance(val, str) and val.strip():
            clean = val.strip()
            secrets.append(clean)
            if field_name in URL_SECRET_FIELDS:
                try:
                    parsed = urlsplit(clean)
                except ValueError:
                    continue
                if parsed.username is not None or parsed.password is not None:
                    if "@" in parsed.netloc:
                        userinfo = parsed.netloc.rsplit("@", 1)[0]
                        if userinfo:
                            secrets.append(f"{userinfo}@")
                    if parsed.password:
                        secrets.append(parsed.password)
                        decoded_pw = unquote(parsed.password)
                        if decoded_pw:
                            secrets.append(decoded_pw)
                    raw_user = unquote(parsed.username or "")
                    raw_pass = unquote(parsed.password or "")
                    basic_tok = base64.b64encode(f"{raw_user}:{raw_pass}".encode("utf-8")).decode(
                        "ascii"
                    )
                    if basic_tok:
                        secrets.append(basic_tok)
    return secrets


def sanitize_error_message(msg: str, secrets: Iterable[str] = ()) -> str:
    """Scrub all configured secrets, webhook URLs, and auth tokens from text."""
    text = str(msg or "")
    unique_secrets = sorted({s for s in secrets if s}, key=len, reverse=True)
    for secret in unique_secrets:
        text = text.replace(secret, "[REDACTED]")
    text = _TELEGRAM_TOKEN_RE.sub("bot[REDACTED]", text)
    text = _DISCORD_WEBHOOK_RE.sub("https://discord.com/api/webhooks/[REDACTED]", text)
    text = _BEARER_RE.sub("Bearer [REDACTED]", text)
    text = _BASIC_RE.sub("Basic [REDACTED]", text)
    text = _URL_USERINFO_RE.sub("://[REDACTED]@", text)
    if len(text) > 500:
        return text[:497] + "..."
    return text


def _default_http_post(
    url: str,
    body: bytes,
    headers: dict[str, str],
    timeout: float = _DEFAULT_TIMEOUT,
) -> tuple[int, str]:
    clean_url = validate_http_url(url, "notification_url")
    if not clean_url:
        raise NotificationError("Notification URL is empty")
    req_headers = dict(headers)
    parsed = urlsplit(clean_url)
    if parsed.username is not None or parsed.password is not None:
        host = parsed.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        netloc = f"{host}:{parsed.port}" if parsed.port is not None else host
        clean_url = urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))
        has_auth = any(k.lower() == "authorization" for k in req_headers)
        if not has_auth:
            raw_user = unquote(parsed.username or "")
            raw_pass = unquote(parsed.password or "")
            basic_token = base64.b64encode(f"{raw_user}:{raw_pass}".encode("utf-8")).decode("ascii")
            req_headers["Authorization"] = f"Basic {basic_token}"
    req = urllib.request.Request(clean_url, data=body, headers=req_headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            raw = resp.read(4096)
            text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else ""
            return (status, text)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            raw_err = exc.read(512)
            if isinstance(raw_err, bytes):
                detail = raw_err.decode("utf-8", errors="replace").strip()
        except Exception:
            detail = ""
        suffix = f": {detail}" if detail else ""
        raise NotificationError(f"HTTP {exc.code}{suffix}") from exc
    except urllib.error.URLError as exc:
        raise NotificationError(f"Request failed: {exc.reason}") from exc


def _clean_header_value(value: str) -> str:
    return re.sub(r"[\r\n]+", " ", value).strip()


class NotificationDispatcher:
    """Dispatches backup, overdue, and test alerts via Discord/Telegram/Ntfy/Generic webhooks."""

    def __init__(
        self,
        config: WorkerConfig,
        http_post: Callable[[str, bytes, dict[str, str], float], Any] | None = None,
        now_fn: Callable[[], float] | None = None,
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> None:
        self.config = config
        self._http_post = http_post or _default_http_post
        self._now_fn = now_fn or time.time
        self._timeout = float(timeout)
        self._lock = threading.Lock()
        self._failure_dedup: dict[tuple[str, str], float] = {}

    def _clear_device_failure_dedup(self, device: str) -> None:
        with self._lock:
            keys = [k for k in self._failure_dedup if k[0] == device]
            for k in keys:
                del self._failure_dedup[k]

    def _is_failure_deduped(self, device: str, error_code: str, now: float) -> bool:
        key = (device, error_code)
        with self._lock:
            last_sent = self._failure_dedup.get(key)
            return last_sent is not None and (now - last_sent) < _FAILURE_DEDUP_SECONDS

    def _record_failure_sent(self, device: str, error_code: str, now: float) -> None:
        with self._lock:
            self._failure_dedup[(device, error_code)] = now

    def _build_request(
        self,
        notif: dict[str, Any],
        *,
        event: str,
        title: str,
        description: str,
        device: str | None = None,
        status: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        duration_seconds: int | None = None,
        backup_bytes: int | None = None,
        timestamp_iso: str | None = None,
    ) -> tuple[str, bytes, dict[str, str]]:
        provider = str(notif.get("provider") or "none").strip()
        ts = timestamp_iso or utc_now_iso()

        if provider == "discord":
            url = validate_http_url(
                notif.get("discord_webhook_url", ""), "notifications.discord_webhook_url"
            )
            if not url:
                raise NotificationError("Discord webhook URL is not configured")
            payload = {
                "embeds": [
                    {
                        "title": title,
                        "description": description,
                        "color": _DISCORD_COLORS.get(event, 0x38BDF8),
                        "timestamp": ts,
                    }
                ]
            }
            headers = {
                "Content-Type": "application/json",
                "User-Agent": _USER_AGENT,
            }
            return (url, json.dumps(payload).encode("utf-8"), headers)

        if provider == "telegram":
            token = str(notif.get("telegram_bot_token") or "").strip()
            chat_id = str(notif.get("telegram_chat_id") or "").strip()
            if not token or not chat_id:
                raise NotificationError("Telegram bot token and chat ID are required")
            url = validate_http_url(
                f"https://api.telegram.org/bot{token}/sendMessage",
                "telegram_api_url",
            )
            payload = {
                "chat_id": chat_id,
                "text": f"{title}\n\n{description}",
                "disable_web_page_preview": True,
            }
            headers = {
                "Content-Type": "application/json",
                "User-Agent": _USER_AGENT,
            }
            return (url, json.dumps(payload).encode("utf-8"), headers)

        if provider == "ntfy":
            url = validate_http_url(notif.get("ntfy_url", ""), "notifications.ntfy_url")
            if not url:
                raise NotificationError("ntfy URL is not configured")
            priority = "high" if event in ("failure", "pairing_expired") else "default"
            tags = {
                "success": "white_check_mark,iphone",
                "failure": "rotating_light,iphone",
                "pairing_expired": "key,warning",
                "overdue": "hourglass_flowing_sand,warning",
                "test": "bell",
            }.get(event, "bell")
            headers = {
                "Content-Type": "text/plain; charset=utf-8",
                "Title": _clean_header_value(title),
                "Priority": priority,
                "Tags": tags,
                "User-Agent": _USER_AGENT,
            }
            ntfy_token = str(notif.get("ntfy_token") or "").strip()
            if ntfy_token:
                headers["Authorization"] = f"Bearer {_clean_header_value(ntfy_token)}"
            return (url, description.encode("utf-8"), headers)

        if provider == "generic":
            url = validate_http_url(
                notif.get("generic_webhook_url", ""), "notifications.generic_webhook_url"
            )
            if not url:
                raise NotificationError("Generic webhook URL is not configured")
            payload = {
                "event": event,
                "device": device,
                "status": status,
                "error_code": error_code,
                "error_message": error_message,
                "duration_seconds": duration_seconds,
                "backup_bytes": backup_bytes,
                "timestamp": ts,
                "title": title,
                "message": description,
            }
            body_bytes = json.dumps(payload).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                "User-Agent": _USER_AGENT,
            }
            secret = str(notif.get("generic_webhook_secret") or "").strip()
            if secret:
                sig = hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
                headers["X-Webhook-Signature"] = f"sha256={sig}"
            return (url, body_bytes, headers)

        raise NotificationError(f"Unsupported notification provider: {provider!r}")

    def _send(
        self,
        settings: dict[str, Any],
        **kwargs: Any,
    ) -> None:
        notif = settings["notifications"]
        secrets = collect_secrets(settings)
        try:
            url, body, headers = self._build_request(notif, **kwargs)
            validate_http_url(url, "notification_url")
            resp = self._http_post(url, body, headers, self._timeout)
            if isinstance(resp, tuple) and len(resp) >= 1:
                status_code = resp[0]
                detail = str(resp[1]) if len(resp) > 1 else ""
                if isinstance(status_code, int) and status_code >= 400:
                    raise NotificationError(f"HTTP {status_code}: {detail[:200]}")
        except Exception as exc:
            clean_msg = sanitize_error_message(str(exc), secrets)
            raise NotificationError(clean_msg) from exc

    def notify_job_result(self, result: JobResult, job_type: str = "backup") -> bool:
        """Dispatch job completion notification according to settings and dedup rules."""
        if job_type not in ("backup", "restore"):
            return False
        if result.status == "cancelled":
            return False

        if result.status == "succeeded":
            self._clear_device_failure_dedup(result.device)
            if job_type == "restore":
                return False

        try:
            settings = load_settings(self.config)
        except ConfigError as exc:
            logger.warning("Could not load settings for notification dispatch: %s", exc)
            return False

        notif = settings["notifications"]
        if not notif.get("enabled") or notif.get("provider") == "none":
            return False

        events = notif.get("events") or {}

        if result.status == "succeeded":
            if not events.get("success", True):
                return False
            size_str = (
                _fmt_bytes(result.backup_bytes)
                if result.backup_bytes is not None
                else "unknown size"
            )
            dur_str = _fmt_duration(result.duration_seconds)
            title = f"iOS Backup Vault: Backup Succeeded — {result.device}"
            description = (
                f"Encrypted backup for {result.device} completed in {dur_str} ({size_str})."
            )
            try:
                self._send(
                    settings,
                    event="success",
                    title=title,
                    description=description,
                    device=result.device,
                    status=result.status,
                    error_code=result.error_code,
                    error_message=result.error_message,
                    duration_seconds=result.duration_seconds,
                    backup_bytes=result.backup_bytes,
                    timestamp_iso=result.finished_at or utc_now_iso(),
                )
                return True
            except NotificationError as exc:
                logger.warning("Failed sending success notification: %s", exc)
                return False

        if result.status == "failed":
            err_code = result.error_code or "backup_failed"
            sched_enabled = bool((settings.get("scheduler") or {}).get("enabled", False))
            if sched_enabled and err_code in ("passcode_timeout", "device_unreachable"):
                logger.debug(
                    "Suppressing failure notification for %s (%s) "
                    "while scheduler retry loop is active",
                    result.device,
                    err_code,
                )
                return False
            if err_code == "pairing_expired":
                if not (events.get("pairing_expired", True) or events.get("failure", True)):
                    return False
                event = "pairing_expired"
                title = f"iOS Backup Vault: Pairing Expired — {result.device}"
                detail = result.error_message or "Device pairing record invalid or untrusted."
                description = (
                    f"{detail}\n"
                    f"Reconnect via USB and run: ios-backup-vault pair --name {result.device}"
                )
            else:
                if not events.get("failure", True):
                    return False
                event = "failure"
                title = f"iOS Backup Vault: Backup Failed — {result.device}"
                detail = result.error_message or f"Job failed at stage '{result.stage}'."
                description = f"Error ({err_code}) at stage '{result.stage}': {detail}"

            now = float(self._now_fn())
            if self._is_failure_deduped(result.device, err_code, now):
                logger.debug(
                    "Skipping duplicate failure alert for %s (%s) within 24h window",
                    result.device,
                    err_code,
                )
                return False

            try:
                self._send(
                    settings,
                    event=event,
                    title=title,
                    description=description,
                    device=result.device,
                    status=result.status,
                    error_code=err_code,
                    error_message=result.error_message,
                    duration_seconds=result.duration_seconds,
                    backup_bytes=result.backup_bytes,
                    timestamp_iso=result.finished_at or utc_now_iso(),
                )
                self._record_failure_sent(result.device, err_code, now)
                return True
            except NotificationError as exc:
                logger.warning("Failed sending %s notification: %s", event, exc)
                return False

        return False

    def notify_overdue(self, device: str, hours: float) -> bool:
        """Dispatch an overdue backup alert for a device."""
        try:
            settings = load_settings(self.config)
        except ConfigError as exc:
            logger.warning("Could not load settings for overdue notification: %s", exc)
            return False

        notif = settings["notifications"]
        if not notif.get("enabled") or notif.get("provider") == "none":
            return False
        events = notif.get("events") or {}
        if not events.get("overdue", True):
            return False

        days = hours / 24.0
        title = f"iOS Backup Vault: Backup Overdue — {device}"
        description = (
            f"Device {device} has not completed a successful backup in "
            f"{days:.1f} days ({hours:.0f} hours)."
        )
        ts = datetime.fromtimestamp(float(self._now_fn()), tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        try:
            self._send(
                settings,
                event="overdue",
                title=title,
                description=description,
                device=device,
                status="overdue",
                error_code="overdue",
                error_message=description,
                timestamp_iso=ts,
            )
            return True
        except NotificationError as exc:
            logger.warning("Failed sending overdue notification for %s: %s", device, exc)
            return False

    def send_test(self, settings_override: dict[str, Any] | None = None) -> dict[str, Any]:
        """Dispatch a synchronous test notification, merging stored secrets if masked."""
        saved = load_settings(self.config)
        if settings_override is not None:
            if not isinstance(settings_override, dict):
                raise NotificationError("settings_override must be an object")
            if "notifications" in settings_override or "scheduler" in settings_override:
                incoming = settings_override
            else:
                incoming = {"notifications": settings_override}
            try:
                effective = merge_settings_update(saved, incoming)
            except ValueError as exc:
                secrets = collect_secrets(saved)
                raise NotificationError(sanitize_error_message(str(exc), secrets)) from exc
        else:
            effective = saved

        provider = str(effective["notifications"].get("provider") or "none")
        if provider == "none":
            raise NotificationError("Select a notification provider before sending a test alert.")

        ts = datetime.fromtimestamp(float(self._now_fn()), tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        self._send(
            effective,
            event="test",
            title="iOS Backup Vault: Test Notification",
            description="Notifications are configured and working for iOS Backup Vault.",
            device="test-device",
            status="test",
            timestamp_iso=ts,
        )
        return {"status": "sent", "provider": provider}
