"""Offline Track 2 regressions. No input transport is connected."""
from dataclasses import replace
from functools import partial
from importlib.util import find_spec
import os
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

import cv2
import numpy as np

from engine_kit import VirtualClock
from ma9_agent import huawei_overlay as hms
from ma9_agent.engine import mp_pages
from ma9_agent.engine.evidence import Control, Observation, PageCatalog, PageRead, PageSpec
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Stopped, Verdict
from ma9_agent.engine.menu_evidence import button_risk
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.observer import Observer as BaseObserver
from ma9_agent.engine.overlay_pages import _huawei_sdk_ad, _no_more_rewards_notice
from ma9_agent.engine.recovery import Fault, FaultError
from ma9_agent.viewport import bind_capture, layout_of_frame

ROOT = Path(__file__).resolve().parents[2]
DEBUG = ROOT.parents[1]
QA = DEBUG / "qa-v025-112-20261229/y700"
MODELS = Path(os.environ.get("MA9_OCR_MODELS", DEBUG / "mumu-v02-20261227/sprint1600/07/host-fixture/assets/resource/model/ocr"))
CATALOG = DEFAULT_REGISTRY.catalog_for(("daily.loot", "daily.cups", "classic", "series.trial"), root=ROOT)
SIZES = ((1280, 720), (1280, 800), (1280, 802), (1570, 720), (1600, 720))


def word(text, x, y, w=60, h=22):
    return dict(text=text, confidence=.99, box=[x-w//2, y-h//2, w, h])


def canvas(width=1280, height=720, inset=0):
    f = np.full((height, width, 3), 22, np.uint8)
    return bind_capture(f, layout=replace(layout_of_frame(f), safe_inset_left=inset))


def review(seen, name, effect=Effect.DISMISS):
    gate = Gateway(None, None, None)
    gate.tracker.push(seen)
    return gate.review(name, effect).verdict


def read(frame, rows):
    return CATALOG.read(Observation(1, 0., frame, tuple(rows)))


class RiskTests(TestCase):
    def test_activity_notice_only_explains_the_dated_copy_and_only_targets_the_cross(self):
        from ma9_agent.popup_marks import activity_notice
        from ma9_agent.engine.evidence import Risk
        from popup_fixtures import paint_close

        catalog = PageCatalog([PageSpec("notice", activity_notice, modal=True)])
        for width, height in SIZES:
            f = canvas(width, height)
            x, y = round(width*.9), round(height*.16)
            paint_close(f, x, y)
            f[y-36:y-14, 86:134] = (90, 40, 230)
            rows = (word("通知", 110, y-25), word("X", x, y, 18), word("活动", 270, 325, 240, 90),
                    word("计划", 270, 425, 240, 90), word("狂飙寻宝活动公告", 575, 210, 210, 30),
                    word("限时充值活动", 525, 550, 110), word("活动时间：2026年12月31日16:00-2027年1月7日15:59", 710, 571, 480),
                    word("充值达到指定档次，即可领取海量限定福利，实际奖励以具体活动为准。", 740, 592, 540))
            obs = Observation(1, 0., f, rows)
            seen = catalog.read(obs)
            self.assertEqual((seen.raw.level, seen.risk.level), (Risk.OFFER, Risk.CLEAR))
            self.assertEqual(list(seen.read.controls), ["关闭"])
            self.assertLessEqual(max(abs(a-b) for a, b in zip(seen.read.controls["关闭"].point, (x, y))), 1)
            self.assertEqual(review(seen, "关闭"), Verdict.SENT)
            self.assertEqual(review(seen, "充值"), Verdict.HOLD)
            for cue in ("确认", "立即充值", "充值", "购买", "支付", "蓝币", "¥6", "$", "50", "取消", "其他设备"):
                extra = dict(word(cue, 700, 650), confidence=.05)
                self.assertIsNone(activity_notice(replace(obs, rows=rows+(extra,))), cue)
            for bad in (replace(obs, complete=False), replace(obs, ocr_reused=True), replace(obs, rows=rows[1:]),
                        replace(obs, rows=rows+(dict(text="确认充值"),)), replace(obs, rows=rows[:-1]),
                        replace(obs, rows=rows+(word("X", x, y),)), replace(obs, rows=rows[:-2]+rows[-1:])):
                self.assertIsNone(activity_notice(bad))
            covered = bind_capture(f.copy(), overlay=(x-5, y-5, x+5, y+5))
            self.assertIsNone(activity_notice(replace(obs, frame=covered)))
            for color in ((225, 135, 18), (0, 245, 199)):
                copy = f.copy()
                copy[605:645, 600:800] = color
                self.assertIsNone(activity_notice(replace(obs, frame=copy)))
            paint_close(f, x, y, glyph=False)
            self.assertIsNone(activity_notice(obs))

    def test_navy_tabs_and_cards_keep_vivid_token_and_cost_vetoes(self):
        for label in ("每日", "多人", "通行证", "俱乐部", "赛季", "单人", "经典系列赛", "试驾挑战"):
            with self.subTest(label=label):
                page = "hub" if label in ("经典系列赛", "试驾挑战") else "home"
                x, y = 600, 450 if page == "hub" else 660
                f = canvas()
                f[y-30:y+30, x-80:x+80] = (145, 65, 30)
                ctrl = Control(label, (x, y))
                spec = PageSpec(page, lambda obs: PageRead(controls={label: ctrl}))
                cat = PageCatalog([spec])
                obs = Observation(1, 0., f, (word(label, x, y),))
                self.assertEqual(review(cat.read(obs), label, Effect.OPEN), Verdict.SENT)
                self.assertTrue(button_risk(obs, ctrl.point, label=label))
                self.assertTrue(button_risk(obs, ctrl.point, label=label, artwork=True, button_rect=ctrl.box))
                for cost in ("50", "蓝币", "购买", "确认", "¥6", "刷新", "+"):
                    bad = replace(obs, rows=(*obs.rows, word(cost, x+15, y, 24)))
                    self.assertEqual(review(cat.read(bad), label, Effect.OPEN), Verdict.HOLD, cost)
                f[y-6:y+6, x-6:x+6] = (225, 135, 18)
                self.assertEqual(review(cat.read(replace(obs)), label, Effect.OPEN), Verdict.HOLD)

    def test_guide_and_non_artwork(self):
        f = canvas()
        obs = Observation(1, 0., f)
        f[120:136, 192:208] = (190, 175, 10)
        self.assertTrue(button_risk(obs, (200, 128)))
        f[120:136, 192:208] = (244, 115, 12)
        self.assertTrue(button_risk(obs, (200, 128), artwork=True, label="关闭"))


class PauseTests(TestCase):
    def setUp(self):
        self.frames = [canvas() for _ in range(4)]
        self.clock = VirtualClock()
        self.capture = Mock(side_effect=self.frames)
        self.ocr = Mock(side_effect=lambda f: [word("新" if f is self.frames[1] else "旧", 500, 300)])
        self.stale = RuntimeError("java.lang.IllegalStateException: capture_stale")

    def observer(self, reader=lambda obs: PageRead((obs.text,)), **kwargs):
        catalog = PageCatalog([PageSpec("test", reader)])
        return Observer(self.capture, self.ocr, catalog, self.clock, lambda: False, **kwargs)

    def assert_fresh(self, seen):
        self.assertIs(seen.obs.frame, self.frames[1])
        self.assertEqual((seen.page, seen.obs.text, self.capture.call_count), ("test", "新", 2))
        self.assertAlmostEqual(self.clock.now, .06)

    def test_capture(self):
        self.capture.side_effect = [self.stale, self.frames[1]]
        self.assert_fresh(self.observer().look())

    def test_full(self):
        self.ocr.side_effect = [self.stale, [word("新", 500, 300)]]
        self.assert_fresh(Gateway(self.observer(), None, None).look())

    def test_gateway_with_base_observer(self):
        observer = BaseObserver(self.capture, self.ocr, PageCatalog([]), self.clock, lambda: False)
        self.ocr.side_effect = [self.stale, [word("新", 500, 300)]]
        seen = Gateway(observer, None, None).look()
        self.assertIs(seen.obs.frame, self.frames[1])
        self.assertEqual(seen.obs.text, "新")

    def test_identify(self):
        observer = self.observer()
        self.ocr.side_effect = [self.stale, [word("新", 500, 300)]]
        self.assert_fresh(observer.identify(self.capture()))

    def test_hud_gap_never_falls_back_on_stale_pixels(self):
        prov = Mock()
        prov.needs_full_scan.return_value = False
        prov.rois_for.return_value = [(0, 0, 120, 120)]
        observer = self.observer(roi_provider=prov, batch_roi=Mock(side_effect=self.stale))
        fallback = Mock()
        self.assert_fresh(observer.identify_after_hud_gap(self.capture(), fallback=fallback))
        fallback.assert_not_called()

    def test_batch_and_single_roi_restart_with_full_frame(self):
        for method in ("batch_roi", "roi"):
            self.setUp()
            prov = Mock()
            prov.needs_full_scan.return_value = False
            prov.rois_for.return_value = [(0, 0, 120, 120)]
            failing = Mock(side_effect=self.stale)
            observer = self.observer(roi_provider=prov, **{method: failing})
            observer.hint_page("test")
            self.assert_fresh(observer.look())
            self.assertEqual((observer.last_roi_mode, failing.call_count), ("full", 1))
            self.assertIs(self.ocr.call_args.args[0], self.frames[1])

    def test_auxiliary_read_restarts_entire_catalog(self):
        read_line = Mock(side_effect=[self.stale, [], []])
        read_part = Mock(side_effect=[self.stale, []])

        def reader(obs):
            read_line(obs.frame, (30, 20, 60, 30), model="english_v4")
            read_part(obs.frame, (100, 20, 60, 30))
            return PageRead((obs.text,))

        gate = Gateway(self.observer(reader), None, None)
        seen = gate.look()
        self.assertEqual(seen.page, "test")
        self.assertIs(seen.obs.frame, self.frames[2])
        self.assertEqual((read_line.call_count, read_part.call_count, self.ocr.call_count), (3, 2, 3))
        for fn in (read_line, read_part, self.ocr):
            self.assertIs(fn.call_args.args[0], self.frames[2])
        self.assertEqual(gate.tracker.streak, 1)

    def test_exhaustion_is_transient_and_clears_previous_proof(self):
        self.capture.side_effect = None
        self.capture.return_value = canvas()
        gate = Gateway(self.observer(), None, None)
        gate.look()
        self.ocr.side_effect = self.stale
        with self.assertRaises(FaultError) as caught:
            gate.look()
        self.assertEqual((caught.exception.fault, caught.exception.reason), (Fault.TRANSIENT, "capture_stale"))
        self.assertEqual(self.capture.call_count, 5)
        self.assertAlmostEqual(self.clock.now, .18)
        self.assertIsNone(gate.tracker.last)

    def test_optional_accounting_reader_cannot_hide_expired_line(self):
        def receipt(obs, *, read_line):
            try:
                read_line(obs.frame, (10, 20, 30, 40))
            except RuntimeError:
                pass
            return PageRead((obs.text,))

        line = Mock(side_effect=[self.stale, []])
        observer = self.observer(partial(receipt, read_line=line))
        self.assert_fresh(observer.look())
        self.assertIs(line.call_args.args[0], self.frames[1])

    def test_other_failures_are_not_retried(self):
        self.ocr.side_effect = RuntimeError("ocr_unavailable")
        with self.assertRaisesRegex(RuntimeError, "ocr_unavailable"):
            self.observer().look()
        self.ocr.side_effect = Stopped("capture_stale")
        with self.assertRaises(Stopped):
            self.observer().look()
        self.ocr.side_effect = None
        self.ocr.return_value = []
        seen = self.observer(Mock(side_effect=RuntimeError("other"))).look()
        self.assertEqual(seen.note, "reader_error:test:RuntimeError")
        self.assertEqual(self.clock.now, 0)


class OverlayTests(TestCase):
    def test_challenge_isolated_from_backdrop_but_never_spend(self):
        for w, h in SIZES:
            x, y = w//2, h//2
            f = canvas(w, h)
            rows = (word("目前没有更多可获得奖励", x, y-100, 360),
                    word("仍然挑战", x+85, y+160, 111), word("挑战其他赛事", x+320, y+160, 148),
                    word("升级", 130, 660))
            seen = read(f, rows)
            self.assertEqual((seen.page, seen.facts.get("kind")), ("notice", "no_more_rewards"), seen.note)
            self.assertEqual(review(seen, "仍然挑战"), Verdict.SENT)
            for text, px, py in (("升级", x, y), ("购买", x, y), ("蓝币", 130, 630),
                                 ("¥30", x, y), ("50", x+65, y+160)):
                self.assertIsNone(_no_more_rewards_notice(Observation(1, 0., f, (*rows, word(text, px, py)))), text)
            f[y+150:y+170, x+72:x+92] = (245, 115, 15)
            self.assertIsNone(_no_more_rewards_notice(Observation(1, 0., f, rows)))

    def test_only_dismiss_verified_centered_hms_poster(self):
        for w, h in SIZES:
            for inset in ((0, 81) if w > 1280 else (0,)):
                f = canvas(w, h, inset)
                x, y = w//2, h//2
                cx, cy = x+270, y-137
                ring = f[cy-16:cy+16, cx-16:cx+16]
                ring[hms._CLOSE > 0] = 160
                provider = word("内容由华为游戏中心提供", x, y+130, 168)
                rows = (provider, word("点击图文区域跳转活动页面", x, y+110, 194))
                seen = read(f, rows)
                self.assertEqual(seen.facts.get("reason"), "huawei_sdk_ad", seen.note)
                self.assertEqual(list(seen.read.controls), ["X"])
                self.assertEqual(seen.read.controls["X"].point, (cx, cy))
                self.assertEqual(review(seen, "X"), Verdict.SENT)
                for bad in (rows[:1], rows[1:], (*rows, word("支付", x, y))):
                    self.assertIsNone(_huawei_sdk_ad(Observation(1, 0., f, bad)))
                bx, by = x+208, y+151
                f[by-10:by+10, bx-10:bx+10][hms._EMPTY > 0] = 160
                words = [provider, word(hms.LABEL, bx+100, by, 172)]
                self.assertEqual(hms.observe(f, words), hms.Overlay(False, (bx, by), (cx, cy)))
                f[y-16:y+16, x-16:x+16] = ring
                ring[:] = 22
                self.assertIsNone(_huawei_sdk_ad(Observation(2, 0., f, tuple(words))))


class MatchingTests(TestCase):
    def test_unnamed_vs_patch_yields_to_menu_evidence(self):
        f = canvas()
        f[320:378, 597:677] = (190, 90, 140)
        f[320:340, 597:677] = 240
        self.assertFalse(mp_pages.matching(Observation(1, 0., f)).facts["matchmaking"])
        tabs = tuple(word(t, x, 660) for t, x in zip(("赛季", "每日", "多人", "俱乐部"), (320, 540, 740, 945)))
        self.assertEqual(read(f, tabs).page, "home")
        for text in ("车辆选择", "选择参与此赛事的车辆", "每日赛事", "精选奖励"):
            obs = Observation(1, 0., f, (word(text, 200, 120),))
            self.assertIsNone(mp_pages.matching(obs))
            named = replace(obs, rows=(*obs.rows, word("正在匹配", 620, 430)))
            self.assertTrue(mp_pages.matching(named).facts["matchmaking"])
        with patch.object(mp_pages, "selected_league", return_value=object()):
            self.assertIsNone(mp_pages.matching(Observation(1, 0., f)))
        with patch.object(mp_pages, "_wallet", return_value=dict(blue_tokens=10, coins=20)):
            self.assertIsNone(mp_pages.matching(Observation(1, 0., f, (word("主页", 1240, 30),))))


@skipUnless(find_spec("onnxruntime") and QA.is_dir() and (MODELS / "det.onnx").is_file(),
            "optional ONNX runtime, OCR models and Y700 QA captures required")
class RecordedTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from tools.replay_android_ocr import AndroidReplayOcr
        cls.ocr = AndroidReplayOcr(MODELS)

    def image(self, name):
        path = QA / (name + ".png")
        if not path.is_file():
            self.skipTest(str(path))
        return cv2.resize(cv2.imdecode(np.fromfile(path, np.uint8), 1), (1280, 802), interpolation=cv2.INTER_AREA)

    def test_garage_and_hub(self):
        garage = self.image("H3_huawei_queue4_03_43s")
        seen = read(garage, self.ocr(garage))
        self.assertEqual((seen.page, seen.note, seen.facts.get("league")), ("garage", "", "传奇"))
        hub = self.image("Y1_tap_splash_loot_02_18s")
        seen = read(hub, self.ocr(hub))
        self.assertEqual((seen.page, seen.note), ("hub", ""))
        for name in ("赛季", "每日", "通行证", "俱乐部", "单人", "经典系列赛", "试驾挑战"):
            self.assertEqual(review(seen, name, Effect.OPEN), Verdict.SENT, name)

    def test_real_challenge_with_and_without_bleed(self):
        f = self.image("Y4_tap_ball_loot_1race_03_35s")
        rows = self.ocr(f)
        for evidence in (rows, [*rows, word("升级", 130, 660)]):
            seen = read(f, evidence)
            self.assertEqual((seen.page, seen.facts.get("kind")), ("notice", "no_more_rewards"), seen.note)
            self.assertEqual(review(seen, "仍然挑战"), Verdict.SENT)

    def test_real_hms_and_padded_phone(self):
        f = self.image("33_huawei_launched")
        wide = cv2.copyMakeBorder(f[41:-41], 0, 0, 160, 160, cv2.BORDER_CONSTANT)
        for frame, expected in ((f, (906, 256)), (wide, (1066, 215))):
            rows = self.ocr(frame)
            self.assertFalse(hms.observe(frame, rows).checked)
            for left in ((0, 81) if frame is wide else (0,)):
                view = bind_capture(frame.copy(), layout=replace(layout_of_frame(frame), safe_inset_left=left))
                seen = read(view, rows)
                self.assertEqual((seen.page, seen.facts.get("reason")), ("purchase", "huawei_sdk_ad"), seen.note)
                self.assertEqual(list(seen.read.controls), ["X"])
                self.assertLessEqual(max(abs(a-b) for a,b in zip(seen.read.controls["X"].point, expected)), 2)
                self.assertEqual(review(seen, "X"), Verdict.SENT)
