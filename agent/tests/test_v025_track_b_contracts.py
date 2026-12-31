"""Track B offline integration contracts. External captures are read-only and optional."""
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from engine_kit import VirtualClock
from test_mp_runtime import _FakeContext, _FakeController, _make_detail_frame, _make_list_frame
from test_engine_loot_and_picker import _cand
from test_engine_trial_picker import _paint_trial_frame, _word
from ma9_agent import mp_car_selection as classic, season_entry as season
from ma9_agent.android_gauntlet import _ranked_outcome
from ma9_agent.android_host import AndroidTaskResult
from ma9_agent.android_host_ext import bind_bridge_runtime_hooks, cycle_rating_result
from ma9_agent.device_port import CallableDevicePort
from ma9_agent.engine.car_picker import (
    CarPicker, GarageScrollDriver, LootCarPolicy, PickerResult, PickerStatus, TrialCardReader,
    TrialCarPolicy, SwipeOpenedDetail, is_trial_left_origin, trial_swipe_points,
)
from ma9_agent.engine.car_picker.picker import picker_diagnostics
from ma9_agent.engine.chart import Fail, Finish, Go, Wait
from ma9_agent.engine.cups_rotation import CupsRotation
from ma9_agent.engine.daily_event_host import DailyEventHost
from ma9_agent.engine.daily_event_flow import _seek_gallery
from ma9_agent.engine.evidence import Observation, PageRead, Risk, Sighting
from ma9_agent.engine.gallery_navigation import GallerySweep
from ma9_agent.engine.loot_flow import LootRound, at_daily_gallery, seek_gallery
from ma9_agent.engine.loot_wallet import reconcile_loot_coins
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.recovery import Fault
from ma9_agent.gauntlet_daily_fsm import GauntletScreenState, observe_gauntlet_screen
from ma9_agent.gauntlet_guard import Halt
from ma9_agent.gauntlet_mobile_ranked import ranked_attack_boundary
from ma9_agent.models import League
from ma9_agent.mp_classic_screen import MPDetailStatus, league_tab_point, selected_league
from ma9_agent.mp_slot_search import SlotBlocked, SlotNavigator
from ma9_agent.screen_evidence import back_arrow_point
from ma9_agent.viewport import capture_canvas, layout_of_frame

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT.parent / "v02-integration/debug/v024"


def frame(name):
    path = EVIDENCE / name
    if not path.is_file():
        raise unittest.SkipTest(f"optional v024 capture {name}")
    return cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)


def ocr_engine():
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        raise unittest.SkipTest("offline ONNX runtime unavailable")
    from tools.replay_android_ocr import AndroidReplayOcr
    return AndroidReplayOcr()


def sight(im, page="garage", rows=(), facts=None):
    return Sighting(Observation(1, 0., im, tuple(rows), complete=True), page, read=PageRead(facts=facts or {}))


class ClassicTests(unittest.TestCase):
    def check_rejection(self, garage, detail):
        tier = selected_league(garage)
        self.assertIsNotNone(tier)
        self.assertIsNone(selected_league(detail))
        taps = []
        ctx = _FakeContext(_FakeController(on_action=lambda _, x, y: taps.append((x, y))))
        cap = lambda _: detail if taps else garage
        card = classic.MPCardVisual(0, (220, 195, 450, 227), True, "HAS_OIL", 800, True,
                                   False, 6, 6, 4100, (350, 300), priority_index=0)
        reject = MPDetailStatus(False, None, True, "locked", 0, 4, True, False)
        with patch.object(classic, "scan_mp_viewport", return_value=dict(cards=[card], dividers=[])), \
                patch.object(classic, "poll_classic_detail", return_value=(detail, [], reject, False)):
            result = classic.select_mp_car_smart(ctx, tier, capture_fn=cap, ocr_fn=lambda *_: [], sleep=lambda _: None)
        self.assertEqual(result["status"], "detail_back_failed", result)
        arrow = back_arrow_point(detail)
        self.assertEqual(taps, [card.safe_target, arrow, arrow])
        self.assertNotIn((887, 106), taps)
        out = classic.anchor_league_right_end(ctx, tier, capture_fn=cap, sleep=lambda _: None)
        self.assertFalse(out["anchored"])
        with self.assertRaises(SlotBlocked):
            SlotNavigator(ctx, cap, Mock(), Mock(), {}, 1).enable_owned(detail)
        self.assertEqual(len(taps), 3)

    def test_rejected_detail_never_authorizes_a_tab(self):
        self.check_rejection(_make_list_frame(League.BRONZE), _make_detail_frame())

    def test_m20_classic_real(self):
        garage, detail = frame("M20mp_04.png"), frame("M20mp_07.png")
        self.assertEqual(back_arrow_point(detail), (101, 35))
        self.check_rejection(garage, detail)
        self.assertEqual([league_tab_point(garage, tier) for tier in League],
                         [(x, 152) for x in (704, 770, 836, 902, 968, 1035, 1101, 1167, 1233)])

    def test_cutout_shield_centers(self):
        for inset in (59, 81):
            im, _ = capture_canvas(np.zeros((720, 1600, 3), np.uint8), safe_inset_left=inset)
            self.assertEqual([league_tab_point(im, t) for t in League],
                             [(x, 152) for x in ((734, 800, 866, 932, 998, 1064, 1130, 1196, 1262) if inset == 59 else
                                                (744, 810, 876, 942, 1008, 1076, 1142, 1208, 1274))])


class PickerTests(unittest.TestCase):
    def check_trial(self, im, rows, ocr=None, league="菜鸟", expected=4963):
        seen = sight(im, rows=rows)
        reader = TrialCardReader(ROOT, player_league=league)
        gw, clock, swipe = Mock(), VirtualClock(), Mock()
        gw.look.return_value = seen
        scroll = GarageScrollDriver(gw, clock, swipe, origin_detector=None)
        scroll.wait_settled_garage = Mock(return_value=seen)
        tap = Mock(return_value=True)
        picker = CarPicker(gw, clock, reader, scroll, TrialCarPolicy(player_league=league), tap_fn=tap,
                           reread_roi=(lambda roi: ocr(im, roi)) if ocr else None,
                           read_line=(lambda roi: ocr(im, roi, only_rec=True)) if ocr else None)
        with patch.object(picker, "_confirm_detail_landing", side_effect=lambda c, s:
                          PickerResult(PickerStatus.READY, "selected_ready", c, summary=s)):
            result = picker.pick()
        self.assertTrue(reader.last_at_origin)
        self.assertEqual(result.status, PickerStatus.READY, result)
        self.assertEqual(result.candidate.score, expected)
        if expected == 4963:
            self.assertIn("Venom", result.candidate.title)
        self.assertEqual(result.summary.swipes, 0)
        tap.assert_called_once_with(*result.candidate.point)
        swipe.assert_not_called()

    def test_synthetic_dots_and_weak_shield(self):
        im, rows = _paint_trial_frame(cards=((213, 195, 454, 227, "regulated"),
                                             (213, 432, 454, 227, "regulated")),
                                      dividers=((129, ""),))
        rows.extend((_word("怡", 112, 399, conf=.53), _word("4,963", 245, 475),
                     _word("Hennessey", 525, 561), _word("VENOM GT", 524, 584),
                     _word("4/4", 245, 621)))
        self.assertEqual(trial_swipe_points(im, "prev")[0][1], 427)
        self.check_trial(im, rows)

    def test_m20_trial_ocr_and_gutter(self):
        im, ocr = frame("M20trial_02.png"), ocr_engine()
        rows = ocr(im, None)
        self.assertTrue(is_trial_left_origin(im, sight(im, rows=rows).obs.evidence))
        for direction in ("prev", "next"):
            a, b, _ = trial_swipe_points(im, direction)
            self.assertEqual((a[1], b[1]), (441, 441))
        self.check_trial(im, rows, ocr)
        self.check_trial(im, rows, ocr, "未排名", 4782)

    def test_menu_then_detail_then_one_confirmed_back(self):
        garage, detail = sight(_make_list_frame(League.BRONZE)), sight(_make_detail_frame(), "detail")
        gw, clock, swipe = Mock(), VirtualClock(), Mock(return_value=True)
        gw.look.side_effect = [sight(detail.obs.frame, "menu"), detail, garage, garage]
        gw.observer.glance.return_value = garage.obs
        driver = GarageScrollDriver(gw, clock, swipe, origin_detector=lambda _: False)
        reader = Mock(last_locked_tier_reached=False, last_at_tail=False, last_active_tier=None)
        reader.read_visible.return_value = (_cand("ds", stars=2),)
        tap = Mock(return_value=True)
        picker = CarPicker(gw, clock, reader, driver, LootCarPolicy(), tap_fn=tap)
        with patch("ma9_agent.engine.car_picker.scroll_driver.settled_frame",
                   side_effect=[detail.obs.frame, garage.obs.frame]), \
                patch.object(picker, "_confirm_detail_landing", return_value=PickerResult(PickerStatus.READY)):
            driver.last_settled = garage
            result = picker.pick(arrival=garage)
        self.assertEqual(result.status, PickerStatus.READY, result)
        self.assertEqual(picker.at_bound, {"prev"})
        self.assertEqual(result.facts["picker_counts"]["rewinds"], 1)
        gw.press.assert_called_once()
        self.assertEqual(gw.press.call_args.args[0], "返回")
        swipe.assert_called_once()
        tap.assert_called_once_with(234, 333)
        self.assertFalse(swipe.call_args.kwargs.get("end_hold_ms"))

    def test_self_heal_cannot_tap_when_return_lands_in_menu(self):
        detail = sight(_make_detail_frame(), "detail")
        gw, scroll, reader, tap = Mock(), Mock(), Mock(), Mock()
        scroll.garage_pages = {"garage"}
        scroll.wait_settled_garage.return_value = sight(detail.obs.frame, "menu")
        picker = CarPicker(gw, VirtualClock(), reader, scroll, LootCarPolicy(), tap_fn=tap)
        with patch.object(picker, "_begin", return_value=SwipeOpenedDetail(detail, "next")):
            result = picker.pick()
        self.assertEqual((result.status, result.reason), (PickerStatus.UNSURE, "detail_back_failed"))
        gw.press.assert_called_once()
        reader.read_visible.assert_not_called()
        scroll.step.assert_not_called()
        tap.assert_not_called()

    def test_bounded_d_grade_and_independent_rewind(self):
        self.assertFalse(LootCarPolicy.full_detail_read)
        for limit, high in [(8, False), (2, False), (8, True), (8, "unknown")]:
            gw, scroll, reader = Mock(), Mock(), Mock()
            seen = sight(_make_list_frame(League.BRONZE))
            pos, moves = [0], []
            ds = _cand("ds", stars=2)
            def cards(*args, **kw):
                if pos[0] == 0:
                    return (ds,)
                if high == "unknown":
                    return (_cand(None, score=3900, uncertain=True, playable=False),) * 5
                if high:
                    return tuple(replace(_cand(name), tier="C", score=3900) for name in ("other1", "other2"))
                return (_cand("dry", fuel=0, playable=False),)
            def step(direction, **kw):
                moves.append(direction)
                pos[0] += 1 if direction == "next" else -1
                return True, pos[0] == 0, False
            scroll.ensure_origin.return_value = (seen, True)
            scroll.last_settled = seen
            scroll.step.side_effect = step
            scroll.garage_pages = {"garage"}
            reader.read_visible.side_effect = cards
            reader.last_locked_tier_reached = reader.last_at_tail = False
            gw.observer.glance.return_value = seen.obs
            gw.look.return_value = seen
            tap = Mock(return_value=True)
            picker = CarPicker(gw, VirtualClock(), reader, scroll, LootCarPolicy(), tap_fn=tap, max_swipes=limit)
            with patch.object(picker, "_confirm_detail_landing", side_effect=lambda c, s:
                              PickerResult(PickerStatus.READY, "selected_ready", c, summary=s)):
                result = picker.pick(arrival=seen)
            depth = 1 if high else min(3, limit)
            self.assertEqual(moves, ["next"]*depth + ["prev"]*depth)
            self.assertEqual(result.candidate, ds)
            self.assertEqual((result.summary.rewinds, result.summary.uncertain_count), (depth, 5 if high == "unknown" else 0))
            gw.look.assert_called()

    def test_arrival_cannot_authorize_a_changed_card(self):
        from ma9_agent.engine.car_picker.policy import DailyEventCarPolicy
        seen = sight(_make_list_frame(League.BRONZE))
        target = _cand("ds")
        for policy in (LootCarPolicy(), DailyEventCarPolicy()):
            for changed in (_cand("ktm"), replace(target, score=1200), replace(target, fuel=0)):
                with self.subTest(policy=type(policy).__name__, changed=changed):
                    gw, scroll, reader, tap = Mock(), Mock(), Mock(), Mock()
                    gw.look.return_value = scroll.last_settled = seen
                    scroll.garage_pages = {seen.page}
                    reader.read_visible.return_value = (changed,)
                    picker = CarPicker(gw, VirtualClock(), reader, scroll, policy, tap_fn=tap)
                    self.assertFalse(picker._reconfirm_and_tap_card(seen, target, discovery=True))
                    gw.look.assert_called_once()
                    gw.observer.glance.assert_not_called()
                    tap.assert_not_called()

    def test_unknown_card_only_ignored_beyond_confirmed_trial_tier(self):
        policy = TrialCarPolicy("未排名")
        unknown = replace(_cand(None, playable=False, uncertain=True), reason="identity_unknown")
        self.assertTrue(policy.scope_card(unknown).uncertain)
        self.assertTrue(policy.scope_card(replace(unknown, tier="小白")).uncertain)
        locked = policy.scope_card(replace(unknown, tier="菜鸟"))
        self.assertEqual((locked.playable, locked.uncertain, locked.reason), (False, False, "higher_league"))

    def test_diagnostics(self):
        result = picker_diagnostics("garage_unexpected_page:menu")
        self.assertEqual((result["reason"], result["unexpected_page"]), ("garage_unexpected_page", "menu"))
        self.assertTrue({"ready_count", "locked_count", "no_fuel_count", "higher_league_count",
                         "uncertain", "swipes", "rewinds"} <= result.keys())


class SeasonTests(unittest.TestCase):
    def test_real_tabs(self):
        ocr = None
        for name, selected in (("M20Season3.png", False), ("M20SeTab0.png", True)):
            im = frame(name)
            ocr = ocr or ocr_engine()
            rows = ocr(im, None)
            self.assertIs(season.season_tab_selected(im, rows=rows), selected)
            self.assertIs(season.season_tab_selected(im), selected)
            if selected:
                self.assertTrue(season.season_ended(rows, layout_of_frame(im)))
                self.assertIsNone(season.observe_hero(rows, im, [], kind="special_event"))
            x, y = season.season_tab_point(rows, layout_of_frame(im))
            self.assertTrue(425 <= x <= 450 and 620 <= y <= 665)

    def test_tab_retry_without_hero_or_scroll(self):
        im = np.full((720, 1600, 3), (156, 68, 12), np.uint8)
        rows = [_word("赛季赛事", 465, 634)]
        session = Mock(frame=im, rows=rows, root=ROOT, images=ROOT, vehicles=[])
        with patch.object(season, "navigation_template"), patch.object(season, "guard_reason", return_value=""), \
                patch.object(season, "route", return_value=("ready", "hub")), \
                patch.object(season, "event_menu_warning", return_value=False), \
                patch.object(season, "observe_hero") as hero, self.assertRaises(season.SeasonBoundary) as err:
            season.open_season_event(session, kind="special_event")
        self.assertEqual(err.exception.decision, Fail(Fault.TRANSIENT, "season_tab_unconfirmed"))
        self.assertEqual(session.tap.call_count, 2)
        hero.assert_not_called()
        session.swipe.assert_not_called()
        im[601:705, 331:545] = 255
        self.assertIsNone(season.season_tab_selected(im, rows=rows))
        im[597:601, 331:545] = (90, 10, 255)
        self.assertIs(season.season_tab_selected(im, rows=rows), True)

    def test_expired_target(self):
        rows = [_word("VENOM", 710, 115), _word("特殊赛事", 720, 181), _word("00:00:00", 875, 490)]
        with patch.object(season, "match_catalog_car", return_value="VENOM"), \
                self.assertRaisesRegex(season.SeasonBoundary, "赛事已结束") as err:
            season.observe_hero(rows, np.zeros((720, 1600, 3), np.uint8), [], kind="special_event")
        self.assertEqual(err.exception.decision, Finish("closed", {"reason": "season_event_ended"}))


class GalleryTests(unittest.TestCase):
    def test_real_promo(self):
        im, _ = capture_canvas(frame("M16PromoCups.png"))
        ocr = ocr_engine()
        pages = DEFAULT_REGISTRY.catalog_for(("daily.cups",), root=ROOT, read_part=ocr,
                                             read_line=lambda f,r,**kw: ocr(f,r,only_rec=True,**kw))
        seen = pages.read(Observation(1, 0., im, ocr(im, None), complete=True))
        self.assertEqual((seen.page, seen.raw.level, seen.risk.level), ("daily_gallery", Risk.OFFER, Risk.CLEAR))
        port = NS(mode_key="daily.cups", _sweep=GallerySweep(), _ev_dir=ROOT/"assets/resource/image/daily_events",
                  _inspected_tiles=[], cups_rotation=CupsRotation(), host=Mock())
        self.assertTrue(DailyEventHost._preview_unvisited_tile(port, seen))
        port.host.tap.assert_called_once_with(386, 575)

    def test_unconfirmed_is_never_closed(self):
        port = NS(seek_gallery=lambda: False, cups_rotation=CupsRotation(), last_error_facts={})
        run = NS(memo=NS(port=port, gallery_sweeps=0, gallery_frame=None))
        for sweep in [GallerySweep(), GallerySweep(complete=True, unconfirmed=True),
                      GallerySweep(complete=True, blocked="gallery_risk")]:
            port._sweep = sweep
            self.assertEqual(_seek_gallery(run), Fail(Fault.TRANSIENT, "gallery_search_unconfirmed"))
        port._sweep = GallerySweep(complete=True)
        self.assertEqual(_seek_gallery(run).result, "closed")

    def test_local_risk_and_modal(self):
        im = _make_list_frame(League.BRONZE)
        for veto in ("navigation_blocked", "button_risk"):
            port = NS(host=Mock(), _inspected_tiles=[])
            sweep = GallerySweep()
            with patch("ma9_agent.engine.menu_evidence."+veto, return_value=True):
                self.assertFalse(sweep.preview(port, sight(im, "daily_gallery"), (386, True, im)))
            self.assertTrue(sweep.unconfirmed)
            self.assertEqual(port._inspected_tiles, [])
            port.host.tap.assert_not_called()

    def test_no_change_after_preview_never_repeats_same_tap(self):
        im = _make_list_frame(League.BRONZE)
        seen = sight(im, "daily_gallery")
        sweep = GallerySweep()
        port = NS(host=Mock(), _inspected_tiles=[])
        with patch("ma9_agent.engine.menu_evidence.button_risk", return_value=False):
            self.assertTrue(sweep.preview(port, seen, (386, True, im)))
        self.assertTrue(sweep.confirm_preview(seen))
        self.assertFalse(sweep.can_preview(386))
        self.assertFalse(sweep.complete)

    def test_obscured_loot_resumes_bounded_gallery_sweep(self):
        from ma9_agent.engine.loot_flow import _MAX_SWEEPS
        run = NS(memo=LootRound(port=Mock()), clock=VirtualClock(), streak=1, log=Mock())
        seen = sight(None, "daily_gallery", facts=dict(loot_selected=True, entry_state="obscured"))
        self.assertIsInstance(at_daily_gallery(run, seen), Wait)
        run.streak = 2
        self.assertEqual(at_daily_gallery(run, seen), Go("gallery_seek"))
        self.assertEqual(seek_gallery(run), Go("approach"))
        self.assertEqual(at_daily_gallery(run, seen), Go("gallery_seek"))
        run.memo.gallery_sweeps = _MAX_SWEEPS
        self.assertEqual(seek_gallery(run), Fail(Fault.TRANSIENT, "gallery_search_unconfirmed"))
        run.memo.port.seek_gallery.assert_called_once()
        run.memo.port.recenter_gallery.assert_not_called()

    def test_static_offer_overrides_a_partial_count(self):
        from ma9_agent.engine.loot_flow import _loot_offer, RESULTS
        for triple, fading, expected in [(12600, False, 4200), (12900, False, 3847), (12600, True, 3847)]:
            memo = NS(result={"coins_earned": 3847})
            now = NS(facts=dict(coins_earned=4200, triple_coins=triple, fading=fading))
            with patch.dict(RESULTS, triple_offer=Mock()):
                _loot_offer(NS(memo=memo, race=True), now)
            self.assertEqual(reconcile_loot_coins(memo, None, None, 3847), expected)

    def test_missing_triple_amount_cannot_authorize_offer_base(self):
        from ma9_agent.engine.loot_flow import _loot_offer, RESULTS
        for facts in ({}, {"triple_coins": None}):
            with self.subTest(facts=facts), patch.dict(RESULTS, triple_offer=Mock()):
                memo = NS(result={"coins_earned": 3847})
                now = NS(facts=dict(coins_earned=4200, fading=False, **facts))
                _loot_offer(NS(memo=memo, race=True), now)
                self.assertNotIn("offer_base", memo.result)
                self.assertEqual(reconcile_loot_coins(memo, None, None, 3847), 3847)

    def test_rolling_counter_uses_only_a_verified_wallet_delta(self):
        memo = NS(result={}, passive_awards=(0, 0), awards_uncertain=False)
        for shown, delta, expected in ((400, 401, 400), (4200, 8400, 8400), (4200, 9200, 9200),
                                       (3840, 4200, 4200), (3847, 4201, 4201), (2099, 4200, 4200),
                                       (2101, 4200, 4200), (3847, 4200, 4200), (19999, 20000, 19999),
                                       (19998, 20000, 20000),
                                       (19999, 20100, 19999)):
            with self.subTest(shown=shown, delta=delta):
                actual = reconcile_loot_coins(memo, (5, 10000), (5, 10000 + delta), shown)
                self.assertEqual(actual, expected)
                self.assertEqual(reconcile_loot_coins(memo, (5, 10000), (6, 10000 + delta), shown), shown)

    def test_truncated_credits(self):
        memo = NS(result={}, passive_awards=(0, 0), awards_uncertain=False)
        def settle(delta=4200):
            return reconcile_loot_coins(memo, (80, 10000), (80, 10000+delta), 3847)
        self.assertEqual(settle(), 4200)
        self.assertEqual(settle(20001), 3847)
        self.assertEqual(settle(3000), 3847)
        memo.awards_uncertain = True
        self.assertEqual(settle(), 3847)
        memo.awards_uncertain, memo.passive_awards = False, (0, 353)
        self.assertEqual(settle(), 3847)
        memo.result["offer_base"] = 4200
        self.assertEqual(settle(4553), 4200)


class HostTests(unittest.TestCase):
    def check_unranked(self, obs):
        with self.assertRaisesRegex(Halt, "尚未取得擂台排名") as err:
            ranked_attack_boundary(obs, NS(), live=True, debit=None, owned_count=0)
        self.assertEqual(err.exception.status, "stop_unranked")
        self.assertEqual(_ranked_outcome(dict(pending_challenge=False, completed_challenges=0), err.exception),
                         (True, "skipped", "尚未取得擂台排名，未扣券。"))

    def test_unranked(self):
        self.check_unranked(NS(screen=GauntletScreenState.QUALIFICATION_INTRO))

    def test_unranked_real(self):
        im = cv2.resize(frame("M16Gafter-view.jpg"), (1280, 720))
        self.check_unranked(observe_gauntlet_screen(ocr_engine()(im, None), frame=im))

    def test_guard_takes_no_unsettled_start(self):
        for reason in ("rating_guard", "rating_loss"):
            result = AndroidTaskResult(False, "multiplayer", "safety_stopped", "", reason, report=dict(
                event="classic", mode="race", starts_sent=0, race_in_flight=False))
            self.assertEqual(cycle_rating_result(result).status, "skipped")
            result.report["suspected_start"] = True
            self.assertIs(cycle_rating_result(result), result)

    def test_race_hook(self):
        ctx, signals = NS(), []
        bind_bridge_runtime_hooks(NS(context=ctx), NS(onRaceInFlight=signals.append), "drive", ())
        ctx.race_in_flight(True)
        ctx.race_recorder_start("city", "track")
        ctx.race_in_flight(False)
        ctx.race_in_flight(False)
        self.assertEqual(signals, [True, False])

    def test_deferred_contact_released_once_when_stop_arrives_at_lift(self):
        stop, releases, swipe = Event(), [], Mock()
        port = CallableDevicePort(capture_fn=Mock(), ocr_fn=Mock(), stop_fn=stop.is_set,
                                  supports_multitouch=False, swipe_fn=swipe,
                                  touch_down_fn=lambda *_: False, touch_up_fn=releases.append)
        self.assertTrue(port.touch_down(120, 140, contact=4))
        self.assertTrue(port.touch_move(460, 140, contact=4))
        stop.set()
        self.assertFalse(port.touch_up(contact=4))
        port.interrupt_contacts()
        self.assertEqual(releases, [4])
        swipe.assert_not_called()

    def test_down_interrupted_in_native_callback(self):
        stop, entered, resume = Event(), Event(), Event()
        up, results = [], []
        def down(x, y, slot):
            entered.set()
            return resume.wait(3)
        port = CallableDevicePort(capture_fn=Mock(), ocr_fn=Mock(), stop_fn=stop.is_set,
                                  touch_down_fn=down, touch_up_fn=up.append)
        thread = Thread(target=lambda: results.append(port.touch_down(100, 100, contact=2)))
        thread.start()
        try:
            self.assertTrue(entered.wait(2))
            stop.set()
            self.assertTrue(port.stopping())
        finally:
            resume.set()
            thread.join(4)
        self.assertEqual((results, up), ([False], [2]))
        self.assertFalse(port.touch_up(contact=2))
        self.assertEqual(up, [2])

    def test_pause_inside_move_releases_after_callback(self):
        paused = Event()
        calls = []
        def move(x, y, slot):
            paused.set()
            self.assertTrue(port.stopping(wait=True))
            paused.clear()
            calls.append(("move", slot))
            return True
        port = CallableDevicePort(capture_fn=Mock(), ocr_fn=Mock(), touch_down_fn=lambda *_: True,
                                  pause_wait_fn=paused.is_set, touch_move_fn=move,
                                  touch_up_fn=lambda i: calls.append(("up", i)))
        for slot in (1, 2):
            self.assertTrue(port.touch_down(140, 150, contact=slot))
        self.assertFalse(port.touch_move(145, 155, contact=1))
        self.assertEqual(calls, [("up", 2), ("move", 1), ("up", 1)])

    def test_move_failure_releases_all(self):
        up = []
        port = CallableDevicePort(capture_fn=Mock(), ocr_fn=Mock(), touch_down_fn=lambda *_: True,
                                  touch_move_fn=Mock(side_effect=RuntimeError), touch_up_fn=up.append)
        for i in (0, 1):
            self.assertTrue(port.touch_down(120, 125, contact=i))
        with self.assertRaises(RuntimeError):
            port.touch_move(140, 130)
        self.assertCountEqual(up, [0, 1])
