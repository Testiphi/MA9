"""Exercise the live edge and reward paths with synthetic, full-width captures."""
from unittest import TestCase
from unittest.mock import Mock

import numpy as np

from ma9_agent.free_rewards import settle_rewards
from ma9_agent.nav_index import NavExplorer, ScreenObservation, control_allowed, identify_screen
from ma9_agent.reward_controls import reward_control
from popup_fixtures import paint_close
from test_nav_geometry import ROOT, board, image, word
from test_p0_ultrawide_beta_fixes import phone


def explorer(frame, rows):
    port = Mock(action_epoch=0)
    port.stopping.return_value = False
    port.capture.return_value = frame
    port.ocr.return_value = rows
    exp = NavExplorer(port, ROOT)
    exp.store = Mock()
    return exp


def execute(exp, edge_id):
    exp.execute_edge(next(e for e in exp.graph.edges if e.edge_id == edge_id))


def preview():
    frame = image()
    paint_close(frame, 1341, 116, size=30)
    rows = [word("此包内可能包含的物品", 420, 200), word("掉落几率", 1080, 215),
            word("购买商品包￥68", 800, 642), word("蓝币", 835, 544)]
    return frame, rows, identify_screen(frame, rows)


class LocalNavigationTests(TestCase):
    def test_measured_corners_ignore_a_distant_banner_but_not_a_local_payment_or_modal(self):
        frame, rows = board()
        banner = rows + [word("价格", 520, 124), word("购买商品包¥68", 420, 120)]
        for name, point in (("back_arrow", (38, 28)), ("home_icon", (1570, 30))):
            with self.subTest(name=name):
                exp = explorer(frame, banner)
                execute(exp, "escape:"+name)
                exp.port.tap.assert_called_once()
                self.assertEqual(exp.port.tap.call_args.args, point)
                for risk in ("充值", "支付", "蓝币", "¥6", "兑换"):
                    nearby = word(risk, *point, .02)
                    self.assertFalse(control_allowed(frame, banner+[nearby], point, shop_exit=True))
                for prompt in ("确认购买", "收银台", "支付密码", "异地登录", "网络异常"):
                    self.assertFalse(control_allowed(frame, rows+[word(prompt, 800, 360)], point, shop_exit=True))
                self.assertFalse(control_allowed(image(), banner, point, shop_exit=True))
                self.assertFalse(control_allowed(frame, rows+[dict(text="蓝币")], point, shop_exit=True))

    def test_only_a_live_home_tab_can_use_the_bottom_navigation_rule(self):
        frame = phone()
        rows = [word(s, x, 665) for s, x in (("传奇通行证", 230), ("赛季", 520), ("每日", 750), ("多人", 990))]
        rows += [word("探索赛事", 1400, 530), word("价格", 540, 263), word("购买", 560, 320)]
        exp = explorer(frame, rows)
        execute(exp, "switch_tab:home.multiplayer")
        self.assertEqual(exp.port.tap.call_args.args, (990, 665))
        self.assertFalse(control_allowed(frame, rows, (1400, 530)))
        exp = explorer(frame, rows)
        exp.port.ocr.side_effect = [rows, rows+[word("蓝币", 1020, 670, .01)]]
        execute(exp, "switch_tab:home.multiplayer")
        exp.port.tap.assert_not_called()

    def test_portrait_or_capture_error_breaks_the_pair_and_invalidates_the_cached_anchor(self):
        frame, rows = board()
        for invalid in (np.zeros((1600, 720, 3), np.uint8), ValueError("rotation")):
            exp = explorer(frame, rows)
            exp.port.capture.side_effect = [frame, invalid, frame]
            execute(exp, "escape:back_arrow")
            exp.port.tap.assert_not_called()
            self.assertEqual(exp.port.ocr.call_count, 1)
            _, _, obs = exp.observe(reuse_if_unchanged=True)
            self.assertTrue(obs.has_back_arrow)
            self.assertEqual((exp.port.capture.call_count, exp.port.ocr.call_count), (3, 2))

    def test_priced_preview_closes_only_at_a_twice_confirmed_cross(self):
        frame, rows, detail = preview()
        close = reward_control(frame, rows, detail, allow_pack=True)
        self.assertEqual((close.kind, close.point), ("close", detail.modal_close_x))
        self.assertIsNone(reward_control(frame, rows, detail))
        self.assertIsNone(reward_control(frame, rows, identify_screen(image(), rows), allow_pack=True))
        blocked = rows + [word("蓝币", *close.point)]
        self.assertIsNone(reward_control(frame, blocked, detail, allow_pack=True))
        exp = explorer(frame, rows)
        sample = (frame, rows, detail)
        origin = ScreenObservation("shop.packs")
        exp.observe = Mock(side_effect=[sample, (frame, blocked, detail), sample, sample, (frame, [], origin)])
        result = settle_rewards(exp, "shop.packs", source="shop", archive=None, allow_pack=True)
        self.assertIs(result, origin)
        exp.port.tap.assert_called_once_with(*close.point, anchor=None, v_anchor="top")

    def test_no_close_when_a_payment_dialog_or_token_covers_the_cross(self):
        frame, rows, detail = preview()
        for prompt in ("确认购买", "是否充值", "支付密码", "蓝币不足", "网络中断"):
            self.assertIsNone(reward_control(frame, rows+[word(prompt, 800, 350)], detail, allow_pack=True))
        x, y = detail.modal_close_x
        frame[y-8:y+8, x-8:x+8] = (230, 125, 20)
        self.assertIsNone(reward_control(frame, rows, detail, allow_pack=True))
