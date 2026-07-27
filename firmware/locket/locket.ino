// ============================================================================
// SYNAPSE LOCKET FIRMWARE  -  ESP32 DevKit V1 (chest node)
// ----------------------------------------------------------------------------
//   Hardware pinout (matches the team's actual wiring):
//     INMP441 mic (I2S)   :  WS = 15, SCK = 14, SD = 32, L/R -> GND, VDD = 3V3
//     NEO-6M GPS (UART2)  :  ESP32 RX2 = 16 <- GPS TX, TX2 = 17 -> GPS RX
//     MPU6050 (I2C bus 0) :  SDA = 21, SCL = 22, AD0 -> GND (addr 0x68)
//
//   Required Arduino libraries (install via Library Manager):
//     - PubSubClient            (Nick O'Leary)
//     - TinyGPSPlus             (Mikal Hart)
//     - Adafruit MPU6050        (+ Adafruit Unified Sensor + Adafruit BusIO)
//     - ArduinoJson             (Benoit Blanchon)
//
//   Before compiling: copy synapse_config.h and synapse_net.h from
//   firmware/common/ into this folder (or run tools/sync_firmware_common.ps1).
// ============================================================================
#include <Wire.h>
#include <math.h>
#include <driver/i2s.h>
#include <HardwareSerial.h>
#include <TinyGPSPlus.h>
#include <Adafruit_MPU6050.h>
#include <Adafruit_Sensor.h>
#include <ArduinoJson.h>
#include "synapse_net.h"

// ---- Pin map --------------------------------------------------------------
#define I2S_WS_PIN          15
#define I2S_SCK_PIN         14
#define I2S_SD_PIN          32
#define GPS_RX_PIN          16          // ESP32 RX2  <-  NEO-6M TX
#define GPS_TX_PIN          17          // ESP32 TX2  ->  NEO-6M RX

// ---- Timing budgets -------------------------------------------------------
#define I2S_SAMPLE_RATE     16000
#define I2S_FRAME_SAMPLES   320         // 20 ms per frame
#define VAD_HANGOVER_MS     800         // keep streaming N ms after silence
#define GPS_PUBLISH_MS      1000
#define MOTION_PUBLISH_MS   1000
#define MPU_SAMPLE_MS       20          // 50 Hz IMU sampling
#define STEP_REFRACTORY_MS  280         // min gap between consecutive steps
#define AUDIO_RETRY_MS      2000

// ---- Empirical tuning -----------------------------------------------------
// VAD threshold is the RMS of a 16-bit PCM frame above which we consider
// speech to be active. Calibrate by watching Serial output in a quiet room.
#define VAD_RMS_THRESHOLD   600.0f
// Acceleration amplitude (m/s^2 above gravity-zeroed baseline) for a step.
#define STEP_AMP_THRESHOLD  1.2f

// ---- Globals --------------------------------------------------------------
SynapseNet       net("synapse-locket", T_LOCKET_STATUS, T_LOCKET_CMD);
TinyGPSPlus      gps;
HardwareSerial   GPSSerial(2);
Adafruit_MPU6050 mpu;
WiFiClient       audioClient;
bool             mpuOk = false;

volatile bool          muted            = false;
volatile unsigned long voiceHangUntil   = 0;
unsigned long          lastAudioRetry   = 0;
unsigned long          lastGpsPub       = 0;
unsigned long          lastMotionPub    = 0;
unsigned long          lastMpuSample    = 0;

// Step-counter state
float    magPrev1   = 0.0f;
float    magPrev2   = 0.0f;
float    avgMagDc   = 9.81f;            // slow-tracking gravity estimate
unsigned long lastStepMs = 0;
unsigned long stepCount  = 0;

// ============================================================================
// MQTT command handler  (called from Arduino loop core)
// ============================================================================
void onMqttCmd(char* topic, byte* payload, unsigned int len) {
  StaticJsonDocument<256> doc;
  if (deserializeJson(doc, payload, len)) return;
  const char* action = doc["action"] | "";
  if      (!strcmp(action, "mute"))   muted = true;
  else if (!strcmp(action, "unmute")) muted = false;
}

// ============================================================================
// I2S init for INMP441
// ----------------------------------------------------------------------------
// INMP441 outputs 24 bits of audio MSB-aligned in a 32-bit I2S slot. We read
// as int32_t and shift right by 14 to land in the int16 range. The exact
// shift is empirical (gain) -- 14 is a sane starting point.
// ============================================================================
void i2sInit() {
  i2s_config_t cfg = {
    .mode                 = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX),
    .sample_rate          = I2S_SAMPLE_RATE,
    .bits_per_sample      = I2S_BITS_PER_SAMPLE_32BIT,
    .channel_format       = I2S_CHANNEL_FMT_ONLY_LEFT,
    .communication_format = I2S_COMM_FORMAT_STAND_I2S,
    .intr_alloc_flags     = ESP_INTR_FLAG_LEVEL1,
    .dma_buf_count        = 8,
    .dma_buf_len          = I2S_FRAME_SAMPLES,
    .use_apll             = false,
    .tx_desc_auto_clear   = false,
    .fixed_mclk           = 0
  };
  i2s_pin_config_t pins = {
    .bck_io_num   = I2S_SCK_PIN,
    .ws_io_num    = I2S_WS_PIN,
    .data_out_num = I2S_PIN_NO_CHANGE,
    .data_in_num  = I2S_SD_PIN
  };
  i2s_driver_install(I2S_NUM_0, &cfg, 0, NULL);
  i2s_set_pin(I2S_NUM_0, &pins);
  i2s_zero_dma_buffer(I2S_NUM_0);
}

// ============================================================================
// Audio TCP client lifecycle (called from audio task only)
// ============================================================================
static bool ensureAudioSocket() {
  if (audioClient.connected()) return true;
  unsigned long now = millis();
  if (now - lastAudioRetry < AUDIO_RETRY_MS) return false;
  lastAudioRetry = now;
  audioClient.stop();
  if (!net.online()) return false;
  // Use the dynamically-discovered hub IP, not the compile-time fallback.
  if (audioClient.connect(net.hubIp(), AUDIO_TCP_PORT, 1000)) {
    audioClient.setNoDelay(true);
    return true;
  }
  return false;
}

static float rms16(const int16_t* s, size_t n) {
  if (n == 0) return 0.0f;
  uint64_t acc = 0;
  for (size_t i = 0; i < n; i++) acc += (int32_t)s[i] * (int32_t)s[i];
  return sqrtf((float)(acc / n));
}

// ============================================================================
// Audio capture task (pinned to core 0, away from Wi-Fi + Arduino loop)
// ============================================================================
void audioTask(void* /*arg*/) {
  static int32_t buf32[I2S_FRAME_SAMPLES];
  static int16_t pcm  [I2S_FRAME_SAMPLES];
  uint8_t hdr[4];

  for (;;) {
    size_t bytesRead = 0;
    esp_err_t r = i2s_read(I2S_NUM_0, buf32, sizeof(buf32), &bytesRead, portMAX_DELAY);
    if (r != ESP_OK || bytesRead == 0) { vTaskDelay(1); continue; }
    const size_t n = bytesRead / sizeof(int32_t);

    // 24-bit MSB-aligned int32 -> int16 PCM (drop low LSBs, keep gain).
    for (size_t i = 0; i < n; i++) {
      pcm[i] = (int16_t)(buf32[i] >> 14);
    }

    // Energy-based VAD with hangover.
    const float rms = rms16(pcm, n);
    if (rms > VAD_RMS_THRESHOLD) voiceHangUntil = millis() + VAD_HANGOVER_MS;

    const bool streamNow = !muted && (millis() < voiceHangUntil) && net.online();
    if (!streamNow) continue;
    if (!ensureAudioSocket()) continue;

    const uint32_t payloadLen = (uint32_t)(n * sizeof(int16_t));
    hdr[0] = (payloadLen >> 24) & 0xFF;
    hdr[1] = (payloadLen >> 16) & 0xFF;
    hdr[2] = (payloadLen >>  8) & 0xFF;
    hdr[3] = (payloadLen      ) & 0xFF;

    if (audioClient.write(hdr, 4) != 4) { audioClient.stop(); continue; }
    if (audioClient.write((const uint8_t*)pcm, payloadLen) != payloadLen) {
      audioClient.stop();
    }
  }
}

// ============================================================================
// Step counter (chest-mounted; orientation-agnostic magnitude detector)
// ----------------------------------------------------------------------------
// 1. Compute |a| = sqrt(ax^2 + ay^2 + az^2)
// 2. Subtract a slowly-tracked DC estimate (gravity, regardless of tilt)
// 3. Local-max peak detection on the AC component with refractory + threshold
// ============================================================================
void updateStepCount(float ax, float ay, float az) {
  const float mag    = sqrtf(ax*ax + ay*ay + az*az);
  avgMagDc           = 0.98f * avgMagDc + 0.02f * mag;     // slow LPF
  const float ac     = mag - avgMagDc;
  const unsigned long now = millis();

  // Peak at sample (n-1)? Check magPrev1 against magPrev2 and the current ac.
  if (magPrev1 > STEP_AMP_THRESHOLD &&
      magPrev1 > magPrev2          &&
      magPrev1 > ac                &&
      (now - lastStepMs) > STEP_REFRACTORY_MS) {
    stepCount++;
    lastStepMs = now;
  }
  magPrev2 = magPrev1;
  magPrev1 = ac;
}

// ============================================================================
// Publishers
// ============================================================================
void publishGps() {
  if (!gps.location.isValid()) {
    char buf[180];
    snprintf(buf, sizeof(buf),
      "{\"fix\":false,\"chars\":%lu,\"ok\":%lu,\"bad\":%lu,\"sats\":%d}",
      gps.charsProcessed(),
      gps.passedChecksum(),
      gps.failedChecksum(),
      gps.satellites.isValid() ? (int)gps.satellites.value() : 0);
    net.publish(T_LOCKET_GPS, buf, false);
    return;
  }
  char buf[220];
  snprintf(buf, sizeof(buf),
    "{\"fix\":true,\"lat\":%.6f,\"lon\":%.6f,\"hdop\":%.1f,\"sats\":%u,\"alt\":%.1f,\"ts\":%lu}",
    gps.location.lat(),
    gps.location.lng(),
    gps.hdop.isValid()      ? gps.hdop.hdop()         : 99.9,
    gps.satellites.isValid()? gps.satellites.value()  : 0u,
    gps.altitude.isValid()  ? gps.altitude.meters()   : 0.0,
    (unsigned long)(millis() / 1000UL));
  net.publish(T_LOCKET_GPS, buf, false);
}

void publishMotion() {
  char buf[96];
  snprintf(buf, sizeof(buf),
    "{\"steps\":%lu,\"ts\":%lu}",
    stepCount,
    (unsigned long)(millis() / 1000UL));
  net.publish(T_LOCKET_MOTION, buf, false);
}

// ============================================================================
// Setup + loop
// ============================================================================
void setup() {
  Serial.begin(115200);
  delay(100);
  Serial.println("\n=== Synapse Locket boot ===");

  // I2C for MPU6050.
  Wire.begin(21, 22);
  Wire.setClock(400000);
  mpuOk = mpu.begin();
  if (mpuOk) {
    mpu.setAccelerometerRange(MPU6050_RANGE_4_G);
    mpu.setGyroRange(MPU6050_RANGE_500_DEG);
    mpu.setFilterBandwidth(MPU6050_BAND_21_HZ);
    Serial.println("MPU6050 OK");
  } else {
    Serial.println("MPU6050 NOT found - motion disabled");
  }

  // NEO-6M on UART2 @ 9600 baud (factory default).
  GPSSerial.begin(9600, SERIAL_8N1, GPS_RX_PIN, GPS_TX_PIN);
  Serial.println("GPS UART up");

  // INMP441 I2S.
  i2sInit();
  Serial.println("I2S mic up");

  // Wi-Fi + MQTT + OTA.
  net.begin(onMqttCmd);
  Serial.println("Networking starting (background)");

  // Audio task on core 0. Wi-Fi runs on core 0 too but yields cooperatively;
  // we give the audio task higher-than-loop priority so I2S DMA never under-runs.
  xTaskCreatePinnedToCore(audioTask, "audio", 8192, NULL, 5, NULL, 0);

  Serial.println("Synapse Locket online");
}

void loop() {
  net.loop();

  // Drain GPS NMEA chars every iteration -- the UART FIFO is only 128 bytes.
  while (GPSSerial.available()) gps.encode(GPSSerial.read());

  const unsigned long now = millis();

  // Periodic GPS diagnostic on Serial so we can tell WHY there's no fix.
  static unsigned long lastGpsDiag = 0;
  if (now - lastGpsDiag >= 5000) {
    lastGpsDiag = now;
    Serial.printf("[gps] chars=%lu ok=%lu bad=%lu sentencesWithFix=%lu "
                  "loc_valid=%d sats=%d\n",
                  gps.charsProcessed(),
                  gps.passedChecksum(),
                  gps.failedChecksum(),
                  gps.sentencesWithFix(),
                  gps.location.isValid() ? 1 : 0,
                  gps.satellites.isValid() ? (int)gps.satellites.value() : -1);
  }

  if (mpuOk && (now - lastMpuSample >= MPU_SAMPLE_MS)) {
    lastMpuSample = now;
    sensors_event_t a, g, t;
    mpu.getEvent(&a, &g, &t);
    updateStepCount(a.acceleration.x, a.acceleration.y, a.acceleration.z);
  }

  if (now - lastGpsPub >= GPS_PUBLISH_MS) {
    lastGpsPub = now;
    publishGps();
  }

  if (now - lastMotionPub >= MOTION_PUBLISH_MS) {
    lastMotionPub = now;
    publishMotion();
  }
}
