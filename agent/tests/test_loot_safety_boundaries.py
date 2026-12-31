"""Exercise free-receipt and zero-ticket gates through the registered Daily Loot page pack."""
from types import SimpleNamespace as NS
import unittest

import cv2
import numpy as np

from engine_kit import Rig
from ma9_agent.engine.chart import Press
from ma9_agent.engine.evidence import Car, Observation
from ma9_agent.engine.gateway import Effect, Gateway, Observer
from ma9_agent.engine.loot_flow import at_loot_detail
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from test_engine_pages import J50, ROOT, mixed_cards, shot


def catalog():
    return DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)


class MixedReceiptGateTests(unittest.TestCase):
    """Only clean standalone continuations can be pressed. Payout needs independent evidence."""

    def taps(self, frame, rows):
        rig = Rig([])
        self.addCleanup(rig.close)
        sent = []
        observer = Observer(lambda: rig.clock.sleep(.12) or frame, lambda _: rows, catalog(), rig.clock, lambda: False)
        gate = Gateway(observer, lambda *point: sent.append(point) or True, rig.ledger)
        for _ in range(3):
            gate.look()
            if gate.press("继续", Effect.CONTINUE).dispatched:
                break
        return sent

    def test_preserves_one_proven_earned_card_row_at_different_offsets_and_amounts(self):
        for offset in (-33, 0, 75):
            with self.subTest(offset=offset):
                image, rows = mixed_cards(720, offset, coins="36,000", tokens="17")
                self.assertEqual(self.taps(image, rows), [(1154, 658)])

    def test_no_footer_extras_even_when_the_trade_card_is_fully_legible(self):
        image, rows = mixed_cards(720, 0)
        for label in ("+", "50", "继续", "下一步", "购买", "¥6", "确认", "交易价格："):
            with self.subTest(label=label):
                extra = dict(text=label, box=[210, 650, 40, 20], confidence=.96)
                # A distant glyph is outside the only permitted continuation control.
                expected = [(1154, 658)] if label in ("+", "下一步") else []
                self.assertEqual(self.taps(image, (*rows, extra)), expected)
                overlap = dict(extra, box=[1130, 650, 40, 20])
                self.assertFalse(self.taps(image, (*rows, overlap)))

    def test_lost_art_prevents_payout_but_only_lost_button_art_prevents_continuation(self):
        base, rows = mixed_cards(720, 0)
        for area in ((566, 280, 152, 106), (295, 280, 145, 106), (1020, 610, 248, 104), (466, 0, 350, 135)):
            with self.subTest(area=area):
                x, y, w, h = area
                image = base.copy()
                image[y:y+h, x:x+w] = 0
                seen = catalog().read(Observation(1, .1, image, tuple(rows)))
                self.assertFalse(seen.facts)
                self.assertEqual(self.taps(image, rows), [] if x == 1020 else [(1154, 658)])

    def test_second_unread_button_stops_even_with_valid_card_proofs(self):
        for offset in (-33, 0):
            for color in (255, (237, 126, 0), (48, 209, 100)):
                with self.subTest(offset=offset, color=color):
                    image, rows = mixed_cards(720, offset)
                    image[625:694, 65:300] = color
                    self.assertEqual(self.taps(image, rows), [])

    def test_missing_card_labels_do_not_credit_amounts_or_block_the_clean_footer(self):
        image, rows = mixed_cards(720, 0)
        for missing in (("蓝币",), ("交易价格：",), ("交易价格：", "蓝币")):
            with self.subTest(missing=missing):
                partial = tuple(r for r in rows if r["text"] not in missing)
                self.assertFalse(catalog().read(Observation(1, .1, image, partial)).facts)
                self.assertEqual(self.taps(image, partial), [(1154, 658)])
                price = dict(text="¥6", box=[1092, 644, 40, 20], confidence=.2)
                self.assertFalse(self.taps(image, (*partial, price)))


class LootStartGateTests(unittest.TestCase):
    @staticmethod
    def launch(image, rows):
        seen = catalog().read(Observation(1, 0., image, rows))
        if seen.page != "detail" or "发车" not in seen.read.controls:
            return None
        picked = NS(car=Car.of(seen.facts), facts={})
        run = NS(purse=NS(monitor=lambda facts: (facts["blue_tokens"], facts["coins"])),
                 memo=NS(selection=picked, preview=False, port=NS(), before_launch=None, boundary=None))
        return at_loot_detail(run, seen)

    def test_ticket_digit_lost_to_blur_and_ocr_can_never_become_a_zero_price(self):
        base, rows = shot(J50)
        # The OCR engine only returned the label. The ticket and amount are still visible in the pixels.
        rows = tuple(dict(r, box=[1049, 630, 56, 34]) if r["text"].strip() == "开始" else r for r in rows)
        for name in ("start_one", "start_two"):
            path = ROOT / "assets/resource/image/daily_events" / (name + ".png")
            paid = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
            for variant, tile in (("sharp", paid), ("blur", cv2.GaussianBlur(paid, (5, 5), 1.2))):
                with self.subTest(name=name, variant=variant):
                    image = base.copy()
                    image[622:622+tile.shape[0], 1047:1047+tile.shape[1]] = tile
                    self.assertNotIsInstance(self.launch(image, rows), Press)

    def test_verified_zero_still_allows_a_free_start(self):
        base, rows = shot(J50)
        image = base.copy()
        path = ROOT / "assets/resource/image/daily_loot/start_zero.png"
        zero = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        h, w = zero.shape[:2]
        y, x = 649 - h // 2, 1140 - w // 2
        image[y:y+h, x:x+w] = zero
        rows = tuple(dict(r, text="开始0") if r["text"].strip() == "开始" else r for r in rows)
        decision = self.launch(image, rows)
        self.assertIsInstance(decision, Press)
        self.assertEqual((decision.effect, decision.facts["price"]), (Effect.START_RACE, 0))
