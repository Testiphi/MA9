"""A covered gallery heading may be replaced only by a verified claim tutorial."""
from pathlib import Path
from unittest import TestCase

import cv2
import numpy as np

from ma9_agent.engine.evidence import Observation, PageCatalog, PageSpec
from ma9_agent.engine.gallery_navigation import can_scroll_gallery
from ma9_agent.engine.loot_pages import daily_gallery
from ma9_agent.viewport import ViewportLayout, bind_capture


ROOT = Path(__file__).resolve().parents[2]
ART = ROOT / "assets/resource/image/daily_events"


def row(text, box, score=.99):
    return dict(text=text, box=list(box), confidence=score)


def paste(frame, name, x, y, size=None):
    art = cv2.imdecode(np.fromfile(ART / (name+".png"), np.uint8), cv2.IMREAD_COLOR)
    if size is not None:
        art = cv2.resize(art, size)
    h, w = art.shape[:2]
    frame[y:y+h, x:x+w] = art


def sample(width, *, cover="heading", ticket=True, banner=True, claim=True, extra=None, heading=False):
    frame = np.full((720, width, 3), (23, 0, 44), np.uint8)
    dx, end = (width-1600)//2, width-1600
    if banner:
        paste(frame, "claim_guide", 532+dx, 369, (614, 73))
    if ticket:
        paste(frame, "tickets", 1378+end, 122)
    if claim:
        frame[644:701, 748+dx:930+dx] = (44, 220, 250)
    overlay = {
        "heading": (1505+end, 167, 1587+end, 249),
        "dismiss": (544+dx, 165, 610+dx, 218),
        "none": None,
    }[cover]
    layout = ViewportLayout.from_frame(frame, safe_inset_left=78)
    bind_capture(frame, layout=layout, overlay=overlay)
    rows = [row("可领取", (803+dx, 392, 71, 31)), row("领取", (818+dx, 660, 41, 24))]
    if heading:
        rows.append(row("精选奖励", (1422+end, 219, 113, 40)))
    if extra is not None:
        rows.append(row(extra, (1050+dx, 284, 128, 28), .12))
    return Observation(1, 0., frame, tuple(rows))


class GalleryGuideTests(TestCase):
    def test_dismiss_only_with_the_overlay_covering_the_heading(self):
        catalog = PageCatalog((PageSpec("daily_gallery", lambda obs: daily_gallery(obs, root=ROOT)),))
        for width in (1600, 1680):
            with self.subTest(width=width):
                seen = catalog.read(sample(width))
                self.assertEqual(seen.page, "daily_gallery")
                self.assertTrue(seen.facts["guide"])
                self.assertEqual(set(seen.read.controls), {"关闭引导"})
                self.assertEqual(seen.read.controls["关闭引导"].label, "关闭")
                self.assertFalse(can_scroll_gallery(seen, None))

    def test_missing_independent_anchors_or_risk_keep_the_guide_blocked(self):
        for missing in ({"cover": "none"}, {"ticket": False}, {"banner": False}, {"claim": False}):
            with self.subTest(missing=missing):
                self.assertIsNone(daily_gallery(sample(1600, **missing), root=ROOT))
        for risk in ("确认", "取消", "购买", "¥9.99", "0元", "连接中断", "蓝币"):
            with self.subTest(risk=risk):
                self.assertIsNone(daily_gallery(sample(1600, extra=risk), root=ROOT))

    def test_an_covered_dismiss_point_has_no_control(self):
        read = daily_gallery(sample(1600, cover="dismiss", heading=True), root=ROOT)
        self.assertTrue(read.facts["guide"])
        self.assertNotIn("关闭引导", read.controls)
