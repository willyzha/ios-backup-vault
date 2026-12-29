"""Sleep inhibit manager compatible with unraid-sleep-wake-manager."""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class InhibitEntry:
    """Parsed representation of /var/run/sleep.wake.manager/inhibit."""

    expires_at: int
    source: str
    raw_line: str


def parse_inhibit_content(content: str) -> InhibitEntry:
    """Parse the first line of an inhibit file matching sleepwake's swm_gate_inhibit."""
    first_line = content.splitlines()[0].strip() if content.splitlines() else ""
    if not first_line:
        return InhibitEntry(expires_at=0, source="manual", raw_line="0 manual")

    parts = first_line.split(None, 1)
    exp_str = parts[0]
    src = parts[1].strip() if len(parts) > 1 and parts[1].strip() else "manual"

    if exp_str.isdigit():
        return InhibitEntry(expires_at=int(exp_str), source=src, raw_line=first_line)
    # Non-numeric first token is treated by sleepwake as indefinite manual inhibit
    return InhibitEntry(expires_at=0, source=src, raw_line=first_line)


class SleepInhibitManager:
    """Manages a rolling TTL inhibit tag while preserving foreign inhibits."""

    def __init__(
        self,
        inhibit_path: Path,
        tag: str = "iphone-backup",
        ttl_seconds: int = 1800,
        refresh_seconds: int = 60,
        time_fn: Callable[[], float] = time.time,
    ) -> None:
        self.inhibit_path = inhibit_path
        self.tag = tag
        self.ttl_seconds = max(1, int(ttl_seconds))
        self.refresh_seconds = max(1, int(refresh_seconds))
        self._time_fn = time_fn

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._active = False
        self._saved_foreign: InhibitEntry | None = None

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active

    @property
    def saved_foreign(self) -> InhibitEntry | None:
        with self._lock:
            return self._saved_foreign

    def _read_current(self) -> InhibitEntry | None:
        try:
            if not self.inhibit_path.is_file():
                return None
            content = self.inhibit_path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.warning("Failed reading inhibit file %s: %s", self.inhibit_path, exc)
            return None
        return parse_inhibit_content(content)

    def _write_atomic(self, line: str) -> None:
        self.inhibit_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.inhibit_path.with_name(
            f".{self.inhibit_path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
        )
        try:
            tmp_path.write_text(line.rstrip("\n") + "\n", encoding="utf-8")
            os.replace(tmp_path, self.inhibit_path)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _apply_locked(self) -> None:
        now = int(self._time_fn())
        target_exp = now + self.ttl_seconds
        current = self._read_current()

        if current is None:
            self._write_atomic(f"{target_exp} {self.tag}")
            return

        if current.source == self.tag:
            self._write_atomic(f"{target_exp} {self.tag}")
            return

        # Foreign inhibit is expired if expires_at > 0 and now >= expires_at
        if current.expires_at > 0 and now >= current.expires_at:
            self._write_atomic(f"{target_exp} {self.tag}")
            return

        # Active foreign inhibit
        if current.expires_at == 0 or current.expires_at >= target_exp:
            # Foreign hold is indefinite or outlives our TTL; leave untouched
            return

        # Active foreign hold is shorter than our target TTL: save and temporarily extend
        if self._saved_foreign is None or current.expires_at > self._saved_foreign.expires_at:
            self._saved_foreign = current
        self._write_atomic(f"{target_exp} {self.tag}")

    def acquire(self) -> None:
        """Acquire or defer to foreign inhibit and start periodic refresh."""
        with self._lock:
            self._stop_event.clear()
            self._saved_foreign = None
            try:
                self._apply_locked()
            except OSError as exc:
                logger.warning("Failed to write sleep inhibit %s: %s", self.inhibit_path, exc)
            self._active = True
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._refresh_loop,
                    name="sleep-inhibit-refresh",
                    daemon=True,
                )
                self._thread.start()

    def refresh_once(self) -> None:
        """Refresh the inhibit file once if active."""
        with self._lock:
            if not self._active:
                return
            try:
                self._apply_locked()
            except OSError as exc:
                logger.warning("Failed to refresh sleep inhibit %s: %s", self.inhibit_path, exc)

    def _refresh_loop(self) -> None:
        while not self._stop_event.wait(self.refresh_seconds):
            self.refresh_once()

    def release(self) -> None:
        """Stop refresh thread and release only our own tag, restoring saved foreign if valid."""
        self._stop_event.set()
        thread: threading.Thread | None
        with self._lock:
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

        with self._lock:
            self._thread = None
            self._active = False
            saved = self._saved_foreign
            self._saved_foreign = None

            current = self._read_current()
            if current is None:
                return

            if current.source != self.tag:
                # Foreign tag owns the file now; never delete or overwrite it.
                return

            now = int(self._time_fn())
            try:
                if saved is not None and saved.expires_at > now:
                    self._write_atomic(saved.raw_line)
                else:
                    self.inhibit_path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Failed to release sleep inhibit %s: %s", self.inhibit_path, exc)

    def __enter__(self) -> SleepInhibitManager:
        self.acquire()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.release()
