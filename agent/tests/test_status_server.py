import json
from pathlib import Path
import sys
from http.client import HTTPConnection
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ma9_agent.status_server import start_server, project


class DashboardTests(unittest.TestCase):
    def test_disabled_and_no_external(self):
        self.assertIsNone(start_server({}, lambda: {}))
        with self.assertRaises(ValueError):
            start_server(dict(enabled=True, host="0.0.0.0"), lambda: {})
        self.assertIsNone(project(dict(matches_completed=2, finish_ranks=[1]))["win_streak"])

    def test_http(self):
        data = dict(phase="race", matches_completed=2, finish_ranks=[3, 1])
        server = start_server(dict(enabled=True, port=0), lambda: data)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = HTTPConnection(*server.server_address, timeout=2)
        self.addCleanup(client.close)
        for endpoint in ("/", "/stats", "/status"):
            client.request("GET", endpoint)
            response = client.getresponse()
            raw = response.read()
            self.assertEqual(response.status, 200)
            if endpoint == "/":
                self.assertNotIn(b"https://", raw)
            elif endpoint == "/stats":
                self.assertEqual(json.loads(raw), data)
            else:
                self.assertEqual(json.loads(raw)["win_streak"], 1)
        client.request("POST", "/stats")
        self.assertEqual(client.getresponse().status, 501)
