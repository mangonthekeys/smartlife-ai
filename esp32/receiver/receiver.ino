#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <LoRa.h>
#include <SPI.h>
#include <WiFi.h>

#include "config.h"

constexpr int LORA_SCK = 18;
constexpr int LORA_MISO = 19;
constexpr int LORA_MOSI = 23;
constexpr int LORA_SS = 5;
constexpr int LORA_RST = 14;
constexpr int LORA_DIO0 = 2;
constexpr long LORA_FREQUENCY = 866E6;
constexpr size_t MAX_LORA_PACKET_BYTES = 220;
constexpr size_t UPLOAD_EVENT_BYTES = 512;
constexpr uint8_t UPLOAD_QUEUE_LENGTH = 8;

QueueHandle_t uploadQueue;
SemaphoreHandle_t serialMutex;

void printLine(const char *message) {
  if (serialMutex != nullptr) xSemaphoreTake(serialMutex, portMAX_DELAY);
  Serial.println(message);
  if (serialMutex != nullptr) xSemaphoreGive(serialMutex);
}

bool makeEvent(const char *packet, int rssi, float snr, char *event,
               size_t eventSize) {
  JsonDocument packetDocument;
  const DeserializationError parseError = deserializeJson(packetDocument, packet);
  if (parseError || packetDocument["v"] != 1 ||
      !packetDocument["id"].is<const char *>() ||
      !packetDocument["ts"].is<unsigned long>() ||
      !packetDocument["travel_s"].is<unsigned long>() ||
      !packetDocument["normal_s"].is<unsigned long>() ||
      !packetDocument["delay_s"].is<unsigned long>()) {
    return false;
  }

  JsonDocument eventDocument;
  eventDocument["receiver_id"] = RECEIVER_ID;
  eventDocument["received_at"] = static_cast<long>(time(nullptr));
  eventDocument["rssi_dbm"] = rssi;
  eventDocument["snr_db"] = snr;
  eventDocument["packet"] = packetDocument.as<JsonObjectConst>();
  const size_t written = serializeJson(eventDocument, event, eventSize);
  return written > 0 && written < eventSize;
}

void uploadWorker(void *unused) {
  uint32_t lastWifiAttemptAt = millis() - 30000;
  char event[UPLOAD_EVENT_BYTES];

  for (;;) {
    if (WiFi.status() != WL_CONNECTED &&
        static_cast<uint32_t>(millis() - lastWifiAttemptAt) >= 30000) {
      lastWifiAttemptAt = millis();
      WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    }

    if (xQueueReceive(uploadQueue, event, pdMS_TO_TICKS(500)) != pdTRUE) {
      continue;
    }
    if (WiFi.status() != WL_CONNECTED) {
      printLine("Server uplink unavailable; USB output is still active");
      continue;
    }

    bool uploaded = false;
    for (uint8_t attempt = 0; attempt < 3 && !uploaded; ++attempt) {
      HTTPClient http;
      const String url = String(SERVER_BASE_URL) + "/api/receiver";
      if (!http.begin(url)) {
        break;
      }
      http.setTimeout(2500);
      http.addHeader("Content-Type", "application/json");
      http.addHeader("Authorization", String("Bearer ") + SERVER_API_TOKEN);
      const int status = http.POST(
          reinterpret_cast<uint8_t *>(event), strlen(event));
      uploaded = status == HTTP_CODE_CREATED || status == HTTP_CODE_OK;
      if (!uploaded) {
        char message[72];
        snprintf(message, sizeof(message), "Receiver uplink attempt %u failed (HTTP %d)",
                 static_cast<unsigned>(attempt + 1), status);
        printLine(message);
      }
      http.end();
      if (!uploaded) delay(500);
    }
    if (uploaded) {
      printLine("Receiver event uploaded to server");
    } else {
      printLine("Receiver event not uploaded; check Wi-Fi/server settings");
    }
  }
}

void setup() {
  Serial.begin(115200);
  serialMutex = xSemaphoreCreateMutex();
  if (serialMutex == nullptr) {
    Serial.println("Could not create serial output mutex");
    while (true) delay(1000);
  }
  uploadQueue = xQueueCreate(UPLOAD_QUEUE_LENGTH, UPLOAD_EVENT_BYTES);
  if (uploadQueue == nullptr) {
    printLine("Could not create uplink queue");
    while (true) delay(1000);
  }

  WiFi.mode(WIFI_STA);
  configTime(0, 0, "pool.ntp.org", "time.nist.gov");
  xTaskCreatePinnedToCore(uploadWorker, "server-uplink", 8192, nullptr, 1,
                          nullptr, 0);

  SPI.begin(LORA_SCK, LORA_MISO, LORA_MOSI, LORA_SS);
  LoRa.setPins(LORA_SS, LORA_RST, LORA_DIO0);
  if (!LoRa.begin(LORA_FREQUENCY)) {
    printLine("LoRa init failed; check wiring and antenna");
    while (true) delay(1000);
  }
  LoRa.setSpreadingFactor(9);
  LoRa.setSignalBandwidth(125E3);
  LoRa.setCodingRate4(5);
  LoRa.setSyncWord(0x12);
  LoRa.enableCrc();
  printLine("LoRa receiver ready; connect Android over USB OTG at 115200 baud");
}

void loop() {
  const int packetSize = LoRa.parsePacket();
  if (packetSize <= 0) return;
  if (packetSize > static_cast<int>(MAX_LORA_PACKET_BYTES)) {
    while (LoRa.available()) LoRa.read();
    printLine("{\"error\":\"oversized_lora_packet\"}");
    return;
  }

  char packet[MAX_LORA_PACKET_BYTES + 1];
  size_t length = 0;
  while (LoRa.available() && length < MAX_LORA_PACKET_BYTES) {
    packet[length++] = static_cast<char>(LoRa.read());
  }
  packet[length] = '\0';
  if (length < 2 || packet[0] != '{' || packet[length - 1] != '}') {
    printLine("{\"error\":\"invalid_lora_packet\"}");
    return;
  }

  char event[UPLOAD_EVENT_BYTES];
  if (!makeEvent(packet, LoRa.packetRssi(), LoRa.packetSnr(), event,
                 sizeof(event))) {
    printLine("{\"error\":\"invalid_or_oversized_lora_packet\"}");
    return;
  }

  printLine(event);
  if (xQueueSend(uploadQueue, event, 0) != pdTRUE) {
    printLine("{\"warning\":\"server_upload_queue_full\"}");
  }
}
