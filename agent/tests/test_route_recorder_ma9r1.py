"""Lightweight in-app & TrainingTape route recording -> MA9R1 codec tests (P1-5)."""
from __future__ import annotations

import json
import unittest

from ma9_agent.android_host_ext import encode_recorded_route_share_json
from ma9_agent.engine.route_recorder import (
    RecordedAction,
    normalize_recorded_actions,
    record_to_daily_loot_share,
    record_to_strategy_v2_share,
    tape_events_to_recorded_actions,
)
from ma9_agent.engine.route_share import decode_share_code


class RouteRecorderMa9R1Tests(unittest.TestCase):
    def test_strategy_v2_recording_normalizes_dedups_and_roundtrips_ma9r1(self):
        events = [
            {"progress": 5, "elapsed_ms": 1800, "action": "nitro"},
            {"progress": 5, "elapsed_ms": 1850, "action": "nitro_yellow"},  # jitter dup (<120ms)
            {"progress": 18, "elapsed_ms": 6200, "action": "right"},
            {"progress": 16, "elapsed_ms": 7400, "action": "drift", "duration_ms": 950},  # clamped monotonic to 18
            {"progress": 52, "elapsed_ms": 19100, "action": "sw"},
            {"progress": 88, "elapsed_ms": 34500, "action": "left"},
        ]
        res = record_to_strategy_v2_share("大桥海湾", "喧闹铁路", events, notes="recorded smoke")
        self.assertTrue(res["ok"])
        self.assertTrue(res["code"].startswith("MA9R1:"))
        self.assertEqual(res["action_count"], 5)

        decoded = decode_share_code(res["code"])
        self.assertEqual((decoded.city, decoded.track, decoded.kind), ("大桥海湾", "喧闹铁路", "strategy_v2"))
        # Must remain 'scouted' — never auto-promoted to verified_live without real finish proof!
        self.assertEqual(decoded.payload["strategy"]["status"], "scouted")
        acts = decoded.payload["strategy"]["actions"]
        self.assertEqual([a["action"] for a in acts], ["nitro_yellow", "swipe_right", "hold_drift", "nitro_sw", "swipe_left"])
        self.assertEqual([a["progress_gte"] for a in acts], [5, 18, 18, 52, 88])
        self.assertEqual(acts[2]["max_duration_ms"], 950)

    def test_daily_loot_recording_and_android_json_bridge_roundtrip(self):
        events = [
            {"progress": 6, "elapsed_ms": 2100, "action": "nitro_yellow"},
            {"progress": 33, "elapsed_ms": 11500, "action": "hold_drift", "duration_ms": 820},
            {"progress": 61, "elapsed_ms": 22300, "action": "swipe_right"},
        ]
        res = record_to_daily_loot_share("大桥海湾", "喧闹铁路", 2, events)
        self.assertTrue(res["code"].startswith("MA9R1:"))
        decoded = decode_share_code(res["code"])
        self.assertEqual((decoded.kind, decoded.event_id, decoded.action_count), ("daily_loot", 2, 3))

        bridge_raw = encode_recorded_route_share_json(
            "大桥海湾", "喧闹铁路", json.dumps(events), kind="strategy_v2", notes="android-test"
        )
        bridge_doc = json.loads(bridge_raw)
        self.assertTrue(bridge_doc["ok"])
        self.assertTrue(bridge_doc["code"].startswith("MA9R1:"))
        self.assertEqual(decode_share_code(bridge_doc["code"]).action_count, 3)

    def test_tape_rows_extract_valid_actions_and_reject_invalid_or_empty_inputs(self):
        tape_rows = [
            {"progress": 3, "ms": 1200, "command": "noop"},
            {"progress": 10, "ms": 4000, "command": "nitro_blue"},
            {"progress": 42, "ms": 15200, "command": "swipe_left"},
        ]
        extracted = tape_events_to_recorded_actions(tape_rows)
        self.assertEqual([e.action for e in extracted], ["nitro_blue", "swipe_left"])

        with self.assertRaises(ValueError):
            normalize_recorded_actions([])
        with self.assertRaises(ValueError):
            normalize_recorded_actions([RecordedAction(10, 1000.0, "exec_shell")])
        bad = json.loads(encode_recorded_route_share_json("A", "B", "[]"))
        self.assertFalse(bad["ok"])

    def test_android_bridge_and_td_race_adapter_live_recorder_hooks(self):
        from types import SimpleNamespace
        from ma9_agent.android_host_ext import bind_bridge_runtime_hooks
        from ma9_agent.td_race_adapter import _emit_recorder_event, _emit_recorder_start

        started: list[tuple[str, str]] = []
        recorded: list[tuple[int, str, int]] = []
        bridge = SimpleNamespace(
            onRaceStart=lambda c, t: started.append((c, t)),
            onRaceAction=lambda p, a, d: recorded.append((p, a, d)),
        )
        session = SimpleNamespace(context=SimpleNamespace())
        bind_bridge_runtime_hooks(session, bridge, "daily_loot", ())

        _emit_recorder_start(session.context, {"city": "大桥海湾", "track": "喧闹铁路"})
        _emit_recorder_event(session.context, "RL", 12)
        _emit_recorder_event(session.context, "N1", 25)
        _emit_recorder_event(session.context, "D+", 40, 800)
        _emit_recorder_event(session.context, "D-", 45)  # ignored non-start release marker
        _emit_recorder_event(session.context, "N2", 68)
        _emit_recorder_event(session.context, "TK", 70)  # ignored internal takeover marker

        self.assertEqual(started, [("大桥海湾", "喧闹铁路")])
        self.assertEqual(
            recorded,
            [(12, "swipe_left", 0), (25, "nitro_yellow", 0), (40, "hold_drift", 800), (68, "nitro_sw", 0)],
        )


if __name__ == "__main__":
    unittest.main()
