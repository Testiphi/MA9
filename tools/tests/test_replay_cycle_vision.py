from unittest import TestCase
from unittest.mock import patch

from tools import replay_cycle_vision as replay


class CycleReplayTests(TestCase):
    def test_moving_title_needs_distinct_verified_detail_images(self):
        from unittest.mock import Mock
        read = Mock()
        a, b = (dict(sha256=f"{n:064x}") for n in (1, 2))
        for more in ([b], [b, a], [b, b]):
            with self.assertRaisesRegex(ValueError, "互不重复"):
                replay.observe(dict(a, kind="moving_plate", more=more), read)
        read.assert_not_called()

    def test_promotion_replay_rejects_incomplete_or_reused_pages_before_ocr(self):
        from unittest.mock import Mock
        read = Mock()
        samples = [dict(sha256=f"{n:064x}") for n in range(16)]
        base = dict(**samples[0], kind="promotion_sequence", league="钻石")
        for more in ([], samples[1:10], samples[1:15], [*samples[1:15], samples[7]]):
            with self.assertRaisesRegex(ValueError, "互不重复"):
                replay.observe(dict(base, more=more), read)
        with patch.object(replay, "_distinct_frames", return_value=[None]*16):
            for bad in (-1, 16, True, "1"):
                with self.assertRaisesRegex(ValueError, "风险提示"):
                    replay.observe(dict(base, prompt_at=bad), read)
        read.assert_not_called()

    def test_promo_sequence_requires_distinct_frames_without_a_live_controller(self):
        import numpy as np
        from ma9_agent.daily_loot import Loot
        sample = dict(path="in.png",sha256="a"*64)
        case = dict(**sample, kind="promo_sequence", more=[sample])
        with self.assertRaisesRegex(ValueError,"互不重复"):
            replay.observe(case,None)
        frames = [np.full((802,1280,3),i,np.uint8) for i in (1,2)]
        def propose(loot):
            loot.read(.4)
            loot.tap(390,634,"切换到零票赛事卡，跳过充值活动")
            self.fail("应立即停止回放")
        with patch.object(replay,"_distinct_frames",return_value=frames), \
                patch.object(Loot,"leave_promo",propose), patch("ma9_agent.daily_loot.click") as click:
            self.assertEqual(replay.observe(case,lambda *args,**kw: []),[390,634])
            click.assert_not_called()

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
        with self.assertRaisesRegex(ValueError,"互不重复"):
            replay.observe(dict(**sample, kind="classic_currencies", more=[sample,sample]), None)
        for kind in ("dynamic_selection", "dynamic_receipt"):
            with self.assertRaisesRegex(ValueError, "互不重复"):
                replay.observe(dict(**sample, kind=kind, more=[sample,sample]), None)
        for more in ([], [sample], [dict(sha256=str(i)*64) for i in range(10)]):
            with self.assertRaisesRegex(ValueError, "互不重复"):
                replay.observe(dict(**sample, kind="daily_home", more=more), None)
        with self.assertRaisesRegex(ValueError,"互不重复"):
            replay.observe(dict(**sample, kind="diamond_cards", more=[dict(sha256="b"*64)]), None)
        for more in ([], [dict(sha256="A"*64)], [dict(sha256="b"*64),dict(sha256="c"*64)]):
            with self.assertRaisesRegex(ValueError,"互不重复"):
                replay.observe(dict(**sample,kind="loot_detail",more=more),None)
            with self.assertRaisesRegex(ValueError,"互不重复"):
                replay.observe(dict(**sample,kind="account_conflict",more=more),None)
        separate = [dict(sha256=c*64) for c in "bcd"]
        for more in (separate[:2], [*separate[:2],dict(sha256="A"*64)]):
            with self.assertRaisesRegex(ValueError,"互不重复"):
                replay.observe(dict(**sample,kind="match_rejection",more=more),None)

    def test_changed_geometry_is_rejected_before_ocr(self):
        from types import SimpleNamespace
        samples = [dict(sha256=c*64) for c in "abc"]
        frames = [(SimpleNamespace(shape=(h,1280,3)), None) for h in (720,720,802)]
        with patch.object(replay, "load_pinned_frame", side_effect=frames):
            with self.assertRaisesRegex(ValueError,"尺寸不一致"):
                replay.observe(dict(**samples[0],kind="classic_currencies",more=samples[1:]),None)

    def test_loot_detail_requires_wallet_and_cannot_send_a_touch(self):
        import numpy as np
        from ma9_agent.daily_loot import Loot

        case = dict(kind="loot_detail", car="ktm", wallet=[321, 1000])
        with patch.object(replay, "_distinct_frames", return_value=[None, None]):
            for wallet in ([True,1000], None, [-1,1000], [1], [1, "1000"]):
                with self.assertRaisesRegex(ValueError, "余额无效"):
                    replay.observe(dict(case, wallet=wallet), None)

        def try_switch(scene, car, balances):
            scene.tap(854, 750, "开启 TouchDrive")
            self.fail("回放不允许切换按钮")

        frames = [np.full((802,1280,3), i, np.uint8) for i in (1,2)]
        with patch.object(replay, "_distinct_frames", return_value=frames), \
                patch.object(Loot, "verify", try_switch), patch("ma9_agent.daily_loot.click") as click:
            self.assertEqual(replay.observe(case, lambda *args, **kw: []), [])
            click.assert_not_called()

    def test_a_changed_or_external_image_never_runs(self):
        with self.assertRaisesRegex(ValueError, "样本已变化"):
            replay.load_pinned_frame(dict(path="assets/resource/image/daily_loot/prize.png", sha256="0"*64))
        with self.assertRaisesRegex(ValueError, "路径"):
            replay.load_pinned_frame(dict(path="../other.png", sha256="0"*64))
