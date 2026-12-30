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
