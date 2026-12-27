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
                    expected = count if old or height > 730 or width == 1600 else None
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

    def test_cutout_detail_ticket_uses_measured_glyph_shape_without_a_price_override(self):
        from ma9_agent import daily_event_screen as screen
        from ma9_agent.viewport import capture_canvas

        for value, label in ((1, "one"), (2, "two")):
            canvas, _ = capture_canvas(np.full((720, 1600, 3), 31, np.uint8), safe_inset_left=78)
            canvas[586:681, 1234:1529] = [18, 251, 195]
            x, y = 1310, 601
            raw = screen._template(IMAGES, "start_" + label)
            canvas[y:y+64, x:x+146] = cv2.resize(raw, (146, 64), interpolation=cv2.INTER_LINEAR)
            self.assertEqual(screen.ticket_cost(canvas, IMAGES, True), value)
            number = canvas[y+14:y+51, x+114:x+137]
            number[:] = [18, 251, 195]
            self.assertIsNone(screen.ticket_cost(canvas, IMAGES, True))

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

    def test_narrow_right_glyph_can_miss_both_grids_but_speckles_cannot(self):
        from ma9_agent.vision import _measured_white
        from ma9_agent.mp_event_screen import _intro_button
        peak = (188, 233, 255)
        for h in (720, 802):
            f = np.zeros((h, 1280, 3), np.uint8)
            f[:43, :66] = peak
            for x in (80, 312, 547):
                f[h-88:h-51, x:x+193] = peak
            f[h-86:h-53, 1010:1210] = (92, 231, 222)
            f[16:61:3, 1219] = peak
            self.assertIsNone(_measured_white(f))
            # Three pixels wide, 45 high. Only the fine grid hits the glyph.
            f[16:61, 1220:1223] = peak
            f[16:61:3, 1219] = 0
            raw = f.copy()
            self.assertEqual(_measured_white(f), peak)
            self.assertTrue(_intro_button(f))
            np.testing.assert_array_equal(f, raw)
            f[99, 1019] = (189, 220, 255)
            self.assertIsNone(_measured_white(f))
            f[99, 1019] = 0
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

    def test_cast_accepts_only_a_single_step_on_a_supported_side_edge(self):
        from ma9_agent.vision import _measured_white, control_pixels
        from ma9_agent.screen_evidence import back_arrow
        peak = (188, 233, 255)
        for h in (720, 802):
            for x, y in ((3, 484), (1276, 491)):
                # Exercise both a point on the sampling grid and one between samples.
                f = self.cast(1280, h, peak)
                f[y-1:y+2, x] = (188, 224, 245)
                f[y, x] = (189, 224, 244)
                original = f.copy()
                self.assertEqual(_measured_white(f), peak)
                self.assertTrue(back_arrow(f))
                self.assertTrue((control_pixels(f, f[:6,:9]) == 255).all())
                np.testing.assert_array_equal(f, original)
                for color in ((190, 224, 244), (189, 224, 255), (189, 233, 254),
                              (189, 234, 244), (189, 125, 244), (255, 255, 255)):
                    changed = f.copy()
                    changed[y, x] = color
                    self.assertIsNone(_measured_white(changed), color)
                f[y-1, x] = (189, 224, 244)
                self.assertIsNone(_measured_white(f))
                f[y-1, x] = 0
                self.assertIsNone(_measured_white(f))
                central = self.cast(1280, h, peak)
                central[y-1:y+2, 950] = (188, 224, 245)
                central[y, 950] = (189, 224, 244)
                self.assertIsNone(_measured_white(central))


class MarginChecks(TestCase):
    def test_short_ticket_review_discards_weak_digits_and_never_scrolls_past_a_price(self):
        from ma9_agent import daily_loot as dl
        game = Mock()
        game.frame = np.zeros((720, 1280, 3), np.uint8)
        game.rows = [label("精选奖励", (900, 220, 115, 30))]
        game.text = "精选奖励"
        game.n = 2
        game._gallery_grade.return_value = "D"
        game.current_tickets.return_value = 10
        game.loot_card_selected.return_value = False
        game.match.return_value = None
        game._pack_surface_safe.return_value = True
        ref = ((335, 570), (359, 484, 44, 22))
        wallet = (1234, 987654)
        strong = game.rows + [label("0", (386, 488, 10, 18), .98)]
        weak = game.rows + [label("0", (386, 488, 10, 18), .89)]
        def locate(_, rows, directory, *, diag):
            original = rows is game.rows
            diag.update(card_hit=1, zero_badge=1, cost_text="40PORT" if original else "0")
            return [] if original else [ref[0]]
        with patch.object(dl, "read_balances", return_value=wallet), \
                patch.object(dl, "guard_reason", return_value=None) as risk, \
                patch.object(dl.screen, "event_title", return_value="D"), \
                patch.object(dl.screen, "locate_loot_tile_points", side_effect=locate), \
                patch.object(dl.screen, "loot_zero_review", return_value=ref):
            game._ticket_page.side_effect = [strong, weak, strong, None, strong, strong]
            self.assertEqual(dl.Loot._recheck_loot_badge(game, ref, wallet), ref[0])
            self.assertEqual(game.read.call_count, 6)
            game.tap.assert_not_called()
            game._ticket_page.side_effect = [strong, weak]*3
            game._recheck_loot_badge.side_effect = lambda *args: dl.Loot._recheck_loot_badge(game, *args)
            with self.assertRaisesRegex(RuntimeError, "金额未连续核实"):
                dl.Loot.locate_loot(game)
            game.tap.assert_not_called()
            game._ticket_page.side_effect = [strong, strong]
            risk.side_effect = [None, "purchase"]
            with self.assertRaisesRegex(RuntimeError, "价格或页面"):
                dl.Loot.locate_loot(game)
            game.tap.assert_not_called()

    def test_short_timer_requires_separate_print_and_never_accepts_a_raw_40(self):
        from ma9_agent.daily_event_screen import loot_zero_review, read_loot_zero
        f = np.zeros((720, 1280, 3), np.uint8)
        f[482:509, 256:363] = (54, 0, 240)
        paste(f, "promo_loot_card", 300, 531)
        paste(f, "promo_loot_zero", 359, 484)
        paste(f, "promo_loot_margin", 404, 487)
        f[486:515, 403:424] = cv2.copyMakeBorder(f[487:514, 404:423], 1, 1, 1, 1, cv2.BORDER_REFLECT_101)
        timer = label("58分45秒", (260, 483, 100, 23))
        cost = label("40", (368, 484, 32, 20), .67)
        art = label("BORT", (396, 487, 24, 13), .62)
        rows = [timer, cost, art]
        def review(tags, image=f):
            diag = {}
            self.assertFalse(locate_loot_tile_points(image, tags, IMAGES, diag=diag))
            return loot_zero_review(image, tags, IMAGES, diag.get("cost_text"))
        proof = ((335, 570), (359, 484, 44, 22))
        self.assertEqual(review(rows), proof)
        # An independent read can separate a previously merged price box.
        # The same card, margin, ticket outline and digit must all remain.
        direct = [timer, label("今0", (364, 481, 37, 23), .602), art]
        self.assertEqual(loot_zero_review(f, direct, IMAGES, "今0", direct=True), proof)
        for extra in ("1", "¥", "价格", "确认", "购买"):
            self.assertIsNone(loot_zero_review(f, direct+[label(extra, (388, 487, 9, 12))],
                                               IMAGES, "今0", direct=True))
        for amount in ("40", "今1", "10", "0元", "", "¥0"):
            self.assertIsNone(loot_zero_review(f, direct, IMAGES, amount, direct=True))
        self.assertIsNone(loot_zero_review(f, direct[:2], IMAGES, "今0", direct=True))
        self.assertEqual(review([timer, cost, dict(art, text="SORI")]), proof)
        for printed in ("PORT", "SPRT", "SPORT", "boRT", "port"):
            self.assertEqual(review([timer, cost, dict(art, text=printed)]), proof)
        mixed = label("anRT", (397, 489, 21, 9), .539)
        self.assertEqual(review([timer, label("今0", (368, 484, 30, 20), .71), mixed]), proof)
        for unsafe in ("COINS", "GOLD", "GEMS", "SHOP", "STORE", "PAY", "PRICE", "SP0RT", "USD",
                       "gOLd", "shop", "prIce", "cost", "SaLe", "cAsh", "pAid", "b0Rt"):
            self.assertIsNone(review([timer, cost, dict(art, text=unsafe)]), unsafe)
            self.assertIsNone(review([timer, direct[1], dict(mixed, text=unsafe)]), unsafe)
        self.assertIsNone(loot_zero_review(f, rows, IMAGES, "SPORT40"))
        self.assertIsNone(review([timer, cost, art, dict(art, text="PORT")]))
        for tags in ([timer, cost], [cost, art], [timer, dict(cost, confidence=.92), art],
                     [timer, dict(cost, box=[382, 485, 18, 19]), art],
                     [timer, cost, dict(art, text="COST")], [timer, dict(cost, text="BORT40")],
                     [dict(timer, text="23小时59分"), cost, art], [dict(timer, confidence=.55), cost, art],
                     [timer, cost, dict(art, box=[410, 487, 30, 13])]):
            self.assertIsNone(review(tags), tags)
        for text in ("确认", "购买", "¥40", "价格", "支付", "蓝币", "0元"):
            self.assertIsNone(review(rows+[label(text, (605, 385, 50, 20), .05)]), text)
        for x in (270, 389, 413):
            changed = f.copy()
            changed[480:511, x-4:x+5] = 255
            self.assertIsNone(review(rows, changed), x)
        def digit(value, score, offset=0):
            def read(roi):
                self.assertEqual(roi, (386, 488, 10, 18))
                return [label(value, (386+offset, 488, 10, 18), score)]
            return read_loot_zero(f, proof[1], read)
        self.assertTrue(digit("0", .96))
        self.assertFalse(digit("0", .89))
        self.assertFalse(digit("0", .99, 1))
        for text in ("40", "4", "00", "0元", "购买", "¥0", "8"):
            self.assertFalse(digit(text, .99))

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

    def test_split_tall_ticket_needs_dark_margin_and_two_independent_labels(self):
        from ma9_agent.daily_event_screen import is_zero_ticket_badge_text, loot_zero_review
        from ma9_agent.vision import TemplatePeak
        card = TemplatePeak(.985,(351,591,79,87),1.1139)
        ticket = TemplatePeak(.94,(434,541,46,23),1.0554)
        image = np.zeros((802,1280,3),np.uint8)
        cv2.rectangle(image,(462,545),(470,558),(245,245,245),2)
        image[545:556,472:485] = (148,115,85)
        amount = label("今0",(443,543,35,20),.824)
        edge = label("江",(472,545,13,11),.342)
        def probe(rows, icon=ticket, cost="江今0"):
            with patch("ma9_agent.daily_event_screen.timed_centers",return_value=[390]), \
                 patch("ma9_agent.daily_event_screen.template_peak",side_effect=[card,ticket,icon]):
                return loot_zero_review(image, rows, IMAGES, cost)
        self.assertFalse(is_zero_ticket_badge_text("江今0"))
        self.assertEqual(probe([amount,edge]), ((390,634),ticket.box))
        native = [label("今0",(442,542,35,19),.811), label("J",(472,544,12,11),.22)]
        self.assertFalse(is_zero_ticket_badge_text("J今0"))
        self.assertEqual(probe(native,cost="J今0"), ((390,634),ticket.box))
        self.assertIsNone(probe(native))
        self.assertIsNone(probe([amount,edge],cost="J今0"))
        for fault in (dict(confidence=.25),dict(text="1"),dict(text="¥"),dict(box=[471,548,10,9])):
            self.assertIsNone(probe([amount,dict(native[1],**fault)],cost="J今0"))
        self.assertIsNone(probe([dict(amount,text="J今0")],cost="J今0"))
        self.assertIsNone(probe([amount,edge],TemplatePeak(.905,ticket.box,1.0554)))
        self.assertIsNone(probe([dict(amount,text="江今0")]))
        self.assertIsNone(probe([dict(amount,confidence=.79),edge]))
        self.assertIsNone(probe([amount,dict(edge,confidence=.40)]))
        self.assertIsNone(probe([amount,dict(edge,box=[468,545,13,11])]))
        self.assertIsNone(probe([amount,edge,dict(edge)]))
        for text in ("0","40","¥","1","元","令","充值","购买","确定","是否"):
            self.assertIsNone(probe([amount,dict(edge,text=text)]))
            self.assertIsNone(probe([amount,edge,label(text,(441,543,15,21),.02)]))
        image[550,481] = 190
        self.assertIsNone(probe([amount,edge]))

    def test_split_ticket_page_noise_requires_a_separate_tilted_ticket(self):
        from ma9_agent.daily_event_screen import is_zero_ticket_badge_text, loot_zero_review
        from ma9_agent.vision import TemplatePeak
        card = TemplatePeak(.984,(351,591,79,87),1.1139)
        ticket = TemplatePeak(.94,(434,541,46,23),1.0554)
        icon = TemplatePeak(.931,(435,541,46,23),1.0554)
        image = np.zeros((802,1280,3),np.uint8)
        cv2.rectangle(image,(464,546),(470,558),(245,245,245),2)
        image[545:556,472:485] = (148,115,85)
        edge = label("江",(472,545,13,11),.342)
        def probe(row, *, badge=icon, border=edge, other=()):
            with patch("ma9_agent.daily_event_screen.timed_centers",return_value=[390]), \
                 patch("ma9_agent.daily_event_screen.template_peak",side_effect=[card,ticket,badge]):
                return loot_zero_review(image,[row,border,*other],IMAGES,border["text"]+row["text"])
        for row in (label("今0",(443,543,35,20),.669),label("40",(443,541,35,22),.612)):
            self.assertFalse(is_zero_ticket_badge_text("江"+row["text"]))
            image[545:560,446:460] = 0
            self.assertIsNone(probe(row))
            cv2.rectangle(image,(446,545),(459,558),(245,245,245),1)
            self.assertIsNone(probe(row))
            image[545:560,446:460] = 0
            cv2.fillConvexPoly(image,np.array([(446,555),(454,545),(459,548),(451,558)]),
                               (245,245,245))
            for glyph in ("江","扛","L"):
                noise = dict(edge,text=glyph)
                self.assertFalse(is_zero_ticket_badge_text(glyph+row["text"]))
                self.assertEqual(probe(row,border=noise),((390,634),ticket.box))
            for text in ("40", "今1","0","40元","¥0","购买","确认","今0正","币","价","元"):
                self.assertIsNone(probe(row,other=[label(text,(453,541,16,21),.01)]))
                self.assertIsNone(probe(row,border=dict(edge,text=text)))
            self.assertIsNone(probe(row,badge=TemplatePeak(.924,icon.box,icon.scale)))
            self.assertIsNone(probe(row,border=dict(edge,confidence=.40)))
            image[550,481] = (140,140,140)
            self.assertIsNone(probe(row))
            image[550,481] = (148,115,85)

    def test_joined_badge_needs_a_single_box_crossing_a_dark_border(self):
        from ma9_agent.daily_event_screen import is_zero_ticket_badge_text, loot_zero_review
        from ma9_agent.vision import TemplatePeak
        image = np.zeros((802,1280,3), np.uint8)
        cv2.rectangle(image, (462,545), (470,558), (245,245,245), 2)
        image[541:564,480:489] = (134,103,75)
        card = TemplatePeak(.985, (351,591,79,87), 1.1139)
        badge = TemplatePeak(.927, (434,541,46,23), 1.0554)
        icon = TemplatePeak(.914, (435,541,46,23), 1.0554)
        amount = label("40江", (441,539,48,24), .596)

        def probe(row=amount, extra=(), ticket=icon, cost="40江"):
            with patch("ma9_agent.daily_event_screen.timed_centers", return_value=[390]), \
                    patch("ma9_agent.daily_event_screen.template_peak", side_effect=[card,badge,ticket]):
                return loot_zero_review(image, [row,*extra], IMAGES, cost)

        self.assertFalse(is_zero_ticket_badge_text("40江"))
        self.assertEqual(probe(), ((390,634), badge.box))
        for text in ("40", "40元", "41江", "40¥", "40江0", "江40", "今1"):
            self.assertIsNone(probe(dict(amount, text=text), cost=text))
        for fault in (dict(confidence=.70), dict(confidence=.01), dict(box=[454,539,48,24]),
                      dict(box=[441,539,39,24]), dict(box=[441,539,48,12])):
            self.assertIsNone(probe(dict(amount, **fault)))
        for extra in ("1", "0", "¥12", "40江", "购买", "确认"):
            self.assertIsNone(probe(extra=[label(extra, (458,541,16,22), .03)]))
        self.assertIsNone(probe(ticket=TemplatePeak(.909,icon.box,icon.scale)))
        image[550,482] = 180
        self.assertIsNone(probe())
        image[550,482] = 132
        image[542:564,458:474] = 0
        self.assertIsNone(probe())

    def test_split_numeric_box_only_requests_review_beside_dark_blue_art(self):
        from ma9_agent.daily_event_screen import is_zero_ticket_badge_text, loot_zero_review
        from ma9_agent.vision import TemplatePeak
        card = TemplatePeak(.984,(351,591,79,87),1.1139)
        badge = TemplatePeak(.94,(434,541,46,23),1.0554)
        icon = TemplatePeak(.931,(435,541,46,23),1.0554)
        image = np.zeros((802,1280,3),np.uint8)
        cv2.rectangle(image,(462,545),(470,558),(245,245,245),2)
        image[544:556,472:485] = (148,115,85)
        amount = label("40",(443,541,35,22),.63)
        def probe(rows, cost, ticket=icon):
            with patch("ma9_agent.daily_event_screen.timed_centers",return_value=[390]), \
                    patch("ma9_agent.daily_event_screen.template_peak",side_effect=[card,badge,ticket]):
                return loot_zero_review(image,rows,IMAGES,cost)
        self.assertIsNone(probe([amount], "40"))
        for glyph, score, limit in (("J",.22,.25), ("T",.49,.50)):
            edge = label(glyph,(472,545,13,11),score)
            combined = glyph + "40"
            self.assertFalse(is_zero_ticket_badge_text(combined))
            self.assertEqual(probe([amount,edge],combined), ((390,634),badge.box))
            self.assertIsNone(probe([dict(amount,text=combined)],combined))
            self.assertIsNone(probe([amount,edge],combined,TemplatePeak(.923,icon.box,icon.scale)))
            for bad in (dict(confidence=.70), dict(text="4"), dict(text="0"), dict(text="40元"),
                        dict(box=[458,541,16,20]), dict(box=[436,541,35,22])):
                self.assertIsNone(probe([dict(amount,**bad),edge],combined))
            for bad in (dict(confidence=limit), dict(text="¥"), dict(text="1"), dict(box=[478,545,13,11])):
                self.assertIsNone(probe([amount,dict(edge,**bad)],combined))
            for extra in ("0","¥5","价格","确认购买","充值"):
                self.assertIsNone(probe([amount,edge,label(extra,(453,542,14,21),.02)],combined))
            for rgb in ((0,0,150),(120,120,120),(210,170,130)):
                image[550,481] = rgb
                self.assertIsNone(probe([amount,edge],combined))
            image[550,481] = (148,115,85)

    def test_split_margin_requires_both_raw_zero_crops(self):
        from ma9_agent.daily_event_screen import read_loot_zero
        frame = np.zeros((802,1280,3),np.uint8)
        cv2.rectangle(frame,(462,545),(470,558),(245,245,245),2)
        def check(fault=None):
            calls = []
            def read(roi):
                calls.append(roi)
                row = label("0",roi,.95)
                if fault and len(calls) == fault[0]:
                    row.update(fault[1])
                return [row]
            ok = read_loot_zero(frame,(434,541,46,23),read,split_edge=True)
            return ok,calls
        self.assertEqual(check(),(True,[(458,541,16,22),(459,541,14,22)]))
        for index in (1,2):
            for change in (dict(text="40"),dict(text="1"),dict(text="0元"),dict(text="确认"),
                           dict(confidence=.899),dict(box=(458,542,16,20))):
                self.assertFalse(check((index,change))[0])
        frame[550:552,460:472] = 255
        self.assertEqual(check(),(False,[]))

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


class SelectedLootChecks(TestCase):
    @staticmethod
    def tile(h=802, x=380, clock="11小时02分"):
        from ma9_agent.daily_event_screen import _scaled_template
        from ma9_agent.daily_loot import Loot
        scale = h / 720
        y = h - round(49*scale)
        s = Loot(None, ROOT, ROOT)
        s.frame = f = np.full((h,1280,3), 30, np.uint8)
        f[:50] = 125
        paste(f, "tickets", 1065, 91)
        paste(f, "../daily_loot/free", 256, 143)
        art = _scaled_template(IMAGES,"promo_loot_card",round(scale*1.125,3))
        a,b = art.shape[:2]
        left, top = x-b//2, y-round(122*scale)-a//2
        f[top:top+a,left:left+b] = art
        f[y-17:y+17,x-100:x+100] = (5,205,250)
        f[y+round(29*scale):y+round(35*scale),x-101:x+101] = (0,245,199)
        s.rows = [label("每日车辆战利品", (90,205,270,37)),
                  label("每日车辆战利品活动规则", (90,290,346,25)),
                  label(clock, (90,140,152,34)), label("10/10+", (1110,94,110,27)),
                  label("领取",(x-24,y-12,48,24))]
        s.text = "".join(w["text"] for w in s.rows)
        s.read, s.tap, s.record = Mock(), Mock(), Mock()
        return s

    @patch("ma9_agent.daily_loot.read_balances", return_value=(150,2200))
    def test_claim_is_only_the_active_selected_outer_tile(self, wallet):
        for h,x in ((720,750),(802,380)):
            s = self.tile(h,x,"58分45秒")
            entry = s.loot_entry()
            self.assertEqual((entry.point[0],entry.tickets), (x,10))
            self.assertFalse(entry.stable([s.frame]*2))
            self.assertTrue(entry.stable([s.frame]*3))
            for y0,x0,w,b in entry.controls:
                changed = s.frame.copy()
                changed[y0:y0+b,x0:x0+w] = 0
                self.assertFalse(entry.stable([s.frame, changed, s.frame]))
                with patch.object(s,"frame",changed):
                    self.assertIsNone(s.loot_entry())
            for bad in ("领取","进入","已结束","已过期","俱乐部奖励","单人奖励","10","确认","￥","购买","蓝币"):
                with self.subTest(bad=bad), patch.object(s,"rows",s.rows+[label(bad,(x-10,h-90,40,20),.05)]):
                    try:
                        self.assertIsNone(s.loot_entry())
                    except RuntimeError:
                        pass  # An explicit safety stop is also valid.
            s.rows[-1]["box"][0] += 225
            self.assertIsNone(s.loot_entry())
            s.tap.assert_not_called()
        for clock in ("00分00秒","25小时25分","01小时74分","过期"):
            self.assertIsNone(self.tile(clock=clock).loot_entry())
        self.assertIsNone(self.tile(x=65).loot_entry())

    @patch("ma9_agent.daily_loot.read_balances", return_value=(150,2200))
    def test_selected_tile_waits_for_light_before_reading_three_whole_frames(self, wallet):
        from ma9_agent.daily_loot import Loot
        for height in (720,802):
            s = self.tile(height)
            entry = s.loot_entry()
            good = s.frame.copy()
            bright = good.copy()
            y,x,w,h = entry.controls[0]
            bright[y:y+h,x:x+w] = (156,242,251)
            self.assertTrue(entry.sweeping(bright,good))
            self.assertFalse(entry.sweeping(good,bright))
            for box in entry.controls[2:]:
                changed = bright.copy()
                y,x,w,h = box
                changed[y:y+h, x:x+w] = 0
                self.assertFalse(entry.sweeping(changed,good))
            with patch("ma9_agent.currency_guard.is_forbidden_purchase_visual",return_value=True):
                self.assertFalse(entry.sweeping(bright,good))
            s.read = Loot.read.__get__(s)
            s.reader = Mock()
            s.reader.capture.side_effect = [bright,good.copy(),bright,good.copy()]
            s.reader.read.return_value = s.rows
            s.tap.side_effect = RuntimeError("verified outer")
            with patch("ma9_agent.daily_loot.wait_or_stop"), self.assertRaisesRegex(RuntimeError,"verified outer"):
                s.enter()
            self.assertEqual(s.reader.capture.call_count,4)
            self.assertEqual(s.reader.read.call_count,2)  # Plus the original full-page observation.
            for call in s.reader.read.call_args_list:
                self.assertTrue(np.array_equal(call.args[1],good))
            s.tap.assert_called_once_with(*entry.point,"enter free loot")

    @patch("ma9_agent.daily_loot.read_balances", return_value=(150,2200))
    def test_adverse_read_after_sweep_vetoes_the_entry(self, wallet):
        from ma9_agent.daily_loot import Loot
        s = self.tile()
        s.read = Loot.read.__get__(s)
        s.reader = Mock()
        s.reader.capture.return_value = s.frame
        s.reader.read.side_effect = [s.rows, s.rows+[label("确认购买",(581,431,160,50),.05)]]
        with patch("ma9_agent.daily_loot.wait_or_stop"), self.assertRaises(RuntimeError):
            s.enter()
        s.tap.assert_not_called()

    @patch("ma9_agent.daily_loot.read_balances", return_value=(150,2200))
    def test_three_clean_outer_frames_and_exactly_one_entry(self, wallet):
        s = self.tile()
        entry = s.loot_entry()
        with patch.object(s,"loot_entry",side_effect=[entry,entry,None,entry,entry,entry]):
            with self.assertRaisesRegex(RuntimeError,"未重复进入"):
                s.enter()
        s.tap.assert_called_once_with(*entry.point,"enter free loot")
        self.assertEqual(s.read.call_count, 5+1+9)
        s.tap.reset_mock()
        wallet.side_effect = [(150,2200), (150,2200), (149,2200)]
        with self.assertRaisesRegex(RuntimeError, "入口余额变化"):
            s.enter()
        s.tap.assert_not_called()
        wallet.side_effect = [(150,2200)]*3 + [(150,2210)]
        with patch.object(s, "hub",return_value=True), self.assertRaisesRegex(RuntimeError,"内页余额"):
            s.enter()
        self.assertEqual(s.tap.call_count,1)


class PromoCardChecks(TestCase):
    @patch("ma9_agent.daily_loot.read_balances",return_value=(200,1500))
    def test_flashing_card_needs_two_fresh_matches_after_the_last_gap(self, wallet):
        g = guide(1280,802)
        g.text = "限时充值奖励"
        g._promo_card_point = (390,634)
        g._promo_tickets = 10
        pair = (390,wallet.return_value)
        g.free_card_beside_promo = Mock(side_effect=[None,pair,None,pair,None,pair,None,pair,pair])
        g.check_gallery = Mock()
        g.gallery = g.loot_card_selected = Mock(return_value=True)
        g.current_tickets = Mock(return_value=10)
        def read(delay):
            if g.tap.called:
                g.text = "每日车辆战利品活动规则"
        g.read.side_effect = read
        g.leave_promo()
        self.assertEqual(g.free_card_beside_promo.call_count,9)
        self.assertGreater(len(set(r.args[0] for r in g.read.call_args_list[:-1])),1)
        g.tap.assert_called_once_with(390,634,"切换到零票赛事卡，跳过充值活动")

    def test_tall_promo_only_rechecks_disputed_zero_with_an_independent_clean_page(self):
        from ma9_agent import daily_event_screen as screen
        g = guide(1280,802)
        ref = ((390,634),(434,541,46,23))
        title = label("限时充值奖励",(85,208,249,47))
        desc = label("充值赛事 赛事期间进行购买，领取稀有奖励。",(89,298,557,32))
        clean = [title,desc,label("精选奖励",(1143,237,98,33)),label("今0",(444,543,34,18))]
        rows = clean[:-1] + [label("40正",(442,540,50,23),.65)]
        g.rows = rows
        g.text = "".join(w["text"] for w in rows)
        g.gallery = Mock(return_value=True)
        g.current_tickets = Mock(return_value=10)
        g.reader.read = Mock(return_value=clean)
        wallet = (26939,22505325)
        def locate(im,words,directory,*,diag):
            diag.update(card_hit=1,zero_badge=1,cost_text=words[-1]["text"])
            return [] if words is rows else [ref[0]]
        with patch("ma9_agent.mp_event_screen._back_arrow",return_value=True), \
                patch("ma9_agent.daily_loot.read_balances",return_value=wallet) as balance, \
                patch.object(screen,"loot_zero_review",return_value=ref) as review, \
                patch.object(screen,"read_loot_zero",return_value=True) as digit, \
                patch.object(screen,"locate_loot_tile_points",side_effect=locate):
            self.assertEqual(g.free_card_beside_promo(),(390,wallet))
            self.assertEqual(g._promo_review,ref)
            self.assertEqual(review.call_args.args[1],rows[2:])
            digit.return_value = False
            self.assertIsNone(g.free_card_beside_promo())
            digit.return_value = True
            rows[-1]["text"] = "40江"
            self.assertEqual(g.free_card_beside_promo(),(390,wallet))
            self.assertTrue(digit.call_args.kwargs["split_edge"])
            for bad in ("40", "0元", "1", "40正", "40江", "今00", "今1", "¥0", "确认", "购买", "价格"):
                g.reader.read.return_value = clean[:-1]+[dict(clean[-1],text=bad)]
                self.assertIsNone(g.free_card_beside_promo(),bad)
            g.reader.read.return_value = clean
            for text in ("充值赛事立即购买", "充值赛事 赛事期间进行购买，领取稀有奖励。补油", "限时充值奖励购买"):
                rows[1] = dict(desc, text=text)
                self.assertIsNone(g.free_card_beside_promo(),text)
            rows[1] = desc
            for bad in ("40","4","今1","10","0元","购买","确认"):
                rows[-1]["text"] = bad
                self.assertIsNone(g.free_card_beside_promo(),bad)
            rows[-1]["text"] = "40正"
            balance.side_effect = [wallet,(wallet[0]-1,wallet[1])]
            self.assertIsNone(g.free_card_beside_promo())
            balance.side_effect = None
            g.current_tickets.side_effect = [10,9]
            self.assertIsNone(g.free_card_beside_promo())
            g.tap.assert_not_called()

    def test_promo_recheck_must_keep_the_same_ticket_pixels_and_remaining_count(self):
        for change in ("amount", "tickets"):
            g = guide(1280,802)
            g.text = "限时充值奖励"
            g._promo_card_point = (390,634)
            g._promo_review = (g._promo_card_point,(434,541,46,23))
            g._promo_tickets = 10
            g.free_card_beside_promo = Mock(return_value=(390,(100,200)))
            def drift(*args):
                if change == "amount":
                    g.frame[541:564,434:480] = 255
                else:
                    g._promo_tickets = 9
            g.read.side_effect = drift
            with self.assertRaisesRegex(RuntimeError,"票数变化|标记未静止"):
                g.leave_promo()
            g.tap.assert_not_called()

    def test_shield_follows_unique_card_if_tall_ticket_rounds_smaller(self):
        from ma9_agent import daily_event_screen as screen
        original = screen.template_peak

        def locate(frame, words, *, secondary=.92, artwork=.98, offset=0):
            card_reads = 0

            def peaks(f, d, name, rect, **kwargs):
                nonlocal card_reads
                hit = original(f, d, name, rect, **kwargs)
                if name in ("promo_free_ticket", "promo_loot_zero") and hit:
                    # The 802p card measured 79x87, but the ticket fit 46x23.
                    score = secondary if name == "promo_loot_zero" else .93
                    return type(hit)(score, (427, 540, 46, 23), 1.0554)
                if name == "promo_loot_card" and hit and kwargs.get("unique_above") == .88:
                    card_reads += 1
                    x, y, w, h = hit.box
                    return type(hit)(artwork, (x+(offset if card_reads > 1 else 0), y, w, h), hit.scale)
                return hit
            with patch.object(screen, "template_peak", side_effect=peaks):
                return locate_loot_tile_points(frame, words, IMAGES)

        f, rows = preview_card(1280, 802)
        self.assertEqual(locate(f, rows), [(399, 635)])
        for extra in (dict(secondary=.89), dict(artwork=.95), dict(offset=5)):
            self.assertFalse(locate(f, rows, **extra), extra)
        for missing in ("stem", "dot", "all", "ring"):
            self.assertFalse(locate(*preview_card(1280, 802, missing=missing)), missing)
        for text in ("40", "今1", "0元", "¥0", "0今0"):
            self.assertFalse(locate(f, [rows[0], dict(rows[1], text=text)]), text)
        self.assertFalse(locate(f, rows + [rows[1]]))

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

    def test_small_confident_mark_needs_local_proof_and_full_cross(self):
        f, rows = offer()
        mark = label("7", (650,378,11,11), .98)
        cross = label("X", (1060,99,41,40), .64)
        self.assertIsNone(daily_ad_artifacts(rows+[mark], f))
        words = rows + [cross, mark]
        regions = daily_ad_artifacts(words, f)
        self.assertEqual(regions, (0,1,2))
        letter = label("S", (646,374,15,15), .39)
        self.assertEqual(self.replay(f, words, new_words=rows+[cross, letter]), (1, [("click",1080,118)]))
        self.assertTrue(verify_offer_art(f, regions, StoragePaths.desktop(ROOT)))
        self.assertEqual(self.replay(f, words), (1, [("click",1080,118)]))
        changed = f.copy()
        changed[381:385,653:658] = 0
        self.assertFalse(verify_offer_art(changed, regions, StoragePaths.desktop(ROOT)))
        self.assertEqual(self.replay(f, words, changed=changed), (0, []))
        for fault in ("£","7元","价格","确认","购买","蓝币","77","¥"):
            other = words[:-1]+[dict(mark,text=fault)]
            self.assertIsNone(daily_ad_artifacts(other,f))
            self.assertEqual(self.replay(f, words, new_words=other), (0, []))
        for box in ((558,298,12,12),(650,378,15,9),(666,308,9,9),(955,385,9,11)):
            other = words[:-1]+[dict(mark,box=box)]
            self.assertEqual(self.replay(f, other), (0, []))
        for extra in ("8", "7.8", "￥", "确认", "£9"):
            self.assertEqual(self.replay(f,words+[label(extra,(662,379,7,7),.05)]),(0,[]))

    def test_offer_neutral_vehicle_stroke_only_allows_the_verified_close(self):
        frame, words = offer()
        nose = label("-", (778,379,94,61), .25)
        rows = words+[label("-", (650,379,7,7), .35),nose]
        self.assertEqual(daily_ad_artifacts(rows,frame),(0,2))
        self.assertEqual(self.replay(frame,rows),(1,[("click",1080,118)]))
        for fault in (dict(text="90"),dict(text="1"),dict(text="¥"),dict(text="GO"),
                      dict(text="购买"),dict(confidence=.35),dict(box=(738,379,96,61))):
            self.assertEqual(self.replay(frame,rows[:-1]+[dict(nose,**fault)]),(0,[]))
        changed = frame.copy()
        changed[393:417,794:849] = 255
        self.assertEqual(self.replay(frame,rows,changed=changed),(0,[]))

    def test_positioned_cross_requires_full_panel_when_art_detections_flicker(self):
        f, words = offer()
        words.append(label("X",(1058,96,44,42),.59))
        noisy = words+[label("-",(926,411,7,7),.219),label("-",(650,379,6,7),.634)]
        self.assertEqual(daily_ad_artifacts(noisy,f),(0,1,2))
        self.assertEqual(self.replay(f,words,new_words=noisy),(1,[("click",1080,118)]))
        changed = f.copy()
        changed[380:390,650:662] = 0
        self.assertEqual(self.replay(f,words,changed=changed),(0,[]))
        for text in ("购买","价格","£","90","确认"):
            self.assertEqual(self.replay(f,words,new_words=words+[label(text,(926,411,7,7),.02)]),(0,[]))
