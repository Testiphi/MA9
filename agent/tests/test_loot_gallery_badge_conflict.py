"""A crop of one zero cannot overrule another amount on the gallery badge."""
import unittest

import numpy as np

from ma9_agent.engine.loot_pages import _resolve_loot_tile
from ma9_agent.viewport import capture_canvas
from test_ultrawide_cutout_loot import IMG_ROOT, _obs, _row, _stamp_template


def _card(wide):
    width, scale = (1600, 1.25) if wide else (1280, 1.)
    frame, _ = capture_canvas(np.full((720, width, 3), 24, np.uint8),
                              safe_inset_left=78 if wide else 0)
    x, y = width // 2, 560 if wide else 570
    if wide:
        frame[442:472, x - 101:x + 52] = (50, 40, 225)
    else:
        frame[482:509, x - 81:x + 41] = (50, 40, 225)
    _stamp_template(frame, "daily_events/promo_loot_card.png", x, y, scale=scale)
    badge = _stamp_template(frame, "daily_events/promo_free_ticket.png",
                            x + round(62 * scale), y - round(70 * scale), scale=scale)
    return frame, badge, (x, y)


def _zero_line(_frame, roi, *, model):
    return [_row(*roi, "0")]


class GalleryBadgeConflictTests(unittest.TestCase):
    def test_local_zero_must_not_replace_a_nonzero_or_extra_number(self):
        for wide in (False, True):
            frame, badge, _ = _card(wide)
            for label in ("今1", "２", "10", "40", "00", "两"):
                with self.subTest(wide=wide, label=label):
                    obs = _obs(frame, [_row(*badge, label)])
                    point, diag = _resolve_loot_tile(obs, IMG_ROOT, [], _zero_line)
                    self.assertTrue(diag["card_hit"] and diag["zero_badge"])
                    self.assertIsNone(point)
                    self.assertFalse(diag.get("zero_review"))

    def test_zero_and_border_bleed_still_resolve_to_the_same_card(self):
        for wide in (False, True):
            frame, badge, center = _card(wide)
            for label in ("今0", "今0PORT"):
                with self.subTest(wide=wide, label=label):
                    obs = _obs(frame, [_row(*badge, label)])
                    point, diag = _resolve_loot_tile(obs, IMG_ROOT, [], _zero_line)
                    self.assertEqual(point, center)
                    self.assertEqual(bool(diag.get("zero_review")), label.endswith("PORT"))
