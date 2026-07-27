# Synapse — Bring-up Guide

End-to-end checklist to take the project from "files on disk" to "demo working."
Each phase verifies the previous one, so you catch issues early.

Recommended order: **hardware sanity → flash firmware → broker → hub foundation
→ smoke tests → AI activation → speaker enrollment → navigation**.

---

## Phase 0 — Prerequisites

Install once on the laptop (Windows 11):

| Tool | Purpose | Install |
|---|---|---|
| Arduino IDE 2.x | flash ESP32 firmware | https://www.arduino.cc/en/software |
| Python 3.11+ | run the hub | https://www.python.org/downloads/ (tick "Add to PATH") |
| Mosquitto | local MQTT broker | https://mosquitto.org/download/  (Windows installer) |
| Git | optional, for OTA workflow | https://git-scm.com |
| Ollama (Phase 5) | local LLM runtime | https://ollama.com/download |
| NVIDIA CUDA 12.x driver | GPU for Whisper + ECAPA | https://www.nvidia.com/Download/index.aspx |

Inside Arduino IDE, add ESP32 board support:

1. File → Preferences → Additional boards manager URLs:
   `https://raw.githubusercontent.com/espressif/arduino-esp32/gh-pages/package_esp32_index.json`
2. Tools → Board → Boards Manager → search "ESP32" → install **"esp32" by Espressif** (v3.0+ recommended).

Install the Arduino libraries used by both firmwares
(Sketch → Include Library → Manage Libraries):

| Library | Used by |
|---|---|
| PubSubClient by Nick O'Leary | both |
| ArduinoJson by Benoit Blanchon | both |
| TinyGPSPlus by Mikal Hart | Locket |
| Adafruit MPU6050 | Locket |
| Adafruit Unified Sensor | Locket (dep) |
| Adafruit BusIO | both (dep) |
| Adafruit SH110X | Bracelet |
| Adafruit GFX | Bracelet (dep) |
| SparkFun MAX3010x Pulse and Proximity Sensor Library | Bracelet |

---

## Phase 1 — Hardware sanity check

Before applying power, confirm:

**Locket (ESP32 DevKit V1):**
- INMP441: WS=15, SCK=14, SD=32, L/R → GND, VDD = 3V3
- NEO-6M: TX→GPIO 16, RX→GPIO 17, VCC = 3V3
- MPU6050: SDA=21, SCL=22, AD0 → GND (addr 0x68)
- 470 µF + 100 nF caps between VIN and GND, near the ESP32 (Wi-Fi TX peaks)

**Bracelet (ESP32 DevKit V1):**
- SH1106 OLED: SDA=21, SCL=22, VCC=3V3, address 0x3C
- MAX30102: SDA=21, SCL=22, VCC=3V3, address 0x57
- Motor circuit: GPIO 13 → 1 kΩ → 2N2222 base; motor (+) on 3V3; motor (−) on collector; emitter to GND; **flyback diode reversed across motor**
- Only **one** pair of 4.7 kΩ I²C pull-ups on the bus (desolder duplicates on stacked breakouts)
- 470 µF + 100 nF caps between VIN and GND, near the ESP32 (J5019 is noisy)

If any cap or flyback is missing, fix it before powering on. The firmware
disables the brownout detector on the Bracelet, which only works safely with
the hardware mitigations in place.

---

## Phase 2 — Flash the firmware

### 2.1  Configure credentials

Edit `firmware/common/synapse_config.h`:

```c
#define WIFI_SSID   "YourWiFi"
#define WIFI_PASS   "YourPassword"
#define HUB_IP      "192.168.1.X"   // <- laptop's LAN IP (run `ipconfig`)
```

Notes:
- ESP32 supports **2.4 GHz Wi-Fi only**. A 5 GHz-only SSID will fail silently.
- The laptop's IP must be on the same subnet as the ESP32 nodes.

### 2.2  Sync shared headers into each sketch folder

Arduino IDE can't include files outside the sketch directory, so copy them:

```powershell
powershell -ExecutionPolicy Bypass -File tools\sync_firmware_common.ps1
```

Re-run this after any edit to `firmware/common/*.h`.

### 2.3  Flash the Locket

1. Open `firmware/locket/locket.ino` in Arduino IDE.
2. Tools menu:
   - Board: **ESP32 Dev Module**
   - Upload Speed: **921600**
   - Flash Frequency: 80 MHz
   - Flash Mode: QIO
   - Partition Scheme: **Default 4MB with spiffs (1.2MB APP / 1.5MB SPIFFS)** — gives room for OTA
   - PSRAM: Disabled (unless your DevKit has PSRAM)
   - Port: COMx (the one that appears when you plug in the Locket)
3. Click Upload. If "connecting…" hangs, press and hold the **BOOT** button on the ESP32 until upload starts.
4. After flash, open Serial Monitor at **115200 baud**. Expected output:
   ```
   === Synapse Locket boot ===
   MPU6050 OK
   GPS UART up
   I2S mic up
   Networking starting (background)
   Synapse Locket online
   ```

### 2.4  Flash the Bracelet

1. Open `firmware/bracelet/bracelet.ino`.
2. Same Tools settings as the Locket.
3. Flash. Expected Serial output:
   ```
   === Synapse Bracelet boot ===
   OLED OK
   MAX30102 OK
   Synapse Bracelet online
   ```
4. The OLED should show "**Synapse Bracelet  booting…**" briefly, then the status bar starts ticking.

If OLED stays blank: I²C address mismatch (try 0x3D), or pull-up issue. If
the ESP32 reboots when the motor fires: flyback diode missing or wrong polarity.

---

## Phase 2.5 — Dynamic hub discovery (no more reflashing on IP change)

Both firmwares listen for a UDP beacon from the hub on port 5006 and update
their MQTT + audio target whenever the beacon's advertised IP changes. This
means: **flash once, then the ESPs follow the laptop's IP automatically** —
critical when using a phone hotspot that picks a fresh subnet each session.

- `HUB_IP` in `synapse_config.h` is now just the compile-time fallback. It's
  used for ~3 s after boot, then overwritten by the first beacon.
- On the laptop, `python hub/main.py` runs a `beacon_loop` task that
  broadcasts `SYNAPSE_HUB:<ip>:5005` every 3 seconds.
- **If you're running Mosquitto only (no `main.py`) — e.g. hardware bring-up
  with `trigger_test`** — start the beacon separately in a spare terminal:
  ```powershell
  python -m hub.tools.run_beacon
  ```
  Otherwise the ESPs would be stuck on the stale compile-time `HUB_IP` and
  never find the broker.
- The ESP-side discovery is in `SynapseNet::pollDiscovery()`. When the IP
  changes it calls `_mqtt.disconnect()` so the next reconnect lands on the
  new address. The Locket's audio TCP reader reads `net.hubIp()` on each
  connect attempt, so it picks up the change transparently.

**One-time Windows firewall step:** allow `python.exe` on Private networks
when prompted (or pre-create an outbound UDP rule for port 5006). Without
this, the broadcast leaves the laptop but never reaches the ESPs.

**Verify the beacon is going out** from the laptop:

```powershell
# Watch your own broadcasts with Wireshark or:
& "C:\Program Files\mosquitto\mosquitto.exe" --help   # just to confirm tools are on PATH
```

Or simpler: with the hub running, the ESP Serial monitor will print:
```
[discovery] hub IP 10.176.214.197 -> 10.29.177.197
```
…shortly after Wi-Fi joins, confirming end-to-end discovery.

---

## Phase 3 — Local broker + Python foundation

### 3.1  Start Mosquitto

Open a dedicated PowerShell window and leave it running:

```powershell
& "C:\Program Files\mosquitto\mosquitto.exe" -c infra\mosquitto.conf -v
```

You should see `mosquitto version 2.x.x starting` and it should sit on
`Opening ipv4 listen socket on port 1883.`

### 3.2  Watch raw traffic (optional but recommended)

In another window:

```powershell
& "C:\Program Files\mosquitto\mosquitto_sub.exe" -h 127.0.0.1 -t "synapse/#" -v
```

With both ESP32s flashed and powered, you should see lines like:

```
synapse/locket/status   {"state":"online","uptime_s":12,"rssi":-58,"heap":234560}
synapse/bracelet/status {"state":"online","uptime_s":11,"rssi":-61,"heap":219120}
synapse/locket/gps      {"fix":false}
synapse/bracelet/vitals {"hr":0,"hr_inst":0,"ir":1234,"finger":false,...}
```

**If you don't see anything**, check:
- Both ESP32s connected to Wi-Fi (check Serial monitor)
- Laptop firewall isn't blocking port 1883 (allow private networks)
- `HUB_IP` in `synapse_config.h` matches `ipconfig`'s IPv4 address

### 3.3  Python venv + foundation dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install aiomqtt pyyaml dateparser
```

That's enough to run the foundation. Full AI stack comes in Phase 5.

### 3.4  Start the hub

```powershell
python hub\main.py
```

Expected log:

```
17:32:01 [hub       ] Synapse hub starting
17:32:01 [hub       ] Restored 0 pending task(s) from SQLite
17:32:01 [audio     ] AI pipeline disabled - counting frames only
17:32:01 [telemetry ] status synapse/locket/status   -> online
17:32:01 [telemetry ] status synapse/bracelet/status -> online
17:32:03 [telemetry ] vitals HR=0   temp=31.2 finger=false
```

Leave the hub running for the smoke tests.

---

## Phase 4 — Smoke tests (no AI needed)

Open a third PowerShell, activate the venv, and run each test:

```powershell
.\.venv\Scripts\Activate.ps1

# 1. Vibrate the bracelet (single pulse)
python -m hub.tools.trigger_test vibrate --pattern single

# 2. Vibrate with a double pattern, longer
python -m hub.tools.trigger_test vibrate --pattern double --duration 400

# 3. Show a task on the OLED (auto-switches to Tasks page)
python -m hub.tools.trigger_test task "Call Mom" --priority 2

# 4. Show a nav arrow
python -m hub.tools.trigger_test nav --arrow left --distance 25 --instruction "Turn left in 25m"

# 5. Force a page
python -m hub.tools.trigger_test page vitals

# 6. End-to-end scheduler: fires 10 seconds from now
python -m hub.tools.trigger_test schedule "Demo task" --in 10

# 7. Clear bracelet state
python -m hub.tools.trigger_test clear
```

For step 6, in the **hub** window you should see (after ~10 s):
```
17:35:14 [hub       ] FIRE task #1 : Demo task
```
…and the bracelet should buzz + show "Demo task".

**Audio path test:** speak loudly near the Locket. In the hub log you should
see "received 50 audio frames (~1.0s)" lines while you speak, then nothing
when you go quiet. That confirms VAD + TCP audio stream is working.

**GPS test:** take the Locket outdoors with sky view, wait 30–60 s. The
`synapse/locket/gps` topic should switch from `{"fix":false}` to
`{"fix":true,"lat":...,"lon":...}`.

**Step counter test:** walk around with the Locket clipped to your chest.
`synapse/locket/motion` should increment, and the bracelet OLED should
update its "Steps" field via the mirror logic.

If everything above passes, **the hardware + firmware + transport + scheduler
loop is fully verified**. AI is now pure software, runnable on the laptop.

---

## Phase 5 — Enable the AI pipeline

### 5.1  Install Ollama + pull the LLM

Download and install Ollama, then in PowerShell:

```powershell
ollama pull qwen2.5:7b-instruct
ollama list
```

Verify it answers a test prompt:

```powershell
ollama run qwen2.5:7b-instruct "say hello in urdu"
```

### 5.2  Install full Python deps

```powershell
.\.venv\Scripts\Activate.ps1
pip install -r hub\requirements.txt

# Torch with CUDA 12.1 wheel for the RTX 4070:
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu121
```

The first `pip install` will pull faster-whisper, ollama-python, speechbrain,
osmnx, etc. ~2 GB of downloads.

Verify CUDA:
```powershell
python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```
Should print `True NVIDIA GeForce RTX 4070 Laptop GPU` (or your exact name).

### 5.3  Flip the AI flag

Edit `hub/config.yaml`:

```yaml
ai:
  enabled: true               # <- flip this
```

Restart the hub (`Ctrl+C` then re-run `python hub\main.py`).

First start will download the Whisper model (~250 MB for `small`). Expect:

```
17:50:02 [hub.ai.stt] Loading Whisper model=small device=cuda compute=float16
17:50:18 [hub.ai.stt] Whisper model loaded
17:50:18 [audio     ] AudioPipeline starting (STT=small, NLP=qwen2.5:7b-instruct, speakerID=off)
```

### 5.4  Speak a task

Speak clearly to the Locket (in English or Urdu):

> "Remind me to call mom at 5 PM today"

In the hub log you should see (latency ~1–3 s):

```
17:51:02 [audio     ] Flushing audio segment 3200 ms (reason=silence)
17:51:03 [hub.ai.stt] STT [en] Remind me to call mom at 5 PM today
17:51:04 [hub.ai.nlp] NLP intent=schedule_task tasks=1
17:51:04 [hub.scheduler.queue] Scheduled #2 at 2026-05-11 17:00:00 : call mom
```

The bracelet shows the immediate ack ("Scheduled: call mom") and the task
will fire at the scheduled time.

---

## Phase 6 — Speaker priority (optional)

### 6.1  Record clean voice samples

Use Audacity, Voice Recorder, `ffmpeg`, or anything else. Output: **16 kHz mono WAV**,
~5–10 seconds of clean speech per known voice. Save as e.g. `samples\dad.wav`,
`samples\ali.wav`.

If you have a stereo or 44.1 kHz file, convert with:

```powershell
ffmpeg -i source.wav -ac 1 -ar 16000 samples\dad.wav
```

### 6.2  Enroll

```powershell
python -m hub.tools.enroll_voice --name parent  --priority 3 --wav samples\dad.wav
python -m hub.tools.enroll_voice --name friend  --priority 1 --wav samples\ali.wav
python -m hub.tools.enroll_voice --name self    --priority 2 --wav samples\me.wav
```

First run downloads the ECAPA model (~17 MB) to `pretrained_models/`.

### 6.3  Enable in config

```yaml
ai:
  speaker_id:
    enabled: true
    similarity_threshold: 0.55   # raise to reduce false positives
```

Restart the hub. Now when someone enrolled speaks, the log will show:

```
17:55:03 [hub.ai.pipeline] Speaker: parent (sim=0.71, priority=3)
```

Tasks they request inherit at least their enrolled priority — so "parent → call me later"
fires with a long-vibration pattern even if the LLM scored it casual.

---

## Phase 7 — Navigation (optional)

### 7.1  Set the campus place name

Edit `hub/config.yaml`:

```yaml
nav:
  place: "FAST NUCES Islamabad, Pakistan"
  cache_path: "data/campus_graph.graphml"
```

Use a name that resolves on OpenStreetMap. If `graph_from_place` fails,
try a broader area ("F-11, Islamabad, Pakistan") or use a bounding box
manually inside `osm_graph.py`.

### 7.2  First fetch + smoke test

```powershell
python -m hub.tools.test_nav --from 33.6500,73.0220 --to 33.6512,73.0245
```

First run downloads the walking graph (one-time, then cached). You should see:

```
Loading cached OSM graph from data\campus_graph.graphml
Computed 7 nav step(s):
  [ 0] up      45 m   Continue straight
  [ 1] right   30 m   Turn right
  ...
```

Add `--emit` to stream each step to the bracelet OLED:

```powershell
python -m hub.tools.test_nav --from 33.6500,73.0220 --to 33.6512,73.0245 --emit --step-delay 2
```

---

## Phase 8 — OTA updates (for after the first flash)

Once the ESP32s are on Wi-Fi, you can re-flash without unplugging USB.

1. Arduino IDE → Tools → Port → you'll see a **network port** like
   `synapse-locket at 192.168.1.42`.
2. Select it. Tools → Upload → Arduino will prompt for the OTA password
   (default in `synapse_config.h`: `synapse_ota_dev`).
3. The ESP32 receives the new firmware over Wi-Fi and reboots.

OTA partition is enabled by the "Default 4MB with spiffs" scheme. If you
chose a non-OTA partition, OTA will fail with "not enough space."

---

## Troubleshooting

**ESP32 won't connect to Wi-Fi**
- 5 GHz network? Switch to a 2.4 GHz SSID.
- Long passwords with special chars: try without those chars to isolate.
- Watch Serial output during boot — it logs `WiFi.status()` codes.

**MQTT shows nothing**
- Firewall blocking 1883. Allow `mosquitto.exe` for Private networks.
- Wrong `HUB_IP`: check `ipconfig` for the *Wireless LAN adapter* IPv4.

**Bracelet OLED blank**
- I²C address: try 0x3D. Edit `OLED_ADDR` in `bracelet.ino`.
- Pull-ups: multiple stacked breakouts each have 4.7 kΩ → effective resistance halves. Desolder duplicates.

**Bracelet reboots when motor fires**
- Flyback diode missing or wired backwards (cathode goes to motor+).
- VIN bulk cap missing or too far from ESP32.

**MAX30102 always reads "no finger"**
- Strap is loose. Cinch the bracelet snugly so the sensor surface touches skin.
- LED brightness too low: raise `setPulseAmplitudeIR(0x1F)` toward 0x3F in `bracelet.ino`.

**GPS never gets a fix**
- Indoors is hopeless. Stand near a window or go outside.
- Cold start needs 30–60 s. Don't move the device.
- Verify TX/RX aren't swapped (a common one).

**Audio frames not arriving at hub**
- Speak louder, or lower `VAD_RMS_THRESHOLD` in `locket.ino` to ~300.
- Hub log shows TCP connection? If "Bad audio frame length" appears, restart both sides.

**Whisper says CUDA out of memory**
- Drop `model_size` to `base` or `small` in `config.yaml`.
- Or switch `compute_type: int8` (slightly worse quality, fits in 2 GB).

**Ollama is very slow first time**
- First chat loads the 7B model into VRAM (~30 s). Subsequent calls are fast (<1 s on a 4070).

**OSMnx fetch fails / no graph**
- `graph_from_place` couldn't geocode your name. Try a wider bbox or
  the place's full name as it appears on openstreetmap.org.

**Brownout reset chains**
- Disabling the brownout detector hides resets but doesn't fix them. If the
  ESP32 still resets, you have a real power problem — bigger cap, shorter
  motor lead, or move motor (+) back to 3V3 from VIN.
