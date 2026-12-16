"""Offline checks for opt-in serial drifts. No device or adapter."""
import unittest

from ma9_agent.race_controller import ScreenState, StrategyV2Controller, TDHudSnapshot
from test_race_strategy_v2 import sample_track_v2


def drift(exit_kind="orange", **options):
    return dict(dict(action="hold_drift", id="bend", progress_gte=8, not_after=18,
                     until_progress_gte=16, max_duration_ms=4500,
                     exit_nitro=exit_kind, post_delay_ms=100), **options)


def point(act, p, end, **extra):
    return dict(dict(action=act, progress_gte=p, not_after=end, id=act), **extra)


def controller(*actions, **options):
    return StrategyV2Controller(sample_track_v2(actions=list(actions)), **options)


class SerialDriftTests(unittest.TestCase):
    def test_timed_hold_has_priority_over_full_bar_idle_and_deadline_guard(self):
        c = controller(drift("sw"), drift_deadline_guard=True)
        ready = TDHudSnapshot(sw_ready=True, nitro_stage="sw_ready", nitro_fill=1.0,
                              in_perfect_blue_zone=True)
        for t, p in [(0,8), (.3,9), (3.6,12), (4,12), (4.45,13)]:
            cmd = c.step(t,p,ready)
            self.assertEqual((cmd.drift_cmd,cmd.nitro_cmd), ("hold","none"))
        for t in (4.5,4.599):
            cmd = c.step(t,13,ready)
            self.assertEqual((cmd.drift_cmd,cmd.nitro_cmd), ("release","none"))
        self.assertEqual(c.step(4.6,13,ready).reasons, ["exit_sw"])
        self.assertEqual(c.step(4.7,13,ready).nitro_cmd, "none")

    def test_unmarked_hold_does_not_let_sw_cut_drift_short(self):
        for delay in (None,0):
            a = drift("sw")
            if delay is None:
                del a["post_delay_ms"]
            else:
                a["post_delay_ms"] = delay
            c = controller(a)
            c.step(0,8)
            cmd = c.step(.25,9,TDHudSnapshot(sw_ready=True))
            self.assertEqual((cmd.drift_cmd, cmd.nitro_cmd), ("hold", "none"))
            self.assertEqual(c.step(1,16,TDHudSnapshot(sw_ready=True)).nitro_cmd, "double_tap")

    def test_full_bar_yields_to_route_retry_and_spin(self):
        ready = TDHudSnapshot(sw_ready=True, nitro_stage="sw_ready", nitro_fill=1)
        for action in ("swipe_left", "swipe_right", "double_tap_360"):
            c = controller(point(action,8,10))
            first = c.step(1,8,ready)
            self.assertIn(action, (first.route_cmd, first.drift_cmd))
            self.assertEqual(first.nitro_cmd, "none")
            self.assertEqual(c.step(1.1,8,ready,route_retry_pending=True).nitro_cmd, "none")
            self.assertEqual(c.step(1.2,9,ready).reasons, ["auto_sw"])

    def test_full_bar_yields_to_drift_and_exit_swipe_in_both_orders(self):
        ready = TDHudSnapshot(sw_ready=True, nitro_stage="sw_ready")
        sw, bend = point("nitro_sw",8,18), drift("sw",post_delay_ms=0)
        for actions in ((sw,bend), (bend,sw)):
            c = controller(*actions,point("swipe_left",16,18))
            for p in (8,10,14):
                cmd = c.step(p/10,p,ready)
                self.assertEqual((cmd.drift_cmd,cmd.nitro_cmd),("hold","none"))
            end = c.step(1.6,16,ready)
            self.assertEqual((end.drift_cmd,end.route_cmd,end.nitro_cmd), ("release","swipe_left","none"))
            self.assertEqual(c.step(1.7,17,ready).reasons, ["nitro_sw:nitro_sw"])

    def test_exit_cannot_be_overwritten_by_followup_swipe_and_tap(self):
        c = controller(drift(),point("swipe_left",12,15),point("nitro_yellow",12,17))
        c.step(0,8)
        cmd = c.step(3.6,12)
        self.assertEqual((cmd.drift_cmd,cmd.route_cmd,cmd.nitro_cmd),("hold","swipe_left","none"))
        self.assertEqual(c.step(4,16).reasons, ["drift_release_progress"])
        self.assertEqual(c.step(4.1,16).nitro_cmd,"double_tap")
        self.assertEqual(c.step(4.459,16).nitro_cmd,"none")
        self.assertEqual(c.step(4.46,16).nitro_cmd,"tap_1")
        self.assertEqual(c.step(4.7,17).nitro_cmd,"none")
        self.assertEqual(c.trace.exceptions,[])

    def test_swipe_before_hold_then_two_separate_doubles(self):
        c = controller(point("swipe_right",8,12), drift(max_duration_ms=1000),
                       point("nitro_orange",9,15))
        first = c.step(0,8)
        self.assertEqual((first.route_cmd,first.drift_cmd),("swipe_right","release"))
        self.assertEqual(c.step(.2,8).drift_cmd,"hold")
        self.assertEqual(c.step(.6,9).nitro_cmd,"none")
        self.assertEqual(c.step(1.2,10).nitro_cmd,"none")
        self.assertEqual(c.step(1.3,10).reasons,["exit_orange"])
        self.assertEqual(c.step(1.66,11).reasons,["nitro_orange:nitro_orange"])
        self.assertEqual(c.step(1.7,11).nitro_cmd,"none")

    def test_expired_action_never_reappears(self):
        c = controller(drift(),point("nitro_yellow",10,10))
        c.step(0,8)
        c.step(.25,10)
        c.step(1,11)
        self.assertEqual(c.step(2,16).nitro_cmd,"none")
        self.assertEqual(c.step(2.1,16).nitro_cmd,"double_tap")
        self.assertEqual(c.step(2.7,16).nitro_cmd,"none")
        self.assertEqual(c._missed_idx,{1})

    def test_slow_car_waits_for_its_lane_before_exit(self):
        c = controller(drift(max_duration_ms=1000),point("swipe_right",16,20,post_delay_ms=211))
        c.step(0,8)
        self.assertEqual(c.step(1,10).nitro_cmd,"none")
        self.assertEqual(c.step(4,11,TDHudSnapshot(sw_ready=True)).nitro_cmd,"none")
        cmd = c.step(5,16)
        self.assertEqual((cmd.route_cmd,cmd.nitro_cmd),("swipe_right","none"))
        self.assertEqual(c.step(5.2,16).nitro_cmd,"none")
        self.assertEqual(c.step(5.211,17).nitro_cmd,"double_tap")

    def test_no_swipe_if_icon_absent_and_no_late_exit(self):
        c = controller(drift(),point("swipe_right",16,20,post_delay_ms=211),wait_for_icons=True)
        c.step(0,8)
        c.step(1,16)
        c.step(1.1,16)
        self.assertIn("drift_exit_expired", c.step(2,17).reasons)
        self.assertEqual(c.step(2.1,18).nitro_cmd,"none")

    def test_no_synthetic_spray_and_no_same_tick_reentry(self):
        c = controller(drift("none"),drift("yellow",id="next",progress_gte=16,until_progress_gte=18))
        c.step(0,8)
        cmd = c.step(2,16)
        self.assertEqual((cmd.drift_cmd,cmd.nitro_cmd),("release","none"))
        self.assertEqual(c.step(2.1,16).drift_cmd,"hold")
        c.step(3,18)
        self.assertEqual(c.step(3.1,18).nitro_cmd,"tap_1")

    def test_blue_exit_is_armed_only_after_release_delay(self):
        c = controller(drift("blue",post_delay_ms=300))
        c.step(0,8)
        c.step(1,16)
        self.assertEqual(c.step(1.2,16).nitro_cmd,"none")
        self.assertEqual(c.step(1.3,16).reasons,["exit_blue_arm"])
        self.assertEqual(c.step(1.5,16,TDHudSnapshot(in_perfect_blue_zone=True)).reasons,
                         ["nitro_blue_lock_visual"])

    def test_rejected_or_lost_progress_releases_without_blind_spray(self):
        for invalid in (None,95):
            c = controller(drift())
            c.step(0,8)
            self.assertEqual(c.step(1,invalid).drift_cmd,"hold")
            self.assertEqual(c.step(4.5,invalid).drift_cmd,"release")
            self.assertEqual(c.step(4.6,10,progress_accepted_now=False).nitro_cmd,"none")
            self.assertEqual(c.step(4.7,11,TDHudSnapshot(hud_alive=False)).nitro_cmd,"none")
            self.assertEqual(c.step(4.8,11).nitro_cmd,"double_tap")
        c = controller(drift())
        c.step(0,8)
        c.step(4.5,12)
        self.assertIn("drift_exit_expired", c.step(5.6,14).reasons)
        self.assertEqual(c.step(5.61,14).nitro_cmd,"none")

    def test_pending_exit_cancelled_on_interrupt_reset_takeover_and_launch(self):
        for kind in ("screen","reset","takeover","launch"):
            c = controller(drift(),enable_aerial_guard=True)
            c.step(0,8)
            icons = TDHudSnapshot(icon_count=2,icon_kinds=("flat_ramp","straight_arrow"),
                                  selected_icon_idx=0)
            c.step(1,16,icons if kind=="launch" else None)
            if kind=="screen":
                c.step(1.01,16,screen=ScreenState.RESULT)
            elif kind=="reset":
                c.reset()
            elif kind=="takeover":
                c.activate_smart_drive_takeover()
            cmd = c.step(1.1,0 if kind=="reset" else 16)
            self.assertNotIn("exit_orange",cmd.reasons)
            self.assertIsNone(c._serial_drift)
            if kind=="launch":
                self.assertIn("aerial_nitro_burst",cmd.reasons)

    def test_deferred_pair_cannot_steal_reserved_exit(self):
        c = controller(point("nitro_pair",5,6,pair_delay_ms=1150),drift(max_duration_ms=1000))
        c.step(0,5)
        c.step(.2,8)
        self.assertEqual(c.step(1.2,10).nitro_cmd,"none")
        self.assertEqual(c.step(1.3,10).nitro_cmd,"double_tap")


class IndustrialRampTests(unittest.TestCase):
    icons = ("nitro_bottle","straight_arrow","flat_ramp")

    def armed(self):
        doc = sample_track_v2(actions=[
            drift(id="mp_13_drift_p59", progress_gte=59, until_progress_gte=63,
                  not_after=65, max_duration_ms=2500),
            point("swipe_right",64,66,id="industrial_second_ramp"),
        ])
        doc['event_id'] = 2232
        c = StrategyV2Controller(doc)
        self.assertTrue(c.needs_route_icons)
        for p in (20,40,59):
            c.step(0,p)
        c.step(2.5,62)
        self.assertEqual(c.step(2.6,62).reasons,["exit_orange"])
        return c

    def sample(self, selected=1, icons=None, alive=True):
        kinds = self.icons if icons is None else icons
        return TDHudSnapshot(icon_count=len(kinds),icon_kinds=kinds,
                             selected_icon_idx=selected,hud_alive=alive)

    def test_one_swipe_after_dwell_without_retries(self):
        for wait in (True,False):
            c = self.armed()
            c.wait_for_icons = wait
            self.assertEqual(c.step(3.85,64,self.sample()).route_cmd,"none")
            self.assertEqual(c.step(4,64,self.sample()).route_cmd,"none")
            self.assertEqual(c.step(4.1,64,self.sample()).route_cmd,"swipe_right")
            for t in (4.4,4.7,5):
                self.assertEqual(c.step(t,65,self.sample()).route_cmd,"none")

    def test_no_blind_swipe_and_no_hop_from_wrong_slot(self):
        for h in (self.sample(0), self.sample(2), self.sample(-1), self.sample(alive=False),
                  self.sample(icons=("straight_arrow","flat_ramp")),
                  self.sample(icons=("nitro_bottle","straight_arrow","barrel_roll")),TDHudSnapshot()):
            c = self.armed()
            for t in (4,4.1,4.2,4.3):
                self.assertEqual(c.step(t,64,h).route_cmd,"none")
            self.assertEqual(c.step(4.6,67,self.sample()).route_cmd,"none")
        c = self.armed()
        c.step(4,64,self.sample(2))
        for t in (4.1,4.2,4.3):
            self.assertEqual(c.step(t,65,self.sample()).route_cmd,"none")

    def test_no_stale_confirmation_or_takeover(self):
        c = self.armed()
        c.step(4,64,self.sample())
        c.step(4.1,64,self.sample(),progress_accepted_now=False)
        self.assertEqual(c.step(4.2,64,self.sample()).route_cmd,"none")
        self.assertEqual(c.step(4.7,64,self.sample()).route_cmd,"none")
        c.note_route_gap(4.71)
        self.assertEqual(c.step(4.8,65,self.sample()).route_cmd,"none")
        c.step(4.81,65,screen=ScreenState.UNKNOWN)
        for time in (4.9,5):
            self.assertEqual(c.step(time,65,self.sample()).route_cmd,"none")
        c = self.armed()
        c.activate_smart_drive_takeover()
        for time in (4,4.1):
            self.assertNotIn("industrial_second_ramp:swipe_right",c.step(time,65,self.sample()).reasons)


if __name__ == "__main__":
    unittest.main()
