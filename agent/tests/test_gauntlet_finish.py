import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import cv2
import numpy as np

from gauntlet_replay import word
from ma9_agent.gauntlet_controls import resume_winning_finish, winning_dialog, winning_finish_quote
from ma9_agent.gauntlet_guard import Halt, Sample


class WinningDialog(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((720, 1280, 3), np.uint8)
        self.frame[551:610, 845:1145] = (0, 245, 190)
        self.states = ["win"] * 3 + ["pending"] * 2
        self.words = [
            word("完成", (608, 90, 62, 35)),
            word("如果你现在离开挑战，", (528, 177, 174, 26)),
            word("将被视作获胜。", (554, 195, 122, 27)),
            word("GP", (694, 570, 23, 18)), word("完成", (962, 561, 66, 41)),
        ]
        for i in range(5):
            self.words.append(word(f"00:4{i}.321", (410, 272+i*53, 99, 23)))
            right = f"00:3{i}.456" if i < 3 else "未完成"
            self.words.append(word(right, (730, 273+i*53, 96, 19)))
        self.score = [word("总评分：", (518, 563, 90, 33), .885), word("+6", (633, 565, 41, 27))]
        self.zoom = [word("总评分：", (20, 25, 275, 105)), word("+6", (401, 27, 118, 106))]
        self.io = Mock()

    def page(self, items=None):
        return Sample(self.frame, self.words + (self.score if items is None else items), None, None)

    def test_rating_split_needs_both_readings_and_all_clocks(self):
        self.assertTrue(winning_dialog(self.page().words))
        self.io.ocr_fn.side_effect = [self.zoom, self.zoom[::-1]]
        expected = winning_finish_quote(self.page([word("总评分：+6", (518, 564, 156, 32))]), self.states)
        self.assertEqual(winning_finish_quote(self.page(), self.states, self.io), expected)
        for mismatch in ([], self.zoom[:1], [self.zoom[0], dict(self.zoom[1], text="-6")],
                         [self.zoom[0], dict(self.zoom[1], confidence=.4)]):
            self.io.ocr_fn.side_effect = [self.zoom, mismatch]
            with self.assertRaises(Halt):
                winning_finish_quote(self.page(), self.states, self.io)
        for extra in (word("取消"), word("购买"), word("失败"), word("00:42.555", (410, 272, 99, 23))):
            self.io.ocr_fn.side_effect = [self.zoom, self.zoom]
            with self.assertRaises(Halt):
                winning_finish_quote(self.page(self.score + [extra]), self.states, self.io)
        self.io.tap.assert_not_called()

    def test_resume_needs_previous_pre_click_failure_and_same_dialog_twice(self):
        case_id = "a" * 32
        history = [dict(observation=dict(bo5_race_kind="attack", bo5_race_index=i, bo5_race_won=True))
                   for i in (1, 2, 3)]
        history[-1].update(action="finish_attack_early", reason="verified_three_wins",
                           metadata=dict(result_slot=3))
        guard = dict(case=case_id, stage="early_finish_dialog", reason="early_finish_label_unverified")
        report = dict(status="stop_safety_blocked", guard=guard, history=history)
        page = self.page([word("总评分：+6", (518, 564, 156, 32))])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            case = root / "gauntlet-guards" / case_id
            case.mkdir(parents=True)
            (case / "frame.png").write_bytes(cv2.imencode(".png", self.frame)[1].tobytes())
            log = root / "gauntlet_daily_run.json"
            self.io.ocr_fn.return_value = page.words
            for bad in (dict(report, status="stopped"),
                        dict(report, guard=dict(guard, stage="early_finish_win")),
                        dict(report, guard=dict(guard, case="../bad")),
                        dict(report, history=history[1:])):
                log.write_text(json.dumps(bad))
                with self.assertRaises(Halt):
                    resume_winning_finish(self.io, page, root)
            log.write_text(json.dumps(report))
            changed = [dict(r, text="00:31.457") if r["text"] == "00:31.456" else r for r in page.words]
            self.io.read.return_value = Sample(self.frame, changed, None, None)
            with self.assertRaisesRegex(Halt, "early_finish_changed"):
                resume_winning_finish(self.io, page, root)
            self.io.tap.assert_not_called()
            self.io.read.return_value = page
            resume_winning_finish(self.io, page, root)
            self.io.tap.assert_called_once_with((995, 581), "early_finish_win_tap_failed")
