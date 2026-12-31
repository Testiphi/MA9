"""Offline regressions with a recording-only transport and optional private captures."""
from dataclasses import replace
from functools import partial
import os
from pathlib import Path
from unittest import SkipTest, TestCase, skipUnless
from unittest.mock import Mock

import cv2
import numpy as np

from engine_kit import Screen, VirtualClock
from ma9_agent import ocr_regions
from ma9_agent.daily_event_screen import _scaled_template
from ma9_agent.engine.classic_detail_reader import read_detail_roi_words
from ma9_agent.engine.daily_event_pages import _non_footnote_pass_locked
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Verdict
from ma9_agent.engine.menu_evidence import button_risk, positive_spend_modal
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.page_rois import ATLAS_PAD, UnmappedRegion, read_roi_batch
from ma9_agent.engine.solo_finish import record_result
from ma9_agent.screen_evidence import back_arrow_point
from ma9_agent.screen_risk import auto_claim_footnote_rows
from ma9_agent.viewport import bind_capture, capture_canvas, layout_of_frame
import test_gallery_evidence
from test_loot_accounting_path import ScriptedLoot
from test_loot_degraded_gallery import _fixture
from test_mumu_result_probes import ad, frame as ad_frame
from test_loot_fast_path import word

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT.parent / "v02-integration/debug/v024"
CATALOG = DEFAULT_REGISTRY.catalog_for(("daily.loot", "daily.cups", "classic"), root=ROOT)


def read(frame, rows):
    return CATALOG.read(Observation(1, 0., frame, tuple(rows)))


def review(seen, control="继续", effect=Effect.CONTINUE):
    gate = Gateway(None, None, None)
    gate.tracker.push(seen)
    return gate.review(control, effect).verdict


class SyntheticVision(TestCase):
    def test_back_arrow_across_aspects_and_cutouts(self):
        for w, h, inset in ((1280, 720, 0), (1280, 800, 0), (1600, 720, 59), (1600, 720, 81)):
            frame, _, _ = _fixture((w, h, inset), "selected")
            self.assertEqual(back_arrow_point(frame), (40+inset, 30))

    def test_auxiliary_task_is_an_exitable_menu(self):
        f, _, _ = _fixture((1280, 720, 0), "selected")
        f[88:138, 1160:1210] = (80, 10, 230)
        rows = [word("辅助车任务", 110, 90, 175), word("X", 1173, 99, 24)]
        seen = read(f, rows)
        self.assertEqual(seen.page, "menu")
        self.assertEqual(set(seen.read.controls), {"返回", "关闭"})
        self.assertEqual(review(seen, "关闭", Effect.DISMISS), Verdict.SENT)

    def test_pass_note_needs_no_balances_but_locked_event_has_no_race(self):
        f = np.full((720, 1280, 3), 30, np.uint8)
        f[625:690, 1000:1250] = (18, 244, 184)
        note = word("在活动期间购买至尊通行证即可自动领取", 210, 639, 360)
        rows = [word("最佳用时", 52, 635, 110), word("单人奖励", 800, 176, 125), note,
                word("写你车辆匹配的所有条件", 210, 668, 225), word("比赛", 1090, 640, 65)]
        self.assertNotIn(note, auto_claim_footnote_rows(rows, f))
        self.assertFalse(_non_footnote_pass_locked(Observation(1, 0., f, tuple(rows[2:])))[0])
        self.assertTrue(_non_footnote_pass_locked(Observation(1, 0., f, (*rows[:-1], word("倒计时", 110, 202))))[0])

    def test_artwork_does_not_exempt_payment_or_tokens(self):
        f = np.full((720, 1280, 3), 30, np.uint8)
        obs = Observation(1, 0., f, (word("巅峰赛事:NISSAN GTR-50", 90, 115, 220),))
        for label in ("关闭", "战利品卡片"):
            check = partial(button_risk, point=(200, 128), label=label, artwork=True)
            self.assertFalse(check(obs))
            self.assertTrue(check(replace(obs, rows=(word("支付", 175, 115, 50),))))
            marked = f.copy()
            marked[118:138, 190:210] = (240, 112, 13)
            self.assertTrue(check(replace(obs, frame=marked)))

    def test_atlas_seam_clips_both_edges_and_unmapped_falls_back(self):
        f = np.zeros((720, 1280, 3), np.uint8)
        rects = [(100, 100, 200, 160)]
        for x, want in ((-8, [100, 110, 2, 26]), (104, [198, 110, 2, 26])):
            rows = read_roi_batch(lambda _: [word("开始", x, ATLAS_PAD+10, 16)], f, rects)
            self.assertEqual(rows[0]["box"], want)
        with self.assertRaises(UnmappedRegion):
            read_roi_batch(lambda _: [word("开始", 200, 50)], f, rects)
        fallback = Mock(return_value=[word("TOUCHDRIVE")])
        batch = Mock(side_effect=UnmappedRegion())
        self.assertEqual(read_detail_roi_words(None, f, fallback, read_batch=batch), fallback.return_value)
        fallback.assert_called_once_with(None, f, ocr_regions.on_frame(f, ocr_regions.DETAIL))

    def test_passive_conversions_and_real_dialog_boundaries(self):
        f = np.full((720, 1280, 3), 30, np.uint8)
        f[612:690, 1000:1250] = 245
        rows = [word("恭喜", 571, 35), word("你获得了这些奖励", 534, 75, 210),
                word("交易价格:", 415, 460), word("T29", 416, 500), word("继续", 1095, 640, 60)]
        seen = read(f, rows)
        self.assertFalse(positive_spend_modal(seen))
        self.assertEqual(review(seen), Verdict.SENT)
        for cue in ("¥6", "￥30", "$2", "€5", "35元", "付款", "50蓝币", "购买", "消耗", "35"):
            self.assertNotEqual(review(read(f, [*rows, word(cue, 1180, 636, 48)])), Verdict.SENT, cue)
        for cash in ("¥9", "€30", "￥30", "99元", "$99"):
            suspect = read(f, [*rows, word(cash, 125, 245, 65)])
            self.assertTrue(positive_spend_modal(suspect))
            self.assertNotEqual(review(suspect), Verdict.SENT)
        for cue in ("收银台", "补充票券", "加油", "掉落几率", "断网", "异地登录"):
            self.assertTrue(positive_spend_modal(read(f, [*rows, word(cue, 560, 170)])), cue)
        for bright in (20, 245):
            f[:60] = bright
            f[440:505, 230:520] = 255
            f[440:505, 749:1039] = (18, 244, 184)
            dialog = read(f, [*rows, word("是否花费", 578, 240)])
            self.assertTrue(positive_spend_modal(dialog.obs))
            self.assertNotEqual(review(dialog), Verdict.SENT)

    def test_gallery_entry_states_and_neighbour_prices(self):
        f, rows, (x, y) = _fixture((1280, 720, 0), "selected")
        rows += [word("领取", x+86, y-10, 44), word("9票", x-150, y-10, 60)]
        def check(frame, expected, words=rows):
            seen = read(frame, words)
            self.assertTrue(seen.facts["loot_selected"])
            self.assertEqual(seen.facts["entry_state"], expected)
            self.assertEqual("战利品入口" in seen.read.controls, expected.endswith("_ready"))
            return seen
        ready = check(f, "enter_ready")
        priced = read(f, [*rows, word("¥9", x-150, y-10, 60)])
        self.assertNotEqual(review(priced, "战利品入口", Effect.OPEN), Verdict.SENT)
        self.assertEqual(review(ready, "战利品入口", Effect.OPEN), Verdict.SENT)
        check(f, "button_risk_vetoed", [*rows, word("5", x+56, y-10, 15)])
        check(bind_capture(f.copy(), overlay=(x+69, y-20, x+97, y+5)), "button_occluded_by_overlay")
        check(f, "title_without_action", [r for r in rows if r["text"] != "进入"])
        f[y-22:y+22, x-85:x+85] = (5, 205, 250)
        check(f, "claim_not_matched")
        f[y-22:y+22, x-85:x+85] = 33
        faded = check(f, "enter_ready")
        self.assertEqual(faded.read.controls["战利品入口"].size, (62, 32))
        check(f, "button_risk_vetoed", [*rows, word("付款", x-15, y-10, 30)])
        check(bind_capture(f.copy(), overlay=(x+21, y, x+39, y+22)), "button_occluded_by_overlay")
        check(f, "no_green_button", [r for r in rows if r["text"] != "进入"])

    def test_only_underlined_loot_claim_can_be_selected(self):
        for h, width, scale in ((720, 1280, 1.), (802, 1280, 802/720),
                                (720, 1600, 1.25**.5), (720, 1600, 1.25)):
            with self.subTest(shape=(h, width), scale=scale):
                tile = test_gallery_evidence.SelectedLootChecks.tile(h, x=450)
                f = cv2.copyMakeBorder(tile.frame, 0, 0, 0, width-1280, cv2.BORDER_CONSTANT, value=(40, 40, 40))
                y = h - round(49*h/720)
                art = _scaled_template(test_gallery_evidence.IMAGES, "promo_loot_card", round(scale, 3))
                a, b = art.shape[:2]
                left, top = 450-b//2, y-122-a//2
                f[y-220:y-30, 330:570] = 30
                f[top:top+a, left:left+b] = art
                f[y-17:y+17, 570:770] = (5, 205, 250)
                rows = [*tile.rows, word("领取", 646, y-12, 48), word("35票", 700, y-12, 60)]
                seen = read(f, rows)
                self.assertEqual(seen.facts["entry_state"], "claim_ready")
                priced = read(f, [*rows, word("¥35", 700, y-12, 60)])
                self.assertNotEqual(review(priced, "战利品入口", Effect.OPEN), Verdict.SENT)
                self.assertEqual(seen.read.controls["战利品入口"].point, (450, y))
                self.assertEqual(review(seen, "战利品入口", Effect.OPEN), Verdict.SENT)
                f[y-17:y+17, 570:770] = (33, 240, 166)
                mixed = [*tile.rows, word("进入", 646, y-12, 48)]
                self.assertEqual(read(f, mixed).facts["entry_state"], "claim_ready")
                f[y-17:y+17, 570:770] = (5, 205, 250)
                f[y+24:, 340:560] = 30
                self.assertEqual(read(f, rows).facts["entry_state"], "claim_not_matched")

    def test_static_total_replaces_rolling_amount_only_on_delivery(self):
        f = ad_frame(dim=True)
        f[576:688, 1100:1518] = 255
        rows = [dict(r, text="+4,200") if r["text"] == "4,200" else r for r in ad()]
        seen = read(f, [*rows, word("错失机会", 1278, 620, 122)])
        self.assertEqual((seen.page, seen.facts["base_coins"]), ("triple_offer", 4200))
        self.assertEqual(set(seen.read.controls), {"错失机会"})
        result = dict(coins_earned=3847)
        record = record_result(result, seen.page)
        record(seen.facts, False)
        record(dict(seen.facts, triple_coins=13500), True)
        self.assertEqual(result["coins_earned"], 3847)
        record(seen.facts, True)
        self.assertEqual(result["coins_earned"], 4200)

    def test_solo_booking_after_decline(self):
        class Round(ScriptedLoot):
            def screen(self):
                if self.page == "triple_offer":
                    return Screen(self.page, dict(base_coins=4200, triple_coins=12600), buttons=("错失机会",))
                if self.page == "rewards":
                    return Screen(self.page, dict(coins_earned=3847, race_time="00:31.000"), buttons=("继续",))
                return super().screen()

            def tap(self, *args):
                if self.page == "rewards":
                    self.page = "triple_offer"
                    return True
                if self.page == "triple_offer":
                    self.page = "rewards"
                return super().tap(*args)

        run = Round([(905, 20200)])
        self.addCleanup(run.rig.close)
        result = run.execute()
        self.assertEqual((result[2], run.launches, result[-1]["coins_earned"]), ("completed", 1, 4200))


@skipUnless(SAMPLES.is_dir(), "private v024 screenshots are optional")
class RecordedVision(TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import onnxruntime
        except ImportError as exc:
            raise SkipTest("onnxruntime not installed") from exc
        from tools.replay_android_ocr import AndroidReplayOcr

        models = Path(os.environ.get("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr"))
        if not (models / "det.onnx").is_file():
            models = ROOT.parents[1] / "mumu-v02-20261227/sprint1600/07/host-fixture/assets/resource/model/ocr"
        cls.ocr = AndroidReplayOcr(models)

    def image(self, name):
        path = SAMPLES / (name + ".png")
        if not path.exists():
            self.skipTest(name + " unavailable")
        return capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), 1))[0]

    def test_detail_atlas_and_back(self):
        f = self.image("M16classicFail")
        rows = read_detail_roi_words(None, f, lambda ctx, image, roi: self.ocr(image, roi),
                                     read_batch=partial(read_roi_batch, self.ocr))
        self.assertEqual(read(f, rows).page, "detail")
        self.assertEqual(back_arrow_point(f), (40, 30))
        wide = self.image("M20mp_07")
        for left in (0, 59, 81):
            view = bind_capture(wide.copy(), layout=replace(layout_of_frame(wide), safe_inset_left=left))
            self.assertEqual(back_arrow_point(view), (101, 35))

    def test_auxiliary_quest_exit(self):
        for name in ("M20ClQuest", "M20Ptr_12"):
            f = self.image(name)
            seen = read(f, self.ocr(f))
            self.assertEqual(seen.page, "menu")
            self.assertEqual(review(seen, "返回", Effect.BACK), Verdict.SENT)
            self.assertEqual(review(seen, "关闭", Effect.DISMISS), Verdict.SENT)

    def test_green_entry_at_all_insets(self):
        f = self.image("M20LP4")
        for left in (0, 59, 81):
            view = bind_capture(f.copy(), layout=replace(layout_of_frame(f), safe_inset_left=left))
            seen = read(view, self.ocr(view))
            self.assertEqual(seen.facts["entry_state"], "enter_ready")
            self.assertEqual(review(seen, "战利品入口", Effect.OPEN), Verdict.SENT)

    def test_guide_dispatch_once(self):
        f = self.image("M16Daily2")
        taps = []
        observer = Observer(lambda: f, self.ocr, CATALOG, VirtualClock(), lambda: False)
        gate = Gateway(observer, lambda x, y: taps.append((x, y)) or True, None)
        seen = gate.look()
        self.assertTrue(seen.facts["guide"])
        self.assertFalse(button_risk(seen.obs, (410, 192), artwork=True, label="关闭"))
        self.assertEqual(gate.press("关闭引导", Effect.DISMISS).verdict, Verdict.SENT)
        self.assertEqual(taps, [(200, 128)])

    def test_poster_and_cup_footnote(self):
        f = self.image("M16PromoCups")
        seen = read(f, self.ocr(f))
        self.assertEqual(seen.page, "daily_gallery")
        self.assertNotIn("战利品入口", seen.read.controls)
        self.assertEqual(review(seen, "返回", Effect.BACK), Verdict.SENT)
        f = self.image("M16CupHub")
        rows = self.ocr(f)
        seen = read(f, rows)
        self.assertIs(seen.facts["pass_locked"], False)
        self.assertEqual(review(seen, "选车", Effect.OPEN), Verdict.SENT)
        self.assertFalse(any("购买至尊通行证" in r["text"] for r in auto_claim_footnote_rows(rows, f)))

    def test_receipt_four_crops_and_local_fuses(self):
        raw = self.image("Mreceipt1")
        left_crop = raw[:, 64:]
        for src in (raw, left_crop, raw[:, :-64], raw[24:], raw[:-24]):
            with self.subTest(shape=src.shape):
                f = capture_canvas(src.copy())[0]
                rows = self.ocr(f)
                seen = read(f, rows)
                if src is left_crop:
                    self.assertEqual(seen.page, "receipt")
                if seen.page is None:
                    self.assertNotEqual(review(seen), Verdict.SENT)
                    self.assertNotIn("继续", seen.read.controls)
                    continue
                self.assertEqual(seen.page, "receipt")
                self.assertEqual(review(seen), Verdict.SENT)
                x, y = seen.read.controls["继续"].point
                covered = bind_capture(f.copy(), overlay=(x-85, y-25, x-48, y+16))
                self.assertNotEqual(review(read(covered, rows)), Verdict.SENT)
                for cue in ("支付", "¥68", "蓝币", "50"):
                    self.assertNotEqual(review(read(f, [*rows, word(cue, x+42, y-12, 36)])), Verdict.SENT)
                for color in ((255, 255, 255), (0, 160, 245), (26, 220, 125)):
                    extra = f.copy()
                    extra[y-28:y+28, 100:304] = color
                    self.assertNotEqual(review(read(extra, rows)), Verdict.SENT)
                f[y-12:y+13, x+50:x+75] = (243, 111, 16)
                self.assertNotEqual(review(read(f, rows)), Verdict.SENT)
