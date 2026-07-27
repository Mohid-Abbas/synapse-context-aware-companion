// ============================================================================
// SYNAPSE BRACELET FIRMWARE  -  ESP32 DevKit V1 (wrist node)
// ----------------------------------------------------------------------------
//   Hardware pinout (matches the team's actual wiring):
//     SH1106 OLED 1.3"  (I2C, 0x3C) :  SDA = 21, SCL = 22, VCC = 3V3
//     MAX30102 vitals   (I2C, 0x57) :  SDA = 21, SCL = 22, VCC = 3V3
//     Vibration motor (low-side switched) :
//         GPIO 13 -> 1 kOhm -> 2N2222 BASE
//         Motor (+) -> 3V3 rail
//         Motor (-) -> 2N2222 COLLECTOR
//         2N2222 EMITTER -> GND
//         Flyback diode reversed across the motor (cathode to +)
//
//   Power notes (J5019 boost converter is brownout-prone):
//     - Motor (+) sits on the 3V3 rail, which limits current draw and
//       therefore softens transient dips compared to a VIN-driven motor.
//     - Recommended: 470 uF electrolytic + 100 nF ceramic from VIN to GND
//       very close to the ESP32 - smooths the J5019's output ripple.
//     - I2C breakouts often each ship their own 4.7 kOhm pull-ups; keep
//       only ONE pair on the bus (desolder the duplicates on MAX30102/OLED).
//     - This firmware software-disables the brownout detector -- the
//       hardware flyback diode is the load-bearing safety net there.
//
//   Required Arduino libraries (Library Manager):
//     - PubSubClient                 (Nick O'Leary)
//     - Adafruit SH110X              (+ Adafruit GFX + Adafruit BusIO)
//     - SparkFun MAX3010x Pulse...   (search: "SparkFun MAX3010x")
//     - ArduinoJson                  (Benoit Blanchon)
//
//   Before compiling: copy synapse_config.h and synapse_net.h from
//   firmware/common/ into this folder (or run tools/sync_firmware_common.ps1).
// ============================================================================
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SH110X.h>
#include <MAX30105.h>
#include <heartRate.h>
#include <ArduinoJson.h>
#include "soc/soc.h"
#include "soc/rtc_cntl_reg.h"
#include "synapse_net.h"

// ---- Pin map --------------------------------------------------------------
#define I2C_SDA           21
#define I2C_SCL           22
#define VIB_PIN           13
#define VIB_PWM_FREQ      5000     // 5 kHz - above audible
#define VIB_PWM_RES_BITS  8
#define VIB_DUTY_MAX      220      // not full 255 to soften current spike

// ---- OLED -----------------------------------------------------------------
#define OLED_W            128
#define OLED_H            64
#define OLED_ADDR         0x3C
Adafruit_SH1106G display(OLED_W, OLED_H, &Wire, -1);

// ---- MAX30102 -------------------------------------------------------------
MAX30105 maxSensor;
bool     maxOk           = false;   // set true only after a full init succeeds
#define HR_BUF_SIZE       4
#define IR_FINGER_THRESH  50000UL  // below this -> no finger present

// ---- Timing budgets -------------------------------------------------------
#define VITALS_PUBLISH_MS 2000
#define UI_REDRAW_MS      200      // 5 Hz refresh
#define TEMP_SAMPLE_MS    5000     // MAX30102 die temp is slow; read sparingly
#define PAGE_FALLBACK_MS  8000     // return to Vitals after this many ms idle

// ---- Networking -----------------------------------------------------------
SynapseNet net("synapse-bracelet", T_BRACELET_STATUS, T_BRACELET_CMD);

// ============================================================================
// Heart-rate state (SparkFun algorithm)
// ============================================================================
byte  hrBuf[HR_BUF_SIZE] = {0};
byte  hrBufPos           = 0;
long  lastBeatMs         = 0;
float beatsPerMinute     = 0.0f;
int   hrAverage          = 0;
long  lastIr             = 0;
bool  fingerPresent      = false;
float dieTempC           = 0.0f;
unsigned long lastTempMs = 0;

// ============================================================================
// Vibration state machine (non-blocking, soft-start, soft-stop)
// ============================================================================
enum VibPhase { V_IDLE, V_RAMP_UP, V_ON, V_RAMP_DOWN, V_GAP };
struct VibPattern {
  uint8_t  pulseCount;
  uint16_t onMs;
  uint16_t gapMs;
};
VibPattern    currentPattern  = {0, 0, 0};
uint8_t       pulsesRemaining = 0;
VibPhase      vibPhase        = V_IDLE;
unsigned long vibPhaseStart   = 0;
const uint8_t RAMP_MS         = 40;

void triggerVibration(const char* pattern, int durationMs) {
  if (!strcmp(pattern, "double"))
    currentPattern = {2, (uint16_t)max(150, durationMs), 200};
  else if (!strcmp(pattern, "triple"))
    currentPattern = {3, (uint16_t)max(150, durationMs), 200};
  else if (!strcmp(pattern, "long"))
    currentPattern = {1, 800, 0};
  else
    currentPattern = {1, (uint16_t)max(150, durationMs), 0};

  pulsesRemaining = currentPattern.pulseCount;
  vibPhase        = V_RAMP_UP;
  vibPhaseStart   = millis();
}

void updateVibration() {
  if (vibPhase == V_IDLE) return;
  const unsigned long elapsed = millis() - vibPhaseStart;
  switch (vibPhase) {
    case V_RAMP_UP:
      if (elapsed >= RAMP_MS) {
        ledcWrite(VIB_PIN, VIB_DUTY_MAX);
        vibPhase = V_ON;  vibPhaseStart = millis();
      } else {
        ledcWrite(VIB_PIN, (uint8_t)((VIB_DUTY_MAX * elapsed) / RAMP_MS));
      }
      break;
    case V_ON:
      if (elapsed >= currentPattern.onMs) {
        vibPhase = V_RAMP_DOWN;  vibPhaseStart = millis();
      }
      break;
    case V_RAMP_DOWN:
      if (elapsed >= RAMP_MS) {
        ledcWrite(VIB_PIN, 0);
        pulsesRemaining--;
        if (pulsesRemaining > 0 && currentPattern.gapMs > 0) {
          vibPhase = V_GAP;  vibPhaseStart = millis();
        } else {
          vibPhase = V_IDLE;
        }
      } else {
        uint8_t duty = (uint8_t)(VIB_DUTY_MAX - ((VIB_DUTY_MAX * elapsed) / RAMP_MS));
        ledcWrite(VIB_PIN, duty);
      }
      break;
    case V_GAP:
      if (elapsed >= currentPattern.gapMs) {
        vibPhase = V_RAMP_UP;  vibPhaseStart = millis();
      }
      break;
    default: break;
  }
}

// ============================================================================
// UI state: pages + content buffers
// ============================================================================
enum Page { PAGE_VITALS, PAGE_TASKS, PAGE_NAV };
Page         currentPage   = PAGE_VITALS;
bool         uiDirty       = true;
unsigned long lastUiRedraw = 0;
unsigned long lastCmdMs    = 0;

// Task ring buffer (most recent 3 tasks shown)
#define TASK_BUF_SIZE 3
#define TASK_TEXT_LEN 36
#define TASK_TIME_LEN 12          // "Mo 11:30PM" + null = 11 chars
struct TaskItem {
  char text[TASK_TEXT_LEN];
  char time_str[TASK_TIME_LEN];   // pre-formatted by the hub, e.g. "5PM", "T 9AM"
  int  priority;
};
TaskItem tasks[TASK_BUF_SIZE];
int      taskCount = 0;

// Nav state (single instruction at a time)
struct NavState {
  char  arrow[8];
  int   distance_m;
  char  instruction[40];
  bool  valid;
};
NavState nav = {"up", 0, "", false};

// Optional: latest steps pushed by hub (MPU lives on the Locket)
long remoteSteps = -1;

void addTask(const char* text, const char* time_str, int priority) {
  // Shift older tasks down to make room at slot 0 (newest first).
  for (int i = TASK_BUF_SIZE - 1; i > 0; i--) tasks[i] = tasks[i - 1];
  strncpy(tasks[0].text, text, TASK_TEXT_LEN - 1);
  tasks[0].text[TASK_TEXT_LEN - 1] = '\0';
  if (time_str && *time_str) {
    strncpy(tasks[0].time_str, time_str, TASK_TIME_LEN - 1);
    tasks[0].time_str[TASK_TIME_LEN - 1] = '\0';
  } else {
    tasks[0].time_str[0] = '\0';
  }
  tasks[0].priority = priority;
  if (taskCount < TASK_BUF_SIZE) taskCount++;
}

// ============================================================================
// MQTT command handler
// ============================================================================
void onMqttCmd(char* topic, byte* payload, unsigned int len) {
  StaticJsonDocument<512> doc;
  DeserializationError err = deserializeJson(doc, payload, len);
  if (err) {
    Serial.printf("[mqtt-rx] JSON parse error: %s\n", err.c_str());
    return;
  }
  const char* action = doc["action"] | "";
  lastCmdMs = millis();
  uiDirty   = true;

  if (!strcmp(action, "vibrate")) {
    const char* pattern  = doc["pattern"]     | "single";
    const int   duration = doc["duration_ms"] | 300;
    triggerVibration(pattern, duration);
  }
  else if (!strcmp(action, "show_task")) {
    const char* text     = doc["text"]     | "(no task)";
    const int   priority = doc["priority"] | 1;
    const char* time_str = doc["time_str"] | "";
    addTask(text, time_str, priority);
    currentPage = PAGE_TASKS;
  }
  else if (!strcmp(action, "show_nav")) {
    const char* arrow = doc["arrow"]       | "up";
    nav.distance_m    = doc["distance_m"]  | 0;
    const char* instr = doc["instruction"] | "";
    strncpy(nav.arrow, arrow, sizeof(nav.arrow) - 1);
    nav.arrow[sizeof(nav.arrow) - 1] = '\0';
    strncpy(nav.instruction, instr, sizeof(nav.instruction) - 1);
    nav.instruction[sizeof(nav.instruction) - 1] = '\0';
    nav.valid   = true;
    currentPage = PAGE_NAV;
  }
  else if (!strcmp(action, "set_page")) {
    const char* page = doc["page"] | "vitals";
    if      (!strcmp(page, "vitals")) currentPage = PAGE_VITALS;
    else if (!strcmp(page, "tasks"))  currentPage = PAGE_TASKS;
    else if (!strcmp(page, "nav"))    currentPage = PAGE_NAV;
  }
  else if (!strcmp(action, "set_vitals")) {
    if (doc.containsKey("steps")) remoteSteps = doc["steps"].as<long>();
  }
  else if (!strcmp(action, "clear")) {
    taskCount   = 0;
    nav.valid   = false;
    currentPage = PAGE_VITALS;
  }
}

// ============================================================================
// MAX30102 sampling
// ============================================================================
void sampleVitals() {
  if (!maxOk) return;

  // Watchdog: if sampleVitals() ever blows past 300ms, the bus has
  // probably hung. 300ms is generous - getIR's safeCheck can wait up to
  // 250ms for new data, plus readTemperature adds another ~10ms when it
  // runs every 5 seconds.
  static int slow_runs = 0;
  const unsigned long sv_start = millis();

  // SparkFun Heart Rate example pattern: ONE getIR() call per invocation.
  // getIR() internally waits up to 250ms for the next fresh sample from
  // the MAX30102 FIFO and then returns it. checkForBeat() is a state
  // machine that needs exactly one new sample per call to detect peaks
  // in the IR time series. Feeding it duplicates (the drain-loop bug we
  // had before) wedges the beat detector and BPM stays at 0.
  long ir = maxSensor.getIR();
  if (ir > 0) {
    lastIr = ir;
    fingerPresent = (uint32_t)ir > IR_FINGER_THRESH;

    if (fingerPresent && checkForBeat(ir)) {
      const long now   = millis();
      const long delta = now - lastBeatMs;
      lastBeatMs       = now;
      if (delta > 250 && delta < 3000) {            // 20..240 BPM sanity
        beatsPerMinute = 60000.0f / (float)delta;
        hrBuf[hrBufPos++] = (byte)beatsPerMinute;
        hrBufPos %= HR_BUF_SIZE;
        int sum = 0;
        for (int i = 0; i < HR_BUF_SIZE; i++) sum += hrBuf[i];
        hrAverage = sum / HR_BUF_SIZE;
        uiDirty = true;
      }
    }
  }

  if (!fingerPresent) hrAverage = 0;

  if (millis() - lastTempMs > TEMP_SAMPLE_MS) {
    lastTempMs = millis();
    dieTempC   = maxSensor.readTemperature();
    uiDirty    = true;
  }

  // Watchdog.
  unsigned long sv_elapsed = millis() - sv_start;
  if (sv_elapsed > 300) {
    slow_runs++;
    Serial.printf("[sv] SLOW: %lums (run %d/3)\n", sv_elapsed, slow_runs);
    if (slow_runs >= 3) {
      Serial.println("[sv] disabling MAX30102 (3 consecutive slow runs)");
      maxOk = false;
    }
  } else {
    slow_runs = 0;
  }
}

void publishVitals() {
  char buf[200];
  snprintf(buf, sizeof(buf),
    "{\"hr\":%d,\"hr_inst\":%.0f,\"ir\":%ld,\"finger\":%s,"
    "\"temp_die\":%.1f,\"ts\":%lu}",
    hrAverage, beatsPerMinute, lastIr,
    fingerPresent ? "true" : "false",
    dieTempC,
    (unsigned long)(millis() / 1000UL));
  net.publish(T_BRACELET_VITALS, buf, false);
}

// ============================================================================
// OLED rendering
// ============================================================================
void drawStatusBar() {
  display.setTextSize(1);
  display.setTextColor(SH110X_WHITE);
  display.setCursor(0, 0);
  display.print(net.online() ? "S:OK" : "S:..");
  display.setCursor(40, 0);
  display.print("W:");
  display.print(WiFi.RSSI());
  display.setCursor(96, 0);
  display.print(millis() / 1000UL);
  display.drawFastHLine(0, 9, OLED_W, SH110X_WHITE);
}

void drawVitalsPage() {
  // Big BPM number, then label + temp + steps row.
  display.setTextColor(SH110X_WHITE);

  display.setTextSize(3);
  display.setCursor(2, 16);
  if (fingerPresent && hrAverage > 0) display.print(hrAverage);
  else                                display.print("--");

  display.setTextSize(1);
  display.setCursor(74, 22);
  display.print("BPM");
  display.setCursor(74, 34);
  display.print(fingerPresent ? "Finger OK" : "No finger");

  display.setCursor(2, 50);
  display.print("Temp ");
  display.print(dieTempC, 1);
  display.print("C");

  if (remoteSteps >= 0) {
    display.setCursor(74, 50);
    display.print("Steps ");
    display.print(remoteSteps);
  }
}

void drawArrow(int cx, int cy, const char* dir, int size) {
  // Simple triangle arrow centered at (cx, cy).
  const int s = size;
  if (!strcmp(dir, "up")) {
    display.fillTriangle(cx, cy - s,  cx - s, cy + s,  cx + s, cy + s, SH110X_WHITE);
  } else if (!strcmp(dir, "left")) {
    display.fillTriangle(cx - s, cy,  cx + s, cy - s,  cx + s, cy + s, SH110X_WHITE);
  } else if (!strcmp(dir, "right")) {
    display.fillTriangle(cx + s, cy,  cx - s, cy - s,  cx - s, cy + s, SH110X_WHITE);
  } else if (!strcmp(dir, "uturn")) {
    display.drawCircle(cx, cy, s - 2, SH110X_WHITE);
    display.fillTriangle(cx - s, cy + s, cx - s + 4, cy + s - 4,
                         cx - s - 4, cy + s - 4, SH110X_WHITE);
  } else {
    display.drawRect(cx - s, cy - s, 2 * s, 2 * s, SH110X_WHITE);
  }
}

void drawNavPage() {
  display.setTextColor(SH110X_WHITE);
  if (!nav.valid) {
    display.setTextSize(1);
    display.setCursor(0, 28);
    display.print("(no route)");
    return;
  }
  drawArrow(28, 36, nav.arrow, 16);
  display.setTextSize(2);
  display.setCursor(58, 18);
  display.print(nav.distance_m);
  display.setTextSize(1);
  display.setCursor(58, 36);
  display.print("m");
  display.setCursor(0, 56);
  display.print(nav.instruction);
}

void drawTasksPage() {
  display.setTextColor(SH110X_WHITE);
  display.setTextSize(1);
  if (taskCount == 0) {
    display.setCursor(0, 28);
    display.print("(no tasks queued)");
    return;
  }
  for (int i = 0; i < taskCount; i++) {
    const int y = 12 + i * 14;

    // Right-aligned scheduled time (if set). Each size-1 char = 6 px.
    const int time_len     = (int)strlen(tasks[i].time_str);
    const int time_start_x = (time_len > 0) ? (OLED_W - time_len * 6) : OLED_W;
    if (time_len > 0) {
      display.setCursor(time_start_x, y);
      display.print(tasks[i].time_str);
    }

    // Left-side caret prefix.
    display.setCursor(0, y);
    display.print(i == 0 ? "> " : "  ");

    // Task text, truncated to fit between the prefix and the time column.
    // Leave a 1-char gap (6 px) so text doesn't crash into the time.
    const int text_x        = 12;
    const int text_right_x  = (time_len > 0) ? (time_start_x - 6) : OLED_W;
    int max_text_chars      = (text_right_x - text_x) / 6;
    if (max_text_chars < 0) max_text_chars = 0;

    const int tlen = (int)strlen(tasks[i].text);
    display.setCursor(text_x, y);
    if (tlen <= max_text_chars) {
      display.print(tasks[i].text);
    } else {
      for (int j = 0; j < max_text_chars; j++) display.write(tasks[i].text[j]);
    }
  }
}

void renderUi() {
  display.clearDisplay();
  drawStatusBar();
  switch (currentPage) {
    case PAGE_VITALS: drawVitalsPage(); break;
    case PAGE_TASKS:  drawTasksPage();  break;
    case PAGE_NAV:    drawNavPage();    break;
  }
  display.display();
}

// ============================================================================
// Boot animation - a chubby robot waves "Hi!" while "SYNAPSE" types itself in.
// ----------------------------------------------------------------------------
// All-procedural via Adafruit_GFX primitives (no PROGMEM bitmaps). Total run
// ~3.2 s. Called from setup() right after display.begin() succeeds; safe to
// use blocking delay() here because Wi-Fi/MQTT/sensors aren't running yet.
// ============================================================================
static void drawBootFrame(int f) {
  display.clearDisplay();
  const int cx = 64;

  // ---- Antenna ----
  display.fillCircle(cx, 4, 2, SH110X_WHITE);
  display.drawLine(cx, 7, cx, 10, SH110X_WHITE);

  // ---- Head ----
  display.drawRoundRect(cx - 16, 11, 32, 18, 4, SH110X_WHITE);

  // Eyes - occasional blink (2 frames out of every 22)
  bool blink = (f % 22) >= 20;
  if (blink) {
    display.drawLine(cx - 9, 18, cx - 5, 18, SH110X_WHITE);
    display.drawLine(cx + 5, 18, cx + 9, 18, SH110X_WHITE);
  } else {
    display.fillCircle(cx - 7, 18, 2, SH110X_WHITE);
    display.fillCircle(cx + 7, 18, 2, SH110X_WHITE);
  }

  // Smile (line + two corner pixels = slight curve)
  display.drawLine(cx - 4, 23, cx + 4, 23, SH110X_WHITE);
  display.drawPixel(cx - 5, 22, SH110X_WHITE);
  display.drawPixel(cx + 5, 22, SH110X_WHITE);

  // ---- Body (solid fill, with cutout chest panel) ----
  display.fillRoundRect(cx - 14, 30, 28, 16, 4, SH110X_WHITE);
  display.fillRoundRect(cx - 9,  34, 18,  8, 2, SH110X_BLACK);

  // Three status LEDs - cycle one-by-one to suggest "thinking"
  const int led = (f / 3) % 3;
  display.drawCircle(cx - 5, 38, 1, SH110X_WHITE);
  display.drawCircle(cx,     38, 1, SH110X_WHITE);
  display.drawCircle(cx + 5, 38, 1, SH110X_WHITE);
  if (led == 0) display.fillCircle(cx - 5, 38, 1, SH110X_WHITE);
  if (led == 1) display.fillCircle(cx,     38, 1, SH110X_WHITE);
  if (led == 2) display.fillCircle(cx + 5, 38, 1, SH110X_WHITE);

  // ---- Static left arm (hangs at side) ----
  display.drawLine(cx - 14, 33, cx - 22, 42, SH110X_WHITE);
  display.fillCircle(cx - 22, 42, 2, SH110X_WHITE);

  // ---- Waving right arm (4-phase cycle) ----
  const int sx = cx + 14, sy = 33;          // shoulder
  const int phase = f % 8;
  int hx, hy;                                // hand
  if      (phase < 2) { hx = cx + 26; hy = 14; }   // mid
  else if (phase < 4) { hx = cx + 30; hy = 10; }   // right
  else if (phase < 6) { hx = cx + 22; hy = 10; }   // left
  else                { hx = cx + 30; hy = 10; }   // right
  const int ex = (sx + hx) / 2 + 2;          // elbow, slightly bent out
  const int ey = (sy + hy) / 2;
  display.drawLine(sx, sy, ex, ey, SH110X_WHITE);
  display.drawLine(ex, ey, hx, hy, SH110X_WHITE);
  display.fillCircle(hx, hy, 2, SH110X_WHITE);

  // ---- Legs + feet ----
  display.drawLine(cx - 6, 46, cx - 6, 52, SH110X_WHITE);
  display.drawLine(cx + 6, 46, cx + 6, 52, SH110X_WHITE);
  display.fillRect(cx - 9, 52, 7, 2, SH110X_WHITE);
  display.fillRect(cx + 3, 52, 7, 2, SH110X_WHITE);

  // ---- "Hi!" speech bubble (appears once the wave is mid-cycle) ----
  if (f >= 8 && f <= 26) {
    const int bx = 94, by = 0;
    display.fillRoundRect(bx, by, 30, 14, 3, SH110X_BLACK);
    display.drawRoundRect(bx, by, 30, 14, 3, SH110X_WHITE);
    // V-shaped tail pointing down-left toward the robot's hand
    display.drawLine(bx + 3, by + 13, bx - 4, by + 17, SH110X_WHITE);
    display.drawLine(bx + 8, by + 13, bx - 4, by + 17, SH110X_WHITE);
    display.setTextSize(1);
    display.setTextColor(SH110X_WHITE);
    display.setCursor(bx + 9, by + 4);
    display.print("Hi!");
  }

  // ---- "SYNAPSE" wordmark types itself in (one letter per 2 frames) ----
  display.setTextSize(1);
  display.setTextColor(SH110X_WHITE);
  static const char NAME[] = "SYNAPSE";
  const int nlen  = (int)(sizeof(NAME) - 1);
  const int shown = min(nlen, f / 2);
  const int sx0   = 64 - (nlen * 6) / 2;
  for (int i = 0; i < shown; i++) {
    display.setCursor(sx0 + i * 6, 56);
    display.print(NAME[i]);
  }
  // Blinking cursor while typing
  if (shown < nlen && (f % 4) < 2) {
    display.drawFastVLine(sx0 + shown * 6, 56, 7, SH110X_WHITE);
  }

  display.display();
}

static void playBootAnimation() {
  const int FRAMES   = 32;
  const int FRAME_MS = 90;
  for (int f = 0; f < FRAMES; f++) {
    drawBootFrame(f);
    delay(FRAME_MS);
  }
  delay(400);                                // hold the final frame briefly
}

// ============================================================================
// Setup + loop
// ============================================================================
void setup() {
  // Disable brownout detector - tolerable ONLY with hardware caps + flyback
  // diode in place. Otherwise the boost converter will reset the chip every
  // time the motor pulls a transient.
  WRITE_PERI_REG(RTC_CNTL_BROWN_OUT_REG, 0);

  Serial.begin(115200);
  delay(100);
  Serial.println("\n=== Synapse Bracelet boot ===");

  // I2C shared bus.
  Wire.begin(I2C_SDA, I2C_SCL);
  Wire.setClock(400000);
  // CRITICAL: bound every I2C transaction. Without this, a single hung
  // read (eg. MAX30102 not responding to a FIFO read) blocks the entire
  // Arduino loop forever. 50ms is generous - normal reads take <1ms.
  Wire.setTimeOut(50);

  // OLED.
  if (!display.begin(OLED_ADDR, true)) {
    Serial.println("SH1106 init FAILED");
  } else {
    Serial.println("OLED OK");
    playBootAnimation();
  }

  // MAX30102.  Step-by-step Serial prints so we can see EXACTLY which
  // call is hanging if the bracelet gets stuck during boot. I2C_SPEED_
  // STANDARD (100 kHz) is more forgiving than _FAST (400 kHz) when two
  // devices share the bus with stacked pull-ups.
  Serial.print("MAX30102 begin(0x57, 100kHz)... ");
  Serial.flush();
  if (!maxSensor.begin(Wire, I2C_SPEED_STANDARD)) {
    Serial.println("NOT found - vitals disabled");
  } else {
    Serial.println("OK");

    Serial.print("MAX30102 setup config... ");      Serial.flush();
    maxSensor.setup(0x1F, 4, 2, 100, 411, 4096);    // brightness, avg, mode, rate, pulseWidth, adcRange
    Serial.println("done");

    Serial.print("MAX30102 LED amplitudes... ");    Serial.flush();
    maxSensor.setPulseAmplitudeRed(0x0A);
    maxSensor.setPulseAmplitudeIR(0x1F);
    Serial.println("done");

    Serial.print("MAX30102 enableDIETEMPRDY... ");  Serial.flush();
    maxSensor.enableDIETEMPRDY();
    Serial.println("done");

    maxOk = true;
    Serial.println("MAX30102 ready");
  }

  // Leave I2C at 100 kHz for the rest of runtime. 400 kHz is fine for the
  // OLED alone but turned out to be unreliable on the shared bus with the
  // MAX30102's stacked pull-ups. The OLED redraw at 100 kHz still takes
  // < 30 ms per full frame -- well within budget.

  // Vibration motor PWM (ESP32 Arduino Core 3.x pin-based LEDC API).
  ledcAttach(VIB_PIN, VIB_PWM_FREQ, VIB_PWM_RES_BITS);
  ledcWrite(VIB_PIN, 0);

  ledcWrite(VIB_PIN, 200);
delay(300);
ledcWrite(VIB_PIN, 0);

  // Networking + OTA + MQTT.
  net.begin(onMqttCmd);

  lastCmdMs = millis();
  Serial.println("Synapse Bracelet online");
}

void loop() {
  const unsigned long now = millis();

  net.loop();
  updateVibration();
  sampleVitals();

  // Auto-fallback to Vitals if no new command for PAGE_FALLBACK_MS.
  // Use a FRESH millis() here, NOT the `now` captured at the top of loop().
  // `lastCmdMs` is updated inside onMqttCmd (called from net.loop() above),
  // so it can be larger than `now`; unsigned subtraction would underflow to
  // ~4 billion and trip the fallback immediately, reverting every show_task
  // back to PAGE_VITALS before the render even fires.
  if (currentPage != PAGE_VITALS &&
      (millis() - lastCmdMs) > PAGE_FALLBACK_MS) {
    currentPage = PAGE_VITALS;
    uiDirty     = true;
  }

  static unsigned long lastVitalsPub = 0;
  if (now - lastVitalsPub > VITALS_PUBLISH_MS) {
    lastVitalsPub = now;
    publishVitals();
  }

  if (uiDirty && (now - lastUiRedraw) > UI_REDRAW_MS) {
    lastUiRedraw = now;
    uiDirty      = false;
    renderUi();
  } else if (now - lastUiRedraw > 1000) {
    // Force a periodic redraw so the status bar (uptime, RSSI) ticks.
    lastUiRedraw = now;
    renderUi();
  }
}
