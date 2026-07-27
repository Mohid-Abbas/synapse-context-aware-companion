#pragma once
// ---------------------------------------------------------------------------
// Synapse - shared configuration for BOTH ESP32 nodes (Locket + Bracelet).
//
// Edit the Wi-Fi credentials and HUB_IP before flashing.
// Topic names and ports MUST stay in sync with hub/transport/protocol.py.
// ---------------------------------------------------------------------------

// ----- Wi-Fi --------------------------------------------------------------
#define WIFI_SSID         "Samran's S25 Ultra"
#define WIFI_PASS         "3590B0C0"

// ----- Central hub (laptop) ------------------------------------------------
// Find the laptop's LAN IPv4 with `ipconfig` on Windows.
// Initial fallback only - the live value is learned from the hub's UDP
// beacon at runtime, so the laptop's IP can change session to session
// (phone hotspots randomise their subnet) without re-flashing.
#define HUB_IP            "10.176.214.197"
#define MQTT_PORT         1883
#define AUDIO_TCP_PORT    5005
#define DISCOVERY_UDP_PORT 5006

// ----- MQTT topics ---------------------------------------------------------
#define T_LOCKET_GPS      "synapse/locket/gps"
#define T_LOCKET_MOTION   "synapse/locket/motion"
#define T_LOCKET_STATUS   "synapse/locket/status"
#define T_LOCKET_CMD      "synapse/locket/cmd"

#define T_BRACELET_VITALS "synapse/bracelet/vitals"
#define T_BRACELET_STATUS "synapse/bracelet/status"
#define T_BRACELET_CMD    "synapse/bracelet/cmd"

// Retained payload published as Last-Will-and-Testament. The hub sees this
// the moment an ESP32 vanishes without a clean DISCONNECT.
#define PAYLOAD_OFFLINE   "{\"state\":\"offline\"}"

// ----- Timing budgets (milliseconds) ---------------------------------------
#define WIFI_RETRY_MS     5000
#define MQTT_RETRY_MS     3000
#define HEARTBEAT_MS      15000

// ----- OTA -----------------------------------------------------------------
// Change before any real deployment.
#define OTA_PASSWORD      "synapse_ota_dev"
