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

    def test_bright_banner_text_is_local_but_purchase_and_credential_dialogs_are_not(self):
        from ma9_agent.engine.menu_evidence import button_risk, navigation_modal
        bright = self.frame.copy()
        bright[:58] = 240
        for label in ("广告", "兑换", "登录", "重试", "观看广告可领取额外奖励"):
            far = word(label, 280, 322, 200)
            near = word(label, 1380, 625, 110)
            obs = Observation(4, 1., bright, (far,))
            self.assertFalse(navigation_modal(obs), label)
            self.assertFalse(button_risk(obs, (1442, 644)), label)
            self.assertTrue(button_risk(replace(obs, rows=(near,)), (1442, 644)), label)
            self.assertTrue(navigation_modal(replace(obs, frame=self.frame)), label)
        for label in ("确认购买", "购买商品包", "支付", "异地登录", "重新登录", "是否充值"):
            self.assertTrue(navigation_modal(Observation(4, 1., bright, (word(label, 666, 333),))), label)

    def test_flat_shop_grid_retains_paid_neighbors_and_checks_only_the_free_face(self):
        from ma9_agent.engine.menu_evidence import button_risk, navigation_modal
        frame = self.frame.copy()
        frame[:60] = 236
        frame[421:487, 586:829] = (15, 180, 220)
        tabs = tuple(word(t, 45, 125+70*i, 125) for i, t in enumerate(("卡牌包", "传奇商店", "货币")))
        rows = (*tabs, word("免费", 674, 438, 64), word("购买商品包¥68", 1120, 438, 188))
        grid = Observation(5, .3, frame, rows)
        self.assertFalse(navigation_modal(grid))
        self.assertFalse(button_risk(grid, (706, 453)))
        self.assertTrue(button_risk(grid, (1214, 453)))
        for label in ("购买商品包", "确认付款", "此包内可能包含的物品"):
            self.assertTrue(navigation_modal(replace(grid, rows=(*rows, word(label, 673, 143, 160)))), label)
        for label in ("6", "¥", "蓝币", "立即购买", "支付"):
            self.assertTrue(button_risk(replace(grid, rows=(*rows, word(label, 733, 440))), (706, 453)))

    def test_bright_gallery_swipe_ignores_background_offers_but_not_an_overlay_on_the_lane(self):
        from ma9_agent.engine.gallery_navigation import can_scroll_gallery
        from ma9_agent.engine.evidence import PageRead, Sighting, assess_risk
        for label in ("礼包", "商城", "解锁", "代币", "购买", "广告", "兑换", "登录", "重试"):
            frame = self.frame.copy()
            frame[:60] = 237
            obs = Observation(1, .1, frame, (word(label, 470, 262),))
            seen = Sighting(obs, "daily_gallery", PageRead(facts={"nav_node": "daily.gallery"}),
                            risk=assess_risk(obs.rows, frame))
            self.assertTrue(can_scroll_gallery(seen, None), label)
            covered = bind_capture(frame.copy(), overlay=(650, 556, 820, 612))
            self.assertFalse(can_scroll_gallery(replace(seen, obs=replace(obs, frame=covered)), None))
            frame[477:555, 341:665] = 246
            frame[477:555, 886:1210] = (20, 239, 188)
            self.assertFalse(can_scroll_gallery(seen, None))

    def test_garage_and_trial_scope_offers_to_the_target_and_refuse_modals(self):
        from unittest.mock import Mock
        from ma9_agent.engine.car_picker import GarageScrollDriver
        from ma9_agent.engine.evidence import Sighting, assess_risk
        from ma9_agent.engine.recovery import FaultError
        from ma9_agent.engine.trial_selection import _open_trial_garage
        from ma9_agent.mp_event_pool import Event
        frame = np.full((720, 1280, 3), 27, np.uint8)
        frame[:58] = 223
        frame[615:688, 980:1240] = (15, 235, 157)
        def see(page, extra=(), image=frame):
            rows = (word("礼包", 164, 335), *extra)
            raw = assess_risk(rows, image)
            return Sighting(Observation(1, .2, image, rows), page,
                            PageRead(facts={"series": Event.TRIAL.value}), risk=raw, raw=raw)
        lobby, garage = see("series"), see("garage")
        self.assertGreater(garage.risk.level, Risk.GLYPH)
        host = Mock()
        host.gateway.look.side_effect = [lobby, garage]
        self.assertIsNone(_open_trial_garage(host))
        host.tap.assert_called_once_with(1110, 650)
        driver = GarageScrollDriver(host.gateway, host.clock, self.fail)
        driver._validate_sighting(garage)
        for label in ("6", "购买", "￥", "蓝币", "广告"):
            host = Mock()
            host.gateway.look.return_value = see("series", (word(label, 1098, 640),))
            self.assertEqual(_open_trial_garage(host).reason, "trial_lobby_spend_risk")
            host.tap.assert_not_called()
        modal = frame.copy()
        modal[476:535, 199:479] = 249
        modal[476:535, 782:1062] = (14, 233, 173)
        with self.assertRaises(FaultError):
            driver._validate_sighting(see("garage", image=modal))

    def test_a_distant_garage_score_cannot_form_a_price_with_another_card(self):
        from ma9_agent.engine.menu_evidence import button_risk, navigation_modal
        original = np.full((720, 1280, 3), 45, np.uint8)
        original[:55] = 220
        score = word("1,662", 593, 471, 76, 35)
        unit = dict(word("元", 1058, 475, 13, 20), confidence=.25)
        right = word("1,738", 1065, 471, 81, 35)
        obs = Observation(1, .2, original, (score, unit, right))
        self.assertFalse(navigation_modal(obs))
        self.assertFalse(button_risk(obs, (331, 550)))
        self.assertTrue(button_risk(obs, (1059, 490)))
        for price in (dict(unit, box=[671, 475, 13, 20]), dict(unit, box=[]), dict(unit, text="2元")):
            self.assertTrue(navigation_modal(replace(obs, rows=(score, price))))

    def test_ticket_regen_hud_bare_refill_label_allowed_only_on_bright_top_right_hud(self):
        from ma9_agent.engine.menu_evidence import navigation_modal
        from ma9_agent.viewport import ViewportLayout, bind_capture

        def bright_frame(h: int, w: int, *, inset_l: int = 0, inset_r: int = 0, pillar: int = 0):
            frame = np.full((h, w, 3), 38, np.uint8)
            frame[:58, pillar:w - pillar] = 232
            if pillar:
                frame[:, :pillar] = 0
                frame[:, w - pillar:] = 0
            layout = ViewportLayout(w, h, w, h, pillar, w - pillar, inset_l, inset_r)
            return bind_capture(frame, layout=layout)

        # 1) 16:10 Y700 tablet (1280x802) reproducing live s0055.png (<60s colon drop on '补充')
        y700 = bright_frame(802, 1280)
        s0055_rows = (
            word("补充", 847, 187, 42, 23),
            word("37秒", 918, 178, 87, 38),
            word("4", 1110, 185, 15, 21),
            word("/10-", 1121, 182, 66, 31),
        )
        self.assertFalse(navigation_modal(Observation(1, 0., y700, s0055_rows)))
        # Timer missing on a frame, split ticket ratio '4' + '/10' on the same row still proves passive HUD
        self.assertFalse(navigation_modal(Observation(2, 0., y700, (s0055_rows[0], s0055_rows[2], s0055_rows[3]))))
        # Ticket ratio missing on a frame, red countdown '37秒' alone still proves passive HUD
        self.assertFalse(navigation_modal(Observation(3, 0., y700, (s0055_rows[0], s0055_rows[1]))))

        # 2) 16:9 (1280x720) garage/hub ticket regen strip
        f169 = bright_frame(720, 1280)
        self.assertFalse(navigation_modal(Observation(4, 0., f169, (
            word("补充", 727, 95, 44, 26), word("01分58秒", 800, 91, 130, 33), word("4/10+", 1030, 92, 104, 30),
        ))))

        # 3) 20:9 ultrawide (1600x720) with cutout safe_insets and with pillarbox
        uw = bright_frame(720, 1600, inset_l=64, inset_r=64)
        self.assertFalse(navigation_modal(Observation(5, 0., uw, (
            word("补充", 1103, 187, 42, 23), word("28秒", 1174, 178, 87, 38),
        ))))
        pb = bright_frame(720, 1600, pillar=160)
        self.assertFalse(navigation_modal(Observation(6, 0., pb, (
            word("补充", 1007, 187, 42, 23), word("4/10+", 1190, 182, 104, 30),
        ))))

        # 4) Negative cases: ANY real refill modal / dimmed top bar / center button / unlocated row MUST stay blocked
        dim_y700 = y700.copy()
        dim_y700[:58] = 65
        self.assertTrue(navigation_modal(Observation(7, 0., dim_y700, s0055_rows)))
        # Centered refill button even on bright frame (no HUD band)
        self.assertTrue(navigation_modal(Observation(8, 0., y700, (
            word("补充", 610, 460, 80, 34), word("37秒", 720, 460, 87, 34),
        ))))
        # Top-right '补充' without any timer or ticket ratio on the same row
        self.assertTrue(navigation_modal(Observation(9, 0., y700, (word("补充", 847, 187, 42, 23),))))
        # Unlocated '补充' (empty box) stays blocked
        self.assertTrue(navigation_modal(Observation(10, 0., y700, (
            dict(word("补充", 847, 187, 42, 23), box=[]), word("37秒", 918, 178, 87, 38),
        ))))
        # Ultrawide center-left '补充' outside right HUD band stays blocked even with timer text
        self.assertTrue(navigation_modal(Observation(11, 0., uw, (
            word("补充", 640, 187, 42, 23), word("28秒", 710, 178, 87, 38),
        ))))
        # Other bare spending verbs in the top-right HUD band still stay blocked
        self.assertTrue(navigation_modal(Observation(12, 0., y700, (
            word("购买", 847, 187, 42, 23), word("37秒", 918, 178, 87, 38),
        ))))

    def test_pack_advertisement_needs_an_isolated_real_cross_and_only_allows_dismiss(self):
        from ma9_agent.engine.overlay_pages import _offer_cross
        frame = np.full((720, 1280, 3), 25, np.uint8)
        frame[72:617, 180:1100] = (9, 225, 255)
        cv2.line(frame, (1043, 102), (1071, 130), (94, 23, 245), 3)
        cv2.line(frame, (1071, 102), (1043, 130), (94, 23, 245), 3)
        words = (word("每日超能礼包", 457, 134, 366, 67), word("立即购买", 566, 538, 152, 45),
                 word("X", 1041, 99, 35, 36))
        obs = Observation(1, 0., frame, words)
        mark = next(w for w in obs.evidence.words if w.text == "X")
        read = _offer_cross(obs, mark)
        self.assertIsNotNone(read)
        self.assertEqual(list(read.controls), ["X"])
        self.assertLessEqual(abs(read.controls["X"].point[0] - 1057), 3)
        for extra in (word("支付", 607, 387), word("取消", 478, 491), word("6", 1040, 121)):
            self.assertIsNone(_offer_cross(replace(obs, rows=(*words, extra)), mark))
        self.assertIsNone(_offer_cross(replace(obs, frame=bind_capture(frame.copy(), overlay=(998, 68, 1080, 178))), mark))
        frame[92:145, 1024:1090] = (9, 225, 255)
        self.assertIsNone(_offer_cross(obs, mark))

    def test_missing_balance_alone_does_not_rescan_but_unknown_cost_does(self):
        def page(obs):
            return PageRead((), {"ready": True, "coins": 1200, "blue_tokens": 5 if obs.rows else None,
                                 "cost_unconfirmed": disputed and not obs.rows},
                            {"选车": Control("比赛", (1060, 665))})
        clock = VirtualClock()
        observer = Observer(lambda: self.frame, lambda _: [word("比赛", 1020, 650)],
                            PageCatalog((PageSpec("loot_hub", page),)), clock, lambda: False,
                            batch_roi=lambda f, rects: [], roi_provider=DEFAULT_ROI_PROVIDER)
        disputed = False
        observer.hint_page("loot_hub")
        seen = observer.look()
        self.assertEqual((observer.seq, observer.roi_ocr_calls, observer.full_ocr_calls), (1, 1, 0))
        self.assertIsNone(seen.facts["blue_tokens"])
        disputed = True
        observer.hint_page("loot_hub")
        seen = observer.look()
        self.assertEqual((observer.seq, observer.roi_ocr_calls, observer.full_ocr_calls), (2, 2, 1))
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
