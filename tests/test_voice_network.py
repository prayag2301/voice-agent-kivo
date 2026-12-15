import base64
import hmac
import json
import os
import unittest
from unittest.mock import patch

from app.main import voice_network


class RelayCredentialsTest(unittest.TestCase):
    def test_browser_receives_an_expiring_signed_relay_credential(self):
        relay = "turns:relay.example.test:443?transport=tcp"
        with patch.dict(os.environ, VOICE_TURN_TLS_URL=relay, VOICE_TURN_SECRET="example"), patch("app.main.time.time", return_value=100):
            response = voice_network()
        network = json.loads(response.body)
        server, = network["iceServers"]
        self.assertEqual(network["iceTransportPolicy"], "relay")
        self.assertEqual(server["urls"], relay)
        self.assertEqual(server["username"].split(":")[0], "3700")
        expected = hmac.digest(b"example", server["username"].encode(), "sha1")
        self.assertEqual(base64.b64decode(server["credential"]), expected)
        self.assertEqual(response.headers["cache-control"], "no-store")
