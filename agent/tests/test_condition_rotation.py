"""Full event identities, two different selection paths, and no manufactured race evidence."""
from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from engine_kit import Rig, Screen, car, spec
from ma9_agent.engine.car_picker import CardReader, PickerResult, PickerStatus
from ma9_agent.engine.condition_rotation import ConditionRotation, DEBUT, TRIAL, event_title
from ma9_agent.engine.daily_condition_parser import ConditionCard
from ma9_agent.engine.daily_event_flow import ConditionEventJob
from ma9_agent.engine.evidence import Car, Observation
from ma9_agent.engine.gallery_navigation import GallerySweep
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Drive


class Carousel:
    def __init__(self, keyword=""):
        self.condition_rotation = ConditionRotation(set(), set(), keyword)
        self._sweep, self._inspected_tiles = GallerySweep(), []
        self.title = TRIAL
        self.page = "condition_event_hub"
        self.done, self.empty = set(), set()
        self.entered, self.starts, self.plans = [], [], []
        pages = DEFAULT_REGISTRY.catalog_for(("daily.condition",)).pages.values()
        self.rig = Rig([spec(p.name, modal=p.modal, hazard=p.hazard) for p in pages], self.screen, self.tap)
        self.job = ConditionEventJob(self.rig.gateway, self.rig.clock, self, target_keyword=keyword or None,
                                     journal=self.rig.journal)

    def screen(self):
        if self.page == "condition_event_hub":
            card = (ConditionCard("打破比赛用时纪录:01:14", int(self.title in self.done), 1, "timed")
                    if self.title == TRIAL else ConditionCard("完美氮气:5", int(self.title in self.done), 1, "perfect"))
            return Screen(self.page, dict(title=self.title, cards=(card,), ticket_cost=2, tickets=8),
                          buttons=("比赛#选车", "返回"))
        if self.page == "detail":
            return car((None, None), "规定车辆" if self.title == TRIAL else "车辆性能",
                       buttons=("开始#票券发车", "返回"), price=2, tickets=8, score=3921, fuel=4, tank=4)
        if self.page == "solo_result":
            return Screen(self.page, buttons=("继续",))
        return Screen(self.page, buttons=("返回",))

    def tap(self, x, _):
        if self.page == "condition_event_hub":
            if x != 100:
                self.page = "daily_gallery"
            else:
                self.page = "detail" if self.title == TRIAL else "daily_event_garage"
        elif self.page == "daily_event_garage":
            self.page = "condition_event_hub"
        elif self.page == "detail":
            if x == 100:
                self.starts.append(self.title)
                self.page = "race"
            else:
                self.page = "condition_event_hub"
        elif self.page == "solo_result":
            self.page = "condition_event_hub"
        return True

    def seek_gallery(self):
        for title in (TRIAL, DEBUT):
            if self.condition_rotation.accepts(title):
                self.title, self.page = title, "condition_event_hub"
                self.entered.append(title)
                return True
        self._sweep.complete = True
        return False

    def choose(self, run, plan):
        if self.title in self.empty:
            return PickerResult(PickerStatus.EMPTY, "no_car_with_fuel")
        self.page = "detail"
        return PickerResult(PickerStatus.READY, car=Car(None, 3921, 4, 4), facts={"vehicle_title": "LEGO"})

    def drive(self, entered, *, joining, plan):
        entered()
        self.plans.append(plan)
        self.page = "solo_result"
        return Drive.FINISHED


class RotationTests(unittest.TestCase):
    def test_clipped_refill_line_cannot_replace_or_change_a_left_aligned_title(self):
        from ma9_agent.engine.daily_condition_parser import read_header_text

        def word(name, box):
            return dict(text=name, box=box, confidence=.96)

        def title(*rows):
            return event_title(read_header_text(rows, (35, 112, 980, 178), left_aligned=True))

        timer = [word("补允", (829, 108, 40, 15)), word("C02分2", (904, 108, 78, 17))]
        lead = word("LEGO TECHNIC BUGATI CHIRON PUR SPORT:", (53, 139, 610, 33))
        self.assertEqual(title(*timer), "")
        self.assertEqual(title(*timer, lead), "")
        for suffix, expected in (("试驾赛事", TRIAL), ("惊艳亮相", DEBUT)):
            end = word(suffix, (663, 136, 112, 32))
            self.assertEqual(title(*timer, end, lead), expected)
            self.assertEqual(title(*timer, end), "")
            self.assertEqual(title(*timer, lead, end, word("排名赛", (787, 140, 91, 32))), "")

    def case(self, keyword=""):
        # The virtual rig supplies semantic screens. The recorded test uses the full modal detector.
        modal = patch("ma9_agent.engine.condition_rotation.navigation_blocked", return_value=False)
        modal.start()
        self.addCleanup(modal.stop)
        c = Carousel(keyword)
        self.addCleanup(c.rig.close)
        return c

    def test_trial_and_debut_get_separate_rounds_and_separate_plans(self):
        c = self.case()
        for _ in range(2):
            result = c.job.run()
            self.assertEqual(result.result, "round", (result, c.rig.events[-6:]))
        self.assertEqual(c.starts, [TRIAL, DEBUT])
        self.assertFalse(c.condition_rotation.completed)
        self.assertIsNot(c.plans[0], c.plans[1])
        self.assertTrue(all(not p.preserve_speed and not p.stunt_targets for p in c.plans))
        self.assertEqual(c.rig.ledger.income()["daily.condition"][0], 2)
        self.assertFalse(c.rig.ledger.in_flight)

    def test_selection_waits_for_a_fresh_stable_price_after_a_pulse(self):
        c = self.case()
        original = c.screen
        count = 0

        def pulsing():
            nonlocal count
            frame = original()
            if frame.page != "detail":
                return frame
            count += 1
            # First two frames establish the prescribed car. Then the price blinks
            # and the optional score drops out of the following observation.
            if count == 3:
                return replace(frame, facts=dict(frame.facts, price=None), buttons=("返回",))
            if count == 4:
                return replace(frame, facts=dict(frame.facts, score=None))
            return frame

        c.rig.screen = pulsing
        self.assertEqual(c.job.run().result, "round", c.rig.events[-5:])
        self.assertGreaterEqual(count, 5)
        self.assertEqual(c.starts, [TRIAL])

    def test_completed_and_empty_skip_to_the_other_and_never_duplicate(self):
        c = self.case()
        c.done.add(TRIAL)
        c.empty.add(DEBUT)
        out = c.job.run()
        self.assertEqual(out.result, "empty", (out, c.rig.events[-6:]))
        self.assertEqual(c.condition_rotation.completed, {TRIAL})
        self.assertEqual(c.condition_rotation.exhausted, {DEBUT})
        self.assertEqual(c.entered, [DEBUT])
        self.assertFalse(c.starts)
        self.assertFalse(c.rig.ledger.entries)

    def test_filter_suppresses_the_other_card_and_ends_on_its_own_goal(self):
        c = self.case("惊艳亮相")
        self.assertEqual(c.job.run().result, "round")
        c.done.add(DEBUT)
        self.assertEqual(c.job.run().result, "goal")
        self.assertEqual(c.starts, [DEBUT])
        self.assertEqual(c.entered, [DEBUT])
        self.assertNotIn(TRIAL, c.condition_rotation.completed)

    def test_shared_prefix_is_not_a_title_and_never_authorizes_the_ranked_event(self):
        base = TRIAL.split(":")[0]
        self.assertEqual(event_title(base), "")
        self.assertEqual(event_title(base + ":巅峰赛"), "")
        self.assertEqual(event_title("LEGO TECHNIC BUGATTI CHIRON PUR SPORT： 试驾赛事"), TRIAL)
        self.assertNotEqual(TRIAL, DEBUT)
        rot = ConditionRotation({TRIAL}, set())
        self.assertFalse(rot.record(NS(event_identity=DEBUT), NS(kind="finished", result="empty",
                                                                 facts={"reason": "insufficient_tickets"})))
        self.assertNotIn(DEBUT, rot.exhausted)

    def test_empty_lego_card_does_not_retire_the_regular_car_on_a_later_panel(self):
        from ma9_agent.engine.daily_condition_parser import plan_condition_round

        lego = "LEGO Technic Bugatti Chiron Pur Sport"
        regular = "Bugatti Chiron Pur Sport"
        cards = [ConditionCard("目标"+str(i), 0, 1, "car_timed", False, title, "01:10")
                 for i, title in enumerate((lego, lego, regular))]
        rotation = ConditionRotation(set(), set(), "惊艳亮相")
        memo = NS(event_identity=DEBUT, board_visible=True, plan=plan_condition_round(cards[:2]))
        self.assertFalse(memo.plan.general_pending)
        exhausted = NS(kind="finished", result="empty", facts={"reason": "no_car_with_fuel"})
        self.assertTrue(rotation.record(memo, exhausted))
        self.assertNotIn(DEBUT, rotation.exhausted)
        active = plan_condition_round(rotation.available(DEBUT, cards))
        self.assertEqual(active.priority_cars, (regular,))
        self.assertEqual(rotation.available(TRIAL, cards), tuple(cards))
        exhausted.facts["reason"] = "all_matching_cars_drained"
        self.assertFalse(rotation.record(memo, exhausted))
        self.assertEqual(rotation.exhausted, {DEBUT})

    def test_perfect_goal_gets_blue_opportunities_without_changing_shared_routes_or_steering(self):
        import json
        from copy import deepcopy
        from ma9_agent.engine.daily_condition_parser import adapt_condition_strategy, plan_condition_round

        data = Path(__file__).resolve().parents[2]/"data/generated/all_261_strategies_v2.json"
        catalog = json.loads(data.read_text(encoding="utf8"))["tracks"]
        doc = next(d for city in catalog.values() for d in city.values() if d.get("event_id") == 424)
        original = deepcopy(doc)
        before = ConditionCard("完美氮气:5", 0, 20, "perfect")
        adjusted = adapt_condition_strategy(doc, replace(plan_condition_round((before,)),
                                                         stunt_targets=frozenset({"perfect"})))
        self.assertEqual(doc, original)
        self.assertFalse(adjusted["nitro_policy"]["auto_sw"])
        self.assertFalse(adjusted["nitro_policy"]["auto_perfect_blue"])
        self.assertGreaterEqual(sum(a["action"] == "nitro_blue" for a in adjusted["actions"]), 5)
        for a, b in zip(doc["actions"], adjusted["actions"], strict=True):
            self.assertEqual(a["progress_gte"], b["progress_gte"])
            if a["action"].startswith("swipe"):
                self.assertEqual(a, b)
            if a.get("exit_nitro") == "orange":
                self.assertEqual(b["exit_nitro"], "blue")
                self.assertEqual(b["pair_delay_ms"], 760)
        self.assertIs(adapt_condition_strategy(doc, plan_condition_round((replace(before, done=20),))), doc)
        self.assertIs(adapt_condition_strategy(doc, plan_condition_round((replace(before, locked=True),))), doc)

    def test_perfect_window_is_timed_from_the_first_tap_and_cannot_outlive_a_screen_change(self):
        from ma9_agent.engine.daily_condition_parser import adapt_condition_strategy, plan_condition_round
        from ma9_agent.race_controller import ScreenState, StrategyV2Controller, TDHudSnapshot

        plan = plan_condition_round((ConditionCard("完美氮气:5", 0, 20, "perfect"),))
        plan = replace(plan, stunt_targets=frozenset({"perfect"}))
        doc = dict(schema_version=2, city="测试", track="赛道", nitro_policy={},
                   actions=[dict(progress_gte=7, action="nitro_yellow")])
        hud = TDHudSnapshot(nitro_fill=.8, in_perfect_blue_zone=True)
        variant = adapt_condition_strategy(doc, plan)
        controller = StrategyV2Controller(variant)
        self.assertEqual(controller.step(4., 7, hud).nitro_cmd, "tap_1")
        for delay in (.2, .35, .49, .70, .75):
            self.assertEqual(controller.step(4 + delay, 7, hud).nitro_cmd, "none")
        self.assertEqual(controller.step(4.79, 8, hud).nitro_cmd, "tap_1")
        self.assertEqual(controller.step(5.2, 9, hud).nitro_cmd, "none")
        interrupted = StrategyV2Controller(variant)
        interrupted.step(4., 7, hud)
        interrupted.step(4.11, None, screen=ScreenState.UNKNOWN)
        self.assertEqual(interrupted.step(4.79, 7, hud).nitro_cmd, "none")
        drift = dict(progress_gte=7, action="hold_drift", until_progress_gte=10,
                     max_duration_ms=1200, post_delay_ms=100, exit_nitro="orange")
        controller = StrategyV2Controller(adapt_condition_strategy(dict(doc, actions=[drift]), plan))
        controller.step(4., 7, hud)
        controller.step(4.8, 10, hud)
        self.assertEqual(controller.step(4.95, 10, hud).nitro_cmd, "tap_1")
        self.assertEqual(controller.step(5.41, 11, hud).nitro_cmd, "none")
        self.assertEqual(controller.step(5.73, 11, hud).nitro_cmd, "tap_1")


@unittest.skipUnless(os.environ.get("MA9_PS_SAMPLES"), "Local event replay requires private inputs")
class RecordedPairTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("MA9_PS_TABLET"), "private tablet card strip")
    def test_completed_viewport_scrolls_to_the_clipped_4_of_5_without_touching_locked_goals(self):
        import cv2
        import numpy as np
        from unittest.mock import Mock
        from engine_kit import VirtualClock
        from ma9_agent.engine.condition_rotation import inspect_condition_board
        from ma9_agent.engine.daily_event_flow import ConditionRound, at_condition_hub
        from ma9_agent.viewport import capture_canvas
        from tools.replay_android_ocr import AndroidReplayOcr

        root = Path(__file__).resolve().parents[2]
        ocr = AndroidReplayOcr(root / "android/app/src/main/assets/ma9_bundle/ocr")
        catalog = DEFAULT_REGISTRY.catalog_for(("daily.condition",), root=root)

        def read(name):
            path = Path(os.environ["MA9_PS_TABLET"])/(name+".png")
            src = cv2.imdecode(np.fromfile(path, np.uint8), 1)
            frame, _ = capture_canvas(cv2.resize(src, (1280, 802)))
            return catalog.read(Observation(1, .2, frame, tuple(ocr(frame))))

        first, second = read("y3-visible"), read("y3-scrolled")
        self.assertEqual(first.facts["title"], second.facts["title"])
        self.assertEqual(first.facts["pending_unlocked"], 0)
        gate = Mock()
        gate.look.side_effect = [first, second]
        gate.observer.glance.return_value = second.obs
        host = NS(gateway=gate, clock=VirtualClock())
        rot = ConditionRotation(set(), set(), "惊艳亮相")
        port = NS(host=host, condition_rotation=rot, _swipe_canvas=Mock(return_value=True))
        memo = ConditionRound(port)
        run = NS(memo=memo, log=Mock(), purse=Mock(), inputs=0)
        self.assertEqual(at_condition_hub(run, first).state, "condition_scan")
        self.assertEqual(inspect_condition_board(run).state, "hub")
        # The next observation after a complete sweep is L1, not another full-frame read.
        from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, read_roi_list
        frame = second.obs.frame
        rects = DEFAULT_ROI_PROVIDER.rois_for(second.page, frame)
        reread = catalog.read(Observation(3, .8, frame, tuple(read_roi_list(ocr, frame, rects))))
        self.assertEqual(reread.facts.get("title"), second.facts["title"])
        self.assertEqual(at_condition_hub(run, reread).control, "选车")
        self.assertEqual([c.done for c in memo.surveyed if c.actionable], [4])
        self.assertEqual(memo.plan.priority_cars, ("LEGO Technic Bugatti Chiron Pur Sport",))
        port._swipe_canvas.assert_called_once()
        gate.press.assert_not_called()
        self.assertFalse(rot.completed)
        late = read("y3-row9")
        self.assertEqual([(c.done, c.total, c.locked) for c in late.facts["cards"] if c.pending],
                         [(3, 5, False), (0, 1, True)])
        self.assertEqual([c.car for c in late.facts["cards"] if c.actionable], ["Bugatti Chiron Pur Sport"])
        self.assertNotIn("Bugatti Chiron Pur Sport", memo.plan.priority_cars)

    @unittest.skipUnless(os.environ.get("MA9_PS_LIVE"), "local post-race carousel and loading frames")
    def test_post_trial_card_recheck_and_loading_after_long_title(self):
        import cv2
        import numpy as np
        from unittest.mock import Mock
        from engine_kit import VirtualClock
        from ma9_agent.daily_event_screen import image_folder
        from ma9_agent.engine.daily_event_host import DailyEventHost
        from ma9_agent.engine.gateway import Gateway, Observer
        from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, read_roi_batch
        from ma9_agent.engine.race_loading import read_loading_track
        from ma9_agent.race_strategy_schema import RaceStrategyCatalog
        from ma9_agent.track_recognizer import TrackRecognizer
        from tools.replay_android_ocr import AndroidReplayOcr

        def frame(number):
            path = Path(os.environ["MA9_PS_LIVE"])/f"s{number:04}.png"
            return cv2.resize(cv2.imdecode(np.fromfile(path, np.uint8), 1), (1280, 720))

        root = Path(__file__).resolve().parents[2]
        ocr = AndroidReplayOcr(root / "android/app/src/main/assets/ma9_bundle/ocr")
        pages = DEFAULT_REGISTRY.catalog_for(("daily.condition",), root=root, read_part=ocr,
                                            read_line=lambda f, r, **kw: ocr(f, r, only_rec=True, **kw))
        clock, frames = VirtualClock(), iter((frame(51), frame(58), frame(60)))
        observer = Observer(lambda: next(frames), ocr, pages, clock, lambda: False,
                            roi_provider=DEFAULT_ROI_PROVIDER, batch_roi=lambda f, r: read_roi_batch(ocr, f, r))
        host = NS(clock=clock, journal=Mock(), tap=Mock(return_value=True), observer=observer,
                  gateway=Gateway(observer, self.fail, None))
        rotation = ConditionRotation(set(), set(), parked=TRIAL)
        port = NS(_ev_dir=image_folder(root)/"daily_events", _inspected_tiles=[], _sweep=GallerySweep(),
                  host=host, condition_rotation=rotation, cups_rotation=None, cup_grade=None)
        self.assertEqual(host.gateway.look().page, "daily_gallery")
        self.assertTrue(DailyEventHost.seek_gallery(port))
        self.assertEqual(rotation.pending, DEBUT)
        self.assertEqual((observer.full_ocr_calls, host.tap.call_count), (3, 1))
        loader = NS(clock=clock, capture=Mock(return_value=frame(8)), read_part=ocr)
        tracks = RaceStrategyCatalog.load(root/"data/generated/all_261_strategies_v2.json")
        self.assertEqual(read_loading_track(loader, TrackRecognizer(tracks), Mock()), ("神山垭口", "坠落"))
        loader.capture.assert_called_once()

    def test_current_gallery_both_hubs_and_the_prescribed_and_selected_car(self):
        import cv2
        import numpy as np
        from ma9_agent.daily_event_screen import image_folder
        from tools.replay_android_ocr import AndroidReplayOcr

        root = Path(__file__).resolve().parents[2]
        ocr = AndroidReplayOcr(root / "android/app/src/main/assets/ma9_bundle/ocr")
        catalog = DEFAULT_REGISTRY.catalog_for(("daily.condition",), root=root, read_part=ocr,
                                               read_line=lambda f, r, **kw: ocr(f, r, only_rec=True, **kw))
        rotation = ConditionRotation(set(), set())
        port = NS(_ev_dir=image_folder(root)/"daily_events", _inspected_tiles=[], _sweep=GallerySweep())
        for name, expected in (("lego-3tiles", None), ("ps-rear-card", TRIAL), ("ps-debut-card", DEBUT),
                               ("ps-trial-hub", TRIAL), ("ps-debut-hub", DEBUT), ("ps-debut-grid-end", None),
                               ("ps-trial-select", None), ("ps-debut-detail", None)):
            src = Path(os.environ["MA9_PS_SAMPLES"])/(name+".png")
            f = cv2.resize(cv2.imdecode(np.fromfile(src, np.uint8), 1), (1280, 720))
            obs = Observation(1, .1, f, tuple(ocr(f)))
            seen = catalog.read(obs)
            if "card" in name or name == "lego-3tiles":
                choice = rotation._next(port, seen)
                self.assertIsNotNone(choice, name)
                self.assertEqual(choice[0].label, "进入" if expected else "预览")
                self.assertEqual(choice[1], expected or "")
            elif "hub" in name:
                self.assertEqual(seen.page, "condition_event_hub")
                self.assertEqual(event_title(seen.facts["title"]), expected)
                self.assertIn("选车", seen.read.controls)
            elif "grid" in name:
                reader = CardReader(root, event_grid=True)
                cars = reader.read_visible(f, obs.rows)
                self.assertTrue(any(c.playable and "Chiron Pur Sport" in (c.title or "") for c in cars))
            else:
                self.assertEqual(seen.page, "detail")
                self.assertEqual(seen.facts["price"], 2)
                self.assertIn("票券发车", seen.read.controls)
                if name == "ps-trial-select":
                    from engine_kit import VirtualClock
                    from ma9_agent.engine.condition_rotation import direct_condition_car
                    from ma9_agent.engine.observer import Observer
                    from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, read_roi_batch

                    reader = Observer(lambda: f.copy(), ocr, catalog, VirtualClock(), lambda: False,
                                      roi_provider=DEFAULT_ROI_PROVIDER,
                                      batch_roi=lambda frame, rois: read_roi_batch(ocr, frame, rois))
                    first = reader.look()
                    seen = reader.look()
                    self.assertIn("规定车辆", first.obs.text)
                    self.assertIn("规定车辆", seen.obs.text)
                    self.assertEqual(reader.full_ocr_calls, 2)
                    with patch("ma9_agent.engine.mp_pages._score", return_value=None), \
                            patch("ma9_agent.engine.mp_pages._figures", return_value=None):
                        optional = reader.look()
                    self.assertEqual(first.key, optional.key)
                    self.assertIn("票券发车", optional.read.controls)
                    self.assertIsNone(optional.facts.get("score"))
                    memo = NS(hub_seen=True, event_identity=TRIAL, port=port)
                    result = direct_condition_car(NS(memo=memo, log=lambda *a, **kw: None), seen)
                    self.assertEqual(result.state, "launch")
                    self.assertEqual(memo.selection.car.fuel, 4)
