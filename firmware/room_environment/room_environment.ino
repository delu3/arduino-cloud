#include <DHT.h>
#include <WiFiS3.h>
#include <Arduino_LED_Matrix.h>
#include "arduino_secrets.h"
#include "RatingSession.h"

DHT dht(2, DHT11);
ArduinoLEDMatrix matrix;
WiFiSSLClient client;
RatingSession ratings;
DebouncedButton buttons[6];
const uint8_t buttonPins[6] = {4, 5, 6, 7, 8, 9};
uint8_t pixels[8][12] = {};
String pendingJson;
String sessionId;
bool groupMode = false;
char serialLine[48] = {};
uint8_t serialLength = 0;
bool serialOverflow = false;
uint32_t lastSensorAttempt = 0, lastSendAttempt = 0;
bool attemptedSend = false, waitingForRelease = true;
bool permanentFailure = false;
const uint32_t RETRY_INTERVAL = 30000UL;

// 3x5 の字体。左: 評価モード C/T/L または送信状態 P/E、右: 選択値。
const uint8_t digits[6][5] = {
  {0,0,0,0,0}, {2,6,2,2,7}, {7,1,7,4,7},
  {7,1,7,1,7}, {5,5,7,1,1}, {7,4,7,1,7}
};
const uint8_t letters[5][5] = {
  {7,4,4,4,7}, {7,2,2,2,2}, {4,4,4,4,7},
  {7,5,7,4,4}, {7,4,7,4,7}
};

void glyph(const uint8_t *rows, uint8_t x) {
  for (uint8_t y=0; y<5; y++)
    for (uint8_t col=0; col<3; col++) pixels[y][x+col] = (rows[y] >> (2-col)) & 1;
}

void displayState() {
  memset(pixels, 0, sizeof(pixels));
  uint8_t letter = permanentFailure ? 4 : ((groupMode || ratings.complete()) ? 3 : ratings.mode);
  glyph(letters[letter], 1);
  glyph(digits[ratings.scores[ratings.mode]], 8);
  for (uint8_t i=0; i<3; i++) {
    pixels[7][i*4+1] = ratings.scores[i] != 0;
    pixels[7][i*4+2] = ratings.scores[i] != 0;
  }
  matrix.renderBitmap(pixels, 8, 12);
  Serial.print("Mode: ");
  Serial.print(permanentFailure ? "E: permanent HTTP error" : (groupMode || ratings.complete()) ? "P: waiting for upload" : ratings.mode == 0 ? "C: comfort" : ratings.mode == 1 ? "T: thermal" : "L: brightness");
  Serial.print(" scores=");
  for (uint8_t i=0; i<3; i++) { Serial.print(ratings.scores[i]); Serial.print(' '); }
  Serial.println();
}

bool connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) return true;
  Serial.println("WiFi connecting...");
  WiFi.begin(SECRET_SSID, SECRET_PASS);
  uint32_t start = millis();
  while (WiFi.status() != WL_CONNECTED && uint32_t(millis()-start) < 20000UL) delay(250);
  return WiFi.status() == WL_CONNECTED;
}

String eventId() {
  // 再送中は同一 ID と JSON を保持する。電源断を超える保存は未実装。
  char id[37];
  const char hex[] = "0123456789abcdef";
  for (uint8_t i=0; i<36; i++) id[i] = (i==8 || i==13 || i==18 || i==23) ? '-' : hex[random(16)];
  id[14] = '4';
  id[19] = hex[8+random(4)];
  id[36] = '\0';
  return String(id);
}

bool validSessionId(const char *id) {
  if (strlen(id) != 36) return false;
  for (uint8_t i = 0; i < 36; ++i) {
    char c = id[i];
    if (i == 8 || i == 13 || i == 18 || i == 23) {
      if (c != '-') return false;
    } else if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) {
      return false;
    }
  }
  return true;
}

void readSessionCommand() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c != '\r' && c != '\n') {
      if (serialLength < sizeof(serialLine) - 1) serialLine[serialLength++] = c;
      else serialOverflow = true;
      continue;
    }
    if (!serialLength && !serialOverflow) continue;
    serialLine[serialLength] = '\0';
    if (!serialOverflow && !strcmp(serialLine, "STATUS")) {
      Serial.println(WiFi.status() == WL_CONNECTED ? "WiFi connected" : "WiFi offline");
    } else if (!serialOverflow && !strcmp(serialLine, "CLEAR") && !pendingJson.length() && !groupMode) {
      ratings.reset();
      sessionId = "";
      waitingForRelease = true;
      Serial.println("Unsent ratings cleared.");
      displayState();
    } else if (!serialOverflow && !strncmp(serialLine, "GROUP ", 6) && validSessionId(serialLine + 6)) {
      if (groupMode || ratings.started || pendingJson.length() || sessionId.length()) {
        Serial.println("Busy: group measurement refused.");
      } else {
        groupMode = true;
        sessionId = serialLine + 6;
        displayState();
      }
    } else if (!serialOverflow && !strncmp(serialLine, "SESSION ", 8) && validSessionId(serialLine + 8)) {
      if (groupMode || ratings.started || pendingJson.length()) {
        Serial.println("Session unchanged: finish upload or CLEAR unsent ratings first.");
      } else {
        sessionId = serialLine + 8;
        Serial.println("Session set for next measurement.");
      }
    } else {
      Serial.println("Expected GROUP <uuid>, SESSION <uuid> or CLEAR; queued uploads cannot be cleared.");
    }
    serialLength = 0;
    serialOverflow = false;
  }
}

bool captureMeasurement() {
  float temperature = dht.readTemperature();
  float humidity = dht.readHumidity();
  int light = analogRead(A0);
  if (!isfinite(temperature) || temperature < -40 || temperature > 80 ||
      !isfinite(humidity) || humidity < 0 || humidity > 100 || light < 0 || light > 1023) {
    Serial.println("Sensor error: ratings retained; retry in 3 seconds.");
    return false;
  }
  pendingJson.reserve(380);
  pendingJson = "{\"schema_version\":2,\"event_id\":\"" + eventId();
  pendingJson += "\",\"device_id\":\"" DEVICE_ID "\",\"temperature\":" + String(temperature, 2);
  pendingJson += ",\"humidity\":" + String(humidity, 2);
  pendingJson += ",\"light\":" + String(light);
  if (groupMode) {
    pendingJson += ",\"round_id\":\"" + sessionId + "\"";
  } else {
    pendingJson += ",\"comfort\":" + String(ratings.scores[0]);
    pendingJson += ",\"sensory\":" + String(ratings.scores[0]); // 旧シリアル解析向けの別名
    pendingJson += ",\"thermal\":" + String(ratings.scores[1]);
    pendingJson += ",\"brightness\":" + String(ratings.scores[2]);
    if (sessionId.length()) pendingJson += ",\"session_id\":\"" + sessionId + "\"";
  }
  pendingJson += "}";
  // 既存のローカル収集処理で読めるよう、測定 JSON をシリアルにも出す。
  Serial.println(pendingJson);
  return true;
}

int sendPending() {
  if (!connectWiFi()) return 0;
  client.stop();
  if (!client.connect(SERVER_HOST, 443)) { client.stop(); return 0; }
  client.println(groupMode ? "POST /group/data HTTP/1.1" : "POST /data HTTP/1.1");
  client.println("Host: " SERVER_HOST);
  client.println("Content-Type: application/json");
  if (strlen(INGEST_API_KEY)) client.println("X-API-Key: " INGEST_API_KEY);
  client.print("Content-Length: "); client.println(pendingJson.length());
  client.println("Connection: close");
  client.println(); client.print(pendingJson);
  // 元コードと同じ HTTPS 通信。Render の起動待ちに最大 90 秒を確保する。
  uint32_t start = millis();
  String status;
  bool gotLine = false;
  while (uint32_t(millis()-start) < 90000UL) {
    while (client.available()) {
      char ch = client.read();
      if (ch == '\n') { gotLine = true; break; }
      if (status.length() < 120) status += ch;
    }
    if (gotLine || (!client.connected() && !client.available())) break;
    delay(10);
  }
  client.stop();
  status.trim();
  Serial.println(status);
  if (!gotLine || !status.startsWith("HTTP/1.")) return 0;
  int space = status.indexOf(' ');
  return space >= 0 ? status.substring(space+1, space+4).toInt() : 0;
}

void setup() {
  Serial.begin(9600);
  dht.begin();
  analogReadResolution(10); // GL5549 は 0～1023 の生値。lux 変換しない。
  for (uint8_t i=0; i<6; i++) pinMode(buttonPins[i], INPUT_PULLUP);
  matrix.begin();
  displayState();
  connectWiFi();
  // UUID の衝突回避用。暗号用乱数ではない。未接続 A1 と起動時刻を混ぜる。
  uint32_t seed = micros() ^ WiFi.getTime();
  for (uint8_t i=0; i<32; i++) seed = (seed << 1) ^ analogRead(A1) ^ micros();
  randomSeed(seed);
  Serial.println("D9: mode; D4-D8: score 1-5. Incomplete session expires after 120 seconds.");
}

void loop() {
  readSessionCommand();
  uint32_t now = millis();
  bool pressed[6], allReleased = true;
  uint8_t down = 0;
  for (uint8_t i=0; i<6; i++) {
    bool high = digitalRead(buttonPins[i]) == HIGH;
    pressed[i] = buttons[i].update(high, now);
    if (!high || !buttons[i].stableHigh) allReleased = false;
    if (!high) ++down;
  }
  if (waitingForRelease) {
    if (allReleased) waitingForRelease = false;
    return;
  }
  if (ratings.expire(now)) { sessionId = ""; Serial.println("Incomplete session expired."); displayState(); }
  if (!(groupMode || ratings.complete())) {
    if (down > 1) { waitingForRelease = true; Serial.println("Press one button at a time."); return; }
    if (pressed[5]) { ratings.nextMode(); displayState(); }
    for (uint8_t i=0; i<5; i++) if (pressed[i]) { ratings.score(i+1, now); displayState(); }
  } else {
    if (pendingJson.length() == 0) {
      if (uint32_t(now-lastSensorAttempt) < 3000UL) return;
      lastSensorAttempt = now;
      if (!captureMeasurement()) return;
    }
    // 4xx は設定・データ修正が必要。自動連打せず D9 で手動再試行する。
    if (permanentFailure && !pressed[5]) return;
    if (!permanentFailure && attemptedSend && uint32_t(now-lastSendAttempt) < RETRY_INTERVAL) return;
    permanentFailure = false;
    displayState();
    int code = sendPending();
    lastSendAttempt = millis(); attemptedSend = true;
    if (code == 200) {
      Serial.println("Cloud transmission SUCCESS; starting next session.");
      groupMode = false; pendingJson = ""; sessionId = ""; ratings.reset(); attemptedSend = false;
    } else {
      permanentFailure = code >= 400 && code < 500 && code != 408 && code != 429;
      Serial.println(permanentFailure ? "HTTP error: check server/configuration. D9 retries same record." : "Upload pending. Same JSON will be retried after 30 seconds.");
    }
    waitingForRelease = true;
    displayState();
  }
  delay(5);
}
