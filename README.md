# Synapse

A distributed Body Area Network: a chest **Locket** + wrist **Bracelet** + laptop **Hub**
that listens, schedules, navigates, and gently nudges you so you can stay off the screen.

## Repository layout

```
synapse/
├── firmware/
│   ├── common/                # Shared C++ headers (config + Wi-Fi/MQTT/OTA)
│   │   ├── synapse_config.h
│   │   └── synapse_net.h
│   ├── locket/                # ESP32 DevKit on chest: INMP441 + NEO-6M + MPU6050
│   └── bracelet/              # ESP32 DevKit on wrist: OLED + MAX30102 + motor
├── hub/                       # Python central daemon (asyncio)
│   ├── transport/             # MQTT bus + raw TCP audio server
│   └── requirements.txt
└── infra/
    └── mosquitto.conf         # local MQTT broker config
```

## Hardware split (locked in)

| Node       | Components                                                           |
| ---------- | -------------------------------------------------------------------- |
| Locket     | ESP32 DevKit V1, INMP441 mic (I2S), NEO-6M GPS (UART), MPU6050 (I2C) |
| Bracelet   | ESP32 DevKit V1, SH1106 1.3" OLED (I2C), MAX30102 (I2C), vibration motor on GPIO 13 |
| Hub        | Laptop with RTX 4070 8 GB, running Mosquitto + Python hub            |

## Transport

| Traffic              | Protocol               | Why                                        |
| -------------------- | ---------------------- | ------------------------------------------ |
| Audio (Locket -> Hub)| Raw TCP, port 5005     | High throughput, ordered, no broker tax    |
| Telemetry + commands | MQTT (Mosquitto:1883)  | Pub/sub, QoS 1, retained status, easy debug|

## Bring-up

See **[BRINGUP.md](BRINGUP.md)** for the full step-by-step bring-up guide
(prerequisites, flashing, broker, smoke tests, AI activation, OTA, troubleshooting).

## Status

- [x] Part 1: Communication protocol + boilerplate
- [x] Part 2: Locket firmware (audio streaming + GPS + step counting)
- [x] Part 3: Bracelet firmware (vitals + OLED state machine + haptics)
- [x] Part 4: Hub Python (asyncio loop + scheduler + AI pipeline + A*)
