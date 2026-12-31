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
    def test_spend_poster_blocks_both_swipe_and_timed_body(self):
        from engine_kit import VirtualClock
        from ma9_agent.engine.evidence import PageRead, PageSpec, PageCatalog
        from ma9_agent.engine.gallery_preview import preview_loot_from_trial
        from ma9_agent.engine.gateway import Gateway
        from ma9_agent.engine.observer import Observer

        base = view(720, 205)
        base.frame[537:614, 231:342] = (170, 68, 32)
        first = row("试驾免费试驾指定豪车，并收集蓝币，为其即将上架的限", (88, 273, 707, 36))
        last = row("时卡包做好购买准备。", (87, 306, 270, 35))
        rows = (base.rows[0], row("试驾赛事", (366, 216, 176, 43)), first, last,
                base.rows[2], row("03天08小时", (398, 483, 114, 26)),
                row("TECHNIC", (444, 562, 84, 18)), row("进入", (666, 643, 58, 31)))
        def attempt(more=(), *, change=False, split=False):
            port = host()
            port.read_line = lambda f, roi: [r for r in (first, last) if tuple(r["box"]) == roi]
            port.clock, port.stopping = VirtualClock(), lambda: False
            port.tap = Mock(return_value=True)
            port.journal = Mock()
            port.catalog = PageCatalog((PageSpec("daily_gallery", lambda _: PageRead(
                ("browse",), dict(nav_node="daily.gallery", blue_tokens=30, coins=4000))),))
            final = list(rows)
            if split:
                final[1] = row("：试驾赛事", (348, 216, 194, 43))
            port.read = Mock(side_effect=(rows, rows, (*final, *more)))
            changed = base.frame.copy()
            if change:
                changed[537:614, 231:342] = (10, 43, 226)
            port.capture = Mock(side_effect=(base.frame, base.frame, changed))
            port.gateway = Gateway(Observer(port.capture, port.read, port.catalog, port.clock, port.stopping),
                                   port.tap, None)
            initial = port.gateway.look()
            self.assertEqual(initial.risk.level, Risk.OFFER)
            self.assertEqual(initial.note, "poster_spend_veto")
            self.assertFalse(can_scroll_gallery(initial, port.read_line))  # Lane blocked. Review a different body.
            outcome = preview_loot_from_trial(port, initial, [])
            if not outcome:
                port.tap.assert_not_called()
            else:
                port.tap.assert_called_once_with(286, 575)
            return outcome
        self.assertFalse(attempt())
        self.assertFalse(attempt(split=True))
        self.assertFalse(attempt(change=True))
        for word in ("确认", "取消", "立即购买", "充值", "广告", "¥1", "关闭", "继续"):
            self.assertFalse(attempt((row(word, (240, 550, 94, 31), .05),)), word)

    def test_trial_description_review_is_independent_of_swipe_permission(self):
        for h in (720, 800):
            base = view(h)
            dy = (h - 720) // 2
            first = row("试驾免费试驾指定豪车，并收集蓝币，为其即将上架的限", (88, 273+dy, 707, 36))
            last = row("时卡包做好购买准备。", (87, 306+dy, 270, 35))
            title = row("试驾赛事", (366, 216+dy, 176, 43))
            obs = replace(base, rows=(base.rows[0], title, first, last))
            a, b = replace(obs, seq=2, at=1.), replace(obs, seq=3, at=2.)
            def line(frame, roi):
                return [r for r in (first, last) if tuple(r["box"]) == roi]
            def check(new, *, reader=line):
                port = host(a, new)
                port.read_line = reader
                result = reviewed_scroll(port, seen(obs))
                self.assertEqual(port.gateway.look.call_count, 2 if reader == line else 1)
                return result
            result = check(b)
            self.assertIsNotNone(result)
            self.assertEqual(result.risk.level, Risk.OFFER)
            self.assertTrue(can_scroll_gallery(result, line))
            self.assertIsNone(check(b, reader=lambda f, box: [row("购买准备", box)]))
            self.assertIsNone(check(replace(b, at=99.)))
            self.assertIsNone(check(replace(b, ocr_reused=True)))
            self.assertIsNone(check(replace(b, rows=b.rows[1:])))
            self.assertIsNone(check(replace(b, rows=b.rows[:-1]+(dict(last, text="时卡包立即购买。"),))))
            self.assertIsNone(check(replace(b, frame=bind_capture(b.frame.copy(), overlay=(110, 290+dy, 230, 310+dy)))))
            for extra in ("确认", "立即购买", "蓝币", "购买", "￥6", "充值", "广告", "取消", "付费"):
                changed = replace(b, rows=b.rows+(row(extra, (482, 311+dy, 140, 32)),))
                self.assertIsNone(check(changed), extra)

    def test_ticket_review_keeps_price_risk_intact_for_a_scrollable_gallery(self):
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
                self.assertTrue(can_scroll_gallery(result, port.read_line))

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
