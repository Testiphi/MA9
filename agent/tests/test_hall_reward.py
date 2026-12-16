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
