"""Do not leave a menu on sparse frames during MP and daily transitions."""
from types import SimpleNamespace as NS
from unittest import TestCase

from engine_kit import Rig, Screen, spec
from ma9_agent.engine.chart import Press, Wait
from ma9_agent.engine.evidence import Control, Observation, PageRead, Sighting
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.mp_flow import at_lobby_menu
from ma9_agent.engine.nav import make_navigate_state, run_navigate_to


def menu(at, text="", subpage="menu.subpage", **kwargs):
    row = dict(text=text, confidence=.98, box=[1030, 12, 130, 32])
    obs = Observation(round(at*100), at, rows=(row,) if text else (), **kwargs)
    return Sighting(obs, "menu", PageRead(facts={"subpage": subpage}, controls={"返回": Control("返回", (40, 30))}))


class MenuTransitionTests(TestCase):
    def test_each_generic_exit_requires_all_three_thresholds_together(self):
        step = make_navigate_state("approach", "mp.hub", on_target=Wait("arrived")).on["menu"]
        for name, point in (("主页", (1250, 30)), ("返回", (40, 30))):
            with self.subTest(name=name):
                read = PageRead(facts={"subpage": "menu.subpage"}, controls={name: Control(name, point)})
                view = Sighting(Observation(4, 2.1), "menu", read)
                run = NS(watched=1.6, streak=3, inputs=1, last_input_at=0., clock=NS(monotonic=lambda: 2.2))
                self.assertEqual(step(run, view), Wait("confirm_generic_menu"))
                run.streak, run.watched = 4, 1.599
                self.assertEqual(step(run, view), Wait("confirm_generic_menu"))
                run.watched, run.last_input_at = 1.6, .001
                self.assertEqual(step(run, view), Wait("confirm_generic_menu"))
                run.last_input_at = 0.
                self.assertEqual(step(run, view), Press(name, Effect.BACK))

    def test_lobby_uses_capture_span_and_preserves_confirmed_garage_transition(self):
        run = NS(watched=1.6, streak=2, inputs=0, memo=NS(lobby=None),
                 clock=NS(monotonic=lambda: 2.2), last_input_at=0.)
        self.assertIsInstance(at_lobby_menu(run, menu(1.5)), Wait)
        run.streak = 3
        self.assertEqual(at_lobby_menu(run, menu(1.6)), Wait("confirm_generic_menu"))
        run.streak, run.watched = 4, 1.599
        self.assertEqual(at_lobby_menu(run, menu(1.59, ocr_done=5.)), Wait("confirm_generic_menu"))
        run.watched = 1.6
        run.last_input_at = .001
        self.assertEqual(at_lobby_menu(run, menu(1.6)), Wait("confirm_generic_menu"))
        run.last_input_at = 0.
        self.assertIsInstance(at_lobby_menu(run, menu(1.5, ocr_reused=True)), Wait)
        self.assertEqual(at_lobby_menu(run, menu(1.6)), Press("返回", Effect.BACK))
        run.memo.lobby = {"league": "钻石"}
        self.assertEqual(at_lobby_menu(run, menu(1.8)), Wait("entering_garage"))

    def test_forward_hints_and_new_inputs_are_bounded_but_explicit_exits_are_fast(self):
        for target, hint, subpage in (("series", "周末对决", "duel.lobby"),
                                      ("lobby", "系列赛分数", "menu.subpage"),
                                      ("daily.gallery", "精选奖励", "menu.subpage")):
            with self.subTest(target=target):
                step = make_navigate_state("approach", target, on_target=Wait("arrived")).on["menu"]
                run = NS(watched=1.6, streak=2, inputs=1, last_input_at=0., clock=NS(monotonic=lambda: 2.))
                self.assertIsInstance(step(run, menu(.5, "免费包!", "shop.packs")), Wait)
                self.assertEqual(step(run, menu(.5, "传奇商店", "shop.packs")), Press("返回", Effect.BACK))
                run.streak = 3
                self.assertIsInstance(step(run, menu(1., hint, subpage)), Wait)
                run.streak = 4
                self.assertIsInstance(step(run, menu(2., hint, subpage)), Wait)
                run.clock.monotonic = lambda: 2.2
                self.assertEqual(step(run, menu(2.5, hint, subpage)), Press("返回", Effect.BACK))

    def test_three_partial_frames_after_entering_series_do_not_send_home_or_back(self):
        for controls in (("返回",), ("主页", "返回")):
            hub = Screen("hub", buttons=("试驾挑战",))
            slide = Screen("menu", {"subpage": "menu.subpage"}, controls, words=("试驾挑战",))
            series = Screen("series", {"series": "试驾挑战"})
            slides = iter([slide] * 3)

            def current():
                return next(slides, series) if rig.taps else hub

            rig = Rig([spec("hub"), spec("menu"), spec("series")], current)
            self.addCleanup(rig.close)
            outcome = run_navigate_to(rig, "mp.trial_lobby")
            self.assertEqual((outcome.result, rig.taps), ("arrived", ["试驾挑战"]))

    def test_an_unknown_frame_breaks_the_streak_then_a_stable_subpage_can_recover(self):
        sub = Screen("menu", {"subpage": "menu.subpage"}, buttons=("返回",))
        stream = iter([sub, sub, Screen(None), sub, sub, sub])
        attempts = []

        def current():
            if rig.taps:
                return Screen("hub")
            attempts.append(rig.clock.monotonic())
            return next(stream, sub)

        rig = Rig([spec("menu"), spec("hub")], current)
        self.addCleanup(rig.close)
        outcome = run_navigate_to(rig, "mp.hub")
        self.assertEqual((outcome.result, rig.taps), ("arrived", ["返回"]))
        self.assertEqual(len(attempts), 8)
