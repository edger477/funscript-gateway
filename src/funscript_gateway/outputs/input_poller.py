"""InputPoller — polls RestimInputs, manages AS5311 WebSocket connections,
manages BLE Heart Rate connections, and evaluates CalculatedInputs."""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.request
from typing import TYPE_CHECKING

import websockets

from funscript_gateway.models import (
    ArithmeticInput,
    As5311Input,
    CalculatedInput,
    FunscriptAxisInput,
    HeartRateInput,
    RestimCondition,
    RestimInput,
    RestimVolumeInput,
    TasmotaInput,
)

if TYPE_CHECKING:
    from funscript_gateway.app_state import AppState

logger = logging.getLogger(__name__)

_LOOP_INTERVAL_S = 0.1  # inner loop tick — actual poll rate governed per-input
_LOG_ERROR_INTERVAL_S = 10.0

_HR_MEASUREMENT_UUID = "00002a37-0000-1000-8000-00805f9b34fb"


def _parse_hr_measurement(data: bytes) -> int | None:
    """Parse GATT Heart Rate Measurement characteristic (0x2A37).

    Returns None for a packet too short to hold the value it declares.
    """
    if len(data) < 2:
        return None
    flags = data[0]
    if flags & 0x01:  # 16-bit HR value
        if len(data) < 3:
            return None
        return int.from_bytes(data[1:3], "little")
    return data[1]  # 8-bit HR value


def _fetch_json(url: str, timeout: float = 3.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310
        return json.loads(resp.read())


def _evaluate_restim_condition(cond: RestimCondition, data: dict) -> bool:
    playing = bool(data.get("playing", False))

    if cond.playing == "yes" and not playing:
        return False
    if cond.playing == "no" and playing:
        return False

    volume = data.get("volume", {}) or {}

    if cond.volume_ui_enabled:
        ui_vol = float(volume.get("ui", 0.0))
        if cond.volume_ui_above:
            if ui_vol <= cond.volume_ui_threshold:
                return False
        else:
            if ui_vol >= cond.volume_ui_threshold:
                return False

    if cond.volume_device_enabled:
        device_vol = volume.get("device")
        if device_vol is None:
            # device volume absent — condition cannot be met
            return False
        device_vol = float(device_vol)
        if cond.volume_device_above:
            if device_vol <= cond.volume_device_threshold:
                return False
        else:
            if device_vol >= cond.volume_device_threshold:
                return False

    return True


def _eval_calculated(inp: CalculatedInput, value_map: dict[str, float]) -> float:
    """Evaluate a CalculatedInput using left-to-right associativity.

    Result is 100.0 (true) or 0.0 (false). Entries with an off_threshold keep
    their own hysteresis state between calls, so every entry is evaluated on
    every call (no short-circuiting).
    The first entry has no operator; each subsequent entry's operator is
    applied between the accumulated result and the entry's value.
    """
    if not inp.entries:
        return 0.0

    def _to_bool(entry) -> bool:
        v = value_map.get(entry.input_name, 0.0)
        if entry.inverse:
            v = 100.0 - v
        if entry.off_threshold is not None:
            # Hysteresis: ON at >= threshold, OFF below off_threshold, hold between.
            # An off_threshold above the on threshold degrades to a plain >=.
            off = min(entry.off_threshold, entry.threshold)
            if entry.state:
                entry.state = v >= off
            else:
                entry.state = v >= entry.threshold
            return entry.state
        return v >= entry.threshold if entry.above else v < entry.threshold

    result = _to_bool(inp.entries[0])
    for entry in inp.entries[1:]:
        val = _to_bool(entry)
        match entry.operator:
            case "and":
                result = result and val
            case "or":
                result = result or val
            case "xor":
                result = result ^ val
    return 100.0 if result else 0.0


def _eval_arithmetic(inp: ArithmeticInput, value_map: dict[str, float]) -> float:
    """Weighted average or product of input values, clamped to 0–100."""
    if not inp.entries:
        return 0.0

    def _effective(e) -> float:
        v = value_map.get(e.input_name, 0.0)
        return 100.0 - v if e.inverse else v

    if inp.operation == "multiply":
        result = 1.0
        for e in inp.entries:
            result *= _effective(e) / 100.0
        return max(0.0, min(100.0, result * 100.0))

    # average (default)
    total_weight = sum(e.multiplier for e in inp.entries)
    if total_weight == 0:
        return 0.0
    weighted_sum = sum(_effective(e) * e.multiplier for e in inp.entries)
    return max(0.0, min(100.0, weighted_sum / total_weight))


class InputPoller:
    """Polls RestimInputs, holds AS5311 WebSocket connections, evaluates CalculatedInputs.

    Runs as a long-lived async task on the same event loop as the rest of the app.
    """

    def __init__(self, app_state: AppState) -> None:
        self._app_state = app_state
        self._running = False
        self._task: asyncio.Task | None = None
        self._last_poll: dict[str, float] = {}  # input name → last poll start time
        self._poll_tasks: dict[str, asyncio.Task] = {}  # input name → HTTP poll in flight
        self._ws_tasks: dict[str, asyncio.Task] = {}   # url → AS5311 WS task
        self._ble_tasks: dict[str, asyncio.Task] = {}  # address → BLE HR task
        self._last_loop_error_log = float("-inf")

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.ensure_future(self._loop())

    async def stop(self) -> None:
        self._running = False
        tasks = (
            list(self._poll_tasks.values())
            + list(self._ws_tasks.values())
            + list(self._ble_tasks.values())
        )
        if self._task is not None:
            tasks.append(self._task)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._poll_tasks.clear()
        self._ws_tasks.clear()
        self._ble_tasks.clear()
        self._task = None

    async def _loop(self) -> None:
        loop = asyncio.get_event_loop()
        while self._running:
            try:
                self._tick(loop.time())
            except Exception:  # noqa: BLE001
                # Never let one bad tick kill the loop; rate-limit the log.
                now = loop.time()
                if now - self._last_loop_error_log >= _LOG_ERROR_INTERVAL_S:
                    self._last_loop_error_log = now
                    logger.exception("Input poller error")
            await asyncio.sleep(_LOOP_INTERVAL_S)

    def _tick(self, now: float) -> None:
        # HTTP polls run as independent tasks so a slow or unreachable
        # endpoint never delays the other inputs or calculated evaluation.
        active_names: set[str] = set()
        for inp in list(self._app_state.inputs):
            if isinstance(inp, RestimInput):
                poll = self._poll_restim
            elif isinstance(inp, RestimVolumeInput):
                poll = self._poll_restim_volume
            elif isinstance(inp, TasmotaInput):
                poll = self._poll_tasmota
            else:
                continue
            if not inp.enabled:
                continue
            active_names.add(inp.name)
            in_flight = self._poll_tasks.get(inp.name)
            if in_flight is not None and not in_flight.done():
                continue
            last = self._last_poll.get(inp.name, -1e9)
            if now - last >= inp.poll_interval_s:
                self._last_poll[inp.name] = now
                self._poll_tasks[inp.name] = asyncio.ensure_future(poll(inp))
        for name in list(self._poll_tasks):
            if name not in active_names:
                self._poll_tasks.pop(name).cancel()
        for name in list(self._last_poll):
            if name not in active_names:
                del self._last_poll[name]

        # One WS task per unique URL (shared across inputs with the same endpoint)
        active_urls = {
            inp.url
            for inp in self._app_state.inputs
            if isinstance(inp, As5311Input) and inp.enabled
        }
        for url in active_urls:
            task = self._ws_tasks.get(url)
            if task is None or task.done():
                self._ws_tasks[url] = asyncio.ensure_future(
                    self._ws_loop_as5311(url)
                )
        for url in list(self._ws_tasks):
            if url not in active_urls:
                self._ws_tasks.pop(url).cancel()

        # One BLE task per unique device address
        active_addresses = {
            inp.device_address
            for inp in self._app_state.inputs
            if isinstance(inp, HeartRateInput) and inp.enabled and inp.device_address
        }
        # The Arousal tab shares these connections: most sensors accept only one.
        arousal = self._app_state.config.arousal
        if arousal.enabled and arousal.heart_rate_address:
            active_addresses.add(arousal.heart_rate_address)
        for addr in active_addresses:
            task = self._ble_tasks.get(addr)
            if task is None or task.done():
                self._ble_tasks[addr] = asyncio.ensure_future(
                    self._ble_loop_hr(addr)
                )
        for addr in list(self._ble_tasks):
            if addr not in active_addresses:
                self._ble_tasks.pop(addr).cancel()

        self._evaluate_calculated()

    async def _poll_tasmota(self, inp: TasmotaInput) -> None:
        url = f"http://{inp.host}/cm?cmnd=Power{inp.device_index}"
        try:
            data = await asyncio.to_thread(_fetch_json, url, inp.timeout_s)
            key = f"POWER{inp.device_index}"
            state_str = data.get(key) or data.get("POWER", "OFF")
            inp.current_value = 100.0 if str(state_str).upper() == "ON" else 0.0
            inp.is_error = False
            logger.debug("Tasmota '%s': state=%s value=%.0f", inp.name, state_str, inp.current_value)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Tasmota poll '%s' failed: %s", inp.name, exc)
            inp.is_error = True

    async def _poll_restim(self, inp: RestimInput) -> None:
        try:
            data = await asyncio.to_thread(_fetch_json, inp.url)
            met = _evaluate_restim_condition(inp.condition, data)
            inp.current_value = 100.0 if met else 0.0
            inp.is_error = False
            logger.debug("Restim '%s': condition=%s value=%.0f", inp.name, met, inp.current_value)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Restim poll '%s' failed: %s", inp.name, exc)
            inp.is_error = True
            inp.current_value = 100.0 if inp.default_value else 0.0

    async def _poll_restim_volume(self, inp: RestimVolumeInput) -> None:
        try:
            data = await asyncio.to_thread(_fetch_json, inp.url)
            volume = data.get("volume", {}) or {}
            ui_vol = volume.get("ui")
            device_vol = volume.get("device")

            if inp.volume_source == "ui":
                raw = float(ui_vol) if ui_vol is not None else None
            elif inp.volume_source == "device":
                raw = float(device_vol) if device_vol is not None else None
            else:  # "multiply"
                if ui_vol is not None and device_vol is not None:
                    raw = float(ui_vol) * float(device_vol)
                else:
                    raw = None

            if raw is None:
                inp.is_error = True
                inp.current_value = inp.default_value * 100.0
            else:
                inp.current_value = max(0.0, min(100.0, raw * 100.0))
                inp.is_error = False
            logger.debug("RestimVolume '%s': source=%s value=%.1f", inp.name, inp.volume_source, inp.current_value)
        except Exception as exc:  # noqa: BLE001
            logger.debug("RestimVolume poll '%s' failed: %s", inp.name, exc)
            inp.is_error = True
            inp.current_value = inp.default_value * 100.0

    def _as5311_inputs_for_url(self, url: str) -> list[As5311Input]:
        return [
            inp for inp in self._app_state.inputs
            if isinstance(inp, As5311Input) and inp.url == url
        ]

    async def _ws_loop_as5311(self, url: str) -> None:
        while self._running:
            try:
                async with websockets.connect(url) as ws:
                    for inp in self._as5311_inputs_for_url(url):
                        inp.is_error = False
                    logger.debug("AS5311: connected to %s", url)
                    async for message in ws:
                        if not self._running:
                            return
                        try:
                            data = json.loads(message)
                            x_m = float(data.get("x", 0.0))
                        except (ValueError, TypeError, AttributeError) as exc:
                            # One malformed message is not a reason to reconnect.
                            logger.debug("AS5311 '%s': bad message %r: %s", url, message, exc)
                            continue
                        x_mm = x_m * 1000.0
                        for inp in self._as5311_inputs_for_url(url):
                            inp.last_position_mm = x_mm
                            if inp.range_mm > 0:
                                inp.current_value = max(
                                    0.0,
                                    min(100.0, (x_mm - inp.threshold_mm) / inp.range_mm * 100.0),
                                )
                            else:
                                inp.current_value = 0.0
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                if not self._running:
                    return
                for inp in self._as5311_inputs_for_url(url):
                    inp.is_error = True
                logger.debug("AS5311 WS '%s' error: %s", url, exc)
                await asyncio.sleep(5.0)

    def _hr_inputs_for_address(self, address: str) -> list[HeartRateInput]:
        return [
            inp for inp in self._app_state.inputs
            if isinstance(inp, HeartRateInput) and inp.device_address == address
        ]

    async def _ble_loop_hr(self, address: str) -> None:
        try:
            from bleak import BleakClient
        except ImportError:
            logger.error(
                "bleak is not installed — Heart Rate BLE inputs will not work. "
                "Run: pip install bleak"
            )
            for inp in self._hr_inputs_for_address(address):
                inp.is_error = True
            return

        while self._running:
            try:
                async with BleakClient(address) as client:
                    for inp in self._hr_inputs_for_address(address):
                        inp.is_error = False
                    logger.debug("HeartRate: connected to %s", address)

                    def _on_hr(characteristic, data: bytearray) -> None:  # noqa: ARG001
                        bpm = _parse_hr_measurement(bytes(data))
                        if bpm is None:
                            logger.debug("HeartRate: ignoring short packet %r", bytes(data))
                            return
                        for inp in self._hr_inputs_for_address(address):
                            inp.current_bpm = bpm
                            span = inp.scale_max_bpm - inp.scale_min_bpm
                            if span > 0:
                                inp.current_value = max(
                                    0.0,
                                    min(100.0, (bpm - inp.scale_min_bpm) / span * 100.0),
                                )
                            else:
                                inp.current_value = 0.0
                        self._app_state.heart_rate_received.emit(address, bpm)

                    await client.start_notify(_HR_MEASUREMENT_UUID, _on_hr)
                    while self._running and client.is_connected:
                        await asyncio.sleep(1.0)

            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                if not self._running:
                    return
                for inp in self._hr_inputs_for_address(address):
                    inp.is_error = True
                logger.debug("HeartRate BLE '%s' error: %s", address, exc)
                await asyncio.sleep(5.0)

    def _evaluate_calculated(self) -> None:
        # Primary inputs (funscript, restim, as5311, tasmota) — available to all derived types
        primary_map: dict[str, float] = {
            inp.name: inp.current_value
            for inp in self._app_state.inputs
            if not isinstance(inp, (CalculatedInput, ArithmeticInput))
        }

        # Logical calculated inputs can reference primary inputs only
        for inp in self._app_state.inputs:
            if isinstance(inp, CalculatedInput) and inp.enabled:
                inp.current_value = _eval_calculated(inp, primary_map)

        # Arithmetic inputs can reference primary + logical inputs
        derived_map = {
            **primary_map,
            **{
                inp.name: inp.current_value
                for inp in self._app_state.inputs
                if isinstance(inp, CalculatedInput)
            },
        }
        for inp in self._app_state.inputs:
            if isinstance(inp, ArithmeticInput) and inp.enabled:
                inp.current_value = _eval_arithmetic(inp, derived_map)

    def evaluate_calculated_now(self) -> None:
        """Evaluate calculated inputs immediately (called by OutputManager after axis update)."""
        self._evaluate_calculated()
