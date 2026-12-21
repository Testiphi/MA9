from unittest import TestCase
from unittest.mock import patch

from tools import replay_cycle_vision as replay


class CycleReplayTests(TestCase):
    def test_identical_misreads_do_not_pass(self):
        case = dict(kind="trial", sha256="0"*64, expected=[["CAR", 2689, [6,6]]])
        for pair, ok in (([[], []], False), ([[], case["expected"]], False), ([case["expected"]]*2, True)):
            with patch.object(replay, "observe", side_effect=pair):
                result = replay.compare([case], [object(), object()])
                self.assertIs(result["passed"], ok)
        with self.assertRaises(ValueError):
            replay.compare([], [object(), object()])
        with self.assertRaises(ValueError):
            replay.compare([case], [object()])

    def test_repeated_capture_cannot_impersonate_two_independent_images(self):
        sample = dict(path="in.png", sha256="a"*64)
        with patch.object(replay, "load_pinned_frame", return_value=(object(),None)):
            with self.assertRaisesRegex(ValueError,"一个编号"):
                replay.trial_prestart(dict(**sample, more=[sample], order=[0,1]), None)
            with self.assertRaisesRegex(ValueError,"顺序无效"):
                replay.trial_prestart(dict(**sample, more=[], order=[0,2]), None)

    def test_a_changed_or_external_image_never_runs(self):
        with self.assertRaisesRegex(ValueError, "样本已变化"):
            replay.load_pinned_frame(dict(path="assets/resource/image/daily_loot/prize.png", sha256="0"*64))
        with self.assertRaisesRegex(ValueError, "路径"):
            replay.load_pinned_frame(dict(path="../other.png", sha256="0"*64))
