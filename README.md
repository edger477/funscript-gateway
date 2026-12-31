# funscript-gateway

A Windows desktop bridge service that connects video players to smart home and IoT outputs using funscript haptic axis data.

## What it does

When you play a video in a supported player, funscript-gateway reads the associated `.funscript` file, evaluates the haptic values in real time, and drives physical outputs (smart plugs, MQTT devices) based on configurable thresholds. Useful for synchronising real-world effects — lighting, devices, anything switchable — to video content.

**Supported players:**
- [HereSphere](https://heresphere.com/) (VR player) — event-driven TCP connection
- [MPC-HC](https://github.com/clsid2/mpc-hc) — HTTP polling via web interface

**Supported outputs:**
- Tasmota smart plugs — HTTP API
- Any MQTT broker / device (e.g. Home Assistant, Tasmota via MQTT)

---

## How it works

```
Video player ──► funscript-gateway ──► evaluates input value at current timestamp
                                    │   (funscript axis / restim poll / encoder / calculated)
                                    └──► applies threshold + hysteresis ──► ON / OFF
                                                                         └──► Tasmota HTTP
                                                                         └──► MQTT publish
```

1. The player reports its current playback position.
2. For **Funscript Axis** inputs: the gateway looks up the funscript file (e.g. `myvideo.volume.funscript`) and interpolates its value (0–100) at the current timestamp.
3. For **Restim** inputs: the gateway polls the configured HTTP endpoint at the configured interval and evaluates conditions (playing state, volume thresholds).
4. For **AS5311** inputs: the gateway receives position data from a magnetic linear encoder via WebSocket and maps it to 0–100 using configurable threshold and range.
5. For **Tasmota** inputs: the gateway polls a Tasmota device's power state via HTTP and maps OFF→0, ON→100.
6. For **Calculated (Logical)** inputs: the gateway combines one or more inputs using AND / OR / XOR logic, converting each input to a boolean with its own configurable threshold and direction.
7. For **Calculated (Arithmetic)** inputs: the gateway computes a weighted average of selected inputs — each entry has a configurable multiplier (1–4) — and outputs the result as a continuous 0–100 value.
8. For **Heart Rate (BLE)** inputs: the gateway connects to a Bluetooth Low Energy heart rate sensor, reads beats-per-minute via the standard GATT Heart Rate Profile, and maps it linearly to 0–100 using configurable min/max BPM bounds.
9. Every 50 ms, each output reads its assigned input value and applies a threshold + hysteresis to produce ON or OFF, which is sent to the device.

### Funscript file naming

Files must follow the pattern:

```
{video-basename}.{axis-name}.funscript
```

For example, if the video is `scene.mp4` and you have an axis named `volume`:

```
scene.volume.funscript
```

The gateway searches configured search paths and the video's own folder.

---

## Installation

Download the latest build from [Releases](../../releases) and run it. No installation required.

- **Windows:** `funscript-gateway.exe`
- **Linux:** `funscript-gateway-x86_64.AppImage` — `chmod +x` it and run. Built on Ubuntu 22.04 (needs glibc 2.35+).

To run from source:

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
python -m funscript_gateway.main
```

---

## Player setup

### HereSphere

Enable the companion app / network API in HereSphere settings. The default port is `23554`.

In funscript-gateway → **Settings** tab:
- Player type: `heresphere`
- Host: `127.0.0.1` (or the HereSphere machine's IP)
- Port: `23554`

### MPC-HC

Enable the Web Interface in MPC-HC: **View → Options → Player → Web Interface**, tick *Listen on port* and set port `13579`.

In funscript-gateway → **Settings** tab:
- Player type: `mpc_hc`
- Host: `127.0.0.1`
- Port: `13579`
- Poll interval: `150` ms

---

## Automation

### Restim autostart

When you start playing a video, funscript-gateway can automatically start any restim instances that are currently stopped.

In funscript-gateway → **Settings** tab → **Player Settings**:
- Tick **On start playing, start restim instances**
- Enter the comma-separated restim base URLs in the **Restim URLs** field (e.g. `http://localhost:12348/v1,http://localhost:12349/v1`)

On every play-start transition (player goes from not-playing to playing), the gateway checks `GET {url}/status` for each configured URL. If `playing` is `false`, it calls `GET {url}/actions/start`. Instances already playing are left undisturbed. Failures are logged as warnings and do not affect playback.

---

## Inputs

In the **Inputs** tab, configure the data sources that outputs read from. Seven input types are available:

### Funscript Axis

Reads the interpolated value from a `.funscript` file at the current playback position.

| Setting | Description |
|---------|-------------|
| **Name** | Axis name — must match the funscript filename segment (e.g. `volume` for `myvideo.volume.funscript`) |
| **Default value** | Value (0–1) to use when the funscript file is not found for the current video. Outputs always receive this value when the file is absent; `on_missing_input` does not apply. |
| **Enabled** | Toggle without deleting |

The **Refresh** button re-runs file discovery for the current video. Axes discovered automatically from funscript files start **disabled** — enable them in the Inputs tab once you've reviewed them.

### Restim

Polls an HTTP endpoint and evaluates one or more conditions against the response. Produces ON (100) when all enabled conditions pass, OFF (0) otherwise. Evaluated continuously regardless of player state.

| Setting | Description |
|---------|-------------|
| **Name** | Input name |
| **URL** | HTTP GET endpoint (default: `http://localhost:12348/v1/status`) |
| **Poll interval** | How often to poll, in seconds |
| **Default state** | Output when the endpoint is unreachable: `off` or `on` |
| **Conditions** | Playing (yes/no/any), volume UI above/below threshold, volume device above/below threshold. Each condition has its own enable checkbox. All enabled conditions must pass. |

### AS5311 Magnetic Encoder

Receives position data from the restim AS5311 magnetic linear encoder via a persistent WebSocket connection. Maps a configurable position window to 0–100. Evaluated continuously regardless of player state.

| Setting | Description |
|---------|-------------|
| **Name** | Input name |
| **WebSocket URL** | Encoder endpoint (default: `ws://localhost:12346/sensors/as5311`) |
| **Threshold (mm)** | Position that maps to output value 0 |
| **Range (mm)** | Span from threshold to full scale. `threshold + range` maps to output value 100. The natural AS5311 range is 2 mm per pole pair. |

Multiple inputs pointing to the same URL share one WebSocket connection.

### Tasmota

Polls a Tasmota device's power state via its HTTP API. Maps OFF→0 (0%), ON→100 (100%). Evaluated continuously regardless of player state.

| Setting | Description |
|---------|-------------|
| **Name** | Input name |
| **Host** | Hostname or IP of the Tasmota device |
| **Device index** | Power channel index, usually `1` |
| **Poll interval** | How often to query, in seconds |
| **Timeout** | HTTP request timeout, in seconds |

### Calculated (Logical)

Combines one or more non-calculated inputs using AND / OR / XOR, evaluated left-to-right. Each entry first converts its input's continuous 0–100 value to a boolean using a configurable threshold and direction, then combines the results. Produces ON (100) or OFF (0). Evaluated continuously regardless of player state.

| Setting | Description |
|---------|-------------|
| **Name** | Input name |
| **Entries** | At least 1 non-calculated input. First entry has no operator; subsequent entries specify AND / OR / XOR. Each entry also has a direction (≥ / < / hysteresis) and threshold (0–100) for the boolean conversion. **Hysteresis** takes two thresholds: the entry turns ON when the value reaches the *on* threshold and stays ON until it drops below the *off* threshold (e.g. on ≥ 60, off < 40), which stops it flickering around a single threshold. |

The formula is shown live in the dialog, e.g. `(vibration ≥ 60.0 or restim < 30.0)` or `(as5311 [on ≥ 60.0, off < 40.0])`.

### Heart Rate (BLE)

Connects to a Bluetooth Low Energy heart rate sensor using the standard GATT Heart Rate Profile (0x180D / 0x2A37). Receives BPM notifications pushed by the device (~1 Hz) and maps them linearly to 0–100. Evaluated continuously regardless of player state.

| Setting | Description |
|---------|-------------|
| **Name** | Input name |
| **Device address** | BLE address of the paired sensor. Use the **Scan…** button to discover nearby HR devices automatically. |
| **Device name** | Human-readable label (auto-filled by scan, display only) |
| **Min BPM (→ 0)** | BPM value that maps to output 0. Default: `40` |
| **Max BPM (→ 100)** | BPM value that maps to output 100. Default: `180` |

**Device compatibility:**
- BLE chest straps (Polar H10, Wahoo TICKR, Garmin HRM, Coospo, etc.) — works universally
- Polar / Garmin watches — works when **Broadcast Heart Rate** mode is active in the watch activity
- Apple Watch, Samsung Galaxy Watch, Fitbit — not supported (no standard GATT HR exposure)

**Prerequisites:** The device must be **paired in Windows Bluetooth settings** before the app can connect. If the connection drops, the gateway retries automatically every 5 seconds.

The value bar in the Inputs tab shows the current BPM reading; the status column shows the device label or address.

### Calculated (Arithmetic)

Computes a weighted average of selected inputs. Each entry contributes its current value multiplied by a configurable weight (1–4); the result is divided by the total weight and clamped to 0–100. Useful for blending multiple continuous inputs into a single value. Arithmetic inputs can reference both primary inputs and Calculated (Logical) inputs. Evaluated continuously regardless of player state.

| Setting | Description |
|---------|-------------|
| **Name** | Input name |
| **Entries** | At least 1 input. Each entry has an input selection and a multiplier (1–4). |

Formula: `output = Σ(value_i × mult_i) / Σ(mult_i)`, clamped to 0–100. The live formula label shows e.g. `(A × 2 + B) ÷ 3`.

---

## Outputs

Each output maps one input to one device. Add outputs in the **Outputs** tab.

### Common settings

| Setting | Description |
|---------|-------------|
| **Name** | Display name |
| **Input** | Which input value to read |
| **Enabled** | Toggle without deleting |
| **On pause** | What to do when playback is paused or stopped: `hold` (keep last state), `force_off`, `force_on` |
| **On disconnect** | What to do when the player disconnects: `hold`, `force_off`, `force_on` |
| **On missing input** | What to do when the named input is not in the inputs list: `hold`, `force_off`, `force_on` |

### Threshold settings

| Setting | Description |
|---------|-------------|
| **Threshold** | 0–100 value at which the output switches |
| **Active high** | If checked: ON when value ≥ threshold. If unchecked: ON when value < threshold |
| **Hysteresis** | Dead-band around threshold to prevent rapid toggling. E.g. threshold=50, hysteresis=10 → turns ON at 60, turns OFF at 40 |

---

## Driver types

### Tasmota (HTTP)

Sends commands directly to Tasmota's HTTP API. No broker required.

| Setting | Description |
|---------|-------------|
| **Host** | Hostname or IP of the Tasmota device (e.g. `tasmota-[device-id]` or `192.168.1.[x]`) |
| **Device index** | Power channel index, usually `1` |
| **Timeout (s)** | HTTP request timeout |
| **Repeat interval (s)** | When > 0, re-sends the ON command every N seconds while the output is active. Required when the device is in pulse mode (see below). `0` = disabled. |

#### Pulse mode (automatic hardware safety off)

If you want the device to turn itself off automatically even if your network or this app fails, configure Tasmota's *PulseTime* in the Tasmota console:

```
PulseTime1 160   # channel 1 auto-off after 60 seconds
PulseTime1 130   # channel 1 auto-off after 30 seconds
```

*(PulseTime values 112–65535 encode seconds as `value − 100`.)*

When pulse mode is active, funscript-gateway must repeatedly send the ON command to keep the relay closed. Set **Repeat interval** to a value shorter than the pulse duration — e.g. if you use `PulseTime1 160` (60 s), set repeat interval to `45`.

Example output config for a Tasmota plug on the local network:

```toml
[[outputs]]
name = "my-plug"
enabled = true
type = "threshold_tasmota"
input_name = "volume"
on_pause = "hold"
on_disconnect = "force_off"
on_missing_input = "force_off"

[outputs.threshold]
threshold = 50.0
active_high = true
hysteresis = 10.0

[outputs.tasmota]
host = "tasmota-[device-hostname]"
device_index = 1
timeout_s = 3.0
repeat_interval_s = 0   # set to e.g. 45 if using PulseTime1 160
```

### MQTT

Publishes ON/OFF payloads to an MQTT broker. Works with Home Assistant, Mosquitto, or any Tasmota device connected via MQTT.

| Setting | Description |
|---------|-------------|
| **Broker host** | Hostname or IP of the MQTT broker |
| **Broker port** | Usually `1883` |
| **Username / Password** | Broker credentials if required |
| **Command topic** | Topic to publish to (e.g. `cmnd/[device-id]/POWER`) |
| **Payload ON / OFF** | Message sent for each state (Tasmota default: `ON` / `OFF`) |
| **Status topic** | Optional topic to subscribe to for confirmed state feedback (e.g. `stat/[device-id]/POWER`) |
| **QoS** | MQTT quality of service: `0`, `1`, or `2` |
| **Retain** | Whether the broker should retain the last message |

#### Finding your Tasmota MQTT topics

In the Tasmota web UI, go to **Console**. When you toggle the device you will see log lines like:

```
MQT: stat/tasmota_[DEVICE_ID]/RESULT = {"POWER":"ON"}
MQT: stat/tasmota_[DEVICE_ID]/POWER = ON
```

The topics to use:
- **Command topic:** `cmnd/tasmota_[DEVICE_ID]/POWER`
- **Status topic:** `stat/tasmota_[DEVICE_ID]/POWER`

Example output config for a Tasmota device controlled via Home Assistant MQTT:

```toml
[[outputs]]
name = "my-mqtt-device"
enabled = true
type = "threshold_mqtt"
input_name = "volume-prostate"
on_pause = "force_off"
on_disconnect = "force_off"
on_missing_input = "force_off"

[outputs.threshold]
threshold = 50.0
active_high = true
hysteresis = 20.0

[outputs.mqtt]
broker_host = "[homeassistant-hostname-or-ip]"
broker_port = 1883
username = "[mqtt-username]"
password = "[mqtt-password]"
command_topic = "cmnd/tasmota_[DEVICE_ID]/POWER"
payload_on = "ON"
payload_off = "OFF"
status_topic = "stat/tasmota_[DEVICE_ID]/POWER"
qos = 2
retain = true
```

### WebSocket (continuous value)

Sends the input value as a continuous numeric stream to a WebSocket endpoint. Useful for integrating with apps that accept real-time sensor data, such as restim's pressure sensor interface.

| Setting | Description |
|---------|-------------|
| **URL** | WebSocket endpoint (e.g. `ws://localhost:12346/sensors/pressure`) |
| **Field name** | JSON key in the message — must be a valid identifier |
| **Send interval (s)** | How often to send, in seconds (range 0.1–10, default 1.0) |
| **Min output** | Output value when input = 0 |
| **Max output** | Output value when input = 100 |

**Message format:** `{"<field name>": <value>}`

**Mapping formula:** `output = min_output + (max_output − min_output) × input ÷ 100`

The connection is maintained persistently and reconnected automatically on failure.

**On pause / disconnect:** when the input is unavailable or the player is paused (for Funscript Axis inputs), the output value is set to `min_output`.

The State column in the Outputs tab shows the current mapped output value in real time.

#### Example — Heart Rate → restim pressure

To drive restim's pressure effect from a BLE heart rate monitor:

| Setting | Value |
|---------|-------|
| **URL** | `ws://localhost:12346/sensors/pressure` |
| **Field name** | `pressure` |
| **Send interval** | `1.0` s |
| **Min output** | `100000` |
| **Max output** | `110000` |

This maps BPM 0–100 (as scaled by the Heart Rate input) to restim's default pressure range: 100000 is the default threshold and 110000 is threshold + range, so the effect intensity scales naturally with heart rate.

Example output config:

```toml
[[outputs]]
name = "hr-pressure"
enabled = true
type = "ws_value"
input_name = "heart-rate"
on_pause = "hold"
on_disconnect = "hold"
on_missing_input = "hold"

[outputs.ws]
url = "ws://localhost:12346/sensors/pressure"
field_name = "pressure"
send_interval_s = 1.0
min_output = 100000.0
max_output = 110000.0
```

---

## Arousal tab

Shows and records signals that say something about arousal. **It only listens: it never changes the stimulation.** The recordings are meant for developing an arousal score later.

**You need:**

- A FOC-Stim box with an AS5311 ring sensor
- Restim v1.67+arousal.2 or newer from [edger477/restim](https://github.com/edger477/restim/releases). v1.67+arousal lacks the measured values; other versions deliver the ring only.
- Optional: a Bluetooth heart-rate strap

**What it records:** ring position (every sample), heart rate, the values Restim sends to the box (strength, frequencies, pulse settings, position), what the box measures (current per electrode, power, skin resistance), button marks, the player's position and the name of the media file.

### Recording a session

1. Start Restim, then open the **Arousal** tab and tick **Enabled**. If Restim does not use port 12346, change the addresses under **Sources** and press **Apply**.
2. For heart rate, press **Scan…**, choose the device, then press **Apply**.
3. Start a signal in Restim. The ring only sends data while a signal is playing.
4. Press **Set relaxed** and **Set fully hard** when each applies.
5. Press **Start recording**.
6. Use the button on the box to mark what you feel:

   | Press | Meaning |
   |-------|---------|
   | Short | I'm close |
   | Hold 1 second or longer | Orgasm started |

   The mark shows up when you let go, but is dated to when you pressed.
7. Press **Stop recording**. **Open folder** shows the file.

A line labelled "slip" means that the ring position jumped by 2 mm, a sensor error. Set both calibration points again after one.

### Sharing a recording

Recordings stay on your computer; the gateway does not upload anything. Before you send one to somebody:

- It holds **intimate health data**: heart rate, arousal and orgasm times. Send it privately, not as an attachment to a public issue or forum post.
- It contains the date and time of the session and the **name of the media file**, but no folder names. The file is plain text: search for `player_file` to change a name.

### File format

`arousal_log/arousal_YYYYMMDD_HHMMSS.csv` in the [config directory](#configuration-file), one row per event: `time_s,kind,value`. `time_s` is a Unix timestamp. Rows can be slightly out of time order.

| Kind | Value |
|------|-------|
| `ring_mm` | Ring position in mm, unfiltered |
| `slip_mm` | Size of a detected position jump |
| `relaxed_mm`, `hard_mm` | Calibration points |
| `heart_rate_bpm` | Heart rate |
| `button` | `1` pressed, `0` released |
| `mark`, `mark_orgasm` | Short press, long press |
| `stim_active` | `1` signal running, `0` stopped |
| `stim_…` | Values sent to the box. Written when they change; each holds until its next row or until `stim_active` is `0` |
| `meas_…` | Values reported by the box every 50 pulses, see below. Written and valid like `stim_…` |
| `player_file`, `player_state`, `player_time_ms` | Media file name, connection state, position |

Requested strength is `stim_amplitude_amps` × `stim_device_volume`. What the box reports, with `a`–`d` for the electrodes (`d` is 0 with three electrodes):

| Kind | Value |
|------|-------|
| `meas_rms_a` … | Measured current in A, averaged (RMS) since the previous report, pauses between pulses included |
| `meas_peak_a` … | Highest measured current in A since the previous report |
| `meas_power_total`, `meas_power_skin` | Estimated power in W: total, and the part reaching the skin |
| `meas_skin_r_a` …, `meas_skin_x_a` … | Estimated skin resistance and reactance in Ω at the carrier frequency |
| `meas_pulse_frequency_hz` | Actual pulse frequency |
| `meas_voltage_utilization`, `meas_transformer_utilization` | How close the box is to its limits, 0–1 |

---

## Data logging

funscript-gateway can record all inputs, outputs, and player state to a CSV file for later analysis. Enable it in **Settings → Data Logging**.

Each session produces a timestamped file in the `data_log` subfolder of the
[config directory](#configuration-file):

```
<config-dir>\data_log\session_YYYYMMDD_HHMMSS.csv
```

The file is wide-format — one row per sample, one column per signal — so you can load it directly into pandas or Excel and correlate columns without reshaping:

```python
import pandas as pd
df = pd.read_csv(r"%APPDATA%\funscript-gateway\data_log\session_20260505_130000.csv")
df[["stroke_pct", "hr_pct"]].corr()
```

**Columns:**

| Column | Description |
|--------|-------------|
| `timestamp` | ISO 8601 datetime with millisecond precision |
| `wall_time_s` | Unix timestamp as a float |
| `player_state` | Connection state (e.g. `CONNECTED_AND_PLAYING`) |
| `player_file` | Basename of the currently loaded media file |
| `player_time_ms` | Current playback position in ms |
| `player_speed` | Playback speed multiplier |
| `{name}_pct` | Input value 0–100 for each configured input |
| `{name}_mm` | Raw position in mm (AS5311 inputs only) |
| `{name}_bpm` | Raw BPM reading (Heart Rate inputs only) |
| `{name}_in` | Input value seen by each output |
| `{name}_out` | Output state: `1` = ON, `0` = OFF |

When a Funscript Axis input has no file for the current video, its `_pct` cell is empty rather than `0` — keeping "no data" distinct from an actual zero in the funscript.

**Settings:**

| Setting | Description |
|---------|-------------|
| Enable | Turns logging on/off; takes effect immediately when Applied |
| Sample interval | How often to write a row (0.1–60 s, default 1.0 s) |
| Open log folder | Opens the `data_log` directory in the system file manager |

The column layout is fixed when each session file opens. If you add new inputs or outputs mid-session, click **Apply** in Settings to start a fresh file that includes them.

---

## Configuration file

Configuration is stored per platform:

| Platform | Path |
|----------|------|
| Windows | `%APPDATA%\funscript-gateway\config.toml` |
| macOS | `~/Library/Application Support/funscript-gateway/config.toml` |
| Linux | `$XDG_CONFIG_HOME/funscript-gateway/config.toml` (`~/.config/funscript-gateway/config.toml` by default) |

It is written automatically by the UI. You can also edit it manually — the app reloads it on next start. A config directory left by an older version in the home folder is migrated automatically on first launch.

---

## Logging

The log file (`funscript_gateway.log`) is written into the same directory as `config.toml` (see the table above). Rotating logs, 1 MB per file, 3 backups kept. Run with `--debug` for verbose output.

---

## Building from source

Requires Python 3.11+ and PyInstaller:

```bash
pip install -e ".[dev]"
python scripts/build.py            # Windows -> dist/funscript-gateway.exe
python scripts/build_appimage.py   # Linux   -> dist/funscript-gateway-x86_64.AppImage
```

`build_appimage.py` downloads `appimagetool` on first run (cached in `build/`).
