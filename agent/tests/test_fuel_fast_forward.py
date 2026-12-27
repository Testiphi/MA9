"""Fuel-dialog role isolation, based only on small bundled assets and synthetic plates."""
from pathlib import Path
import unittest

import cv2
import numpy as np

from ma9_agent.fuel_fast_forward import read_fuel_fast_forward
from ma9_agent.viewport import bind_capture, capture_canvas, layout_of_frame, snapshot_canvas
from test_event_ticket_panel import panel as ticket_panel, three_columns, row, rewritten

IMAGES = Path(__file__).resolve().parents[2] / "assets/resource/image"


def _paste(frame, name, x, y, scale):
    art = cv2.imdecode(np.fromfile(IMAGES / "daily_events" / (name+".png"), np.uint8), 1)
    art = cv2.resize(art, None, fx=scale, fy=scale)
    h, w = art.shape[:2]
    frame[y-h//2:y-h//2+h, x-w//2:x-w//2+w] = art


def fuel_panel(kind="free", remaining=None, width=1280, height=802, inset=0):
    f, _ = capture_canvas(np.full((height, width, 3), (24, 11, 7), np.uint8), safe_inset_left=inset)
    x, y = (width+inset)//2, height//2
    f[y-205:y+205, x-435:x+435] = (100, 54, 25)
    f[y-205:y-143, x-435:x+435] = (45, 31, 16)
    f[y-205:y-203, x-435:x+379] = 226
    f[y-205:y-143, x+375:x+435] = (65, 0, 245)
    _paste(f, "refill_close", x+400, y-174, .76)
    rows = [row("快进!", x-12, y-173, 82, 40), row("X", x+400, y-174, 37, 35, .7)]
    for text, cx, cy, w, h in (
        ("快进!", x-12, y-173, 70, 26), ("你的车正在补充燃油。", x-4, y-107, 183, 18),
        ("如果要立刻使用车辆，可以跳过等待时间！", x-4, y-75, 360, 18),
        ("购买1燃油", x+193, y+74, 80, 16),
    ):
        f[cy-h//2:cy+h//2, cx-w//2:cx+w//2:5] = 235
        if text != "快进!":
            rows.append(row(text, cx, cy, w+6, h+7))
    f[y-23:y+10, x-119:x+108:5] = (60, 0, 241)
    rows.append(row("03小时19分", x-14, y-6, 230, 41))
    f[y+94:y+168, x-327:x+19] = (18, 246, 191)
    _paste(f, "refill_blue", x-155, y+132, .73)
    f[y+121:y+142, x-221:x-181:6] = (45, 26, 11)
    f[y+121:y+142, x-133:x-92:6] = (45, 26, 11)
    rows.append(row("跳过145", x-154, y+131, 146, 35))
    rx, ry = x+193, y+131
    f[ry-37:ry+37, rx-147:rx+147] = 255
    if kind == "ad_disabled":
        f[ry-37:ry+37, rx-147:rx+147] = (52, 33, 15)
        f[ry-10:ry+10, rx-50:rx+50:4] = 168
    if kind == "ad":
        cv2.circle(f, (rx-51, ry), 12, (50, 25, 13), -1)
        cv2.fillConvexPoly(f, np.array([[rx-55, ry-5], [rx-55, ry+5], [rx-47, ry]]), (255, 255, 255))
        f[ry-10:ry+10, rx-27:rx+59:4] = (50, 25, 13)
    if kind == "free":
        f[ry-10:ry+10, rx-21:rx+22:4] = (50, 25, 13)
    label = "免费" if kind == "free" else "观看广告"
    rows.append(row(label, rx, ry, 55 if kind == "free" else 132, 34))
    if remaining is not None:
        f[y+177:y+192, x+205:x+320:6] = 238
        rows.append(row(f"剩余:{remaining}/50", x+262, y+185, 120, 20))

    def read_line(roi):
        l, t, w, h = roi
        return [dict(text=r["text"], confidence=.998, box=roi) for r in rows if
                abs(r["box"][0]+r["box"][2]/2-l-w/2) < 2 and abs(r["box"][1]+r["box"][3]/2-t-h/2) < 2]
    return f, rows, read_line


class FuelFastForwardTests(unittest.TestCase):
    def blocked(self, f, rows, reader):
        p = read_fuel_fast_forward(f, rows, reader)
        self.assertTrue(p is None or p.right_point is None, p)

    def test_white_ad_and_disabled_always_offer_only_the_cross(self):
        for kind in ("ad", "ad_disabled"):
            f, rows, read = fuel_panel(kind)
            p = read_fuel_fast_forward(f, rows, read, images=IMAGES)
            self.assertIsNotNone(p)
            self.assertEqual((p.close_point, p.right, p.right_point), ((1040, 227), kind, None))
            self.assertFalse(hasattr(p, "left_point"))

    def test_free_quota_and_geometry(self):
        for w, h, gap in ((1280, 720, 0), (1280, 800, 0), (1600, 720, 78)):
            for remaining in (None, 0, 1, 40):
                with self.subTest(size=(w, h), count=remaining):
                    f, rows, read = fuel_panel("free", remaining, w, h, gap)
                    p = read_fuel_fast_forward(f, rows, read)
                    self.assertIsNotNone(p)
                    self.assertEqual(p.remaining, remaining)
                    self.assertEqual(p.right, "exhausted" if remaining == 0 else "free")
                    self.assertEqual(p.right_point, None if remaining == 0 else ((w+gap)//2+193, h//2+131))
                    self.assertEqual(p.close_point, ((w+gap)//2+400, h//2-174))

    def test_never_confuse_ticket_options_with_fuel(self):
        for builder in (ticket_panel, three_columns):
            f, rows, read = builder()
            self.assertIsNone(read_fuel_fast_forward(f, rows, read))
        f, rows, read = fuel_panel()
        self.assertIsNone(read_fuel_fast_forward(f, rewritten(rows, "购买1燃油", text="购买1票券"), read))

    def test_price_steering_or_an_extra_modal_veto_every_target(self):
        f, rows, read = fuel_panel()
        for text in ("¥1", "价格", "购买", "确认", "充值", "蓝币", "通行证", "广告", "解锁", "+", "免费", "1"):
            self.assertIsNone(read_fuel_fast_forward(f, [*rows, row(text, 913, 533, score=.03)], read), text)
        for text in ("免费1", "免费购买", "跳过", "0", "观看广告", "领取"):
            self.blocked(f, rewritten(rows, "免费", text=text), read)
        self.blocked(f, rewritten(rows, "免费", box=[460, 511, 54, 35]), read)

    def test_no_spliced_play_icon_hidden_price_or_missing_quota(self):
        f, rows, read = fuel_panel()
        ad, _, _ = fuel_panel("ad")
        f[515:550, 764:800] = ad[515:550, 764:800]
        self.blocked(f, rows, read)
        f, rows, read = fuel_panel()
        _paste(f, "refill_blue", 906, 532, .73)
        self.blocked(f, rows, read)
        zero, rows, read = fuel_panel("free", 0)
        self.blocked(zero, rows[:-1], read)

    def test_requires_local_reads_and_matching_text(self):
        f, rows, reader = fuel_panel("free", 1)
        self.blocked(f, rows, None)
        self.blocked(f, rows, lambda roi: [])
        self.blocked(f, rows, lambda roi: [dict(r, confidence=.81) for r in reader(roi)])
        self.blocked(f, rows, lambda roi: [dict(r, text="观看广告") for r in reader(roi)])
        self.blocked(f, rows, lambda roi: [dict(r, box=(0, 0, 42, 18)) for r in reader(roi)])
        self.blocked(f, rewritten(rows, "免费", confidence=.73), reader)
        self.blocked(f, rewritten(rows, "剩余:1/50", text="剩余:3/50"), reader)

    def test_occluded_or_duplicate_controls_reject(self):
        f, rows, read = fuel_panel()
        for x, y, w, h in ((1004, 196, 70, 66), (568, 198, 120, 60), (409, 263, 450, 88),
                           (474, 510, 46, 40), (686, 495, 294, 74), (766, 456, 130, 36)):
            changed = snapshot_canvas(f)
            changed[y:y+h, x:x+w] = 0
            self.assertIsNone(read_fuel_fast_forward(changed, rows, read), (x, y))
        other = snapshot_canvas(f)
        _paste(other, "refill_close", 925, 390, .76)
        self.assertIsNone(read_fuel_fast_forward(other, rows, read))
        covered = bind_capture(f.copy(), layout=layout_of_frame(f), overlay=(762, 520, 877, 553))
        self.assertIsNone(read_fuel_fast_forward(covered, rows, read))


if __name__ == "__main__":
    unittest.main()
