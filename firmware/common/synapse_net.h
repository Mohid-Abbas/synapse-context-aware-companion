#pragma once
// ---------------------------------------------------------------------------
// SynapseNet - non-blocking Wi-Fi + MQTT + OTA bootstrap for ESP32 nodes.
//
// Both the Locket and the Bracelet instantiate one SynapseNet object,
// call begin() in setup(), and call loop() every iteration. No delay() is
// ever used; every wait is gated by millis() so audio I2S DMA / I2C
// polling / GPS UART never stall.
//
// Required Arduino libraries:
//   - PubSubClient (Nick O'Leary) >= 2.8
//   - ArduinoOTA   (bundled with ESP32 core)
// ---------------------------------------------------------------------------
#include <WiFi.h>
#include <WiFiUdp.h>
#include <PubSubClient.h>
#include <ArduinoOTA.h>
#include "synapse_config.h"

typedef void (*SynapseMqttCallback)(char* topic, byte* payload, unsigned int len);

class SynapseNet {
public:
  SynapseNet(const char* nodeName,
             const char* statusTopic,
             const char* cmdTopic)
    : _nodeName(nodeName),
      _statusTopic(statusTopic),
      _cmdTopic(cmdTopic),
      _mqtt(_wifi),
      _hubIp(HUB_IP) {}

  void begin(SynapseMqttCallback onCmd) {
    WiFi.mode(WIFI_STA);
    WiFi.setHostname(_nodeName);
    WiFi.setSleep(false);                    // streaming + low-latency commands
    WiFi.begin(WIFI_SSID, WIFI_PASS);

    _mqtt.setServer(_hubIp.c_str(), MQTT_PORT);
    _mqtt.setBufferSize(1024);               // default 256 is too small for JSON
    _mqtt.setKeepAlive(30);
    _mqtt.setSocketTimeout(5);
    _mqtt.setCallback(onCmd);

    setupOTA();
  }

  // Drive networking forward. Cheap; call every loop().
  void loop() {
    const unsigned long now = millis();

    if (WiFi.status() != WL_CONNECTED) {
      if (now - _lastWifi > WIFI_RETRY_MS) {
        _lastWifi = now;
        WiFi.reconnect();
      }
      _discoveryStarted = false;             // restart listener after rejoin
      return;                                // nothing else works without Wi-Fi
    }

    if (!_discoveryStarted) {
      _disco.begin(DISCOVERY_UDP_PORT);
      _discoveryStarted = true;
    }
    pollDiscovery();

    ArduinoOTA.handle();

    if (!_mqtt.connected()) {
      if (now - _lastMqtt > MQTT_RETRY_MS) {
        _lastMqtt = now;
        connectMqtt();
      }
      return;
    }

    _mqtt.loop();

    if (now - _lastBeat > HEARTBEAT_MS) {
      _lastBeat = now;
      publishHeartbeat();
    }
  }

  // Current hub IP - starts at HUB_IP (compile-time fallback), then updated
  // to whatever the hub's UDP beacon advertises. Read this from the audio
  // task whenever you (re)open the audio TCP socket.
  const char* hubIp() { return _hubIp.c_str(); }

  bool publish(const char* topic, const char* payload, bool retained = false) {
    return _mqtt.connected() && _mqtt.publish(topic, payload, retained);
  }

  bool online() {
    return WiFi.status() == WL_CONNECTED && _mqtt.connected();
  }

  IPAddress localIP() { return WiFi.localIP(); }

private:
  void connectMqtt() {
    Serial.printf("[mqtt] connecting to %s:%d as '%s' ...\n",
                  _hubIp.c_str(), MQTT_PORT, _nodeName);
    const bool ok = _mqtt.connect(
      _nodeName,
      nullptr, nullptr,                      // anonymous (dev broker)
      _statusTopic, 1, true, PAYLOAD_OFFLINE // LWT: retained "offline"
    );
    if (!ok) {
      Serial.printf("[mqtt] connect FAILED, state=%d\n", _mqtt.state());
      return;
    }
    Serial.println("[mqtt] connected");
    publishHeartbeat();                      // overwrites the retained "offline"
    bool subOk = _mqtt.subscribe(_cmdTopic, 1);
    Serial.printf("[mqtt] subscribe('%s', qos=1) -> %s\n",
                  _cmdTopic, subOk ? "OK" : "FAILED");
  }

  void publishHeartbeat() {
    char buf[96];
    snprintf(buf, sizeof(buf),
             "{\"state\":\"online\",\"uptime_s\":%lu,\"rssi\":%d,\"heap\":%u}",
             millis() / 1000UL, WiFi.RSSI(), (unsigned) ESP.getFreeHeap());
    _mqtt.publish(_statusTopic, buf, true);
  }

  void setupOTA() {
    ArduinoOTA.setHostname(_nodeName);
    ArduinoOTA.setPassword(OTA_PASSWORD);
    ArduinoOTA.begin();
  }

  // Listen for "SYNAPSE_HUB:<ip>:<audio_port>" beacons. When the IP changes,
  // re-aim MQTT and force a reconnect so the new hub address takes effect.
  void pollDiscovery() {
    int n = _disco.parsePacket();
    if (n <= 0) return;
    char buf[80] = {0};
    int got = _disco.read(buf, sizeof(buf) - 1);
    if (got <= 0) return;
    buf[got] = '\0';
    if (strncmp(buf, "SYNAPSE_HUB:", 12) != 0) return;
    char* ipStart = buf + 12;
    char* sep     = strchr(ipStart, ':');
    if (sep) *sep = '\0';                    // trim ":<port>" tail
    String newIp(ipStart);
    newIp.trim();
    if (newIp.length() == 0) return;
    if (newIp == _hubIp) return;             // same IP, nothing to do
    Serial.printf("[discovery] hub IP %s -> %s\n",
                  _hubIp.c_str(), newIp.c_str());
    _hubIp = newIp;
    _mqtt.setServer(_hubIp.c_str(), MQTT_PORT);
    _mqtt.disconnect();                      // forces a fresh connect next loop
  }

  const char* _nodeName;
  const char* _statusTopic;
  const char* _cmdTopic;
  WiFiClient   _wifi;
  PubSubClient _mqtt;
  WiFiUDP      _disco;
  String       _hubIp;
  bool         _discoveryStarted = false;
  unsigned long _lastWifi = 0;
  unsigned long _lastMqtt = 0;
  unsigned long _lastBeat = 0;
};
