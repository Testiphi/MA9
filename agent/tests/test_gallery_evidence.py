"""Fixtures shared by both hosts. Keep price words even where a card has known artwork."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ma9_agent import common_popups as popups
from ma9_agent.daily_event_screen import locate_loot_tile_points
from ma9_agent.daily_events import DailyEvents
from ma9_agent.daily_loot import guard_reason
from ma9_agent.device_port import StoragePaths
from ma9_agent.popup_vision import daily_ad_artifacts, verify_offer_art
from test_daily_events import IMAGES, paste
from test_mp_runtime import _FakeContext, _FakeController

ROOT = Path(__file__).resolve().parents[2]
LAYOUTS = ((1280, 720), (1600, 720), (1280, 802), (1280, 960))
REWARD = "奖励：豪华车辆零件包、大量金币和蓝币"


def label(value, box, score=.99):
    return dict(text=value, box=list(box), confidence=score)


def guide(width=1280, height=720):
    frame = np.full((height, width, 3), 30, np.uint8)
    dx, dy = (width-1280)//2, (height-720)//2
    paste(frame, "claim_guide", 376+dx, 385+dy)
    paste(frame, "tickets", 1076+2*dx, 90)
    rows = [label("巅峰赛事：Ford Mustang", (82, 165+dy, 513, 52)),
            label("规则：使用在寻车赛事中收集的车辆比赛，参加挑战赢取", (88, 307+dy, 704, 32)),
            label("寻车竞赛", (89, 274+dy, 118, 33)),
            label("精选奖励", (1145+2*dx, 197+dy, 96, 30)),
            label("可领取", (610+dx, 415+dy, 61, 26)),
            label("领取", (615+dx, 653+2*dy, 50, 26)),
            label(REWARD, (86, 371+dy, 513, 33))]
    action = object.__new__(DailyEvents)
    action.frame, action.rows, action.n = frame, rows, 1
    action.text = "".join(r["text"] for r in rows)
    action.directory, action.ctx = IMAGES, None
    action.record, action.tap, action.read = Mock(), Mock(), Mock()
    action.reader = SimpleNamespace(read=Mock(side_effect=lambda ctx, img, roi, **kw: [label(REWARD, roi)]))
    return action


def timer_gallery(width=1280, height=802):
    g = guide(width, height)
    frame = np.full((height, width, 3), 28, np.uint8)
    scale = height/720
    px = lambda n: round(n*scale)
    y = height-px(239)
    edge = width-px(61)
    for i in range(4):
        x = edge-px(185)*i
        # Timers share the stopwatch and the thin strokes of the day glyph.
        frame[y:y+px(29), x:x+px(123)] = (54, 0, 240)
        for l, t, w, h in ((11, 6, 4, 15), (20, 6, 4, 15), (11, 6, 13, 3), (11, 19, 13, 3),
                           (35, 9, 5, 10), (46, 9, 5, 10), (55, 9, 12, 2), (55, 14, 12, 2),
                           (58, 14, 2, 8)):
            frame[y+px(t):y+px(t+h), x+px(l):x+px(l+w)] = 245
    g.card = x + px(81)
    g.rows = [label("D级杯", (110, 215, 90, 34)), label("精选奖励", (1030, 230, 99, 31)),
              label("03天17小时", (x+3, y, px(116), px(27))),
              label("06元", (edge+3, y, width-edge-3, px(27)), .82)]
    g.frame, g.text, g.hunt, g.grade = frame, "".join(r["text"] for r in g.rows), True, "hunt"
    g.base, g.event, g.available_only = None, None, False
    g.current_tickets, g.enter_point = Mock(return_value=4), Mock(return_value=None)
    g.gallery, g._gallery_grade = Mock(return_value=True), Mock(return_value="D")
    g.read.side_effect = lambda delay: setattr(g, "n", g.n+1)
    answers = ["03天17小时"]*2 + ["06"]*2 + ["06天"]*2
    feed = iter(answers*3)
    g.reader.read.side_effect = lambda ctx, img, roi, **kw: [label(next(feed), roi)]
    return g, edge, y


class ClippedClockChecks(TestCase):
    def view(self, g, choices=None, balances=None):
        tile = g.frame[-178:-104, 244:356]
        with patch("ma9_agent.daily_events.read_balances", return_value=(100, 1000), side_effect=balances), \
             patch("ma9_agent.daily_event_screen.gallery_choices", return_value=[(g.card-18, True, tile)],
                   side_effect=choices):
            return g._preview_at_cut_clock([])

    def test_review_is_limited_to_another_card_body_and_never_exempts_a_price(self):
        for w, h in LAYOUTS:
            with self.subTest(size=(w, h)):
                g, _, _ = timer_gallery(w, h)
                original = [dict(r) for r in g.rows]
                self.assertEqual(guard_reason(g.frame, g.rows), "6元")
                self.assertTrue(self.view(g))
                self.assertEqual(g.reader.read.call_count, 18)
                self.assertEqual(g.read.call_count, 3)
                g.tap.assert_called_once_with(g.card, h-145, "按图标查看活动卡片")
                self.assertEqual(g.rows, original)
                self.assertEqual(guard_reason(g.frame, g.rows), "6元")
                with self.assertRaises(RuntimeError):
                    g.check_gallery()

    def test_clipped_label_must_be_unique_and_the_entire_day_reference_is_required(self):
        for value in ("6元", "16元", "06.00元", "06円", "￥06", "00元", "06元起"):
            g, _, _ = timer_gallery()
            g.rows[-1]["text"] = value
            self.assertFalse(self.view(g))
            g.tap.assert_not_called()
        for value in ("确认", "购买", "价格", "蓝币", "￥", "03元", "06元", "0.99元", "重新登录", "取消"):
            g, _, _ = timer_gallery()
            g.rows.append(label(value, (411, 340, 88, 22), .01))
            self.assertFalse(self.view(g))
            g.tap.assert_not_called()
        for case in ("inside", "clock", "reference", "stroke", "price", "strong", "entry", "balance", "handoff"):
            g, x, y = timer_gallery()
            if case == "inside":
                g.rows[-1]["box"][0] -= 10
            if case == "clock":
                g.frame[y:y+32, x:x+32] = (54, 0, 240)
            if case == "reference":
                g.rows[-2]["text"] = "03元17小时"
            if case == "stroke":
                g.frame[y:y+32, -7:] = (54, 0, 240)
            if case == "price":
                g.rows.append(label("99", (x-19, y, 17, 20), .01))
            if case == "strong":
                g.rows[-1]["confidence"] = .98
            if case == "entry":
                g.enter_point.return_value = (300, 735)
            if case == "balance":
                g.current_tickets.return_value = None
            if case == "handoff":
                g.base = object()
            with self.subTest(case=case):
                self.assertFalse(self.view(g))
                g.tap.assert_not_called()

    def test_lost_card_changed_wallet_or_disagreement_in_last_frame_stops(self):
        for case in ("digits", "yuan", "weak", "currency", "moved", "tickets", "wallet", "missing", "same_frame"):
            g, _, _ = timer_gallery()
            def change(delay):
                if case == "same_frame":
                    return
                g.n += 1
                if g.n == 3:
                    if case == "digits":
                        g.reader.read.side_effect = lambda c, i, roi, **kw: [label("07", roi)]
                    elif case in ("yuan", "weak"):
                        g.reader.read.side_effect = lambda c, i, roi, **kw: [
                            label("06元" if case == "yuan" else "03天17小时", roi, .96)]
                    elif case == "currency":
                        g.rows.append(label("€", (110, 450, 15, 23), .01))
                    elif case == "moved":
                        g.frame[638:669, g.card-43:g.card+43] = 254
                    elif case == "tickets":
                        g.current_tickets.return_value = 5
            g.read.side_effect = change
            balances = [(100, 1000), (100, 1000), (100, 999)] if case == "wallet" else None
            target = [(g.card, True, g.frame[-178:-104, 244:356])]
            choices = [target, target, []] if case == "missing" else None
            with self.subTest(case=case), self.assertRaises(RuntimeError):
                self.view(g, choices, balances)
            g.tap.assert_not_called()


class TransitionChecks(TestCase):
    def gallery(self, sequence):
        g = guide()
        g.hunt = True
        g.gallery = Mock(return_value=True)
        g.title = Mock(return_value="Nissan GTR-50 Italdesign")
        g.enter_point = Mock(return_value=(285, 656))
        g.current_tickets = Mock(return_value=5)
        g.frame[482:507, 383:506] = (50, 0, 242)
        paste(g.frame, "promo_loot_zero", 508, 484)
        token = label("$0", (518, 486, 26, 18), .47)
        base = [label("精选奖励", (1145, 197, 96, 30))]
        g.rows = base+[token]
        g.text = "精选奖励$0"
        steps = iter(sequence)
        def read(delay):
            g.n += 1
            following = next(steps)
            g.rows = base+([label(following, token["box"], .47)] if following else [])
            g.text = "精选奖励"+following
        g.read.side_effect = read
        return g

    def test_wait_for_two_original_consecutive_clean_observations_without_input(self):
        with patch("ma9_agent.daily_events.read_balances", return_value=(100, 300)):
            for steps in (("", ""), ("", "$0", "", "")):
                g = self.gallery(steps)
                g.safe()
                self.assertEqual(g.read.call_count, len(steps))
                self.assertIsNone(guard_reason(g.frame, g.rows))
                g.tap.assert_not_called()
            for steps in (("$0",)*5, ("", "确认"), ("$0", "充值"), ("", "¥"), ("", "6元")):
                g = self.gallery(steps)
                with self.subTest(steps=steps), self.assertRaises(RuntimeError):
                    g.safe()
                g.tap.assert_not_called()
            for case in ("amount", "nearby", "strong", "icon", "tickets"):
                g = self.gallery(("", ""))
                if case == "amount":
                    g.rows[-1]["text"] = "$1"
                if case == "nearby":
                    g.rows.append(label("2", (553, 486, 11, 20), .02))
                if case == "strong":
                    g.rows[-1]["confidence"] = .96
                if case == "icon":
                    g.frame[480:511, 505:567] = 0
                if case == "tickets":
                    g.current_tickets.side_effect = [5, 5, 4]
                with self.subTest(case=case), self.assertRaises(RuntimeError):
                    g.safe()
                if case != "tickets":
                    g.read.assert_not_called()
                g.tap.assert_not_called()


class GalleryChecks(TestCase):
    def test_fused_score_only_waits_for_two_new_clean_full_frames(self):
        def setup():
            g = guide()
            g.frame[:] = 15
            g.images = IMAGES.parent
            g.vehicles = (dict(title="BMW i8 Roadster", **{"class":"D"}),)
            g.base = SimpleNamespace(balance=(31025,43050), tickets=7)
            g.current_tickets = Mock(return_value=7)
            g.frame[20:40,650:672] = (225,126,0)
            header = [label("31,025+", (700,20,74,19)), label("43,050+", (860,20,100,19)),
                      label("BMW", (172,113,50,18)), label("i8 ROADSTER", (172,130,166,24)),
                      label("TOUCHDRIVE", (842,622,114,28))]
            fused = label("2,件$", (941,96,101,69), .49)
            local = [label("2,122", (947,124,94,34)), label("性能分", (971,104,60,27))]
            g.rows = header+[fused]
            g.text = "".join(r["text"] for r in g.rows)
            g.reader.read.side_effect = lambda *_: local
            return g, header+local

        for mode in ("normal", "amount", "second_symbol", "bad_local", "changed_model",
                     "changed_rank", "price", "missing_rank", "tickets", "wallet"):
            g, fresh = setup()
            last = [dict(r) for r in fresh]
            if mode == "amount":
                g.rows[-1]["text"] = "2,122$"
            if mode == "second_symbol":
                g.rows.insert(0,label("￥", (204,151,13,16), .01))
            if mode == "bad_local":
                g.reader.read.side_effect = lambda *_: [label("付款", (947,124,94,34))]
            if mode == "changed_model":
                last[3]["text"] = "M3"
            if mode == "changed_rank":
                last[-2]["text"] = "2,111"
            if mode == "price":
                last.append(label("6元",(190,540,43,29), .01))
            if mode == "missing_rank":
                last.pop(-2)
            if mode == "tickets":
                g.current_tickets.side_effect = [7,7,6]
            if mode == "wallet":
                last[0]["text"] = "31,020+"
            it = iter((fresh,last,last,last))
            def next_frame(delay):
                g.rows = next(it)
                g.text = "".join(r["text"] for r in g.rows)
            g.read.side_effect = next_frame
            with self.subTest(mode=mode):
                if mode == "normal":
                    g._await_score_label("BMW i8 Roadster")
                    self.assertEqual(g.read.call_count, 2)
                    g.safe()
                else:
                    with self.assertRaises(RuntimeError):
                        g._await_score_label("BMW i8 Roadster")
                        g.safe()
                g.tap.assert_not_called()

    def test_dimmed_guide_only_reviews_isolated_icon_with_two_matching_wallets(self):
        def make(width, height):
            g = guide(width, height)
            dx, dy = width-1280, height-720
            paste(g.frame, "guide_orange", dx+493, 13)
            g.frame[20:40, dx+650:dx+672] = (76, 43, 0)
            g.rows.pop()
            g.rows.extend([label("领取", (998+dx//2, 653+dy, 50, 26)),
                           label("39,075+", (700+dx, 20, 79, 22)),
                           label("22,323,452+", (863+dx, 20, 112, 22)),
                           label("€", (501+dx, 22, 12, 11), .27)])
            g.text = "".join(r["text"] for r in g.rows)
            g.reader.read.side_effect = lambda *args: g.rows[:-1]
            return g

        for w, h in LAYOUTS:
            with self.subTest(size=(w,h)):
                g = make(w, h)
                g.close_guide()
                self.assertEqual(g.reader.read.call_count, 2)
                self.assertEqual(g.read.call_count, 3)
                g.tap.assert_called_once_with(410+(w-1280)//2, 192+(h-720)//2, "关闭领取说明")
                self.assertEqual(guard_reason(g.frame, g.rows), "€")
        for mode in ("wrong_position", "missing_icon", "strong", "amount", "different_symbol",
                     "missing_blue", "changed_wallet", "duplicate", "adjacent_only", "fresh_risk", "conflict"):
            g = make(1280, 720)
            if mode == "wrong_position":
                g.rows[-1]["box"][0] += 16
            elif mode == "missing_icon":
                g.frame[13:45,493:525] = 0
            elif mode == "strong":
                g.rows[-1]["confidence"] = .99
            elif mode == "amount":
                g.rows.insert(0, label("6", (516, 20, 14, 15), .01))
            elif mode == "different_symbol":
                g.rows[-1]["text"] = "￥"
            elif mode == "missing_blue":
                g.frame[20:40,650:672] = 0
            elif mode == "changed_wallet":
                g.reader.read.side_effect = [g.rows[:-1], g.rows[:-3]+[label("39,073+",(700,20,79,22)),g.rows[-2]]]
            elif mode == "duplicate":
                g.rows.insert(0, label("领取", (635, 655, 50, 26)))
            elif mode == "adjacent_only":
                del g.rows[5]
            elif mode == "fresh_risk":
                g.reader.read.side_effect = [g.rows[:-1], g.rows[:-1]+[label("取消",(100,110,70,28),.05)]]
            elif mode == "conflict":
                g.rows.insert(0, label("另一台设备登录", (220, 210, 180, 23), .01))
            with self.subTest(mode=mode), self.assertRaises(RuntimeError):
                g.close_guide()
            g.tap.assert_not_called()

    def test_only_hint_background_is_released_after_two_still_frames(self):
        for w, h in LAYOUTS:
            with self.subTest(size=(w,h)):
                g = guide(w,h)
                self.assertEqual(guard_reason(g.frame, g.rows), "蓝币")
                g.close_guide()
                g.tap.assert_called_once_with(410+(w-1280)//2, 192+(h-720)//2, "关闭领取说明")
                self.assertEqual(guard_reason(g.frame, g.rows), "蓝币")
                self.assertEqual(g.reader.read.call_count, 4)
                g.check_gallery()

    def test_vetoes_inside_and_outside_the_caption(self):
        for name in ("确认", "取消", "价格", "购买", "￥", "蓝币", "99元", "重新登录"):
            g = guide()
            g.rows.append(label(name, (500, 375, 48, 24), .01))
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                g.close_guide()
            g.tap.assert_not_called()
        for mode in ("weak", "moved", "wrong_page", "conflict", "changed", "missing_ticket", "amount"):
            g = guide()
            if mode == "weak":
                g.rows[-1]["confidence"] = .95
            if mode == "moved":
                g.rows[-1]["box"][0] += 145
            if mode == "wrong_page":
                g.rows[0]["text"] = "其他赛事"
            if mode == "missing_ticket":
                g.frame[68:146,1000:1153] = 0
            if mode == "amount":
                g.rows[-1]["text"] += "100"
            if mode == "conflict":
                g.reader.read.side_effect = lambda c,f,b,**kw: [label(REWARD if b[0]==86 else "确认", b)]
            if mode == "changed":
                def change(*args):
                    patch = g.frame[172:212,380:440]
                    patch[:] = 255 - patch
                g.read.side_effect = change
            with self.subTest(mode=mode), self.assertRaises(RuntimeError):
                g.close_guide()
            g.tap.assert_not_called()


    def test_rule_fragments_do_not_exempt_other_text(self):
        for w,h in LAYOUTS:
            g = guide(w,h)
            g.rows[1]["text"] = "规则：使用在寻车赛事中收集的车辆比赛，"
            g.rows.append(label("参加挑战贏取", (620,307+(h-720)//2,163,32)))
            g.text = "".join(r["text"] for r in g.rows)
            g.check_gallery()
            for suffix in ("确认", "购买", "￥6", "价格", "蓝币"):
                g.rows[-1]["text"] = "参加挑战贏取"+suffix
                g.text = "".join(r["text"] for r in g.rows)
                with self.subTest(size=(w,h),suffix=suffix), self.assertRaises(RuntimeError):
                    g.check_gallery()
            g.tap.assert_not_called()


def preview_card(width=1280, height=720, *, missing=None):
    frame = np.zeros((720,1280,3), np.uint8)
    paste(frame, "promo_loot_card", 323, 531)
    paste(frame, "promo_free_ticket", 382, 484)
    yellow = (0,251,212)
    shape = np.array([(421,464),(441,464),(441,480),(431,486),(421,480)], np.int32)
    cv2.fillConvexPoly(frame, shape, yellow)
    if missing not in ("stem", "all"):
        frame[469:477,430:433] = 10
    if missing not in ("dot", "all"):
        frame[479:482,430:433] = 10
    if missing == "ring":
        frame[489:500,409:418] = 255
    dx = (width-1280)//2
    scale = height/720.
    screen = np.zeros((height,width,3), np.uint8)
    screen[:,dx:dx+1280] = cv2.resize(frame, (round(1280*scale), height))[:,:1280]
    return screen, [label(t, (round(x*scale)+dx,round(y*scale),round(w*scale),round(h*scale)), c)
                    for t,x,y,w,h,c in (("0",418,461,26,26,.74), ("今0",392,487,28,14,.72))]


class DisplayCast(TestCase):
    @staticmethod
    def cast(w=1280, h=802, peak=(188,233,255)):
        f = np.full((h,w,3),31,np.uint8)
        f[150:214,100:263] = 0
        f[:48,:58] = peak
        cv2.polylines(f,[np.array(((44,17),(32,29),(44,41)),np.int32)],False,(14,14,14),3)
        f[108:160, -125:-65] = peak
        f[370:418, 501:581] = peak
        f[658:691, 774:934] = peak
        return f

    def test_fixed_print_registers_a_cast_display_but_cannot_move_a_numeral(self):
        from ma9_agent import daily_event_screen as screen
        from ma9_agent.vision import align_control_prefix
        for width, height in LAYOUTS:
            for kind, count in (("one", 1), ("two", 2)):
                f = self.cast(width, height)
                ref = screen._template(IMAGES, "start_"+kind)
                h, w = ref.shape[:2]
                tile = cv2.copyMakeBorder(ref, 3, 3, 3, 3, cv2.BORDER_REPLICATE)
                sample = cv2.warpAffine(tile, np.float32(((1, 0, .09), (0, 1, -.34))),
                                        (w+6, h+6), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
                x, y = width-233, height-98
                f[y-3:y+h+3, x-3:x+w+3] = np.rint(sample.astype(float)*[188, 233, 255]/255)
                before = f.copy()
                with self.subTest(size=(width, height), count=count):
                    old = screen._ticket_digit(f, f[y:y+h, x:x+w], ref, (99, 12, 118, 42))
                    if count == 2:
                        self.assertFalse(old)
                    expected = count if old or height > 730 else None
                    self.assertEqual(screen.ticket_cost(f, IMAGES, True), expected)
                    np.testing.assert_array_equal(f, before)
                    for mode in ("missing", "offset", "damaged"):
                        damaged = before.copy()
                        field = damaged[y+12:y+42, x+99:x+118]
                        if mode == "missing":
                            field[:] = 220
                        if mode == "offset":
                            field[:] = np.roll(field, 3, 1)
                        if mode == "damaged":
                            field[8:19, 4:15] = 15
                        self.assertIsNone(screen.ticket_cost(damaged, IMAGES, True))
                    self.assertIsNone(align_control_prefix(tile, ref, 99))
                    self.assertIsNone(align_control_prefix(tile[2:-2, 2:-2], ref, 1))
                    flat = np.full_like(ref, 152)
                    self.assertIsNone(align_control_prefix(tile[2:-2, 2:-2], flat, 99))
                    different = tile[2:-2, 2:-2].copy()
                    different[:, :99] = 0
                    self.assertIsNone(align_control_prefix(different, ref, 99))

    def test_start_numeral_must_agree_with_the_price_and_lone_warnings_still_block(self):
        from ma9_agent.daily_event_screen import verified_start_rows
        from ma9_agent.viewport import layout_of_frame
        for w, h in LAYOUTS:
            layout = layout_of_frame(self.cast(w, h))
            region = [w-233, h-98, 124, 50]
            rows = [label("开始今2", region)]
            self.assertIsNone(verified_start_rows(layout, rows, 1))
            self.assertIsNone(verified_start_rows(layout, rows, 0))
            self.assertEqual(verified_start_rows(layout, rows, 2)[0]["text"], "开始")
            for name in ("确认", "价格", "充值", "¥", "1", "3", "4元", "$0"):
                self.assertIsNone(verified_start_rows(layout, rows+[label(name, region, .01)], 2))

    def test_measured_colour_is_visual_only_and_scoped_to_one_capture(self):
        from ma9_agent.screen_evidence import back_arrow
        from ma9_agent.viewport import capture_canvas, capture_overlay, bind_capture
        from ma9_agent.vision import control_pixels, _measured_white
        for w,h in LAYOUTS:
            for peak in ((188,233,255),(233,245,255),(206,240,255),(255,255,255)):
                raw = self.cast(w,h,peak)
                original = raw.copy()
                bind_capture(raw,overlay=(400,70,551,90))
                frame,_ = capture_canvas(raw)
                with self.subTest(peak=peak, size=(w,h)), patch(
                        "ma9_agent.vision._measured_white", wraps=_measured_white) as measured:
                    self.assertTrue(back_arrow(frame))
                    self.assertTrue((control_pixels(frame,frame[:6,:9])==255).all())
                    self.assertEqual(measured.call_count,1)
                    self.assertEqual(capture_overlay(frame),(400,70,551,90))
                    np.testing.assert_array_equal(raw,original)
                    raw[-1,-1] = 255
                    fresh,_ = capture_canvas(raw)
                    self.assertTrue((control_pixels(fresh,fresh[:6,:9])==peak).all())
                    self.assertEqual(measured.call_count,2)

    def test_warm_multiplayer_nav_uses_distributed_white_without_changing_lime_or_ocr(self):
        from ma9_agent.vision import _measured_white
        from ma9_agent.mp_event_screen import _intro_button
        for h in (720, 802):
            peak = (188, 233, 255)
            f = np.zeros((h, 1280, 3), np.uint8)
            f[:43, :66] = peak
            for x in (80, 312, 547):
                f[h-88:h-51, x:x+193] = peak
            f[h-86:h-53, 1010:1210] = (92, 231, 222)
            self.assertIsNone(_measured_white(f))
            self.assertFalse(_intro_button(f))
            # A narrow edge glyph missed by the first sampling lattice.
            f[14:98:6, 1219] = peak
            raw = f.copy()
            self.assertEqual(_measured_white(f), peak)
            self.assertTrue(_intro_button(f))
            np.testing.assert_array_equal(f, raw)
            f[0, -1] = 255
            self.assertFalse(_intro_button(f))
            f[0, -1] = 0
            f[h-86:h-53, 1010:1210] = peak
            self.assertFalse(_intro_button(f))

    def test_one_coloured_banner_dark_screen_and_counterexamples_do_not_calibrate(self):
        from ma9_agent.vision import _measured_white
        from ma9_agent.screen_evidence import back_arrow
        for mode in ("small","all","cold","dark","flat","higher","single"):
            f = self.cast()
            if mode=="small":
                f=f[:250,:300]
            elif mode=="all":
                f[:]=(188,233,255)
            elif mode=="cold":
                f=f[:,:,::-1].copy()
            elif mode=="dark":
                f=f//2
            elif mode=="flat":
                f[f==0]=90
            elif mode=="single":
                f[54:]=0
            else:
                f[117,615] = (189,230,255)
            with self.subTest(mode=mode):
                self.assertIsNone(_measured_white(f))
                self.assertFalse(back_arrow(f))
        f=self.cast()
        f[:48,:58]=f[0,0]
        self.assertFalse(back_arrow(f))


class MarginChecks(TestCase):
    def test_icon_review_only_accepts_an_independent_zero_in_an_intact_ring(self):
        from ma9_agent.daily_event_screen import read_loot_zero, is_zero_ticket_badge_text
        image = np.zeros((802,1280,3), np.uint8)
        box = (410,541,46,23)
        cv2.rectangle(image,(438,545),(446,558),(245,245,245),2)
        def verified(text,score,frame=image):
            def read(roi):
                self.assertEqual(roi,(434,542,16,20))
                return [label(text,roi,score)]
            return read_loot_zero(frame,box,read)
        self.assertTrue(verified("0",.96))
        self.assertFalse(verified("0",.89))
        for raw in ("4","40","40正","01","10","0元","¥0","购买","0.0","8"):
            self.assertFalse(is_zero_ticket_badge_text(raw))
            self.assertFalse(verified(raw,.99))
        image[551:553,437:448] = 255
        self.assertFalse(verified("0",.99))

    def test_icon_review_does_not_authorize_a_price_or_detached_digit(self):
        from ma9_agent.daily_event_screen import loot_zero_review
        from ma9_agent.vision import TemplatePeak
        f = np.zeros((802,1280,3),np.uint8)
        card = TemplatePeak(.99,(326,591,79,87),1.1139)
        ticket = TemplatePeak(.94,(410,541,46,23),1.0554)
        def probe(text,conf=.71,x=414,extra=()):
            with patch("ma9_agent.daily_event_screen.timed_centers",return_value=[367]), \
                 patch("ma9_agent.daily_event_screen.template_peak",side_effect=[card,ticket,ticket]):
                return loot_zero_review(f,[label(text,(x,539,54,26),conf),*extra],IMAGES,text)
        self.assertEqual(probe("40正"),((365,634),ticket.box))
        self.assertIsNone(probe("40正",.90))
        self.assertIsNone(probe("40正",x=435))
        for text in ("40","4","1","10","0元","¥0","41正","40.0"):
            self.assertIsNone(probe(text))
        for text in ("支付","确认购买","¥20"):
            self.assertIsNone(probe("40正",extra=[label(text,(670,384,30,19))]))

    def test_only_independent_dark_print_can_be_separated(self):
        f = np.zeros((720,1280,3), np.uint8)
        paste(f,"promo_loot_card",323,531)
        paste(f,"promo_free_ticket",382,484)
        paste(f,"promo_loot_margin",426,487)
        # Continue the coloured print through the 3x3 filter border.
        f[486:515,425:446] = cv2.copyMakeBorder(f[487:514,426:445],1,1,1,1,cv2.BORDER_REFLECT_101)
        cost = label("令0",(392,487,28,14),.52)
        extra = label("SPORT",(419,489,28,16))
        words = [cost,extra]
        diag = {}
        self.assertEqual(locate_loot_tile_points(f,words,IMAGES,diag=diag),[(358,570)])
        self.assertEqual(diag["margin"],1)
        self.assertEqual(words[1]["text"],"SPORT")
        for text in ("40","1","10","00","0元","1令0","令0SPORT","¥0","确认","0.0"):
            self.assertFalse(locate_loot_tile_points(f,[dict(cost,text=text),extra],IMAGES),text)
        for text in ("9","支付","PRICE","COST","CNY","PAY","USD","EUR","SALE","¥1","购买","TOKENS","SPEND"):
            self.assertFalse(locate_loot_tile_points(f,[cost,dict(extra,text=text)],IMAGES),text)
        for other in ([cost,extra,extra],[cost,dict(extra,box=[391,487,22,16])],[dict(cost,text="令0SPORT")]):
            self.assertFalse(locate_loot_tile_points(f,other,IMAGES))
        with patch("ma9_agent.vision.load_template", return_value=None):
            self.assertFalse(locate_loot_tile_points(f,words,IMAGES))
        for left in (408,431):
            changed=f.copy()
            changed[493:497,left:left+5]=255
            self.assertFalse(locate_loot_tile_points(changed,words,IMAGES))


class PromoCardChecks(TestCase):
    def test_distinct_shield_above_a_genuine_free_badge(self):
        for w,h in LAYOUTS:
            with self.subTest(size=(w,h)):
                frame, rows = preview_card(w,h)
                diag = {}
                pts = locate_loot_tile_points(frame, rows, IMAGES, diag=diag)
                self.assertEqual(len(pts), 1)
                self.assertEqual(diag["notification"],1)
                self.assertEqual(diag["cost_text"], "今0")
                for missing in ("stem","dot","all","ring"):
                    frame, rows = preview_card(w,h,missing=missing)
                    self.assertFalse(locate_loot_tile_points(frame,rows,IMAGES), missing)

    def test_ticket_moves_with_timer_and_shield_stays_on_card(self):
        frame, rows = preview_card()
        frame[484:507,382:427] = 0
        paste(frame, "promo_free_ticket", 399,485)
        words = [rows[0],label("A",(410,488,12,10)),label("0",(424,488,12,12))]
        self.assertEqual(locate_loot_tile_points(frame,words,IMAGES), [(358,570)])
        words[-1]["text"] = "2"
        self.assertFalse(locate_loot_tile_points(frame,words,IMAGES))

    def test_no_price_splitting_or_extra_zero(self):
        frame, rows = preview_card()
        a,b = rows
        for extra in ([dict(b,text="0今0")], [dict(a,text="1"),b], [dict(a,text="¥"),b],
                      [a,dict(b,text="今1")], [a,dict(b,text="10")], [a,dict(b,text="今0元")],
                      [a,dict(b,text="¥0")], [a,b,b], [dict(a,box=[418,485,26,26]),b],
                      [a,b,label("0",(418,487,11,14))]):
            with self.subTest(rows=extra):
                self.assertFalse(locate_loot_tile_points(frame,extra,IMAGES))
        # Two plausible but spatially distinct templates must never be merged.
        from ma9_agent.daily_event_screen import template_peak
        def ambiguous(f,d,name,rect,**kw):
            hit = template_peak(f,d,name,rect,**kw)
            if name == "promo_loot_zero":
                return SimpleNamespace(center=(418,494),score=.99)
            return hit
        with patch("ma9_agent.daily_event_screen.template_peak", side_effect=ambiguous):
            self.assertFalse(locate_loot_tile_points(frame,rows,IMAGES))

    def test_promo_requires_still_pixels_and_both_coordinates(self):
        for mode in ("stale", "y", "missing"):
            g = guide()
            g.text = "限时充值奖励"
            g.free_card_beside_promo = Mock(return_value=(358, (100,200)))
            g._promo_card_point = (358,570)
            def change(*args):
                if mode == "stale":
                    g.frame[545:595,334:382] = 251
                else:
                    g._promo_card_point = (358,580) if mode == "y" else None
            g.read.side_effect = change
            with self.subTest(mode=mode), self.assertRaisesRegex(RuntimeError,"未静止|位置变化"):
                g.leave_promo()
            g.tap.assert_not_called()


def offer(width=1280, height=720):
    original = cv2.imdecode(np.frombuffer((ROOT/"captures/每日超能礼包广告.png").read_bytes(), np.uint8), 1)
    dx,dy = (width-1280)//2, (height-720)//2
    frame = np.zeros((height,width,3),np.uint8)
    frame[dy:dy+720,dx:dx+1280] = original
    words = [label("每日超能礼包", (446+dx,140+dy,383,63)),
             label("超值特惠 每日仅此一次！", (498+dx,215+dy,282,27)),
             label("立即购买", (561+dx,562+dy,157,45))]
    return frame, words


class OfferTests(TestCase):
    def replay(self, frame, words, *, changed=None, new_words=None):
        ctrl = _FakeController()
        ctx = _FakeContext(ctrl)
        frames = iter([frame, frame, frame if changed is None else changed, np.zeros_like(frame)])
        reads = iter([words, words if new_words is None else new_words])
        with patch("ma9_agent.vision_nodes.recognition_storage", return_value=StoragePaths.desktop(ROOT)):
            result = popups.dismiss_common_popups(ctx, stop_on_spend=True, max_rounds=1,
                        capture_fn=lambda _: next(frames), ocr_fn=lambda *_: next(reads), sleep=lambda _: None)
        return result.handled_count, ctrl.actions

    def test_neutral_artifact_does_not_supply_a_click_target(self):
        for w,h in LAYOUTS:
            f, rows = offer(w,h)
            dx,dy = (w-1280)//2, (h-720)//2
            for r in (label("-", (650+dx,379+dy,7,7), .35), label("2", (650+dx,380+dy,9,8), .08),
                      label("9", (932+dx,365+dy,132,82), .11)):
                with self.subTest(size=(w,h), text=r["text"]):
                    words = rows + [r]
                    obs = popups.classify_common_popup(words,frame=f)
                    self.assertEqual(obs.action, popups.PopupActionKind.ABORT_SAFE)
                    self.assertIsNone(obs.target)
                    self.assertEqual(self.replay(f, words), (1,[("click",1080+dx,118+dy)]))

    def test_unknown_or_changed_art_stays_blocked_on_all_three_captures(self):
        f, rows = offer()
        words = rows + [label("-", (650,379,7,7), .35)]
        self.assertFalse(verify_offer_art(f, (0,), None))
        changed = f.copy()
        changed[372:393,641:666] = 255
        self.assertFalse(verify_offer_art(changed, (0,), StoragePaths.desktop(ROOT)))
        with TemporaryDirectory() as folder:
            self.assertFalse(verify_offer_art(f, (0,), StoragePaths.desktop(Path(folder))))
        with patch("ma9_agent.vision.load_template", return_value=None):
            self.assertEqual(self.replay(f, words), (0, []))
        self.assertEqual(self.replay(changed, words), (0, []))
        self.assertEqual(self.replay(f, words, changed=changed), (0, []))
        self.assertEqual(self.replay(f, words, new_words=rows), (0, []))
        for text in ("确认", "取消", "9.9", "100", "购买", "点券", "¥", "$", "£", "价格", "兑换", "蓝币"):
            risk = rows + [label(text, (650,379,7,7), .01)]
            with self.subTest(text=text):
                self.assertIsNone(daily_ad_artifacts(risk, f))
                self.assertEqual(self.replay(f, words, new_words=risk), (0, []))
        for extra in (label("0", (650,379,7,7), .3), label("-", (320,320,8,8), .3),
                      label("5", (581,385,24,26), .3)):
            self.assertIsNone(daily_ad_artifacts(words+[extra], f))
