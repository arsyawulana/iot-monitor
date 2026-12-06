// Firmware ESP32 + DHT22 -> backend REST (HTTP/HTTPS). TIDAK diuji di perangkat keras pada purwarupa ini;
// logika dan kontrak payload identik dengan edge/simulator.py (yang diuji end-to-end).
// Pustaka: DHT sensor library (Adafruit), ArduinoJson. Kredensial: isi secrets.h (jangan commit).
#include <WiFi.h>
#include <HTTPClient.h>
#include <DHT.h>
#include <ArduinoJson.h>
#include <time.h>
#include "secrets.h"   // define: WIFI_SSID, WIFI_PASS, BACKEND_URL ("https://host/api/readings"), DEVICE_KEY, DEVICE_ID

#define DHT_PIN 4
#define BUF_SIZE 120   // buffer store-and-forward (~4 menit pada 2 dtk)
DHT dht(DHT_PIN, DHT22);

struct Sample { uint32_t seq; int64_t ts; float t; float h; int rssi; };
Sample buf[BUF_SIZE]; int head = 0, count = 0;
uint32_t seq = 0; char bootId[9]; uint32_t intervalMs = 2000; uint32_t lastTick = 0;

void push(const Sample &s) { buf[(head + count) % BUF_SIZE] = s; if (count < BUF_SIZE) count++; else head = (head + 1) % BUF_SIZE; }

// kembalikan 0=gagal jaringan (simpan), 1=berhasil/duplikat (hapus), 2=ditolak 400 (hapus)
int sendSample(const Sample &s) {
  StaticJsonDocument<256> d;
  d["v"] = 1; d["device_id"] = DEVICE_ID; d["boot_id"] = bootId; d["seq"] = s.seq;
  d["ts"] = (int64_t)s.ts; d["temperature_c"] = s.t; d["humidity_pct"] = s.h; d["rssi_dbm"] = s.rssi;
  String body; serializeJson(d, body);
  HTTPClient http; http.begin(BACKEND_URL); http.setTimeout(3000);
  http.addHeader("Content-Type", "application/json"); http.addHeader("X-Device-Key", DEVICE_KEY);
  int code = http.POST(body);
  if (code == 200 || code == 201) {
    StaticJsonDocument<512> r;
    if (!deserializeJson(r, http.getString()))
      for (JsonObject c : r["commands"].as<JsonArray>())
        if (strcmp(c["type"], "set_interval") == 0) intervalMs = (uint32_t)c["value"] * 1000UL;
    http.end(); return 1;
  }
  http.end();
  return (code == 400) ? 2 : 0;
}

void setup() {
  Serial.begin(115200); dht.begin();
  snprintf(bootId, sizeof(bootId), "%08x", (unsigned)esp_random());
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  configTime(0, 0, "pool.ntp.org");          // ts harus waktu UTC nyata (NTP)
}

void loop() {
  if (millis() - lastTick < intervalMs) return;
  lastTick = millis();
  time_t now = time(nullptr);
  float t = dht.readTemperature(), h = dht.readHumidity();
  if (!isnan(t) && !isnan(h) && now > 1577836800) {     // jangan kirim pembacaan gagal / jam belum sinkron
    push({++seq, (int64_t)now * 1000LL, t, h, WiFi.RSSI()});
  }
  for (int i = 0; i < 15 && count > 0 && WiFi.status() == WL_CONNECTED; i++) {
    int r = sendSample(buf[head]);
    if (r == 0) break;
    head = (head + 1) % BUF_SIZE; count--;
  }
}
