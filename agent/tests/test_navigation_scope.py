"""One verified target, a distinct risk policy for launch, and single-capture OCR fallback."""
from dataclasses import replace
import os
from pathlib import Path
from unittest import TestCase, skipUnless

import cv2
import numpy as np

from engine_kit import VirtualClock
from ma9_agent.engine.evidence import Control, Observation, PageCatalog, PageRead, PageSpec, Risk
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.observer import Observer
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, build_roi_atlas
from ma9_agent.viewport import bind_capture, capture_canvas
from test_loot_degraded_chain import stress, word


ROOT = Path(__file__).resolve().parents[2]


def review(seen, effect=Effect.CONTINUE, name="继续"):
    gate = Gateway(None, None, None)
    gate.tracker.push(seen)
    return gate.review(name, effect).verdict


class NavigationScopeTests(TestCase):
    def setUp(self):
        self.catalog = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)
        self.frame = np.full((720, 1600, 3), (45, 23, 9), np.uint8)
        self.frame[598:688, 1329:1556] = 250
        self.rows = [word("获得了这些奖励", 720, 81, 215, 35), word("继续", 1404, 622, 76, 44)]
        for x in (354, 818):
            self.frame[546:576, x-54:x+54] = (78, 21, 235)
            self.frame[580:603, x-26:x-3] = (99, 15, 235)
            self.rows.extend([word("特殊卡牌", x-53, 175, 106), word("图纸", x+67, 207),
                              word("2", x+75, 231, 22), word("交易价格：", x-45, 547, 90),
                              word("20", x-7, 577, 43)])

    def read(self, *rows, image=None):
        return self.catalog.read(Observation(1, .2, self.frame if image is None else image, (*self.rows, *rows)))

    def test_one_converted_blueprint_with_credits_needs_no_currency_bundle_to_continue(self):
        from test_engine_mixed_receipt import wide_cards
        from test_engine_pages import mixed_cards
        from ma9_agent.screen_evidence import compact

        wide, _ = wide_cards(money=("20", "5,000", "13"))
        tablet, tablet_rows = mixed_cards(802, -33, coins="5,000", glare=True)
        for frame, original in ((wide.frame, wide.rows), (tablet, tablet_rows)):
            with self.subTest(size=frame.shape):
                rows = []
                for row in original:
                    value = compact(row["text"])
                    if value in ("蓝币", "28", "13"):
                        continue
                    rows.append(dict(row, text={"你获得了这些奖励": "获得了这些奖励", "20": "£20",
                                                "£48": "£20"}.get(value, row["text"])))
                x, y, w, h = next(r["box"] for r in rows if r["text"] == "继续")
                frame[y:y+13, 200:219] = 235  # unrelated reflection at the bottom
                frame[y+h:y+h+12, 267:291] = (95, 28, 210)
                def inspect(*extra):
                    return self.catalog.read(Observation(1, .2, frame, (*rows, *extra)))
                seen = inspect()
                self.assertEqual(seen.page, "receipt", seen.note)
                self.assertEqual(set(seen.read.controls), {"继续"})
                self.assertEqual(seen.facts, {})
                self.assertEqual(review(seen), Verdict.SENT)
                for price in ("£20", "20", "购买", "蓝币"):
                    self.assertNotEqual(review(inspect(word(price, x-40, y, 40))), Verdict.SENT)
                for mark in ("确认购买", "充值", "¥6", "￥20", "$3", "€9"):
                    self.assertNotEqual(review(inspect(word(mark, 667, 345, 80))), Verdict.SENT)

    def test_unexplained_reward_text_cannot_block_a_clean_button_or_permit_a_start(self):
        f = self.frame.copy()
        f[580:605] = (45, 23, 9)
        seen = self.read(word("购买通行证可得更多奖励", 166, 341, 240), image=f)
        self.assertEqual(seen.page, "receipt")
        self.assertGreater(seen.risk.level, Risk.GLYPH)
        self.assertIs(review(seen), Verdict.SENT)
        self.assertIsNot(review(seen, Effect.START_RACE), Verdict.SENT)
        self.assertEqual(seen.read.controls["继续"].point, (1442, 644))
        self.assertFalse(seen.facts)
        for caption in ("蓝币", "购买通行证", "活动期间可获得蓝币"):
            self.assertIs(review(self.read(word(caption, 112, 206, 142), image=f)), Verdict.SENT, caption)

    def test_nearby_price_token_or_system_prompt_still_veto_the_control(self):
        self.assertIs(review(self.read()), Verdict.SENT)
        for cue in ("0", "20", "¥", "充值", "蓝币", "购买通行证", "点券", "广告"):
            self.assertIsNot(review(self.read(word(cue, 1494, 628, 45))), Verdict.SENT, cue)
        for cue in ("确认购买", "确定", "取消", "¥30", "付费", "观看广告"):
            self.assertIsNot(review(self.read(word(cue, 677, 370))), Verdict.SENT, cue)
        for color in ((233, 118, 0), (137, 76, 3)):
            blue = self.frame.copy()
            blue[630:658, 1510:1538] = color
            self.assertIsNot(review(self.read(image=blue)), Verdict.SENT)
        two = self.frame.copy()
        two[488:564, 420:721] = 240
        two[488:564, 879:1180] = (26, 227, 183)
        self.assertIsNot(review(self.read(image=two)), Verdict.SENT)
        covered = bind_capture(self.frame.copy(), overlay=(1330, 630, 1360, 665))
        self.assertIsNot(review(self.read(image=covered)), Verdict.SENT)

    def test_batch_masks_the_capture_time_overlay_without_mutating_source(self):
        original = self.frame.copy()
        frame = bind_capture(self.frame, overlay=(748, 53, 804, 102))
        atlas, slots = build_roi_atlas(frame, [(702, 41, 942, 144), (704, 72, 911, 140)])
        for (l, t, _, _), (x, y) in slots:
            self.assertFalse(atlas[y+80-t:y+90-t, x+750-l:x+780-l].any())
        np.testing.assert_array_equal(frame, original)

    def test_partial_wallet_gets_exactly_one_full_read_of_the_same_capture(self):
        def page(obs):
            return PageRead((), {"ready": True, "coins": 1200, "blue_tokens": 5 if obs.rows else None},
                            {"选车": Control("比赛", (1060, 665))})
        clock = VirtualClock()
        observer = Observer(lambda: self.frame, lambda _: [word("比赛", 1020, 650)],
                            PageCatalog((PageSpec("loot_hub", page),)), clock, lambda: False,
                            batch_roi=lambda f, rects: [], roi_provider=DEFAULT_ROI_PROVIDER)
        observer.hint_page("loot_hub")
        seen = observer.look()
        self.assertEqual((observer.seq, observer.roi_ocr_calls, observer.full_ocr_calls), (1, 1, 1))
        self.assertEqual(seen.facts["blue_tokens"], 5)


@skipUnless(os.environ.get("MA9_TRADE_SAMPLE"), "private overflow-receipt capture not configured")
class RecordedTradeReceiptTests(TestCase):
    def test_fresh_ocr_including_dim_cast_and_partial_heading(self):
        from tools.replay_android_ocr import AndroidReplayOcr

        reader = AndroidReplayOcr(ROOT/"android/app/src/main/assets/ma9_bundle/ocr")
        catalog = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)
        original = cv2.imdecode(np.fromfile(os.environ["MA9_TRADE_SAMPLE"], np.uint8), cv2.IMREAD_COLOR)
        original = cv2.resize(original, (1600, 720))
        for src in (original, stress(original)[:, 88:].copy()):
            frame, layout = capture_canvas(src, safe_inset_left=59)
            overlay = (380, 68, 713, 139)
            bind_capture(frame, layout=layout, overlay=overlay)
            rows = tuple(reader(frame, exclude=overlay))
            obs = Observation(1, .2, frame, rows)
            seen = catalog.read(obs)
            self.assertEqual(seen.page, "receipt")
            self.assertIs(review(seen), Verdict.SENT)
            self.assertEqual(set(seen.read.controls), {"继续"})
            self.assertNotIn("passive_blue", seen.facts)
            for cue in ("¥10", "蓝币", "购买", "确认", "广告"):
                disputed = catalog.read(replace(obs, rows=(*rows, word(cue, 1499, 637, 41))))
                self.assertIsNot(review(disputed), Verdict.SENT)
