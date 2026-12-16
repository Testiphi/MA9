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
        from ma9_agent import mp_runtime as mp
        from test_mp_event_runtime import Event, EventRuntimeTests, LIMITS
        from test_mp_reliability import Reliability, INTRO
        original = mp.run_mp_repeatable_loop

        def replay_loop(*args, **opts):
            runner = opts.pop("race_runner_fn")
            opts["record_race_tape"] = False
            # Substitute only the TD loop. The actual prepare, settle, milestone,
            # journal, settings and per-event budget paths still run.
            def simulate_drive(context, doc, **drive):
                drive["on_enter"]()
                runs.append(doc)
                self.watch.report["buttons"] = "missing"
                for ms in range(0,6000,100):
                    taps = (0,2000,4000) if len(runs)==1 else ()
                    drive["on_drive_tick"](ms, NS(accepted_progress=38,hud_liveness=NS(alive=True),
                        hud_snapshot=NS(nitro_fill=.69,nitro_stage="yellow")),
                        NS(nitro_cmd="tap_1" if ms in taps else "none"),
                        dict(nitro_tap=sum(ms>=t for t in taps),nitro_double_tap=0))
                return runner(context,doc,None)
            if event is None:
                ocr = opts["ocr_fn"]
                def with_coins(context, frame, roi):
                    return ocr(context,frame,roi) + ([word("22,345+",(885,12,90,30))] if frame is INTRO else [])
                opts["ocr_fn"] = with_coins
            with patch.object(mp,"run_td_strategy_race",side_effect=simulate_drive):
                return original(*args,**opts)

        Reliability.setUpClass()
        for event in (None, Event.TRIAL, Event.WEEKEND):
            with self.subTest(event=event):
                runs = []
                pages = self.return_scenes()
                for scene in pages:
                    scene.blue = 31465 if event is None else 1234
                    scene.coins = 22345
                self.session(pages)
                fixture = Reliability() if event is None else EventRuntimeTests()
                fixture.setUp()
                try:
                    with patch.object(mp,"run_mp_repeatable_loop",side_effect=replay_loop), \
                            patch("ma9_agent.drive_recovery.DriveSession",return_value=self.watch):
                        if event is None:
                            report = fixture.simulate(["ok","ok"],target=2)
                        else:
                            report,_ = fixture.replay(event,scores=iter([100,LIMITS[event]]))
                finally:
                    fixture.doCleanups()
                self.assertEqual(report["stats"]["start_operations"],2,report["status"])
                self.assertEqual(report["completed_rounds"],2)
                self.assertEqual(report["rounds"][0]["drive_check"]["blocked"],"missing_buttons")
                self.assertTrue(report["rounds"][1]["review_touch_controls"])
                self.assertEqual(report["rounds"][1]["drive_check"]["nitro_attempts"],0)
                self.assertEqual(self.ui.clicks.count((518,189)),1)
                self.assertIsNone(pending_review(self.root))
