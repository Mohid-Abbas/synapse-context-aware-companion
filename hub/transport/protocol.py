"""Wire-protocol constants. Mirror of firmware/common/synapse_config.h.

If you change a topic name or port here, change it in the C++ header too,
or the two sides will silently stop talking.
"""

# ----- Transport endpoints --------------------------------------------------
MQTT_HOST = "127.0.0.1"          # used by the hub client; broker binds 0.0.0.0
MQTT_PORT = 1883
AUDIO_TCP_HOST = "0.0.0.0"
AUDIO_TCP_PORT = 5005

# UDP broadcast port for the hub-discovery beacon. The hub sends
# "SYNAPSE_HUB:<ip>:<audio_port>" packets here every few seconds so that
# ESP32 nodes can adapt to a changing laptop IP (phone hotspots randomise
# their subnet on each session).
DISCOVERY_UDP_PORT = 5006

# ----- MQTT topics ----------------------------------------------------------
T_LOCKET_GPS      = "synapse/locket/gps"
T_LOCKET_MOTION   = "synapse/locket/motion"
T_LOCKET_STATUS   = "synapse/locket/status"
T_LOCKET_CMD      = "synapse/locket/cmd"

T_BRACELET_VITALS = "synapse/bracelet/vitals"
T_BRACELET_STATUS = "synapse/bracelet/status"
T_BRACELET_CMD    = "synapse/bracelet/cmd"

ALL_TELEMETRY = (
    T_LOCKET_GPS, T_LOCKET_MOTION, T_LOCKET_STATUS,
    T_BRACELET_VITALS, T_BRACELET_STATUS,
)

# ----- Command actions (Hub -> Bracelet) ------------------------------------
# {"action":"vibrate", "duration_ms":300, "pattern":"single"|"double"|"long"}
CMD_VIBRATE   = "vibrate"
# {"action":"show_task", "text":"Call Mom", "priority":2, "expires_at":epoch}
CMD_SHOW_TASK = "show_task"
# {"action":"show_nav", "arrow":"left|right|up|uturn", "distance_m":N, "instruction":"..."}
CMD_SHOW_NAV  = "show_nav"
# {"action":"set_page", "page":"vitals|tasks|nav"}
CMD_SET_PAGE  = "set_page"
# {"action":"clear"}
CMD_CLEAR     = "clear"

# ----- Command actions (Hub -> Locket) --------------------------------------
CMD_MUTE      = "mute"
CMD_UNMUTE    = "unmute"

# ----- Audio framing on the raw TCP socket ----------------------------------
# Frame:  [uint32 big-endian length N] [N bytes of PCM16 LE mono samples]
# 20 ms frames at 16 kHz keeps Whisper happy and latency low.
AUDIO_SAMPLE_RATE      = 16000
AUDIO_CHUNK_SAMPLES    = 320
AUDIO_BYTES_PER_SAMPLE = 2
AUDIO_CHUNK_BYTES      = AUDIO_CHUNK_SAMPLES * AUDIO_BYTES_PER_SAMPLE   # 640 B
AUDIO_FRAME_MAX_BYTES  = 65536                                          # sanity cap
