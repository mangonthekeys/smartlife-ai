# SmartLifeAI LoRa traffic link

The code follows the documented one-way traffic broadcast and adds the two receiver uplinks requested:

```text
Google Routes API → Raspberry Pi server → Wi-Fi ESP32 LoRa transmitter
                  → LoRa receiver → USB OTG Android app → HTTPS server
                                      └──────── Wi-Fi ────────┘
```

So like. The phone app displays each received JSON line and forwards it over HTTPS. The receiver can also upload the same event directly over Wi-Fi. The server deduplicates both copies by receiver ID and packet ID. The USB serial output remains usable even when the receiver has no Wi-Fi. Or so I'm told how it hould work atleast ;-;

## 1. Start the central server

On the Raspberry Pi or any server, configure Python 3 and copy `pi/.env.example` to `.env`. Set:

- `SERVER_API_TOKEN` to a long random secret.
- `GOOGLE_MAPS_API_KEY` to a key with Google Routes API access enabled.
- `ROUTE_ORIGIN_LAT_LNG` and `ROUTE_DESTINATION_LAT_LNG` to the route coordinates (`latitude,longitude`).

Load the environment and start the API:

```sh
set -a
. ./.env
set +a
python3 pi/server.py
```

The endpoints are `GET /health`, authenticated `GET /api/traffic`, and authenticated `POST /api/receiver`. Traffic is cached for `TRAFFIC_CACHE_SECONDS`; receiver events are persisted in the SQLite database named by `EVENTS_DB`.

The server's HTTP listener is intended for a trusted private network. Do not expose it directly to the internet. Put an HTTPS reverse proxy in front of it for phone access over mobile data; the Android app refuses non-HTTPS URLs. The local ESP32 Wi-Fi uplinks use HTTP, so keep that link on the trusted LAN.

## 2. Flash the ESP32 boards

In each firmware folder, copy `config.example.h` to `config.h` and set the Wi-Fi name/password, server token, and server base URL. Use the Pi's private LAN URL, for example `http://192.168.1.10:8080`; do not add `/api/...` to it. Set a unique `RECEIVER_ID` in the receiver config.

Build and flash `esp32/transmitter/transmitter.ino` and `esp32/receiver/receiver.ino` for the ESP32 Dev Module. Install the Arduino `LoRa` library by Sandeep Mistry and `ArduinoJson` by Benoit Blanchon. Both sketches use the documented SPI pins and matching LoRa settings (866 MHz, SF9, 125 kHz bandwidth, coding rate 4/5, sync word `0x12`). Confirm that the selected frequency and transmit power are permitted for the deployment location and radio module.

The transmitter polls the Pi every 15 seconds and sends changed traffic packets. The receiver prints one JSON event per line at 115200 baud and queues a Wi-Fi upload separately from LoRa reception.

## 3. Build and use the Android USB app

Open the `android` folder in Android Studio and build/install the `app` debug variant. Connect the receiver ESP32 to the Android phone with a USB OTG adapter, open **SmartLifeAI Receiver**, enter the HTTPS base URL and the same API token, then tap **Connect USB receiver** and approve the USB permission prompt. The phone must be able to reach the HTTPS reverse-proxy URL.

(or just download the apk from the releases ;)

The app reads the documented 115200-baud serial stream. It uploads valid receiver events to `POST /api/receiver`; the server treats Wi-fi and phone copies as duplicates rather than storing them twice.

## 4. Validate

Run the server unit tests with Python 3:

```sh
python3 -m unittest discover -s tests
```

Tests cover event validation, dual-uplink deduplication, and the LoRa packet size budget. Hardware range, USB OTG compatibility, Google API access, Wi-Fi coverage, and the HTTPS reverse proxy must still be verified on the actual setup. Coz, why not?

Uhh, so, I wanna rebuild this entire thing, reduce attack surface, coz idk. This design is a prototype, and I am having holidays right now, i have no time to look at ts. I'm more focused on building an anytype prototype for kindle ;-; so... HUZZAH TO ANYONE WHO READS THIS, I WISH YOU ALL THE BEST IN LIFE!