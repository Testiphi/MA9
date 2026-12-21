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
        self.s.read = Mock()
        self.s.record = Mock()

    def paste(self, name, x, y):
        pic = cv2.imread(str(ROOT/"assets/resource/image/daily_loot"/(name+".png")))
        h,w = pic.shape[:2]
        self.s.frame[y:y+h,x:x+w] = pic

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
        frames(["城市绿洲"],["喧闹铁路","城市绿洲"],["喧闹铁路"],["RAILROAD BUSTLE"])
        self.assertEqual(s.bind_map(None)["event_id"],2)
        self.assertEqual(s.read.call_count,4)
        frames(["偏僻小道"],["偏僻小道"])
        self.assertIsNone(s.bind_map(None))
        self.assertTrue(s.map_conflict)
        s.last_map=None
        frames(["偏僻小道"],["偏僻小道"])
        self.assertEqual(s.bind_map(None)["track"],"偏僻小道")
        s.last_map=None
        frames(["城市绿洲"],["城市绿洲"])
        self.assertIsNone(s.bind_map(None))
        self.assertEqual(s.bound_map["track"],"城市绿洲")
        self.assertFalse(s.map_conflict)
        s.read.side_effect=None
        s.rows=[]
        s.text=""
        for n in (1,2):
            self.assertIsNone(s.bind_map(None))
            self.assertEqual(s.map_misses,n)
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
            self.assertEqual(doc is None,name=="高原峡谷")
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
            for track in ("喧闹铁路","城市绿洲","偏僻小道"):
                s.last_map=None
                s.rows=[dict(text=track,confidence=.98)]
                self.assertTrue(s.drive(None))
                call=drive.call_args
                self.assertEqual(call.kwargs["smart_drive_fallback"],track=="城市绿洲")
                self.assertEqual(call.kwargs["manual_replay"] is not None,track=="喧闹铁路")
                if track=="城市绿洲":
                    self.assertIsNone(call.args[1])
                    self.assertIsNone(s.tape.strategy)
                else:
                    self.assertEqual(call.args[1]["track"],track)
        self.assertEqual(s.tap.call_count,3)

    def test_ktm_route_scope(self):
        from ma9_agent.loot_replay import LootReplay, matches
        base=self.s.strategy("喧闹铁路")
        car=dict(vehicle_title="KTM X BOW GTX",rating=1738,grade="D")
        self.assertTrue(matches(base,car))
        from ma9_agent.daily_loot import TITLES
        for name in TITLES.values():
            self.assertTrue(matches(base,dict(car,vehicle_title=name)))
        for other in (dict(car,rating=None),dict(car,grade="C"),dict(car,vehicle_title="UNLISTED")):
            self.assertFalse(matches(base,other))
        for other in (dict(base,status="scouted"),dict(base,event_id=3),dict(base,track="other")):
            self.assertFalse(matches(other,car))
        a,b=LootReplay(),LootReplay()
        a.gestures[0]["xy"][0]=0
        self.assertNotEqual(a.plan,b.plan)

    def test_paris_ktm_only_after_real_map_read(self):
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
                      dict(car,vehicle_title="NISSAN LEAF NISMO RC")):
            self.assertIsNone(daily_replay(plan,other,"loading_ocr"))
        for other in (dict(plan,status="scouted"),dict(plan,event_id=45),
                      dict(plan,city="其他"),dict(plan,track="其他")):
            self.assertIsNone(daily_replay(other,car,"loading_ocr"))
        replay.gestures[0]["xy"][0] = 0
        self.assertNotEqual(daily_replay(plan,car,"loading_ocr_weekly").gestures,replay.gestures)
        self.assertEqual(len(plan["actions"]),8)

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
            self.assertEqual(replay.fired,34)
        replay = LootReplay(50)
        replay.step(2000,2,True,act)
        self.assertEqual(replay.step(2400,15,True,act).nitro_cmd,"none")
        self.assertEqual(replay.fired,0)
        self.assertEqual(replay.step(2800,15,False,act).drift_cmd,"release")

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

    def test_leap_1738_isolation_and_map_evidence(self):
        from ma9_agent.daily_loot import TITLES
        from ma9_agent.loot_replay import daily_replay, LootReplay
        doc=self.s.strategy("信仰之跃")
        car=dict(vehicle_title=TITLES["ktm"],rating=1738,grade="D")
        def select(d=doc,c=car,source="loading_ocr"):
            return daily_replay(d,c,source)
        old=LootReplay(45).plan
        for name in ("leaf","zl1","ds"):
            self.assertEqual(select(c=dict(car,vehicle_title=TITLES[name])).plan,old)
        for rank in (1737,1739):
            self.assertEqual(select(c=dict(car,rating=rank)).plan,old)
        for rank in (None,1738.0,"1738",True):
            self.assertIsNone(select(c=dict(car,rating=rank)))
        for source in ("manual","unreadable",None):
            self.assertIsNone(select(source=source))
        self.assertIsNone(select(c=dict(car,grade="C")))
        self.assertIsNone(select(d=dict(doc,status="scouted")))
        self.assertIsNone(select(d=None))
        self.assertEqual(select(d=self.s.strategy("喧闹铁路")).plan,LootReplay(2).plan)
        with self.assertRaises(ValueError):
            LootReplay(2,ktm_1738=True)
        select().gestures[2]["xy"][0]=0
        self.assertEqual(select().gestures[2]["xy"],old["actions"][2]["xy"])
        self.assertEqual(old,LootReplay(45).plan)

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
