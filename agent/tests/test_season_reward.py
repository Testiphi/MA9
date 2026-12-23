"""Single-button season rollover only. No account-bound fixtures."""
from unittest import TestCase
from unittest.mock import patch

import test_mp_entry as ui
from ma9_agent.common_popups import CommonPopupKind, classify_common_popup
from ma9_agent.navigation import recover_navigation, route
from ma9_agent.passive_screen import reward_reveal
from ma9_agent.popup_vision import season_banner_art
from ma9_agent.season_reward import banner_reference
from ma9_agent.season_reward import season_claim
from test_mp_event_runtime import word


def foil_reward(height):
    import numpy as np
    f = np.full((height, 1280, 3), 24, np.uint8)
    dy = (height - 720) // 2
    rows = [
        word("恭喜!", 628, 46),
        word("你获得了这些奖励", 639, 90),
        word("稀有卡牌", 639, 192 + dy),
        word("图纸", 723, 222 + dy),
        word("x1", 711, 249 + dy),
        word("交易价格：", 635, 503 + dy),
        word("£20", 635, 528 + dy, .72),
        word("点击任意位置跳过", 639, height - 56),
    ]
    return f, rows, dict(text="□￥", box=[401, 377 + dy, 28, 14], confidence=.25)


def page():
    f = ui.blank()
    f[104:106, 134:1145] = (0, 160, 210)
    f[614:616, 134:1145] = (0, 160, 210)
    f[486:560, 492:786] = (8, 189, 241)
    f[11:45, 638:684] = (51, 23, 6)
    return f, [word("通行证", 149, 680), word("山道宗师：第一赛季已结束！", 630, 308),
               word("欢迎来到新赛季！", 630, 358),
               word("领取", 639, 524), word("12,345+", 745, 26), word("2,134,555+", 921, 25),
               dict(text="奖励等您领取，来看看有什么新内容吧！记得购买全新传奇通行证，充分体验各种福利，领取专属奖励。",
                    box=[229, 434, 807, 22], confidence=.997)]


class SeasonClaimTests(TestCase):
    def test_banner_requires_the_artwork_title_and_no_white_cross(self):
        f = ui.blank()
        f[211:239, 837:882] = (58, 56, 223)
        f[133:163, 833:868] = (155, 41, 125)
        f[229:265, 728:774] = (38, 138, 190)
        f[261:399, 414:592] = (19, 127, 212)
        f[485:544, 976:1221] = 245
        f[14:44, 641:682] = (210, 104, 18)
        w = [word("山道宗师：第二赛季", 218, 128), word("12,345+", 745, 26),
             word("2,134,555+", 921, 25)]
        self.assertEqual(banner_reference(f, w), (12345, 2134555))
        self.assertFalse(season_banner_art(f, w[1:]))
        for text in ("购买", "蓝币", "确认", "消费", "授权", "价格", "连线失败"):
            self.assertFalse(banner_reference(f, w + [word(text, 395, 189, .01)]))
        f[218:224, 860:866] = 255
        self.assertFalse(season_banner_art(f, w))

    def test_trade_value_inside_reveal_only_allows_waiting(self):
        f = ui.blank()
        words = [word("恭喜!", 632, 45), word("你获得了这些奖励", 632, 92),
                 word("图纸", 312, 227), word("交易价格：", 281, 504),
                 word("20", 281, 530), word("点击任意位置跳过", 640, 666)]
        self.assertEqual(route(f, words, "main", None), ("animation", "pack_reveal"))
        for text in ("点击确认", "购买", "支付", "￥", "重连", "继续", "兑换"):
            self.assertFalse(reward_reveal(f, words + [word(text, 705, 378, .1)]))
        self.assertFalse(reward_reveal(f, words + [word("80", 1121, 653, .1)]))
        self.assertFalse(reward_reveal(f, words[:-1]))

    def test_pack_glyph_only_allows_a_fresh_read(self):
        from ma9_agent.passive_screen import reveal_symbol_wait
        from ma9_agent.common_popups import classify_common_popup
        f = ui.blank()
        w = [word("恭喜!",640,50),word("你获得了这些奖励",640,93),word("钻石",1240,347),
             word("点击任意位置跳过",640,666),word("￥",1253,385,.20)]
        self.assertEqual(route(f,w,"gauntlet",None), ("recheck_price",None))
        for extra in ("6","购买","付款","取消","继续","升级","是否","再抽"):
            rows = w+[word(extra,1228,385,.06)]
            self.assertFalse(reveal_symbol_wait(f,rows,classify_common_popup(rows,frame=f)))

    def test_pack_wait_budget_is_bounded_and_never_taps_the_reveal(self):
        f = ui.blank()
        words = [word("恭喜!", 632, 45), word("你获得了这些奖励", 632, 92),
                 word("点击任意位置跳过", 640, 666)]
        for frames, expected in ((130, True), (425, False)):
            ctrl = ui._FakeController()
            ctx = ui._FakeContext(ctrl)
            trace = {}
            ticks = [0]
            def capture(_):
                ticks[0] += 1
                return f
            def observe(*_):
                return words if ticks[0] <= frames else ui.hub()[1]
            def classify(_frame, rows, *_, **kwargs):
                return ("animation", "pack_reveal") if rows is words else ("ready", "hub")
            with (patch("ma9_agent.mp_runtime._emit_mp_gui_log"), patch("ma9_agent.startup.JoinRace") as join,
                  patch("ma9_agent.navigation.route", side_effect=classify)):
                join.return_value.pending = False
                join.return_value.observe.return_value = False
                join.return_value.solo_receipt.return_value = None
                ok = recover_navigation(ctx, ui.ROOT, "all", startup="smart", capture=capture, ocr=observe,
                                        sleep=lambda _: None, monotonic=lambda: ticks[0], report=trace)
            self.assertEqual(ok, expected)
            self.assertGreater(trace["pack_wait_s"], 120)
            self.assertEqual(ctrl.actions, [])

    def test_only_navigation_may_claim_this_exact_free_notice(self):
        f, rows = page()
        before = f.copy()
        self.assertEqual(classify_common_popup(rows, frame=f, allow_settlement=True).kind,
                         CommonPopupKind.FORBIDDEN_PURCHASE)
        self.assertEqual(season_claim(f, rows)[0], (639, 524))
        self.assertTrue((f == before).all())
        self.assertEqual(ui.EntryTests().replay([(f, rows), ui.hub()], "all"), (True, [("click", 639, 524)]))
        self.assertEqual(ui.EntryTests().replay([(f, rows), ui.hub()], "all", True), (False, []))

    def test_no_substring_filter_no_alternate_no_missing_claim_no_new_cost(self):
        f, rows = page()
        for i in range(len(rows)):
            self.assertIsNone(season_claim(f, rows[:i]+rows[i+1:]))
        for item in ("支付", "重连", "更新", "购买", "升级通行证", "￥", "98元", "领取", "确定", "放弃", "不再提示"):
            self.assertIsNone(season_claim(f, rows+[word(item, 101, 33, .02)]), item)
        self.assertIsNone(season_claim(f, rows+[word("200", 90, 80, .01)]))
        for label in (dict(text=rows[-1]["text"]+"1元"), dict(box=[600, 495, 100, 38]), dict(confidence=.6)):
            self.assertIsNone(season_claim(f, rows[:-1]+[dict(rows[-1], **label)]))
        for box in ((11,45,638,684), (104,106,134,1145), (486,560,492,786), (490,558,830,1002)):
            y,v,x,u = box
            other = f.copy()
            other[y:v, x:u] = 255
            self.assertIsNone(season_claim(other, rows))

    def test_recheck_season_wallet_and_cost_before_posting(self):
        f, rows = page()
        for change in (word("11,345+", 745, 26), word("2,100,000+", 921, 25),
                       word("山道宗师：第二赛季已结束！", 630, 308), word("购买", 639, 524)):
            changed = [change if item["box"] == change["box"] else item for item in rows]
            ctrl = ui._FakeController()
            ctx = ui._FakeContext(ctrl)
            samples = iter((rows, rows, changed))
            with patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                ok = recover_navigation(ctx, ui.ROOT, "all", capture=lambda _: f, ocr=lambda *_: next(samples),
                                        sleep=lambda _: None)
            self.assertFalse(ok)
            self.assertEqual(ctrl.actions, [])

    def test_blueprint_reveal_and_foil_glint_wait_across_720p_and_802p_with_strict_vetoes(self):
        from ma9_agent.passive_screen import passive_screen, reveal_symbol_wait

        for height in (720, 802):
            f, rows, glint = foil_reward(height)
            dy = (height - 720) // 2
            # Wait-only passive reveal handles 720p & 802p, 稀有卡牌, and weak £20 under 交易价格:
            self.assertEqual(passive_screen(f, rows), "blueprint_reveal")
            # Unrelated £ or high-confidence £ or purchase/confirm words must still veto!
            self.assertIsNone(passive_screen(f, rows + [word("£20", 200, 400, .72)]))
            self.assertIsNone(passive_screen(f, rows[:-2] + [word("£20", 635, 528 + dy, .95), rows[-1]]))
            for bad in ("确认购买", "购买", "¥6", "取消", "继续", "蓝币"):
                self.assertIsNone(passive_screen(f, rows + [word(bad, 780, 420 + dy, .25)]))
            # Foil-pack glint ("□￥" at conf 0.25) triggers wait-only reveal_symbol_wait and still vetoes price_near/buy.
            with_glint = rows + [glint]
            det = classify_common_popup(with_glint, frame=f, allow_settlement=True)
            self.assertEqual(det.reason, "unverified_spend")
            self.assertTrue(reveal_symbol_wait(f, with_glint, det))
            for bad in ("6", "购买", "确认", "取消", "继续", "蓝币"):
                bad_rows = with_glint + [dict(text=bad, box=[432, 377 + dy, 20, 18], confidence=.90)]
                self.assertFalse(reveal_symbol_wait(f, bad_rows, classify_common_popup(bad_rows, frame=f, allow_settlement=True)))
