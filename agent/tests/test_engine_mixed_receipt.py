"""Synthetic scrollable award rows. No user screenshots or OCR caches required."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import unittest

import cv2
import numpy as np

from ma9_agent.engine.common_pages import receipt
from ma9_agent.engine.evidence import Observation, Risk, assess_risk
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.mp_event_rewards import CREDIT_ART, TOKEN_ART
from ma9_agent.screen_evidence import compact
from ma9_agent.viewport import bind_capture, capture_canvas, layout_of_frame, snapshot_canvas
from ma9_agent.vision import load_template
from test_engine_pages import mixed_cards, read_line as classic_lines

ROOT = Path(__file__).resolve().parents[2]
IMAGES = ROOT / "assets/resource/image"


def _paste(frame, art, x, y, scale=1.):
    glyph = cv2.resize(art, None, fx=scale, fy=scale)
    h, w = glyph.shape[:2]
    l, t = round(x)-w//2, round(y)-h//2
    frame[t:t+h, l:l+w] = glyph


def wide_cards(width=1600, left=52, right=0, scroll=0, money=("75", "42,500", "13")):
    """Draw only local panel marks, varying insets, row position and values."""
    frame, _ = capture_canvas(np.zeros((720, width, 3), np.uint8),
                              safe_inset_left=left, safe_inset_right=right)
    rows = []
    mid, sx, sy = (width+left-right)/2, (width-left-right)/1280, width/1280
    s = (sx+sy)/2

    def label(text, x, y, w=62, h=28):
        rows.append(dict(text=text, box=[round(x)-w//2, round(y)-h//2, w, h], confidence=.995))
        return round(x), round(y)

    heading = load_template(IMAGES, "daily_loot/prize.png", None)
    _paste(frame, heading[5:46, 42:143], *label("恭喜!", mid-12, 54, 104, 48))
    _paste(frame, heading[50:], *label("你获得了这些奖励", mid, 101, 208, 34))
    bx, by = label("继续", width-right-124*s, 720-62*s, 72, 40)
    frame[by-round(37*s):by+round(37*s), bx-round(90*s):bx+round(90*s)] = 255
    _paste(frame, load_template(IMAGES, "daily_loot/prize_next.png", None), bx, by, s)
    cx = round(mid-566*sx+scroll)
    a, b = label("稀有卡牌", cx, 360-168*sy, 100)
    frame[b-8:b+8, a-36:a+36:4] = 255
    a, b = label("图纸", cx+84*sx, 360-136*sy)
    frame[b-10:b+10, a-27:a+27] = 255
    a, b = label("x2", cx+76*sx, 360-111*sy)
    frame[b-10:b+10, a-27:a+27] = (0, 228, 195)
    x, y = label("交易价格：", cx, 360+144*sy, 92)
    frame[y-12:y+12, x-46:x+46] = (70, 0, 255)
    frame[y-6:y+6, x-34:x+34:4] = 255
    tx, ty = label(money[0], cx, 360+168*sy)
    badge = np.full((17, 17, 3), (60, 0, 255), np.uint8)
    badge[3:6, 3:14] = badge[6:14, 7:10] = 0
    _paste(frame, badge, tx-6.5*len(money[0])*s, ty, s)
    frame[ty-8:ty+8, tx+2:tx+23:4] = 255
    for i, (name, art) in enumerate((("金币", CREDIT_ART), ("蓝币", TOKEN_ART)), 1):
        x = cx+i*283*sx
        a, b = label(name, x+80*sx, 360-136*sy)
        frame[b-10:b+10, a-27:a+27] = 255
        ax, ay = label(money[i], x, 360+95*sy, 106 if i == 1 else 50, 36)
        frame[ay-10:ay+10, ax-20:ax+20:4] = 255
        _paste(frame, load_template(IMAGES, *art), ax+4*s, ay-123*s, s)
        for sign in (-1, 1):
            edge = ax+round(sign*106*s)
            frame[ay-round(245*s):ay+round(28*s), edge-1:edge+2] = (220, 160, 0)
    obs = Observation(1, 0., frame, tuple(rows))

    def lines(image, roi):
        x, y, w, h = roi
        point = x+w//2, y+h//2
        if not np.array_equal(image[y:y+h, x:x+w], frame[y:y+h, x:x+w]):
            return []
        return [dict(text=word.text, confidence=.995, box=roi)
                for word in obs.evidence.words if word.point == point]

    return obs, lines


def changed(obs, target, **changes):
    return replace(obs, rows=tuple(dict(row, **changes) if compact(row["text"]) == target else row
                                   for row in obs.rows))


def extra(obs, text, x=450, y=620):
    return replace(obs, rows=(*obs.rows, dict(text=text, box=[x-14, y-9, 28, 18], confidence=.05)))


def painted(obs, x, y, w, h, color):
    image = snapshot_canvas(obs.frame)
    image[y-h//2:y+h//2, x-w//2:x+w//2] = color
    return replace(obs, frame=image)


class MixedReceiptTests(unittest.TestCase):
    def setUp(self):
        self.obs, self.lines = wide_cards()
        self.assertEqual(receipt(self.obs, ROOT, self.lines).facts, dict(passive_blue=13, passive_coins=42500))

    def assert_blocked(self, obs, reader):
        page = receipt(obs, ROOT, reader)
        if page is not None:
            self.assertNotIn("passive_blue", page.facts)
            self.assertNotIn("passive_coins", page.facts)
            self.assertFalse(page.controls and
                             assess_risk(obs.rows, obs.frame, explained=page.explained).level <= Risk.GLYPH)

    def test_wide_layouts_keep_the_original_control_and_separate_payout(self):
        for w, left, right, scroll, values in (
            (1560, 0, 30, 18, ("24", "9,000", "8")),
            (1600, 52, 0, 0, ("75", "42,500", "13")),
            (1680, 27, 22, 42, ("36", "103,900", "154")),
        ):
            with self.subTest(width=w):
                obs, lines = wide_cards(w, left, right, scroll, values)
                cat = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT, read_line=lines)
                seen = cat.read(obs)
                expected = dict(passive_coins=int(values[1].replace(",", "")), passive_blue=int(values[2]))
                self.assertEqual(seen.page, "receipt", seen.note)
                self.assertEqual((seen.risk.level, seen.raw.level), (Risk.CLEAR, Risk.NOUN))
                self.assertEqual(seen.facts, expected)
                self.assertEqual(set(seen.read.controls), {"继续"})
                target = next(w.point for w in obs.evidence.words if w.text == "继续")
                self.assertEqual(seen.read.controls["继续"].point, target)

    def test_missing_words_never_grant_partial_credit_but_can_leave_the_receipt(self):
        for lost in [(w.text,) for w in self.obs.evidence.words] + [
            ("交易价格:", "蓝币"), ("金币", "42,500"), ("交易价格:", "蓝币", "金币")
        ]:
            with self.subTest(lost=lost):
                rows = tuple(row for row in self.obs.rows if compact(row["text"]) not in lost)
                page = receipt(replace(self.obs, rows=rows), ROOT, self.lines)
                if "继续" in lost:
                    self.assertIsNone(page)
                else:
                    self.assertFalse(page.facts)
                    self.assertEqual(set(page.controls), {"继续"})

    def test_against_purchases_confirmation_extras_and_reordered_cards(self):
        for text in ("+", "＋", "购买", "确认", "补油", "蓝币", "价格", "充值", "兑换", "50", "广告",
                     "下一步", "继续", "¥30", "£30", "支付", "SHOP", "SALE", "5USD", "T30", "允许"):
            with self.subTest(text=text):
                self.assert_blocked(extra(self.obs, text, 91, 232), self.lines)
        swapped = changed(changed(self.obs, "蓝币", text="临时"), "金币", text="蓝币")
        self.assert_blocked(changed(swapped, "临时", text="金币"), self.lines)

    def test_never_permit_partial_cached_or_contradictory_line_evidence(self):
        self.assert_blocked(replace(self.obs, complete=False), self.lines)
        self.assert_blocked(replace(self.obs, ocr_reused=True), self.lines)
        self.assert_blocked(self.obs, None)
        self.assert_blocked(self.obs, lambda _f, _roi: [])
        for value, fake in (("75", "76"), ("42,500", "42,400"), ("13", "5"), ("x2", "x9")):
            with self.subTest(value=value):
                self.assert_blocked(changed(self.obs, value, text=fake), self.lines)

    def test_no_second_action_even_when_ocr_did_not_find_it(self):
        for color in (255, (220, 25, 100), (48, 209, 100), (237, 126, 0)):
            with self.subTest(color=color):
                self.assert_blocked(painted(self.obs, 320, 650, 184, 74, color), self.lines)
        self.assert_blocked(painted(self.obs, 1120, 336, 282, 62, 255), self.lines)

    def test_local_artwork_and_button_must_be_uncovered(self):
        points = {w.text: w.point for w in self.obs.evidence.words}
        for word, dx, dy in (("13", 0, -146), ("42,500", 0, -146), ("75", -16, 0),
                             ("交易价格:", 0, 0), ("恭喜!", 0, 0), ("你获得了这些奖励", 0, 0),
                             ("继续", 0, 0), ("继续", -86, 0), ("蓝币", 0, 0)):
            with self.subTest(word=word, dx=dx):
                x, y = points[word]
                self.assert_blocked(painted(self.obs, x+dx, y+dy, 40, 36, 0), self.lines)
        x, y = points["继续"]
        frame = bind_capture(self.obs.frame.copy(), layout=layout_of_frame(self.obs.frame),
                             overlay=(x-12, y-10, x+12, y+10))
        self.assert_blocked(replace(self.obs, frame=frame), self.lines)

    def test_unread_plus_signs_next_to_amounts_and_button(self):
        for word in self.obs.evidence.words:
            if word.text not in {"继续", "75", "13", "42,500"}:
                continue
            with self.subTest(word=word.text):
                x, y = word.point
                x += 81
                marked = painted(self.obs, x, y, 4, 28, (0, 235, 190))
                self.assert_blocked(painted(marked, x, y, 28, 4, (0, 235, 190)), self.lines)

    def test_classic_bundle_checks_card_art_for_payout_and_button_art_for_input(self):
        for h, dx in ((720, 0), (802, -33)):
            f, rows = mixed_cards(h, dx)
            obs = Observation(1, 0., f, rows)
            page = receipt(obs, ROOT, classic_lines)
            self.assertEqual(page.facts, dict(passive_blue=28, passive_coins=88000))
            self.assertNotIn("coins_earned", page.facts)
            for text in ("+", "50", "继续", "下一步", "允许", "充值", "确认"):
                self.assert_blocked(extra(obs, text), classic_lines)
            for x, y in ((640, 70), (644+dx, h//2-25), (1152, h-65)):
                self.assert_blocked(painted(obs, x, y, 200, 102, 0), classic_lines)
            self.assert_blocked(painted(obs, 250, h-65, 184, 74, 255), classic_lines)
            for x, y in ((690, 455), (420, 455), (138, 528)):
                cx, cy = x+dx, y+(h-720)//2
                marked = painted(obs, cx, cy, 4, 28, (0, 235, 190))
                self.assert_blocked(painted(marked, cx, cy, 28, 4, (0, 235, 190)), classic_lines)
        f, rows = mixed_cards(802, -33, glare=True)
        page = receipt(Observation(1, 0., f, rows), ROOT, classic_lines)
        self.assertFalse(page.provisional)
        self.assertEqual(set(page.controls), {"继续"})
        self.assertEqual(page.facts, {})


if __name__ == "__main__":
    unittest.main()
