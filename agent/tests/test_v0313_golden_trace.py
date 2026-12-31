"""Captured HUDs, simulated viewports and hostile payment overlays."""
import unittest

from tools.golden_trace import frames, load_manifest, replay, run_shadow_diff


class GoldenTraceTests(unittest.TestCase):
    def test_frame_contracts(self):
        cases = load_manifest()
        self.assertTrue({(1600, 900), (3040, 1904), (1280, 800), (1576, 720)}
                        <= {tuple(c["size"]) for c in cases})
        self.assertTrue(any(c.get("safe_left", 0) > 0 for c in cases))
        self.assertGreaterEqual(sum(bool(c.get("red_team")) for c in cases), 4)
        for case in cases:
            with self.subTest(trace=case["id"]):
                observed = replay(frames(case))
                self.assertEqual(observed, tuple(case["expected"]))
                if case.get("red_team"):
                    self.assertNotEqual(observed[1], "CLEAR")
                    self.assertEqual(observed[2:], ("HOLD", "IDLE"))

    def test_shadow_reports_even_shared_unsafe_behavior(self):
        case = next(c for c in load_manifest() if c.get("red_team"))
        def safe(seq):
            return "purchase", "DIALOG", "HOLD", "IDLE"

        def unsafe(seq):
            return "purchase", "CLEAR", "确认", "booked"

        diff = run_shadow_diff(unsafe, safe, [case])
        self.assertEqual(diff["regressions"], [case["id"]])
        self.assertEqual(len(diff["differences"]), 1)
        shared = run_shadow_diff(unsafe, unsafe, [case])
        self.assertEqual(shared["differences"], [])
        self.assertEqual(shared["regressions"], [case["id"]])
