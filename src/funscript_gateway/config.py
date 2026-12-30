"""Configuration persistence for funscript-gateway.

Reads/writes TOML at a platform-appropriate location:

* Windows: ``%APPDATA%\\funscript-gateway\\config.toml``
* macOS:   ``~/Library/Application Support/funscript-gateway/config.toml``
* Linux:   ``$XDG_CONFIG_HOME/funscript-gateway/config.toml``
           (``~/.config/funscript-gateway/config.toml`` by default)
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import tempfile
try:
    import tomllib
except ImportError:
    import tomli as tomllib  # type: ignore[no-redef]
from pathlib import Path

import tomli_w

from funscript_gateway.models import (
    ArousalConfig,
    ArithmeticEntry,
    ArithmeticInput,
    As5311Input,
    CalculatedEntry,
    CalculatedInput,
    DataLoggingConfig,
    FunscriptAxisInput,
    GatewayConfig,
    HeartRateInput,
    MqttOutputConfig,
    OutputConfig,
    PlayerConfig,
    RestimCondition,
    RestimInput,
    RestimVolumeInput,
    TasmotaInput,
    TasmotaOutputConfig,
    ThresholdSwitchConfig,
    WsOutputConfig,
)

logger = logging.getLogger(__name__)

_APP_DIR_NAME = "funscript-gateway"


def _default_config_dir() -> Path:
    """Return the platform-appropriate config directory."""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / _APP_DIR_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / _APP_DIR_NAME
    # Linux / other POSIX: follow the XDG Base Directory spec.
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / _APP_DIR_NAME


# Legacy location used before 0.4.0 (bare folder in $HOME on non-Windows).
_LEGACY_CONFIG_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / _APP_DIR_NAME


def _migrate_legacy_config_dir() -> None:
    """Move a pre-0.4.0 config dir to the current location, once."""
    if _LEGACY_CONFIG_DIR == CONFIG_DIR:
        return
    if CONFIG_PATH.exists() or not (_LEGACY_CONFIG_DIR / "config.toml").exists():
        return
    try:
        if CONFIG_DIR.exists():
            # Destination exists but has no config.toml: move entries into it.
            for entry in _LEGACY_CONFIG_DIR.iterdir():
                dest = CONFIG_DIR / entry.name
                if not dest.exists():
                    shutil.move(str(entry), str(dest))
            if not any(_LEGACY_CONFIG_DIR.iterdir()):
                _LEGACY_CONFIG_DIR.rmdir()
        else:
            CONFIG_DIR.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(_LEGACY_CONFIG_DIR), str(CONFIG_DIR))
        logger.info("Migrated config from %s to %s.", _LEGACY_CONFIG_DIR, CONFIG_DIR)
    except OSError as exc:
        logger.warning(
            "Could not migrate config from %s to %s (%s); using %s.",
            _LEGACY_CONFIG_DIR,
            CONFIG_DIR,
            exc,
            CONFIG_DIR,
        )


CONFIG_DIR = _default_config_dir()
CONFIG_PATH = CONFIG_DIR / "config.toml"
LOG_PATH = CONFIG_DIR / "funscript_gateway.log"

_migrate_legacy_config_dir()


# ---------------------------------------------------------------------------
# Input deserialisation
# ---------------------------------------------------------------------------

def _funscript_axis_input_from_dict(d: dict) -> FunscriptAxisInput:
    return FunscriptAxisInput(
        name=d.get("name", ""),
        enabled=bool(d.get("enabled", True)),
        default_value=float(d.get("default_value", 0.0)),
    )


def _restim_input_from_dict(d: dict) -> RestimInput:
    cond_d = d.get("condition", {})
    condition = RestimCondition(
        playing=cond_d.get("playing", "any"),
        volume_ui_enabled=bool(cond_d.get("volume_ui_enabled", False)),
        volume_ui_above=bool(cond_d.get("volume_ui_above", True)),
        volume_ui_threshold=float(cond_d.get("volume_ui_threshold", 0.5)),
        volume_device_enabled=bool(cond_d.get("volume_device_enabled", False)),
        volume_device_above=bool(cond_d.get("volume_device_above", True)),
        volume_device_threshold=float(cond_d.get("volume_device_threshold", 0.5)),
    )
    return RestimInput(
        name=d.get("name", ""),
        url=d.get("url", "http://localhost:12348/v1/status"),
        enabled=bool(d.get("enabled", True)),
        poll_interval_s=float(d.get("poll_interval_s", 2.0)),
        default_value=bool(d.get("default_value", False)),
        condition=condition,
    )


def _restim_volume_input_from_dict(d: dict) -> RestimVolumeInput:
    return RestimVolumeInput(
        name=d.get("name", ""),
        url=d.get("url", "http://localhost:12348/v1/status"),
        enabled=bool(d.get("enabled", True)),
        poll_interval_s=float(d.get("poll_interval_s", 2.0)),
        volume_source=d.get("volume_source", "ui"),
        default_value=float(d.get("default_value", 0.0)),
    )


def _calculated_entry_to_dict(e: CalculatedEntry) -> dict:
    d = {
        "input_name": e.input_name,
        "operator": e.operator,
        "above": e.above,
        "threshold": e.threshold,
        "inverse": e.inverse,
    }
    if e.off_threshold is not None:  # TOML has no null; omit = no hysteresis
        d["off_threshold"] = e.off_threshold
    return d


def _calculated_input_from_dict(d: dict) -> CalculatedInput:
    entries = [
        CalculatedEntry(
            input_name=e.get("input_name", ""),
            operator=e.get("operator", "and"),
            above=bool(e.get("above", True)),
            threshold=float(e.get("threshold", 50.0)),
            inverse=bool(e.get("inverse", False)),
            off_threshold=(
                float(e["off_threshold"]) if e.get("off_threshold") is not None else None
            ),
        )
        for e in d.get("entries", [])
    ]
    return CalculatedInput(
        name=d.get("name", ""),
        enabled=bool(d.get("enabled", True)),
        entries=entries,
    )


def _as5311_input_from_dict(d: dict) -> As5311Input:
    return As5311Input(
        name=d.get("name", ""),
        url=d.get("url", "ws://localhost:12346/sensors/as5311"),
        enabled=bool(d.get("enabled", True)),
        threshold_mm=float(d.get("threshold_mm", 0.0)),
        range_mm=float(d.get("range_mm", 2.0)),
    )


def _tasmota_input_from_dict(d: dict) -> TasmotaInput:
    return TasmotaInput(
        name=d.get("name", ""),
        host=d.get("host", ""),
        device_index=int(d.get("device_index", 1)),
        poll_interval_s=float(d.get("poll_interval_s", 2.0)),
        timeout_s=float(d.get("timeout_s", 3.0)),
        enabled=bool(d.get("enabled", True)),
    )


def _heart_rate_input_from_dict(d: dict) -> HeartRateInput:
    return HeartRateInput(
        name=d.get("name", ""),
        device_address=d.get("device_address", ""),
        device_label=d.get("device_label", ""),
        enabled=bool(d.get("enabled", True)),
        scale_min_bpm=int(d.get("scale_min_bpm", 40)),
        scale_max_bpm=int(d.get("scale_max_bpm", 180)),
    )


def _arithmetic_input_from_dict(d: dict) -> ArithmeticInput:
    entries = [
        ArithmeticEntry(
            input_name=e.get("input_name", ""),
            multiplier=int(e.get("multiplier", 1)),
            inverse=bool(e.get("inverse", False)),
        )
        for e in d.get("entries", [])
    ]
    return ArithmeticInput(
        name=d.get("name", ""),
        enabled=bool(d.get("enabled", True)),
        operation=d.get("operation", "average"),
        entries=entries,
    )


def _input_from_dict(d: dict):
    input_type = d.get("type", "funscript_axis")
    if input_type == "restim":
        return _restim_input_from_dict(d)
    if input_type == "restim_volume":
        return _restim_volume_input_from_dict(d)
    if input_type == "calculated":
        return _calculated_input_from_dict(d)
    if input_type == "as5311":
        return _as5311_input_from_dict(d)
    if input_type == "arithmetic":
        return _arithmetic_input_from_dict(d)
    if input_type == "tasmota":
        return _tasmota_input_from_dict(d)
    if input_type == "heart_rate":
        return _heart_rate_input_from_dict(d)
    return _funscript_axis_input_from_dict(d)


# ---------------------------------------------------------------------------
# Output deserialisation
# ---------------------------------------------------------------------------

def _output_from_dict(d: dict) -> OutputConfig:
    threshold_d = d.get("threshold", {})
    tasmota_d = d.get("tasmota", {})
    mqtt_d = d.get("mqtt", {})
    ws_d = d.get("ws", {})

    threshold = ThresholdSwitchConfig(
        threshold=float(threshold_d.get("threshold", 50.0)),
        active_high=bool(threshold_d.get("active_high", True)),
        hysteresis=float(threshold_d.get("hysteresis", 0.0)),
    )
    tasmota = TasmotaOutputConfig(
        host=tasmota_d.get("host", ""),
        device_index=int(tasmota_d.get("device_index", 1)),
        timeout_s=float(tasmota_d.get("timeout_s", 3.0)),
        repeat_interval_s=int(tasmota_d.get("repeat_interval_s", 0)),
    )
    mqtt = MqttOutputConfig(
        broker_host=mqtt_d.get("broker_host", ""),
        broker_port=int(mqtt_d.get("broker_port", 1883)),
        username=mqtt_d.get("username", ""),
        password=mqtt_d.get("password", ""),
        command_topic=mqtt_d.get("command_topic", ""),
        payload_on=mqtt_d.get("payload_on", "ON"),
        payload_off=mqtt_d.get("payload_off", "OFF"),
        status_topic=mqtt_d.get("status_topic", ""),
        qos=int(mqtt_d.get("qos", 0)),
        retain=bool(mqtt_d.get("retain", False)),
    )
    ws = WsOutputConfig(
        url=ws_d.get("url", "ws://localhost:12346/sensors/pressure"),
        field_name=ws_d.get("field_name", "pressure"),
        send_interval_s=float(ws_d.get("send_interval_s", 1.0)),
        min_output=float(ws_d.get("min_output", 100000.0)),
        max_output=float(ws_d.get("max_output", 110000.0)),
    )
    # Support old key names for backwards compatibility
    input_name = d.get("input_name", d.get("axis_name", ""))
    on_missing = d.get("on_missing_input", d.get("on_missing_axis", "force_off"))
    return OutputConfig(
        name=d.get("name", ""),
        enabled=bool(d.get("enabled", True)),
        type=d.get("type", "threshold_tasmota"),
        input_name=input_name,
        on_pause=d.get("on_pause", "hold"),
        on_disconnect=d.get("on_disconnect", "force_off"),
        on_missing_input=on_missing,
        threshold=threshold,
        tasmota=tasmota,
        mqtt=mqtt,
        ws=ws,
    )


def _config_from_dict(data: dict) -> GatewayConfig:
    player_d = data.get("player", {})
    _legacy_host = player_d.get("host", "127.0.0.1")
    player = PlayerConfig(
        type=player_d.get("type", "heresphere"),
        heresphere_host=player_d.get("heresphere_host", _legacy_host),
        mpc_hc_host=player_d.get("mpc_hc_host", _legacy_host),
        port=int(player_d.get("port", 23554)),
        poll_interval_ms=int(player_d.get("poll_interval_ms", 150)),
        restim_autostart_enabled=bool(player_d.get("restim_autostart_enabled", False)),
        restim_autostart_urls=[str(u) for u in player_d.get("restim_autostart_urls", [])],
    )
    funscript_d = data.get("funscript", {})
    search_paths = [str(p) for p in funscript_d.get("search_paths", [])]

    # Load inputs (new format)
    inputs = [_input_from_dict(i) for i in data.get("inputs", [])]

    # Backwards compat: load old [[axes]] sections as FunscriptAxisInput
    for a in data.get("axes", []):
        inputs.append(FunscriptAxisInput(
            name=a.get("name", ""),
            enabled=bool(a.get("enabled", True)),
            default_value=0.0,
        ))

    outputs = [_output_from_dict(o) for o in data.get("outputs", [])]
    dl_d = data.get("data_logging", {})
    data_logging = DataLoggingConfig(
        enabled=bool(dl_d.get("enabled", False)),
        interval_s=float(dl_d.get("interval_s", 1.0)),
    )
    ar_d = data.get("arousal", {})
    ar_default = ArousalConfig()
    ring_url = str(ar_d.get("ring_url", ar_default.ring_url))
    # Settings saved before this field existed: use the restim the ring is on.
    stimulation_url = (
        ring_url.replace("/sensors/as5311", "/sensors/stimulation")
        if ring_url.endswith("/sensors/as5311") else ar_default.stimulation_url
    )
    arousal = ArousalConfig(
        enabled=bool(ar_d.get("enabled", ar_default.enabled)),
        ring_url=ring_url,
        stimulation_url=str(ar_d.get("stimulation_url", stimulation_url)),
        button_urls=[str(u) for u in ar_d.get("button_urls", ar_default.button_urls)],
        heart_rate_address=str(ar_d.get("heart_rate_address", "")),
        heart_rate_label=str(ar_d.get("heart_rate_label", "")),
    )
    return GatewayConfig(
        player=player,
        funscript_search_paths=search_paths,
        inputs=inputs,
        outputs=outputs,
        data_logging=data_logging,
        arousal=arousal,
    )


# ---------------------------------------------------------------------------
# Load
# ---------------------------------------------------------------------------

def load_config() -> GatewayConfig:
    """Read config.toml and return a GatewayConfig.

    Returns a default config if the file is missing.
    Backs up the file as config.toml.bak on parse error and returns defaults.
    """
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if not CONFIG_PATH.exists():
        logger.info("No config file found at %s; using defaults.", CONFIG_PATH)
        return GatewayConfig()
    try:
        with CONFIG_PATH.open("rb") as fh:
            data = tomllib.load(fh)
        return _config_from_dict(data)
    except Exception as exc:  # noqa: BLE001
        bak = CONFIG_PATH.with_suffix(".toml.bak")
        logger.error(
            "Failed to parse %s (%s); backing up to %s and using defaults.",
            CONFIG_PATH,
            exc,
            bak,
        )
        try:
            shutil.copy2(CONFIG_PATH, bak)
        except OSError:
            pass
        return GatewayConfig()


# ---------------------------------------------------------------------------
# Input serialisation
# ---------------------------------------------------------------------------

def _input_to_dict(inp) -> dict:
    if isinstance(inp, FunscriptAxisInput):
        return {
            "type": "funscript_axis",
            "name": inp.name,
            "enabled": inp.enabled,
            "default_value": inp.default_value,
        }
    if isinstance(inp, RestimInput):
        return {
            "type": "restim",
            "name": inp.name,
            "url": inp.url,
            "enabled": inp.enabled,
            "poll_interval_s": inp.poll_interval_s,
            "default_value": inp.default_value,
            "condition": {
                "playing": inp.condition.playing,
                "volume_ui_enabled": inp.condition.volume_ui_enabled,
                "volume_ui_above": inp.condition.volume_ui_above,
                "volume_ui_threshold": inp.condition.volume_ui_threshold,
                "volume_device_enabled": inp.condition.volume_device_enabled,
                "volume_device_above": inp.condition.volume_device_above,
                "volume_device_threshold": inp.condition.volume_device_threshold,
            },
        }
    if isinstance(inp, RestimVolumeInput):
        return {
            "type": "restim_volume",
            "name": inp.name,
            "url": inp.url,
            "enabled": inp.enabled,
            "poll_interval_s": inp.poll_interval_s,
            "volume_source": inp.volume_source,
            "default_value": inp.default_value,
        }
    if isinstance(inp, CalculatedInput):
        return {
            "type": "calculated",
            "name": inp.name,
            "enabled": inp.enabled,
            "entries": [_calculated_entry_to_dict(e) for e in inp.entries],
        }
    if isinstance(inp, As5311Input):
        return {
            "type": "as5311",
            "name": inp.name,
            "url": inp.url,
            "enabled": inp.enabled,
            "threshold_mm": inp.threshold_mm,
            "range_mm": inp.range_mm,
        }
    if isinstance(inp, ArithmeticInput):
        return {
            "type": "arithmetic",
            "name": inp.name,
            "enabled": inp.enabled,
            "operation": inp.operation,
            "entries": [
                {"input_name": e.input_name, "multiplier": e.multiplier, "inverse": e.inverse}
                for e in inp.entries
            ],
        }
    if isinstance(inp, TasmotaInput):
        return {
            "type": "tasmota",
            "name": inp.name,
            "host": inp.host,
            "device_index": inp.device_index,
            "poll_interval_s": inp.poll_interval_s,
            "timeout_s": inp.timeout_s,
            "enabled": inp.enabled,
        }
    if isinstance(inp, HeartRateInput):
        return {
            "type": "heart_rate",
            "name": inp.name,
            "device_address": inp.device_address,
            "device_label": inp.device_label,
            "enabled": inp.enabled,
            "scale_min_bpm": inp.scale_min_bpm,
            "scale_max_bpm": inp.scale_max_bpm,
        }
    return {}


def _output_to_dict(output: OutputConfig) -> dict:
    return {
        "name": output.name,
        "enabled": output.enabled,
        "type": output.type,
        "input_name": output.input_name,
        "on_pause": output.on_pause,
        "on_disconnect": output.on_disconnect,
        "on_missing_input": output.on_missing_input,
        "threshold": {
            "threshold": output.threshold.threshold,
            "active_high": output.threshold.active_high,
            "hysteresis": output.threshold.hysteresis,
        },
        "tasmota": {
            "host": output.tasmota.host,
            "device_index": output.tasmota.device_index,
            "timeout_s": output.tasmota.timeout_s,
            "repeat_interval_s": output.tasmota.repeat_interval_s,
        },
        "mqtt": {
            "broker_host": output.mqtt.broker_host,
            "broker_port": output.mqtt.broker_port,
            "username": output.mqtt.username,
            "password": output.mqtt.password,
            "command_topic": output.mqtt.command_topic,
            "payload_on": output.mqtt.payload_on,
            "payload_off": output.mqtt.payload_off,
            "status_topic": output.mqtt.status_topic,
            "qos": output.mqtt.qos,
            "retain": output.mqtt.retain,
        },
        "ws": {
            "url": output.ws.url,
            "field_name": output.ws.field_name,
            "send_interval_s": output.ws.send_interval_s,
            "min_output": output.ws.min_output,
            "max_output": output.ws.max_output,
        },
    }


def _config_to_dict(config: GatewayConfig) -> dict:
    return {
        "player": {
            "type": config.player.type,
            "heresphere_host": config.player.heresphere_host,
            "mpc_hc_host": config.player.mpc_hc_host,
            "port": config.player.port,
            "poll_interval_ms": config.player.poll_interval_ms,
            "restim_autostart_enabled": config.player.restim_autostart_enabled,
            "restim_autostart_urls": list(config.player.restim_autostart_urls),
        },
        "funscript": {
            "search_paths": list(config.funscript_search_paths),
        },
        "inputs": [_input_to_dict(i) for i in config.inputs],
        "outputs": [_output_to_dict(o) for o in config.outputs],
        "data_logging": {
            "enabled": config.data_logging.enabled,
            "interval_s": config.data_logging.interval_s,
        },
        "arousal": {
            "enabled": config.arousal.enabled,
            "ring_url": config.arousal.ring_url,
            "button_urls": list(config.arousal.button_urls),
            "stimulation_url": config.arousal.stimulation_url,
            "heart_rate_address": config.arousal.heart_rate_address,
            "heart_rate_label": config.arousal.heart_rate_label,
        },
    }


def save_config(config: GatewayConfig) -> None:
    """Atomically write config to disk."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    data = _config_to_dict(config)
    fd, tmp_path = tempfile.mkstemp(dir=CONFIG_DIR, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            tomli_w.dump(data, fh)
        os.replace(tmp_path, CONFIG_PATH)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    logger.debug("Configuration saved to %s.", CONFIG_PATH)
