"""Only submitted boosts with continuous HUD feedback may arm a settings visit."""
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from gauntlet_replay import DailyReplay, word
from ma9_agent.daily_loot import Loot
from ma9_agent.drive_recovery import DriveSession
from ma9_agent.gauntlet_daily_fsm import GauntletObservation, GauntletScreenState
from ma9_agent.gauntlet_drive_settings import pending_review, request_review, review_record
from ma9_agent.gauntlet_guard import Halt
from ma9_agent.mp_observation import FrameReader
from test_gauntlet_drive_settings import ControlScenes


class TouchFeedback(ControlScenes):
    def setUp(self):
        super().setUp()
        self.session([])

    def session(self, scenes):
        self.ui = DailyReplay(scenes)
        self.watch = DriveSession(self.ui, self.root, "多人上", self.ui.capture, self.ui.ocr,
                                  self.ui.sleep, lambda: None)

    def ticks(self, times, *, length=10000, issued=True, gap=False, response=False, controls=None):
        controls = controls or self.watch
        report = {}
        tick = controls.watch(self.ui.capture, None, report)["on_drive_tick"]
        report["buttons"] = "missing"
        counts = dict(nitro_tap=0, nitro_double_tap=0)
        for ms in range(0, length, 100):
            if gap and ms % 2000 in range(100, 900):
                continue
            hit = ms in times
            if hit and issued:
                counts["nitro_tap"] += 1
            reading = NS(accepted_progress=40, hud_liveness=NS(alive=True),
                         hud_snapshot=NS(nitro_fill=.21 if response and ms==300 else .8,
                                         nitro_stage="yellow"))
            tick(ms, reading, NS(nitro_cmd="tap_1" if hit else "none",source="smart_drive"), counts)
        return report

    def race(self, *args, **kwargs):
        report = self.ticks(*args, **kwargs)
        self.watch.settled("长路漫漫")
        return report

    def test_idle_handoff_is_neutral_even_after_a_suspect_race(self):
        self.assertFalse(self.watch.review())
        self.watch.io.nitro_unresponsive = 1
        for report in (self.race([],length=120000), self.race([0],length=90000),
                       self.race([0,2000,4000,6000,8000],issued=False),
                       self.race([0,2000,4000,6000,8000],gap=True),
                       self.race([0,100,200,300,400],length=45000)):
            self.assertLessEqual(report["silent_windows"],1)
            self.assertEqual(report["unresponsive_races"],0)
            self.assertNotIn("blocked",report)
        self.assertFalse(self.watch.review())
        self.assertEqual(self.ui.events,[])
        self.assertFalse((self.root/"debug").exists())

    def test_response_before_idle_still_vetoes_missing_controls(self):
        report = self.race([0,2000,4000,6000,8000],response=True,length=65000)
        self.assertEqual(report["nitro_attempts"],5)
        self.assertEqual(report["nitro_responses"],1)
        self.assertIsNone(pending_review(self.root))

    def return_scenes(self):
        def classify(rows, **kwargs):
            state = GauntletScreenState.HOME_DUEL_CARD if rows[0]["text"]=="多人" else GauntletScreenState.UNKNOWN
            return GauntletObservation(state,"replay")
        self.enterContext(patch("ma9_agent.gauntlet_daily_fsm.observe_gauntlet_screen",classify))
        return [self.scene(key) for key in ("lobby","hub","options","keyboard","touch",
                                            "options","touch","options","hub") for _ in range(2)]

    def test_recheck_only_after_settlement_then_confirm_event_before_clearing(self):
        self.session(self.return_scenes())
        self.assertFalse(self.watch.review())
        report = self.ticks([0,2000,4000])
        self.assertIsNone(pending_review(self.root))
        self.watch.settled("长路漫漫")
        self.assertEqual(report["blocked"],"missing_buttons")
        self.assertTrue(self.watch.review(32919,9000000))
        self.assertEqual(self.ui.clicks.count((518,189)),1)
        self.assertIsNotNone(pending_review(self.root))
        with self.assertRaisesRegex(Halt,"余额"):
            self.watch.returned(32919,8999999)
        self.assertIsNotNone(pending_review(self.root))
        self.watch.returned(32919,9000000)
        self.assertIsNone(pending_review(self.root))
        self.assertFalse(self.watch.review())
        self.race([0,2000,4000])
        with self.assertRaisesRegex(Halt,"再次无响应"):
            self.watch.review()
        self.assertEqual(self.ui.clicks.count((518,189)),1)

    def test_preserves_active_attack_and_never_taps_through_purchase(self):
        self.session(self.return_scenes())
        request_review(self.root,"missing_buttons",resume={"kind":"attack","index":1,"board":{"tickets":0}})
        prior = review_record(self.root)
        self.watch.review()
        self.watch.returned(32919,9000000)
        self.assertEqual(prior,review_record(self.root))
        self.session([self.scene("lobby"), self.scene("lobby",extra=[word("购买")])])
        with self.assertRaises(Halt):
            self.watch.review()
        self.assertEqual(self.ui.clicks,[])
        self.assertEqual(prior,review_record(self.root))

    def test_loot_preserves_payout_and_fuel_order_then_reenters(self):
        self.session(self.return_scenes())
        loot = Loot(self.ui,self.root,self.root)
        loot.reader = FrameReader(self.ui.capture,self.ui.ocr,loot.check)
        loot.navigate, loot.record, loot.read, loot.guard, loot.garage = [Mock() for _ in range(5)]
        loot.prepare_tracks = loot.store_tape = Mock()
        loot.choose = lambda order: order[0]
        loot.verify = Mock(side_effect=[1,3])
        loot.bound_map = {"track":"喧闹铁路"}
        loot.stable_hub_balance = Mock(side_effect=[(32919,8995800),(32919,9000000)])
        loot.amounts = Mock(side_effect=[(32919,8995800),(32919,9000000)])
        loot.settle = Mock(side_effect=[(32919,9000000),(32919,9004200)])
        def drive(strategy):
            self.ticks([0,2000,4000],controls=loot.controls,response=loot.verify.call_count==2)
            loot.tape = loot.controls.tape
            return True
        loot.drive = drive
        with patch("ma9_agent.drive_recovery._EventGuard.wait",lambda guard,delay:guard.check()):
            self.assertTrue(loot.loop(NS(track="自动识别",mode="race",rounds=2)))
        self.assertEqual([c.args[0] for c in loot.verify.call_args_list],["ktm","leaf"])
        self.assertEqual(loot.navigate.call_count,2)
        self.assertEqual(loot.settle.call_count,2)
        self.assertEqual(loot.record.call_args.kwargs["coins"],8400)
        self.assertEqual(self.ui.clicks.count((518,189)),1)
        self.assertIsNone(pending_review(self.root))

    def test_multiplayer_prepares_the_same_event_and_counts_each_start_once(self):
        from ma9_agent.engine.bridge import _BoundedJob, _StatusMirror
        from ma9_agent.engine.chart import Outcome
        from ma9_agent.engine.ledger import BOOKED, Receipt, StartLedger
        from ma9_agent.mp_event_pool import Event

        for job_name, event_label in (("classic", "多人上"), ("series.trial", Event.TRIAL.value),
                                      ("series.weekend", Event.WEEKEND.value)):
            with self.subTest(job_name=job_name):
                ledger = StartLedger(self.root / f"debug/{job_name}/starts.jsonl", lambda: 1000.0)
                mirror = _StatusMirror(self.root / "debug", event_label)
                starts = [0]

                class TwoRoundJob:
                    name = job_name

                    def run(self):
                        idx = starts[0]
                        starts[0] += 1
                        before = (1000, 20000 + idx * 3500)
                        permit = ledger.reserve(job_name, session="s1", before=before)
                        ledger.arm(permit)
                        ledger.advance("pressed")
                        ledger.advance("entered")
                        ledger.advance("finished")
                        ledger.settle(Receipt(job_name, "s1", permit.entry.id, 3500,
                                              (1000, before[1] + 3500), (f"01010{idx}", 1), "result"))
                        return Outcome("finished", "round", "settle", facts={"coins": 3500, "finish_rank": 1})

                bounded = _BoundedJob(TwoRoundJob(), ledger, max_rounds=2, wait_when_parked=False, mirror=mirror)
                self.assertEqual(bounded.run().result, "round")
                self.assertEqual(bounded.run().result, "goal")
                self.assertEqual(bounded.run().result, "goal")
                self.assertEqual(starts[0], 2)
                self.assertEqual(bounded.booked_rounds, 2)
                self.assertEqual([e.phase for e in ledger.entries.values()], [BOOKED, BOOKED])
