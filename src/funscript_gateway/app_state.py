"""Shared mutable application state and Qt signals hub."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal

from funscript_gateway.models import (
    FunscriptAxisInput,
    GatewayConfig,
    OutputInstance,
    PlayerState,
)

if TYPE_CHECKING:
    from funscript_gateway.models import AnyInput


class AppState(QObject):
    """Central state object shared by all application components.

    Signals are emitted from async tasks and consumed by Qt UI widgets.
    Because qasync runs the asyncio loop on the Qt main thread, signal
    emission is safe without cross-thread marshalling.
    """

    player_state_changed = Signal(object)  # carries PlayerState
    inputs_updated = Signal(list)          # carries list[AnyInput]
    outputs_updated = Signal()
    heart_rate_received = Signal(str, int)  # BLE address, BPM

    def __init__(self) -> None:
        super().__init__()
        self.config: GatewayConfig = GatewayConfig()
        self.player_state: PlayerState = PlayerState()
        self.current_time_ms: int = 0
        self.inputs: list = []   # list[AnyInput] — runtime state for all input types
        self.outputs: list[OutputInstance] = []

    @property
    def axes(self) -> list[FunscriptAxisInput]:
        """Convenience property returning only FunscriptAxisInput entries."""
        return [i for i in self.inputs if isinstance(i, FunscriptAxisInput)]
