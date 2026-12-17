// Greenhouse AI Health Advisor - nœud Edge (ESP32, simulé sous Wokwi) - Jalon 2
// 4 tâches FreeRTOS : acquisition (timer + sémaphore) -> traitement (file) -> communication MQTT ; affichage.
#include <WiFi.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <DHT.h>
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include "config.h"

// ---- broches ----
#define PIN_DHT   15
#define PIN_LDR   34
#define PIN_SOIL  35    // potentiomètre = humidité du sol
#define PIN_LED_G 25
#define PIN_LED_O 26
#define PIN_LED_R 27
#define PIN_BUZ   14
#define PIN_FAN   33    // relais ventilateur

DHT dht(PIN_DHT, DHT22);
Adafruit_SSD1306 oled(128, 64, &Wire, -1);
WiFiClient net;
PubSubClient mqtt(net);

struct Raw  { float t, h, lux, soil; };           // mesure brute
struct Meas { float t, h, lux, soil; uint32_t seq; bool local_alert; };   // mesure traitée
struct Forecast { float tmax, rhmax; char etat[10]; int alert_t, alert_h; bool valid; uint32_t last_ms; };

QueueHandle_t qRaw, qOut;
SemaphoreHandle_t semTick, mtx;
hw_timer_t *tmr;
Forecast fc = {0, 0, "-", 0, 0, false, 0};
volatile bool fogOk = false;
volatile bool localAlert = false;
volatile uint32_t lastSentSeq = 0;  // dernier numéro de mesure envoyé (sert à rejeter les prévisions périmées)   // décision locale (T >= 30 °C ou HR >= 95 %), utilisée si le Fog est hors service

// ---- interruption timer : donne le tempo de l'acquisition ----
void IRAM_ATTR onTimer() {
  BaseType_t w = pdFALSE;
  xSemaphoreGiveFromISR(semTick, &w);
  if (w) portYIELD_FROM_ISR();
}

// ---- utilitaires ----
static float median5(float *buf) {            // médiane de 5 valeurs (filtre anti-aberrants)
  float s[5]; memcpy(s, buf, sizeof(s));
  for (int i = 0; i < 4; i++) for (int j = 0; j < 4 - i; j++) if (s[j] > s[j + 1]) { float x = s[j]; s[j] = s[j + 1]; s[j + 1] = x; }
  return s[2];
}
static float readLux() {                      // formule du capteur LDR de Wokwi
  const float GAMMA = 0.7, RL10 = 50;
  float v = analogRead(PIN_LDR) / 4095.0f * 3.3f;
  if (v >= 3.29f) v = 3.29f;
  float r = 2000.0f * v / (1.0f - v / 3.3f);
  return powf(RL10 * 1e3f * powf(10, GAMMA) / r, 1.0f / GAMMA);
}

// ---- tâche 1 : acquisition (priorité 3, déclenchée par le timer) ----
void taskAcq(void *) {
  for (;;) {
    if (xSemaphoreTake(semTick, portMAX_DELAY) == pdTRUE) {
      Raw r;
      r.t = dht.readTemperature();
      r.h = dht.readHumidity();
      r.lux = readLux();
      r.soil = analogRead(PIN_SOIL) / 4095.0f * 100.0f;
      xQueueSend(qRaw, &r, 0);
    }
  }
}

// ---- tâche 2 : prétraitement (priorité 2) : validité, médiane glissante, décision locale ----
void taskProc(void *) {
  float bt[5] = {0}, bh[5] = {0}, bl[5] = {0}, bs[5] = {0};
  int n = 0; uint32_t seq = 0; Raw r;
  for (;;) {
    if (xQueueReceive(qRaw, &r, portMAX_DELAY) != pdTRUE) continue;
    if (isnan(r.t) || isnan(r.h) || r.t < -10 || r.t > 60 || r.h < 0 || r.h > 100) continue;   // lecture invalide : ignorée
    bt[n % 5] = r.t; bh[n % 5] = r.h; bl[n % 5] = r.lux; bs[n % 5] = r.soil; n++;
    int k = n < 5 ? n : 5;                                  // médiane dès 5 lectures, sinon valeur brute
    Meas m;
    m.t = k == 5 ? median5(bt) : r.t; m.h = k == 5 ? median5(bh) : r.h;
    m.lux = k == 5 ? median5(bl) : r.lux; m.soil = k == 5 ? median5(bs) : r.soil;
    m.seq = ++seq;
    m.local_alert = (m.t >= 30.0f || m.h >= 95.0f);        // décision immédiate, sans réseau
    localAlert = m.local_alert;
    xQueueSend(qOut, &m, 0);
    digitalWrite(PIN_FAN, m.t >= 30.0f ? HIGH : LOW);
  }
}

// ---- réception de la prévision publiée par le Fog ----
void onMsg(char *topic, byte *payload, unsigned int len) {
  JsonDocument d;
  if (deserializeJson(d, payload, len)) return;
  // Rejet des prévisions périmées : le message retenu (renvoyé par le broker à chaque reconnexion)
  // ou une réponse à une autre mesure ne doit pas faire croire que le Fog répond encore.
  uint32_t s = d["seq"] | 0;
  if (lastSentSeq > 0 && (s > lastSentSeq || s + 3 < lastSentSeq)) {
    Serial.printf("RX ignoree : prevision seq=%lu perimee (derniere mesure seq=%lu)\n", (unsigned long)s, (unsigned long)lastSentSeq);
    return;
  }
  xSemaphoreTake(mtx, portMAX_DELAY);
  fc.valid = d["warm"] | false;
  fc.tmax = d["t_max_2h"] | 0.0f; fc.rhmax = d["rh_max_2h"] | 0.0f;
  fc.alert_t = d["alerte_chaleur"] | 0; fc.alert_h = d["alerte_humidite"] | 0;
  strlcpy(fc.etat, d["etat"] | "-", sizeof(fc.etat));
  fc.last_ms = millis();
  xSemaphoreGive(mtx);
  Serial.printf("RX prevision : Tmax2h=%.1f  HRmax2h=%.0f  etat=%s\n", fc.tmax, fc.rhmax, fc.etat);
}

static void mqttConnect() {
  while (!mqtt.connected()) {
    String id = String("esp32-") + TEAM + "-" + SERRE + "-" + String((uint32_t)esp_random(), HEX);
    if (mqtt.connect(id.c_str())) mqtt.subscribe(TOPIC_SUB, 1);
    else vTaskDelay(pdMS_TO_TICKS(2000));
  }
}

// ---- tâche 3 : communication MQTT (priorité 1) ----
void taskCom(void *) {
  Meas m; char buf[200];
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(onMsg);
  mqtt.setBufferSize(512);
  for (;;) {
    if (WiFi.status() == WL_CONNECTED && !mqtt.connected()) mqttConnect();
    if (xQueueReceive(qOut, &m, pdMS_TO_TICKS(200)) == pdTRUE && mqtt.connected()) {
      JsonDocument d;
      d["node"] = SERRE; d["seq"] = m.seq; d["ts"] = millis();
      d["t"] = roundf(m.t * 10) / 10; d["h"] = roundf(m.h * 10) / 10;
      d["lux"] = roundf(m.lux); d["soil"] = roundf(m.soil);
      size_t n = serializeJson(d, buf, sizeof(buf));
      mqtt.publish(TOPIC_PUB, (const uint8_t *)buf, n, false);   // PubSubClient ne publie qu'en QoS 0
      lastSentSeq = m.seq;
      Serial.printf("TX seq=%lu  T=%.1f  HR=%.1f  lux=%.0f\n", (unsigned long)m.seq, m.t, m.h, m.lux);
    }
    mqtt.loop();
  }
}

// ---- tâche 4 : affichage et indicateurs (priorité 1) ----
void taskDisp(void *) {
  for (;;) {
    Forecast f; xSemaphoreTake(mtx, portMAX_DELAY); f = fc; xSemaphoreGive(mtx);
    fogOk = f.last_ms && (millis() - f.last_ms < FOG_TIMEOUT_MS);
    oled.clearDisplay(); oled.setTextSize(1); oled.setTextColor(SSD1306_WHITE);
    oled.setCursor(0, 0);  oled.printf("Serre1  %s", fogOk ? "Fog OK" : "Fog HS");
    oled.setCursor(0, 16);
    if (fogOk && f.valid) {
      oled.printf("T max 2h : %.1f C", f.tmax);
      oled.setCursor(0, 28); oled.printf("HR max 2h: %.0f %%", f.rhmax);
      oled.setCursor(0, 44); oled.setTextSize(2); oled.print(f.etat);
    } else if (fogOk) {
      oled.print("Prevision en attente"); oled.setCursor(0, 28); oled.print("(24 h d'historique)");
    } else {
      oled.print("Mode local : seuils"); oled.setCursor(0, 28); oled.print("sans prevision IA");
    }
    oled.display();
    bool hot = fogOk && f.valid ? (f.alert_t >= 1 || f.alert_h) : false, bad = fogOk && f.valid && (!strcmp(f.etat, "MAUVAIS") || f.alert_t == 2);
    bool local = !fogOk && localAlert;                      // sans Fog : seuils locaux
    digitalWrite(PIN_LED_R, bad || local);
    digitalWrite(PIN_LED_O, hot && !bad);
    digitalWrite(PIN_LED_G, fogOk && f.valid && !hot && !bad);
    digitalWrite(PIN_BUZ, bad || local);
    vTaskDelay(pdMS_TO_TICKS(500));
  }
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_LED_G, OUTPUT); pinMode(PIN_LED_O, OUTPUT); pinMode(PIN_LED_R, OUTPUT);
  pinMode(PIN_BUZ, OUTPUT); pinMode(PIN_FAN, OUTPUT);
  dht.begin();
  Wire.begin(21, 22);
  oled.begin(SSD1306_SWITCHCAPVCC, 0x3C);
  WiFi.begin(WIFI_SSID, WIFI_PASS, 6);
  while (WiFi.status() != WL_CONNECTED) delay(100);
  Serial.println("WiFi OK");

  qRaw = xQueueCreate(8, sizeof(Raw));
  qOut = xQueueCreate(8, sizeof(Meas));
  semTick = xSemaphoreCreateBinary();
  mtx = xSemaphoreCreateMutex();

  tmr = timerBegin(1000000);                        // ESP32 Arduino core 3.x : timer à 1 MHz
  timerAttachInterrupt(tmr, &onTimer);
  timerAlarm(tmr, SAMPLE_S * 1000000ULL, true, 0);  // interruption toutes les SAMPLE_S secondes, répétée

  xTaskCreate(taskAcq,  "acq",  4096, NULL, 3, NULL);
  xTaskCreate(taskProc, "proc", 4096, NULL, 2, NULL);
  xTaskCreate(taskCom,  "com",  8192, NULL, 1, NULL);
  xTaskCreate(taskDisp, "disp", 4096, NULL, 1, NULL);
}

void loop() { vTaskDelay(portMAX_DELAY); }
