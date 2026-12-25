import json
import os
from pathlib import Path
import sys
import tempfile
from http.client import HTTPConnection
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ma9_agent.status_server import latest_snapshot, start_local, start_server, project


class DashboardTests(unittest.TestCase):
    def test_disabled_and_no_external(self):
        self.assertIsNone(start_server({}, lambda: {}))
        with self.assertRaises(ValueError):
            start_server(dict(enabled=True, host="0.0.0.0"), lambda: {})
        self.assertIsNone(project(dict(matches_completed=2, finish_ranks=[1]))["win_streak"])

    def test_latest_series_does_not_inherit_old_scores_or_leak_account_fields(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.assertIsNone(start_local(root))
            self.assertEqual(latest_snapshot(root), {})
            def put(name, when, data):
                file = root / name / "mp_status.json"
                file.parent.mkdir(exist_ok=True)
                file.write_text(json.dumps(data), encoding="utf-8")
                os.utime(file, (when, when))
                return file
            put("", 1, dict(matches_completed=42, milestone_score_latest=38001))
            self.assertEqual(project(latest_snapshot(root))["event"], "多人上")
            put("mp_trial", 2, dict(matches_completed=1, workflow_completed=21, series_limit=6000,
                                    milestone_score_latest=5000, blue_tokens_start=12345, session_id="private"))
            put("other", 3, dict(phase="unexpected"))
            display = project(latest_snapshot(root))
            self.assertEqual((display["event"], display["score"], display["total_completed"], display["limit"]),
                             ("试驾挑战", 5000, 21, 6000))
            self.assertNotIn("blue_tokens_start", display)
            self.assertNotIn("session_id", display)
            file = put("mp_weekend", 4, dict(phase="begin", run_goal="持续运行"))
            display = project(latest_snapshot(root))
            self.assertEqual((display["event"], display["score"], display["limit"]), ("周末对决", None, None))
            put("mp_trial", 4, dict(phase="begin"))
            self.assertEqual(latest_snapshot(root), {})
            put("mp_weekend", 5, dict(event_name="试驾挑战"))
            self.assertEqual(latest_snapshot(root), {})
            file.write_bytes(b"{")
            self.assertEqual(latest_snapshot(root), {})

    def test_http(self):
        data = dict(phase="race", matches_completed=2, finish_ranks=[3, 1])
        server = start_server(dict(enabled=True, port=0), lambda: data)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = HTTPConnection(*server.server_address, timeout=2)
        self.addCleanup(client.close)
        for endpoint in ("/", "/stats", "/status", "/api/dashboard"):
            client.request("GET", endpoint)
            response = client.getresponse()
            raw = response.read()
            self.assertEqual(response.status, 200)
            self.assertIn("default-src 'none'", response.getheader("Content-Security-Policy") or "")
            if endpoint == "/":
                self.assertNotIn(b"https://", raw)
                self.assertNotIn(b"http://", raw)
                self.assertIn("复制脱敏诊断摘要".encode("utf-8"), raw)
            elif endpoint == "/stats":
                self.assertEqual(json.loads(raw), data)
            elif endpoint == "/status":
                self.assertEqual(json.loads(raw)["win_streak"], 1)
            else:
                dash = json.loads(raw)
                self.assertTrue(dash["summary"]["zero_spend_verified"])
                self.assertEqual(dash["summary"]["batch_rounds"], 2)
        client.request("GET", "/api/dashboard", headers={"Host": "evil.example.com"})
        self.assertEqual(client.getresponse().status, 403)
        client.close()
        client = HTTPConnection(*server.server_address, timeout=2)
        self.addCleanup(client.close)
        client.request("POST", "/stats")
        self.assertEqual(client.getresponse().status, 501)
