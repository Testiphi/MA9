"""Recorder JSON -> Android bridge -> closed MA9R1 schema -> decoded Strategy v2."""
import json
import unittest

from ma9_agent.android_host_ext import encode_recorded_route_share_json
from ma9_agent.engine.route_recorder import (
    RecordedAction, normalize_recorded_actions, record_to_daily_loot_share, record_to_strategy_v2_share,
)
from ma9_agent.engine.route_share import decode_share_code, encode_share_code


def human(progress, ms, action, **extra):
    return dict(progress=progress, elapsed_ms=ms, action=action, source="human_sampled", **extra)


class HumanRouteExportTests(unittest.TestCase):
    def test_read_only_companion(self):
        import ast
        import inspect
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from ma9_agent.android_host_ext import start_human_route_companion
        from ma9_agent.engine import human_route_companion as companion
        tree = ast.parse(inspect.getsource(companion))
        calls = {getattr(n.func, "attr", getattr(n.func, "id", "")) for n in ast.walk(tree) if isinstance(n, ast.Call)}
        self.assertFalse({c for c in calls if c.startswith(("tap", "swipe", "touch", "inject"))})
        samples = []
        root = Path(__file__).resolve().parents[2]
        session = start_human_route_companion(root, root, "大桥海湾", "喧闹铁路", lambda p, t: samples.append((p, t)))
        def read(frame, **kwargs):
            return SimpleNamespace(raw_progress=frame, confidence=1)
        with patch.object(session.tracker.reader, "read_raw", side_effect=read) as reader:
            self.assertEqual(session.sample(None, 0)["track"], "喧闹铁路")
            session.sample(None, 10, lines=["明珠港口", "东方巴黎"])
            for t, progress in enumerate([0, 3, 1, 90, 5], 20):
                session.sample(progress, t)
            result = session.sample(None, 50000, lines=["比赛结果", "你的用时", "00:48.123"])
            self.assertEqual(result["track_key"], "明珠港口/东方巴黎")
            self.assertEqual(result["lap_time_ms"], 48123)
            self.assertEqual(session.sample(None, 51000), result)
            self.assertEqual(reader.call_count, 8)
            self.assertEqual(samples, [(0, 20), (3, 21), (3, 22), (3, 23), (5, 24), (100, 50000)])

        session = start_human_route_companion(root, root, read_lines=lambda _: ["大桥海湾", "喧闹铁路"])
        with patch.object(session.tracker.reader, "read_raw", side_effect=read):
            for progress in range(0, 101, 5):
                session.sample(progress, 1200 + progress * 500)
            result = session.sample(None, 55000, page="solo_result")
            self.assertEqual(result["track_key"], "大桥海湾/喧闹铁路")
            self.assertEqual((result["lap_time_ms"], result["time_source"]), (50000, "estimated"))

    def test_android_json_roundtrip(self):
        events = [
            human(5, 90, "hold_drift", duration_ms=560),
            human(32, 310, "nitro_yellow"),
            human(34, 780, "tap", target=[640, 180]),
            human(41, 950, "nitro_pair", duration_ms=280),
            human(60, 1600, "double_tap_360", duration_ms=600),
            human(65, 2600, "swipe_left"),
            human(98, 3900, "swipe_right"),
        ]
        result = json.loads(encode_recorded_route_share_json(
            "大桥海湾", "喧闹铁路", json.dumps(events), notes="实车采样",
        ))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["source"], "human_sampled")
        self.assertTrue(result["code"].startswith("MA9R1:"))
        share = decode_share_code(result["code"])
        self.assertEqual(encode_share_code(share.payload), result["code"])
        self.assertEqual(share.payload["meta"]["track_key"], "大桥海湾/喧闹铁路")
        self.assertTrue({"created_at", "display_name", "version", "lap_time_ms", "car_tag"} <= share.payload["meta"].keys())
        strategy = share.payload["strategy"]
        self.assertEqual(strategy["status"], "scouted")
        self.assertEqual(strategy["notes"], "source=human_sampled\n实车采样")
        actions = strategy["actions"]
        self.assertEqual([a["action"] for a in actions], [e["action"] for e in events])
        self.assertEqual([a["progress_gte"] for a in actions], [e["progress"] for e in events])
        self.assertEqual(actions[0]["max_duration_ms"], 560)
        self.assertEqual(actions[2]["target"], [640, 180])
        self.assertEqual(actions[3]["pair_delay_ms"], 280)
        self.assertTrue(all(a["once"] and "elapsed_ms" not in a for a in actions))

    def test_down_time_sort_monotonic_progress_and_target_aware_dedup(self):
        records = [
            human(30, 200, "tap", target=[640, 180]),
            human(40, 120, "nitro_cut"),
            human(30, 250, "tap", target=[640, 180]),
            human(30, 260, "tap", target=[760, 180]),
            human(-2, 20, "swipe_right"),
            human(105, 500, "nitro_yellow"),
        ]
        steps = normalize_recorded_actions(records)
        self.assertEqual([s.progress for s in steps], [0, 40, 40, 40, 100])
        self.assertTrue(all(s.source == "human_sampled" for s in steps))
        self.assertEqual([s.target for s in steps if s.action == "tap"], [(640, 180), (760, 180)])
        self.assertEqual(len(normalize_recorded_actions([
            human(i, i * 150, "nitro_yellow") for i in range(250)
        ])), 200)

    def test_unknown_or_mixed_source_and_invalid_positions_fail_closed(self):
        for bad in (None, "640,180", [0], [1280, 180], [-1, 0], [0, 720], [True, 90], [1.2, 30]):
            with self.subTest(target=bad), self.assertRaises(ValueError):
                record_to_strategy_v2_share("A", "B", [human(5, 90, "tap", target=bad)])
        for extra in (RecordedAction(5, 100, "nitro"), RecordedAction(5, 200, "nitro", source="unknown")):
            with self.assertRaises(ValueError):
                normalize_recorded_actions([human(2, 10, "swipe_right"), extra])
        with self.assertRaises(ValueError):
            record_to_daily_loot_share("A", "B", 1, [human(5, 90, "tap", target=[640, 180])])

    def test_legacy_source_and_explicit_single_source(self):
        for event in (RecordedAction(1, 3, "nitro"), {"action": "nitro", "progress": 1}):
            result = record_to_strategy_v2_share("A", "B", [event])
            self.assertEqual(result["source"], "algo_recorded")
            self.assertEqual(decode_share_code(result["code"]).payload["strategy"]["notes"], "source=algo_recorded")
        result = record_to_daily_loot_share("A", "B", 1, [human(1, 3, "swipe_left")])
        self.assertEqual(result["source"], "human_sampled")
        self.assertEqual(decode_share_code(result["code"]).payload["meta"]["summary"], "source=human_sampled")
