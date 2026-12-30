import hmac
import json
import os
import re
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import URLError
from urllib.request import Request, urlopen


MAX_BODY_BYTES = 1024
_traffic_cache = None
_traffic_cache_time = 0.0
_traffic_lock = threading.Lock()


def _required_env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError("Missing required environment variable: " + name)
    return value


def _parse_lat_lng(value, name):
    match = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*", value)
    if not match:
        raise RuntimeError(name + " must be latitude,longitude")
    latitude, longitude = map(float, match.groups())
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise RuntimeError(name + " is outside valid coordinate bounds")
    return {"latitude": latitude, "longitude": longitude}


def _duration_seconds(value):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)s", value or "")
    if not match:
        raise ValueError("Google Routes returned an invalid duration")
    return int(round(float(match.group(1))))


def _fetch_google_route():
    api_key = _required_env("GOOGLE_MAPS_API_KEY")
    origin = _parse_lat_lng(_required_env("ROUTE_ORIGIN_LAT_LNG"), "ROUTE_ORIGIN_LAT_LNG")
    destination = _parse_lat_lng(
        _required_env("ROUTE_DESTINATION_LAT_LNG"), "ROUTE_DESTINATION_LAT_LNG"
    )
    body = json.dumps({
        "origin": {"location": {"latLng": origin}},
        "destination": {"location": {"latLng": destination}},
        "travelMode": "DRIVE",
        "routingPreference": "TRAFFIC_AWARE",
    }).encode("utf-8")
    request = Request(
        "https://routes.googleapis.com/directions/v2:computeRoutes",
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-Goog-Api-Key": api_key,
            "X-Goog-FieldMask": "routes.duration,routes.staticDuration",
        },
        method="POST",
    )
    with urlopen(request, timeout=8) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not isinstance(result, dict):
        raise ValueError("Google Routes returned an invalid response")
    routes = result.get("routes", [])
    if not isinstance(routes, list) or not routes or not isinstance(routes[0], dict):
        raise ValueError("Google Routes returned no route")
    travel = _duration_seconds(routes[0].get("duration"))
    normal = _duration_seconds(routes[0].get("staticDuration"))
    now = int(time.time())
    packet = {
        "v": 1,
        "id": str(now),
        "ts": now,
        "travel_s": travel,
        "normal_s": normal,
        "delay_s": max(0, travel - normal),
    }
    if len(json.dumps(packet, separators=(",", ":")).encode("utf-8")) > 220:
        raise ValueError("Traffic packet exceeds the configured LoRa payload budget")
    return packet


def get_traffic_packet():
    global _traffic_cache, _traffic_cache_time
    with _traffic_lock:
        cache_seconds = int(os.environ.get("TRAFFIC_CACHE_SECONDS", "30"))
        if cache_seconds < 1:
            raise RuntimeError("TRAFFIC_CACHE_SECONDS must be at least 1")
        if _traffic_cache is not None and time.monotonic() - _traffic_cache_time < cache_seconds:
            return _traffic_cache
        packet = _fetch_google_route()
        _traffic_cache = packet
        _traffic_cache_time = time.monotonic()
        return packet


def validate_receiver_event(event):
    if not isinstance(event, dict):
        raise ValueError("Event must be a JSON object")
    receiver_id = event.get("receiver_id")
    if not isinstance(receiver_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", receiver_id):
        raise ValueError("receiver_id must contain 1-32 letters, digits, underscores, or hyphens")
    if type(event.get("received_at")) is not int or event["received_at"] < 0:
        raise ValueError("received_at must be a non-negative integer")
    for field in ("rssi_dbm", "snr_db"):
        value = event.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(field + " must be numeric")
    packet = event.get("packet")
    if not isinstance(packet, dict):
        raise ValueError("packet must be a JSON object")
    packet_id = packet.get("id")
    if (
        type(packet.get("v")) is not int
        or packet["v"] != 1
        or not isinstance(packet_id, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", packet_id)
    ):
        raise ValueError("packet must contain v=1 and a string id")
    for field in ("ts", "travel_s", "normal_s", "delay_s"):
        if type(packet.get(field)) is not int or packet[field] < 0:
            raise ValueError("packet." + field + " must be a non-negative integer")
    return receiver_id, packet["id"]


def _store_event(event, database_path):
    receiver_id, packet_id = validate_receiver_event(event)
    with sqlite3.connect(database_path, timeout=5) as connection:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS receiver_events (
                receiver_id TEXT NOT NULL,
                packet_id TEXT NOT NULL,
                received_at INTEGER NOT NULL,
                event_json TEXT NOT NULL,
                PRIMARY KEY (receiver_id, packet_id)
            )"""
        )
        cursor = connection.execute(
            """INSERT OR IGNORE INTO receiver_events
               (receiver_id, packet_id, received_at, event_json)
               VALUES (?, ?, ?, ?)""",
            (receiver_id, packet_id, event["received_at"],
             json.dumps(event, separators=(",", ":"), allow_nan=False)),
        )
        return cursor.rowcount == 1


class Handler(BaseHTTPRequestHandler):
    server_version = "SmartLifeAI/1.0"

    def _send_json(self, status, data):
        body = json.dumps(data, separators=(",", ":"), allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        token = os.environ.get("SERVER_API_TOKEN", "")
        supplied = self.headers.get("Authorization", "")
        if not token:
            self._send_json(503, {"error": "Server API token is not configured"})
            return False
        expected = "Bearer " + token
        if not hmac.compare_digest(supplied, expected):
            self._send_json(401, {"error": "Unauthorized"})
            return False
        return True

    def do_GET(self):
        if self.path == "/health":
            self._send_json(200, {"status": "ok"})
            return
        if self.path != "/api/traffic":
            self._send_json(404, {"error": "Not found"})
            return
        if not self._authorized():
            return
        try:
            self._send_json(200, get_traffic_packet())
        except (RuntimeError, ValueError, URLError, TimeoutError, OSError, json.JSONDecodeError) as error:
            self.log_error("traffic request failed: %s", error)
            self._send_json(502, {"error": "Traffic data is temporarily unavailable"})

    def do_POST(self):
        if self.path != "/api/receiver":
            self._send_json(404, {"error": "Not found"})
            return
        if not self._authorized():
            return
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
            if content_length <= 0 or content_length > MAX_BODY_BYTES:
                raise ValueError("Invalid request body size")
            event = json.loads(self.rfile.read(content_length).decode("utf-8"))
            inserted = _store_event(event, os.environ.get("EVENTS_DB", "receiver_events.sqlite3"))
            self._send_json(201 if inserted else 200, {
                "status": "stored" if inserted else "duplicate",
                "packet_id": event["packet"]["id"],
            })
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
            self._send_json(400, {"error": str(error)})
        except (sqlite3.Error, OSError) as error:
            self.log_error("receiver event storage failed: %s", error)
            self._send_json(500, {"error": "Could not store receiver event"})


def main():
    host = os.environ.get("SERVER_HOST", "0.0.0.0")
    port = int(os.environ.get("SERVER_PORT", "8080"))
    _required_env("SERVER_API_TOKEN")
    server = ThreadingHTTPServer((host, port), Handler)
    print("SmartLifeAI server listening on %s:%d" % (host, port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
