"""Arousal tab — shows and records ring, stimulation, heart rate and button marks."""

from __future__ import annotations

import logging

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from funscript_gateway.arousal.monitor import MARK_CLOSE, MARK_ORGASM
from funscript_gateway.config import save_config
from funscript_gateway.models import HeartRateInput
from funscript_gateway.tasks import spawn
from funscript_gateway.ui.arousal_graph import ArousalGraph
from funscript_gateway.ui.open_folder import open_folder

logger = logging.getLogger(__name__)

_HR_SERVICE_UUID = "0000180d-0000-1000-8000-00805f9b34fb"


class ArousalTab(QWidget):
    """Observes only: nothing on this tab changes the stimulation."""

    def __init__(self, app_state, monitor, parent=None) -> None:
        super().__init__(parent)
        self._app_state = app_state
        self._monitor = monitor

        layout = QVBoxLayout(self)

        top = QHBoxLayout()
        self._enabled_check = QCheckBox("Enabled")
        self._enabled_check.setToolTip("Connect to the sensors below")
        self._enabled_check.toggled.connect(self._on_enabled_toggled)
        self._status_label = QLabel()
        top.addWidget(self._enabled_check)
        top.addWidget(self._status_label, 1)
        self._window_combo = QComboBox()
        self._window_combo.addItem("30 seconds", 30.0)
        self._window_combo.addItem("2 minutes", 120.0)
        top.addWidget(self._window_combo)
        layout.addLayout(top)

        self._graph = ArousalGraph(monitor)
        self._window_combo.currentIndexChanged.connect(
            lambda: self._graph.set_window(self._window_combo.currentData())
        )
        layout.addWidget(self._graph, 1)

        self._stimulation_label = QLabel()
        layout.addWidget(self._stimulation_label)

        actions = QHBoxLayout()
        self._relaxed_btn = QPushButton("Set relaxed")
        self._relaxed_btn.setToolTip("Use the current ring position as 0 %")
        self._relaxed_btn.clicked.connect(lambda: self._monitor.calibrate("relaxed"))
        self._hard_btn = QPushButton("Set fully hard")
        self._hard_btn.setToolTip("Use the current ring position as 100 %")
        self._hard_btn.clicked.connect(lambda: self._monitor.calibrate("hard"))
        self._level_label = QLabel()
        self._record_btn = QPushButton("Start recording")
        self._record_btn.clicked.connect(self._on_record_clicked)
        folder_btn = QPushButton("Open folder")
        folder_btn.clicked.connect(self._on_open_folder)
        for widget in (self._relaxed_btn, self._hard_btn, self._level_label):
            actions.addWidget(widget)
        actions.addStretch(1)
        actions.addWidget(self._record_btn)
        actions.addWidget(folder_btn)
        layout.addLayout(actions)
        self._record_label = QLabel()
        layout.addWidget(self._record_label)

        box = QGroupBox("Sources")
        form = QFormLayout(box)
        self._ring_edit = QLineEdit()
        form.addRow("Ring:", self._ring_edit)
        self._button_edit = QLineEdit()
        self._button_edit.setToolTip(
            "Box button. Short press: \"close\". Hold for a second or longer: \"orgasm started\".\n"
            "The mark appears when you let go. Separate several addresses with commas."
        )
        form.addRow("Box button:", self._button_edit)
        self._stimulation_edit = QLineEdit()
        self._stimulation_edit.setToolTip("Final values restim sends to the box, and what the box measures")
        form.addRow("Stimulation:", self._stimulation_edit)
        self._heart_combo = QComboBox()
        self._scan_btn = QPushButton("Scan…")
        self._scan_btn.clicked.connect(self._on_scan)
        self._apply_btn = QPushButton("Apply")
        self._apply_btn.clicked.connect(self._on_apply)
        row = QHBoxLayout()
        row.addWidget(self._heart_combo, 1)
        row.addWidget(self._scan_btn)
        row.addWidget(self._apply_btn)
        form.addRow("Heart rate:", row)
        layout.addWidget(box)

        self._load_from_config()
        self.refresh_values()

    # -- settings ----------------------------------------------------------

    def _load_from_config(self) -> None:
        cfg = self._app_state.config.arousal
        self._enabled_check.blockSignals(True)
        self._enabled_check.setChecked(cfg.enabled)
        self._enabled_check.blockSignals(False)
        self._ring_edit.setText(cfg.ring_url)
        self._button_edit.setText(", ".join(cfg.button_urls))
        self._stimulation_edit.setText(cfg.stimulation_url)
        self._fill_heart_combo([])

    def _fill_heart_combo(self, scanned: list[tuple[str, str]]) -> None:
        """Offer the saved device, those on the Inputs tab, and scan results."""
        cfg = self._app_state.config.arousal
        selected = self._heart_combo.currentData()
        selected_address = selected[0] if selected else cfg.heart_rate_address
        known = {}
        if cfg.heart_rate_address:
            known[cfg.heart_rate_address] = cfg.heart_rate_label
        for inp in self._app_state.inputs:
            if isinstance(inp, HeartRateInput) and inp.device_address:
                known.setdefault(inp.device_address, inp.device_label or inp.name)
        for address, name in scanned:
            known.setdefault(address, name)
        self._heart_combo.clear()
        self._heart_combo.addItem("None", ("", ""))
        for address, name in known.items():
            self._heart_combo.addItem(f"{name or 'Unknown'} [{address}]", (address, name))
            if address == selected_address:
                self._heart_combo.setCurrentIndex(self._heart_combo.count() - 1)

    def _on_enabled_toggled(self, enabled: bool) -> None:
        self._app_state.config.arousal.enabled = enabled
        self._save_and_restart()

    def _on_apply(self) -> None:
        cfg = self._app_state.config.arousal
        cfg.ring_url = self._ring_edit.text().strip()
        cfg.button_urls = [u.strip() for u in self._button_edit.text().split(",") if u.strip()]
        cfg.stimulation_url = self._stimulation_edit.text().strip()
        cfg.heart_rate_address, cfg.heart_rate_label = self._heart_combo.currentData() or ("", "")
        self._save_and_restart()

    def _save_and_restart(self) -> None:
        try:
            save_config(self._app_state.config)
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to save config: %s", exc)
        spawn(self._monitor.restart(), "restart arousal monitor")

    def _on_scan(self) -> None:
        self._scan_btn.setEnabled(False)
        self._scan_btn.setText("Scanning…")
        spawn(self._do_scan(), "BLE heart-rate scan")

    async def _do_scan(self) -> None:
        text = "Scan…"
        try:
            from bleak import BleakScanner
            devices = await BleakScanner.discover(timeout=5.0, service_uuids=[_HR_SERVICE_UUID])
            self._fill_heart_combo([(d.address, d.name or "") for d in devices])
            if not devices:
                text = "None found, scan again"
        except Exception as exc:  # noqa: BLE001
            logger.warning("Heart-rate scan failed: %s", exc)
            text = "Scan failed, try again"
        finally:
            self._scan_btn.setText(text)
            self._scan_btn.setEnabled(True)

    # -- recording ---------------------------------------------------------

    def _on_record_clicked(self) -> None:
        if self._monitor.recorder.is_recording:
            self._monitor.stop_recording()
        else:
            self._monitor.start_recording()

    def _on_open_folder(self) -> None:
        from funscript_gateway.arousal.recorder import AROUSAL_LOG_DIR

        open_folder(AROUSAL_LOG_DIR)

    def _stimulation_text(self) -> str:
        monitor = self._monitor
        url = self._app_state.config.arousal.stimulation_url
        if not url:
            return "Stimulation: not set"
        if not monitor.stimulation_active:
            return ("Stimulation: no signal" if url in monitor.connected_urls
                    else "Stimulation: not connected (needs a restim that shares it)")
        values = monitor.stimulation
        strength = monitor.strength_ma()
        parts = ["Strength: " + (f"{strength:.1f} mA" if strength is not None else "box volume unknown")]
        for name, label, unit in (
            ("carrier_frequency_hz", "Carrier", "Hz"),
            ("pulse_frequency_hz", "Pulse", "Hz"),
            ("pulse_width_cycles", "Width", "cycles"),
            ("pulse_rise_time_cycles", "Rise", "cycles"),
        ):
            if name in values:
                parts.append(f"{label}: {values[name]:.4g} {unit}")
        text = "   ".join(parts)
        measured = [
            f"{electrode.upper()} {monitor.measured[name] * 1000:.1f}"
            for electrode in "abcd" if (name := f"rms_{electrode}") in monitor.measured
        ]
        if measured:
            text += "\nMeasured average current (mA): " + "   ".join(measured)
        return text

    # -- live values -------------------------------------------------------

    def refresh_values(self) -> None:
        monitor = self._monitor
        cfg = self._app_state.config.arousal
        position = monitor.ring_position()

        if not cfg.enabled:
            status = "Off"
        else:
            if position is not None:
                ring = f"{position:.2f} mm ({monitor.ring_rate_hz():.0f}/s)"
            elif cfg.ring_url in monitor.connected_urls:
                ring = "connected, waiting for a signal to play"
            else:
                ring = "not connected"
            bpm = monitor.current_heart_rate()
            heart = f"{bpm} bpm" if bpm is not None else (
                "no data" if cfg.heart_rate_address else "not set")
            connected = sum(url in monitor.connected_urls for url in cfg.button_urls)
            button = f"{connected}/{len(cfg.button_urls)} connected" if cfg.button_urls else "not set"
            status = (f"Ring: {ring}   Heart: {heart}   Button: {button}   "
                      f"Close: {monitor.mark_counts[MARK_CLOSE]}   "
                      f"Orgasm: {monitor.mark_counts[MARK_ORGASM]}   Slips: {monitor.slip_count}")
        self._status_label.setText(status)

        self._stimulation_label.setText(self._stimulation_text() if cfg.enabled else "")

        self._relaxed_btn.setEnabled(position is not None)
        self._hard_btn.setEnabled(position is not None)
        level = monitor.level_percent()
        if monitor.calibration_is_stale:
            self._level_label.setText("Position slipped: set both again")
        else:
            self._level_label.setText("" if level is None else f"Level: {level:.0f} %")

        recorder = monitor.recorder
        self._record_btn.setText("Stop recording" if recorder.is_recording else "Start recording")
        if recorder.error:
            text = f"Recording failed: {recorder.error}"
        elif recorder.is_recording:
            text = f"● Recording to {recorder.path.name}"
        elif recorder.path is not None:
            text = f"Saved {recorder.path.name}"
        else:
            text = "Not recording"
        self._record_label.setText(text)
        self._graph.update()
