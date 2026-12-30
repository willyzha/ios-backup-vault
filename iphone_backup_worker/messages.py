"""Zero-stored-password native Messages reader, search, media transcoding & ZIP export."""

from __future__ import annotations

import io
import logging
import mimetypes
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from iphone_backup_worker.config import (
    ConfigError,
    WorkerConfig,
    read_restic_password_file,
    validate_device_name,
)
from iphone_backup_worker.runner import BackupRunner, find_backup_udid_dir, make_job_id

logger = logging.getLogger(__name__)

_SMS_DB_FILE_ID = "3d0d7e5fb2ce288813306e4d4636395e047a3d28"
_ADDRESSBOOK_FILE_ID = "31bb7ba8914766d4ba40d6dfb6113c8b614be442"
_APPLE_EPOCH_OFFSET = 978307200
IDLE_TTL_SECONDS = 1800

_SMS_DB_DOMAIN = "HomeDomain"
_SMS_DB_RELPATH = "Library/SMS/sms.db"
_ADDRESSBOOK_DOMAIN = "HomeDomain"
_ADDRESSBOOK_RELPATH = "Library/AddressBook/AddressBook.sqlitedb"

_OBJECT_REPLACEMENT = "\ufffc"
_HEIC_EXTS = {".heic", ".heif"}
_HEIC_MIMES = {"image/heic", "image/heif", "image/heic-sequence", "image/heif-sequence"}
_SAFE_SNAPSHOT_RE = re.compile(r"^[A-Za-z0-9]{4,64}$")

_HEIF_REGISTERED = False
_HEIF_LOCK = threading.Lock()


class InvalidPasswordError(ValueError):
    """Raised when an iOS backup password is empty or fails decryption."""


class SessionNotFoundError(KeyError):
    """Raised when a Messages unlock session ID is missing, locked, or expired."""


class ArchiveError(RuntimeError):
    """Raised when reading, staging, or exporting a Messages backup fails."""


def _ensure_heif_registered() -> None:
    global _HEIF_REGISTERED
    if _HEIF_REGISTERED:
        return
    with _HEIF_LOCK:
        if _HEIF_REGISTERED:
            return
        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
            _HEIF_REGISTERED = True
        except Exception as exc:
            logger.debug("pillow_heif registration failed: %s", exc)


def apple_timestamp_to_iso(raw_ts: int | float | None) -> str | None:
    """Convert an Apple CoreData timestamp (seconds or nanoseconds since 2001-01-01) to ISO."""
    if raw_ts is None:
        return None
    try:
        val = float(raw_ts)
    except (TypeError, ValueError):
        return None
    if val == 0:
        return None
    # Modern iOS stores nanoseconds since 2001-01-01 (~10^17..10^18).
    if abs(val) > 1e12:
        val /= 1_000_000_000.0
    elif abs(val) > 1e10:
        val /= 1_000_000.0
    unix_ts = val + _APPLE_EPOCH_OFFSET
    try:
        return datetime.fromtimestamp(unix_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OSError, OverflowError, ValueError):
        return None


def decode_attributed_body(blob: bytes | memoryview | None) -> str | None:
    """Extract UTF-8 message text from an Apple NSAttributedString typedstream blob."""
    if not blob:
        return None
    data = bytes(blob)
    # Standard typedstream layout places "NSString" followed by "+<len><utf8-bytes>".
    for marker in (b"NSString", b"NSMutableString"):
        idx = data.find(marker)
        if idx == -1:
            continue
        cursor = idx + len(marker)
        # Advance up to 8 bytes looking for the typedstream '+' marker (0x2b).
        plus_idx = data.find(b"+", cursor, min(len(data), cursor + 12))
        if plus_idx == -1:
            continue
        pos = plus_idx + 1
        if pos >= len(data):
            continue
        length = data[pos]
        pos += 1
        if length == 0x81 and pos + 2 <= len(data):
            length = int.from_bytes(data[pos : pos + 2], "little")
            pos += 2
        elif length == 0x82 and pos + 3 <= len(data):
            length = int.from_bytes(data[pos : pos + 3], "little")
            pos += 3
        elif length == 0x83 and pos + 4 <= len(data):
            length = int.from_bytes(data[pos : pos + 4], "little")
            pos += 4
        if length <= 0 or pos + length > len(data):
            continue
        raw_text = data[pos : pos + length]
        try:
            text = raw_text.decode("utf-8")
        except UnicodeDecodeError:
            text = raw_text.decode("utf-8", errors="replace")
        # Strip trailing NUL or control markers that sometimes sneak in on odd blobs.
        text = text.strip("\x00")
        if text:
            return text
    return None


def normalize_handle(handle: str | None) -> str:
    """Normalize a phone number or email address for contact dictionary matching."""
    if not handle:
        return ""
    raw = handle.strip()
    if not raw:
        return ""
    if "@" in raw:
        return raw.lower()
    digits = re.sub(r"\D+", "", raw)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) >= 7:
        return digits
    return raw.lower()


def load_contacts_map(addressbook_db: Path | None) -> dict[str, str]:
    """Build a normalized phone/email -> display name map from AddressBook.sqlitedb."""
    if addressbook_db is None or not addressbook_db.is_file():
        return {}
    mapping: dict[str, str] = {}
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(addressbook_db), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT p.First, p.Last, p.Organization, mv.value
            FROM ABPerson p
            JOIN ABMultiValue mv ON mv.record_id = p.ROWID
            WHERE mv.property IN (3, 4) AND mv.value IS NOT NULL
            """
        ).fetchall()
        for row in rows:
            first = (row["First"] or "").strip() if isinstance(row["First"], str) else ""
            last = (row["Last"] or "").strip() if isinstance(row["Last"], str) else ""
            org_raw = row["Organization"]
            org = (org_raw or "").strip() if isinstance(org_raw, str) else ""
            display = " ".join(part for part in (first, last) if part).strip() or org
            value = row["value"]
            if not display or not isinstance(value, str):
                continue
            norm = normalize_handle(value)
            if norm:
                mapping[norm] = display
            raw_lower = value.strip().lower()
            if raw_lower:
                mapping.setdefault(raw_lower, display)
    except sqlite3.Error as exc:
        logger.debug("Could not read AddressBook.sqlitedb: %s", exc)
    finally:
        if conn is not None:
            conn.close()
    return mapping


def _resolve_contact_name(contacts: dict[str, str], identifier: str | None) -> str:
    if not identifier:
        return "Unknown"
    raw = identifier.strip()
    if not raw:
        return "Unknown"
    norm = normalize_handle(raw)
    if norm and norm in contacts:
        return contacts[norm]
    if raw.lower() in contacts:
        return contacts[raw.lower()]
    return raw


def transcode_attachment_bytes(
    raw: bytes,
    filename: str | None,
    mime_type: str | None,
) -> tuple[bytes, str, bool]:
    """Transcode HEIC/HEIF image bytes to JPEG for browser viewing.

    Returns ``(data, content_type, transcoded)``.
    """
    ext = Path(filename or "").suffix.lower()
    mime = (mime_type or "").split(";", 1)[0].strip().lower()
    is_heic = ext in _HEIC_EXTS or mime in _HEIC_MIMES
    if not mime:
        guessed, _ = mimetypes.guess_type(filename or "")
        mime = guessed or "application/octet-stream"

    if not is_heic:
        return (raw, mime, False)

    try:
        _ensure_heif_registered()
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(raw)) as img:
            oriented = ImageOps.exif_transpose(img)
            rgb = oriented.convert("RGB")
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=88)
            return (buf.getvalue(), "image/jpeg", True)
    except Exception as exc:
        logger.warning("HEIC transcoding failed for %s: %s", filename, exc)
        return (raw, mime or "image/heic", False)


def _stage_sparse_snapshot(
    config: WorkerConfig,
    device_name: str,
    udid: str,
    snapshot_id: str,
    target_dir: Path,
    timeout: int = 300,
) -> Path:
    """Restore only backup metadata + sms.db + AddressBook from a Restic snapshot."""
    if not _SAFE_SNAPSHOT_RE.fullmatch(snapshot_id):
        raise ArchiveError(f"Invalid Restic snapshot ID: {snapshot_id!r}")
    restic_pass = read_restic_password_file(config)
    repo_dir = config.device_backup_root(device_name) / "restic-repo"
    if not (repo_dir / "config").is_file():
        raise ArchiveError(f"No restic repository found for '{device_name}'")

    target_dir.mkdir(parents=True, exist_ok=True)
    includes = [
        "*/Manifest.plist",
        "*/Manifest.db",
        "*/Info.plist",
        "*/Status.plist",
        f"*/{_SMS_DB_FILE_ID[:2]}/{_SMS_DB_FILE_ID}",
        f"*/{_ADDRESSBOOK_FILE_ID[:2]}/{_ADDRESSBOOK_FILE_ID}",
    ]
    cmd = [
        "restic",
        "-r",
        str(repo_dir),
        "--password-file",
        str(restic_pass),
        "restore",
        snapshot_id,
        "--target",
        str(target_dir),
    ]
    for pattern in includes:
        cmd.extend(["--include", pattern])

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ArchiveError(f"Timed out staging Restic snapshot {snapshot_id}") from exc
    except OSError as exc:
        raise ArchiveError(f"Failed executing restic: {exc}") from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        tail = detail.splitlines()[-1] if detail else f"rc={proc.returncode}"
        raise ArchiveError(f"Restic sparse restore failed: {tail}")

    found = list(target_dir.rglob("Manifest.db"))
    for cand in found:
        if cand.parent.name == udid:
            return cand.parent
    if found:
        return found[0].parent
    raise ArchiveError(f"Snapshot {snapshot_id} does not contain a Manifest.db backup")


def _fetch_sparse_blob(
    config: WorkerConfig,
    device_name: str,
    snapshot_id: str,
    file_id: str,
    target_dir: Path,
    timeout: int = 120,
) -> Path | None:
    """Restore a single encrypted backup blob from a Restic snapshot on demand."""
    if not _SAFE_SNAPSHOT_RE.fullmatch(snapshot_id):
        return None
    if not re.fullmatch(r"[0-9a-fA-F]{40}", file_id):
        return None
    restic_pass = read_restic_password_file(config)
    repo_dir = config.device_backup_root(device_name) / "restic-repo"
    if not (repo_dir / "config").is_file():
        return None

    rel_blob = f"{file_id[:2]}/{file_id}"
    cmd = [
        "restic",
        "-r",
        str(repo_dir),
        "--password-file",
        str(restic_pass),
        "restore",
        snapshot_id,
        "--target",
        str(target_dir),
        "--include",
        f"*/{rel_blob}",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("On-demand blob fetch failed for %s: %s", file_id, exc)
        return None

    if proc.returncode != 0:
        logger.warning(
            "Restic blob restore returned rc=%d for %s: %s",
            proc.returncode,
            file_id,
            (proc.stderr or proc.stdout).strip()[:200],
        )
        return None

    matches = list(target_dir.rglob(file_id))
    for match in matches:
        if match.is_file() and match.parent.name == file_id[:2]:
            return match
    return None


def _normalize_attachment_relpath(raw_filename: str | None) -> tuple[str, str] | None:
    """Map an sms.db attachment.filename path to (domain, relative_path) in Manifest.db."""
    if not raw_filename or not isinstance(raw_filename, str):
        return None
    cleaned = raw_filename.strip().replace("\\", "/")
    if not cleaned:
        return None
    if cleaned.startswith("~/"):
        return ("MediaDomain", cleaned[2:])
    if cleaned.startswith("/var/mobile/"):
        return ("MediaDomain", cleaned[len("/var/mobile/") :])
    if cleaned.startswith("Library/"):
        return ("MediaDomain", cleaned)
    return ("MediaDomain", cleaned.lstrip("/"))


def _decrypt_entry_bytes(
    backup: Any,
    entry_meta: dict[str, Any],
    blob_path: Path,
) -> bytes:
    """Decrypt an iOS backup blob in RAM using pyiosbackup's keybag."""
    raw = blob_path.read_bytes()
    if not backup.is_encrypted:
        return raw
    from cryptography.hazmat.primitives import padding

    decrypted = backup.keybag.decrypt(raw, entry_meta["encryption_key"])
    unpadder = padding.PKCS7(128).unpadder()
    return unpadder.update(decrypted) + unpadder.finalize()


@dataclass
class MessageSession:
    """Active unlocked Messages reader session kept in memory with private 0700 temp dir."""

    session_id: str
    device: str
    udid: str
    snapshot_id: str
    backup_dir: Path
    session_dir: Path
    backup: Any
    manifest_db_path: Path
    sms_db_path: Path
    addressbook_db_path: Path | None
    manifest_conn: sqlite3.Connection
    sms_conn: sqlite3.Connection
    contacts: dict[str, str]
    password: str
    backup_date: str | None
    ios_version: str | None
    lock: threading.Lock = field(default_factory=threading.Lock)
    created_at: float = field(default_factory=time.monotonic)
    last_access: float = field(default_factory=time.monotonic)
    _sparse_root: Path | None = None
    _closed: bool = False

    def touch(self) -> None:
        self.last_access = time.monotonic()

    def close(self) -> None:
        with self.lock:
            if self._closed:
                return
            self._closed = True
            self.password = ""
            for conn in (self.sms_conn, self.manifest_conn):
                try:
                    conn.close()
                except Exception:
                    pass
            try:
                old_conn = getattr(getattr(self.backup, "_manifest_db", None), "_conn", None)
                if old_conn is not None:
                    old_conn.close()
            except Exception:
                pass
            shutil.rmtree(self.session_dir, ignore_errors=True)
            if self._sparse_root is not None:
                shutil.rmtree(self._sparse_root, ignore_errors=True)

    def _lookup_manifest_entry(
        self,
        domain: str,
        relative_path: str,
    ) -> dict[str, Any] | None:
        """Parameterized Manifest.db lookup (safe against apostrophes in filenames)."""
        from pyiosbackup.manifest_dbs.sqlite3 import ManifestDbSqlite3

        row = self.manifest_conn.execute(
            "SELECT fileID, domain, relativePath, file FROM Files "
            "WHERE domain = ? AND relativePath = ? LIMIT 1",
            (domain, relative_path),
        ).fetchone()
        if row is None:
            return None
        return ManifestDbSqlite3._load_entry(row)

    def _resolve_blob_path(
        self,
        config: WorkerConfig,
        file_id: str,
    ) -> Path | None:
        """Find encrypted blob on disk or fetch lazily from Restic snapshot."""
        direct = self.backup_dir / file_id[:2] / file_id
        if direct.is_file():
            return direct
        flat = self.backup_dir / file_id
        if flat.is_file():
            return flat
        if self.snapshot_id == "latest":
            return None
        blob_cache = self.session_dir / "blobs"
        blob_cache.mkdir(parents=True, exist_ok=True)
        fetched = _fetch_sparse_blob(
            config=config,
            device_name=self.device,
            snapshot_id=self.snapshot_id,
            file_id=file_id,
            target_dir=blob_cache,
        )
        return fetched

    def _read_attachment_row(self, attachment_id: int) -> sqlite3.Row | None:
        return self.sms_conn.execute(
            """
            SELECT ROWID, filename, mime_type, transfer_name, uti, total_bytes
            FROM attachment
            WHERE ROWID = ?
            LIMIT 1
            """,
            (attachment_id,),
        ).fetchone()


class MessageSessionManager:
    """Thread-safe manager for ephemeral unlocked Messages sessions."""

    def __init__(self, ttl_seconds: int = IDLE_TTL_SECONDS) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, MessageSession] = {}
        self.ttl_seconds = ttl_seconds

    def _evict_expired_locked(self) -> list[MessageSession]:
        now = time.monotonic()
        expired_ids = [
            sid
            for sid, sess in self._sessions.items()
            if (now - sess.last_access) >= self.ttl_seconds
        ]
        return [self._sessions.pop(sid) for sid in expired_ids]

    def _evict_expired(self) -> None:
        with self._lock:
            expired = self._evict_expired_locked()
        for sess in expired:
            logger.info("Auto-locking idle Messages session for '%s'", sess.device)
            sess.close()

    def _get(self, session_id: str) -> MessageSession:
        self._evict_expired()
        if not session_id:
            raise SessionNotFoundError("Missing Messages session token")
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None or sess._closed:
                raise SessionNotFoundError("Messages session is locked or expired")
            sess.touch()
            return sess

    def unlock(
        self,
        config: WorkerConfig,
        device_name: str,
        password: str,
        snapshot_id: str = "latest",
    ) -> dict[str, Any]:
        """Unlock a device backup (latest or sparse Restic snapshot) into a private session."""
        self._evict_expired()
        safe_name = validate_device_name(device_name)
        dev = config.devices.get(safe_name)
        if dev is None:
            raise KeyError(safe_name)
        if not isinstance(password, str) or not password.rstrip("\r\n"):
            raise InvalidPasswordError("Backup password is required")
        clean_pw = password.rstrip("\r\n")
        clean_snap = (snapshot_id or "latest").strip() or "latest"

        session_dir = Path(tempfile.mkdtemp(prefix="swm-msg-"))
        os.chmod(session_dir, 0o700)
        sparse_root: Path | None = None
        leaked_manifest_path: Path | None = None
        backup: Any = None
        manifest_conn: sqlite3.Connection | None = None
        sms_conn: sqlite3.Connection | None = None

        try:
            if clean_snap == "latest":
                latest_dir = config.device_backup_root(safe_name) / "latest"
                try:
                    backup_dir = find_backup_udid_dir(latest_dir, udid=dev.udid)
                except Exception as exc:
                    raise ArchiveError(f"No latest backup found for '{safe_name}'") from exc
            else:
                sparse_root = Path(tempfile.mkdtemp(prefix="swm-sparse-"))
                os.chmod(sparse_root, 0o700)
                backup_dir = _stage_sparse_snapshot(
                    config=config,
                    device_name=safe_name,
                    udid=dev.udid,
                    snapshot_id=clean_snap,
                    target_dir=sparse_root,
                )

            from pyiosbackup import Backup
            from pyiosbackup.exceptions import (
                BackupPasswordIsRequired,
                CorruptedEntryError,
                PyIosBackupException,
            )

            try:
                backup = Backup.from_path(backup_dir, password=clean_pw)
            except BackupPasswordIsRequired as exc:
                raise InvalidPasswordError("Backup password is required") from exc
            except (CorruptedEntryError, PyIosBackupException, ValueError) as exc:
                raise InvalidPasswordError(
                    "Could not decrypt backup — check your iOS backup password."
                ) from exc
            except Exception as exc:
                lower = str(exc).lower()
                if any(
                    tok in lower for tok in ("password", "keybag", "decrypt", "padding", "magic")
                ):
                    raise InvalidPasswordError("Incorrect iOS backup password.") from exc
                raise ArchiveError(f"Failed opening backup: {exc}") from exc

            # Copy pyiosbackup's decrypted Manifest.db temp file into our 0700 session_dir
            # and immediately close + unlink the leaked tempfile.
            raw_mdb = getattr(backup, "_manifest_db", None)
            raw_mdb_path = getattr(raw_mdb, "path", None)
            if raw_mdb_path is None:
                raw_mdb_path = getattr(raw_mdb, "_path", None)
            manifest_db_path = session_dir / "Manifest.db"
            if raw_mdb_path is not None and Path(raw_mdb_path).is_file():
                leaked_manifest_path = Path(raw_mdb_path)
                shutil.copy2(leaked_manifest_path, manifest_db_path)
                try:
                    old_conn = getattr(raw_mdb, "_conn", None)
                    if old_conn is not None:
                        old_conn.close()
                except Exception:
                    pass
                try:
                    leaked_manifest_path.unlink(missing_ok=True)
                except OSError:
                    pass
                leaked_manifest_path = None
            else:
                raise ArchiveError("Decrypted Manifest.db was not produced by pyiosbackup")

            manifest_conn = sqlite3.connect(str(manifest_db_path), check_same_thread=False)
            manifest_conn.row_factory = sqlite3.Row

            sms_meta = self._lookup_entry_static(manifest_conn, _SMS_DB_DOMAIN, _SMS_DB_RELPATH)
            if sms_meta is None:
                raise ArchiveError("sms.db was not found inside this backup.")
            sms_blob = self._find_initial_blob(backup_dir, sms_meta["file_id"])
            if sms_blob is None:
                raise ArchiveError("Encrypted sms.db blob is missing from this backup/snapshot.")
            sms_bytes = _decrypt_entry_bytes(backup, sms_meta, sms_blob)
            sms_db_path = session_dir / "sms.db"
            sms_db_path.write_bytes(sms_bytes)
            os.chmod(sms_db_path, 0o600)

            addressbook_db_path: Path | None = None
            ab_meta = self._lookup_entry_static(
                manifest_conn, _ADDRESSBOOK_DOMAIN, _ADDRESSBOOK_RELPATH
            )
            if ab_meta is not None:
                ab_blob = self._find_initial_blob(backup_dir, ab_meta["file_id"])
                if ab_blob is not None:
                    try:
                        ab_bytes = _decrypt_entry_bytes(backup, ab_meta, ab_blob)
                        ab_path = session_dir / "AddressBook.sqlitedb"
                        ab_path.write_bytes(ab_bytes)
                        os.chmod(ab_path, 0o600)
                        addressbook_db_path = ab_path
                    except Exception as exc:
                        logger.warning("Could not decrypt AddressBook.sqlitedb: %s", exc)

            contacts = load_contacts_map(addressbook_db_path)
            sms_conn = sqlite3.connect(str(sms_db_path), check_same_thread=False)
            sms_conn.row_factory = sqlite3.Row

            try:
                raw_date = getattr(backup, "date", None)
            except (KeyError, AttributeError, ValueError):
                raw_date = None
            if isinstance(raw_date, datetime):
                backup_date = raw_date.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            else:
                backup_date = str(raw_date) if raw_date else None

            try:
                raw_ios = getattr(backup, "ios_version", None)
            except (KeyError, AttributeError, ValueError):
                raw_ios = None
            ios_version = str(raw_ios) if raw_ios is not None else None

            session_id = secrets.token_urlsafe(32)
            sess = MessageSession(
                session_id=session_id,
                device=safe_name,
                udid=dev.udid,
                snapshot_id=clean_snap,
                backup_dir=backup_dir,
                session_dir=session_dir,
                backup=backup,
                manifest_db_path=manifest_db_path,
                sms_db_path=sms_db_path,
                addressbook_db_path=addressbook_db_path,
                manifest_conn=manifest_conn,
                sms_conn=sms_conn,
                contacts=contacts,
                password=clean_pw,
                backup_date=backup_date,
                ios_version=ios_version,
                _sparse_root=sparse_root,
            )
            with self._lock:
                self._sessions[session_id] = sess

            return {
                "session_id": session_id,
                "device": safe_name,
                "snapshot_id": clean_snap,
                "backup_date": backup_date,
                "ios_version": ios_version,
                "contacts_count": len(set(contacts.values())),
                "ttl_seconds": self.ttl_seconds,
            }
        except Exception:
            for conn in (sms_conn, manifest_conn):
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
            if leaked_manifest_path is not None:
                try:
                    leaked_manifest_path.unlink(missing_ok=True)
                except OSError:
                    pass
            shutil.rmtree(session_dir, ignore_errors=True)
            if sparse_root is not None:
                shutil.rmtree(sparse_root, ignore_errors=True)
            raise

    @staticmethod
    def _lookup_entry_static(
        conn: sqlite3.Connection,
        domain: str,
        relative_path: str,
    ) -> dict[str, Any] | None:
        from pyiosbackup.manifest_dbs.sqlite3 import ManifestDbSqlite3

        row = conn.execute(
            "SELECT fileID, domain, relativePath, file FROM Files "
            "WHERE domain = ? AND relativePath = ? LIMIT 1",
            (domain, relative_path),
        ).fetchone()
        if row is None:
            return None
        return ManifestDbSqlite3._load_entry(row)

    @staticmethod
    def _find_initial_blob(backup_dir: Path, file_id: str) -> Path | None:
        for candidate in (backup_dir / file_id[:2] / file_id, backup_dir / file_id):
            if candidate.is_file():
                return candidate
        return None

    def lock(self, session_id: str) -> bool:
        with self._lock:
            sess = self._sessions.pop(session_id, None)
        if sess is None:
            return False
        sess.close()
        return True

    def close_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for sess in sessions:
            sess.close()

    def _message_text(self, text: str | None, attributed_body: bytes | None) -> str:
        clean = (text or "").strip()
        if clean and clean != _OBJECT_REPLACEMENT:
            return clean
        decoded = decode_attributed_body(attributed_body)
        if decoded:
            return decoded.replace(_OBJECT_REPLACEMENT, "").strip()
        return ""

    def list_chats(self, session_id: str, query: str = "") -> dict[str, Any]:
        sess = self._get(session_id)
        needle = query.strip().lower()
        with sess.lock:
            if sess._closed:
                raise SessionNotFoundError("Messages session is locked")
            chat_rows = sess.sms_conn.execute(
                """
                SELECT
                    c.ROWID AS chat_id,
                    c.chat_identifier,
                    c.display_name,
                    c.service_name,
                    COUNT(DISTINCT cmj.message_id) AS message_count,
                    MAX(m.date) AS last_date
                FROM chat c
                LEFT JOIN chat_message_join cmj ON cmj.chat_id = c.ROWID
                LEFT JOIN message m ON m.ROWID = cmj.message_id
                GROUP BY c.ROWID
                ORDER BY COALESCE(MAX(m.date), 0) DESC, c.ROWID DESC
                """
            ).fetchall()

            participant_rows = sess.sms_conn.execute(
                """
                SELECT chj.chat_id, h.id AS handle_id
                FROM chat_handle_join chj
                JOIN handle h ON h.ROWID = chj.handle_id
                """
            ).fetchall()
            participants_by_chat: dict[int, list[str]] = {}
            for prow in participant_rows:
                cid = int(prow["chat_id"])
                hid = str(prow["handle_id"] or "").strip()
                if hid:
                    participants_by_chat.setdefault(cid, []).append(hid)

            # Grab latest message preview per chat.
            last_msg_rows = sess.sms_conn.execute(
                """
                SELECT cmj.chat_id, m.text, m.attributedBody, m.is_from_me
                FROM chat_message_join cmj
                JOIN message m ON m.ROWID = cmj.message_id
                JOIN (
                    SELECT chat_id, MAX(message_id) AS max_mid
                    FROM chat_message_join
                    GROUP BY chat_id
                ) latest ON latest.chat_id = cmj.chat_id AND latest.max_mid = cmj.message_id
                """
            ).fetchall()
            previews: dict[int, str] = {}
            for lrow in last_msg_rows:
                cid = int(lrow["chat_id"])
                body = self._message_text(lrow["text"], lrow["attributedBody"])
                if not body:
                    body = "[Attachment]"
                prefix = "You: " if lrow["is_from_me"] else ""
                previews[cid] = (prefix + body)[:140]

            chats: list[dict[str, Any]] = []
            for row in chat_rows:
                cid = int(row["chat_id"])
                raw_display = (row["display_name"] or "").strip()
                identifier = (row["chat_identifier"] or "").strip()
                handles = participants_by_chat.get(cid, [])
                resolved_names = [_resolve_contact_name(sess.contacts, h) for h in handles]
                if raw_display:
                    title = raw_display
                elif resolved_names:
                    title = ", ".join(resolved_names[:4])
                    if len(resolved_names) > 4:
                        title += f" +{len(resolved_names) - 4}"
                else:
                    title = _resolve_contact_name(sess.contacts, identifier)

                is_group = len(handles) > 1 or bool(raw_display)
                preview = previews.get(cid, "")
                if needle:
                    hay = " ".join([title, identifier, " ".join(handles), preview]).lower()
                    if needle not in hay:
                        continue

                chats.append(
                    {
                        "chat_id": cid,
                        "title": title,
                        "chat_identifier": identifier,
                        "service_name": row["service_name"] or "",
                        "is_group": is_group,
                        "participants": resolved_names,
                        "message_count": int(row["message_count"] or 0),
                        "last_date": apple_timestamp_to_iso(row["last_date"]),
                        "preview": preview,
                    }
                )

            return {
                "device": sess.device,
                "snapshot_id": sess.snapshot_id,
                "chats": chats,
            }

    def get_chat_messages(
        self,
        session_id: str,
        chat_id: int,
        limit: int = 80,
        before_id: int | None = None,
    ) -> dict[str, Any]:
        sess = self._get(session_id)
        safe_limit = max(1, min(int(limit), 200))
        with sess.lock:
            if sess._closed:
                raise SessionNotFoundError("Messages session is locked")
            chat_row = sess.sms_conn.execute(
                "SELECT ROWID, chat_identifier, display_name, service_name "
                "FROM chat WHERE ROWID = ?",
                (chat_id,),
            ).fetchone()
            if chat_row is None:
                raise KeyError(chat_id)

            params: list[Any] = [chat_id]
            where_extra = ""
            if before_id is not None:
                where_extra = " AND m.ROWID < ?"
                params.append(int(before_id))
            params.append(safe_limit + 1)

            rows = sess.sms_conn.execute(
                f"""
                SELECT
                    m.ROWID AS msg_id,
                    m.text,
                    m.attributedBody,
                    m.date,
                    m.is_from_me,
                    m.service,
                    h.id AS sender_handle
                FROM message m
                JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
                LEFT JOIN handle h ON h.ROWID = m.handle_id
                WHERE cmj.chat_id = ?{where_extra}
                ORDER BY m.ROWID DESC
                LIMIT ?
                """,
                params,
            ).fetchall()

            has_more = len(rows) > safe_limit
            page_rows = list(reversed(rows[:safe_limit]))
            msg_ids = [int(r["msg_id"]) for r in page_rows]

            attachments_by_msg: dict[int, list[dict[str, Any]]] = {}
            if msg_ids:
                placeholders = ",".join("?" for _ in msg_ids)
                att_rows = sess.sms_conn.execute(
                    f"""
                    SELECT
                        maj.message_id,
                        a.ROWID AS attachment_id,
                        a.filename,
                        a.mime_type,
                        a.transfer_name,
                        a.total_bytes
                    FROM message_attachment_join maj
                    JOIN attachment a ON a.ROWID = maj.attachment_id
                    WHERE maj.message_id IN ({placeholders})
                    ORDER BY maj.attachment_id ASC
                    """,
                    msg_ids,
                ).fetchall()
                for arow in att_rows:
                    mid = int(arow["message_id"])
                    fname = arow["transfer_name"] or Path(arow["filename"] or "file").name
                    mime = arow["mime_type"] or mimetypes.guess_type(fname)[0] or ""
                    attachments_by_msg.setdefault(mid, []).append(
                        {
                            "attachment_id": int(arow["attachment_id"]),
                            "filename": fname,
                            "mime_type": mime,
                            "size_bytes": int(arow["total_bytes"] or 0),
                            "is_image": mime.startswith("image/")
                            or Path(fname).suffix.lower() in _HEIC_EXTS,
                            "is_video": mime.startswith("video/"),
                            "is_audio": mime.startswith("audio/"),
                        }
                    )

            messages_out: list[dict[str, Any]] = []
            for r in page_rows:
                mid = int(r["msg_id"])
                sender_raw = r["sender_handle"] or ""
                sender = (
                    "Me" if r["is_from_me"] else _resolve_contact_name(sess.contacts, sender_raw)
                )
                messages_out.append(
                    {
                        "id": mid,
                        "text": self._message_text(r["text"], r["attributedBody"]),
                        "date": apple_timestamp_to_iso(r["date"]),
                        "is_from_me": bool(r["is_from_me"]),
                        "sender": sender,
                        "sender_handle": sender_raw,
                        "service": r["service"] or "",
                        "attachments": attachments_by_msg.get(mid, []),
                    }
                )

            next_before = msg_ids[0] if has_more and msg_ids else None
            return {
                "chat_id": chat_id,
                "messages": messages_out,
                "has_more": has_more,
                "next_before_id": next_before,
            }

    def search_messages(
        self,
        session_id: str,
        query: str,
        limit: int = 50,
    ) -> dict[str, Any]:
        sess = self._get(session_id)
        needle = query.strip()
        if not needle:
            return {"query": "", "results": []}
        needle_lower = needle.lower()
        safe_limit = max(1, min(int(limit), 100))

        with sess.lock:
            if sess._closed:
                raise SessionNotFoundError("Messages session is locked")
            # Fast SQL LIKE pass for plain m.text rows.
            like_pattern = f"%{needle}%"
            sql_rows = sess.sms_conn.execute(
                """
                SELECT
                    m.ROWID AS msg_id,
                    cmj.chat_id,
                    c.display_name,
                    c.chat_identifier,
                    m.text,
                    m.attributedBody,
                    m.date,
                    m.is_from_me,
                    h.id AS sender_handle
                FROM message m
                JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
                JOIN chat c ON c.ROWID = cmj.chat_id
                LEFT JOIN handle h ON h.ROWID = m.handle_id
                WHERE m.text LIKE ? ESCAPE '\\'
                ORDER BY m.date DESC
                LIMIT ?
                """,
                (like_pattern.replace("\\", "\\\\"), safe_limit),
            ).fetchall()

            seen_ids: set[int] = set()
            results: list[dict[str, Any]] = []

            def _add_row(r: sqlite3.Row, text_val: str) -> None:
                mid = int(r["msg_id"])
                if mid in seen_ids:
                    return
                seen_ids.add(mid)
                title = (r["display_name"] or "").strip() or _resolve_contact_name(
                    sess.contacts, r["chat_identifier"]
                )
                sender = (
                    "Me"
                    if r["is_from_me"]
                    else _resolve_contact_name(sess.contacts, r["sender_handle"])
                )
                results.append(
                    {
                        "message_id": mid,
                        "chat_id": int(r["chat_id"]),
                        "chat_title": title,
                        "sender": sender,
                        "is_from_me": bool(r["is_from_me"]),
                        "date": apple_timestamp_to_iso(r["date"]),
                        "snippet": text_val[:220],
                    }
                )

            for r in sql_rows:
                _add_row(r, self._message_text(r["text"], r["attributedBody"]))

            # Fallback scan for iOS 16+ messages stored only in attributedBody.
            if len(results) < safe_limit:
                attr_rows = sess.sms_conn.execute(
                    """
                    SELECT
                        m.ROWID AS msg_id,
                        cmj.chat_id,
                        c.display_name,
                        c.chat_identifier,
                        m.text,
                        m.attributedBody,
                        m.date,
                        m.is_from_me,
                        h.id AS sender_handle
                    FROM message m
                    JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
                    JOIN chat c ON c.ROWID = cmj.chat_id
                    LEFT JOIN handle h ON h.ROWID = m.handle_id
                    WHERE (m.text IS NULL OR m.text = '' OR m.text = ?)
                      AND m.attributedBody IS NOT NULL
                    ORDER BY m.date DESC
                    LIMIT 4000
                    """,
                    (_OBJECT_REPLACEMENT,),
                ).fetchall()
                for r in attr_rows:
                    decoded = decode_attributed_body(r["attributedBody"])
                    if decoded and needle_lower in decoded.lower():
                        _add_row(r, decoded)
                        if len(results) >= safe_limit:
                            break

            results.sort(key=lambda item: item["date"] or "", reverse=True)
            return {
                "query": needle,
                "results": results[:safe_limit],
            }

    def read_attachment(
        self,
        config: WorkerConfig,
        session_id: str,
        attachment_id: int,
        download: bool = False,
    ) -> tuple[bytes, str, str]:
        """Decrypt an attachment blob in RAM, optionally transcoding HEIC to JPEG.

        Returns ``(bytes, content_type, download_filename)``.
        """
        sess = self._get(session_id)
        with sess.lock:
            if sess._closed:
                raise SessionNotFoundError("Messages session is locked")
            row = sess._read_attachment_row(attachment_id)
            if row is None:
                raise KeyError(attachment_id)

            mapped = _normalize_attachment_relpath(row["filename"])
            if mapped is None:
                raise FileNotFoundError("Attachment path unavailable")
            domain, relpath = mapped
            entry_meta = sess._lookup_manifest_entry(domain, relpath)
            if entry_meta is None:
                # Fallback check under HomeDomain if MediaDomain lookup missed.
                entry_meta = sess._lookup_manifest_entry("HomeDomain", relpath)
            if entry_meta is None:
                raise FileNotFoundError(f"Attachment not found in manifest: {relpath}")

            blob_path = sess._resolve_blob_path(config, entry_meta["file_id"])
            if blob_path is None:
                raise FileNotFoundError("Attachment blob missing from backup or snapshot")

            raw_bytes = _decrypt_entry_bytes(sess.backup, entry_meta, blob_path)
            filename = row["transfer_name"] or Path(relpath).name or f"attachment-{attachment_id}"
            mime_type = row["mime_type"] or mimetypes.guess_type(filename)[0]

            if download:
                return (raw_bytes, mime_type or "application/octet-stream", filename)

            out_bytes, out_mime, transcoded = transcode_attachment_bytes(
                raw_bytes, filename, mime_type
            )
            if transcoded:
                filename = Path(filename).with_suffix(".jpg").name
            return (out_bytes, out_mime, filename)

    def build_html_zip(
        self,
        config: WorkerConfig,
        session_id: str,
    ) -> tuple[Path, Path, str]:
        """Run on-demand imessage-exporter into a temp dir and zip the result.

        Returns ``(zip_path, cleanup_dir, download_filename)``. Caller must remove
        ``cleanup_dir`` in a ``finally`` block after streaming the response.
        """
        sess = self._get(session_id)
        cleanup_dir = Path(tempfile.mkdtemp(prefix="swm-export-"))
        os.chmod(cleanup_dir, 0o700)
        export_dir = cleanup_dir / "html"
        zip_path = cleanup_dir / f"{sess.device}-imessage-html.zip"

        try:
            with sess.lock:
                if sess._closed:
                    raise SessionNotFoundError("Messages session is locked")
                if sess.snapshot_id != "latest":
                    raise ArchiveError(
                        "HTML ZIP export is only supported for the 'latest' backup "
                        "(sparse Restic snapshots do not stage all attachment blobs)."
                    )
                backup_dir = sess.backup_dir
                password = sess.password
                device_name = sess.device
                udid = sess.udid

            runner = BackupRunner(config)
            result = runner.run_export_only(
                device_name=device_name,
                job_id=make_job_id(device_name),
                cancel_event=threading.Event(),
                password=password,
                output_dir=export_dir,
                with_restic=False,
                udid=udid,
            )
            if result.status != "succeeded":
                raise ArchiveError(
                    result.error_message or f"imessage-exporter failed ({result.error_code})"
                )

            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for path in sorted(export_dir.rglob("*")):
                    if path.is_file():
                        zf.write(path, arcname=path.relative_to(export_dir))

            _ = backup_dir
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
            return (zip_path, cleanup_dir, f"{device_name}-imessage-{stamp}.zip")
        except ConfigError as exc:
            shutil.rmtree(cleanup_dir, ignore_errors=True)
            raise ArchiveError(str(exc)) from exc
        except Exception:
            shutil.rmtree(cleanup_dir, ignore_errors=True)
            raise
