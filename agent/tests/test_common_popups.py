"""Offline unit tests for common popup enumeration, classifier, dismisser, and merged Gauntlet strategies."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from types import SimpleNamespace

import numpy as np

from popup_fixtures import paint_close

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.common_popups import (
    CommonPopupKind,
    POPUP_CATALOG,
    POPUP_COORDS_720P,
    POPUP_PRIORITY_ORDER,
    PopupActionKind,
    classify_common_popup,
    dismiss_common_popups,
    find_modal_pink_close_x,
    is_in_race_pause_menu_visual,
    is_season_carousel_confirm_lit,
    is_season_carousel_visual,
    is_syndicate_hazard_full_visual,
    is_yellow_promo_visual,
)
from ma9_agent.mea_strategy import MEAStrategyPlanner
from ma9_agent.runtime_config import RuntimeConfig


def _word(text: str, box: tuple[int, int, int, int] = (400, 300, 200, 40), conf: float = 0.96) -> dict:
    return {"text": text, "box": list(box), "confidence": conf}


def _blank_bgr() -> np.ndarray:
    return np.zeros((720, 1280, 3), dtype=np.uint8)


def _frame_with_pink_close_x(cx: int = 1090, cy: int = 210, *, glyph=True) -> np.ndarray:
    img = _blank_bgr()
    paint_close(img, cx, cy, glyph=glyph)
    return img


def _frame_yellow_promo() -> np.ndarray:
    img = _blank_bgr()
    # Dark side bars at (77,336) and (1200,336) -> already black
    # Bright yellow promo corners RGB(245,215,30) -> BGR(30,215,245)
    for x, y in ((192, 96), (1103, 96), (192, 614), (1103, 614)):
        img[y - 20 : y + 20, x - 20 : x + 20] = (30, 215, 245)
    # Red X at (1079,117) RGB(220,45,60) -> BGR(60,45,220)
    img[95:140, 1058:1102] = (30, 215, 245)
    for d in range(-13, 14):
        for x in (1079 + d, 1079 - d):
            img[116+d:119+d, x-1:x+2] = (60, 45, 220)
    return img


def _frame_season_carousel(*, confirm_lit: bool = False) -> np.ndarray:
    img = _blank_bgr()
    # Top dark navy RGB(15, 35, 65) -> BGR(65, 35, 15)
    img[0:60, :] = (65, 35, 15)
    # Bottom pager background RGB(12, 30, 60) -> BGR(60, 30, 12)
    img[600:670, 420:860] = (60, 30, 12)
    # 5 pager dots at y=620 spaced by 48px: 1 bright + 4 dim
    dot_xs = (520, 568, 616, 664, 712)
    for idx, cx in enumerate(dot_xs):
        bgr = (225, 220, 215) if idx == (4 if confirm_lit else 0) else (100, 75, 70)
        img[615:626, cx - 5 : cx + 6] = bgr
    if confirm_lit:
        # Lime confirm button RGB(195, 240, 40) -> BGR(40, 240, 195)
        img[495:555, 960:1165] = (40, 240, 195)
    return img


def _frame_syndicate_hazard_full() -> np.ndarray:
    img = _blank_bgr()
    img[255:285, 250:280] = (40, 145, 230)  # orange shield RGB(230,145,40)
    img[185:215, 1005:1035] = (40, 40, 210)  # red close bg RGB(210,40,40)
    return img


def _frame_in_race_pause_menu() -> np.ndarray:
    img = _blank_bgr()
    img[:, :] = (50, 35, 25)  # dark navy background
    for y in (216, 317, 422, 528, 634):
        img[y - 12 : y + 12, 970:1220] = (245, 245, 245)
    return img


class _FakeJob:
    def __init__(self, succeeded: bool = True) -> None:
        self.succeeded = succeeded

    def wait(self) -> "_FakeJob":
        return self


class _FakeController:
    def __init__(self) -> None:
        self.clicks: list[tuple[int, int]] = []
        self.swipes: list[tuple[int, int, int, int, int]] = []

    def post_click(self, x: int, y: int) -> _FakeJob:
        self.clicks.append((int(x), int(y)))
        return _FakeJob(True)

    def post_swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int) -> _FakeJob:
        self.swipes.append((int(x1), int(y1), int(x2), int(y2), int(duration)))
        return _FakeJob(True)


class CommonPopupCatalogTest(unittest.TestCase):
    def test_catalog_covers_every_enum_member_and_is_strictly_ordered(self) -> None:
        self.assertEqual(set(POPUP_CATALOG.keys()), set(CommonPopupKind))
        self.assertEqual(len(POPUP_PRIORITY_ORDER), len(CommonPopupKind))
        priorities = [POPUP_CATALOG[k].priority for k in POPUP_PRIORITY_ORDER]
        self.assertEqual(priorities, sorted(priorities))
        self.assertEqual(len(priorities), len(set(priorities)))
        # Concurrent login & forbidden purchase must be top-2 priority
        self.assertEqual(POPUP_PRIORITY_ORDER[0], CommonPopupKind.CONCURRENT_LOGIN)
        self.assertEqual(POPUP_PRIORITY_ORDER[1], CommonPopupKind.FORBIDDEN_PURCHASE)


class CommonPopupClassifierTest(unittest.TestCase):
    def test_wrapped_level_mission_waits_only_with_a_positioned_suffix(self):
        from ma9_agent.common_popups import pass_toast
        from ma9_agent.navigation import route
        frame = _blank_bgr()
        base = [_word("级别", (482,132,83,46)), _word("05", (554,121,92,61)),
                _word("现已解锁", (633,131,163,51)), _word("已完成√", (213,644,129,33)),
                _word("还差146点传奇点数就能达到下", (874,590,336,33))]
        self.assertFalse(pass_toast(frame, base))
        for suffix in ("级别", "一级别"):
            rows = [*base, _word(suffix, (1178,620,56,29))]
            self.assertTrue(pass_toast(frame, rows))
            self.assertEqual(route(frame, rows, "gauntlet", None), ("animation", None))
            for risk in ("确认", "¥40", "购买", "补油", "充值", "网络中断"):
                self.assertFalse(pass_toast(frame, [*rows, _word(risk, conf=.1)]))
        for bad in (_word("级别"), _word("级别", (1178,620,56,29), .6),
                    _word("别", (1178,620,56,29)), _word("级别", (1178,608,56,24))):
            self.assertFalse(pass_toast(frame, [*base, bad]))

    def test_concurrent_login_preempts_generic_close_x(self) -> None:
        frame = _frame_with_pink_close_x()
        words = [
            _word("并行存取行为", (300, 210, 260, 40)),
            _word("该账号已在另一台设备登录", (300, 360, 420, 40)),
        ]
        det = classify_common_popup(words, frame=frame)
        self.assertIsNotNone(det)
        assert det is not None
        self.assertEqual(det.kind, CommonPopupKind.CONCURRENT_LOGIN)
        self.assertEqual(det.action, PopupActionKind.HANDOFF_CALLER)

    def test_forbidden_purchase_cancel_close_x_and_abort_safe(self) -> None:
        # With Cancel button -> CLICK_TARGET on Cancel
        words_cancel = [
            _word("确认购买", (400, 175, 200, 40)),
            _word("是否消耗 50 蓝币", (400, 280, 260, 40)),
            _word("取消", (380, 535, 100, 40)),
            _word("50", (800, 535, 80, 40)),
        ]
        det = classify_common_popup(words_cancel)
        assert det is not None
        self.assertEqual(det.kind, CommonPopupKind.FORBIDDEN_PURCHASE)
        self.assertEqual(det.action, PopupActionKind.CLICK_TARGET)
        self.assertEqual(det.target, (430, 555))

        # Without Cancel button but with pink close X -> CLICK_CLOSE_X
        words_no_cancel = [
            _word("PURCHASE", (400, 175, 200, 40)),
            _word("SPEND 100 TOKENS", (400, 280, 260, 40)),
            _word("100", (800, 535, 80, 40)),
        ]
        det_x = classify_common_popup(words_no_cancel, frame=_frame_with_pink_close_x(1090, 200))
        assert det_x is not None
        self.assertEqual(det_x.kind, CommonPopupKind.FORBIDDEN_PURCHASE)
        self.assertEqual(det_x.action, PopupActionKind.CLICK_CLOSE_X)
        self.assertIsNotNone(det_x.target)

        # Without Cancel and without close X -> ABORT_SAFE
        det_abort = classify_common_popup(words_no_cancel, frame=_blank_bgr())
        assert det_abort is not None
        self.assertEqual(det_abort.kind, CommonPopupKind.FORBIDDEN_PURCHASE)
        self.assertEqual(det_abort.action, PopupActionKind.ABORT_SAFE)

    def test_refill_modal_default_close_vs_opt_in_free(self) -> None:
        words = [
            _word("补充门票", (500, 160, 180, 40)),
            _word("免费补充", (360, 480, 150, 40)),
            _word("观看广告", (720, 480, 150, 40)),
        ]
        det_default = classify_common_popup(words, allow_free_refill=False)
        assert det_default is not None
        self.assertEqual(det_default.kind, CommonPopupKind.REFILL_MODAL)
        self.assertEqual(det_default.action, PopupActionKind.CLICK_CLOSE_X)

        det_free = classify_common_popup(words, allow_free_refill=True)
        assert det_free is not None
        self.assertEqual(det_free.kind, CommonPopupKind.REFILL_MODAL)
        self.assertEqual(det_free.action, PopupActionKind.CLICK_TARGET)
        self.assertEqual(det_free.target, POPUP_COORDS_720P["refill_ticket_left"])

    def test_visual_popups_and_common_text_families(self) -> None:
        # Pink close X
        pt = find_modal_pink_close_x(_frame_with_pink_close_x(1088, 204))
        self.assertIsNotNone(pt)
        assert pt is not None
        self.assertAlmostEqual(pt[0], 1088, delta=3)
        self.assertAlmostEqual(pt[1], 204, delta=3)

        # Yellow promo
        self.assertTrue(is_yellow_promo_visual(_frame_yellow_promo()))
        det_y = classify_common_popup([], frame=_frame_yellow_promo())
        assert det_y is not None
        self.assertEqual(det_y.kind, CommonPopupKind.YELLOW_PROMO_POPUP)

        # Syndicate hazard full
        self.assertTrue(is_syndicate_hazard_full_visual(_frame_syndicate_hazard_full()))
        det_h = classify_common_popup([], frame=_frame_syndicate_hazard_full())
        assert det_h is not None
        self.assertEqual(det_h.kind, CommonPopupKind.SYNDICATE_HAZARD_FULL)

        # Season update carousel
        self.assertTrue(is_season_carousel_visual(_frame_season_carousel(confirm_lit=False)))
        self.assertFalse(is_season_carousel_confirm_lit(_frame_season_carousel(confirm_lit=False)))
        self.assertTrue(is_season_carousel_confirm_lit(_frame_season_carousel(confirm_lit=True)))
        det_c = classify_common_popup([], frame=_frame_season_carousel(confirm_lit=False))
        assert det_c is not None
        self.assertEqual(det_c.kind, CommonPopupKind.SEASON_UPDATE_CAROUSEL)
        self.assertEqual(det_c.action, PopupActionKind.SWIPE_TO_END_AND_CONFIRM)

        # In-race pause menu
        self.assertTrue(is_in_race_pause_menu_visual(_frame_in_race_pause_menu()))
        det_p = classify_common_popup(
            [_word("继续比赛", (1020, 205, 160, 40)), _word("退出比赛", (1020, 615, 160, 40))],
            frame=_frame_in_race_pause_menu(),
        )
        assert det_p is not None
        self.assertEqual(det_p.kind, CommonPopupKind.IN_RACE_PAUSE_MENU)

        # Representative OCR-driven popups
        cases = [
            ([_word("欢迎来到擂台赛")], CommonPopupKind.GAUNTLET_WELCOME_GUIDE),
            ([_word("稍后查看", (280, 500, 120, 40))], CommonPopupKind.CHECK_IT_LATER_UNLOCK),
            ([_word("活动已结束"), _word("领取", (600, 630, 80, 40))], CommonPopupKind.EVENT_ENDED_CONVERT),
            ([_word("欢迎加入俱乐部"), _word("确定", (1080, 610, 80, 40))], CommonPopupKind.WELCOME_CLUB),
            ([_word("俱乐部里程碑"), _word("稍后领取", (400, 580, 120, 40))], CommonPopupKind.CLUB_MILESTONE),
            ([_word("不再提示", (180, 630, 120, 40)), _word("知道了", (1100, 630, 100, 40))],
             CommonPopupKind.GAMEPLAY_MECHANIC_TIP),
            ([_word("连接已断开"), _word("继续", (1020, 635, 100, 40))], CommonPopupKind.DISCONNECTED_RESULT),
            ([_word("服务器错误"), _word("无法在服务器上执行")], CommonPopupKind.SERVER_ERROR),
            ([_word("网络连接失败"), _word("重试", (600, 500, 100, 40))], CommonPopupKind.CONNECTION_ERROR),
        ]
        for words, expected_kind in cases:
            det = classify_common_popup(words)
            self.assertIsNotNone(det, f"expected {expected_kind}")
            assert det is not None
            self.assertEqual(det.kind, expected_kind)

    def test_settlement_requires_opt_in_and_blocks_spend_words(self) -> None:
        words = [_word("点击任意位置继续", (460, 640, 320, 40))]
        self.assertIsNone(classify_common_popup(words, allow_settlement=False))
        det = classify_common_popup(words, allow_settlement=True)
        assert det is not None
        self.assertEqual(det.kind, CommonPopupKind.SETTLEMENT_CONTINUE)

        # Spend word in settlement must not be clicked
        bad_words = [_word("购买礼包 继续", (960, 640, 220, 40))]
        blocked = classify_common_popup(bad_words, allow_settlement=True)
        self.assertEqual(blocked.action, PopupActionKind.ABORT_SAFE)
        self.assertIsNone(blocked.target)


class DismissCommonPopupsRuntimeTest(unittest.TestCase):
    def _make_context(self) -> tuple[SimpleNamespace, _FakeController]:
        ctrl = _FakeController()
        ctx = SimpleNamespace(tasker=SimpleNamespace(controller=ctrl))
        return ctx, ctrl

    def test_token_on_locked_pass_artwork_still_forbids_both_buttons(self):
        import cv2
        from unittest.mock import patch
        from ma9_agent import common_popups as pop
        from ma9_agent.device_port import StoragePaths
        from ma9_agent.vision_nodes import VisionNodes

        ctx, _ = self._make_context()
        storage = StoragePaths.desktop(ROOT)
        ctx.run_recognition = VisionNodes(storage.image_root.parent).recognize
        source = cv2.imdecode(np.fromfile(ROOT/"captures/多人游戏_结算_通行证升级.png",np.uint8),1)
        img = cv2.resize(source,(1280,720))
        img[234:394,919:1082] = cv2.imdecode(
            np.fromfile(storage.image_root/"daily_events/pass_token_card.png", np.uint8), 1)
        labels = [_word("级别",(482,132,83,46)), _word("108",(556,123,90,60),.87),
                  _word("现已解锁",(633,131,163,51)), _word("领取",(351,538,60,35)),
                  _word("购买赛季通行证",(805,541,186,32)), _word("蓝币",(1044,227,46,21))]
        def detect(f, rows):
            raw = classify_common_popup(rows, frame=f, allow_settlement=True)
            self.assertIsNone(raw.target)
            self.assertEqual(raw.action, PopupActionKind.ABORT_SAFE)
            return pop.pass_close_candidate(ctx, f, rows, raw)

        with patch("ma9_agent.vision_nodes.recognition_storage", return_value=storage), patch(
                "ma9_agent.selection_runtime.read_ocr_region", return_value=[_word("08",conf=.99)]) as local:
            det = detect(img, labels)
            self.assertEqual(det.metadata.get("pass_level"), 8)
            self.assertIn("蓝币", det.observed_text)
            self.assertEqual(det.action, PopupActionKind.ABORT_SAFE)
            self.assertEqual([call.kwargs["model"] for call in local.call_args_list], ["","english_v4"])
            self.assertTrue(all(call.kwargs["only_rec"] for call in local.call_args_list))
            strong = labels.copy()
            strong[1] = _word("108",(550,116,99,69),.92)
            self.assertEqual(detect(img, strong).metadata.get("pass_level"), 8)
            three = img.copy()
            three[133:177, 535:550] = 255
            self.assertEqual(detect(three, strong).metadata.get("pass_level"), 108)
            for fault in ("确认","是否","续费","1元","取消","购买","￥","9.90","蓝币","重试","断开连接","3"):
                self.assertIsNone(detect(img, labels+[_word(fault,(990,225,32,22),.02)]).target, fault)
            for fault in (_word("蓝币",(1044,227,46,21),.12), _word("蓝币",(912,543,46,21)),
                          _word("蓝币100",(1044,227,46,21))):
                self.assertIsNone(detect(img, labels[:-1]+[fault]).target)
            wrong = img.copy()
            wrong[252:400,916:1086] = 0
            self.assertIsNone(detect(wrong, labels).target)
            local.side_effect = [[_word("08")], [_word("09")]]
            self.assertIsNone(detect(img, labels).target)
            local.side_effect = None
            # During the highlight the small token ribbon can fit a taller
            # rectangle with weaker OCR. It must not authorize a close.
            blurred = labels[:-1]+[_word("蓝币", (1042, 222, 46, 26), .878)]
            unstable = detect(img, blurred)
            self.assertIsNone(unstable.target)
            self.assertEqual(unstable.action, PopupActionKind.ABORT_SAFE)
            self.assertIn("pass_ribbon_wait", unstable.metadata)
            for fault in ("价格", "取消", "¥", "购买", "3"):
                bad = detect(img, blurred+[_word(fault, (990, 225, 32, 22), .02)])
                self.assertIsNone(bad.target)
                self.assertNotIn("pass_ribbon_wait", bad.metadata)
            raw = classify_common_popup(blurred, frame=img, allow_settlement=True)
            _, _, initial = pop.review_pass_sample(
                ctx, img, blurred, raw, capture_fn=lambda _: img.copy(),
                ocr_fn=lambda *_: labels, sleep=lambda _: None)
            self.assertEqual(initial.target, det.target)
            for sequence, ok in (([blurred, labels, labels], True),
                                 ([blurred, labels, blurred], False),
                                 ([blurred, labels+[_word("确认", (40, 60, 30, 14), .01)]], False),
                                 ([blurred, blurred], False)):
                fresh = iter(sequence)
                frames = iter([img.copy() for _ in sequence]+[np.zeros_like(img)])
                with patch("ma9_agent.common_popups.click", return_value=True) as tap:
                    result = pop.close_verified_pass_unlock(
                        ctx, img, det, capture_fn=lambda _: next(frames), sleep=lambda _: None,
                        first_words=labels, ocr_fn=lambda *_: next(fresh))
                    self.assertEqual(result is None, ok)
                    if ok:
                        tap.assert_called_once_with(ctx, *det.target)
                    else:
                        tap.assert_not_called()
            for mode in ("ok","level","price","tile","missing_first"):
                frames = iter([wrong if mode=="tile" else img.copy(), np.zeros_like(img)])
                second = list(labels)
                if mode=="level":
                    second[1] = _word("09",(556,123,90,60))
                if mode=="price":
                    second.append(_word("价格",(62,55,58,22),.02))
                with patch("ma9_agent.common_popups.click", return_value=True) as tap:
                    reason = pop.close_verified_pass_unlock(
                        ctx, img, det, capture_fn=lambda _:next(frames), sleep=lambda _:None,
                        first_words=None if mode=="missing_first" else labels, ocr_fn=lambda *_:second)
                    if mode=="ok":
                        self.assertIsNone(reason)
                        tap.assert_called_once_with(ctx,*det.target)
                    else:
                        self.assertTrue(reason, mode)
                        tap.assert_not_called()

    def test_pass_level_only_recovers_overlapping_caption_ink_with_agreeing_digits(self):
        from unittest.mock import patch
        from ma9_agent import common_popups as pop
        ctx, _ = self._make_context()
        frame = _blank_bgr()
        frame[132:160, 551:557] = (0, 210, 255)
        frame[127:174, 569:587] = frame[127:174, 606:636] = 255

        def level(text, *, box=(546,120,100,62), score=.76, other="15"):
            words = [_word("级别", (481,129,89,51)), _word(text, box, score),
                     _word("现已解锁", (634,132,162,46))]
            with patch("ma9_agent.selection_runtime.read_ocr_region",
                       side_effect=[[_word("15")], [_word(other)]]):
                return pop._pass_level(ctx, frame, words)

        self.assertEqual(level("J15"), 15)
        self.assertEqual(level("」15"), 15)
        for bad in ("¥15", "£15", "$15", "J1", "J16", "15J", "J150", "J1.5"):
            self.assertIsNone(level(bad), bad)
        self.assertIsNone(level("J15", other="16"))
        self.assertIsNone(level("J15", score=.94))
        self.assertIsNone(level("J15", box=(564,120,74,62)))
        frame[133,552] = 255
        self.assertIsNone(level("J15"))
        frame[132:160, 551:557] = 0
        self.assertIsNone(level("J15"))

    def test_pass_toast_and_locked_token_need_fresh_uncovered_controls(self):
        from unittest.mock import patch
        from ma9_agent import common_popups as pop
        from ma9_agent.device_port import StoragePaths
        import cv2
        ctx, _ = self._make_context()
        storage = StoragePaths.desktop(ROOT)
        raw = cv2.imdecode(np.fromfile(ROOT/"captures/多人游戏_结算_通行证升级.png",np.uint8),1)
        frame = cv2.resize(raw,(1280,720))
        frame[234:394,919:1082] = cv2.imdecode(
            np.fromfile(storage.image_root/"daily_events/pass_token_card.png", np.uint8), 1)
        frame[552:] = 0
        rows = [_word("级别16",(474,116,176,70)), _word("现已解锁",(634,132,162,46)),
                _word("已完成√",(213,644,128,33),.93), _word("级别16",(741,600,111,39)),
                _word("还差146点传奇点数就能达到下",(877,591,333,31)), _word("级别",(1178,620,56,29)),
                _word("蓝币",(1044,227,44,19))]
        with patch("ma9_agent.vision_nodes.recognition_storage", return_value=storage):
            self.assertEqual(pop._pass_toast_level(ctx, frame, rows), 16)
            det = classify_common_popup(rows, frame=frame, allow_settlement=True)
            self.assertIsNone(pop.pass_close_candidate(ctx, frame, rows, det).target)
            self.assertEqual(det.action, PopupActionKind.ABORT_SAFE)
            for text in ("价格","确认","取消","购买","出售","是否","登录","充值","重试","授权","£24","蓝币","8"):
                bad = rows + [_word(text, (1003,227,31,18), .02)]
                self.assertIsNone(pop._pass_toast_level(ctx, frame, bad), text)
            self.assertIsNone(pop._pass_toast_level(ctx, frame, rows[:-1]+[_word("蓝币",(1044,227,44,19),.83)]))
            frame[269:367,941:1060] = 0
            self.assertIsNone(pop._pass_toast_level(ctx, frame, rows))

    def test_pass_banner_is_discarded_before_collecting_two_fresh_controls(self):
        import cv2
        from unittest.mock import patch
        from ma9_agent import common_popups as pop
        from ma9_agent.vision_nodes import VisionNodes
        ctx, _ = self._make_context()
        ctx.run_recognition = VisionNodes(ROOT/"assets/resource").recognize
        raw = cv2.imdecode(np.fromfile(ROOT/"captures/多人游戏_结算_通行证升级.png",np.uint8),1)
        visible = cv2.resize(raw, (1280,720))
        covered = visible.copy()
        covered[552:] = 0
        head = [_word("级别",(482,132,83,46)), _word("49",(554,121,92,61)),
                _word("现已解锁",(633,131,163,51))]
        toast = head + [_word("已完成√",(212,641,132,37)),
                        _word("还差206点传奇点数就能达到下",(877,591,333,31)), _word("级别",(1178,620,56,29))]
        labels = head + [_word("领取",(351,538,60,35)), _word("购买赛季通行证",(805,541,186,32))]
        first = classify_common_popup(toast, frame=covered, allow_settlement=True)
        self.assertEqual(first.reason, "unverified_season_pass")

        def observe(sequence, expected):
            frames = iter([img for img, _ in sequence]+[np.zeros_like(visible)])
            words = iter([rows for _, rows in sequence])
            io = dict(capture_fn=lambda _:next(frames), ocr_fn=lambda *_:next(words), sleep=lambda _:None)
            with patch("ma9_agent.common_popups.click", return_value=True) as tap:
                f, w, det = pop.review_pass_sample(ctx, covered, toast, first, **io)
                tap.assert_not_called()
                failure = pop.close_verified_pass_unlock(ctx, f, det, first_words=w, **io)
                if expected:
                    self.assertIsNone(failure)
                    tap.assert_called_once_with(ctx, *det.target)
                else:
                    self.assertTrue(failure)
                    tap.assert_not_called()

        wait, ready = (covered,toast), (visible,labels)
        observe([wait, ready, ready], True)
        observe([wait]*8, False)
        observe([ready, wait], False)
        observe([(visible,[labels[0], _word("50",(554,121,92,61)), *labels[2:]])], False)
        for risk in ("¥40", "确认", "充值", "门票", "断开连接"):
            fault = _word(risk, (574,392,68,34), .01)
            observe([(covered, toast+[fault])], False)
            observe([(visible, labels+[fault])], False)
            observe([ready, (visible, labels+[fault])], False)

    def test_solo_pass_closes_only_when_both_buttons_and_cross_are_unchanged(self):
        import cv2
        from unittest.mock import patch
        from ma9_agent.common_popups import PASS_UNLOCK_CHECK, close_verified_pass_unlock
        from ma9_agent.vision_nodes import VisionNodes
        ctx, _ = self._make_context()
        ctx.run_recognition = VisionNodes(ROOT/"assets/resource").recognize
        original = cv2.imdecode(np.fromfile(ROOT/"captures/多人游戏_结算_通行证升级.png",np.uint8),1)
        f = cv2.resize(original,(1280,720))
        labels = [_word("级别",(482,132,83,46)),_word("49",(554,121,92,61)),
                  _word("现已解锁",(633,131,163,51)),_word("领取",(351,538,60,35)),
                  _word("购买赛季通行证",(805,541,186,32))]
        popup = classify_common_popup(labels,frame=f,allow_settlement=True)
        self.assertEqual(popup.reason,PASS_UNLOCK_CHECK)

        def close(words=labels, final=f):
            frames = iter([final,np.zeros_like(f)])
            with patch("ma9_agent.common_popups.click",return_value=True) as tap:
                failure = close_verified_pass_unlock(ctx,f,popup,first_words=labels,
                        capture_fn=lambda _:next(frames),ocr_fn=lambda *_:words,sleep=lambda _:None)
                if failure:
                    tap.assert_not_called()
                else:
                    tap.assert_called_once_with(ctx,*popup.target)
                return failure

        self.assertIsNone(close())
        self.assertTrue(close(labels[:-1]))
        self.assertTrue(close(labels[:-1]+[_word("购买赛季通行证",(354,541,186,32))]))
        for cue in ("购买","价格","1元","是否","确认","取消","断开连接","¥","领取","重试"):
            self.assertTrue(close(labels+[_word(cue,(502,280,45,22),.01)]),cue)
        no_cross = f.copy()
        no_cross[115:170,1080:1146] = 0
        self.assertTrue(close(final=no_cross))

    def test_centered_pass_proves_three_frames_and_only_closes_the_header(self):
        import cv2
        from ma9_agent import common_popups as pop
        from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort, StoragePaths

        raw = cv2.imdecode(np.fromfile(ROOT/"captures/多人游戏_结算_通行证升级.png", np.uint8), 1)
        split = cv2.resize(raw, (1280, 720))
        for h in (720, 802):
            dy = (h-720)//2
            f = np.zeros((h, 1280, 3), np.uint8)
            f[dy:dy+720] = split
            f[dy+510:dy+603,160:1120] = 0
            f[dy+510:dy+603,489:791] = split[510:603,230:532]
            labels = [_word(t, (x,y+dy,w,k)) for t,x,y,w,k in (
                ("级别",482,132,83,46), ("49",554,121,92,61),
                ("现已解锁",633,131,163,51), ("领取",610,538,60,35))]
            sent = []
            port = CallableDevicePort(capture_fn=lambda: f, ocr_fn=lambda *_: labels,
                                     tap_fn=lambda x,y,*_: sent.append((x,y)) or True)
            ctx = AndroidContextBridge(port, storage=StoragePaths.desktop(ROOT))

            def candidate(frame, words):
                raw = classify_common_popup(words, frame=frame, allow_settlement=True)
                return pop.pass_close_candidate(ctx, frame, words, raw)

            det = candidate(f, labels)
            self.assertEqual(det.reason, pop.PASS_UNLOCK_CHECK)
            self.assertEqual(det.metadata["pass_level"], 49)
            self.assertTrue(det.metadata["pass_centered"])
            self.assertEqual(det.target, (1120,144+dy))

            def close(last=f, final=labels):
                sent.clear()
                frames, rows = iter((f, last, np.zeros_like(f))), iter((labels, final))
                return pop.close_verified_pass_unlock(ctx, f, det, first_words=labels,
                    capture_fn=lambda _: next(frames), ocr_fn=lambda *_: next(rows), sleep=lambda _: None)

            self.assertIsNone(close())
            self.assertEqual(sent, [det.target])
            for cue in ("确认", "取消", "购买赛季通行证", "蓝币", "补油", "补票", "￥", "广告", "兑换", "售价"):
                self.assertTrue(close(final=labels+[_word(cue,(380,342+dy,90,25),.01)]), cue)
                self.assertEqual(sent, [])
            for final in (labels[:-1], labels+[_word("5",(880,542+dy,20,26),.01)],
                          [dict(w,text="50") if w["text"]=="49" else w for w in labels]):
                self.assertTrue(close(final=final))
                self.assertEqual(sent, [])
            for y,x,w,k in ((121,1084,68,55),(125,480,70,48),(125,630,172,48),(532,604,70,53)):
                missing = f.copy()
                missing[dy+y:dy+y+k,x:x+w] = 0
                self.assertTrue(close(missing))
                self.assertEqual(sent, [])
            extra = f.copy()
            extra[dy+525:dy+590,853:994] = (0,215,250)
            self.assertTrue(close(extra))
            self.assertEqual(sent, [])

    def test_league_offer_only_allows_the_verified_white_cross(self):
        import cv2
        from unittest.mock import patch
        from ma9_agent.common_popups import DAILY_AD_CHECK, close_verified_daily_ad
        from ma9_agent.device_port import StoragePaths
        from ma9_agent.popup_vision import DailyOfferLayout
        from ma9_agent.viewport import template_scales

        ctx, _ = self._make_context()
        ctx.storage = StoragePaths.desktop(ROOT)
        ref = ctx.storage.image_root / "daily_events/league_panel.png"
        art = cv2.imdecode(np.frombuffer(ref.read_bytes(), np.uint8), 1)
        for width, height in ((1280,720),(1600,720),(1280,802),(1280,852)):
            for scale in template_scales(height):
                panel = DailyOfferLayout(scale, width//2, height//2)
                x, y, w, h = panel.roi((154,72,972,576))
                f = np.full((height, width, 3), 12, np.uint8)
                f[y:y+h,x:x+w] = cv2.resize(art, (w,h), interpolation=cv2.INTER_NEAREST)

                def paint(rect, value):
                    l, t, bw, bh = panel.roi(rect)
                    f[t:t+bh,l:l+bw] = value

                paint((1064,94,42,42), (64,15,32))
                l, t, bw, bh = panel.roi((833,541,252,78))
                inner = f[t:t+bh,l:l+bw]
                text_mask = inner[:,:,1] < 135
                text_mask[:8, :] = text_mask[-8:, :] = False
                text_mask[:, :8] = text_mask[:, -8:] = False
                paint((826,534,266,92), (40,12,24))
                paint((833,541,252,78), (0,252,167))
                inner[text_mask] = (48,37,15)
                l, t, bw, bh = panel.roi((1065,95,40,40))
                v, u = np.indices((bh,bw))
                white = (np.abs(v-u) <= 2*scale) | (np.abs(v+u-bw+1) <= 2*scale)
                pad = round(5*scale)
                white[:pad,:] = white[-pad:,:] = white[:,:pad] = white[:,-pad:] = False
                f[t:t+bh,l:l+bw][white] = 255
                labels = [dict(text=t, box=panel.roi((px-15,py-13,30,26)), confidence=score)
                          for t,px,py,score in (("联赛礼包限时特惠!",346,551,.99), ("引爆赛场",572,144,.95),
                                               ("立即购买",958,581,.99), ("黄金",435,284,.99),
                                               ("白金",536,329,.99), ("翡翠",634,284,.99), ("十",1084,115,.19))]
                popup = classify_common_popup(labels,frame=f,allow_settlement=True)
                self.assertEqual(popup.kind,CommonPopupKind.FORBIDDEN_PURCHASE)
                self.assertEqual(popup.action,PopupActionKind.ABORT_SAFE)
                self.assertIsNone(popup.target)
                self.assertEqual(popup.reason,DAILY_AD_CHECK)

                def close(first=f, second=labels, last=f):
                    frames = iter([f.copy(),last,np.zeros_like(f)])
                    with patch("ma9_agent.common_popups.click", return_value=True) as tap:
                        failure = close_verified_daily_ad(ctx,first,first_words=labels,capture_fn=lambda _:next(frames),
                                                          ocr_fn=lambda *_:second,sleep=lambda _:None)
                        if failure:
                            tap.assert_not_called()
                        else:
                            tap.assert_called_once_with(ctx,*panel.project(1085,115))
                        return failure

                self.assertIsNone(close())
                hidden = f.copy()
                px,py = panel.project(1085,115)
                hidden[py-24:py+24,px-24:px+24] = 0
                self.assertTrue(close(last=hidden))
                wrong = f.copy()
                wrong[y+h//3:y+2*h//3,x+44:x+w-44] = 31
                self.assertTrue(close(first=wrong))
                for veto in ("确认", "￥6", "价格", "6元", "购买", "支付", "重连", "授权", "取消", "续订", "6", "9.9"):
                    self.assertTrue(close(second=labels+[dict(text=veto,box=[480,260,60,20],confidence=.01)]),veto)

    def test_shifted_spend_offer_preempts_claim_retry_and_close(self):
        cases = (
            ("危险度 已满", True, CommonPopupKind.SYNDICATE_HAZARD_FULL),
            ("连接已断开 继续", False, CommonPopupKind.DISCONNECTED_RESULT),
            ("继续比赛 退出比赛", False, CommonPopupKind.IN_RACE_PAUSE_MENU),
            ("欢迎来到擂台赛", True, CommonPopupKind.GAUNTLET_WELCOME_GUIDE),
            ("稍后查看", False, CommonPopupKind.CHECK_IT_LATER_UNLOCK),
            ("活动已结束 领取", False, CommonPopupKind.EVENT_ENDED_CONVERT),
            ("欢迎加入俱乐部 确定", False, CommonPopupKind.WELCOME_CLUB),
            ("俱乐部里程碑 稍后领取", False, CommonPopupKind.CLUB_MILESTONE),
            ("升星 蓝图", False, CommonPopupKind.STAR_UP_OR_UNLOCK_CAR),
            ("通行证已结束 确定", False, CommonPopupKind.PRIME_PASS_OVER),
            ("至尊礼盒 领取", False, CommonPopupKind.PRIME_BOX_UNLOCKED),
            ("全部奖励 已领取 确定", False, CommonPopupKind.ALL_REWARDS_COMPLETED),
            ("卡包内容", True, CommonPopupKind.PACK_PREVIEW_MODAL),
            ("公告", True, CommonPopupKind.GENERIC_MODAL_CLOSE_X),
            ("服务器错误 无法在服务器上执行操作(3)", True, CommonPopupKind.SERVER_ERROR),
            ("网络连接失败 重试", False, CommonPopupKind.CONNECTION_ERROR),
        )
        for label, close, kind in cases:
            image = _frame_with_pink_close_x() if close else _blank_bgr()
            for cue in ("", "购买", "支付", "消耗蓝币", "点券", "￥6"):
                with self.subTest(kind=kind, cue=cue):
                    ctx, ctrl = self._make_context()
                    words = [_word(x) for x in label.split()]
                    if kind == CommonPopupKind.CLUB_MILESTONE:
                        # The initial flash has no controls. Only the fully drawn pair can be tapped.
                        image[556:644,293:614] = 250
                        image[556:644,668:988] = (60,244,200)
                        words = [_word(t, (x-52, y-16, 104, 32)) for t,x,y in (
                            ("你的俱乐部达成了",638,93),("该里程碑!",632,126),
                            ("稍后领取",452,598),("前往领奖",826,598))]
                    if cue:
                        words.append(_word(cue, (86,85,80,36)))
                    out = dismiss_common_popups(ctx, max_rounds=1, stop_on_spend=True, allow_settlement=True,
                        capture_fn=lambda _: image, ocr_fn=lambda *_: words, sleep=lambda _: None)
                    if cue:
                        self.assertTrue(out.aborted)
                        self.assertEqual(ctrl.clicks, [])
                    else:
                        self.assertEqual(out.detections[0]["kind"], kind.value)
                        if kind == CommonPopupKind.CLUB_MILESTONE:
                            self.assertEqual(ctrl.clicks, [(452,598)])
                        self.assertEqual(len(ctrl.clicks), int(kind not in (
                            CommonPopupKind.SERVER_ERROR, CommonPopupKind.CONNECTION_ERROR)))

    def test_multi_popup_chain_and_checkbox_confirm(self) -> None:
        ctx, ctrl = self._make_context()
        guide = _blank_bgr()
        guide[620:700, 1060:1240] = (10, 245, 180)
        guide[638:682, 148:192] = 170
        guide[640:680, 150:190] = 0
        guide[650:670, 205:300] = 255
        checked = guide.copy()
        checked[655:665, 163:177] = 255
        frames = [_frame_yellow_promo(), _frame_yellow_promo(), guide, guide, guide, checked, _blank_bgr()]
        words_seq = [[], []] + [[_word("不再提示", (200, 640, 120, 40)),
                             _word("知道了", (1100, 640, 100, 40))]] * 4 + [[]]
        idx = {"n": 0}

        def capture(_ctx):
            f = frames[min(idx["n"], len(frames) - 1)]
            return f

        def ocr(_ctx, _frame, _roi):
            w = words_seq[min(idx["n"], len(words_seq) - 1)]
            idx["n"] += 1
            return w

        outcome = dismiss_common_popups(ctx, max_rounds=4, capture_fn=capture, ocr_fn=ocr, sleep=lambda _s: None)
        self.assertFalse(outcome.aborted)
        self.assertIsNone(outcome.handoff_kind)
        self.assertEqual(outcome.handled_count, 2)
        self.assertEqual(outcome.stop_reason, "dismissed_all")
        # 1 click on yellow promo X + 2 clicks (checkbox + confirm) on mechanic tip
        self.assertEqual(len(ctrl.clicks), 3)

    def test_never_show_uses_the_visible_box_and_waits_for_a_single_transition(self):
        from ma9_agent.common_popups import confirm_popup
        guide = _blank_bgr()
        guide[620:700, 1060:1240] = (10, 245, 180)
        guide[638:682, 148:192] = 170
        guide[640:680, 150:190] = 0
        guide[650:670, 205:300] = 255
        checked = guide.copy()
        checked[655:665, 163:177] = 255
        for title in ("玩法说明","全部奖励已领取","欢迎来到擂台赛","欢迎加入俱乐部"):
            for label in ("不再显示","不再提醒","今天不再提示","NEVER SHOW AGAIN","DON'TSHOWAGAIN",
                          "DON’T SHOW AGAIN","DONT SHOW AGAIN","今日 不再提示","今天不再展示",
                          "DO NOT SHOW THIS AGAIN"):
                words = [_word(title), _word(label,(200,640,160,40)), _word("继续",(1100,640,100,40))]
                det = classify_common_popup(words, frame=guide)
                self.assertEqual(det.action, PopupActionKind.CHECK_AND_CONFIRM)
                for already in (False,True):
                    ctx, ctrl = self._make_context()
                    images = iter([checked]*2 if already else [guide, guide, guide, checked])
                    reason = confirm_popup(ctx, det, capture_fn=lambda _: next(images),
                                           ocr_fn=lambda *_: words, sleep=lambda _:None)
                    self.assertIsNone(reason, (title,label))
                    self.assertEqual(ctrl.clicks, ([] if already else [(170,660)])+[(1150,660)])
                for veto in ("账号登录","售价","取消","购买","连接失败","授权","隐私协议","验证码","AGREE",
                             "账户","并行存取","自动续费","需要更新","CONSENT","PAYMENT"):
                    ctx, ctrl = self._make_context()
                    fresh = iter([words,words+[_word(veto)]])
                    reason = confirm_popup(ctx, det, capture_fn=lambda _:guide,
                                           ocr_fn=lambda *_: next(fresh),sleep=lambda _:None)
                    self.assertIsNotNone(reason)
                    self.assertEqual(ctrl.clicks, [])

    def test_reminder_button_jitter_needs_two_identical_fresh_controls_before_a_click(self):
        from ma9_agent.common_popups import confirm_popup

        guide = _blank_bgr()
        guide[620:700,1060:1240] = (10,245,180)
        guide[638:682,148:192] = 170
        guide[640:680,150:190] = 0
        guide[650:670,205:300] = 255
        checked = guide.copy()
        checked[655:665,163:177] = 255

        def words(dx, extra=""):
            return [_word("全部奖励已领取"), _word("不再提示",(200,640,160,40)),
                    _word("继续",(1100+dx,640,100,40))] + ([_word(extra)] if extra else [])

        det = classify_common_popup(words(0), frame=guide)
        for already in (False, True):
            initial = checked if already else guide
            for offsets, veto, ok in (([0,2,2], "", True), ([0,2,1], "", False),
                                      ([0,4], "", False), ([0,2,2], "购买", False),
                                      ([0,2,2], "隐私协议", False)):
                ctx, ctrl = self._make_context()
                snapshots = iter([initial]*len(offsets)+[checked])
                ocr = iter([words(dx, veto if i==2 else "") for i,dx in enumerate(offsets)]+[words(2)])
                failure = confirm_popup(ctx, det, capture_fn=lambda _:next(snapshots),
                                        ocr_fn=lambda *_:next(ocr),sleep=lambda _:None)
                self.assertEqual(failure is None, ok)
                expected = ([] if already else [(170,660)]) + [(1152,660)]
                self.assertEqual(ctrl.clicks, expected if ok else [])
        ctx, ctrl = self._make_context()
        ocr = iter([words(0), words(1)])
        failure = confirm_popup(ctx, det, capture_fn=lambda _:guide, ocr_fn=lambda *_:next(ocr),
                                sleep=lambda _:setattr(ctx.tasker,"stopping",True))
        self.assertIsNotNone(failure)
        self.assertEqual(ctrl.clicks, [])

    def test_reminder_opening_flash_only_defers_the_first_control_read(self):
        from ma9_agent.common_popups import confirm_popup
        from ma9_agent.popup_vision import reminder_fading, mechanic_controls

        words = [_word("玩法说明"), _word("不再提示",(200,640,160,40)), _word("继续",(1100,640,100,40))]
        guide = _blank_bgr()
        guide[620:700,1060:1240] = (10,245,180)
        guide[638:682,148:192] = 170
        guide[640:680,150:190] = 0
        guide[650:670,205:300] = 255
        flash = guide.copy()
        flash[620:700,102:204] = 165
        checked = guide.copy()
        checked[655:665,163:177] = 255
        self.assertTrue(reminder_fading(flash,words))
        self.assertIsNone(mechanic_controls(flash,words))
        for normal in (guide,checked):
            self.assertFalse(reminder_fading(normal,words))
        for veto in ("并行存取","付款","登录","订阅","是否","取消","授权","¥20"):
            self.assertFalse(reminder_fading(flash,[*words,_word(veto)]))
        det = classify_common_popup(words,frame=flash)
        for frames,clicks,ok in (
                ([flash,guide,guide,checked],[(170,660),(1150,660)],True),
                ([flash,checked,checked],[(1150,660)],True),
                ([flash,flash],[],False), ([flash,guide,checked],[],False),
                ([guide,flash],[],False), ([guide,guide,flash],[(170,660)],False)):
            ctx,ctrl = self._make_context()
            captures = iter(frames)
            failure = confirm_popup(ctx,det,capture_fn=lambda _:next(captures),
                                    ocr_fn=lambda *_:words,sleep=lambda _:None)
            self.assertEqual(failure is None,ok)
            self.assertEqual(ctrl.clicks,clicks)
        ctx,ctrl = self._make_context()
        failure = confirm_popup(ctx,det,capture_fn=lambda _:flash,ocr_fn=lambda *_:words,
                                sleep=lambda _:setattr(ctx.tasker,"stopping",True))
        self.assertIsNotNone(failure)
        self.assertEqual(ctrl.clicks,[])

    def test_reminder_transition_does_not_repeat_confirmation_or_skip_the_next_kind(self):
        checked = _blank_bgr()
        checked[620:700,1060:1240] = (10,245,180)
        checked[638:682,148:192] = 170
        checked[640:680,150:190] = 0
        checked[650:670,205:300] = 255
        checked[655:665,163:177] = 255
        def words(title):
            return [_word(title),_word("不再提示",(200,640,160,40)),_word("继续",(1100,640,100,40))]
        first,second = words("全部奖励已完成"), words("欢迎加入俱乐部")
        for frames,aborted,count in (([first]*5+[second]*3+[[]],False,2),
                                     ([first]*7,True,1),
                                     ([first]*4+[[*second,_word("确认购买")]],True,1)):
            ctx,ctrl = self._make_context()
            seq = iter(frames)
            outcome = dismiss_common_popups(ctx,max_rounds=4,stop_on_spend=True,
                capture_fn=lambda _:checked, ocr_fn=lambda *_:next(seq),sleep=lambda _:None)
            self.assertEqual((outcome.aborted,outcome.handled_count),(aborted,count))
            self.assertEqual(ctrl.clicks,[(1150,660)]*count)

    def test_only_a_verified_cross_can_close_a_buttonless_reward_or_welcome_reminder(self):
        import cv2
        from ma9_agent.common_popups import confirm_popup

        guide = _frame_with_pink_close_x(1184,129, glyph=False)
        guide[638:682,148:192] = 170
        guide[640:680,150:190] = 0
        guide[650:670,205:300] = 255
        square = guide.copy()
        for dy in (11,-11):
            cv2.line(guide,(1173,129-dy),(1195,129+dy),(255,255,255),3)
        checked = guide.copy()
        checked[655:665,163:177] = 255
        lit = guide.copy()
        lit[620:700,1060:1240] = (10,245,180)
        for title in ("全部奖励已领取","欢迎来到擂台赛","欢迎加入俱乐部"):
            words = [_word(title),_word("今日不再提示",(200,640,160,40))]
            det = classify_common_popup(words,frame=guide)
            for already in (False,True):
                ctx, ctrl = self._make_context()
                images = iter([checked]*2 if already else [guide,guide,checked])
                reason = confirm_popup(ctx,det,capture_fn=lambda _:next(images),
                                       ocr_fn=lambda *_:words,sleep=lambda _:None)
                self.assertIsNone(reason)
                self.assertEqual(ctrl.clicks,([] if already else [(170,660)])+[(1184,129)])
            for image,extra in ((square,[]),(lit,[]),(guide,[_word("确认")]),(guide,[_word("¥20")]),
                                (guide,[_word("继续",(980,610,80,30))]),(guide,[_word("账号授权")])):
                ctx, ctrl = self._make_context()
                self.assertIsNotNone(confirm_popup(ctx,det,capture_fn=lambda _:image,
                                     ocr_fn=lambda *_:words+extra,sleep=lambda _:None))
                self.assertEqual(ctrl.clicks,[])

    def test_star_ready_only_defers_to_white_left_after_two_clean_right_labels(self):
        from ma9_agent.common_popups import recheck_star_notice
        from ma9_agent.daily_loot import Loot
        from unittest.mock import Mock

        frame = _blank_bgr()
        frame[609:678,265:610] = 255
        frame[609:678,670:1014] = (20,247,194)
        rows = [_word(label, box) for label,box in (
            ("你有足够的图纸来提升车库了！",(445,105,375,32)),
            ("升星就绪！",(404,183,134,39)), ("新车辆性能分上限",(377,493,161,36)),
            ("4,627",(540,497,156,58)), ("BUGATTI",(784,502,98,24)), ("MISTRAL",(784,525,112,24)),
            ("稍后查看",(381,627,109,33)), ("升星",(805,622,69,43)))]
        good = (frame,rows)
        glint = frame.copy()
        glint[609:678,670:1014] = 255
        flash = (glint,rows[:-1])
        first = classify_common_popup(rows,frame=frame)
        self.assertEqual(first.kind,CommonPopupKind.STAR_UP_OR_UNLOCK_CAR)
        self.assertEqual(first.action,PopupActionKind.CHECK_AND_CONFIRM)
        self.assertIsNone(classify_common_popup(rows[:-1],frame=glint).target)
        self.assertEqual(recheck_star_notice(first,Mock(side_effect=[good,flash,good,good])),(436,644))
        self.assertIsNone(recheck_star_notice(first,Mock(return_value=flash)))
        swapped = frame.copy()
        swapped[610:677,267:608] = (20,247,194)
        for bad in [(swapped,rows), (frame,rows[:-1]), (frame,rows[:-2]+[rows[-1]]),
                    (frame,[dict(w,text="4,628") if w["text"]=="4,627" else w for w in rows]),
                    (frame,[dict(w,text="TEST") if w["text"]=="MISTRAL" else w for w in rows]),
                    *[(frame,rows+[_word(t)]) for t in ("确认","账号登录","取消","购买","授权","¥6","售价")]]:
            self.assertIsNone(recheck_star_notice(first,Mock(side_effect=[good,bad])))
        s = object.__new__(Loot)
        s.check,s.tap,s.read = Mock(),Mock(),Mock()
        s.frame,s.rows = good
        s.defer_star_notice()
        s.tap.assert_called_once_with(436,644,"star_later")
        s.tap.reset_mock()
        s.check.side_effect = [None,None,RuntimeError("stop")]
        with self.assertRaisesRegex(RuntimeError,"stop"):
            s.defer_star_notice()
        s.tap.assert_not_called()

    def test_split_reminder_needs_one_contiguous_confident_line(self):
        from ma9_agent.common_popups import is_checkbox_guide
        from ma9_agent.popup_vision import reminder_words

        first = _word("不再", (200,640,48,40))
        last = _word("提示", (254,642,48,40))
        for text in (("不再","提示"), ("今日不再","提醒"), ("NEVER","SHOW AGAIN")):
            labels = [dict(first,text=text[0]),dict(last,text=text[1])]
            self.assertEqual(len(reminder_words(labels[::-1])), 2)
            for heading in ("玩法说明","全部奖励已完成","欢迎来到擂台赛","欢迎加入俱乐部"):
                det = classify_common_popup([_word(heading),*labels,_word("继续")])
                self.assertTrue(is_checkbox_guide(det))
                self.assertEqual(det.action, PopupActionKind.CHECK_AND_CONFIRM)
        for bad in (_word("提示",(315,640,48,40)), _word("提示",(254,651,48,40)),
                    dict(last,confidence=.87), dict(last,text="提示购买")):
            self.assertFalse(reminder_words([first,bad]))

    def test_navigation_reward_checkbox_needs_a_verified_box(self):
        from ma9_agent.common_popups import confirm_popup, is_checkbox_guide
        from ma9_agent.navigation import route
        frame = _blank_bgr()
        words = [_word("全部奖励已完成"), _word("继续", (1100, 640, 100, 40))]
        self.assertFalse(is_checkbox_guide(classify_common_popup(words, frame=frame)))
        for box in ((200,640,120,40), ()):
            fresh = words + [_word("今日不再提示", box)]
            det = classify_common_popup(fresh, frame=frame)
            self.assertTrue(is_checkbox_guide(det))
            for goal in ("classic", "daily"):
                self.assertEqual(route(frame, fresh, goal, None), ("dismiss", det.kind))
            ctx, ctrl = self._make_context()
            self.assertIsNotNone(confirm_popup(ctx, det, capture_fn=lambda _:frame,
                                              ocr_fn=lambda *_:fresh, sleep=lambda _:None))
            self.assertEqual(ctrl.clicks, [])

    def test_offer_after_checkbox_or_swipe_never_receives_confirmation(self):
        for carousel in (False, True):
            ctx, ctrl = self._make_context()
            reads = iter([[] if carousel else [_word("不再提示"), _word("确定")],
                          [_word("购买", (86,85,80,36))]])
            frames = iter([_frame_season_carousel(confirm_lit=lit) if carousel else _blank_bgr()
                           for lit in (False, True)])
            out = dismiss_common_popups(ctx, capture_fn=lambda _: next(frames),
                    ocr_fn=lambda *_: next(reads), sleep=lambda _: None)
            self.assertTrue(out.aborted)
            # The changed offer now vetoes even the checkbox on the second read.
            self.assertEqual(len(ctrl.clicks), 0)
            self.assertEqual(len(ctrl.swipes), int(carousel))

    def test_carousel_swipes_until_confirm_lit(self) -> None:
        ctx, ctrl = self._make_context()
        frames = [
            _frame_season_carousel(confirm_lit=False),
            _frame_season_carousel(confirm_lit=False),
            _frame_season_carousel(confirm_lit=True),
            _blank_bgr(),
        ]
        f_idx = {"n": 0}

        def capture(_ctx):
            i = min(f_idx["n"], len(frames) - 1)
            f_idx["n"] += 1
            return frames[i]

        outcome = dismiss_common_popups(
            ctx, max_rounds=3, carousel_max_swipes=6, capture_fn=capture, ocr_fn=lambda *_: [], sleep=lambda _s: None
        )
        self.assertFalse(outcome.aborted)
        self.assertEqual(outcome.handled_count, 1)
        self.assertEqual(len(ctrl.swipes), 2)
        self.assertEqual(ctrl.clicks, [POPUP_COORDS_720P["carousel_confirm"]])

    def test_abort_safe_and_handoff_never_click(self) -> None:
        ctx, ctrl = self._make_context()
        out_abort = dismiss_common_popups(
            ctx,
            capture_fn=lambda _c: _blank_bgr(),
            ocr_fn=lambda *_: [_word("PURCHASE", (400, 175, 180, 40)), _word("100", (800, 535, 80, 40))],
            sleep=lambda _s: None,
        )
        self.assertTrue(out_abort.aborted)
        self.assertEqual(out_abort.handoff_kind, CommonPopupKind.FORBIDDEN_PURCHASE.value)
        self.assertEqual(ctrl.clicks, [])

        out_handoff = dismiss_common_popups(
            ctx,
            capture_fn=lambda _c: _frame_with_pink_close_x(),
            ocr_fn=lambda *_: [_word("并行存取行为"), _word("另一台设备登录")],
            sleep=lambda _s: None,
        )
        self.assertFalse(out_handoff.aborted)
        self.assertEqual(out_handoff.handoff_kind, CommonPopupKind.CONCURRENT_LOGIN.value)
        self.assertEqual(ctrl.clicks, [])


class MergedGauntletStrategiesBundleTest(unittest.TestCase):
    def test_settlement_rating_loss_screen_not_misclassified_as_purchase(self) -> None:
        ocr = [
            {"text": "比赛奖励", "confidence": 0.99, "box": [284, 51, 157, 50]},
            {"text": "你的用时01:41:365", "confidence": 0.95, "box": [242, 113, 242, 27]},
            {"text": "总金币", "confidence": 0.99, "box": [62, 467, 142, 57]},
            {"text": "1,450", "confidence": 0.99, "box": [522, 516, 110, 42]},
            {"text": "1,464", "confidence": 0.99, "box": [694, 518, 106, 39]},
            {"text": "观看广告", "confidence": 0.98, "box": [966, 514, 130, 33]},
            {"text": "错失机会", "confidence": 0.99, "box": [1010, 635, 110, 35]},
        ]
        det = classify_common_popup(ocr, allow_settlement=False)
        self.assertIsNone(det)
        # With allow_settlement=True AND a pink "?" XP-info icon at (1205, 103), must click 错失机会, NEVER the pink "?"!
        img_with_q = _frame_with_pink_close_x(1205, 103)
        det_settle = classify_common_popup(ocr, frame=img_with_q, allow_settlement=True)
        self.assertIsNotNone(det_settle)
        assert det_settle is not None
        self.assertEqual(det_settle.kind, CommonPopupKind.SETTLEMENT_CONTINUE)
        self.assertEqual(det_settle.reason, "settlement_miss_out_skip_ad")
        self.assertEqual(det_settle.target, (1065, 652))

    def test_dynamic_reward_pick_one_prefers_non_trade_card_and_confirms(self) -> None:
        ocr = [
            {"text": "动态奖励", "confidence": 0.99, "box": [60, 80, 140, 40]},
            {"text": "从这组奖励中选一个", "confidence": 0.99, "box": [520, 210, 240, 35]},
            {"text": "交易价格：", "confidence": 0.96, "box": [95, 495, 70, 20]},
            {"text": "交易价格：", "confidence": 0.96, "box": [325, 495, 70, 20]},
            {"text": "交易价格：", "confidence": 0.96, "box": [785, 495, 70, 20]},
            {"text": "交易价格：", "confidence": 0.96, "box": [1015, 495, 70, 20]},
            {"text": "确认", "confidence": 0.99, "box": [610, 590, 60, 36]},
        ]
        det = classify_common_popup(ocr, frame=_frame_with_pink_close_x(930, 250), allow_settlement=True)
        self.assertIsNotNone(det)
        assert det is not None
        self.assertEqual(det.kind, CommonPopupKind.SETTLEMENT_CONTINUE)
        self.assertEqual(det.action, PopupActionKind.CHECK_AND_CONFIRM)
        self.assertEqual(det.checkbox_target, (590, 410))
        self.assertEqual(det.target, (640, 608))
        # OCR noise like "x2$" or "円" on 动态奖励 must never falsely trigger FORBIDDEN_PURCHASE
        det_noisy = classify_common_popup(
            ocr + [{"text": "x2$", "confidence": 0.90, "box": [720, 310, 45, 28]}],
            frame=_frame_with_pink_close_x(930, 250),
            allow_settlement=True,
        )
        assert det_noisy is not None
        self.assertEqual(det_noisy.kind, CommonPopupKind.SETTLEMENT_CONTINUE)
        self.assertEqual(det_noisy.checkbox_target, (590, 410))
        # Custom picker hook overrides default selection cleanly
        det_custom = classify_common_popup(
            ocr,
            allow_settlement=True,
            dynamic_reward_picker=lambda cands: 4 if len(cands) == 5 else 0,
        )
        assert det_custom is not None
        self.assertEqual(det_custom.checkbox_target, (1050, 410))

    def test_hall_of_fame_reward_with_blue_token_card_clicks_continue(self) -> None:
        ocr = [
            {"text": "名人堂", "confidence": 0.99, "box": [170, 45, 110, 35]},
            {"text": "狂野之星组", "confidence": 0.99, "box": [170, 82, 180, 35]},
            {"text": "金币", "confidence": 0.99, "box": [310, 235, 50, 25]},
            {"text": "88,000", "confidence": 0.99, "box": [220, 465, 95, 32]},
            {"text": "蓝币", "confidence": 0.99, "box": [710, 235, 50, 25]},
            {"text": "28", "confidence": 0.99, "box": [640, 465, 45, 32]},
            {"text": "继续", "confidence": 0.99, "box": [1110, 645, 80, 38]},
        ]
        det = classify_common_popup(ocr, frame=_frame_with_pink_close_x(930, 250), allow_settlement=True)
        self.assertIsNotNone(det)
        assert det is not None
        self.assertEqual(det.kind, CommonPopupKind.SETTLEMENT_CONTINUE)
        self.assertEqual(det.reason, "settlement_congrats_free_rewards")
        self.assertEqual(det.target, (1150, 664))

    def test_league_demotion_and_promotion_modal_clicks_center_confirm(self) -> None:
        ocr = [
            {"text": "你已降级！", "confidence": 0.99, "box": [560, 165, 160, 40]},
            {"text": "继续比赛，获得更高评级分", "confidence": 0.98, "box": [490, 430, 300, 30]},
            {"text": "并升入更高联赛！", "confidence": 0.98, "box": [540, 460, 200, 30]},
            {"text": "确定", "confidence": 0.99, "box": [605, 508, 70, 36]},
        ]
        det = classify_common_popup(ocr, frame=_frame_with_pink_close_x(930, 250), allow_settlement=True)
        self.assertIsNotNone(det)
        assert det is not None
        self.assertEqual(det.kind, CommonPopupKind.SETTLEMENT_CONTINUE)
        self.assertEqual(det.reason, "settlement_league_rank_change_confirm")
        self.assertEqual(det.target, (640, 526))

    def test_server_error_popup_provides_close_x_target(self) -> None:
        ocr = [
            {"text": "服务器错误", "confidence": 0.99, "box": [190, 230, 160, 40]},
            {"text": "无法在服务器上执行操作(3)", "confidence": 0.99, "box": [490, 385, 300, 36]},
            {"text": "X", "confidence": 0.92, "box": [1072, 224, 38, 36]},
        ]
        det = classify_common_popup(ocr, allow_settlement=True)
        self.assertIsNotNone(det)
        assert det is not None
        self.assertEqual(det.kind, CommonPopupKind.SERVER_ERROR)
        self.assertEqual(det.action, PopupActionKind.HANDOFF_CALLER)
        self.assertEqual(det.target, (1091, 242))

    def test_league_season_rewards_showcase_with_pass_box_label_clicks_continue(self) -> None:
        ocr = [
            {"text": "翡翠联赛", "confidence": 0.99, "box": [230, 50, 200, 45]},
            {"text": "赛季完赛奖励", "confidence": 0.99, "box": [230, 110, 180, 35]},
            {"text": "奖励通行证箱", "confidence": 0.98, "box": [790, 465, 130, 28]},
            {"text": "保持该联赛级别以在赛季结束时获得超凡奖励！", "confidence": 0.97, "box": [60, 640, 420, 30]},
            {"text": "继续", "confidence": 0.99, "box": [1100, 635, 70, 38]},
        ]
        det = classify_common_popup(ocr, frame=_frame_with_pink_close_x(930, 250), allow_settlement=True)
        self.assertIsNotNone(det)
        assert det is not None
        self.assertEqual(det.kind, CommonPopupKind.SETTLEMENT_CONTINUE)
        self.assertEqual(det.reason, "settlement_congrats_free_rewards")
        self.assertEqual(det.target, (1135, 654))

    def test_bright_lobby_with_blue_toast_not_misclassified_as_purchase(self) -> None:
        # Simulate bright top bar (normal Classic Series Intro screen) + blue pixels in right_btn ROI
        img = _blank_bgr()
        for x, y in ((38, 29), (144, 29), (1249, 29)):
            img[y - 10 : y + 10, x - 10 : x + 10] = (230, 225, 220)
        # Vivid blue pixels inside right_btn ROI (640..1024, 468..612) -> BGR (230, 120, 20)
        img[500:540, 740:820] = (230, 120, 20)
        ocr = [
            {"text": "经典系列赛", "confidence": 0.99, "box": [70, 110, 200, 45]},
            {"text": "翡翠", "confidence": 0.99, "box": [860, 180, 120, 45]},
            {"text": "205点传奇点数就能达到下", "confidence": 0.96, "box": [680, 500, 260, 35]},
        ]
        det = classify_common_popup(ocr, frame=img, allow_settlement=False)
        self.assertIsNone(det)

    def test_waiting_for_players_flyover_not_misclassified_as_popup(self) -> None:
        img = _frame_with_pink_close_x(1211, 248)
        img[500:540, 740:820] = (230, 120, 20)
        ocr = [
            {"text": "正在等待其他玩家...", "confidence": 0.99, "box": [480, 620, 320, 35]},
            {"text": "旷野飙车", "confidence": 0.98, "box": [120, 90, 160, 40]},
        ]
        self.assertIsNone(classify_common_popup(ocr, frame=img, allow_settlement=True))

    def test_merged_gauntlet_strategies_v2_covers_all_83_mea_tracks(self) -> None:
        cfg = RuntimeConfig.load(ROOT)
        cat_all = cfg.load_race_strategies()
        self.assertEqual(cat_all.source_format, "v2_bundle")
        self.assertEqual(cat_all.total_tracks, 261)

        cat = cfg.load_race_strategies("gauntlet")
        self.assertEqual(cat.source_format, "v2_bundle")
        self.assertEqual(cat.total_tracks, 83)
        counts = cat.status_counts()
        self.assertEqual(counts.get("verified_live", 0) + counts.get("scouted", 0), 83)

        planner = MEAStrategyPlanner.from_file(ROOT / "data/generated/duel_mea_strategy.json")
        for track in planner.doc["tracks"]:
            resolved = cat.resolve_pair(track["big"], track["small"])
            self.assertIsNotNone(resolved, f"missing v2 strategy for {track['big']}/{track['small']}")
            doc = cat.get(track["big"], track["small"], allowed_statuses=("verified_live", "scouted"))
            self.assertIsNotNone(doc)
            assert doc is not None
            self.assertTrue(len(doc["actions"]) > 0, f"empty actions for {track['big']}/{track['small']}")


if __name__ == "__main__":
    unittest.main()
