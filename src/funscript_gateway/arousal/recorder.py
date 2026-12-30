"""Writes every raw sample and event of a session to one CSV file."""

from __future__ import annotations

import csv
import datetime
import logging
import time
from pathlib import Path

from funscript_gateway.config import CONFIG_DIR

logger = logging.getLogger(__name__)

AROUSAL_LOG_DIR = CONFIG_DIR / "arousal_log"
_FLUSH_INTERVAL_S = 1.0


class SessionRecorder:
    """One row per event: ``time_s,kind,value``.

    Sources arrive at very different rates (ring ~100 Hz, heart rate ~1 Hz), so
    each keeps its own rows instead of being resampled onto a common grid.
    ``time_s`` is a unix timestamp.
    """

    def __init__(self, directory: Path | None = None) -> None:
        self._directory = directory or AROUSAL_LOG_DIR
        self._fh = None
        self._writer = None
        self._last_flush = 0.0
        self.path: Path | None = None
        self.error: str = ""

    @property
    def is_recording(self) -> bool:
        return self._fh is not None

    def start(self) -> bool:
        """Open a new file. Returns False (and sets ``error``) if that fails."""
        self.stop()
        self.error = ""
        name = datetime.datetime.now().strftime("arousal_%Y%m%d_%H%M%S")
        try:
            self._directory.mkdir(parents=True, exist_ok=True)
            path = self._directory / f"{name}.csv"
            n = 2
            while path.exists():
                path = self._directory / f"{name}_{n}.csv"
                n += 1
            self._fh = path.open("w", newline="", encoding="utf-8")
            self._writer = csv.writer(self._fh)
            self._writer.writerow(["time_s", "kind", "value"])
        except OSError as exc:
            self._fail(exc)
            return False
        self.path = path
        self._last_flush = time.monotonic()
        logger.info("Arousal recording started: %s", path)
        return True

    def write(self, t: float, kind: str, value: object) -> None:
        if self._fh is None:
            return
        try:
            self._writer.writerow([f"{t:.4f}", kind, value])
            now = time.monotonic()
            if now - self._last_flush >= _FLUSH_INTERVAL_S:
                self._last_flush = now
                self._fh.flush()
        except OSError as exc:  # e.g. disk full
            self._fail(exc)

    def stop(self) -> None:
        if self._fh is None:
            return
        fh, self._fh, self._writer = self._fh, None, None
        try:
            fh.close()
        except OSError as exc:
            self._fail(exc)
            return
        logger.info("Arousal recording stopped: %s", self.path)

    def _fail(self, exc: OSError) -> None:
        self.error = str(exc)
        logger.error("Arousal recording failed: %s", exc)
        fh, self._fh, self._writer = self._fh, None, None
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
