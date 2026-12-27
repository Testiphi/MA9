"""Check the difference between an event ticket and a price. No saved screenshots required."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

import cv2
import numpy as np

from ma9_agent.engine.evidence import Control, Observation, Risk, assess_risk
from ma9_agent.engine.gallery_navigation import can_scroll_gallery
from ma9_agent.engine.gallery_ticket import reviewed_scroll
from ma9_agent.viewport import bind_capture

ROOT = Path(__file__).resolve().parents[2]


def row(text, box, score=.99):
    return dict(text=text, confidence=score, box=list(box))


def view(height, offset=12):
    frame = np.full((height, 1280, 3), (48, 25, 32), dtype=np.uint8)
    art = ROOT / "assets/resource/image/daily_events"
    def load(name):
        return cv2.imdecode(np.fromfile(art / (name + ".png"), np.uint8), cv2.IMREAD_COLOR)

    frame[90:124, 1076:1112] = load("tickets")
    top, w, h, pitch = (536, 137, 31, 205) if height > 730 else (482, 123, 28, 185)
    x, y = offset+w+3, top+h//2-11
    for i in range(4):
        left = offset+pitch*i
        frame[top:top+h, left:left+w] = (54, 12, 249)
        frame[top+6:top+22, left+6:left+w-6:3] = 255
        bx = x+pitch*i
        frame[y:y+22, bx:bx+20] = load("promo_free_ticket")[:, 6:26]
    rows = (row("精选奖励", (1100, 212, 95, 35)), row("D级杯", (55, 180, 135, 40)),
            row("03天08小时", (offset+8, top+1, w-9, h-2)), row("$2", (x+1, y+1, 33, 22), .64))
    return Observation(1, 0., frame, rows)


def seen(obs):
    return NS(obs=obs, key=("daily_gallery", ("browse",)), page="daily_gallery",
              read=NS(controls={"返回": Control("返回", (40, 30))}),
              risk=assess_risk(obs.rows, obs.frame), facts=dict(nav_node="daily.gallery", blue_tokens=30, coins=4000))


def host(*fresh, digit="2"):
    gateway = NS(look=Mock(side_effect=[seen(v) for v in fresh]), purse=Mock())
    return NS(gateway=gateway, clock=Mock(), root=ROOT, read_line=lambda image, roi: [row(digit, roi)])


class GalleryTicketReviewTests(unittest.TestCase):
    def test_only_two_fresh_matches_allow_a_swipe_without_replacing_the_price_risk(self):
        for height in (720, 800):
            for offset in (12, 222, 405):
                obs = view(height, offset)
                before = seen(obs)
                port = host(replace(obs, seq=2, at=1.), replace(obs, seq=3, at=2.))
                result = reviewed_scroll(port, before)
                self.assertIsNotNone(result, (height, offset))
                self.assertEqual(port.gateway.look.call_count, 2)
                self.assertEqual(result.risk.level, Risk.OFFER)
                self.assertEqual(before.risk.level, Risk.OFFER)
                self.assertFalse(can_scroll_gallery(result, port.read_line))

    def test_ambiguous_or_inconsistent_rechecks_do_not_authorize_anything(self):
        obs = view(800)
        frames = [replace(obs, seq=i, at=float(i)) for i in (2, 3)]
        self.assertIsNone(reviewed_scroll(host(*frames, digit="1"), seen(obs)))
        self.assertIsNone(reviewed_scroll(host(obs, obs), seen(obs)))
        for extra in ("继续", "确认", "费用", "再抽", "£5", "12", "购买", "支付", "蓝币", "充值", "￥", "+"):
            bad = replace(obs, rows=obs.rows+(row(extra, (178, 541, 14, 16), .05),))
            self.assertIsNone(reviewed_scroll(host(*frames), seen(bad)), extra)
            self.assertIsNone(reviewed_scroll(host(frames[0], replace(bad, seq=3, at=3.)), seen(obs)), extra)
        for value in ("$2", "$20", "¥2.99", "$x2"):
            bad = replace(obs, rows=obs.rows[:-1]+(dict(obs.rows[-1], text=value, confidence=.99),))
            self.assertIsNone(reviewed_scroll(host(*frames), seen(bad)))

    def test_glyph_must_match_real_ticket_art_and_an_uncovered_timer(self):
        obs = view(800)
        fresh = [replace(obs, seq=i, at=float(i)) for i in (2, 3)]
        changed = obs.frame.copy()
        changed[540:562, 152:172] = (63, 56, 23)
        cv2.putText(changed, "$", (153, 558), cv2.FONT_HERSHEY_SIMPLEX, .6, (255, 255, 255), 1)
        blocked = bind_capture(obs.frame.copy(), overlay=(140, 529, 165, 560))
        for altered in (replace(obs, frame=changed), replace(obs, frame=blocked),
                        replace(obs, complete=False), replace(obs, ocr_reused=True), replace(obs, rows=obs.rows[1:])):
            self.assertIsNone(reviewed_scroll(host(*fresh), seen(altered)))

    def test_reused_stale_or_obstructed_swipe_lane_rejects_the_review(self):
        obs = view(800)
        middle = replace(obs, seq=2, at=1.)
        end = replace(obs, seq=3, at=2.)
        button = end.frame.copy()
        button[630:700, 234:499] = (19, 240, 182)
        white_button = end.frame.copy()
        white_button[626:698, 378:598] = 255
        overlay = bind_capture(end.frame.copy(), overlay=(242, 630, 338, 690))
        for changed in (replace(end, at=80.), replace(end, at=.5), replace(end, reused_from=2),
                        replace(end, frame=button), replace(end, frame=overlay),
                        replace(end, frame=white_button),
                        replace(end, rows=end.rows+(row("→", (275, 650, 30, 20)),)),
                        replace(end, rows=end.rows+(row("套餐", (700, 650, 30, 20)),)),
                        replace(end, rows=end.rows+(row("进入", (272, 650, 30, 20)),)),
                        replace(end, rows=end.rows+(row("+", (272, 650, 30, 20)),))):
            self.assertIsNone(reviewed_scroll(host(middle, changed), seen(obs)))
