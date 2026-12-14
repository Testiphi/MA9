import unittest

from ma9_agent.race_controller import StrategyV2Controller, TDHudSnapshot
from test_race_strategy_v2 import sample_track_v2


def control(*actions, **options):
    hold = dict(action="hold_drift", id="drift", progress_gte=10, not_after=12,
                until_progress_gte=12, max_duration_ms=1000, exit_nitro="sw")
    return StrategyV2Controller(sample_track_v2(actions=[hold, *actions]), **options)


def spray(kind, p=11):
    return dict(action=kind, id="spray", progress_gte=p, not_after=p)


class DriftGuards(unittest.TestCase):
    def ramp(self, enabled, p=11, delay=.2):
        c = control(late_drift_guard=enabled, enable_aerial_guard=True)
        c.step(0, 6, TDHudSnapshot(icon_count=2, icon_kinds=("flat_ramp", "straight_arrow"),
                                   selected_icon_idx=0))
        c.step(.1, 7, TDHudSnapshot())
        return c, c.step(2.7 + delay, p, TDHudSnapshot())

    def test_late_brake_only(self):
        baseline, cmd = self.ramp(False)
        self.assertEqual(cmd.drift_cmd, "hold")
        self.assertFalse(baseline.drift_candidates[0]["applied"])
        c, cmd = self.ramp(True)
        self.assertEqual(cmd.drift_cmd, "release")
        self.assertEqual(c.summary_stats()["fired_actions"], 0)
        self.assertEqual(c.step(3, 12, TDHudSnapshot()).nitro_cmd, "double_tap")
        self.assertEqual(c.step(3.1, 13, TDHudSnapshot()).nitro_cmd, "none")
        c.reset()
        self.assertFalse(c.drift_candidates)

    def test_boundaries(self):
        for p, delay in [(10, .1), (12, .1), (11, .201)]:
            self.assertEqual(self.ramp(True, p, delay)[1].drift_cmd, "hold")
        self.assertEqual(self.ramp(True, 11, -.01)[1].drift_cmd, "release")

    def test_low_fill(self):
        for kind in ("nitro_yellow", "nitro_orange"):
            for wait in (False, True):
                for fill, enabled in [(.049, True), (.05, True), (.02, False)]:
                    c = control(spray(kind), low_fill_drift_guard=enabled, wait_for_icons=wait)
                    c.step(0, 10, TDHudSnapshot())
                    cmd = c.step(.4, 11, TDHudSnapshot(nitro_fill=fill))
                    self.assertEqual(cmd.nitro_cmd == "none", enabled and fill < .05)
                    self.assertEqual(cmd.drift_cmd, "hold")
                    self.assertEqual(c.step(.8, 12, TDHudSnapshot()).nitro_cmd, "double_tap")

    def test_preserve_entry_exit_and_missing_hud(self):
        for p in (10, 11, 12):
            c = control(spray("nitro_yellow", p), low_fill_drift_guard=True)
            for progress in range(10, p + 1):
                c.step((progress - 10) * .4, progress, None if p == 11 and progress == 11 else TDHudSnapshot())
            self.assertFalse(c.drift_candidates)

    def test_route_combination_in_both_orders(self):
        left = dict(action="swipe_left", id="left", progress_gte=11, not_after=11)
        yellow = spray("nitro_yellow")
        for actions in ((left, yellow), (yellow, left)):
            c = control(*actions, low_fill_drift_guard=True)
            c.step(0, 10, TDHudSnapshot())
            cmd = c.step(.4, 11, TDHudSnapshot(nitro_fill=.02))
            self.assertEqual((cmd.route_cmd, cmd.nitro_cmd), ("swipe_left", "tap_1"))
            self.assertFalse(c.drift_candidates)

    def test_deadline(self):
        for enabled in (True, False):
            c = control(drift_deadline_guard=enabled)
            for t in (0, .5, .95):
                cmd = c.step(t, 10 if t == 0 else 11, TDHudSnapshot())
            self.assertEqual(cmd.drift_cmd, "release" if enabled else "hold")
            self.assertEqual(cmd.nitro_cmd, "double_tap" if enabled else "none")
            self.assertEqual(c.step(1.4, 12, TDHudSnapshot()).nitro_cmd, "none" if enabled else "double_tap")

    def test_no_early_release(self):
        for case in ("pending", "gap", "takeover", "fast", "stale", "early", "no_progress"):
            c = control(*([spray("nitro_yellow", 12)] if case == "pending" else []), drift_deadline_guard=True)
            c.step(0, 10, TDHudSnapshot())
            c.step({"fast": .8, "stale": .05}.get(case, .5), 10, TDHudSnapshot())
            if case == "gap":
                c.note_route_gap(.7)
            if case == "takeover":
                c.activate_smart_drive_takeover()
            c.step(.949 if case == "early" else .95, 10 if case == "no_progress" else 11, TDHudSnapshot())
            self.assertFalse(c.drift_candidates, case)
