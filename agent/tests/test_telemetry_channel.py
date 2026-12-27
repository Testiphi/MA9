"""No live requests. Exercise the actual daemon, local files and v2 packet projection."""
import ast
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from ma9_agent.android_host_ext import experience_mode
from ma9_agent.engine import telemetry_channel as channel
from ma9_agent.engine.resource_pack import build_override_pack, install_override_pack
from ma9_agent.mp_stats import RaceTapeRecord

ROOT = Path(__file__).resolve().parents[2]
SECRET = "PrivatePlayer9999"
CAR = "car_8c010e6779476e49"


def tape():
    return RaceTapeRecord(2, SECRET, "classic", SECRET, 1738, 3, True, SECRET, SECRET, True, SECRET,
                          99, 10, 0, 32.5, 1, "00:31.567", {SECRET: 1}, "finished_race",
                          car_name="KTM X-Bow GTX", track_raw_ocr=SECRET, fallback_takeover=True,
                          planned_actions=10, control_events=[[0, SECRET]], stop_reason=SECRET)


class TelemetryTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "telemetry/outbox.jsonl"
        net = patch.object(channel, "build_opener")
        self.opener = net.start()
        self.addCleanup(net.stop)
        self.addCleanup(channel._QUEUE.join)
        self.send = self.opener.return_value.open

    def posted(self):
        channel._QUEUE.join()
        req = self.send.call_args.args[0]
        self.assertEqual(self.send.call_args.kwargs, {"timeout": 5})
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("Content-encoding"), "gzip")
        self.assertIsInstance(self.opener.call_args.args[0], channel._NoRedirect)
        raw = gzip.decompress(req.data)
        self.assertNotIn(SECRET.encode(), raw)
        self.assertNotIn(SECRET.encode(), self.path.read_bytes())
        self.assertEqual(json.loads(self.path.read_bytes().splitlines()[-1]), json.loads(raw))
        self.assertEqual(json.loads(raw)["schema"], "ma9-telemetry-envelope-v1")
        return json.loads(raw)

    def alert(self):
        return channel.enqueue_abnormal(self.root, task="daily.loot", stage="choose", reason="timeout/"+SECRET)

    def test_default_and_malformed_consent_do_nothing(self):
        self.assertEqual(channel.settings(self.root), {"mode": "off", "enabled": False, "endpoint_url": channel.DEFAULT_URL})
        for cfg in (None, "{", '[]', '{"mode":"both"}', '{"enabled":1,"mode":"both"}',
                    '{"enabled":true,"mode":"unsupported"}', '{"enabled":true,"mode":[]}'):
            if cfg is not None:
                (self.root/"config").mkdir(exist_ok=True)
                (self.root/"config/telemetry.json").write_text(cfg)
            self.assertFalse(self.alert())
            self.assertFalse(channel.enqueue_race_tape(self.root, tape()))
        self.opener.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_android_switch_persists_and_disabling_drops_pending_work(self):
        self.assertEqual(experience_mode(self.root), "off")
        self.assertEqual(experience_mode(self.root, "both"), "both")
        self.assertEqual(experience_mode(self.root), "both")
        entered, release = Event(), Event()
        self.send.side_effect = lambda *a, **k: (entered.set(), release.wait(3), 0)[-1]
        try:
            self.assertTrue(self.alert())
            self.assertTrue(entered.wait(2))
            self.assertTrue(channel._worker.daemon)
            self.assertTrue(self.alert())
            self.assertEqual(experience_mode(self.root, "off"), "off")
        finally:
            release.set()
        channel._QUEUE.join()
        self.assertEqual(self.send.call_count, 1)
        self.assertFalse(json.loads((self.root/"config/telemetry.json").read_bytes())["enabled"])

    def test_allowlisted_snapshot_and_geometry_from_terminal_host(self):
        channel.configure(self.root, "abnormal")
        self.assertFalse(channel.enqueue_race_tape(self.root, tape()))
        trace = channel.Trace()
        trace.note("stage_result", dict(stage="viewport", canvas_width=1600, canvas_height=720, safe_left=78, safe_right=4))
        trace.note("state", dict(name="choose"))
        for i in range(24):
            trace.note("stage_result", dict(page="loot_garage", stage="page", elapsed_ms=i, nickname=SECRET, coins=42094))
        trace.note(SECRET, dict(name=SECRET))
        rows = [dict(text=s, box=[380, 340, 75, 30]) for s in ("继续", SECRET, "余额42094", "UID", "昵称", "账号")]
        rows += [dict(text="比赛", box=[1230, 13, 52, 27])]
        host = SimpleNamespace(data_root=self.root, journal=SimpleNamespace(trace=trace),
                               gateway=SimpleNamespace(tracker=SimpleNamespace(last=SimpleNamespace(obs=SimpleNamespace(rows=rows)))))
        channel.stopped(host, "daily.loot", SimpleNamespace(reason="unknown_page:"+SECRET))
        item = self.posted()
        self.assertEqual(item["kind"], "abnormal_snapshot")
        data = item["payload"]
        self.assertEqual((data["task"], data["stage"], data["reason"]), ("daily.loot", "choose", "unknown_page"))
        self.assertEqual(data["geometry"]["safe_inset_left"], 78)
        self.assertEqual([e["elapsed_ms"] for e in data["engine_journal"]], list(range(4, 24)))
        self.assertEqual(data["ocr_boxes"], rows[:1])
        self.assertNotIn("42094", json.dumps(item))
        self.assertIsNone(data["screenshot"])
        self.assertEqual(data["blackout"], [0, 0, 1600, 144])

    def test_v2_and_live_receipts_retain_only_catalog_identity_performance_and_takeover(self):
        channel.configure(self.root, "both")
        self.assertTrue(self.alert())
        cat = ROOT/"data/generated/vehicle_catalog.json"
        self.assertTrue(channel.enqueue_race_tape(self.root, tape(), catalog=cat))
        item = self.posted()
        self.assertEqual(item["kind"], "race_tape")
        data = item["payload"]
        self.assertEqual(data["schema"], "ma9-race-tape-v2")
        self.assertEqual(data["car"], {"vehicle_id": CAR})
        self.assertTrue(data["strategy"]["takeover"])
        self.assertEqual(data["result"]["time_ms"], 31567)
        trace = channel.Trace()
        trace.note("route_bound", dict(event_id=25))
        trace.note("race", dict(fired=10, progress=100, takeover=True))
        host = SimpleNamespace(root=ROOT, data_root=self.root, journal=SimpleNamespace(trace=trace))
        channel.settled(host, "daily.loot", dict(selection=dict(vehicle_id=CAR, nickname=SECRET),
                        race_time="00:31:456", coins=42094, before=[42094, 100000]))
        result = self.posted()["payload"]
        self.assertEqual(result["result"]["time_ms"], 31456)
        self.assertEqual(result["track"]["event_id"], 25)
        self.assertEqual(result["car"]["vehicle_id"], CAR)
        self.assertEqual(result["strategy"]["fired"], 10)
        self.assertFalse(channel.race_tape(tape(), vehicle_id=SECRET)["payload"]["car"])

    def test_active_rule_pack_supplies_an_address_but_never_consent(self):
        def install(url):
            pack = self.root/"rules.ma9p"
            raw = json.dumps(dict(endpoint_url=url, enabled=True, mode="both")).encode()
            build_override_pack({"data/generated/telemetry.json": raw}, pack, pack_version="1")
            install_override_pack(pack, self.root)
        install("https://example.org/v1/")
        self.assertFalse(self.alert())
        channel.configure(self.root, "abnormal")
        self.alert()
        self.posted()
        self.assertEqual(self.send.call_args.args[0].full_url, "https://example.org/v1/")
        install("http://127.0.0.1/")
        self.alert()
        channel._QUEUE.join()
        self.assertEqual(self.send.call_count, 1)
        self.assertFalse(channel.enqueue_race_tape(self.root, tape()))

    def test_private_targets_and_redirects_cannot_receive_a_second_post(self):
        for url in ("http://example.org/report", "https://127.0.0.1/report", "https://user@example.org/"):
            with self.assertRaises(ValueError):
                channel.configure(self.root, "both", url)
        self.assertFalse(self.alert())
        self.opener.assert_not_called()
        channel.configure(self.root, "both")
        self.assertTrue(channel.enqueue_race_tape(self.root, tape()))
        self.assertEqual(self.posted()["payload"]["car"], {"vehicle_id": CAR})
        handler = self.opener.call_args.args[0]
        for code in (301, 302, 303, 307, 308):
            with self.assertRaises(HTTPError) as raised:
                handler.redirect_request(self.send.call_args.args[0], None, code, "", {}, "https://other.example/")
            raised.exception.close()
        self.assertEqual(self.send.call_count, 1)

    def test_offline_http_errors_and_bounded_recent_complete_lines(self):
        channel.configure(self.root, "abnormal")
        for err in (HTTPError("https://example.org/", 404, "", {}, None),
                    HTTPError("https://example.org/", 503, "", {}, None), URLError("offline"), TimeoutError()):
            self.send.side_effect = err
            self.assertTrue(self.alert())
            self.posted()
        self.assertTrue(channel._worker.is_alive())
        self.path.write_bytes((b'{"old":true}\n' * 48000))
        self.alert()
        self.posted()
        self.assertLessEqual(self.path.stat().st_size, 512*1024)
        self.assertTrue(all(json.loads(row) for row in self.path.read_bytes().splitlines()))
        self.assertEqual(json.loads(self.path.read_bytes().splitlines()[0]), {"old": True})

    def test_module_limits(self):
        src = Path(channel.__file__).read_text(encoding="utf-8")
        self.assertLessEqual(len(src.splitlines()), 220)
        for node in ast.walk(ast.parse(src, feature_version=(3, 10))):
            if isinstance(node, ast.FunctionDef):
                self.assertLessEqual(node.end_lineno-node.lineno+1, 80)
