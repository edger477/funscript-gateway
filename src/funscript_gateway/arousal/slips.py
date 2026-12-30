"""Detects when the AS5311 position slips by whole magnet periods."""

from __future__ import annotations

from collections import deque

PERIOD_MM = 2.0            # magnet pole pair length
_TOLERANCE_MM = 0.25
_MAX_GAP_S = 0.08          # further apart than this, a real movement is plausible


class SlipDetector:
    """Flags jumps of about 2, 4, ... mm that happen within one or two samples.

    The firmware counts periods from differences between readings. A bad reading
    can make it lose count, after which the position stays off by a multiple of
    the period. The jump can show up in one step or as two half steps.

    Detection only: values are never altered, so recordings stay raw.
    """

    def __init__(self) -> None:
        self._history: deque[tuple[float, float]] = deque(maxlen=2)

    def update(self, t: float, position_mm: float) -> float:
        """Return the size of the slip in mm that ends at this sample, or 0."""
        slip = 0.0
        for old_t, old_pos in reversed(self._history):
            if t - old_t > _MAX_GAP_S:
                break
            delta = position_mm - old_pos
            periods = round(delta / PERIOD_MM)
            if periods and abs(delta - periods * PERIOD_MM) <= _TOLERANCE_MM:
                slip = periods * PERIOD_MM
                self._history.clear()  # do not report the same jump again
                break
        self._history.append((t, position_mm))
        return slip

    def reset(self) -> None:
        self._history.clear()
