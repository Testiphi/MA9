"""Loot recognition across viewport shapes under combined streaming and display degradation."""

import unittest

import cv2
import numpy as np

from ma9_agent.daily_event_screen import image_folder
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_pages import _start
from ma9_agent.viewport import bind_capture, capture_canvas, capture_overlay, layout_of_frame
from test_ultrawide_cutout_loot import ROOT, _row, _stamp_template


VIEWPORTS = ((1280, 720, 0), (1280, 800, 0), (1600, 720, 80))


def degrade_frame(frame):
    """Simulate 70% stream resolution and a dim, warm, more saturated display."""
    height, width = frame.shape[:2]
    reduced = cv2.resize(frame, (round(width * .7), round(height * .7)), interpolation=cv2.INTER_AREA)
    enlarged = cv2.resize(reduced, (width, height), interpolation=cv2.INTER_LINEAR)
    warm = enlarged.astype(np.float32) * np.array((.90, 1.02, 1.07), dtype=np.float32)
    luminance = cv2.cvtColor(warm, cv2.COLOR_BGR2GRAY)[..., None]
    saturated = luminance + 1.2 * (warm - luminance)
    dim = np.clip(saturated * .75, 0, 255).astype(np.uint8)
    return bind_capture(dim, layout=layout_of_frame(frame), overlay=capture_overlay(frame))


def _fixture(viewport, page, *, paid=False):
    width, height, inset = viewport
    frame = np.full((height, width, 3), (50, 49, 48), dtype=np.uint8)
    frame[:54] = (129, 130, 132)
    frame[:48, inset:inset + 58] = 248
    for x, y in ((32, 28), (42, 16), (42, 40)):
        frame[y - 2:y + 6, inset + x - 2:inset + x + 6] = 17
    _stamp_template(frame, "navigation/home.png", width - 30, 30)
    if inset:
        frame[:, :inset] = 0
    frame, layout = capture_canvas(frame, safe_inset_left=inset)
    scale = (width - inset) / 1280 if inset else height / 720
    center_x = width // 2
    rows = []
    if page in ("browse", "selected"):
        _stamp_template(frame, "daily_events/tickets.png", width - 174, 109)
    if page == "empty":
        return frame, [_row(width-185, 125, 80, 28, "10/10+")], None
    if page == "browse":
        card_y = height - (160 if inset else 150)
        _stamp_template(frame, "daily_events/promo_loot_card.png", center_x, card_y, scale)
        rows.extend((_row(width - 161, 180 + layout.extra_height // 2, 108, 30, "精选奖励"),
                     _row(center_x - 73, height - 245, 110, 24, "12小时23分"),
                     _row(center_x + 147, height - 244, 118, 23, "11小时58分")))
        target = (center_x, card_y)
    elif page == "selected":
        rows.extend((_row(inset + 105, 145, 115, 26, "08小时14分"),
                     _row(inset + 105, 207, 285, 48, "每日车辆战利品"),
                     _row(inset + 105, 270 + layout.extra_height // 2, 110, 30, "活动规则")))
        target = (inset + 340, height - 61)
        x, y = target
        frame[y - 22:y + 22, x - 85:x + 85] = (33, 240, 166)
        rows.append(_row(x - 31, y - 16, 62, 32, "进入"))
    else:
        rows.extend((_row(inset + 96, 110, 221, 42, "每日车辆战利品"),
                     _row(width - 490, 183, 110, 35, "俱乐部奖励"),
                     _row(width - 360, 183, 120, 35, "单人奖励"),
                     _row(width - 193, height - 77, 83, 33, "比赛")))
        badge = (inset + 225, 191)
        if paid:
            x, y = badge
            cv2.putText(frame, "1", (x + 10, y + 10), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (244, 244, 244), 3)
            rows.append(_row(x + 3, y - 14, 37, 30, "今1"))
        else:
            _stamp_template(frame, "daily_loot/hub_zero.png", *badge, scale=scale)
        target = (width - 151, height - 61)
    return frame, rows, target


class LootDegradedGalleryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)

    def see(self, frame, rows):
        return self.catalog.read(Observation(1, 0., frame, tuple(rows)))

    def review_open(self, seen, control):
        gateway = Gateway(None, self.fail, None)
        gateway.tracker.push(seen)
        return gateway.review(control, Effect.OPEN).verdict

    def test_untitled_carousel_needs_hud_and_cards_and_starts_right(self):
        from unittest.mock import Mock
        from ma9_agent.engine.gallery_navigation import GallerySweep
        from ma9_agent.engine.loot_flow import Go, LootRound, at_daily_gallery, seek_gallery

        for viewport in ((1570, 720, 81), (1584, 720, 71)):
            frame, rows, _ = _fixture(viewport, "empty")
            self.assertNotEqual(self.see(frame, rows).page, "daily_gallery")
            timers = [_row(x, 482, 116, 25, "08天22小时") for x in (240, 428, 616)]
            self.assertEqual(self.see(frame, rows+timers).page, "daily_gallery")
            for x in range(220, 1350, 188):
                frame[475:690, x:x+176] = (190, 115, 60)
            title = _row(205, 220, 210, 45, "冬至庆典")
            for bad in ([], rows, [title], rows+[dict(title, confidence=.2)], rows+[dict(title, text="!")],
                        rows+[title, _row(720, 360, 145, 35, "确认购买")]):
                self.assertNotEqual(self.see(frame, bad).page, "daily_gallery")
            seen = self.see(frame, rows+[title])
            self.assertEqual((seen.page, seen.facts["loot_selected"]), ("daily_gallery", False))
            port = Mock(searching_art=True, _sweep=GallerySweep())
            run = Mock(memo=LootRound(port), inputs=0, streak=2)
            self.assertEqual(at_daily_gallery(run, seen), Go("gallery_seek"))
            self.assertEqual(seek_gallery(run), Go("approach"))
            self.assertEqual(port._sweep.direction, 1)

    def test_missing_clock_only_expires_claims_not_green_entries_or_unique_art(self):
        for viewport in VIEWPORTS:
            with self.subTest(viewport=viewport):
                frame, rows, (x, y) = _fixture(viewport, "selected")
                own = _row(x-65, y-212, 110, 24, "22小时03分")
                neighbour = _row(x-256, y-212, 110, 24, "02天03小时")
                untimed = rows[1:]+[neighbour]
                for extra in ([], [own]):
                    self.assertIn("战利品入口", self.see(frame, untimed+extra).read.controls)
                frame[y-22:y+22, x-85:x+85] = (5, 205, 250)
                claims = [dict(r, text="领取") if r["text"] == "进入" else r for r in untimed]
                for extra in ([], [dict(own, text="00小时00分")], [_row(x, 390, 84, 26, "可领取")]):
                    seen = self.see(frame, claims+extra)
                    self.assertEqual(seen.facts["entry_state"], "expired")
                    self.assertNotIn("战利品入口", seen.read.controls)
                frame, rows, (x, _) = _fixture(viewport, "browse")
                neighbour_only = rows[:1] + rows[2:]
                self.assertIn("战利品卡片", self.see(frame, neighbour_only).read.controls)
                frame[y-16:y+16, x-80:x+80] = (5, 205, 250)
                self.assertNotIn("战利品卡片", self.see(frame, neighbour_only).read.controls)
                self.assertIn("战利品卡片", self.see(frame, rows).read.controls)

    def test_gallery_recovers_a_missing_enter_box_from_only_one_unpriced_button_face(self):
        from ma9_agent.engine.loot_pages import daily_gallery
        frame, rows, (x, y) = _fixture((1600, 720, 80), "selected")
        rows = [r for r in rows if r["text"] != "进入"]
        def read(label, extras=(), picture=frame):
            return daily_gallery(Observation(1, 0., picture, (*rows, *extras)), root=ROOT,
                                 read_line=lambda image, roi: [_row(*roi, label, .99)])
        self.assertEqual(read("进入").controls["战利品入口"].label, "进入")
        for label in ("￥5", "进入2", "确认", "补油", "领取"):
            self.assertNotIn("战利品入口", read(label).controls)
        self.assertNotIn("战利品入口", read("进入", [_row(x+33, y, 25, 20, "2")]).controls)
        frame[y-22:y+22, 1270:1440] = (33, 240, 166)
        self.assertNotIn("战利品入口", read("进入").controls)

    def test_tablet_guide_over_reward_paragraph_only_dismisses_the_background(self):
        from ma9_agent.engine.gallery_navigation import can_scroll_gallery
        frame, rows, _ = _fixture((1280, 800, 0), "browse")
        frame[:54] = 34
        rows.extend([_row(134, 539, 128, 25, "03天20小时"), _row(340, 541, 126, 22, "03天20小时"),
                     _row(88, 347, 546, 32, "规则：使用在寻车赛事中收集的车辆比赛，参加挑战赢取丰厚奖励！"),
                     _row(85, 411, 515, 35, "奖励：豪华车辆零件包、大量金币和蓝币。"),
                     _row(612, 457, 57, 14, "可领取", .819), _row(615, 733, 50, 26, "领取")])
        seen = self.see(frame, rows)
        self.assertEqual(set(seen.read.controls), {"关闭引导"})
        self.assertLess(seen.read.controls["关闭引导"].point[1], 340)
        self.assertFalse(can_scroll_gallery(seen, None))
        for label in ("确认购买", "收银台", "补油", "异地登录"):
            risky = self.see(frame, [*rows, _row(520, 317, 120, 30, label)])
            self.assertNotIn("关闭引导", risky.read.controls)

    def test_rule_paragraph_uses_its_own_alignment_across_insets_and_line_wraps(self):
        from ma9_agent.engine.evidence import Risk
        from ma9_agent.engine.gallery_navigation import can_scroll_gallery

        for (w, h, inset), gap in zip(VIEWPORTS, (68, 42, 29)):
            frame, rows, _ = _fixture((w, h, inset), "browse")
            left, y = inset + 117, h - 321
            rows.extend([_row(left-1, y-gap, 715, 36, "规则：使用在寻车赛事中收集的车辆比赛，参加挑战赢取丰厚奖励！"),
                         _row(left, y, 451, 31, "奖励：豪华车辆零件包、大量金币和蓝币。", .94)])
            with self.subTest(shape=(w,h)):
                seen = self.see(frame, rows)
                self.assertEqual(seen.raw.level, Risk.NOUN)
                self.assertTrue(can_scroll_gallery(seen, None))
                self.assertEqual(self.review_open(seen, "战利品卡片"), Verdict.SENT)
                self.assertNotIn("发车", seen.read.controls)
                # Full-frame detection split the heading and sentence at the
                # colon on the same frame that ROI OCR returned as one line.
                split = [*rows[:-1], _row(left, y, 84, 29, "奖励：", .971),
                         _row(left+69, y+2, 378, 27, "豪华车辆零件包、大量金币和蓝币。", .974)]
                self.assertEqual(self.review_open(self.see(frame, split), "战利品卡片"), Verdict.SENT)
                for shifted in (dict(box=[left+126, y+2, 378, 27]), dict(box=[left+69, y+49, 378, 27]),
                                dict(text="购买蓝币"), dict(confidence=.25)):
                    wrong = self.see(frame, [*split[:-1], dict(split[-1], **shifted)])
                    self.assertTrue(can_scroll_gallery(wrong, None))
                    self.assertEqual(self.review_open(wrong, "战利品卡片"), Verdict.SENT)
                for text in ("蓝币", "6元", "确认购买", "取消", "充值", "¥3", "广告"):
                    extra = _row(w//2-51, y+35, 102, 25, text, .1)
                    unsafe = self.see(frame, [*rows, extra])
                    self.assertEqual(can_scroll_gallery(unsafe, None), text != "确认购买")
                    self.assertEqual("战利品卡片" in unsafe.read.controls, text != "确认购买")
                for changed in (dict(text="奖励：消耗蓝币"), dict(text="奖励：请支付50蓝币"),
                                dict(box=[left, h-171, 418, 31])):
                    unsafe = self.see(frame, [*rows[:-1], dict(rows[-1], **changed)])
                    self.assertEqual(self.review_open(unsafe, "战利品卡片"), Verdict.SENT)
                    self.assertTrue(can_scroll_gallery(unsafe, None))

    def test_free_navigation_keeps_the_correct_target_after_combined_degradation(self):
        for viewport in VIEWPORTS:
            for variant in ("browse", "selected", "hub"):
                for transform in (np.asarray, degrade_frame):
                    with self.subTest(viewport=viewport, page=variant, transform=transform.__name__):
                        frame, rows, target = _fixture(viewport, variant)
                        page, control = {
                            "browse": ("daily_gallery", "战利品卡片"),
                            "selected": ("daily_gallery", "战利品入口"),
                            "hub": ("loot_hub", "选车"),
                        }[variant]
                        seen = self.see(transform(frame), rows)
                        self.assertEqual(seen.page, page, seen.note)
                        self.assertIn(control, seen.read.controls)
                        x, y = seen.read.controls[control].point
                        self.assertLessEqual(abs(x - target[0]), 5)
                        self.assertLessEqual(abs(y - target[1]), 5)
                        self.assertNotIn("发车", seen.read.controls)
                        self.assertEqual(self.review_open(seen, control), Verdict.SENT)

    def test_price_and_nonzero_hub_ticket_cannot_open_garage(self):
        from types import SimpleNamespace
        from ma9_agent.engine.loot_flow import at_loot_hub

        for viewport in VIEWPORTS:
            for paid in (False, True):
                with self.subTest(viewport=viewport, nonzero_ticket=paid):
                    frame, rows, _ = _fixture(viewport, "hub", paid=paid)
                    if not paid:
                        rows.append(_row(viewport[0] - 220, viewport[1] - 74, 71, 24, "¥10"))
                    seen = self.see(degrade_frame(frame), rows)
                    self.assertNotIn("发车", seen.read.controls)
                    self.assertNotEqual(self.review_open(seen, "选车"), Verdict.SENT)
                    if paid:
                        self.assertNotIn("选车", seen.read.controls)
                        self.assertEqual(at_loot_hub(SimpleNamespace(streak=3), seen).reason, "loot_ticket_not_free")

    def test_unrelated_price_does_not_block_gallery_controls_after_degradation(self):
        for viewport in VIEWPORTS:
            for variant, control in (("browse", "战利品卡片"), ("selected", "战利品入口")):
                with self.subTest(viewport=viewport, page=variant):
                    frame, rows, _ = _fixture(viewport, variant)
                    rows.append(_row(viewport[0] // 2, 330, 92, 29, "售价¥10"))
                    self.assertEqual(self.review_open(self.see(degrade_frame(frame), rows), control), Verdict.SENT)

    def test_nonzero_detail_digit_cannot_become_a_zero_under_blur_or_ocr_loss(self):
        images = image_folder(ROOT)
        for width, height, inset in VIEWPORTS:
            scale = (width - inset) / 1280 if inset else height / 720
            x, y = width - round(154 * scale), height - round(72 * scale)
            for name, amount in (("start_one", 1), ("start_two", 2)):
                with self.subTest(viewport=(width, height, inset), amount=amount):
                    frame = np.full((height, width, 3), 48, dtype=np.uint8)
                    frame[:, :inset] = 0
                    frame, _ = capture_canvas(frame, safe_inset_left=inset)
                    badge = cv2.imdecode(np.fromfile(images / "daily_events" / (name + ".png"),
                                                     np.uint8), cv2.IMREAD_COLOR)
                    badge = cv2.resize(badge, (round(badge.shape[1] * scale), round(badge.shape[0] * scale)))
                    h, w = badge.shape[:2]
                    left, top = x - round(92 * scale), y - h // 2
                    frame[top:top + h, left:left + w] = badge
                    for text in ("开始", f"开始今{amount}"):
                        rows = (_row(x - round(84 * scale), y - 19, 60, 38, text),)
                        _, _, _, zero_verified = _start(Observation(1, 0., degrade_frame(frame), rows), images)
                        self.assertFalse(zero_verified)
