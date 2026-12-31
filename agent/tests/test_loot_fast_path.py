"""Daily Loot transitions with real page readers, recorded OCR rows and a virtual clock."""
from dataclasses import replace
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from engine_kit import FIGURES, Rig, VirtualClock
from popup_fixtures import paint_close
from test_engine_loot_and_picker import _cand
from test_engine_pages import J50, ROOT, mixed_cards, shot
from test_maa_roi_engine import _filter_rows_by_rects
from ma9_agent.engine.car_picker import PickerResult, PickerStatus
from ma9_agent.engine.chart import Go, Press, Run, Wait
from ma9_agent.engine.evidence import Car, PageCatalog, PageRead, PageSpec, Risk
from ma9_agent.engine.fast_roi_probe import MAX_PROBE_PIXEL_RATIO, probe_plan_for
from ma9_agent.engine.gateway import Effect, Gateway, Stopped
from ma9_agent.engine.loot_cycle_bridge import make_loot_cycle_hooks
from ma9_agent.engine.loot_flow import LOOT_STATES, LootJob, LootRound, at_loot_detail
from ma9_agent.engine.loot_host import LootHost
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Drive
from ma9_agent.engine.observer import Observer
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER as PROVIDER, MODAL_GUARD_ROIS, UnmappedRegion
from ma9_agent.engine.recovery import Fault
from ma9_agent.popup_vision import is_modal_top_bar_dimmed, modal_close_evidence
from ma9_agent.viewport import bind_capture, layout_of_frame


CATALOG = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)
SETTLE = LOOT_STATES["settle"]
HUB = LOOT_STATES["hub"]


def word(text, x=580, y=330, w=100):
    return dict(text=text, confidence=.99, box=[x, y, w, 26])


def hub():
    frame = np.full((720, 1280, 3), 175, np.uint8)
    return frame, (word("每日车辆战利品", 92, 125, 220), word("单人奖励", 930, 192), word("比赛", 1056, 645))


def garage(height=802):
    frame = np.full((height, 1280, 3), 35, np.uint8)
    frame[:50] = 175
    return frame, (word("车辆选择", 97, 80, 140), word("选择参与此赛事的车辆。", 96, 120, 236))


def free_detail():
    base, rows = shot(J50)
    frame = base.copy()
    tile = cv2.imdecode(np.fromfile(ROOT / "assets/resource/image/daily_loot/start_zero.png", np.uint8), 1)
    h, w = tile.shape[:2]
    x, y = 1140 - w // 2, 649 - h // 2
    # Leave the full printed label to the left of the ticket, as on the free launch face.
    frame[y:y+h, x-75:x] = base[y:y+h, x-75+28:x+28]
    frame[y:y+h, x:x+w] = tile
    return frame, tuple(dict(r, text="开始0", box=[1046, 622, 127, 53]) if r["text"].strip() == "开始" else r
                        for r in rows if not (r["box"][1] < 50 and "+" in r["text"]))


def solo():
    # The committed result is multiplayer. Keep its timer and button, replace the ranking caption.
    frame, rows = shot("结算_成绩")
    return frame, (word("比赛结果", 125, 79, 144), *(r for r in rows if "你的排名" not in r["text"]))


def triple():
    frame, rows = shot("结算_跳过广告")
    return frame, (*rows, word("获得三倍金币", 521, 220, 190))


def reader(frame, rows, pages=SETTLE.probe_pages, *, catalog=CATALOG):
    full = Mock(return_value=rows)
    obs = Observer(lambda: frame, full, catalog, VirtualClock(), lambda: False,
                   batch_roi=lambda _, rects: _filter_rows_by_rects(rows, rects), roi_provider=PROVIDER)
    obs.set_probe_pages(pages)
    return obs, full


class RoundReplay:
    """Only the physical device, driving and vehicle-card OCR are simulated."""

    def __init__(self, rig, second=None):
        self.rig = rig
        self.stage = "hub"
        self.frames = dict(hub=hub(), garage=garage(), detail=free_detail(), solo=solo(),
                           rewards=shot("结算_奖励"), ad=triple(), returned=hub())
        self.second = second
        self.reads, self.taps, self.picked = [], [], None
        self.observer = Observer(self.capture, self.full, CATALOG, rig.clock, lambda: False,
                                 batch_roi=self.batch, roi_provider=PROVIDER)
        self.gate = Gateway(self.observer, self.tap, rig.ledger, journal=rig.journal)
        host = NS(gateway=self.gate, observer=self.observer, clock=rig.clock, tap=self.tap, ledger=rig.ledger)
        with patch.object(LootHost, "__post_init__", return_value=None):
            self.loot = LootHost(host, None, options={"cars": ["ktm"]})
        self.loot._card_reader = NS(read_visible=Mock(return_value=(_cand("ktm", score=3229, cap=5, fuel=5),)))
        self.cycle = NS(expired=lambda: False, authorize_loot=Mock(return_value=True))
        before, _, self.state = make_loot_cycle_hooks(self.cycle, host, session_id="replay")
        self.job = LootJob(self.gate, rig.clock, self, before_launch=before, journal=rig.journal)

    def capture(self):
        if self.observer.seq >= 24:
            raise Stopped
        frame, self.rows = self.frames[self.stage]
        self.rig.clock.sleep(.05)
        return frame

    def full(self, _frame):
        self.reads.append((self.stage, "full", self.observer.seq))
        return self.rows

    def batch(self, _frame, rects):
        self.reads.append((self.stage, "roi", self.observer.seq))
        return _filter_rows_by_rects(self.rows, rects)

    def tap(self, x, y):
        self.taps.append((self.stage, self.observer.seq, x, y))
        self.stage = dict(hub="garage", garage="detail", solo="rewards",
                          rewards="ad", ad="returned").get(self.stage, self.stage)
        return True

    def choose(self, run):
        self.picked = self.loot.choose(run)
        if self.second:
            self.frames["detail"] = self.second
        return self.picked

    def drive(self, entered, *, joining):
        entered()
        self.stage = "solo"
        return Drive.FINISHED


class LaunchTests(unittest.TestCase):
    def replay(self, second=None):
        rig = Rig([])
        self.addCleanup(rig.close)
        return RoundReplay(rig, second)

    def test_verified_handoff_one_fresh_roi_then_start_and_no_full_settlement(self):
        replay = self.replay()
        gate = replay.gate
        with patch.object(gate, "_confirm", wraps=gate._confirm) as confirm, \
                patch.object(gate, "press", wraps=gate.press) as press:
            out = replay.job.run()
        self.assertEqual((out.kind, out.result), ("finished", "round"), replay.rig.events)
        self.assertIs(replay.picked.status, PickerStatus.READY)
        first = replay.picked.detail_sighting
        self.assertTrue(first.complete and first.facts["zero_ticket_verified"])
        self.assertEqual(first.raw.level, Risk.CLEAR)
        self.assertEqual([r for r in replay.reads if r[0] == "detail"],
                         [("detail", "roi", first.obs.seq), ("detail", "roi", first.obs.seq + 1)])
        starts = [call.args for call in press.call_args_list if call.args[1] is Effect.START_RACE]
        self.assertEqual(len(starts), 1)
        name, _, permit = starts[0]
        self.assertEqual((name, permit.price, permit.used), ("发车", 0, True))
        self.assertEqual(permit.facts["before"], (None, None))
        self.assertTrue(permit.facts["zero_ticket_verified"])
        self.assertGreaterEqual(confirm.call_count, 2)
        self.assertEqual(confirm.call_args.args[1].seen.obs.seq, first.obs.seq + 1)
        replay.cycle.authorize_loot.assert_called_once_with((None, None), 0)
        self.assertTrue(out.facts["solo_finish"])
        self.assertFalse(out.facts["coins_known"])
        self.assertIsNone(out.facts["coins"])
        self.assertEqual([e["name"] for kind, e in replay.rig.events if kind == "state"],
                         ["approach", "hub", "choose", "launch", "drive", "settle"])
        self.assertEqual([t[:2] for t in replay.taps], [("hub", 2), ("garage", 4), ("detail", 6),
                                                       ("solo", 7), ("rewards", 8), ("ad", 9)])
        self.assertEqual([stage for stage, mode, _ in replay.reads if mode == "full"], [])
        self.assertEqual(replay.observer.seq, 10)
        self.assertEqual(replay.observer._probe_pages, ())

    def test_second_frame_cannot_authorize_price_icon_or_dialog(self):
        frame, rows = free_detail()
        blue = frame.copy()
        blue[635:656, 1094:1108] = (240, 128, 20)
        cases = {"price": (frame, (*rows, word("5", 1142, 635, 18))), "blue": (blue, rows),
                 "dialog": (frame, (*rows, word("购买"), word("确认", 605, 535)))}
        for name, change in cases.items():
            with self.subTest(case=name):
                replay = self.replay(change)
                result = replay.job.run()
                self.assertIsNotNone(replay.picked.detail_sighting)
                self.assertIn(("detail", "roi", 6), replay.reads)
                self.assertNotEqual(result.result, "round")
                self.assertIsNot(result.fault, Fault.BUG, replay.rig.events)
                self.assertFalse(replay.rig.ledger.entries)
                replay.cycle.authorize_loot.assert_not_called()
                self.assertFalse(any(stage == "detail" and x > 900 for stage, _, x, _ in replay.taps))

    def test_stale_partial_reused_or_replaced_handoff_forces_reset(self):
        replay = self.replay()
        engine = replay.job.engine
        run = Run(engine, "daily.loot", LootRound(replay))
        seen = replay.gate.look()
        for bad in (None, object(), replace(seen, read=replace(seen.read, provisional=True)),
                    *(replace(seen, obs=replace(seen.obs, **change)) for change in
                      (dict(complete=False), dict(ocr_reused=True), dict(reused_from=1), dict(seq=0), dict(seq=2)))):
            replay.gate.tracker.last = bad
            run.carry_sighting(bad)
            self.assertIsNone(engine._can_preserve_handoff(run))
        replay.gate.tracker.last = replace(seen)
        run.carry_sighting(seen)
        self.assertIsNone(engine._can_preserve_handoff(run))
        replay.gate.tracker.last = seen
        replay.observer.glance()
        engine._run_delegated(run, replace(LOOT_STATES["choose"], run=lambda _: Go("launch")))
        self.assertIsNone(run._handoff_sighting)
        self.assertIsNone(replay.gate.tracker.last)
        self.assertIsNone(replay.observer._roi_hint)

    def test_matching_figures_need_no_optional_score_retry(self):
        picked = PickerResult(PickerStatus.READY, car=Car(FIGURES, 3229, 5, 5))
        memo = LootRound(NS(), selection=picked)
        run = NS(memo=memo, purse=NS(monitor=lambda _: (None, 200)))
        facts = dict(figures=FIGURES, fuel=5, tank=5, playable=True, touchdrive=True, zero_ticket_verified=True)
        decision = at_loot_detail(run, NS(facts=facts))
        self.assertIsInstance(decision, Press)
        self.assertEqual((decision.facts["before"], decision.facts["score"]), ((None, 200), 3229))

    def test_bridge_accepts_absent_and_partial_balances(self):
        for balance in (None, (None, None), (1, None), (None, 2), (1, 2)):
            cycle = NS(expired=lambda: False, authorize_loot=Mock(return_value=True))
            host = NS(ledger=NS(veto=lambda: None))
            before, _, state = make_loot_cycle_hooks(cycle, host, session_id="test")
            self.assertIsNone(before({}, None, {}, balance))
            cycle.authorize_loot.assert_called_once_with(balance or (None, None), 0)
            self.assertEqual(state["first_wallet"], [1, 2] if balance == (1, 2) else None)

    def test_approach_defers_claim_and_disputed_cost_and_waits_through_menu(self):
        on = LOOT_STATES["approach"].on
        memo = LootRound(NS())
        run = NS(memo=memo, streak=2)
        for facts, control in (({}, "自动领取"), ({"cost_unconfirmed": True}, "选车")):
            now = NS(facts=facts, read=NS(controls={control: object()}))
            self.assertEqual(on["loot_hub"](run, now), Go("hub"))
        memo.garage_request_input = 0
        self.assertEqual(on["menu"](run, NS()), Wait("entering_loot_garage"))


class ProbeTests(unittest.TestCase):
    def test_result_chain_and_return_use_only_guarded_regions(self):
        for expected, data, pages in (
            ("solo_result", solo(), SETTLE.probe_pages),
            ("rewards", shot("结算_奖励"), SETTLE.next_probes["solo_result"]),
            ("offer", shot("结算_跳过广告"), SETTLE.next_probes["rewards"]),
            ("triple_offer", triple(), SETTLE.next_probes["rewards"]),
            ("loot_hub", hub(), SETTLE.next_probes["triple_offer"]),
            ("loot_hub", hub(), HUB.probe_pages),
            ("loot_garage", garage(), HUB.next_probes["loot_hub"]),
        ):
            with self.subTest(page=expected):
                obs, full = reader(*data, pages)
                seen = obs.look()
                self.assertEqual(seen.page, expected)
                self.assertTrue(seen.complete)
                self.assertFalse(seen.read.incomplete_fields())
                self.assertEqual((obs.last_roi_mode, obs.roi_ocr_calls, obs.full_ocr_calls), ("roi", 1, 0))
                self.assertLess(obs.last_pixel_ratio, .65 if expected == "loot_garage" else MAX_PROBE_PIXEL_RATIO)
                if expected == "rewards":
                    self.assertEqual(seen.facts["coins_earned"], 2520)
                if expected in ("triple_offer", "offer"):
                    self.assertTrue(is_modal_top_bar_dimmed(data[0], bgr=True))
                    self.assertIsNone(modal_close_evidence(data[0], bgr=True).point)
                    self.assertEqual(seen.raw.level, Risk.NOUN)
                    self.assertIn("错失机会", seen.read.controls)
                self.assertEqual(obs.look().page, expected)
                self.assertEqual(obs.roi_ocr_calls, 2)
                full.assert_not_called()

    def test_real_standings_are_accepted_only_when_explicitly_expected(self):
        frame, rows = shot("结算_成绩")
        obs, full = reader(frame, rows, ("standings",))
        self.assertEqual(obs.look().facts["race_time"], "01:35.132")
        full.assert_not_called()
        obs, full = reader(frame, rows)
        self.assertEqual(obs.look().page, "standings")
        self.assert_fallback(obs, full, frame, 1)

    def assert_fallback(self, obs, full, frame, attempts):
        self.assertEqual((obs.seq, obs.full_ocr_calls, obs.roi_ocr_calls), (1, 1, attempts))
        self.assertEqual(obs.last_roi_mode, "full")
        full.assert_called_once()
        self.assertIs(full.call_args.args[0], frame)

    def test_guard_rows_trigger_same_capture_full_scan_and_zero_clicks(self):
        original, rows = shot("结算_奖励")
        frame = original.copy()
        frame[:58] = 45
        frame[450:512, 240:530] = 245
        frame[450:512, 740:1030] = (20, 232, 165)
        for extra in ((word("购买"),), (word("确认", 630, 535),), (word("¥30"),), (word("50蓝币"),),
                      (word("蓝币", 565, 315, 50), word("50", 620, 315, 36))):
            with self.subTest(extra=extra):
                obs, full = reader(frame, (*rows, *extra))
                tap = Mock(return_value=True)
                gateway = Gateway(obs, tap, None)
                self.assertEqual(gateway.look().obs.seq, 1)
                self.assert_fallback(obs, full, frame, 1)
                self.assertFalse(gateway.press("继续", Effect.CONTINUE).dispatched)
                tap.assert_not_called()

    def test_bright_award_copy_is_rechecked_and_never_authorizes_a_price_or_confirmation(self):
        frame, rows = shot("结算_奖励")
        self.assertFalse(is_modal_top_bar_dimmed(frame))
        for extra in ((word("购买"),), (word("确认", 630, 535),), (word("¥30"),), (word("50蓝币"),),
                      (word("蓝币", 565, 315, 50), word("50", 620, 315, 36))):
            with self.subTest(extra=extra):
                obs, full = reader(frame, (*rows, *extra))
                gateway = Gateway(obs, self.fail, None)
                seen = gateway.look()
                self.assert_fallback(obs, full, frame, 1)
                if extra[0]["text"] in ("购买", "¥30"):
                    self.assertEqual(seen.page, "purchase")
                    self.assertFalse(gateway.review("继续", Effect.CONTINUE).dispatched)
                else:
                    self.assertTrue(gateway.review("继续", Effect.CONTINUE).dispatched)
                    self.assertEqual(seen.facts["coins_earned"], 2520)

    def test_pixels_bypass_roi_before_reading_any_text(self):
        frame, rows = triple()
        close = frame.copy()
        paint_close(close, 1140, 245, size=48)
        self.assertIsNotNone(modal_close_evidence(close, bgr=True).point)
        covered = bind_capture(frame.copy(), layout=layout_of_frame(frame), overlay=(540, 300, 730, 420))
        obs, full = reader(covered, rows, SETTLE.probe_pages)
        self.assertEqual(obs.look().page, "triple_offer")
        self.assertEqual((obs.roi_ocr_calls, obs.full_ocr_calls), (1, 0))
        full.assert_not_called()
        for image, pages in ((close, SETTLE.probe_pages), (frame, HUB.probe_pages)):
            obs, full = reader(image, rows, pages)
            obs.look()
            self.assert_fallback(obs, full, image, 0 if image is close else 1)
        with patch("ma9_agent.engine.page_rois.is_forbidden_purchase_visual", return_value=True):
            obs, full = reader(frame, rows)
            obs.look()
            self.assert_fallback(obs, full, frame, 0)
        for bad in (None, frame[:, :, 0], frame.astype(np.float32), frame[:100, :100]):
            self.assertEqual(probe_plan_for(SETTLE.probe_pages, bad, PROVIDER), ((), ()))

    def test_reject_receipt_unmapped_boxes_and_untrusted_reads(self):
        frame, rows = mixed_cards(720, 0)
        obs, full = reader(frame, rows)
        self.assertEqual(obs.look().page, "receipt")
        self.assert_fallback(obs, full, frame, 1)
        frame, rows = hub()
        for result, flags in ((PageRead(), {"modal": True}), (PageRead(), {"hazard": True}),
                              (PageRead(provisional=True), {}), (PageRead(facts={"fuel": None}), {}),
                              (PageRead(facts={"cost_unconfirmed": True}), {})):
            catalog = PageCatalog((PageSpec("loot_hub", lambda _: result, **flags),))
            obs, full = reader(frame, rows, HUB.probe_pages, catalog=catalog)
            obs.look()
            self.assert_fallback(obs, full, frame, 1)
        obs, full = reader(frame, rows)
        obs._batch_roi = Mock(side_effect=UnmappedRegion())
        obs.look()
        obs._batch_roi.assert_called_once()
        self.assert_fallback(obs, full, frame, 0)

    def test_new_modal_on_hinted_confirmation_forces_full_but_a_ball_does_not(self):
        for kind in ("dim", "close", "overlay"):
            with self.subTest(kind=kind):
                frame, rows = hub()
                obs, full = reader(frame, rows, HUB.probe_pages)
                self.assertEqual(obs.look().page, "loot_hub")
                self.assertEqual(obs._roi_hint, "loot_hub")
                if kind == "overlay":
                    bind_capture(frame, layout=layout_of_frame(frame), overlay=(540, 300, 730, 420))
                else:
                    frame[:50] = 10
                    if kind == "close":
                        paint_close(frame, 1140, 245, size=48)
                self.assertEqual(obs.look().obs.seq, 2)
                if kind != "close":
                    self.assertEqual((obs.roi_ocr_calls, obs.full_ocr_calls), (2, 0))
                    full.assert_not_called()
                    continue
                self.assertEqual((obs.roi_ocr_calls, obs.full_ocr_calls), (1, 1))
                full.assert_called_once_with(frame)

    def test_probe_budget_keeps_all_guards_and_never_slices_a_page(self):
        frame, _ = hub()
        allowed, rects = probe_plan_for(SETTLE.probe_pages, frame, PROVIDER)
        self.assertEqual(allowed, SETTLE.probe_pages)
        self.assertEqual(len(rects), len(set(rects)))
        for guard in MODAL_GUARD_ROIS:
            self.assertIn(guard.project(layout_of_frame(frame), frame.shape), rects)
        for x, y, r, b in rects:
            self.assertEqual(sum(l <= x and t <= y and u >= r and v >= b for l, t, u, v in rects), 1)
        self.assertLessEqual(PROVIDER.pixel_ratio("loot_garage", frame), .46)
        self.assertEqual(probe_plan_for(("loot_garage",), frame, PROVIDER)[0], ("loot_garage",))
        tall, _ = garage()
        allowed, rects = probe_plan_for(HUB.next_probes["loot_hub"], tall, PROVIDER)
        self.assertEqual(allowed, ("loot_garage",))
        self.assertEqual(rects, PROVIDER.rois_for("loot_garage", tall))

    def test_force_full_and_full_only_take_precedence_over_probes(self):
        frame, rows = hub()
        catalog = PageCatalog((PageSpec("loot_hub", lambda _: PageRead(prefer_full_ocr=True)),))
        obs, full = reader(frame, rows, HUB.probe_pages, catalog=catalog)
        obs.set_probe_pages(("loot_hub", "loot_hub"))
        self.assertEqual(obs._probe_pages, ("loot_hub",))
        obs.look()
        self.assertEqual(obs._full_only, "loot_hub")
        obs.look()
        obs.invalidate_cache()
        obs.look(force_full=True)
        self.assertEqual((obs.roi_ocr_calls, full.call_count), (1, 2))
        obs.set_probe_pages(None)
        self.assertEqual(obs._probe_pages, ())

    def test_unexpected_stop_clears_state_probes(self):
        rig = Rig([])
        self.addCleanup(rig.close)
        replay = RoundReplay(rig)
        engine = replay.job.engine
        run = Run(engine, "daily.loot", LootRound(replay))
        with patch.object(engine, "_poll", side_effect=Stopped):
            with self.assertRaises(Stopped):
                engine._stay(run, SETTLE)
        self.assertEqual(replay.observer._probe_pages, ())


class HudGapTests(unittest.TestCase):
    def test_candidate_is_read_only_and_miss_or_crop_error_uses_host_identify(self):
        frame, rows = shot("结算_奖励")
        obs, full = reader(frame, rows)
        host = NS(observer=obs, identify=Mock(wraps=obs.identify))
        loot = NS(host=host)
        self.assertEqual(LootHost._gap(loot, frame), "receipt:rewards")
        self.assertEqual(obs.last_roi_mode, "result_candidate")
        host.identify.assert_not_called()
        full.assert_not_called()
        for batch in (Mock(return_value=[]), Mock(side_effect=ValueError("crop"))):
            obs._batch_roi = batch
            self.assertEqual(LootHost._gap(loot, frame), "receipt:rewards")
            batch.assert_called_once()
            host.identify.assert_called_once_with(frame)
            host.identify.reset_mock()
        host.observer = NS()
        self.assertEqual(LootHost._gap(loot, frame), "receipt:rewards")
        host.identify.assert_called_once_with(frame)
