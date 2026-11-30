#include "arduino_secrets.h"

#include <DHT.h>
#include <WiFiS3.h>

#define DHTPIN 2
#define DHTTYPE DHT11

DHT dht(DHTPIN, DHTTYPE);

// ===== WiFi =====
char ssid[] = SECRET_SSID;
char pass[] = SECRET_PASS;

// ===== Render 云端服务器 =====
const char server[] = "arduino-cloud-delu3.onrender.com";
const int serverPort = 443;

// HTTPS 加密连接
WiFiSSLClient client;

// ===== LDR =====
const int ldrPin = A0;

// ===== 官能評価ボタン =====
const int button1 = 4;
const int button2 = 5;
const int button3 = 6;
const int button4 = 7;
const int button5 = 8;

bool lastState1 = HIGH;
bool lastState2 = HIGH;
bool lastState3 = HIGH;
bool lastState4 = HIGH;
bool lastState5 = HIGH;


// ====================================
// WiFi 接続
// ====================================

bool connectWiFi()
{
  if (WiFi.status() == WL_CONNECTED)
  {
    return true;
  }

  Serial.println("WiFi connecting...");

  WiFi.begin(ssid, pass);

  unsigned long startTime = millis();

  while (WiFi.status() != WL_CONNECTED &&
         millis() - startTime < 20000)
  {
    Serial.print(".");
    delay(1000);
  }

  if (WiFi.status() == WL_CONNECTED)
  {
    Serial.println();
    Serial.println("WiFi connected!");

    Serial.print("Arduino IP: ");
    Serial.println(WiFi.localIP());

    return true;
  }

  Serial.println();
  Serial.println("WiFi connection FAILED!");

  return false;
}


// ====================================
// 初期設定
// ====================================

void setup()
{
  Serial.begin(9600);

  dht.begin();

  pinMode(button1, INPUT_PULLUP);
  pinMode(button2, INPUT_PULLUP);
  pinMode(button3, INPUT_PULLUP);
  pinMode(button4, INPUT_PULLUP);
  pinMode(button5, INPUT_PULLUP);

  connectWiFi();

  Serial.println("Ready");
}


// ====================================
// 測定 + クラウド送信
// ====================================

void measureAndSend(int score)
{
  float temperature = dht.readTemperature();
  float humidity = dht.readHumidity();
  int lightValue = analogRead(ldrPin);

  if (isnan(temperature) || isnan(humidity))
  {
    Serial.println("Sensor Error");
    return;
  }

  // JSON 作成
  String json = "{";
  json += "\"temperature\":" + String(temperature, 2) + ",";
  json += "\"humidity\":" + String(humidity, 2) + ",";
  json += "\"light\":" + String(lightValue) + ",";
  json += "\"sensory\":" + String(score);
  json += "}";

  Serial.println();
  Serial.println("Measurement:");
  Serial.println(json);

  // WiFi 状態確認
  if (!connectWiFi())
  {
    Serial.println("Cannot send: WiFi unavailable.");
    return;
  }

  // Render に HTTPS 接続
  Serial.println("Connecting to Render cloud...");

  client.stop();

  if (!client.connect(server, serverPort))
  {
    Serial.println("HTTPS connection FAILED!");
    client.stop();
    return;
  }

  Serial.println("HTTPS connected!");

  // HTTP POST
  client.println("POST /data HTTP/1.1");

  client.print("Host: ");
  client.println(server);

  client.println("Content-Type: application/json");

  client.print("Content-Length: ");
  client.println(json.length());

  client.println("Connection: close");
  client.println();
  client.print(json);

  Serial.println("JSON sent. Waiting for response...");

  // 等待服务器响应
  unsigned long startTime = millis();
  unsigned long lastDataTime = millis();

  bool receivedResponse = false;
  String statusLine = "";
  bool firstLine = true;

  while (millis() - startTime < 90000)
  {
    while (client.available())
    {
      char c = client.read();

      Serial.write(c);

      receivedResponse = true;
      lastDataTime = millis();

      if (firstLine)
      {
        if (c == '\n')
        {
          firstLine = false;
          statusLine.trim();
        }
        else
        {
          statusLine += c;
        }
      }
    }

    if (receivedResponse &&
        !client.connected() &&
        !client.available())
    {
      break;
    }

    if (receivedResponse &&
        millis() - lastDataTime > 5000)
    {
      break;
    }

    if (!receivedResponse &&
        !client.connected())
    {
      break;
    }

    delay(20);
  }

  client.stop();

  Serial.println();

  if (statusLine.indexOf(" 200 ") >= 0)
  {
    Serial.println("Cloud transmission SUCCESS!");
  }
  else if (!receivedResponse)
  {
    Serial.println("No response from cloud server.");
  }
  else
  {
    Serial.println("Cloud transmission not confirmed.");
    Serial.print("HTTP status: ");
    Serial.println(statusLine);
  }

  Serial.println("Transmission finished.");
}


// ====================================
// ボタン処理
// ====================================

void loop()
{
  bool s1 = digitalRead(button1);
  bool s2 = digitalRead(button2);
  bool s3 = digitalRead(button3);
  bool s4 = digitalRead(button4);
  bool s5 = digitalRead(button5);

  if (lastState1 == HIGH && s1 == LOW)
  {
    measureAndSend(1);
  }

  if (lastState2 == HIGH && s2 == LOW)
  {
    measureAndSend(2);
  }

  if (lastState3 == HIGH && s3 == LOW)
  {
    measureAndSend(3);
  }

  if (lastState4 == HIGH && s4 == LOW)
  {
    measureAndSend(4);
  }

  if (lastState5 == HIGH && s5 == LOW)
  {
    measureAndSend(5);
  }

  lastState1 = s1;
  lastState2 = s2;
  lastState3 = s3;
  lastState4 = s4;
  lastState5 = s5;

  delay(50);
}
