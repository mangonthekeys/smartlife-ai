#include <HTTPClient.h>
#include <LoRa.h>
#include <SPI.h>
#include <WiFi.h>

#include "config.h"

constexpr int LORA_SCK = 18; // GPIO18
constexpr int LORA_MISO = 19; // GPIO19
constexpr int LORA_MOSI = 23; // GPIO23
constexpr int LORA_SS = 5; // GPIO5
constexpr int LORA_RST = 14; // GPIO14
constexpr int LORA_DIO0 = 2; // GPIO2
constexpr long LORA_FREQUENCY = 866E6; // 866 MHz for Europe, 915 MHz for North America, 433 MHz for Asia
constexpr uint32_t FETCH_INTERVAL_MS = 15000; // Interval between fetching traffic packets from the server in milliseconds
constexpr size_t MAX_LORA_PACKET_BYTES = 220; // Maximum LoRa packet size in bytes (Arduino LoRa library supports up to 255 bytes, but we limit it to 220 for safety)

String lastSentPacket;
uint32_t lastFetchAt = 0;

bool connectWiFi(uint32_t timeoutMs) {
  if (WiFi.status() == WL_CONNECTED) return true;

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  const uint32_t startedAt = millis();
  while (WiFi.status() != WL_CONNECTED &&
         static_cast<uint32_t>(millis() - startedAt) < timeoutMs) {
    delay(250);
  }
  return WiFi.status() == WL_CONNECTED;
} // Attempt to connect to Wi-Fi with a specified timeout. Returns true if connected, false otherwise.

bool fetchTrafficPacket(String &packet) {
  if (!connectWiFi(10000)) {
    Serial.println("Wi-Fi unavailable; traffic fetch skipped");
    return false;
  }

  HTTPClient http;
  const String url = String(SERVER_BASE_URL) + "/api/traffic";
  if (!http.begin(url)) {
    Serial.println("Could not initialize server request");
    return false;
  }
  http.setTimeout(5000);
  http.addHeader("Authorization", String("Bearer ") + SERVER_API_TOKEN);
  const int status = http.GET();
  if (status != HTTP_CODE_OK) {
    Serial.printf("Traffic request failed with HTTP %d\n", status);
    http.end();
    return false;
  }

  packet = http.getString();
  http.end();
  packet.trim();
  if (packet.length() == 0 || packet.length() > MAX_LORA_PACKET_BYTES ||
      packet[0] != '{' || packet[packet.length() - 1] != '}') {
    Serial.println("Server returned an invalid or oversized LoRa packet");
    return false;
  }
  return true;
}

bool sendLoRaPacket(const String &packet) {
  LoRa.beginPacket();
  LoRa.print(packet);
  if (LoRa.endPacket() != 1) {
    Serial.println("LoRa transmit failed");
    return false;
  }
  Serial.printf("Sent %u bytes over LoRa\n", static_cast<unsigned>(packet.length()));
  return true;
}

void setup() {
  Serial.begin(115200);
  SPI.begin(LORA_SCK, LORA_MISO, LORA_MOSI, LORA_SS);
  LoRa.setPins(LORA_SS, LORA_RST, LORA_DIO0);
  if (!LoRa.begin(LORA_FREQUENCY)) {
    Serial.println("LoRa init failed; check wiring and antenna");
    while (true) delay(1000);
  }
  LoRa.setSpreadingFactor(9);
  LoRa.setSignalBandwidth(125E3);
  LoRa.setCodingRate4(5);
  LoRa.setSyncWord(0x12);
  LoRa.setTxPower(14);
  LoRa.enableCrc();
  Serial.println("LoRa transmitter ready");
} // init the LoRa w/ specified params. and print a message that the LoRa tramitter is up.

void loop() {
  if (static_cast<uint32_t>(millis() - lastFetchAt) < FETCH_INTERVAL_MS) {
    delay(50);
    return;
  }
  lastFetchAt = millis();

  String packet;
  if (fetchTrafficPacket(packet) && packet != lastSentPacket &&
      sendLoRaPacket(packet)) {
    lastSentPacket = packet;
  }
}
