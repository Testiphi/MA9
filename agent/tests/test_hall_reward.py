"""Hall rewards can appear outside the event that triggered them."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from ma9_agent.common_popups import dismiss_common_popups
from ma9_agent.hall_reward import reward_images


class HallRewardTests(unittest.TestCase):
    def test_passive_animation_never_yields_a_target_and_separates_coin_sources(self):
        from unittest.mock import Mock
        from ma9_agent.daily_loot import Loot
        from ma9_agent.hall_reward import hall_cards, preview_coins
        from ma9_agent.viewport import template_scales
        from test_mp_event_runtime import word
        for h in (720, 802):
            for scale in template_scales(h):
                def card(t,x,y):
                    return word(t,x,h//2+round((y-360)*scale))
                frame = np.zeros((h,1280,3),np.uint8)
                titles = [word("名人堂",220,55),word("狂野之星组",255,98)]
                intro = titles+[card("金币",154,224),card("48,888",77,455),
                                card("交易价格：",355,504),word("点击任意位置跳过",640,h-55)]
                end = titles+[card("金币",336,242),card("88,000",253,475),card("蓝币",738,241),
                              card("28",651,476),word("继续",1156,h-62)]
                self.assertEqual(preview_coins(frame,intro),48888)
                self.assertIsNone(preview_coins(frame,intro+[word("购买",520,250,.03)]))
                self.assertIsNone(hall_cards(frame,intro))
                target=(1156,h-62)
                with patch("ma9_agent.hall_reward.screen.match",return_value=target):
                    self.assertEqual(hall_cards(frame,end),dict(coins=88000,tokens=28,target=target))
                    self.assertIsNone(hall_cards(frame,end+[word("确认",520,250,.04)]))
                    session=Loot.__new__(Loot)
                    session.frame,session.rows=frame,intro
                    session.text="名人堂狂野之星组"
                    session.tap,session.record,session.images=Mock(),Mock(),Path(".")
                    sequence=iter([intro]*11+[end,end,[]])
                    def read(delay):
                        session.rows=next(sequence)
                    session.read=read
                    self.assertTrue(session.hall_reward())
                    session.tap.assert_called_once_with(*target,"名人堂免费奖励继续")
                    self.assertEqual(session.without_hall((128,151088)),(100,14200))
                    self.assertEqual(session.hall["card_coins"],88000)
                    self.assertEqual(session.hall["preview_coins"],48888)

    def test_conflicting_passive_coins_cannot_be_deducted(self):
        from unittest.mock import Mock
        from ma9_agent.daily_loot import Loot
        session=Loot.__new__(Loot)
        session.text="名人堂狂野之星组"
        session.frame,session.rows,session.images=None,[],None
        session.read,session.tap=Mock(),Mock()
        with patch("ma9_agent.hall_reward.preview_coins",side_effect=[12000,12000,13000,13000]):
            with self.assertRaisesRegex(RuntimeError,"奖励不一致"):
                session.hall_reward()
        session.tap.assert_not_called()

    def test_images_stay_in_the_current_package(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            source = root / "agent/ma9_agent/hall_reward.py"
            bundled = root / "agent/ma9-agent/_internal/ma9_agent/hall_reward.py"
            self.assertEqual(reward_images(source), root / "assets/resource/image")
            self.assertNotEqual(reward_images(bundled), root / "resource/image")
            (root / ".ma9-portable-root").touch()
            self.assertEqual(reward_images(bundled), root / "resource/image")

    def test_click_only_after_two_matching_free_rewards(self):
        def row(x, y, text):
            return dict(text=text, confidence=.99, box=[x, y, 60, 24])

        clean = [
            row(170, 40, "名人堂"), row(170, 84, "狂野之星组"), row(310, 230, "金币"),
            row(200, 458, "88,000"), row(705, 231, "蓝币"), row(639, 460, "28"),
            row(1122, 640, "继续"),
        ]
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        for change in ("", "amount", "offer", "stop"):
            second = list(clean)
            ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
            if change == "amount":
                second[5] = row(639, 460, "35")
            if change == "offer":
                second.append(row(710, 325, "购买"))
            samples = iter([clean, second])

            def read(*_):
                rows = next(samples)
                if change == "stop" and rows is second:
                    ctx.tasker.stopping = True
                return rows

            with self.subTest(change=change), patch("ma9_agent.hall_reward.screen.match", return_value=(1156, 658)), \
                    patch("ma9_agent.common_popups.click", return_value=True) as click:
                out = dismiss_common_popups(ctx, max_rounds=1, stop_on_spend=True,
                                            capture_fn=lambda _: frame, ocr_fn=read, sleep=lambda _: None)
                if not change:
                    click.assert_called_once_with(ctx, 1156, 658)
                else:
                    click.assert_not_called()
                    self.assertEqual(out.stop_reason, "tasker_stopping" if change == "stop" else "hall_reward_changed")
