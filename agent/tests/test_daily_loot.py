"""No device: verify daily loot recognition, accounting and start vetoes."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
from ma9_agent.daily_loot import Loot


class ObservedRead(Mock):
    """The mocked read replaces FrameReader, including its capture notification."""
    def __call__(self, *args, **kwargs):
        from ma9_agent.settlement_watch import captured

        result = super().__call__(*args, **kwargs)
        captured()
        return result


class DailyLootTests(unittest.TestCase):
    def test_package_diagnostic_keeps_round_limit_and_track_restrictions(self):
        from tools.run_daily_loot import package_override
        entry = "每日车辆战利品_入口"
        ui = {"option": {"战利品模式": {}}}
        for count in (0, 1, 5):
            self.assertEqual(package_override(ui, entry, count, None),
                             {entry: {"custom_action_param": {"rounds": count}}})
        with self.assertRaisesRegex(ValueError, "无法指定赛道"):
            package_override(ui, entry, 1, "东方巴黎")
        with self.assertRaises(ValueError):
            package_override(ui, entry, -1, None)
        node = "每日车辆战利品_赛道"
        legacy = {node: {"attach": {"track": "自动识别"}}}
        ui["option"]["战利品赛道"] = {"pipeline_override": legacy}
        self.assertEqual(package_override(ui, entry, 5, "东方巴黎")[node]["attach"]["track"], "东方巴黎")
        self.assertEqual(legacy[node]["attach"]["track"], "自动识别")

    def setUp(self):
        self.s = Loot(None, ROOT, ROOT)
        self.s.rows=[]
        self.s.frame = np.zeros((720, 1280, 3), np.uint8)
        self.s.tap = Mock()
        self.s.save = Mock()
        self.s.read = ObservedRead()
        self.s.record = Mock()

    def paste(self, name, x, y):
        pic = cv2.imread(str(ROOT/"assets/resource/image/daily_loot"/(name+".png")))
        h,w = pic.shape[:2]
        self.s.frame[y:y+h,x:x+w] = pic

    def test_loot_touchdrive_off_needs_two_off_and_two_new_on_details(self):
        s = self.s
        s.amounts = Mock(return_value=(120, 4000))
        s.verified_stars = Mock(return_value=True)
        s.zero_detail_marks = Mock(return_value=(True, True))
        for h in (720, 802):
            dy = h-720
            def observe(enabled=False, fuel="8/8", danger=None):
                s.frame = np.zeros((h, 1280, 3), np.uint8)
                x = 820 if enabled else 892
                s.frame[650+dy:686+dy, x:x+68] = (12, 230, 190)
                s.frame[615+dy:690+dy, 980:1240] = (12, 230, 190)
                fields = [("KTM", 202, 127), ("X-BOW GTX", 244, 152), ("1,738", 1003, 154),
                          ("TOUCHDRIVE", 890, 628+dy), ("开", 854, 668+dy), ("关", 924, 668+dy),
                          (fuel, 545, 664+dy), ("开始今", 1090, 650+dy)]
                s.rows = [dict(text=t, box=[x-10, y-8, 20, 16], confidence=.99) for t,x,y in fields]
                if danger:
                    s.rows.append(dict(text=danger, box=[685, 393, 60, 22], confidence=.04))
                s.text = "".join(r["text"] for r in s.rows)

            observe()
            s.tap.reset_mock()
            s.read.reset_mock()
            s.read.side_effect = lambda _: observe(enabled=s.tap.called)
            self.assertEqual(s.verify("ktm", (120, 4000)), 8)
            s.tap.assert_called_once_with(854, 668+dy, "开启 TouchDrive")
            self.assertEqual(s.read.call_count, 3)
            for label in ("确认", "价格", "购买", "¥1", "补油"):
                observe(danger=label)
                self.assertIsNone(s._touchdrive_off_target())
            observe()
            s.rows[4]["text"] = "关"
            self.assertIsNone(s._touchdrive_off_target())
            observe()
            s.tap.reset_mock()
            s.read.side_effect = lambda _: observe()
            with self.assertRaisesRegex(RuntimeError, "unverified fuel"):
                s.verify("ktm", (120, 4000))
            s.tap.assert_called_once_with(854, 668+dy, "开启 TouchDrive")
            s.tap.reset_mock()
            s.read.side_effect = lambda _: observe(enabled=s.tap.called, fuel="7/8" if s.tap.called else "8/8")
            with self.assertRaisesRegex(RuntimeError, "油量或余额变化"):
                s.verify("ktm", (120, 4000))
            s.tap.assert_called_once_with(854, 668+dy, "开启 TouchDrive")
            observe()
            s.tap.reset_mock()
            s.zero_detail_marks.return_value = (True, False)
            with self.assertRaisesRegex(RuntimeError, "unverified fuel"):
                s.verify("ktm", (120, 4000))
            s.tap.assert_not_called()
            s.zero_detail_marks.return_value = (True, True)

    def test_detail_glare_does_not_grant_a_start_or_discard_the_last_observation(self):
        s = self.s
        s.amounts = Mock(return_value=(120,4000))
        s.verified_stars = Mock(return_value=True)
        s.frame[650:686,820:888] = (12,230,190)
        s.frame[615:690,980:1240] = (12,230,190)
        fields = [("KTM",202,127), ("X-BOW GTX",244,152), ("1,738",1003,154),
                  ("TOUCHDRIVE",890,628), ("开",854,668), ("关",924,668),
                  ("8/8",545,664), ("开始",1090,650)]
        s.rows = [dict(text=t, box=[x-10,y-8,20,16],confidence=.99) for t,x,y in fields]
        s.text = "".join(r["text"] for r in s.rows)
        def advance(_):
            s.n += 1
        s.read.side_effect = advance
        s.zero_detail_marks = Mock(side_effect=lambda: (True, s.n % 2 == 0))
        s.n = 1
        with self.assertRaisesRegex(RuntimeError, "unverified fuel"):
            s.verify("ktm", (120,4000))
        diag = s.record.call_args.kwargs
        self.assertEqual((s.n, diag["frame"], diag["reads"]), (16,16,16))
        self.assertEqual((diag["zero_reads"],diag["complete_reads"]), (8,8))
        self.assertTrue(diag["start_zero"])
        s.n = 1
        s.zero_detail_marks.side_effect = lambda: (True, s.n % 2 == 0 or s.n >= 13)
        self.assertEqual(s.verify("ktm",(120,4000)),8)
        self.assertEqual(s.n,13)
        s.tap.assert_not_called()

    def test_card_follows_art(self):
        region = (0,440,1280,720)
        self.assertIsNone(self.s.match("loot",region))
        for x in (65,450,860):
            self.s.frame.fill(0)
            self.paste("loot",x,522)
            self.assertEqual(self.s.match("loot",region),(x+71,593))
        self.paste("loot",62,522)
        with self.assertRaises(RuntimeError):
            self.s.match("loot",region)

    @patch("ma9_agent.daily_loot.read_balances", return_value=(14, 105))
    def test_loot_retries_misses_and_requires_a_still_live_card(self, wallet):
        e = self.s
        e.text = "精选奖励"
        e.gallery = Mock(return_value=True)
        e.frame[482:509, 480:597] = (66, 0, 240)
        def arrive(_):
            if e.read.call_count >= 2:
                self.paste("loot", 487, 522)
        e.read.side_effect = arrive
        self.assertEqual(e.locate_loot(), "card")
        self.assertGreaterEqual(e.read.call_count, 4)
        self.assertEqual(e.tap.call_args.args[:2], (561, 570))
        e.tap.reset_mock()
        e.read.side_effect = None
        e.rows = [dict(text="2", confidence=.99, box=[619, 488, 12, 20])]
        self.assertEqual(e.locate_loot(), "scroll")
        e.rows = []
        e.frame[482:509] = 0
        self.assertEqual(e.locate_loot(), "wait")
        e.tap.assert_not_called()

    @patch("ma9_agent.daily_loot.read_balances", return_value=(14, 105))
    def test_enter_retries_title_but_refuses_a_changed_wallet_or_grey_button(self, wallet):
        e = self.s
        e.gallery = Mock(return_value=True)
        e.text = "每日车辆战利品活动规则"
        self.paste("free", 245, 130)
        e.rows = [dict(text="进入", confidence=.98, box=[507, 638, 52, 34])]
        e.frame[626:690, 467:598] = (22, 241, 187)
        def arrive(_):
            if e.read.call_count == 2:
                e.rows.append(dict(text="每日车辆战利品", confidence=.98, box=[84, 195, 334, 50]))
        e.read.side_effect = arrive
        e.enter()
        e.tap.assert_called_once_with(533, 655, "enter free loot")
        e.tap.reset_mock()
        wallet.side_effect = [(14, 105), (13, 105)]
        with self.assertRaisesRegex(RuntimeError, "余额变化"):
            e.enter()
        wallet.side_effect = None
        e.frame[626:690, 467:598] = (135, 135, 135)
        with self.assertRaises(RuntimeError):
            e.enter()
        e.frame[626:690, 467:598] = (22, 241, 187)
        e.rows[-1]["text"] = "每日车辆战利品限时版"
        with self.assertRaises(RuntimeError):
            e.enter()
        e.tap.assert_not_called()

    def test_zero_ticket_and_title_required(self):
        self.s.rows = [dict(text="比赛",confidence=.99,box=[1050,640,72,38])]
        self.s.text = "每日车辆战利品俱乐部奖励"
        self.assertFalse(self.s.hub())
        self.paste("hub_zero",230,177)
        self.assertTrue(self.s.hub())
        self.s.text = "每日车辆战利品俱乐部奖励多余的卡牌将被兑换为红币"
        self.assertFalse(self.s.hub())
        self.s.text = "D级杯俱乐部奖励"
        self.assertFalse(self.s.hub())
        self.s.text = "每日车辆战利品俱乐部奖励"
        self.s.frame[177:209,262:288] = 0
        self.assertFalse(self.s.hub())

    def test_loot_price_recheck_is_passive(self):
        self.s.text = "比赛结果你的用时00:23:103时间继续"
        weak = dict(text="¥", confidence=.35, box=[930, 95, 22, 24])
        self.s.rows = [weak]
        self.s.read.side_effect = lambda _: setattr(self.s, "rows", [])
        self.s.recheck_receipt()
        self.assertEqual(self.s.read.call_count, 2)
        gold = dict(text="82,010+", confidence=.98, box=[900, 16, 60, 20])
        self.s.rows = [weak, gold]
        after = iter([[gold], [dict(gold, text="82,009+")]])
        self.s.read.side_effect = lambda _: setattr(self.s, "rows", next(after))
        with self.assertRaisesRegex(RuntimeError, "settlement changed"):
            self.s.recheck_receipt()
        self.s.rows = [weak]
        self.s.read.side_effect = None
        with self.assertRaisesRegex(RuntimeError, "currency unconfirmed"):
            self.s.recheck_receipt()
        self.s.text += "¥6"
        self.s.rows = [dict(weak, text="¥6")]
        with self.assertRaisesRegex(RuntimeError, "unsafe settlement"):
            self.s.settle((100, 200))

    def test_obstacle_guide_only_after_start_and_two_full_captures(self):
        from ma9_agent.daily_loot import obstacle_guide
        s = self.s
        s.frame[612:689,1000:1260] = (0,236,203)
        cv2.rectangle(s.frame,(48,629),(90,671),(168,168,168),2)
        s.frame[642:659,99:175] = 245
        s.text = "新游戏机制冲破障碍"
        s.check = Mock()
        s.rows = [dict(text=t, confidence=.985, box=b) for t,b in [
            ("新游戏机制", [2,64,162,56]), ("冲破障碍", [36,99,269,102]),
            ("进行氮气爆发或360度旋转击破赛道上的物品", [82,161,384,73]),
            ("不再提示",[94,637,91,28]), ("开始",[1096,631,65,41])]]
        self.assertEqual(obstacle_guide(s.frame, s.rows), (1128,652))
        split = [*s.rows[:3],dict(s.rows[3],text="不再",box=[94,637,43,28]),
                 dict(s.rows[3],text="提示",box=[141,638,44,28]),s.rows[4]]
        self.assertEqual(obstacle_guide(s.frame, split), (1128,652))
        for bad in (dict(split[4],confidence=.90),dict(split[4],box=[141,650,44,28])):
            self.assertIsNone(obstacle_guide(s.frame, [*split[:4],bad,split[5]]))
        for label in ("今日不再提醒", "今天不再提示", "不再显示"):
            alt = [dict(r, text=label) if r["text"] == "不再提示" else r for r in s.rows]
            self.assertEqual(obstacle_guide(s.frame, alt), (1128,652))
        for label in ("今日不再提示购买", "不再提示?", "取消", "不再询问"):
            alt = [dict(r, text=label) if r["text"] == "不再提示" else r for r in s.rows]
            self.assertIsNone(obstacle_guide(s.frame, alt))
        for t in ("¥2","是否","购买","蓝币","取消","开始","性能分","票券","价格","广告"):
            extra = dict(text=t, confidence=.96, box=[488,417,122,36])
            self.assertIsNone(obstacle_guide(s.frame,s.rows+[extra]))
        for i in range(len(s.rows)):
            self.assertIsNone(obstacle_guide(s.frame,s.rows[:i]+s.rows[i+1:]))
        self.assertIsNone(obstacle_guide(s.frame*0,s.rows))
        s.racing = True
        with self.assertRaises(RuntimeError):
            s.race_guide()
        s.after_start = True
        s.read.side_effect = RuntimeError("stop")
        with self.assertRaisesRegex(RuntimeError, "stop"):
            s.race_guide()
        s.tap.assert_not_called()
        s.read.side_effect = None
        s.read.reset_mock()
        def mark(x,y,why):
            if why == "guide_checkbox":
                self.assertLessEqual(abs(x-69)+abs(y-650),2)
                s.frame[645:655,64:74] = 255
        s.tap.side_effect = mark
        with patch("ma9_agent.daily_loot.wait_or_stop"):
            s.race_guide()
        self.assertEqual([c.args[2] for c in s.tap.call_args_list], ["guide_checkbox","guide_confirm"])
        self.assertEqual(s.tap.call_args_list[-1].args, (1128,652,"guide_confirm"))
        s.tap.reset_mock()
        s.race_guide()
        s.tap.assert_called_once_with(1128,652,"guide_confirm")

    def test_loading_reward_reminder_cannot_turn_into_a_start_or_another_guide(self):
        s = self.s
        s.after_start, s.racing = True, True
        s.frame[612:689,1000:1260] = (0,236,203)
        cv2.rectangle(s.frame,(48,629),(90,671),(168,168,168),2)
        s.frame[642:659,99:175] = 245
        s.check = Mock()
        for case in ("checked","start","changed"):
            s.tap.reset_mock()
            s.text = "全部奖励已领取今日不再提示"
            s.rows = [dict(text=t,confidence=.985,box=b) for t,b in [
                ("全部奖励已领取",[450,143,260,60]), ("今日不再提示",[94,637,141,28]),
                ("开始" if case == "start" else "继续",[1096,631,65,41])]]
            def read(_):
                if case == "changed":
                    s.rows[0]["text"] = "玩法说明"
            s.read.side_effect = read
            s.frame[645:655,64:74] = 255 if case == "checked" else 0
            if case == "checked":
                s.race_guide()
                s.tap.assert_called_once_with(1128,652,"guide_confirm")
            else:
                with self.assertRaises(RuntimeError):
                    s.race_guide()
                s.tap.assert_not_called()

    def test_loading_chain_rechecks_each_distinct_reminder_once_and_keeps_guard_on_repeats(self):
        from ma9_agent.common_popups import CommonPopupKind as Kind
        s = self.s
        s.after_start, s.racing = True,True
        s.check = Mock()
        s.frame[612:689,1000:1260] = (0,236,203)
        cv2.rectangle(s.frame,(48,629),(90,671),(168,168,168),2)
        s.frame[642:659,99:175] = 245
        s.frame[645:655,64:74] = 255
        seen = set()
        for title,kind in (("欢迎加入俱乐部",Kind.WELCOME_CLUB),("全部奖励已完成",Kind.ALL_REWARDS_COMPLETED)):
            s.text = title+"不再提示继续"
            s.rows = [dict(text=t,confidence=.985,box=b) for t,b in [
                (title,[450,143,260,60]),("不再提示",[94,637,91,28]),("继续",[1096,631,65,41])]]
            self.assertEqual(s.race_guide(seen),kind)
            seen.add(kind)
            self.assertIsNone(s.race_guide(seen))
            self.assertEqual(s.tap.call_count,len(seen))
        s.rows.append(dict(text="¥6",confidence=.9,box=[510,275,81,31]))
        with self.assertRaisesRegex(RuntimeError,"loading interrupted"):
            s.race_guide(seen)
        self.assertEqual(s.tap.call_count,2)

    def test_split_reward_timer_rechecked_with_unchanged_result(self):
        s = self.s
        s.text = "你的用时比赛奖励01:25:234总金币继续"
        s.race_time = "01:25.234"
        ordinary = [dict(text=t, confidence=.99, box=b) for t,b in [
            ("你的用时",[244,115,90,27]), ("比赛奖励",[281,50,163,54]),
            ("01:25:234",[350,114,133,28]), ("继续",[1024,635,57,32])]]
        suspect = ordinary + [dict(text="¥", confidence=.32, box=[946,252,23,24])]
        s.rows = suspect
        s.read.side_effect = lambda _: setattr(s,"rows",ordinary)
        s.recheck_receipt()
        self.assertEqual(s.read.call_count, 2)
        s.rows = suspect
        s.race_time = "01:25.235"
        with self.assertRaisesRegex(RuntimeError,"unverified settlement currency"):
            s.recheck_receipt()
        s.tap.assert_not_called()
        self.s.tap.assert_not_called()

    def test_gallery_purchase_and_unverified_guide_do_not_receive_input(self):
        e = self.s
        e.match = Mock(return_value=None)
        e.rows = [dict(text="购买", confidence=.99, box=[555,320,64,30])]
        for heading in ("每日车辆战利品活动规则", "精选奖励"):
            e.text = heading + "购买"
            with self.assertRaisesRegex(RuntimeError, "检测到购买"):
                e.navigate()
        e.text = "精选奖励可领取"
        e.rows = [dict(text="可领取", confidence=.99, box=[595,400,95,30])]
        with self.assertRaisesRegex(RuntimeError, "领取引导不明确"):
            e.navigate()
        e.tap.assert_not_called()

    def test_inspect_never_navigates_with_source_auto_flag(self):
        from ma9_agent.daily_loot import run
        with patch("ma9_agent.daily_loot.Loot", return_value=self.s), \
                patch("ma9_agent.navigation.recover_navigation") as navigate:
            self.assertTrue(run(None, ROOT, ROOT, SimpleNamespace(mode="inspect", auto_navigate=True)))
        navigate.assert_not_called()
        self.s.tap.assert_not_called()
        self.s.save.assert_called_once()

    def trade_card(self, *, final=True):
        scene = self.s
        scene.frame.fill(0)
        self.paste("prize", 525, 14)
        def row(text, x, y, score=.97):
            return dict(text=text, box=[x-26,y-12,52,24], confidence=score)
        scene.rows = [row("恭喜!",630,48), row("你获得了这些奖励",640,92),
                      row("特殊卡牌",257,187), row("图纸",339,245), row("x2",329,269),
                      row("交易价格：",253,536), row("£20",256,558,.76)]
        scene.frame[553:568,235:250] = (83,0,255)
        scene.frame[555:558,238:248] = 0
        scene.frame[558:566,242:244] = 0
        if final:
            scene.rows.append(row("继续",1154,658))
            self.paste("prize_next",1062,619)
        else:
            scene.rows.append(row("点击任意位置跳过",640,665))
        scene.text = "".join(r["text"] for r in scene.rows)
        return scene

    def mixed_trade(self, h=802, coins="88,000", tokens="28"):
        s = self.s
        dy = (h-720)//2
        s.frame = np.zeros((h,1280,3), np.uint8)
        self.paste("prize",525,14)
        self.paste("prize_next",1093,h-88)
        def word(text, x, y, w=52):
            return dict(text=text, box=[x-w//2,y-11,w,22], confidence=.99)
        s.rows = [word("恭喜!",630,48), word("你获得了这些奖励",640,92),
                  word("史诗卡牌",74,192+dy), word("图纸",158,224+dy), word("x1",150,249+dy),
                  word("交易价格：",74,504+dy), word("T48",76,528+dy),
                  word("继续",1154,h-62)]
        s.frame[521+dy:536+dy,53:68] = (83,0,255)
        s.frame[523+dy:526+dy,56:66] = 0
        s.frame[526+dy:534+dy,60:62] = 0
        for x, title, value, icon in ((357,"金币",coins,"navigation/loop/award_credits.png"),
                                      (640,"蓝币",tokens,"daily_events/award_token.png")):
            art = cv2.imread(str(s.images/icon))
            ht, wd = art.shape[:2]
            left, top = x+4-wd//2, 334+dy-ht//2
            s.frame[top:top+ht,left:left+wd] = art
            s.rows.extend([word(title,x+80,224+dy), word(value,x,455+dy)])
        s.text = "".join(w["text"] for w in s.rows)
        return s

    def scroll_mixed(self, h, dx, **kwargs):
        s = self.mixed_trade(h, **kwargs)
        dy = (h-720)//2
        s.frame[158+dy:590+dy] = np.roll(s.frame[158+dy:590+dy], dx, axis=1)
        for item in s.rows:
            if 158+dy <= item["box"][1] <= 590+dy:
                item["box"][0] += dx
        return s

    def test_earned_mixed_row_scrolls_as_one_unit(self):
        for h in (720, 802):
            for dx in (-35, -17, -9, 0):
                s = self.scroll_mixed(h, dx)
                s.read.reset_mock()
                s.read.side_effect = None
                s.trade_bonus = None
                self.assertIsNone(s.trade_page())
                self.assertEqual(s.trade_page(earned_currency=True).cards, ((74+dx, 504+(h-720)//2, "48"),))
                self.assertEqual(s.review_trade_prize(earned_currency=True), (1156, h-62))
                self.assertEqual(s.read.call_count, 2)
                self.assertEqual(s.trade_bonus, {"coins": 88000, "tokens": 28})
                s.tap.assert_not_called()

    def test_earned_currency_reread_uses_measured_template_on_same_canvas(self):
        for dx in (-34, 8, 75, 218):
            s = self.scroll_mixed(802, dx)
            original = s.rows[9]
            self.assertEqual(original["text"], "88,000")
            original["confidence"] = .91
            def crop(ctx, im, roi, *, only_rec):
                self.assertTrue(only_rec)
                self.assertTrue(np.shares_memory(im, s.frame))
                x,y,w,h = roi
                self.assertEqual(x+w//2, 357+dx)
                self.assertEqual(y+h//2, 496)
                return [dict(text="88,000", box=roi, confidence=.99)]
            s.reader = SimpleNamespace(read=Mock(side_effect=crop))
            self.assertEqual(s.trade_page(earned_currency=True).target, (1156,740))
            self.assertEqual(s.reader.read.call_count, 2)
            self.assertEqual(original["confidence"], .91)
            def disagreement(*args, **kwargs):
                data = crop(*args, **kwargs)
                data[0]["text"] = "89,000"
                return data
            s.reader.read.side_effect = disagreement
            self.assertIsNone(s.trade_page(earned_currency=True))
            s.reader.read.reset_mock()
            s.rows.append(dict(text="确认", box=[805,71,25,20], confidence=.01))
            s.text += "确认"
            self.assertIsNone(s.trade_page(earned_currency=True))
            s.reader.read.assert_not_called()
            s.tap.assert_not_called()

    def test_local_trade_proof_is_a_reference_and_never_an_input(self):
        s = self.s
        def screen(*, glare=True, damage=False, changed=False):
            self.scroll_mixed(802,-33)
            s.frame[535:555,6:76] = (64,0,255)
            s.frame[541:545,10:60] = 255
            s.frame[561:577,42:60] = (0,210,241)
            if damage:
                s.frame[564:576,26:30] = (64,0,255)
            if glare:
                s.rows[6].update(text="£48", box=[16,556,54,26], confidence=.74)
                s.text = "".join(w["text"] for w in s.rows)
            def read(ctx, frame, roi, *, only_rec):
                x, y, w, h = roi
                self.assertTrue(only_rec)
                if y < 550:
                    result = "交易价格："
                else:
                    self.assertTrue(x <= 20 < 35 < x+w or x >= 37)
                    result = "£48" if changed else "48"
                return [dict(text=result,box=roi,confidence=.996)]
            s.reader = SimpleNamespace(read=Mock(side_effect=read))

        for fault in ({"damage":True},{"changed":True}):
            screen(**fault)
            page = s.trade_page(earned_currency=True)
            self.assertFalse(page and (page.target or page.cards))
        screen()
        observed = s.trade_page(earned_currency=True)
        self.assertEqual(observed.cards, ((41,545,"48"),))
        self.assertIsNone(observed.target)
        self.assertEqual(s.reader.read.call_count, 6)
        s.read.side_effect = lambda _: screen()
        with self.assertRaisesRegex(RuntimeError, "尚未稳定"):
            s.review_trade_prize(earned_currency=True)
        self.assertFalse(getattr(s, "trade_bonus", None))
        s.read.reset_mock()
        sequence = iter([True,True,False])
        s.read.side_effect = lambda _: screen(glare=next(sequence))
        self.assertEqual(s.review_trade_prize(earned_currency=True), (1156,740))
        self.assertEqual(s.read.call_count, 3)
        s.trade_bonus = None
        s.read.reset_mock()
        screen(glare=False)
        seq = iter([(True, True),(False,False),(True,False),(False,False)])
        def follow(_):
            glare, changed = next(seq)
            screen(glare=glare, changed=changed)
        s.read.side_effect = follow
        self.assertEqual(s.review_trade_prize(earned_currency=True), (1156,740))
        self.assertEqual(s.read.call_count, 4)
        s.tap.assert_not_called()

    def test_mixed_earned_row_clipping_has_a_physical_limit(self):
        for h in (720,802):
            self.assertIsNone(self.scroll_mixed(h,-40).trade_page(earned_currency=True))
            s = self.scroll_mixed(h, 0)
            s.rows[8]["confidence"] = .86
            s.reader = SimpleNamespace(read=Mock())
            self.assertIsNone(s.trade_page(earned_currency=True))
            s.reader.read.assert_not_called()
            s.tap.assert_not_called()

    def test_earned_mixed_row_never_credits_slide_or_obscured_frames(self):
        s = self.scroll_mixed(802, -10)
        s.trade_bonus = None
        s.read.reset_mock()
        seq = iter([-17,-30,-33,-33,-33])
        s.read.side_effect = lambda _: self.scroll_mixed(802, next(seq))
        self.assertEqual(s.review_trade_prize(earned_currency=True), (1156,740))
        self.assertEqual(s.read.call_count, 5)
        def obscured():
            self.scroll_mixed(802, -33)
            s.rows[6].update(text="£48", box=[16,556,54,26], confidence=.74)
            s.text = "".join(w["text"] for w in s.rows)
        obscured()
        s.trade_bonus = None
        s.read.side_effect = lambda _: obscured()
        self.assertIsNone(s.trade_page(earned_currency=True).target)
        with self.assertRaisesRegex(RuntimeError, "尚未稳定"):
            s.review_trade_prize(earned_currency=True)
        self.assertIsNone(s.trade_bonus)
        s.tap.assert_not_called()

    def test_earned_mixed_scroll_has_no_extra_spend_or_detached_fields(self):
        for hazard in ("¥6", "£48", "售价", "购买", "蓝币", "确认", "继续", "34", "交易价格："):
            s = self.scroll_mixed(802,-33)
            s.rows.append(dict(text=hazard, confidence=.03, box=[53,440,35,24]))
            s.text += hazard
            self.assertIsNone(s.trade_page(earned_currency=True), hazard)
        for i in (2,3,4,5,6,7,8,9,10,11):
            s = self.scroll_mixed(802,-33)
            s.rows[i]["box"][0] += 33
            self.assertIsNone(s.trade_page(earned_currency=True), i)
        for x,y in ((20,562),(306,365),(585,381)):
            s = self.scroll_mixed(802,-33)
            s.frame[y:y+46,x:x+52] = 0
            self.assertIsNone(s.trade_page(earned_currency=True), (x,y))
        s = self.scroll_mixed(802,-33)
        s.read.side_effect = lambda _: self.scroll_mixed(802,-33,tokens="27")
        with self.assertRaisesRegex(RuntimeError, "金额不一致"):
            s.review_trade_prize(earned_currency=True)
        s.tap.assert_not_called()

    def test_earned_cards_need_three_frames_and_do_not_inflate_race_coins(self):
        from ma9_agent.daily_loot import LootRunProgress
        for h, coins, tokens in ((720,"12,345","5"), (802,"88,000","28")):
            scene = self.mixed_trade(h,coins,tokens)
            scene.trade_bonus = None
            scene.read.reset_mock()
            self.assertIsNone(scene.trade_prize())
            self.assertEqual(scene.review_trade_prize(earned_currency=True), (1156,h-62))
            self.assertEqual(scene.read.call_count, 2)
            credit = int(coins.replace(",", ""))
            after = 123+int(tokens), 9000+4200+credit
            self.assertEqual(scene.race_wallet(after), (123,13200))
            run = LootRunProgress(1, wallet=(123,9000), in_flight=True)
            for sample, expected in (((after[0]-1, after[1]), 4200), ((after[0], after[1]+20000), 0)):
                replay = LootRunProgress(1, wallet=(123,9000), in_flight=True)
                replay.confirm(sample, scene.race_wallet(sample))
                self.assertEqual((replay.in_flight, replay.earned, replay.settled), (False, expected, 1))
                with self.assertRaisesRegex(RuntimeError, "缺少发车记录"):
                    replay.confirm(sample, scene.race_wallet(sample))
            run.confirm(after, scene.race_wallet(after))
            self.assertEqual((run.wallet, run.earned, run.settled), (after,4200,1))
            with self.assertRaisesRegex(RuntimeError, "重复"):
                scene.review_trade_prize(earned_currency=True)
            scene.tap.assert_not_called()

    def test_mixed_prize_has_closed_wallet_and_trade_evidence(self):
        for text in ("购买", "蓝币", "确认", "¥6", "售价", "继续", "交易价格：", "重试", "网络错误", "99"):
            scene = self.mixed_trade()
            scene.rows.append(dict(text=text, box=[390,433,43,25], confidence=.01))
            scene.text += text
            self.assertIsNone(scene.trade_page(earned_currency=True), text)
        for crop in ((53,562,15,15),(305,345,96,60),(580,345,96,60),(570,615,170,65)):
            scene = self.mixed_trade()
            x,y,w,h = crop
            scene.frame[y:y+h,x:x+w] = (0,255,210) if y == 615 else 0
            self.assertIsNone(scene.trade_page(earned_currency=True), crop)
        for i in (2,3,4,5,6,7,8,9,10,11):
            scene = self.mixed_trade()
            scene.rows.pop(i)
            self.assertIsNone(scene.trade_page(earned_currency=True), i)
        scene = self.mixed_trade()
        scene.read.side_effect = lambda _: self.mixed_trade(tokens="29")
        with self.assertRaisesRegex(RuntimeError, "不一致"):
            scene.review_trade_prize(earned_currency=True)
        scene.tap.assert_not_called()

    def test_clipped_grade_is_one_small_glyph_never_an_extra_amount(self):
        grade = dict(text="0", box=[3,436,10,15], confidence=.76)
        for extra, expected in (([grade], True), ([grade, grade], False),
                                ([dict(grade, text="40")], False),
                                ([dict(grade, box=[3,432,10,24])], False),
                                ([dict(grade, box=[146,284,10,15])], False)):
            scene = self.mixed_trade(802, "88,000", "28")
            scene.rows.extend(extra)
            scene.text += "".join(w["text"] for w in extra)
            self.assertEqual(bool(scene.trade_page(earned_currency=True)), expected, extra)
            scene.tap.assert_not_called()

    def sliding_trade(self, dy=0, dx=0):
        s = self.s
        s.frame = np.zeros((720+2*dy, 1280, 3), np.uint8)
        self.paste("prize", 525, 14)
        y = 543+dy
        def row(text, x, cy, width):
            return dict(text=text, box=[x, cy-13, width, 26], confidence=.98)
        s.rows = [row("恭喜!", 570, 50, 120), row("你获得了这些奖励", 522, 99, 236),
                  row("图纸", 67, 244+dy, 48), row("图纸", 489+dx, 245+dy, 42),
                  row("价格：", 0, y, 54), row("交易价格：", 382+dx, y, 84),
                  row("24", 0, y+24, 36), row("48", 400+dx, y+24, 52),
                  row("点击任意位置跳过", 528, 665+2*dy, 224)]
        s.text = "".join(r["text"] for r in s.rows)
        # Two crops of the same red ribbon with visible, nonuniform lettering.
        ribbon = np.full((20, 90, 3), (72, 3, 245), np.uint8)
        ribbon[5:17, 2:80:6] = 238
        ribbon[4:6, 4:76] = 225
        s.frame[y-10:y+10, 378+dx:468+dx] = ribbon
        s.frame[y-10:y+10, :54] = ribbon[:, 34:88]
        icon = s.frame[y+17:y+32, 403+dx:418+dx]
        icon[:] = (83, 0, 255)
        icon[2:5, 3:13] = 0
        icon[5:13, 7:9] = 0
        return s

    def test_sliding_price_requires_correlated_art_on_two_cards_and_confers_no_input(self):
        from ma9_agent.passive_screen import trade_reveal_wait

        for dy, dx in ((0,0), (41,0), (0,60), (41,-55)):
            s = self.sliding_trade(dy, dx)
            source = [dict(r) for r in s.rows]
            self.assertTrue(trade_reveal_wait(s.frame, s.rows))
            self.assertEqual(s.trade_prize(), ((), None))
            self.assertEqual(s.rows, source)
            s.tap.assert_not_called()
            for cue in ("确认", "购买", "6元", "点券", "蓝币", "价格:", "售价", "交易价格:",
                        "48", "58.00", "元", "是否", "广告", "登录", "继续", "重新连接"):
                more = dict(text=cue, box=[92,554+dy,48,26], confidence=.01)
                self.assertFalse(trade_reveal_wait(s.frame, s.rows+[more]), cue)
            for i in range(len(s.rows)):
                limited = s.rows.copy()
                limited[i] = dict(limited[i], confidence=.01)
                self.assertFalse(trade_reveal_wait(s.frame, limited), i)
            self.assertFalse(trade_reveal_wait(s.frame, s.rows+[dict(text="购买")]))
            for i in (2, 3, 4, 6, 7):
                problem = s.rows.copy()
                x, y, w, h = problem[i]["box"]
                problem[i] = dict(problem[i], box=[x+29, y, w, h])
                self.assertFalse(trade_reveal_wait(s.frame, problem), i)
            y = 543+dy
            for region in ((y-10,0,20,54), (y+17,403+dx,15,15), (y-10,378+dx,20,90)):
                top, left, h, w = region
                damaged = s.frame.copy()
                damaged[top:top+h,left:left+w] = (72,3,245)
                self.assertFalse(trade_reveal_wait(damaged, s.rows), region)
            with patch("ma9_agent.passive_screen.is_forbidden_purchase_visual", return_value=True):
                self.assertFalse(trade_reveal_wait(s.frame, s.rows))
            with patch("ma9_agent.passive_screen.modal_close_evidence", return_value=SimpleNamespace(point=(42,36))):
                self.assertFalse(trade_reveal_wait(s.frame, s.rows))
        s.frame = np.zeros((720, 1280, 3), np.uint8)
        s = self.trade_card()
        sequence = iter((self.sliding_trade, self.trade_card, self.trade_card))
        s.read.side_effect = lambda *_: next(sequence)()
        self.assertTrue(s.review_trade_prize())
        self.assertEqual(s.read.call_count, 3)
        s.tap.assert_not_called()
        s = self.sliding_trade()
        s.read.side_effect = lambda *_: self.sliding_trade()
        with self.assertRaisesRegex(RuntimeError, "尚未稳定"):
            s.review_trade_prize(earned_currency=True)
        s.tap.assert_not_called()

    def test_dim_trade_icon_can_only_defer_a_reveal_with_its_own_ribbon(self):
        from ma9_agent.passive_screen import trade_reveal_wait
        from ma9_agent.currency_guard import red_trade_icon

        def fading(final=False):
            s = self.trade_card(final=final)
            s.frame[526:546, 213:293] = (45, 4, 164)
            stamp = s.frame[553:568, 235:250]
            stamp[stamp[:, :, 2] == 255] = (45, 4, 164)
            return s

        s = fading()
        self.assertIsNone(red_trade_icon(s.frame, 253, 547, (1.,)))
        self.assertTrue(trade_reveal_wait(s.frame, s.rows))
        self.assertEqual(s.trade_prize(), ((), None))
        for cue in ("是否", "确认", "登录", "同意", "购买", "重试", "£20", "￥6", "售价", "12"):
            more = dict(text=cue, box=[283, 547, 25, 20], confidence=.01)
            self.assertFalse(trade_reveal_wait(s.frame, s.rows+[more]), cue)
        for problem in ("caption", "color", "solid", "broken", "price", "icon", "dialog"):
            s = fading()
            if problem == "caption":
                s.frame[526:546, 213:293] = 0
            elif problem == "color":
                s.frame[526:546, 213:293] = (60, 0, 224)
            elif problem == "solid":
                s.frame[553:568, 235:250] = (45, 4, 164)
            elif problem == "broken":
                s.frame[553:558, 242] = 0
            elif problem == "price":
                s.rows[6]["confidence"] = .95
            elif problem == "icon":
                s.frame[553:568, 235:250] = 0
            else:
                s.rows.append(dict(text="授权", confidence=.2, box=[360, 222, 66, 33]))
            self.assertFalse(trade_reveal_wait(s.frame, s.rows), problem)
        s = fading(final=True)
        self.assertIsNone(s.trade_prize())
        s.tap.assert_not_called()

        # Duplicate-card white flash washes out both red elements while preserving
        # red chroma and negative-T cutout, and prize_next pill fading in 1 frame
        # before Continue OCR while Skip is still visible remains wait-only.
        flashed = self.trade_card(final=False)
        flashed.frame[526:546, 213:293] = (140, 110, 255)
        stamp = flashed.frame[553:568, 235:250]
        rim_mask = stamp[:, :, 2] == 255
        stamp[rim_mask] = (140, 110, 255)
        stamp[~rim_mask] = (115, 115, 115)
        self.paste("prize_next", 1062, 619)
        self.assertEqual(flashed.trade_prize(), ((), None))
        for cue in ("确认", "购买", "£20", "￥6", "继续"):
            more = dict(text=cue, box=[283, 547, 25, 20], confidence=.01)
            self.assertFalse(trade_reveal_wait(flashed.frame, flashed.rows + [more]), cue)
        solid_flash = flashed.frame.copy()
        solid_flash[553:568, 235:250] = (140, 110, 255)
        self.assertFalse(trade_reveal_wait(solid_flash, flashed.rows))
        s.tap.assert_not_called()

    def test_animated_receipt_uses_the_common_wait_only_recognizer(self):
        s = self.trade_card(final=False)
        s.rows[0]["confidence"] = .846
        self.assertEqual(s.trade_prize(), ((), None))
        for t in ("购买", "确认", "网络错误", "£30", "¥5", "继续"):
            s.rows.append(dict(text=t, confidence=.03, box=[570,350,100,30]))
            self.assertIsNone(s.trade_prize(), t)
            s.rows.pop()
        s = self.trade_card()
        s.rows[0]["confidence"] = .846
        self.assertIsNone(s.trade_prize())
        s.tap.assert_not_called()

    def test_moving_part_currency_still_requires_the_hollow_t_and_alignment(self):
        for height in (720,802):
            def part():
                self.s.frame = np.zeros((720,1280,3),np.uint8)
                s = self.trade_card(final=False)
                s.rows[3]["text"] = "进口零件"
                dy = (height-720)//2
                if dy:
                    raw = s.frame
                    s.frame = np.zeros((height,1280,3),np.uint8)
                    s.frame[:125] = raw[:125]
                    s.frame[125+dy:720+dy] = raw[125:]
                    for w in s.rows[2:]:
                        w["box"][1] += 2*dy if w["text"].endswith("跳过") else dy
                s.text = "".join(r["text"] for r in s.rows)
                return s
            s = part()
            self.assertEqual(s.trade_prize(), ((),None))
            s.frame[550:,200:270] = 0
            self.assertIsNone(s.trade_prize())
            s = part()
            s.rows[6]["confidence"] = .98
            self.assertIsNone(s.trade_prize())
            s = part()
            s.rows[6]["box"][0] += 24
            self.assertIsNone(s.trade_prize())
            s.tap.assert_not_called()

    def test_obscured_trade_is_wait_only_and_resets_the_entire_streak(self):
        for h in (720,802):
            s = self.mixed_trade(h)
            dy = (h-720)//2
            def glare():
                self.mixed_trade(h)
                s.rows[6].update(text="£48", box=[49,517+dy,55,25], confidence=.75)
                s.text = "".join(w["text"] for w in s.rows)
            glare()
            self.assertIsNone(s.trade_page(earned_currency=True).target)
            self.assertIsNone(s.trade_prize())
            for field in (dict(confidence=.97), dict(box=[58,517+dy,55,25]), dict(text="¥48")):
                glare()
                s.rows[6].update(field)
                self.assertIsNone(s.trade_page(earned_currency=True), field)
            glare()
            s.frame[521+dy:536+dy,53:68] = 0
            self.assertIsNone(s.trade_page(earned_currency=True))
            self.mixed_trade(h)
            s.rows.append(dict(text="2", confidence=.12, box=[40,351+dy,9,14]))
            self.assertIsNone(s.trade_page(earned_currency=True).target)
            s.rows[-1]["confidence"] = .92
            self.assertIsNone(s.trade_page(earned_currency=True))
            self.mixed_trade(h)
            s.read.reset_mock()
            s.trade_bonus = None
            s.read.side_effect = lambda _: glare() if s.read.call_count == 2 else self.mixed_trade(h)
            self.assertTrue(s.review_trade_prize(earned_currency=True))
            self.assertEqual(s.read.call_count, 5)
            s.tap.assert_not_called()

    def test_tall_trade_card_and_price_veto(self):
        for sc in (1., (802/720)**.5, 802/720):
            self.s.frame = np.zeros((720, 1280, 3), np.uint8)
            scene = self.trade_card()
            art = scene.frame.copy()
            scene.frame = np.zeros((802, 1280, 3), np.uint8)
            scene.frame[:140] = art[:140]
            scene.frame[682:] = art[600:]
            scene.rows[-1]["box"][1] += 82
            for row in scene.rows[2:-1]:
                row["box"][1] = round(401 + (row["box"][1]+12-360)*sc)-12
            y = scene.rows[5]["box"][1]+12+round(24*sc)-7
            scene.frame[y:y+15,235:250] = art[553:568,235:250]
            self.assertTrue(scene.trade_prize(), sc)
            scene.rows.append(dict(text="价格", box=[120,300,52,24], confidence=.99))
            scene.text += "价格"
            self.assertIsNone(scene.trade_prize())

    def test_tall_trade_amount_and_icon_follow_the_verified_caption(self):
        s = self.trade_card()
        art = s.frame.copy()
        s.frame = np.zeros((802, 1280, 3), np.uint8)
        s.frame[:140] = art[:140]
        s.frame[682:] = art[600:]
        s.rows[-1]["box"][1] += 82
        for row, y in zip(s.rows[2:-1], (215,284,308,582,606)):
            row["box"][1] = y-12
        # An odd OCR box height puts the verified caption halfway between pixels.
        s.rows[5]["box"][1::2] = [571, 23]
        s.frame[600:615,235:250] = art[553:568,235:250]
        self.assertTrue(s.trade_prize())
        for i, dy in ((5,-2), (6,-6), (6,8)):
            s.rows[i]["box"][1] += dy
            self.assertIsNone(s.trade_prize(), (i,dy))
            s.rows[i]["box"][1] -= dy
        s.frame[600:615,235:250] = 0
        self.assertIsNone(s.trade_prize())
        s.tap.assert_not_called()

    def test_finish_gap_restores_overlay_after_false_gap_and_read_failure(self):
        s = self.s
        toggles = []
        s.ctx = SimpleNamespace(set_overlay_stealth=lambda on: toggles.append(on) or True)
        s.check = Mock()
        s.start_race = Mock()
        s.bind_map = Mock(return_value=None)
        s.baseline = True
        s.bound_map = {}
        s.schedule_match = None
        s.reader = Mock()
        s.reader.capture.return_value = np.zeros((802,1280,3), np.uint8)
        s.reader.read.side_effect = [[], [dict(text="比赛结果你的用时继续")]]
        def race(*args, on_hud_gap, **kwargs):
            self.assertIsNone(on_hud_gap(None))
            self.assertEqual(toggles, [True, False])
            self.assertEqual(on_hud_gap(None), "receipt:daily")
            self.assertEqual(s.reader.read.call_args.args[-1], (0,0,1280,802))
            return Mock(status="finished_race")
        def fail(delay):
            self.assertEqual(toggles, [True, False, True])
            raise RuntimeError("capture failed")
        s.read.side_effect = fail
        with patch("ma9_agent.td_race_adapter.run_td_strategy_race", race), patch(
                "ma9_agent.daily_loot.wait_or_stop"), patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
            with self.assertRaisesRegex(RuntimeError, "capture failed"):
                s.drive(None)
        self.assertEqual(toggles, [True, False, True, False])

    def test_transient_hub_before_earned_blueprints_never_skips_the_price_gate(self):
        # A real hub can flash before the pack animation, even in the middle
        # of the final two-wallet read. Neither stage may tap the animation.
        s = self.s
        for count in (1, 3):
            s.frame = np.zeros((720, 1280, 3), np.uint8)
            s.text = "比赛结果你的用时00:22:899时间"
            s.rows = [dict(text="继续",confidence=.98,box=[1000,630,100,40])]
            s.tap.reset_mock()
            s.race_time = None
            s.hub = lambda: s.text == "hub"
            s.amounts = Mock(return_value=(200, 5300))
            s.hall_reward = Mock(return_value=False)
            frames = iter(["hub"]*count+["opening", "cards", "cards"]+["hub"]*4)
            def read(delay):
                label = next(frames)
                if label == "hub":
                    s.frame.fill(0)
                    s.text, s.rows = label, []
                else:
                    self.trade_card(final=label=="cards")
            s.read.side_effect = read
            self.assertEqual(s.settle((200,1100)),(200,5300))
            self.assertEqual([x.args[-1] for x in s.tap.call_args_list], ["result","prize"])
        self.trade_card()
        s.rows.append(dict(text="确认购买",confidence=.99,box=[90,100,120,22]))
        s.text += "确认购买"
        s.tap.reset_mock()
        with self.assertRaises(RuntimeError):
            s.stable_hub_balance((200,1100))
        s.tap.assert_not_called()

    def test_verified_trade_art_waits_for_two_final_frames(self):
        scene = self.trade_card(final=False)
        self.assertIsNone(scene.trade_prize()[1])
        scene.read.side_effect = lambda *a: self.trade_card()
        self.assertTrue(scene.review_trade_prize())
        self.assertEqual(scene.read.call_count, 2)
        scene.tap.assert_not_called()
        scene.read.side_effect = lambda *a: self.trade_card(final=False)
        with self.assertRaises(RuntimeError):
            scene.review_trade_prize()
        scene.tap.assert_not_called()

    def test_720_merged_up_arrow_needs_the_icon_and_two_digit_only_reads(self):
        def card():
            scene = self.trade_card()
            scene.rows[6].update(text="↑20", confidence=.86)
            scene.text = "".join(r["text"] for r in scene.rows)
            return scene

        def crop(text, score=.99, x=252):
            return [dict(text=text, confidence=score, box=[x, 546, 32, 27])]

        scene = card()
        scene.reader = Mock()
        scene.reader.read.side_effect = [crop("20", x=250), crop("20")]
        proof = scene.trade_prize()
        self.assertEqual(proof[0], ((242, "20"),))
        calls = scene.reader.read.call_args_list
        self.assertEqual([c.args[-1] for c in calls], [(250, 546, 32, 27), (252, 546, 32, 27)])
        self.assertTrue(all(c.kwargs == {"only_rec": True} for c in calls))
        for other in ([], crop("2"), crop("20", .96), crop("20", x=250), crop("20元"), crop("↑20"), crop("20")*2):
            scene.reader.read.side_effect = [crop("20", x=250), other]
            self.assertIsNone(scene.trade_prize())
        for reason in ("icon", "offset", "weak", "prompt", "price", "visual"):
            scene = card()
            scene.reader = Mock()
            scene.reader.read.side_effect = [crop("20", x=250), crop("20")]
            if reason == "icon":
                scene.frame[550:570, 230:255] = 0
            elif reason == "offset":
                scene.rows[6]["box"][0] += 6
            elif reason == "weak":
                scene.rows[6]["confidence"] = .59
            elif reason == "visual":
                scene.frame[590:650, 500:680] = (0, 255, 210)
            else:
                extra = "确认购买" if reason == "prompt" else "¥6"
                scene.rows.append(dict(text=extra, confidence=.03, box=[680, 415, 80, 32]))
                scene.text += extra
            self.assertIsNone(scene.trade_prize(), reason)
        scene.tap.assert_not_called()

    def test_trade_art_never_clears_a_real_price_or_dialog(self):
        for extra in ("£20", "¥5", "购买", "支付", "花费", "重新连接", "补票", "确认", "继续", "售价"):
            scene = self.trade_card()
            scene.rows.append(dict(text=extra, box=[1010,455,50,28], confidence=.4))
            scene.text += extra
            self.assertIsNone(scene.trade_prize(), extra)
        for change in ("no_art", "strong_price", "displaced", "extra_button", "no_blueprint"):
            scene = self.trade_card()
            if change == "no_art":
                scene.frame[550:570,230:255] = 0
            elif change == "strong_price":
                scene.rows[6]["confidence"] = .99
            elif change == "displaced":
                scene.rows[6]["box"][0] += 9
            elif change == "extra_button":
                scene.frame[590:650,500:680] = (0,255,210)
            else:
                scene.rows.pop(3)
            self.assertIsNone(scene.trade_prize(), change)
        scene.tap.assert_not_called()

    def test_weak_crest_after_ad_decline_only_waits_on_same_receipt(self):
        def row(text, x, y, score=.99, w=60, h=28):
            return dict(text=text, box=[x-w//2, y-h//2, w, h], confidence=score)

        s = self.s
        s.text = "比赛结果你的用时00:34:278时间"
        s.rows = [row("继续", 1052, 648)]
        s.match = lambda name, *args: (1052, 648) if name in ("reward", "go", "decline") else None

        def read(delay):
            i = s.read.call_count
            timer = "00:34:278" if i < 8 else "00:45:901"
            s.rows = [row("比赛奖励", 340, 76), row("总金币", 137, 510),
                      row("你的用时"+timer, 360, 126, w=237)]
            if i < 3:
                s.rows.append(row("继续", 1052, 648))
            else:
                s.rows.extend([row("名人堂每日经验上限", 1000, 140), row("观看广告", 1055, 521),
                               row("错失机会", 1052, 648)])
            if i >= 4:
                s.rows.append(row("£", 988, 90, .12, 39, 39))
            s.text = "".join(v["text"] for v in s.rows)

        s.read.side_effect = read
        with self.assertRaisesRegex(RuntimeError, "unsafe settlement"):
            s.settle((100, 200))
        self.assertEqual(s.settlement_trace["waits"]["reward_badge"], 4)
        self.assertEqual([c.args[-1] for c in s.tap.call_args_list], ["result", "reward", "decline"])

    def test_ad_no_click_until_decline(self):
        self.s.text="比赛结果你的用时时间"
        self.s.rows=[dict(text="继续",confidence=.98,box=[1000,630,100,40])]
        def ad(delay):
            self.paste("reward",286,55)
            self.s.text="观看广告三倍金币"
            self.s.rows=[]
        self.s.read.side_effect=ad
        with self.assertRaisesRegex(RuntimeError,"settlement not confirmed"):
            self.s.settle((100,200))
        self.s.tap.assert_called_once_with(1050,650,"result")

    def test_completed_reward_tip_during_settlement_checks_once_and_cannot_start(self):
        s = self.s
        blank = s.frame.copy()
        guide = blank.copy()
        guide[612:689,1000:1260] = (0,236,203)
        cv2.rectangle(guide,(48,629),(90,671),(168,168,168),2)
        guide[642:659,99:175] = 245
        checked = guide.copy()
        checked[645:655,64:74] = 255
        result = ("比赛结果你的用时01:19:852时间", blank,
                  [dict(text="继续",confidence=.98,box=[1000,630,100,40])])
        prize,hub = ("prize",blank,[]), ("hub",blank,[])
        def tip(image,label="继续",extra=""):
            rows = [dict(text=t,confidence=.985,box=b) for t,b in [
                ("全部奖励已领取",[450,143,260,60]), ("今日不再提示",[94,637,141,28]),
                (label,[1096,631,65,41])]]
            if extra:
                rows.append(dict(text=extra,confidence=.99,box=[425,371,200,31]))
            return "".join(w["text"] for w in rows), image, rows
        s.check = Mock()
        s.hub = lambda: s.text == "hub"
        s.stable_hub_balance = Mock(return_value=(100,304))
        s.match = lambda name,*args: (1156,658) if (
            s.text == "prize" and name in ("prize","prize_next")) else None
        def run(frames):
            s.tap.reset_mock()
            s.race_time = None
            pending = iter(frames)
            def read(delay):
                s.text,s.frame,s.rows = next(pending)
            read(0)
            s.read.side_effect = read
            with patch("ma9_agent.daily_loot.wait_or_stop"):
                return s.settle((100,200))
        for already in (False,True):
            frames = [tip(checked)]*3 if already else [tip(guide)]*3+[tip(checked)]
            self.assertEqual(run([result,prize,*frames,hub,hub,hub]),(100,304))
            actions = [c.args[-1] for c in s.tap.call_args_list]
            self.assertEqual(actions,["result","prize"]+([] if already else ["guide_checkbox"])+["guide_confirm"])
        for frames in ([result,tip(guide)],[result,prize]+[tip(guide,"开始")]*6,
                       [result,prize,tip(guide),tip(guide),tip(guide,extra="购买")],
                       [result,prize]+[tip(checked)]*4):
            with self.assertRaises(RuntimeError):
                run(frames)
            self.assertNotIn("guide_checkbox",[c.args[-1] for c in s.tap.call_args_list])
            self.assertEqual(sum(c.args[-1]=="guide_confirm" for c in s.tap.call_args_list),
                             int(len(frames)==6))

    def test_settlement_wait_keeps_cup_recovery_and_explicit_evidence(self):
        s = self.s
        s.hub = lambda: s.text == "hub"
        s.stable_hub_balance = Mock(return_value=(100, 4400))
        s.match = Mock(return_value=None)
        s.rows = [dict(text="继续", confidence=.98, box=[1000,630,100,40])]
        for mode, evidence, saved in (("daily_car_loot", False, False),
                                      ("daily_car_loot", True, True),
                                      ("daily_cup", False, True),
                                      ("daily_credits", False, True)):
            with self.subTest(mode=mode, evidence=evidence):
                s.tape_mode = mode
                s.args = SimpleNamespace(evidence=evidence)
                s.text = "比赛结果你的用时01:19:852时间"
                s.save.reset_mock()
                s.record.reset_mock()
                s.tap.reset_mock()
                frames = iter(["动画"] * 5 + ["hub"] * 3)
                s.read.side_effect = lambda _: setattr(s, "text", next(frames))
                self.assertEqual(s.settle((100, 200)), (100, 4400))
                self.assertEqual([c.args[-1] for c in s.tap.call_args_list], ["result"])
                self.assertEqual(s.save.call_count, int(saved))
                if not saved:
                    s.record.assert_any_call("settlement_wait", step=5, frame=s.n, seen=["result"])

    def test_garage_timing_separates_header_motion_and_ocr_without_inputs_or_extra_reads(self):
        s = self.s
        s.tape_mode = "daily_car_loot"
        s._garage_started = 10.
        now = [11.4]
        def read(delay, visual_only=False):
            now[0] += delay
            s.captured_at = now[0]
            if not visual_only:
                now[0] += .3
        s.garage_visible = Mock(side_effect=[False, True, True, False, True, True])
        s.read.side_effect = read
        with patch("ma9_agent.car_slots.stationary", side_effect=[False, True, True]), \
                patch("ma9_agent.daily_loot.time.monotonic", side_effect=lambda:now[0]):
            s.wait_for_garage()
        self.assertIsNone(s._garage_started)
        self.assertEqual(s.read.call_count, 7)
        self.assertEqual(sum(not call.kwargs.get("visual_only") for call in s.read.call_args_list), 2)
        s.record.assert_called_once_with("garage_visible", probe=dict(
            title_reads=4, first_title_ms=1580, moving=1, lost_title=1, ocr_ms=300, total_ms=3220))
        s.tap.assert_not_called()
        s.save.assert_not_called()

    def test_daily_stop_distinguishes_a_confirmed_result_from_a_timer_without_response(self):
        from ma9_agent import daily_loot

        s = self.s
        def next_frame(*_):
            s.rows = []
            s.text = "确认消费"
        for label, has_timer, confirmed in (("比赛结果你的用时时间", True, True),
                                             ("动画", True, False),
                                             ("比赛结果你的用时时间", False, False)):
            args = SimpleNamespace(mode="race", evidence=False)
            s.race_time = "00:34.284" if has_timer else None
            s.text = label
            s.rows = [dict(text="继续", confidence=.98, box=[1000,630,100,40])]
            s.read.side_effect = None
            def loop(_):
                s.read.side_effect = next_frame
                return s.settle((100, 200))
            s.loop = loop
            with patch.object(daily_loot, "Loot", return_value=s), patch.object(daily_loot, "_prepare_loot"):
                with self.assertRaisesRegex(RuntimeError, "unsafe settlement"):
                    daily_loot.run(None, ROOT, ROOT, args)
            self.assertEqual(args.guard_detail["race_time_seen"], has_timer)
            self.assertEqual(args.guard_detail["result_confirmed"], confirmed)
            self.assertNotIn("确认消费", str(args.guard_detail))

    def test_normal_logging_still_captures_unsafe_stop_frame(self):
        from ma9_agent import daily_loot
        s = self.s
        s.text = "确认消费"
        s.loop = lambda args: s.settle((100,200))
        with patch.object(daily_loot, "Loot", return_value=s), patch.object(daily_loot, "_prepare_loot"):
            with self.assertRaisesRegex(RuntimeError, "unsafe settlement"):
                daily_loot.run(None, ROOT, ROOT, SimpleNamespace(mode="race", evidence=False))
        s.save.assert_called_once_with()
        s.tap.assert_not_called()

    def test_star_notice_only_once_after_confirmed_result_and_prize(self):
        s = self.s
        result = "比赛结果你的用时01:19:852时间"
        notice = "升星就绪！稍后查看"
        s.hub = lambda: s.text == "hub"
        s.stable_hub_balance = Mock(return_value=(100,304))
        s.defer_star_notice = Mock()
        s.match = lambda name,*args: (1156,658) if (
            s.text == "prize" and name in ("prize","prize_next")) else None
        s.rows = [dict(text="继续",confidence=.98,box=[1000,630,100,40])]

        def run(steps):
            s.tap.reset_mock()
            s.stable_hub_balance.reset_mock()
            s.defer_star_notice.reset_mock()
            s.race_time = None
            s.text = steps[0]
            pending = iter(steps[1:])
            s.read.side_effect = lambda _: setattr(s,"text",next(pending))
            return s.settle((100,200))

        self.assertEqual(run([result,"prize",notice,"hub","hub","hub"]),(100,304))
        self.assertEqual([c.args[-1] for c in s.tap.call_args_list],["result","prize"])
        s.defer_star_notice.assert_called_once()
        for steps in ([notice], [result,notice], ["比赛结果你的用时时间","prize",notice],
                      [result,"prize",notice+"购买"],[result,"prize",notice,notice]):
            with self.assertRaisesRegex(RuntimeError,"unsafe settlement"):
                run(steps)
            self.assertEqual(s.defer_star_notice.call_count, int(steps.count(notice)==2))
            s.stable_hub_balance.assert_not_called()

    def test_earned_foil_between_hub_reads_requires_an_entire_new_return(self):
        from test_season_reward import foil_reward

        s = self.s
        s.match = lambda name, *_: (1052, 648) if "比赛奖励" in s.text and name in ("reward", "go") else None
        s.hub = lambda: s.text == "hub"
        s.hall_reward = Mock(return_value=False)
        s.stable_hub_balance = Mock(return_value=(100, 4400))
        button = [dict(text="继续", confidence=.98, box=[1000, 630, 100, 40])]
        reward = "比赛奖励你的用时00:23:030单人奖励总金币继续"
        frame, rows, glint = foil_reward(720)
        for risk in ("", "购买", "¥6"):
            s.frame = frame
            s.race_time = None
            s.text, s.rows = "比赛结果你的用时00:23:030时间", button
            s.tap.reset_mock()
            s.stable_hub_balance.reset_mock()
            foil = rows + [glint]
            if risk:
                foil.append(dict(text=risk, box=[432, 377, 20, 18], confidence=.99))
            sequence = iter([(reward, button)] * 2 + [("hub", []), ("".join(w["text"] for w in foil), foil)]
                            + [("hub", [])] * 3)

            def read(_):
                s.text, s.rows = next(sequence)

            s.read.side_effect = read
            if risk:
                with self.assertRaises(RuntimeError):
                    s.settle((100, 200))
                s.stable_hub_balance.assert_not_called()
                self.assertNotIn("reveal_symbol", s.settlement_trace["waits"])
            else:
                self.assertEqual(s.settle((100, 200)), (100, 4400))
                self.assertEqual(list(sequence), [])
                self.assertEqual(s.settlement_trace["waits"]["reveal_symbol"], 1)
                self.assertEqual(s.settlement_trace["waits"]["return_candidate"], 3)
            self.assertEqual([c.args[-1] for c in s.tap.call_args_list], ["result", "reward"])

    def test_reward_continue_retry_only_on_same_receipt(self):
        for timer, retries in [("23:030",1),("23:031",0)]:
            self.s.tap.reset_mock()
            self.s.text="比赛结果你的用时00:23:030时间"
            self.s.rows=[dict(text="继续",confidence=.98,box=[1000,630,100,40])]
            self.s.match=lambda name,*args: (1052,651 if self.s.read.call_count==1 else 648) if name in ("reward","go") else None
            self.s.read.reset_mock()
            def reward(delay):
                self.s.text="比赛奖励你的用时00:"+timer+"单人奖励总金币继续"
            self.s.read.side_effect=reward
            with self.assertRaisesRegex(RuntimeError,"settlement not confirmed"):
                self.s.settle((100,200))
            self.assertEqual([c.args[-1] for c in self.s.tap.call_args_list],
                             ["result"]+["reward","reward_continue_retry"]*retries)

    def test_reward_waits_for_motion_and_rejoins_split_clock_in_header(self):
        from ma9_agent.daily_loot import reward_time
        rows = [dict(text=t, confidence=.99, box=[x, y, w, h]) for t,x,y,w,h in (
            ("你的用时",244,115,90,27), ("比赛奖励",281,50,163,54),
            ("01:25:234",350,114,133,28), ("继续",1024,635,57,32))]
        t="你的用时比赛奖励01:25:234总金币继续"
        self.assertEqual(reward_time(t, rows), "01:25.234")
        self.assertIsNone(reward_time("你的用时01:25:233", rows))
        self.s.text="比赛结果你的用时01:25:234时间"
        self.s.rows=rows
        self.s.match=lambda name,*args:(1052,654 if self.s.read.call_count==1 else 648) if name in ("reward","go") else None
        steps=[]
        self.s.tap.side_effect=lambda x,y,why:steps.append((self.s.read.call_count,y,why))
        self.s.read.side_effect=lambda delay:setattr(self.s, "text", t)
        with self.assertRaisesRegex(RuntimeError,"settlement not confirmed"):
            self.s.settle((100,200))
        self.assertEqual(steps[1:], [(3,648,"reward"),(6,648,"reward_continue_retry")])

    def test_selection_ignores_saved_race_limit_and_returns_verified_car(self):
        s = self.s
        s.navigate = s.guard = s.garage = Mock()
        s.hub = Mock(return_value=True)
        s.amounts = Mock(return_value=(26939, 22501125))
        s.choose = Mock(return_value="ktm")
        s.verify = Mock(return_value=8)
        s.car_detail = dict(vehicle_title="KTM X-BOW GTX", grade="D", rating=1738)
        s.drive = Mock()
        s.settle = Mock()
        for saved in (-1, 1, 10):
            args = SimpleNamespace(mode="select", rounds=saved)
            self.assertTrue(s.loop(args))
            s.verify.assert_called_once_with("ktm", (26939, 22501125))
            s.verify.reset_mock()
            self.assertEqual(args.loot_selection,
                             dict(car="KTM X-BOW GTX", fuel=8, tickets=0, blue=26939, coins=22501125))
            s.drive.assert_not_called()
            s.settle.assert_not_called()

    def test_stop_on_uncertain_race(self):
        self.s.navigate=self.s.guard=self.s.garage=self.s.verify=Mock()
        self.s.hub=Mock(return_value=True)
        self.s.amounts=Mock(return_value=(100,10000))
        self.s.choose=Mock(return_value="ds")
        self.s.drive=Mock(return_value=False)
        self.s.settle=Mock()
        with self.assertRaisesRegex(RuntimeError,"race uncertain"):
            self.s.loop(SimpleNamespace(track="喧闹铁路",mode="race",rounds=3))
        self.s.drive.assert_called_once()
        self.s.settle.assert_not_called()

    def test_stick_until_last_fuel(self):
        s = self.s
        s.navigate=s.guard=s.garage=Mock()
        s.hub=Mock(return_value=True)
        s.amounts=Mock(side_effect=[(3,0),(3,0),(3,0),(3,4200),(3,8400)])
        s.choose=Mock(side_effect=lambda order: order[0])
        s.verify=Mock(side_effect=[2,1,4])
        s.drive=Mock(return_value=True)
        s.settle=Mock(side_effect=[(3,4200),(3,8400),(3,12600)])
        self.assertTrue(s.loop(SimpleNamespace(track="喧闹铁路",mode="race",rounds=3)))
        self.assertEqual([c.args[0] for c in s.verify.call_args_list],["ktm","ktm","leaf"])
        self.assertEqual(s.record.call_args.kwargs["coins"],12600)

    def test_continuous_through_101_races_then_stop(self):
        s = self.s
        s.navigate=s.guard=s.garage=Mock()
        s.hub=Mock(return_value=True)
        s.amounts=Mock(side_effect=[(3,0)]*2+[(3,n*4200) for n in range(102)])
        s.choose=Mock(return_value="ktm")
        s.verify=Mock(return_value=1)
        s.drive=Mock(side_effect=[True]*101+[False])
        s.settle=Mock(side_effect=[(3,n*4200) for n in range(1,102)])
        with self.assertRaisesRegex(RuntimeError, "race uncertain"):
            s.loop(SimpleNamespace(track="喧闹铁路",mode="race",rounds=-1,cars=["ktm"]))
        self.assertEqual(s.settle.call_count,101)
        self.assertEqual(s.drive.call_count,102)

    def test_china_day_shared_between_loot_and_credits_on_foreign_hosts(self):
        from datetime import date, datetime, timedelta, timezone
        from ma9_agent import daily_loot as loot, daily_credits as credits
        # 00:15 in Tokyo is still 23:15 the previous day in the CN game.
        instant = datetime(2026,12,22,0,15,tzinfo=timezone(timedelta(hours=9)))
        with patch.object(loot, "datetime") as clock:
            clock.now.side_effect = lambda zone: instant.astimezone(zone)
            progress = loot.LootRunProgress(2)
            progress.observe_hub((30, 4000))
            self.assertEqual(progress.day, date(2026,12,21))
            self.assertEqual(credits.game_day(), "2026-12-21")
            progress.begin()
            instant += timedelta(minutes=45)
            self.assertEqual(credits.game_day(), "2026-12-22")
            progress.confirm((30,8200), (30,8200))
            self.assertEqual(progress.settled, 1)
            with self.assertRaisesRegex(RuntimeError, "日期"):
                progress.begin()
            self.assertFalse(progress.in_flight)
            self.s.session_day = progress.day
            with self.assertRaisesRegex(RuntimeError, "日期"):
                self.s.start_race()
            self.s.tap.assert_not_called()

    def test_finite_loot_rechecks_day_after_selection_and_before_start(self):
        from datetime import date, timedelta
        s = self.s
        s.navigate = s.guard = s.garage = Mock()
        s.hub = Mock(return_value=True)
        s.amounts = Mock(return_value=(3, 0))
        s.choose = Mock(return_value="ktm")
        s.drive = Mock()
        day = date(2026,12,21)
        with patch("ma9_agent.daily_loot.game_date", return_value=day) as today:
            def verify(*_):
                today.return_value = day + timedelta(days=1)
                return 2
            s.verify = verify
            with self.assertRaisesRegex(RuntimeError, "日期"):
                s.loop(SimpleNamespace(track="喧闹铁路", mode="race", rounds=2))
        s.drive.assert_not_called()
        s.tap.assert_not_called()

    def test_continuous_rollover_no_start(self):
        from datetime import date
        s=self.s
        s.navigate=s.guard=Mock()
        s.hub=Mock(return_value=True)
        s.amounts=Mock(return_value=(3,200))
        s.garage=Mock()
        with self.assertRaisesRegex(RuntimeError, "日期"):
            s.loop(SimpleNamespace(track="喧闹铁路",mode="race",rounds=-1,day=date.min))
        s.garage.assert_not_called()

    def test_queue_deadline_stops_before_tap_and_never_cuts_settlement(self):
        from ma9_agent.daily_loot import LootLimitReached
        s = self.s
        s.start_deadline = 0
        with self.assertRaises(LootLimitReached):
            s.start_race()
        s.tap.assert_not_called()
        s.navigate = s.guard = s.garage = Mock()
        s.hub = Mock(return_value=True)
        s.amounts = Mock(return_value=(3, 0))
        s.choose = Mock(return_value="ktm")
        s.verify = Mock(return_value=2)
        def finish(strategy):
            s.start_deadline = 0
            return True
        s.drive = Mock(side_effect=finish)
        s.settle = Mock(return_value=(3, 4200))
        with self.assertRaises(LootLimitReached):
            s.loop(SimpleNamespace(track="喧闹铁路", mode="race", rounds=3))
        s.settle.assert_called_once()
        s.drive.assert_called_once()

    def test_queue_cooldown_skip_requires_our_own_fuel_history(self):
        from ma9_agent.daily_loot import LootLimitReached
        s = self.s
        s.skip_cooldown = True
        s.drained = {"ktm"}
        s.guard = Mock()
        s.garage_visible = Mock(return_value=True)
        s.match = Mock(return_value=(790,529))
        s.card_ready = Mock(return_value=False)
        with self.assertRaises(LootLimitReached):
            s.scan_cards(["ktm"], True)
        s.tap.assert_not_called()
        s.read.assert_not_called()

    def test_refill_wait_no_reset_or_payment(self):
        from ma9_agent.daily_loot import game_date
        s=self.s
        s.drained={"ktm"}
        s.session_day=game_date()
        s.guard=Mock()
        s.garage_visible=Mock(return_value=True)
        s.match=Mock(return_value=(790,529))
        s.card_ready=Mock(side_effect=[False,True,True])
        s.reset_garage=Mock()
        self.assertEqual(s.scan_cards(["ktm"],True),"ktm")
        s.reset_garage.assert_not_called()
        s.read.assert_any_call(60)
        s.tap.assert_called_once_with(590,529,"select ktm")

    def test_tape_is_not_complete_until_return(self):
        from ma9_agent.training_tape import TrainingTape
        s=self.s
        s.log=Path("sample")
        strategy=s.strategy("喧闹铁路")
        s.summary=dict(status="finished_race",race_started=True,stop_reason="screen:result")
        s.car_detail=dict(vehicle_title="NISSAN LEAF NISMO RC",rating=2101)
        s.fuel_detail=dict(fuel_cur=5,fuel_max=6)
        s.race_time="00:24.316"
        for after in (None,(100,14200)):
            s.tape=TrainingTape(strategy,keep_images=False)
            s.tape.rows=[{}]
            s.tape.save=Mock(return_value="training_tapes/batches-v3/sample.zip")
            s.store_tape(1,strategy,(100,10000),after,s.start)
            meta=s.tape.metadata(*s.tape.save.call_args.args[2:5])
            self.assertEqual(meta["complete"],after is not None)
            self.assertEqual(meta["settings"]["event_id"],2)
            self.assertEqual(meta["track"]["method"],"manual")
            self.assertEqual(meta["result"]["race_time"],"00:24.316")
            self.assertEqual(meta["settings"]["coins_earned"],4200 if after else None)

    def test_tape_records_bytes_loaded_before_the_race(self):
        from hashlib import sha256
        from ma9_agent.training_tape import TrainingTape
        s = self.s
        s.prepare_tracks()
        expected = sha256(s.track_file.read_bytes()).hexdigest()
        strategy = s.catalogue.get("大桥海湾", "喧闹铁路", allowed_statuses=None, allow_leaf_fallback=False)
        s.summary = dict(status="finished_race", race_started=True, stop_reason="screen:result")
        s.car_detail, s.fuel_detail = dict(vehicle_title="sample", rating=2100), dict(fuel_cur=4, fuel_max=5)
        s.race_time = "00:28.001"
        s.tape = TrainingTape(strategy, keep_images=False)
        s.tape.rows = [{}]
        s.tape.save = Mock(return_value="training_tapes/batches-v3/sample.zip")
        s.track_file = Mock()
        s.track_file.read_bytes.return_value = b"updated after loading"
        s.store_tape(1, strategy, (100, 10000), (100, 14000), s.start)
        s.track_file.read_bytes.assert_not_called()
        self.assertEqual(s.tape.settings["strategy_file_sha256"], expected)

    def test_rail_isolation(self):
        from ma9_agent.daily_loot import rail_left31
        a=self.s.strategy("喧闹铁路")
        b=rail_left31(a)
        self.assertEqual(a["status"],"verified_live")
        self.assertEqual(b["status"],"scouted")
        self.assertEqual(a["actions"][2]["progress_gte"],28)
        self.assertEqual(b["actions"][2]["progress_gte"],31)
        b["actions"][2]["progress_gte"]=28
        self.assertEqual(a["actions"],b["actions"])
        with self.assertRaises(RuntimeError):
            rail_left31(dict(a,event_id=3))

    def test_time_reward_fallback(self):
        self.s.race_time=None
        self.s.observe_time("你的用时00:00:000")
        self.s.observe_time("你的用时00:24:409")
        self.s.observe_time("你的用时00:25.999")
        self.assertEqual(self.s.race_time,"00:24.409")
        self.s.record.assert_called_once()

    def test_late_payout_retries_reads_only(self):
        s=self.s
        s.guard=Mock()
        s.hub=Mock(return_value=True)
        s.amounts=Mock(side_effect=[(8,20), RuntimeError("balance not readable"),(8,4220),(8,4220)])
        self.assertEqual(s.stable_hub_balance((8,20)),(8,4220))
        s.tap.assert_not_called()

    def test_syncing_hub_never_commits_an_intermediate_balance(self):
        s = self.s
        s.guard = Mock()
        s.hub = Mock(return_value=True)
        s.text = "同步中"
        pages = iter(["同步中", "同步中", "每日车辆战利品", "每日车辆战利品"])
        s.read.side_effect = lambda *_: setattr(s, "text", next(pages))
        s.amounts = Mock(side_effect=lambda: (8, 1000 if s.text == "同步中" else 4220))
        self.assertEqual(s.stable_hub_balance((8, 20)), (8, 4220))
        self.assertEqual(s.read.call_count, 4)
        s.tap.assert_not_called()

    def test_quick_receipt_includes_ocr_time_only_on_early_reads(self):
        s = self.s
        s._fast_receipt = True
        with patch("ma9_agent.daily_loot.time.monotonic", return_value=1.0):
            s.captured_at = .50
            s.read_settlement()
            s.read.assert_called_with(.05)
            s.captured_at = 1.0
            s.read_settlement()
            s.read.assert_called_with(.15)
            s._fast_receipt = False
            s.read_settlement()
            s.read.assert_called_with(.6)

    def test_balance_veto(self):
        s=self.s
        s.guard=Mock()
        s.hub=Mock(return_value=True)
        for amount in [(7,4220),(8,19),(8,30000)]:
            s.amounts=Mock(return_value=amount)
            with self.assertRaises(RuntimeError):
                s.stable_hub_balance((8,20))
        s.tap.assert_not_called()

    def test_unstable_hub_never_drives(self):
        s=self.s
        s.guard=s.navigate=Mock()
        s.hub=Mock(return_value=True)
        s.amounts=Mock(side_effect=[(8,i) for i in range(7)])
        with self.assertRaisesRegex(RuntimeError,"unstable hub"):
            s.loop(SimpleNamespace(mode="race"))
        s.tap.assert_not_called()

    def test_left_edge_requires_margin_and_both_borders(self):
        s=self.s
        s.frame[210:405,96]=230
        self.assertFalse(s.left_edge())
        s.frame[450:645,96]=230
        self.assertTrue(s.left_edge())
        s.frame[240:340,50:80]=255
        self.assertFalse(s.left_edge())

    @patch("ma9_agent.daily_loot.touch_swipe",return_value=True)
    def test_reset_requires_stable_edge(self,swipe):
        s=self.s
        s.guard=s.check=Mock()
        s.garage_visible=Mock(return_value=True)
        s.left_edge=Mock(side_effect=[True,False,True,True])
        s.reset_garage()
        self.assertEqual(swipe.call_count,2)
        for call in swipe.call_args_list:
            self.assertLess(call.args[1][0],call.args[2][0])
        s.tap.assert_not_called()

    @patch("ma9_agent.daily_loot.touch_swipe",return_value=True)
    def test_reset_budget(self,swipe):
        s=self.s
        s.guard=s.check=Mock()
        s.garage_visible=Mock(return_value=True)
        s.left_edge=Mock(return_value=False)
        with self.assertRaisesRegex(RuntimeError,"garage_reset_unverified"):
            s.choose(["leaf"])
        self.assertEqual(swipe.call_count,2)  # Two stationary swipes stop an unproductive reset.
        s.tap.assert_not_called()

    @patch("ma9_agent.daily_loot.touch_swipe",return_value=True)
    def test_reset_lost_page(self,swipe):
        s=self.s
        s.guard=s.check=Mock()
        s.garage_visible=Mock(side_effect=[True,True,True,False])
        with self.assertRaisesRegex(RuntimeError,"garage lost"):
            s.choose(["leaf"])
        swipe.assert_called_once()
        s.tap.assert_not_called()

    @patch("ma9_agent.daily_loot.touch_swipe")
    def test_auto_position_after_first_entry(self,swipe):
        s=self.s
        s.guard=s.check=s.wait_for_garage=Mock()
        s.reset_garage=Mock()
        s.garage_visible=Mock(return_value=True)
        s.match=Mock(return_value=(792,529))
        s.frame[624:657,402:501]=(0,220,180)
        s.frame[451:460,418:494]=(30,220,250)
        for _ in range(3):
            self.assertEqual(s.choose(["leaf","zl1"]),"leaf")
        s.reset_garage.assert_called_once()
        swipe.assert_not_called()
        self.assertEqual(s.tap.call_count,3)

    @patch("ma9_agent.daily_loot.read_balances")
    def test_fresh_rotation_can_use_only_a_verified_visible_first_choice(self, wallet):
        s = self.s
        s.text = "车辆选择"
        s.slot_balance = wallet.return_value = (1234, 50000)
        s.guard = s.check = s.wait_for_garage = Mock()
        s.reset_garage = Mock()
        s.garage_visible = Mock(return_value=True)
        s.scan_cards = Mock(return_value="scan")
        s.frame[624:657,402:501] = (0,220,180)
        s.frame[451:460,418:494] = (30,220,250)
        s.match = Mock(side_effect=[(792,529), (793,529)])
        s.zero_detail_marks = Mock(side_effect=[(False,False), (True,False), (True,True)])
        self.assertEqual(s.choose(["leaf","zl1"]), "leaf")
        self.assertEqual(s.zero_detail_marks.call_count, 3)
        self.assertFalse(s.read.call_args.kwargs.get("visual_only"))
        s.tap.assert_called_once_with(593,529,"select leaf")
        s.reset_garage.assert_not_called()
        self.assertEqual(wallet.call_count, 2)
        s.tap.reset_mock()
        for matches in ([None], [(300,529)], [(792,529), None], [(792,529), (780,529)],
                        [(792,529), (792,529)]):
            s.garage_initialized = False
            s.match = Mock(side_effect=matches)
            if matches[-1] == (792,529):
                s.frame[624:657,402:501] = 0
            self.assertEqual(s.choose(["leaf","zl1"]), "scan")
            s.reset_garage.assert_called_once()
            s.reset_garage.reset_mock()
            s.tap.assert_not_called()

    @patch("ma9_agent.daily_loot.read_balances")
    def test_visible_car_neither_bypasses_veto_nor_swallows_balance_change(self, wallet):
        s = self.s
        s.text = "车辆选择"
        s.slot_balance = (1234, 50000)
        s.guard = s.check = s.wait_for_garage = Mock()
        s.reset_garage = Mock()
        s.garage_visible = s.card_ready = Mock(return_value=True)
        s.match = Mock(return_value=(792,529))
        wallet.side_effect = [s.slot_balance, (1233, 50000)]
        with self.assertRaisesRegex(RuntimeError, "garage_reset_unverified"):
            s.choose(["leaf"])
        s.rows = [dict(text="确认消费", confidence=.98, box=[430,320,150,45])]
        with self.assertRaisesRegex(RuntimeError, "garage_reset_unverified"):
            s.choose(["leaf"])
        s.tap.assert_not_called()
        s.reset_garage.assert_not_called()

    def test_detail_highlight_and_slow_ocr_are_wait_signals_only(self):
        s = self.s
        s.garage_visible = s.card_ready = Mock(return_value=True)
        s.guard = Mock()
        s.match = Mock(return_value=(792,529))
        s.zero_detail_marks = Mock(return_value=(True, True))
        for h in (720,802):
            s.frame = np.zeros((h,1280,3), np.uint8)
            s.tap.reset_mock()
            s.read.reset_mock()
            def sample(delay, *, visual_only=False):
                if visual_only:
                    s.frame[h-85:h-55,1000:1120] = 255 if s.read.call_count <= 3 else 0
            s.read.side_effect = sample
            self.assertTrue(s._open_ready_card("leaf",(792,529),0,True))
            self.assertEqual([bool(c.kwargs.get("visual_only")) for c in s.read.call_args_list],
                             [False,True,True,True,False])
            s.tap.assert_called_once_with(592,529,"select leaf")
        with patch("ma9_agent.daily_loot.time.monotonic", return_value=1.0):
            s.captured_at = .05
            s.read_settlement()
            s.read.assert_called_with(.16)
            s.tape_mode = "daily_cup"
            s.read_settlement()
            s.read.assert_called_with(.6)

    @patch("ma9_agent.daily_loot.touch_swipe")
    def test_moving_cards_never_tapped(self,swipe):
        s=self.s
        s.guard=s.check=s.wait_for_garage=Mock()
        s.garage_initialized=True
        s.garage_visible=Mock(return_value=True)
        s.match=Mock(side_effect=[(792,529),(800,529)]*12)
        s.frame[624:657,402:501]=(0,220,180)
        s.frame[451:460,418:494]=(30,220,250)
        with self.assertRaisesRegex(RuntimeError,"no preferred car"):
            s.choose(["leaf"])
        swipe.assert_not_called()
        s.tap.assert_not_called()

    def test_priority_and_stars(self):
        from ma9_agent.daily_loot import PRIORITY
        self.assertEqual(PRIORITY,("ktm","leaf","zl1","ds"))
        s=self.s
        s.frame[624:657,402:501]=(0,220,180)
        for car in PRIORITY:
            self.assertEqual(s.card_ready(car,(792,529)),car in ("ds","zl1"))
        for i,x in enumerate((181,205,228,252)):
            s.frame[92:101,x-4:x+5]=(35,225,240)
            s.frame[451:460,421+i*20:430+i*20]=(35,225,240)
            self.assertEqual(s.verified_stars("ktm"),i==2)
            self.assertEqual(s.verified_stars("leaf"),i==3)
            self.assertEqual(s.card_ready("leaf",(792,529)),i==3)
            self.assertEqual(s.card_ready("ktm",(792,529)),i>=2)
        s.frame[624:657,402:501]=0
        for car in PRIORITY:
            self.assertFalse(s.card_ready(car,(792,529)))

    @patch("ma9_agent.daily_loot.touch_swipe",return_value=True)
    def test_lower_priority_visible_first(self,swipe):
        from ma9_agent.daily_loot import PRIORITY
        s=self.s
        s.guard=s.check=s.wait_for_garage=s.reset_garage=Mock()
        s.garage_visible=Mock(return_value=True)
        s.match=lambda c,*args: (792,529) if c==("ds" if not swipe.called else "leaf") else None
        s.card_ready=lambda car,pos:True
        self.assertEqual(s.choose(PRIORITY),"leaf")
        swipe.assert_called_once()
        s.tap.assert_called_once()

    @patch("ma9_agent.daily_loot.touch_swipe",return_value=True)
    def test_only_ds_in_garage(self,swipe):
        from ma9_agent.daily_loot import PRIORITY
        s=self.s
        s.guard=s.check=s.wait_for_garage=s.reset_garage=Mock()
        s.garage_visible=Mock(return_value=True)
        s.match=lambda c,*args: (792,529) if c=="ds" and swipe.call_count in (0,2) else None
        s.card_ready=lambda car,pos:True
        self.assertEqual(s.choose(PRIORITY),"ds")
        self.assertEqual(swipe.call_count,2)
        s.tap.assert_called_once()

    @patch("ma9_agent.daily_loot.touch_swipe",return_value=True)
    def test_non_full_ktm_leaf_skipped(self,swipe):
        from ma9_agent.daily_loot import PRIORITY
        s=self.s
        s.guard=s.check=s.wait_for_garage=s.reset_garage=Mock()
        s.garage_visible=Mock(return_value=True)
        s.match=lambda *args:(792,529)
        s.frame[624:657,402:501]=(0,220,180)
        self.assertEqual(s.choose(PRIORITY),"zl1")
        swipe.assert_not_called()
        s.tap.assert_called_once()

    def test_reset_badge_needs_two_clean_frames(self):
        s=self.s
        s.text="车辆选择选择参与此赛事的车辆。"
        s.rows=[dict(text="￥",confidence=.196872,box=[937,91,29,28])]
        s.left_edge=s.garage_visible=Mock(return_value=True)
        with self.assertRaisesRegex(RuntimeError,"popup guard"):
            s.guard_after_reset()
        s.tap.assert_not_called()
        s.read.reset_mock()
        s.read.side_effect=lambda delay:setattr(s,"rows",[])
        s.guard_after_reset()
        self.assertEqual(s.read.call_count,2)
        s.tap.assert_not_called()

    def test_loading_only_accelerates_the_next_fresh_frame_and_never_counts_hud(self):
        s = self.s
        s.prepare_tracks()
        s.week_hint = None
        s.check = Mock()
        def run(views):
            delays = []
            count = iter(views)
            def capture(delay):
                delays.append(delay)
                title, on_hud = next(count)
                s.frame = np.zeros((802, 1280, 3), np.uint8)
                s.frame[0, 0, 0] = int(on_hud)
                s.rows = [dict(text=title, confidence=.98)] if title else []
                s.text = title
                s.captured_at = 200 + sum(delays) + .12 * len(delays)
            s.read.side_effect = capture
            hud = lambda f, **_: SimpleNamespace(alive=bool(f[0, 0, 0]))
            with patch("ma9_agent.td_hud_reader.is_race_hud_alive", side_effect=hud), \
                    patch("ma9_agent.daily_loot.time.monotonic", return_value=200):
                doc = s.loading_map()
            self.assertNotIn("喧闹铁路", str(s.loading_probe))
            self.assertNotIn("城市绿洲", str(s.loading_probe))
            return doc, delays, s.loading_probe

        label = ("喧闹铁路", False)
        end = ("喧闹铁路", True)
        doc, delays, probe = run([("", False), label, label])
        self.assertEqual(doc["event_id"], 2)
        self.assertEqual(delays, [.22, .22, .08])
        self.assertEqual((probe["first_exact_read"], probe["last_exact_read"]), (2, 3))
        self.assertEqual((probe["first_exact_ms"], probe["follow_ms"], probe["follow"]), (680, 200, "same"))
        for following, status in ((end, "race_hud"), (("",False), "blank"),
                                  (("城市绿洲",False), "different"), (("正在加载",False), "unmatched")):
            doc, delays, probe = run([label, following, end])
            self.assertIsNone(doc)
            self.assertEqual(delays[:2], [.22, .08])
            self.assertEqual(probe["follow"], status)
            self.assertEqual(probe["exit"], "race_hud")
            if status == "blank":
                self.assertEqual(delays[-1], .22)
        doc, _, probe = run([end])
        self.assertIsNone(doc)
        self.assertIsNone(probe["first_exact_read"])
        self.assertIsNone(probe["follow"])
        self.assertEqual(probe["exact"], 0)
        s.tap.assert_not_called()
        s.save.assert_not_called()

    def test_loading_pair_capture_catches_brief_banner_under_slow_ocr(self):
        # Simulate Y700: banner visible t=[0.12s..0.45s], OCR takes 0.44s per frame.
        # Capturing sequential fresh frames 0.09s apart before OCR preserves two independent reads.
        from ma9_agent.daily_loot import Loot
        s = Loot(None, ROOT, ROOT)
        s.prepare_tracks()
        s.week_hint = None
        s.check = Mock()
        s.record = Mock()
        s.save = Mock()

        def run_timeline(banner_window, *, interrupt_at=None, hud_at=0.55, conflict_second=False):
            clock = [100.0]
            captured_times = []
            ocr_calls = []

            def fake_sleep(_ctx, delay):
                clock[0] += delay

            def fake_capture(_ctx):
                t = clock[0] - 100.0
                captured_times.append(round(t, 3))
                frame = np.zeros((802, 1280, 3), np.uint8)
                # Encode capture timestamp (ms) in top-left pixel for deterministic replay
                ms = min(65000, max(0, int(round(t * 1000))))
                frame[0, 0, 0] = ms & 0xFF
                frame[0, 0, 1] = (ms >> 8) & 0xFF
                frame[0, 0, 2] = 1 if t >= hud_at else 0
                return frame

            def fake_ocr(_ctx, frame, _roi):
                ms = int(frame[0, 0, 0]) | (int(frame[0, 0, 1]) << 8)
                t = ms / 1000.0
                ocr_calls.append(round(t, 3))
                clock[0] += 0.44  # Simulate slow 440ms on-device PP-OCRv5
                if interrupt_at is not None and abs(t - interrupt_at) < 0.05:
                    return [{"text": "确认购买", "confidence": 0.99}]
                lo, hi = banner_window
                if lo <= t <= hi:
                    if conflict_second and len(ocr_calls) == 2:
                        return [{"text": "城市绿洲", "confidence": 0.98}]
                    return [{"text": "明珠港口", "confidence": 0.98}, {"text": "东方巴黎", "confidence": 0.99}]
                return [{"text": "正在载入", "confidence": 0.95}]

            s.reader = SimpleNamespace(capture=fake_capture, read=fake_ocr)
            hud = lambda f, **_: SimpleNamespace(alive=bool(f[0, 0, 2]))
            with patch("ma9_agent.daily_loot.wait_or_stop", side_effect=fake_sleep), \
                    patch("ma9_agent.daily_loot.time.monotonic", side_effect=lambda: clock[0]), \
                    patch("ma9_agent.td_hud_reader.is_race_hud_alive", side_effect=hud):
                return s.loading_map(), captured_times, ocr_calls, dict(s.loading_probe)

        # 1. Brief banner [0.12..0.45]: c1@0.16 + c2@0.25 both match -> exact_pair with 2 OCRs!
        doc, caps, ocrs, probe = run_timeline((0.12, 0.45))
        self.assertEqual(doc["track"], "东方巴黎")
        self.assertEqual(probe["exit"], "exact_pair")
        self.assertEqual(probe["first_exact_ms"], 160)
        self.assertEqual(probe["follow_ms"], 90)
        self.assertEqual(len(ocrs), 2)
        self.assertEqual(caps, [0.16, 0.25, 0.34])

        # 2. Delayed banner [0.22..0.45]: c1@0.16 unmatched, c2@0.25 + c3@0.34 match!
        doc, caps, ocrs, probe = run_timeline((0.22, 0.45))
        self.assertEqual(doc["track"], "东方巴黎")
        self.assertEqual(probe["exit"], "exact_pair")
        self.assertEqual((probe["first_exact_read"], probe["last_exact_read"]), (2, 3))
        self.assertEqual(probe["follow_ms"], 90)

        # 3. Single-frame banner [0.12..0.20]: only c1 matches, c2/c3 miss -> MUST NOT accept!
        doc, _, _, probe = run_timeline((0.12, 0.20))
        self.assertIsNone(doc)
        self.assertEqual(probe["exact"], 1)
        self.assertEqual(probe["exit"], "race_hud")

        # 4. Conflicting track on second frame -> MUST NOT accept!
        doc, _, _, probe = run_timeline((0.12, 0.45), conflict_second=True)
        self.assertIsNone(doc)
        self.assertEqual(probe["follow"], "different")

        # 5. Purchase interruption on second buffered frame -> MUST raise immediately!
        with self.assertRaisesRegex(RuntimeError, "loading interrupted"):
            run_timeline((0.12, 0.45), interrupt_at=0.25)

        s.save.assert_not_called()

    def test_loading_burst_freezes_recycled_pixels_and_rechecks_prompts(self):
        from ma9_agent import huawei_overlay as hms
        from ma9_agent.daily_loot import Loot
        shared = np.zeros((802,1280,3), np.uint8)
        for mode in ("recycle", "hms", "guide", "stall", "too_fast", "stop"):
            s = Loot(None, ROOT, ROOT)
            s.prepare_tracks()
            s.week_hint = None
            s.tap = Mock()
            s.record = Mock()
            s.save = Mock()
            s.dismiss_huawei = Mock()
            s.race_guide = Mock()
            ts=[100.]
            caps=[]; reads=[]
            def wait(ctx, seconds):
                if mode!="too_fast":
                    ts[0]+=seconds
            def check():
                if mode=="stop" and len(reads)==1:
                    raise RuntimeError("stop")
            def capture(ctx):
                caps.append(ts[0])
                shared[0,0,0]=len(caps)
                return shared
            def ocr(ctx, f, roi):
                i = int(f[0,0,0])
                reads.append(i)
                if mode=="stall":
                    ts[0]+=26
                key="东方巴黎"
                if i==1 and mode in ("hms","guide"):
                    key=hms.LABEL if mode=="hms" else "新游戏机制"
                elif i>=4 and mode in ("hms","guide"):
                    key="确认购买"
                elif i==3 and mode=="recycle":
                    key="城市绿洲"
                return [dict(text=key,confidence=.99)]
            s.check=check
            s.reader=SimpleNamespace(capture=capture,read=ocr)
            with patch("ma9_agent.daily_loot.wait_or_stop", side_effect=wait), \
                    patch("ma9_agent.daily_loot.time.monotonic",side_effect=lambda:ts[0]), \
                    patch("ma9_agent.td_hud_reader.is_race_hud_alive",return_value=SimpleNamespace(alive=False)):
                if mode in ("guide","hms","stop"):
                    with self.assertRaisesRegex(RuntimeError, "stop" if mode=="stop" else "loading interrupted"):
                        s.loading_map()
                    self.assertEqual(reads,[1] if mode=="stop" else [1,4])
                elif mode=="recycle":
                    self.assertEqual(s.loading_map()["track"],"东方巴黎")
                    self.assertEqual(reads,[1,2])
                else:
                    self.assertIsNone(s.loading_map())
                    self.assertEqual(s.loading_probe["exit"], "timeout" if mode=="stall" else "capture_interval")
            s.dismiss_huawei.assert_not_called()
            s.race_guide.assert_not_called()
            s.tap.assert_not_called()

    def test_loading_requires_two_consistent_exact_reads(self):
        s=self.s
        s.prepare_tracks()
        s.trial=False
        s.last_map=None
        s.map_misses=0
        def frames(*groups):
            data=iter(groups)
            def read(delay):
                titles=next(data)
                s.text="".join(titles)
                s.rows=[dict(text=t,confidence=.96) for t in titles]
            s.read.side_effect=read
        frames(["樱花城堡"],["喧闹铁路","樱花城堡"],["喧闹铁路"],["RAILROAD BUSTLE"])
        self.assertEqual(s.bind_map(None)["event_id"],2)
        self.assertEqual(s.read.call_count,4)
        self.assertEqual(s.loading_probe["exit"], "exact_pair")
        self.assertEqual(s.loading_probe["reads"], 4)
        self.assertEqual(s.loading_probe["ambiguous"], 1)
        self.assertNotIn("樱花城堡", str(s.loading_probe))
        frames(["偏僻小道"],["偏僻小道"])
        self.assertIsNone(s.bind_map(None))
        self.assertTrue(s.map_conflict)
        s.last_map=None
        frames(["偏僻小道"],["偏僻小道"])
        self.assertEqual(s.bind_map(None)["track"],"偏僻小道")
        s.last_map=None
        frames(["樱花城堡"],["樱花城堡"])
        self.assertEqual(s.bind_map(None)["track"],"樱花城堡")
        self.assertEqual(s.bound_map["track"],"樱花城堡")
        self.assertFalse(s.map_conflict)
        self.assertFalse(s.usable_track({"status": "scouted", "actions": []}))
        self.assertFalse(s.usable_track({"status": "disabled", "actions": [{"action": "nitro_sw"}]}))
        s.read.side_effect=None
        s.rows=[]
        s.text=""
        for n in (1,2):
            self.assertIsNone(s.bind_map(None))
            self.assertEqual(s.map_misses,n)
            self.assertEqual(s.loading_probe["exit"], "read_limit")
            self.assertEqual(s.loading_probe["exact"], 0)
            self.assertIsNone(s.bound_map["event_id"])
        s.tap.assert_not_called()

    def test_weekly_schedule_crosschecks_but_never_forces_a_track(self):
        from ma9_agent.daily_loot import LOOT_WEEK
        from datetime import date,timedelta
        s=self.s
        s.prepare_tracks()
        s.trial=False
        s.map_misses=0
        for i,name in enumerate("喧闹铁路 信仰之跃 东方巴黎 跌宕之路 国王的复兴 高原峡谷 铁道迷".split()):
            day=date(2026,12,14)+timedelta(days=i)
            s.week_hint=LOOT_WEEK[day.weekday()]
            self.assertEqual(s.week_hint[1],name)
            s.last_map=None
            levels=iter([.98,.70])
            def read(delay):
                s.rows=[dict(text=name,confidence=next(levels))]
                s.text=name
            s.read.side_effect=read
            doc=s.bind_map(None)
            self.assertTrue(s.schedule_match)
            self.assertEqual(s.map_source,"loading_ocr_weekly")
            self.assertEqual(s.loading_probe["exit"], "exact_then_fade")
            self.assertEqual(s.loading_probe["weak_hint"], 1)
            self.assertIsNotNone(doc)
            self.assertEqual(doc["track"],name)
        s.read.side_effect=None
        s.rows=[]
        s.last_map=None
        self.assertIsNone(s.bind_map(None))
        self.assertIsNone(s.bound_map["track"])
        s.rows=[dict(text="喧闹铁路",confidence=.98)]
        self.assertEqual(s.bind_map(None)["event_id"],2)
        self.assertFalse(s.schedule_match)

    def test_loading_dispatch_never_reuses_previous_route(self):
        s=self.s
        s.prepare_tracks()
        s.car_detail=dict(vehicle_title="DS AUTOMOBILES DS E TENSE",rating=1900,grade="D")
        s.baseline=s.trial=False
        s.last_map=None
        s.map_misses=0
        s.race_time=None
        s.text=""
        with patch("ma9_agent.td_race_adapter.run_td_strategy_race") as drive:
            drive.return_value.status="finished_race"
            for track in ("喧闹铁路","樱花城堡","偏僻小道",None):
                s.last_map=None
                s.rows=[] if track is None else [dict(text=track,confidence=.98)]
                self.assertTrue(s.drive(None))
                call=drive.call_args
                self.assertEqual(call.kwargs["smart_drive_fallback"],track is None)
                replay = call.kwargs["manual_replay"]
                self.assertEqual(replay is not None, track == "喧闹铁路")
                if replay:
                    self.assertEqual(replay.plan["track"], track)
                if track is None:
                    self.assertIsNone(call.args[1])
                    self.assertIsNone(s.tape.strategy)
                else:
                    self.assertEqual(call.args[1]["track"],track)
        self.assertEqual(s.tap.call_count,4)

    def test_shared_route_scope(self):
        from ma9_agent.loot_replay import LootReplay, matches
        base=self.s.strategy("喧闹铁路")
        car=dict(vehicle_title="KTM X BOW GTX",rating=1738,grade="D")
        self.assertTrue(matches(base,car))
        from ma9_agent.daily_loot import TITLES
        for name in TITLES.values():
            self.assertTrue(matches(base,dict(car,vehicle_title=name)))
        for other in (dict(car,rating=None),dict(car,grade="C"),dict(car,vehicle_title="UNLISTED")):
            self.assertFalse(matches(base,other))
        self.assertTrue(matches(dict(base,status="scouted"),car))
        self.assertTrue(matches(dict(base,status="draft_3d_prior"),car))
        for other in (dict(base,status="disabled"),dict(base,event_id=3),dict(base,track="other")):
            self.assertFalse(matches(other,car))
        a,b=LootReplay(),LootReplay()
        a.gestures[0]["xy"][0]=0
        self.assertNotEqual(a.plan,b.plan)

    def test_paris_shared_replay_requires_real_map_read(self):
        from ma9_agent.loot_replay import daily_replay, PARIS_ROUTE
        s = self.s
        s.prepare_tracks()
        s.car_detail = dict(vehicle_title="KTM X BOW GTX", rating=1738, grade="D")
        s.baseline = s.trial = False
        s.last_map = s.race_time = None
        s.map_misses = 0
        s.text = ""
        s.rows = [dict(text="东方巴黎",confidence=.99)]
        with patch("ma9_agent.td_race_adapter.run_td_strategy_race") as drive:
            drive.return_value.status = "finished_race"
            self.assertTrue(s.drive(None))
            replay = drive.call_args.kwargs["manual_replay"]
            self.assertEqual(s.decision, PARIS_ROUTE)
            self.assertIs(s.tape.strategy, replay.plan)
            self.assertEqual(replay.plan["event_id"],50)
            s.baseline = True
            self.assertTrue(s.drive(None))
            self.assertIsNone(drive.call_args.kwargs["manual_replay"])
        car, plan = s.car_detail, s.bound_map
        for source in ("weekly","manual","unreadable",None):
            self.assertIsNone(daily_replay(plan,car,source))
        for other in (dict(car,grade="A"),dict(car,rating=True),dict(car,rating=None),
                      dict(car,vehicle_title="UNLISTED")):
            self.assertIsNone(daily_replay(plan,other,"loading_ocr"))
        self.assertIsNotNone(daily_replay(dict(plan,status="scouted"),car,"loading_ocr"))
        for other in (dict(plan,status="disabled"),dict(plan,event_id=45),
                      dict(plan,city="其他"),dict(plan,track="其他")):
            self.assertIsNone(daily_replay(other,car,"loading_ocr"))
        replay.gestures[0]["xy"][0] = 0
        self.assertNotEqual(daily_replay(plan,car,"loading_ocr_weekly").gestures,replay.gestures)
        self.assertEqual(len(plan["actions"]),10)

    def test_paris_drift_swipe_overlap_and_all_gestures(self):
        from ma9_agent.loot_replay import LootReplay
        checkpoints = [(0,0),(1941,2),(6741,15),(11091,27),(11941,29),(13399,33),(14049,35),
                       (15299,39),(16949,45),(18599,51),(20249,56),(21149,59),(24849,72),
                       (27249,79),(29249,85),(30349,89),(33574,100)]
        clocks, distances = zip(*checkpoints)
        for tick in (20,50,80,100):
            act = SimpleNamespace(drift_held=False,coords={})
            replay = LootReplay(50)
            ms = 0
            choices = []
            while ms<=33574:
                p = int(np.interp(ms,clocks,distances))
                cmd = replay.step(ms,p,True,act)
                act.drift_held = cmd.drift_cmd=="hold"
                if cmd.route_cmd.startswith("swipe"):
                    choices.append((cmd.route_cmd,act.drift_held))
                    ms += act.swipe_duration_ms
                ms += tick
            self.assertEqual(choices,[("swipe_right",True),("swipe_left",False),("swipe_left",False)])
            self.assertFalse(act.drift_held)
            self.assertEqual(replay.fired,37)
        replay = LootReplay(50)
        replay.step(2000,2,True,act)
        self.assertEqual(replay.step(2400,15,True,act).nitro_cmd,"none")
        self.assertEqual(replay.fired,0)
        self.assertEqual(replay.step(2800,15,False,act).drift_cmd,"release")

    def test_paris_air_cut_and_landing_blue(self):
        import json
        from ma9_agent.loot_replay import LootReplay, PARIS_ROUTE, paris_gestures

        rules = json.loads((ROOT / "data/sources/daily_loot_rules.json").read_text(encoding="utf-8"))
        self.assertEqual(rules["routes"]["50"]["route_id"], PARIS_ROUTE)
        replay = LootReplay(50, rules=rules)
        actions = replay.gestures
        self.assertEqual(actions, paris_gestures())
        self.assertEqual(actions[28:31], [
            dict(op="tap_cut", progress=60, ms=21650, xy=[219, 540], duration_ms=90, anchor_ms=21550),
            dict(op="nitro", progress=63, ms=22350, xy=[1070, 539], anchor_ms=22300),
            dict(op="nitro", progress=64, ms=22800, xy=[1070, 539]),
        ])
        outside = actions[:28] + actions[31:]
        self.assertEqual([(g["op"], g["progress"], g["ms"]) for g in outside], [
            ("nitro", 2, 2191), ("nitro", 2, 2391), ("hold", 15, 6891), ("swipe_right", 27, 11291),
            ("nitro", 29, 12241), ("nitro", 30, 12391), ("nitro", 30, 12592), ("hold", 33, 13499),
            ("nitro", 33, 13603), ("swipe_left", 35, 14249), ("nitro", 36, 14399), ("hold", 39, 15349),
            ("nitro", 39, 15399), ("nitro", 39, 15549), ("nitro", 40, 15699), ("nitro", 40, 15799),
            ("nitro", 41, 15949), ("hold", 45, 16949), ("nitro", 45, 17149), ("hold", 47, 17549),
            ("nitro", 47, 17649), ("hold", 48, 17949), ("nitro", 49, 18049), ("nitro", 51, 18799),
            ("hold", 56, 20549), ("nitro", 57, 20699), ("nitro", 57, 20799), ("swipe_left", 58, 20949),
            ("hold", 72, 24999), ("nitro", 79, 27599), ("nitro", 80, 27799), ("hold", 85, 29449),
            ("nitro", 86, 29599), ("nitro", 89, 30499),
        ])
        self.assertEqual([(g["ms"], g["anchor_ms"]) for g in outside if "anchor_ms" in g], [
            (2191, 1941), (6891, 6741), (11291, 11091), (13499, 13399), (14249, 14049),
            (15349, 15299), (16949, 16949), (20549, 20249), (24999, 24849), (29449, 29249),
        ])
        self.assertEqual([g["duration_ms"] for g in outside if "duration_ms" in g],
                         [5217, 105, 117, 100, 83, 167, 100, 83, 183, 110, 2400, 183])

        # Vary arrival offsets independently at 60%, 63% and 72%.
        replay.index = 28
        act = SimpleNamespace(drift_held=False, coords={})
        def step(ms, p):
            return replay.step(ms, p, True, act)

        step(21700, 60)
        self.assertEqual(step(21799, 60).drift_cmd, "release")
        self.assertEqual(step(21800, 60).drift_cmd, "tap_cut")
        self.assertEqual(act.nitro_cut_hold_s, 0.09)
        step(22600, 63)
        self.assertEqual(step(22649, 63).nitro_cmd, "none")
        self.assertEqual(step(22650, 63).nitro_cmd, "tap_1")
        self.assertEqual(step(23099, 64).nitro_cmd, "none")
        self.assertEqual(step(23100, 64).nitro_cmd, "tap_1")
        step(24900, 72)
        self.assertEqual(step(25049, 72).drift_cmd, "release")
        self.assertEqual(step(25050, 72).drift_cmd, "hold")

    def test_paris_v2_air_cut_and_landing_blue(self):
        import json
        for name in ("all_261", "gauntlet"):
            path = ROOT / "data/generated" / f"{name}_strategies_v2.json"
            route = json.loads(path.read_text(encoding="utf-8"))["tracks"]["明珠港口"]["东方巴黎"]
            actions = route["actions"]
            self.assertEqual(actions[5]["id"], "mid_flat_ramp_air_orange")
            self.assertEqual(actions[6:8], [
                dict(id="mid_flat_ramp_air_cut", progress_gte=60, not_after=62, action="nitro_cut"),
                dict(id="mid_flat_ramp_land_blue", progress_gte=63, not_after=68,
                     action="nitro_blue", blue_fallback_ms=450),
            ])
            self.assertEqual(actions[8]["id"], "final_bend_drift_sw")
            for key in ("sw_suppress_ranges", "blue_suppress_ranges"):
                self.assertIn([60, 62], route["nitro_policy"][key])

    def test_leap_1738_dispatch_and_plan(self):
        import hashlib, json
        from ma9_agent.loot_replay import daily_replay, LEAP_1738_ROUTE
        s=self.s
        s.prepare_tracks()
        s.car_detail=dict(vehicle_title="KTM X BOW GTX",rating=1738,grade="D")
        s.baseline=s.trial=False
        s.last_map=s.race_time=None
        s.map_misses=0
        s.text=""
        s.rows=[dict(text="信仰之跃",confidence=.99)]
        with patch("ma9_agent.td_race_adapter.run_td_strategy_race") as drive:
            drive.return_value.status="finished_race"
            self.assertTrue(s.drive(None))
            self.assertEqual(s.decision,LEAP_1738_ROUTE)
            replay=drive.call_args.kwargs["manual_replay"]
            self.assertIs(replay.plan,s.tape.strategy)
            self.assertIs(replay.gestures,replay.plan["actions"])
        raw=json.dumps(s.tape.strategy,sort_keys=True,separators=(",",":")).encode()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),
                         "d6e76fc4684217f84fb617a9b3c5aafd8c832b870b7af22e7aea227a8673682b")
        self.assertEqual(daily_replay(s.bound_map,s.car_detail,"loading_ocr_weekly").plan,replay.plan)

    def test_leap_shared_jump_and_map_evidence(self):
        from ma9_agent.daily_loot import TITLES
        from ma9_agent.loot_replay import daily_replay, LootReplay
        doc=self.s.strategy("信仰之跃")
        car=dict(vehicle_title=TITLES["ktm"],rating=1738,grade="D")
        def select(d=doc,c=car,source="loading_ocr"):
            return daily_replay(d,c,source)
        shared=LootReplay(45).plan
        self.assertEqual(shared["actions"][2]["progress"],19)
        for name in ("leaf","zl1","ds"):
            self.assertEqual(select(c=dict(car,vehicle_title=TITLES[name])).plan,shared)
        for rank in (1737,1739):
            self.assertEqual(select(c=dict(car,rating=rank)).plan,shared)
        for rank in (None,1738.0,"1738",True):
            self.assertIsNone(select(c=dict(car,rating=rank)))
        for source in ("manual","unreadable",None):
            self.assertIsNone(select(source=source))
        self.assertIsNone(select(c=dict(car,grade="C")))
        self.assertIsNotNone(select(d=dict(doc,status="scouted")))
        self.assertIsNone(select(d=dict(doc,status="disabled")))
        self.assertIsNone(select(d=None))
        self.assertEqual(select(d=self.s.strategy("喧闹铁路")).plan,LootReplay(2).plan)
        with self.assertRaises(ValueError):
            LootReplay(2,ktm_1738=True)
        select().gestures[2]["xy"][0]=0
        self.assertEqual(select().gestures[2]["xy"],shared["actions"][2]["xy"])
        self.assertEqual(shared,LootReplay(45).plan)

    def test_leap_route(self):
        from ma9_agent.loot_replay import LootReplay, matches
        doc=self.s.strategy("信仰之跃")
        car=dict(vehicle_title="KTM X BOW GTX",rating=1738,grade="D")
        self.assertTrue(matches(doc,car))
        ds=dict(car,vehicle_title="DS AUTOMOBILES DS E TENSE",rating=None)
        self.assertFalse(matches(doc,ds))
        self.assertTrue(matches(doc,dict(ds,verified_ds_detail=True)))
        self.assertFalse(matches(doc,dict(car,rating=None,verified_ds_detail=True)))
        self.assertFalse(matches(dict(doc,event_id=2),car))
        self.assertFalse(matches(dict(doc,city="大桥海湾"),car))
        r=LootReplay(45)
        act=SimpleNamespace(drift_held=False,coords={})
        for i,g in enumerate(r.gestures):
            if "anchor_ms" in g:
                r.step(g["anchor_ms"],g["progress"],True,act)
            cmd=r.step(g["ms"],g["progress"],True,act)
            self.assertEqual(cmd.reasons,[f"leap_{i+1}"])
        self.assertEqual(r.fired,13)
        self.assertEqual(act.coords["swipe_right_to"],(970,246))

    def test_rail_route_and_hold_interruption(self):
        from ma9_agent.loot_replay import LootReplay
        act=SimpleNamespace(drift_held=False,coords={})
        r=LootReplay()
        self.assertFalse(r.step(2550,6,True,act).reasons)
        for i,g in enumerate(r.gestures):
            if "anchor_ms" in g and i:
                self.assertFalse(r.step(g["anchor_ms"],g["progress"],True,act).reasons)
            ms=max(g["ms"],g.get("anchor_ms",0))
            cmd=r.step(ms,g["progress"],True,act)
            self.assertEqual(cmd.reasons,[f"rail_{i+1}"])
            if cmd.drift_cmd=="hold":
                act.drift_held=True
                self.assertEqual(r.step(ms+10,g["progress"],True,act).drift_cmd,"hold")
                self.assertEqual(r.step(ms+50,g["progress"],False,act).drift_cmd,"release")
                act.drift_held=False
                self.assertFalse(r.step(ms+60,g["progress"],True,act).reasons)
        self.assertEqual(r.fired,14)
        self.assertFalse(r.step(22000,99,True,act).reasons)

    def test_late_rail_burst_and_fork_wait_for_progress(self):
        from ma9_agent.loot_replay import LootReplay
        act = SimpleNamespace(drift_held=False, coords={})
        replay = LootReplay()
        replay.index, replay.offset = 8, 0
        for ms, p in ((12856, 43), (15856, 49), (16855, 50)):
            self.assertFalse(replay.step(ms, p, True, act).reasons)
            self.assertEqual(replay.index, 8)
        self.assertEqual(replay.step(16856, 51, True, act).nitro_cmd, "tap_1")
        self.assertEqual(replay.step(16992, 51, True, act).nitro_cmd, "none")
        self.assertEqual(replay.step(16993, 51, True, act).nitro_cmd, "tap_1")
        replay.step(18767, 70, True, act)
        self.assertEqual(replay.step(18876, 70, True, act).drift_cmd, "tap_cut")
        self.assertEqual(replay.step(19528, 74, True, act).nitro_cmd, "tap_1")
        self.assertFalse(replay.step(20980, 76, True, act).reasons)
        self.assertEqual(replay.step(21980, 77, True, act).route_cmd, "swipe_left")
        self.assertEqual(replay.step(22584, 80, True, act).nitro_cmd, "tap_1")
        self.assertEqual([row[3] for row in replay.log], ["fired"] * 6)

    def test_red_logo_never_hides_price(self):
        from ma9_agent.screen_risk import garage_logo_rows
        def word(text,x,y,w=50,h=17,confidence=.96):
            return dict(text=text,box=[x,y,w,h],confidence=confidence)
        rows=[word("车辆选择",100,90),word("选择参与此赛事的车辆。",100,120),
              word("DODGE",733,328),word("CHALLENGER",732,345),
              word("£",778,225,12,7,.24)]
        frame=self.s.frame
        frame[221:237,774:794]=(180,80,15)
        self.assertIs(garage_logo_rows(rows,frame),rows)
        for j in range(5):
            for x in (784-j,788-j):
                frame[227+j,x:x+2]=(20,25,230)
        self.assertEqual(garage_logo_rows(rows,frame),rows[:-1])
        for value in ("12.99","购买","确认","充值","￥"):
            unsafe=rows+[word(value,794,224)]
            self.assertIs(garage_logo_rows(unsafe,frame),unsafe)
        rows[-1]["confidence"]=.95
        self.assertIs(garage_logo_rows(rows,frame),rows)
