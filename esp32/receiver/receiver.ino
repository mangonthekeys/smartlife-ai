#include <HTTPClient.h>
#include <ArduinoJson.h>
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
constexpr size_t MAX_LORA_PACKET_BYTES = 220; // Maximum LoRa packet size in bytes (Arduino LoRa library supports up to 255 bytes, but we limit it to 220 for safety)
constexpr size_t UPLOAD_EVENT_BYTES = 512; // Maximum size of the JSON event to be uploaded to the server in bytes
constexpr uint8_t UPLOAD_QUEUE_LENGTH = 8; // Maximum number of events that can be queued for upload to the server

QueueHandle_t uploadQueue;
SemaphoreHandle_t serialMutex;

void printLine(const char *message) { 
  if (serialMutex != nullptr) xSemaphoreTake(serialMutex, portMAX_DELAY);
  Serial.println(message);
  if (serialMutex != nullptr) xSemaphoreGive(serialMutex);
} // Print a message to the serial output, ensuring that access is synchronized across tasks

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
  } // Invalid packet format

  JsonDocument eventDocument;
  eventDocument["receiver_id"] = RECEIVER_ID;
  eventDocument["received_at"] = static_cast<long>(time(nullptr));
  eventDocument["rssi_dbm"] = rssi;
  eventDocument["snr_db"] = snr;
  eventDocument["packet"] = packetDocument.as<JsonObjectConst>();
  const size_t written = serializeJson(eventDocument, event, eventSize);
  return written > 0 && written < eventSize;
} // Create a JSON event from the received LoRa packet, including metadata such as receiver ID, timestamp, RSSI, and SNR. Returns true if the event was successfully created and fits within the provided buffer size.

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
} // Task that runs in the background to upload received events to the server. It attempts to connect to Wi-Fi if not already connected, and processes events from the upload queue, retrying failed uploads up to 3 times. WIP coz server crashes sometimes -_-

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
                          nullptr, 0); // Create a background task for uploading events to the server, pinned to core 0 with a stack size of 8192 bytes and priority 1.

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
  printLine("LoRa receiver ready; connect Android over USB OTG at 115200 baud"); // Print a message indicating that the LoRa receiver is ready and can be connected to an Android device over USB OTG at 115200 baud.
} // Initialize the serial output, create a mutex for synchronized access, create a queue for uploading events, set up Wi-Fi in station mode, configure NTP time synchronization, start a background task for uploading events to the server, and initialize the LoRa radio with specified parameters. If any initialization step fails, it prints an error message and enters an infinite loop.

void loop() {
  const int packetSize = LoRa.parsePacket();
  if (packetSize <= 0) return;
  if (packetSize > static_cast<int>(MAX_LORA_PACKET_BYTES)) {
    while (LoRa.available()) LoRa.read();
    printLine("{\"error\":\"oversized_lora_packet\"}");
    return;
  } // If a LoRa packet is received, check its size. If the packet size exceeds the maximum allowed size, discard the packet and print an error message indicating that the packet is oversized.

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
} // Main loop that continuously checks for incoming LoRa packets. If packet received, it validates the packet size and format, creates a JSON event from the packet, prints the event to the serial output, and attempts to enqueue the event for upload to the server. if the upload queue is full, it prints a warning message.
