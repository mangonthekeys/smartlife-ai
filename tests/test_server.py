import importlib.util
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "smartlife_server", os.path.join(os.path.dirname(__file__), "..", "pi", "server.py")
)
server = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(server)


class ReceiverEventTests(unittest.TestCase):
    def setUp(self):
        self.event = {
            "receiver_id": "node-01",
            "received_at": 1760000000,
            "rssi_dbm": -91,
            "snr_db": 7.5,
            "packet": {
                "v": 1,
                "id": "1760000000",
                "ts": 1760000000,
                "travel_s": 600,
                "normal_s": 420,
                "delay_s": 180,
            },
        }

    def test_validate_accepts_documented_event_shape(self):
        self.assertEqual(
            server.validate_receiver_event(self.event), ("node-01", "1760000000")
        )

    def test_validate_rejects_invalid_receiver_id(self):
        self.event["receiver_id"] = "bad/id"
        with self.assertRaises(ValueError):
            server.validate_receiver_event(self.event)

    def test_validate_rejects_boolean_timestamp(self):
        self.event["received_at"] = True
        with self.assertRaises(ValueError):
            server.validate_receiver_event(self.event)

    def test_store_is_idempotent_for_wifi_and_phone_forwarding(self):
        with tempfile.TemporaryDirectory() as directory:
            database = os.path.join(directory, "events.sqlite3")
            self.assertTrue(server._store_event(self.event, database))
            self.assertFalse(server._store_event(self.event, database))

    def test_google_route_becomes_compact_lora_packet(self):
        response = io.BytesIO(json.dumps({
            "routes": [{"duration": "600s", "staticDuration": "420s"}]
        }).encode("utf-8"))
        with patch.dict(os.environ, {
            "GOOGLE_MAPS_API_KEY": "test-key",
            "ROUTE_ORIGIN_LAT_LNG": "25.5,91.8",
            "ROUTE_DESTINATION_LAT_LNG": "25.6,91.9",
        }), patch.object(server, "urlopen", return_value=response):
            packet = server._fetch_google_route()

        self.assertEqual(packet["travel_s"], 600)
        self.assertEqual(packet["normal_s"], 420)
        self.assertEqual(packet["delay_s"], 180)
        self.assertLessEqual(len(json.dumps(packet, separators=(",", ":")).encode()), 220)


if __name__ == "__main__":
    unittest.main()
