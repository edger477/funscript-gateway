"""Tests for the arousal monitor, slip detector, recorder and config."""

import asyncio
import csv
import json

import pytest
import websockets

from funscript_gateway import config as config_module
from funscript_gateway.app_state import AppState
from funscript_gateway.arousal.monitor import MARK_CLOSE, MARK_ORGASM, ArousalMonitor, media_name
from funscript_gateway.arousal.recorder import SessionRecorder
from funscript_gateway.arousal.slips import SlipDetector
from funscript_gateway.models import GatewayConfig
from funscript_gateway.ui.arousal_graph import nice_step, reduce_samples


def feed(detector, positions, dt=0.01):
    return [detector.update(i * dt, p) for i, p in enumerate(positions)]


class TestSlipDetector:
    def test_single_step(self):
        assert feed(SlipDetector(), [5.0, 5.01, 3.02, 3.0, 3.0]) == [0, 0, -2.0, 0, 0]

    def test_two_half_steps_reported_once(self):
        assert feed(SlipDetector(), [5.0, 5.0, 4.0, 3.0, 3.0, 3.0]) == [0, 0, 0, -2.0, 0, 0]

    def test_two_periods(self):
        assert feed(SlipDetector(), [0.0, 4.0]) == [0, 4.0]

    def test_clench_is_not_a_slip(self):
        # 2 mm there and back within a second
        positions = [2.0 * (1 - abs(i / 50 - 1)) for i in range(101)]
        assert not any(feed(SlipDetector(), positions))

    def test_jump_after_a_pause_is_not_a_slip(self):
        assert not any(feed(SlipDetector(), [0.0, 2.0], dt=0.5))


@pytest.fixture
def monitor(tmp_path):
    app_state = AppState()
    app_state.config = GatewayConfig()
    app_state.config.arousal.heart_rate_address = "AA"
    return ArousalMonitor(app_state, SessionRecorder(tmp_path))


def rows(path):
    with path.open(newline="") as fh:
        return list(csv.DictReader(fh))


class TestMonitor:
    @pytest.mark.parametrize("relaxed,hard", [(1.0, 5.0), (5.0, 1.0)])
    def test_level_works_in_both_directions(self, monitor, relaxed, hard):
        for position, which in ((relaxed, "relaxed"), (hard, "hard")):
            monitor.ring.clear()
            monitor._slips.reset()  # as if time had passed
            monitor.add_ring_sample(monitor.now(), position)
            assert monitor.calibrate(which)
        monitor.ring.clear()
        monitor._slips.reset()
        monitor.add_ring_sample(monitor.now(), relaxed + (hard - relaxed) / 4)
        assert monitor.level_percent() == pytest.approx(25.0)

    def test_slip_invalidates_calibration(self, monitor):
        monitor.relaxed_mm, monitor.hard_mm = 1.0, 5.0
        monitor.add_ring_sample(monitor.now(), 4.0)
        assert monitor.level_percent() is not None
        monitor.add_ring_sample(monitor.now(), 2.0)
        assert monitor.calibration_is_stale and monitor.level_percent() is None
        monitor.calibrate("relaxed")
        assert monitor.calibration_is_stale
        monitor.calibrate("hard")
        assert not monitor.calibration_is_stale

    @pytest.mark.asyncio
    async def test_rejected_path_is_not_hammered(self, monitor, monkeypatch):
        monkeypatch.setattr("funscript_gateway.arousal.monitor._RECONNECT_S", 0.02)
        attempts = []

        async def reject(ws):
            attempts.append(1)

        async with websockets.serve(reject, "127.0.0.1", 0) as server:
            cfg = monitor._app_state.config.arousal
            cfg.enabled, cfg.ring_url, cfg.stimulation_url = True, "", ""
            cfg.button_urls = [f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/x"]
            await monitor.start()
            await asyncio.sleep(0.3)
            await monitor.stop()
        assert len(attempts) == 1

    def test_calibrate_without_data(self, monitor):
        assert not monitor.calibrate("relaxed")
        assert monitor.level_percent() is None

    def test_recording_contains_raw_values_and_calibration(self, monitor):
        monitor.add_ring_sample(monitor.now(), 5.0)
        monitor.calibrate("relaxed")
        assert monitor.start_recording()
        monitor.add_ring_sample(monitor.now(), 3.0)
        monitor.add_mark(monitor.now())
        monitor.stop_recording()
        data = [(r["kind"], float(r["value"])) for r in rows(monitor.recorder.path)]
        assert data == [("stim_active", 0.0), ("relaxed_mm", 5.0), ("ring_mm", 3.0), ("slip_mm", -2.0), ("mark", 1.0)]

    def test_stimulation_is_recorded_on_change_and_when_it_ends(self, monitor, monkeypatch):
        clock = [1000.0]
        monkeypatch.setattr(monitor, "now", lambda: clock[0])
        monitor.start_recording()
        sent = {"amplitude_amps": 0.08, "device_volume": None, "pulse_width_cycles": 6}
        monitor._on_stimulation_message(sent)
        assert monitor.strength_ma() is None  # box volume not known yet
        clock[0] += 0.1
        monitor._on_stimulation_message({**sent, "device_volume": 0.5})
        assert monitor.strength_ma() == pytest.approx(40.0)
        monitor._end_stimulation()
        monitor._end_stimulation()
        assert not monitor.stimulation_active and monitor.strength_ma() is None
        monitor._on_stimulation_message(sent)  # same values, but a new signal
        monitor.stop_recording()
        data = [(r["time_s"], r["kind"], float(r["value"])) for r in rows(monitor.recorder.path)]
        assert data == [
            ("1000.0000", "stim_active", 0),
            ("1000.0000", "stim_active", 1),
            ("1000.0000", "stim_amplitude_amps", 0.08),
            ("1000.0000", "stim_pulse_width_cycles", 6),
            ("1000.1000", "stim_device_volume", 0.5),
            ("1000.1000", "stim_active", 0),
            ("1000.1000", "stim_active", 1),
            ("1000.1000", "stim_amplitude_amps", 0.08),
            ("1000.1000", "stim_pulse_width_cycles", 6),
        ]

    def test_recording_started_during_play_has_current_stimulation(self, monitor):
        monitor._on_stimulation_message({"amplitude_amps": 0.05, "device_volume": 1.0})
        monitor.start_recording()
        monitor.stop_recording()
        assert [(r["kind"], float(r["value"])) for r in rows(monitor.recorder.path)] == [
            ("stim_active", 1), ("stim_amplitude_amps", 0.05), ("stim_device_volume", 1.0)]

    def test_measured_values_are_recorded_while_a_signal_runs(self, monitor):
        assert monitor.start_recording()
        report = {"measured": {"rms_a": 0.0123456, "skin_r_a": 512.0, "rms_b": float("nan"), "other": 1}}
        monitor._on_stimulation_message(report)  # no signal: ignored
        assert monitor.measured == {} and not monitor.stimulation_active
        monitor._on_stimulation_message({"amplitude_amps": 0.05})
        monitor._on_stimulation_message(report)
        monitor._on_stimulation_message(report)  # unchanged
        assert monitor.stimulation == {"amplitude_amps": 0.05}
        assert monitor.measured == {"rms_a": 0.0123456, "skin_r_a": 512.0}
        monitor._end_stimulation()
        assert monitor.measured == {}
        monitor.stop_recording()
        data = [(r["kind"], float(r["value"])) for r in rows(monitor.recorder.path)]
        assert [r for r in data if r[0].startswith("meas_")] == [
            ("meas_rms_a", 0.012346), ("meas_skin_r_a", 512.0)]

    def test_malformed_stimulation_is_ignored(self, monitor):
        for data in ({}, {"amplitude_amps": None}, {"amplitude_amps": "1"}, {"amplitude_amps": float("nan")}):
            monitor._on_stimulation_message(data)
        assert not monitor.stimulation_active

    def test_two_recordings_do_not_overwrite(self, monitor):
        monitor.start_recording()
        first = monitor.recorder.path
        monitor.start_recording()
        assert monitor.recorder.path != first and first.exists()
        monitor.stop_recording()

    def test_unwritable_folder_is_reported(self, monitor, tmp_path):
        (tmp_path / "file").write_text("")
        monitor.recorder = SessionRecorder(tmp_path / "file")
        assert not monitor.start_recording()
        assert monitor.recorder.error

    def test_press_length_decides_the_mark(self, monitor, monkeypatch):
        clock = [1000.0]
        monkeypatch.setattr(monitor, "now", lambda: clock[0])

        def button(url, pressed, after):
            clock[0] += after
            monitor._on_button_message(url, {"pressed": pressed})

        monitor.start_recording()
        button("a", True, 0)
        button("a", False, 0.9)
        button("a", True, 1.1)      # 1002.0
        button("b", True, 0.5)      # 1002.5: another box
        button("b", False, 0.2)
        button("a", False, 0.3)
        button("a", True, 1)        # 1004.0: release gets lost
        button("a", True, 5)        # 1009.0: held while the recording stops
        clock[0] += 3
        monitor.stop_recording()
        button("a", False, 1)
        assert list(monitor.marks) == [
            (1000.0, MARK_CLOSE), (1002.5, MARK_CLOSE), (1002.0, MARK_ORGASM),
            (1004.0, MARK_CLOSE), (1009.0, MARK_CLOSE)]
        data = [(r["time_s"], r["kind"]) for r in rows(monitor.recorder.path)]
        assert [d for d in data if d[1].startswith("mark")] == [
            ("1000.0000", "mark"), ("1002.5000", "mark"), ("1002.0000", "mark_orgasm"),
            ("1004.0000", "mark"), ("1009.0000", "mark")]
        assert sum(kind == "button" for _, kind in data) == 8

    def test_malformed_messages_are_ignored(self, monitor):
        for data in ({}, {"x": None}, {"x": "a"}, {"x": float("nan")}):
            monitor._on_ring_message(data)
        for data in ({}, {"pressed": None}, {"pressed": 1}, {"pressed": False}):
            monitor._on_button_message("u", data)
        assert not monitor.ring and not monitor.marks

    @pytest.mark.asyncio
    async def test_live_sources_and_restart(self, monitor):
        async def serve(ws):
            message = {"x": 0.004} if "as5311" in ws.request.path else {"pressed": True}
            await ws.send("not json")
            await ws.send(json.dumps(message))
            await ws.wait_closed()

        async with websockets.serve(serve, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            cfg = monitor._app_state.config.arousal
            cfg.ring_url = f"ws://127.0.0.1:{port}/sensors/as5311"
            cfg.button_urls = [f"ws://127.0.0.1:{port}/sensors/button"]
            cfg.stimulation_url = ""
            await monitor.start()
            assert not monitor.is_running  # disabled by default
            cfg.enabled = True
            await monitor.start()
            await asyncio.sleep(0.3)
            monitor._app_state.heart_rate_received.emit("AA", 80)
            monitor._app_state.heart_rate_received.emit("other", 99)
            assert monitor.ring_position() == pytest.approx(4.0)
            assert not monitor.marks  # still held
            assert monitor.current_heart_rate() == 80
            assert len(monitor.connected_urls) == 2
            monitor.start_recording()
            cfg.button_urls = []
            await monitor.restart()
            assert monitor.mark_counts == {MARK_CLOSE: 1, MARK_ORGASM: 0}  # connection ended
            await asyncio.sleep(0.2)
            assert monitor.connected_urls == {cfg.ring_url}
            assert monitor.recorder.is_recording  # settings change keeps it going
            await monitor.shutdown()
            assert not monitor.recorder.is_recording and not monitor.connected_urls


@pytest.mark.parametrize("path,name", [
    ("C:\\Users\\Jane Doe\\Videos\\a b.mp4", "a b.mp4"),
    ("/home/jane/Videos/a.mp4", "a.mp4"),
    ("http://10.0.0.2:9999/dir/a.mp4?token=secret#x", "a.mp4"),
    ("", ""),
    (None, ""),
])
def test_recording_never_contains_folders(path, name):
    assert media_name(path) == name


@pytest.mark.asyncio
async def test_player_file_is_recorded_without_folder(monitor):
    monitor._app_state.player_state.file_path = "/home/jane/Videos/a.mp4"
    cfg = monitor._app_state.config.arousal
    cfg.enabled, cfg.ring_url, cfg.stimulation_url, cfg.button_urls = True, "", "", []
    monitor.start_recording()
    await monitor.start()
    await asyncio.sleep(0.05)
    await monitor.shutdown()
    text = monitor.recorder.path.read_text()
    assert "player_file,a.mp4" in text and "jane" not in text


class TestGraphHelpers:
    def test_spike_survives_reduction(self):
        samples = [(i / 100, 0.0) for i in range(1000)]
        samples[503] = (5.03, 9.0)
        runs = reduce_samples(samples, 0.0, 10.0, 50, 1.0)
        assert len(runs) == 1 and len(runs[0]) <= 200
        assert (5.03, 9.0) in runs[0]
        assert runs[0] == sorted(runs[0])

    def test_gap_splits_the_line(self):
        assert len(reduce_samples([(0, 1), (0.1, 1), (5, 1)], 0, 10, 100, 1.0)) == 2

    @pytest.mark.parametrize("span,step", [(1.0, 0.5), (20, 5), (0.5, 0.2)])
    def test_nice_step(self, span, step):
        assert nice_step(span) == pytest.approx(step)


def test_config_round_trip():
    config = GatewayConfig()
    config.arousal.enabled = True
    config.arousal.button_urls = ["ws://a", "ws://b"]
    config.arousal.heart_rate_address = "AA"
    loaded = config_module._config_from_dict(config_module._config_to_dict(config))
    assert loaded.arousal == config.arousal


def test_stimulation_address_follows_saved_ring_address():
    loaded = config_module._config_from_dict({"arousal": {"ring_url": "ws://h:5/sensors/as5311"}})
    assert loaded.arousal.stimulation_url == "ws://h:5/sensors/stimulation"


def test_old_config_gets_defaults():
    assert config_module._config_from_dict({}).arousal == GatewayConfig().arousal
