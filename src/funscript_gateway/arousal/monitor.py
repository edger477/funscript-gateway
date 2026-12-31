"""ArousalMonitor: receives the sensor streams, keeps recent history, feeds the recorder."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import statistics
import time
from collections import deque
from pathlib import PureWindowsPath
from typing import Callable

import websockets

from funscript_gateway.arousal.recorder import SessionRecorder
from funscript_gateway.arousal.slips import SlipDetector

logger = logging.getLogger(__name__)

HISTORY_S = 120.0
_RECONNECT_S = 2.0
_REJECTED_RECONNECT_S = 30.0  # restim closes at once on paths it does not know
_PLAYER_INTERVAL_S = 1.0
_CALIBRATION_WINDOW_S = 0.5
_LEVEL_WINDOW_S = 2.0
_RING_TIMEOUT_S = 1.0
_HEART_RATE_TIMEOUT_S = 5.0
_STIMULATION_TIMEOUT_S = 1.0
_STIMULATION_CHECK_S = 0.25
_LONG_PRESS_S = 1.0

MARK_CLOSE = "close"        # short press
MARK_ORGASM = "orgasm"      # long press: orgasm started
_MARK_KINDS = {MARK_CLOSE: "mark", MARK_ORGASM: "mark_orgasm"}  # names in the recording

# Values restim sends to the box, recorded as "stim_<name>".
STIMULATION_FIELDS = (
    "amplitude_amps", "device_volume", "carrier_frequency_hz", "pulse_frequency_hz",
    "pulse_width_cycles", "pulse_rise_time_cycles", "pulse_interval_random",
    "alpha", "beta", "e1", "e2", "e3", "e4",
)

# Values the box measures and reports back, recorded as "meas_<name>".
MEASURED_FIELDS = (
    "rms_a", "rms_b", "rms_c", "rms_d",             # amps, average over 50 pulses
    "peak_a", "peak_b", "peak_c", "peak_d",         # amps
    "power_total", "power_skin",                    # watts
    "skin_r_a", "skin_r_b", "skin_r_c", "skin_r_d",  # ohms
    "skin_x_a", "skin_x_b", "skin_x_c", "skin_x_d",
    "pulse_frequency_hz", "voltage_utilization", "transformer_utilization",
)


def _numbers(data: dict, names: tuple[str, ...]) -> dict[str, float]:
    """The finite numbers among the named values."""
    return {
        name: float(value) for name in names
        if isinstance(value := data.get(name), (int, float))
        and not isinstance(value, bool) and math.isfinite(value)
    }


def media_name(path: str | None) -> str:
    """File name only: folders often contain the user's name, and recordings get shared."""
    path = path or ""
    if "://" in path:
        path = path.split("?", 1)[0].split("#", 1)[0]  # may hold access tokens
    return PureWindowsPath(path).name  # splits at both / and \\


class ArousalMonitor:
    """Collects raw data only. It never sends anything to restim."""

    def __init__(self, app_state, recorder: SessionRecorder | None = None) -> None:
        self._app_state = app_state
        self.recorder = recorder or SessionRecorder()
        self._slips = SlipDetector()
        self._tasks: list[asyncio.Task] = []
        self._running = False
        # Monotonic clock pinned to wall time once, so system clock corrections
        # cannot make the timeline jump in the middle of a session.
        # perf_counter, because monotonic only ticks every ~16 ms on Windows.
        self._clock_offset = time.time() - time.perf_counter()

        self.ring: deque[tuple[float, float]] = deque()         # (time, mm)
        self.heart_rate: deque[tuple[float, int]] = deque()     # (time, bpm)
        self.marks: deque[tuple[float, str]] = deque()          # (time, MARK_*)
        self._pressed_since: dict[str, float] = {}              # button address -> time
        self.slips: deque[tuple[float, float]] = deque()        # (time, mm)
        self.strength: deque[tuple[float, float]] = deque()     # (time, mA)
        self.stimulation: dict[str, float] = {}                 # latest values
        self._stimulation_t: float | None = None                # None: no signal
        self.measured: dict[str, float] = {}                    # latest values
        self._recorded_stimulation: dict[str, str] = {}
        self.slip_count = 0
        self.mark_counts = {MARK_CLOSE: 0, MARK_ORGASM: 0}
        self.relaxed_mm: float | None = None
        self.hard_mm: float | None = None
        self._stale_calibration: set[str] = set()
        self.connected_urls: set[str] = set()
        self._last_player_file: str | None = None

        app_state.heart_rate_received.connect(self._on_heart_rate)

    def now(self) -> float:
        return time.perf_counter() + self._clock_offset

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        cfg = self._app_state.config.arousal
        if not cfg.enabled or self._running:
            return
        self._running = True
        self._slips.reset()
        if cfg.ring_url:
            self._tasks.append(asyncio.ensure_future(self._listen(cfg.ring_url, self._on_ring_message)))
        if cfg.stimulation_url:
            self._tasks.append(asyncio.ensure_future(
                self._listen(cfg.stimulation_url, self._on_stimulation_message)))
        self._tasks.append(asyncio.ensure_future(self._stimulation_watch()))
        for url in dict.fromkeys(cfg.button_urls):
            self._tasks.append(asyncio.ensure_future(self._listen(
                url, lambda data, url=url: self._on_button_message(url, data))))
        self._tasks.append(asyncio.ensure_future(self._player_loop()))

    async def stop(self) -> None:
        self._running = False
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.connected_urls.clear()
        self._end_stimulation()

    async def restart(self) -> None:
        """Apply changed settings. A running recording continues."""
        await self.stop()
        await self.start()

    async def shutdown(self) -> None:
        await self.stop()
        self.recorder.stop()

    # -- recording ---------------------------------------------------------

    def start_recording(self) -> bool:
        if not self.recorder.start():
            return False
        # Repeat what is already known, so each file can be read on its own.
        t = self.now()
        self._last_player_file = None
        self._recorded_stimulation.clear()
        self.recorder.write(t, "stim_active", int(self.stimulation_active))
        if self.stimulation_active:
            self._record_changes(t, "stim_", self.stimulation)
        if self.relaxed_mm is not None:
            self.recorder.write(t, "relaxed_mm", f"{self.relaxed_mm:.4f}")
        if self.hard_mm is not None:
            self.recorder.write(t, "hard_mm", f"{self.hard_mm:.4f}")
        return True

    def stop_recording(self) -> None:
        for url in list(self._pressed_since):
            self._finish_press(url)
        self.recorder.stop()

    # -- sources -----------------------------------------------------------

    async def _listen(self, url: str, on_message: Callable[[dict], None]) -> None:
        while self._running:
            delay = _RECONNECT_S
            try:
                async with websockets.connect(url) as ws:
                    self.connected_urls.add(url)
                    connected_at = time.monotonic()
                    async for message in ws:
                        try:
                            data = json.loads(message)
                        except ValueError:
                            continue
                        if isinstance(data, dict):
                            on_message(data)
                    if time.monotonic() - connected_at < 1.0:
                        delay = _REJECTED_RECONNECT_S
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug("Arousal monitor: %s: %s", url, exc)
            finally:
                self.connected_urls.discard(url)
                self._finish_press(url)
            await asyncio.sleep(delay)

    def _on_ring_message(self, data: dict) -> None:
        try:
            position_mm = float(data["x"]) * 1000.0
        except (KeyError, TypeError, ValueError):
            return
        if math.isfinite(position_mm):
            self.add_ring_sample(self.now(), position_mm)

    def add_ring_sample(self, t: float, position_mm: float) -> None:
        slip = self._slips.update(t, position_mm)
        self.ring.append((t, position_mm))
        self._trim(self.ring, t)
        self.recorder.write(t, "ring_mm", f"{position_mm:.4f}")
        if slip:
            self.slips.append((t, slip))
            self._trim(self.slips, t)
            self.slip_count += 1
            self._stale_calibration = {"relaxed", "hard"}
            self.recorder.write(t, "slip_mm", f"{slip:.1f}")
            logger.info("Ring position jumped by %+.0f mm", slip)

    def _on_stimulation_message(self, data: dict) -> None:
        if isinstance(data.get("measured"), dict):
            self._on_measured(data["measured"])
            return
        values = _numbers(data, STIMULATION_FIELDS)
        if "amplitude_amps" not in values:
            return
        t = self.now()
        if self._stimulation_t is None:
            self.recorder.write(t, "stim_active", 1)
        self._stimulation_t = t
        self.stimulation = values
        self._record_changes(t, "stim_", values)
        strength = self.strength_ma()
        if strength is not None:
            self.strength.append((t, strength))
            self._trim(self.strength, t)

    def _on_measured(self, data: dict) -> None:
        if not self.stimulation_active:
            return  # a late report about a signal that has ended
        values = _numbers(data, MEASURED_FIELDS)
        self.measured.update(values)
        self._record_changes(self.now(), "meas_", values)

    def _record_changes(self, t: float, prefix: str, values: dict[str, float]) -> None:
        """Write only values that changed; each holds until its next row."""
        for name, value in values.items():
            kind, text = prefix + name, f"{value:.5g}"
            if self._recorded_stimulation.get(kind) != text:
                self._recorded_stimulation[kind] = text
                self.recorder.write(t, kind, text)

    async def _stimulation_watch(self) -> None:
        """Notice that the signal ended: restim then simply stops reporting."""
        while self._running:
            if self._stimulation_t is not None and self.now() - self._stimulation_t > _STIMULATION_TIMEOUT_S:
                self._end_stimulation()
            await asyncio.sleep(_STIMULATION_CHECK_S)

    def _end_stimulation(self) -> None:
        if self._stimulation_t is None:
            return
        # Dated to the last report, which is when the signal was last known to run.
        self.recorder.write(self._stimulation_t, "stim_active", 0)
        self._stimulation_t = None
        self.stimulation = {}
        self.measured = {}
        self._recorded_stimulation.clear()

    @property
    def stimulation_active(self) -> bool:
        return self._stimulation_t is not None

    def strength_ma(self) -> float | None:
        """Amplitude after the box's own volume, or None if that is not known yet."""
        amplitude = self.stimulation.get("amplitude_amps")
        volume = self.stimulation.get("device_volume")
        if amplitude is None or volume is None:
            return None
        return amplitude * volume * 1000.0

    def _on_button_message(self, url: str, data: dict) -> None:
        pressed = data.get("pressed")
        if not isinstance(pressed, bool):
            return
        t = self.now()
        self.recorder.write(t, "button", int(pressed))
        if pressed:
            self._finish_press(url)  # its release got lost
            self._pressed_since[url] = t
        else:
            self._finish_press(url, released_at=t)

    def _finish_press(self, url: str, released_at: float | None = None) -> None:
        """Turn a press into a mark, dated to the moment the button went down.

        Without a release the length is unknown, and the press counts as short.
        """
        pressed_at = self._pressed_since.pop(url, None)
        if pressed_at is None:
            return
        is_long = released_at is not None and released_at - pressed_at >= _LONG_PRESS_S
        self.add_mark(pressed_at, MARK_ORGASM if is_long else MARK_CLOSE)

    def add_mark(self, t: float, kind: str = MARK_CLOSE) -> None:
        self.marks.append((t, kind))
        self._trim(self.marks, t)
        self.mark_counts[kind] += 1
        self.recorder.write(t, _MARK_KINDS[kind], 1)

    def _on_heart_rate(self, address: str, bpm: int) -> None:
        cfg = self._app_state.config.arousal
        if not self._running or address != cfg.heart_rate_address:
            return
        t = self.now()
        self.heart_rate.append((t, bpm))
        self._trim(self.heart_rate, t)
        self.recorder.write(t, "heart_rate_bpm", bpm)

    async def _player_loop(self) -> None:
        """Record what is playing, to line recordings up with scripts later."""
        while self._running:
            state = self._app_state.player_state
            t = self.now()
            if state.file_path != self._last_player_file:
                self._last_player_file = state.file_path
                self.recorder.write(t, "player_file", media_name(state.file_path))
            self.recorder.write(t, "player_state", state.connection_state.name)
            self.recorder.write(t, "player_time_ms", state.current_time_ms)
            await asyncio.sleep(_PLAYER_INTERVAL_S)

    @staticmethod
    def _trim(samples: deque, t: float) -> None:
        while samples and samples[0][0] < t - HISTORY_S:
            samples.popleft()

    # -- calibration and level ---------------------------------------------

    def _recent_ring(self, window_s: float) -> list[float]:
        cutoff = self.now() - window_s
        values = []
        for t, position in reversed(self.ring):
            if t < cutoff:
                break
            values.append(position)
        return values

    def calibrate(self, which: str) -> bool:
        """Store the current position as ``relaxed`` or ``hard``."""
        values = self._recent_ring(_CALIBRATION_WINDOW_S)
        if not values:
            return False
        position = statistics.median(values)
        if which == "relaxed":
            self.relaxed_mm = position
        else:
            self.hard_mm = position
        self._stale_calibration.discard(which)
        self.recorder.write(self.now(), f"{which}_mm", f"{position:.4f}")
        return True

    @property
    def calibration_is_stale(self) -> bool:
        """True if the position slipped after a calibration point was set."""
        calibrated = self.relaxed_mm is not None and self.hard_mm is not None
        return calibrated and bool(self._stale_calibration)

    def level_percent(self) -> float | None:
        """Erection level between the two calibration points, clenches filtered out.

        Works for either sign, since the direction depends on how the magnet
        strip is mounted. Can go outside 0-100.
        """
        if self.relaxed_mm is None or self.hard_mm is None or self._stale_calibration:
            return None
        span = self.hard_mm - self.relaxed_mm
        values = self._recent_ring(_LEVEL_WINDOW_S)
        if abs(span) < 0.1 or not values:
            return None
        return (statistics.median(values) - self.relaxed_mm) / span * 100.0

    # -- status ------------------------------------------------------------

    @property
    def is_running(self) -> bool:
        return self._running

    def ring_position(self) -> float | None:
        if not self.ring or self.ring[-1][0] < self.now() - _RING_TIMEOUT_S:
            return None
        return self.ring[-1][1]

    def ring_rate_hz(self) -> float:
        return float(len(self._recent_ring(1.0)))

    def current_heart_rate(self) -> int | None:
        if not self.heart_rate or self.heart_rate[-1][0] < self.now() - _HEART_RATE_TIMEOUT_S:
            return None
        return self.heart_rate[-1][1]
