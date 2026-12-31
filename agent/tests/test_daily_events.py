"""Local, synthetic examples without user screenshots, balances or garage data."""
from dataclasses import replace
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ma9_agent import daily_event_screen as s
from ma9_agent.daily_events import (DailyEvents, Hub, Ready, HuntResources, guard_reason, hunt_drift_plan, result_gap_ms,
                                    reward_labels, verify_receipt)
from ma9_agent.daily_event_tickets import Quote, Refill, allows, full_notice, parse_quote

ROOT = Path(__file__).resolve().parents[2]
IMAGES = ROOT/"assets/resource/image/daily_events"
CARS = s.catalog(ROOT)
CUP = (s.Goal("Glickenhaus 004C", 0, 1, 155), s.Goal("Ginetta G60", 0, 2, 75),
       s.Goal("KTM X-Bow GTX", 0, 2, 60))


def row(text, x, y, confidence=.96):
    return dict(text=text, box=[x-14, y-8, 28, 16], confidence=confidence)


def paste(frame, name, x, y):
    ref = cv2.imdecode(np.fromfile(IMAGES/(name+".png"), np.uint8), 1)
    frame[y:y+ref.shape[0], x:x+ref.shape[1]] = ref


def cup():
    frame = np.zeros((720, 1280, 3), dtype="uint8")
    rows = [row("D级杯", 102, 141)]
    for goal, x in zip(CUP, (224, 523, 822)):
        paste(frame, "token", x-49, 322)
        rows += [row("蓝币", x+52, 280), row(str(goal.tokens), x, 432),
                 row(f":{goal.done}/{goal.total}", x, 484),
                 row("使用该车辆赢得比赛：", x, 529), row(goal.car, x, 554)]
    return frame, rows


class TestEventScreen(unittest.TestCase):
    def test_ranked_footer_token_requires_complete_reward_row(self):
        for height in (754, 802, 854, 960):
            f = np.zeros((height,1280,3), np.uint8)
            dy = height-720
            y = 587+dy
            rows = [row("排名奖励",1097,218), row("排行榜",180,660+dy),
                    row("前100%",129,y-18), row("10,000",730,y-12),
                    row("金币",698,y+13), row("20枚",1041,y-11), row("蓝币",1040,y+13)]
            def read(words, **kw):
                return reward_labels(f, words, IMAGES, True, **kw)
            self.assertEqual(read(rows), rows[:-1])
            for idx in range(6):
                bad = rows[:idx]+rows[idx+1:]
                self.assertIn(rows[-1], read(bad))
            for bad in (rows+[row("20枚",1041,y-11)], rows+[rows[-1]], rows[:-2]+[
                        row("20枚",1055,y-11),rows[-1]],rows[:-2]+[row("20枚",1041,y-11,.83),rows[-1]]):
                self.assertIn(rows[-1], read(bad))
            for txt in ("确认", "购买", "价格", "蓝币", "£20"):
                extra = row(txt,412,y)
                self.assertIn(extra, read(rows+[extra]))
            noisy = rows[:4]+[row("金市",698,y+13,.88)]+rows[5:]
            self.assertIn(rows[-1], read(noisy))
            for second, score, accept in (("金币",.99,True), ("金市",.99,False), ("金币",.96,False)):
                answers = iter(["金币", second])
                def line(roi):
                    return [dict(text=next(answers), confidence=score, box=roi)]
                self.assertEqual(rows[-1] not in read(noisy, read_line=line), accept)

    def test_ranked_switch_requires_unchanged_wallet_and_static_tab(self):
        s0 = object.__new__(DailyEvents)
        s0.frame = np.zeros((802,1280,3),np.uint8)
        s0.text = "排名奖励单人奖励"
        s0.rows = []
        s0.safe = s0.check = s0.read = Mock()
        s0.hub_button = s0.ranking = Mock(return_value=True)
        s0.title = Mock(return_value="D")
        s0.tap = Mock()
        for delta, shift, still in ((1,0,True), (0,4,True), (0,0,False), (0,0,True)):
            s0.tap.reset_mock()
            s0.button = Mock(side_effect=[(810,220),(810+shift,220)])
            with patch("ma9_agent.daily_events.read_balances", side_effect=[(99,20),(99,20+delta)]), \
                    patch("ma9_agent.daily_events.stable_control", return_value=still):
                if delta or shift or not still:
                    with self.assertRaises(RuntimeError):
                        s0._show_solo_rewards()
                    s0.tap.assert_not_called()
                else:
                    s0._show_solo_rewards()
                    s0.tap.assert_called_once_with(810,220,"查看单人奖励")

    def test_cup_name_needs_exact_condition_and_isolated_model(self):
        def sample(original="Ginetto G60"):
            f, w = cup()
            # One printed line, with a 12 px gap separating the condition from the car.
            w[9:11] = [dict(text="使用该车辆赢得比赛："+original, box=[393,529,256,20], confidence=.96)]
            f[531:548,396:541:3] = 226
            f[531:548,553:647:3] = 226
            return f, w

        full = dict(text="使用该车辆赢得比赛：Ginetta G60", box=[395,529,254,20], confidence=.97)
        name = dict(text="Ginetta G60", box=[553,530,94,19], confidence=.99)
        for mode in ("ok", "no_image", "wrong_name", "second_bad", "risk", "digit", "abbrev",
                     "ambiguous", "off_column", "weak", "moved", "original_price"):
            original = {"digit": "Ginetta G61", "abbrev": "G60", "original_price": "Ginetta G60￥"}.get(mode)
            f, w = sample(original or "Ginetto G60")
            first = [full]
            second = [name]
            if mode == "no_image":
                f[525:555,390:656] = 0
            if mode == "wrong_name":
                first = [dict(full, text="使用该车辆赢得比赛：KTM X-Bow GTX")]
            if mode == "second_bad":
                second = [dict(name, text="Ginetto G60")]
            if mode == "risk":
                second += [row("价格", 630, 535, .1)]
            if mode == "ambiguous":
                w.append(row("G60", 534, 538, .1))
            if mode == "off_column":
                first = [dict(full, box=[695,529,254,20])]
            if mode == "weak":
                second = [dict(name, confidence=.51)]
            if mode == "moved":
                second = [dict(name, box=[553,539,94,19])]
            read = Mock(side_effect=[first, second])
            with self.subTest(mode=mode):
                self.assertFalse(s.cup_goals(f, w, IMAGES, CARS, "D"))
                self.assertEqual(s.cup_goals(f, w, IMAGES, CARS, "D", reread=read), CUP if mode=="ok" else ())
                if mode == "ok":
                    self.assertEqual(read.call_count, 2)
                    self.assertEqual(read.call_args_list[0].args[0], (389,512,268,66))
                    self.assertGreater(read.call_args_list[1].args[0][0], 540)


    def test_loot_zero_ticket_detail_can_only_return_after_recheck(self):
        for h, width in ((720, 1280), (802, 1280), (720, 1600)):
            obj = object.__new__(DailyEvents)
            obj.images, obj.directory = IMAGES.parent, IMAGES
            obj.text = "性能分TOUCHDRIVE开始今"
            obj.rows = [row("开始今", width-180, h-70)]
            obj.frame = np.full((h, width, 3), 48, np.uint8)
            for name, x, y in (("class_d", width-234, 115), ("start_zero", width-167, h-82)):
                p = obj.images/"daily_loot"/(name+".png")
                ref = cv2.imdecode(np.frombuffer(p.read_bytes(), np.uint8), 1)
                obj.frame[y:y+ref.shape[0], x:x+ref.shape[1]] = ref
            obj.safe, obj.read, obj.tap, obj.record = Mock(), Mock(), Mock(), Mock()
            with patch("ma9_agent.daily_events._back_arrow", return_value=True), patch(
                    "ma9_agent.daily_events.read_balances", return_value=(125, 7400)):
                self.assertTrue(all(obj.zero_detail_marks()))
                self.assertIsNone(s.ticket_cost(obj.frame, IMAGES, True))
                self.assertTrue(obj._detail_for_return())
                obj.record.assert_called_once_with("detail_return_verified", reads=2, price=0)
                clean = obj.frame.copy()
                for fault in ("price", "grade", "cost", "unstable", "conflict"):
                    obj.frame = clean.copy()
                    obj.rows = [row("开始今", width-180, h-70)]
                    obj.read.side_effect = None
                    if fault == "price":
                        obj.rows.append(row("¥", width-150, h-60, .05))
                    elif fault == "conflict":
                        obj.rows = [row("开始2", width-180, h-70)]
                    elif fault == "grade":
                        obj.frame[:230] = 0
                    elif fault == "cost":
                        obj.frame[h-110:] = 0
                    else:
                        def sweep(*_):
                            obj.frame[h-98:h-40,width-199:width-178] ^= 255
                        obj.read.side_effect = sweep
                    with self.subTest(height=h, width=width, fault=fault), self.assertRaises(RuntimeError):
                        obj._detail_for_return()
                obj.tap.assert_not_called()

    def test_fused_ticket_line_discards_frame_and_resets_stability(self):
        for h, width in ((720, 1280), (802, 1280), (720, 1600)):
            obj = object.__new__(DailyEvents)
            obj.frame = np.zeros((h, width, 3), np.uint8)
            obj.text = "性能分TOUCHDRIVE开始"
            obj.directory, obj.safe, obj.tap, obj.record = IMAGES, Mock(), Mock(), Mock()
            fused = dict(text="开始今！", confidence=.86, box=[width-233, h-96, 108, 48])
            clean = [dict(fused, text="开始今1")]
            layout = obj.layout()
            self.assertTrue(s.obscured_single_ticket_label(layout, [fused], 1))
            self.assertEqual(s.verified_start_rows(layout, [fused], 1), [dict(fused, text="开始")])
            for invalid in (0, True, 2, None):
                self.assertFalse(s.obscured_single_ticket_label(layout, [fused], invalid))
            for bad in ([dict(fused, text="开始今2")], [dict(fused, text="开始今！9元")],
                        [dict(fused, confidence=.2)], [dict(fused, box=[width-202, h-96, 38, 48])],
                        [fused, row("2", width-103, h-72, .1)], [fused, fused]):
                self.assertFalse(s.obscured_single_ticket_label(layout, bad, 1))
            with patch("ma9_agent.daily_events._back_arrow", return_value=True), patch(
                    "ma9_agent.daily_events.read_balances", return_value=(55, 100)), patch(
                    "ma9_agent.daily_events.screen.ticket_cost", return_value=1):
                obj.rows = clean
                fresh = iter(([fused], clean, clean))
                obj.read = Mock(side_effect=lambda _: setattr(obj, "rows", next(fresh)))
                self.assertTrue(obj._detail_for_return())
                self.assertEqual(obj.read.call_count, 3)
                obj.record.assert_called_with("detail_return_verified", reads=4, price=1)
                obj.rows, obj.read = [fused], Mock()
                with self.assertRaisesRegex(RuntimeError, "未稳定"):
                    obj._detail_for_return()
                self.assertEqual(obj.read.call_count, 7)
                obj.safe.side_effect = RuntimeError("购买")
                obj.read.reset_mock()
                with self.assertRaisesRegex(RuntimeError, "购买"):
                    obj._detail_for_return()
                obj.read.assert_not_called()
                obj.tap.assert_not_called()

    def test_preview_return_waits_on_glare_and_vetoes_changes(self):
        for h in (720, 802):
            obj = object.__new__(DailyEvents)
            obj.frame = np.zeros((h, 1280, 3), np.uint8)
            obj.text = "性能分TOUCHDRIVE开始2"
            obj.rows = [row("开始2", 1098, h-70)]
            obj.directory, obj.safe, obj.tap, obj.read, obj.record = IMAGES, Mock(), Mock(), Mock(), Mock()
            with patch("ma9_agent.daily_events._back_arrow", return_value=True), patch(
                    "ma9_agent.daily_events.read_balances", return_value=(55, 100)) as wallet, patch(
                    "ma9_agent.daily_events.screen.ticket_cost") as cost:
                cost.side_effect = [None, 2, None, 2, 2]
                self.assertTrue(obj._detail_for_return())
                self.assertEqual(obj.read.call_count, 4)
                for bad in ([None]*8, [2, 1], [1]):
                    cost.side_effect = bad
                    with self.assertRaises(RuntimeError):
                        obj._detail_for_return()
                cost.side_effect = [None, 2]
                wallet.side_effect = [(55, 100), (55, 100), (54, 100)]
                with self.assertRaisesRegex(RuntimeError, "余额变化"):
                    obj._detail_for_return()
                cost.side_effect = [2]
                obj.safe.side_effect = RuntimeError("购买")
                wallet.side_effect = None
                with self.assertRaisesRegex(RuntimeError, "购买"):
                    obj._detail_for_return()
                obj.tap.assert_not_called()

    def test_ticket_detail_icon_merges_share_the_strongest_vetoes(self):
        from ma9_agent.season_special import detail_tickets
        for h, w in ((720, 1280), (802, 1280), (720, 1600), (960, 1280)):
            f = np.full((h, w, 3), 24, dtype=np.uint8)
            dx = w - 1280
            paste(f, "detail_tickets", 1030+dx, 160)
            word = row("A10/10+", 1114+dx, 182, .98)
            for read in (lambda img, rows, root: s.tickets(img, rows, root, True), detail_tickets):
                self.assertEqual(read(f, [word], IMAGES), 10)
                for extra in ("7/10", "4", "确认", "价格", "购买", "$"):
                    self.assertIsNone(read(f, [word, row(extra, 1061+dx, 178, .08)], IMAGES))
                for bad in (dict(word, confidence=.89), dict(word, text="A11/10+"),
                            dict(word, text="A10/9+"), dict(word, text="A10/10-")):
                    self.assertIsNone(read(f, [bad], IMAGES))
                self.assertIsNone(read(np.zeros_like(f), [word], IMAGES))

    def test_thin_leading_one_cannot_become_zero_tickets(self):
        for h, w in ((720, 1280), (802, 1280), (720, 1600), (960, 1280)):
            frame = np.full((h, w, 3), 18, dtype=np.uint8)
            dx = w - 1280
            paste(frame, "tickets", 1076+dx, 90)
            icon = s.match(frame, IMAGES, "tickets", (1030+dx, 68, 1153+dx, 152), .85)
            x, y = icon
            original = [row("0/10", 1160+dx, 110, .999)]
            cv2.rectangle(frame, (x+44, y-10), (x+56, y+10), (0, 230, 185), 2)
            self.assertEqual(s.tickets(frame, original, IMAGES), 0)
            frame[y-10:y+11, x+31:x+34] = (0, 230, 185)
            self.assertIsNone(s.tickets(frame, original, IMAGES))
            self.assertIsNone(s.tickets(frame, [], IMAGES))
            full = [row("10/10+", 1160+dx, 110, .99)]
            self.assertEqual(s.tickets(frame, full, IMAGES), 10)
            self.assertIsNone(s.tickets(frame, full+original, IMAGES))
            self.assertIsNone(s.tickets(frame, full+[row("4", 1108+dx, 111, .11)], IMAGES))

    def test_tablet_split_meter_and_conflicts(self):
        f = np.zeros((802, 1280, 3), dtype="uint8")
        paste(f, "tickets", 1076, 90)
        w = [row("10/", 1140, 110), row("10", 1185, 112)]
        self.assertEqual(s.tickets(f, w, IMAGES), 10)
        for extra in (row("7/", 1140, 110), row("2", 1201, 109, .4)):
            self.assertIsNone(s.tickets(f, w + [extra], IMAGES))
        self.assertIsNone(s.tickets(f, [w[0], row("10", 1185, 119)], IMAGES))

    def test_tablet_meter_trailing_dash_requires_independent_green_plus(self):
        f = np.zeros((802, 1280, 3), np.uint8)
        paste(f, "tickets", 1076, 90)
        words = [dict(text="6/10-", box=[1132,100,79,26], confidence=.938),
                 dict(text="+", box=[1200,102,30,18], confidence=.74)]
        f[110:112,1207:1227] = (0, 235, 185)
        self.assertIsNone(s.tickets(f, words, IMAGES))
        f[100:121,1216:1218] = (0, 235, 185)
        self.assertEqual(s.tickets(f, words, IMAGES), 6)
        self.assertIsNone(s.tickets(f, words[:1], IMAGES))
        for bad in (row("7/10", 1140, 110), row("购买", 1200, 109, .3), row("8", 1132, 110)):
            self.assertIsNone(s.tickets(f, words + [bad], IMAGES))
        self.assertIsNone(s.tickets(f, [dict(words[0], text="16/10-"), words[1]], IMAGES))
        f[102:120,1200:1230] = (0,235,185)
        self.assertIsNone(s.tickets(f, words, IMAGES))

    def test_weak_tablet_dash_needs_consistent_local_read(self):
        f = np.zeros((802, 1280, 3), np.uint8)
        paste(f, "tickets", 1076, 90)
        words = [dict(text="7/10-", box=[1134,100,77,26], confidence=.87),
                 dict(text="+", box=[1204,102,25,18], confidence=.715)]
        f[110:112,1207:1227] = (0, 235, 185)
        f[100:121,1216:1218] = (0, 235, 185)
        correct = dict(text="7/10+", box=[1131,97,98,30], confidence=.95)
        read = Mock(return_value=[correct])
        self.assertIsNone(s.tickets(f, words, IMAGES))
        self.assertEqual(s.tickets(f, words, IMAGES, reread=read), 7)
        read.assert_called_once_with((1054, 74, 200, 84))
        for bad in ([dict(correct, confidence=.89)], [dict(correct, text="8/10")],
                    [correct, row("购买", 1200, 110)], [correct, row("8", 1150, 110, .2)],
                    [dict(correct, box=[1112,97,98,30])], []):
            self.assertIsNone(s.tickets(f, words, IMAGES, reread=lambda roi: bad))
        self.assertIsNone(s.tickets(f, words + [row("5/10", 1160, 110)], IMAGES, reread=read))
        self.assertEqual(read.call_count, 1)

    def test_full_meter_weak_plus_demands_two_complete_strong_reads(self):
        frame = np.zeros((802, 1280, 3), np.uint8)
        paste(frame, "tickets", 1076, 90)
        frame[110:112,1207:1227] = (0, 235, 185)
        frame[100:121,1216:1218] = (0, 235, 185)
        words = [dict(text="10/10-", box=[1116, 100, 95, 26], confidence=.938),
                 dict(text="+", box=[1206,107,21,12], confidence=.51)]
        strong = dict(text="10/10+", box=[1114,97,118,27], confidence=.99)
        self.assertIsNone(s.tickets(frame, words, IMAGES))
        read = Mock(side_effect=[[strong], [strong]])
        self.assertEqual(s.tickets(frame, words, IMAGES, reread=read), 10)
        self.assertEqual([a[0][0] for a in read.call_args_list], [(1054,74,200,84), (1060,58,203,104)])
        for bad in ([], [dict(strong, confidence=.96)], [dict(strong, text="10/10")],
                    [dict(strong, text="9/10+")], [strong, row("确认", 1220, 110, .2)]):
            self.assertIsNone(s.tickets(frame, words, IMAGES, reread=Mock(side_effect=[[strong], bad])))
        frame[107:119,1206:1227] = 0
        self.assertIsNone(s.tickets(frame, words, IMAGES, reread=Mock(return_value=[strong])))

    def test_pack_symbol_never_authorizes_an_input(self):
        session = DailyEvents(None, ROOT, ROOT, SimpleNamespace(event="C", rounds=0))
        session.frame = np.full((802,1280,3), 127, dtype="uint8")
        paste(session.frame, "tickets", 1076, 90)
        paste(session.frame, "cup_pack_x2_tablet", 1206, 413)
        session.rows = [row("D级杯", 158, 222), row("精选奖励", 1160, 250),
                        row("$x2", 1219, 421, .76), row("10/10", 1160, 110)]
        session.text = "".join(r["text"] for r in session.rows)
        session.read = session.record = session.tap = Mock()
        self.assertTrue(session._pack_multiplier_candidate())
        session.rows.append(row("确认支付", 170, 340, .12))
        self.assertFalse(session._pack_multiplier_candidate())
        with self.assertRaises(RuntimeError):
            session.safe()
        session.tap.assert_not_called()

    def test_a_pack_requires_two_clean_new_full_frames(self):
        s1 = DailyEvents(None, ROOT, ROOT, SimpleNamespace(event="S", rounds=0))
        s1.frame = np.full((802,1280,3), 127, dtype="uint8")
        paste(s1.frame, "tickets", 1076, 90)
        paste(s1.frame, "cup_pack_x2_tablet_a", 1206, 413)
        rows = [row("A级杯", 158, 222), row("精选奖励", 1160, 250), row("7/10", 1160, 110)]
        unclear = rows + [row("$x^2", 1219, 421, .60)]
        def set_words(words):
            s1.rows = words
            s1.text = "".join(r["text"] for r in words)
        set_words(unclear)
        self.assertTrue(s1._pack_multiplier_candidate())
        for bad in (rows + [row("$x^2", 1219, 421, .85)], rows + [row("$x2", 1219, 397, .60)],
                    unclear + [row("9.90", 1180, 421)], unclear + [row("确定", 390, 440, .1)],
                    unclear + [row("购买", 450, 480)], unclear + [row("PRICE", 450, 480)],
                    unclear + [row(x, 100, 115) for x in ("传奇商店", "卡牌包", "货币")]):
            set_words(bad)
            self.assertFalse(s1._pack_multiplier_candidate())
        s1.record, s1.tap = Mock(), Mock()
        clean = rows + [row("x2", 1219, 421)]
        with patch("ma9_agent.daily_loot.read_balances", return_value=(100, 1000)):
            for second in (unclear, clean + [row("确认", 214, 510, .4)],
                           clean + [row("¥", 1050, 312, .3)], rows[:2]+[row("6/10",1160,110)]):
                set_words(unclear)
                s1.read = Mock()
                s1.reader.read = Mock(side_effect=[clean, second])
                with self.assertRaises(RuntimeError):
                    s1.safe()
                s1.tap.assert_not_called()
            set_words(unclear)
            s1.read = Mock(side_effect=lambda delay: set_words(clean))
            s1.reader.read = Mock(return_value=clean)
            s1.safe()
            self.assertEqual(s1.read.call_count, 2)
            self.assertEqual(s1.reader.read.call_count, 2)
            self.assertEqual(s1.reader.read.call_args[0][-1], (0, 0, 1280, 802))
            s1.tap.assert_not_called()

    def test_gallery_home_rechecks_the_pack_and_never_uses_a_claim_as_a_target(self):
        from ma9_agent.daily_loot import cup_gallery_home
        f = np.full((802,1280,3), 127, dtype="uint8")
        paste(f, "tickets", 1076, 90)
        paste(f, "cup_pack_x2_tablet_d", 1206, 413)
        common = [row("D级杯", 158, 222), row("精选奖励", 1160, 250), row("7/10", 1160, 110),
                  row("领取", 920, 756)]
        suspect = common + [row("$x2",1219,421,.67)]
        clean = common + [row("x2",1219,421,.94)]
        with patch("ma9_agent.daily_loot.read_balances", return_value=(500,1000)):
            read = Mock(return_value=clean)
            proof, first = cup_gallery_home(ROOT,f,suspect,read)
            self.assertIsNone(first)
            read.assert_not_called()
            self.assertEqual(proof, ("D",(500,1000),7))
            for i in range(3):
                self.assertEqual(cup_gallery_home(ROOT,f,suspect,read,previous=proof,index=i), (proof,clean))
            for extra in ("确认","购买","支付","¥9.9","价格","续费"):
                self.assertIsNone(cup_gallery_home(ROOT,f,suspect+[row(extra,201,434,.4)],read,previous=proof))
            self.assertIsNone(cup_gallery_home(ROOT,f,suspect,read,previous=("D",(500,1000),6)))
            with self.assertRaises(RuntimeError):
                cup_gallery_home(ROOT,f,suspect,lambda _: clean+[row("兑换",230,450)],previous=proof)

    def test_s_pack_requires_positive_multiplier_and_identity_on_both_reads(self):
        self._check_pack_replay("S")

    def test_d_pack_requires_positive_multiplier_and_identity_on_both_reads(self):
        self._check_pack_replay("D")

    def _check_pack_replay(self, grade):
        session = DailyEvents(None, ROOT, ROOT, SimpleNamespace(event="S", rounds=0))
        session.frame = np.full((802,1280,3), 127, dtype="uint8")
        paste(session.frame, "tickets", 1076, 90)
        paste(session.frame, "cup_pack_x2_tablet_"+grade.lower(), 1206, 413)
        common = [row(grade+"级杯", 158, 222), row("精选奖励", 1160, 250), row("9/10+", 1160, 110)]
        weak = common + [row("$x2", 1219, 421, .68)]
        session.text = "".join(r["text"] for r in weak)
        session.read, session.record, session.tap = Mock(), Mock(), Mock()
        good = common + [row("X2", 1219, 421, .86)]
        with patch("ma9_agent.daily_loot.read_balances", return_value=(100, 1000)):
            for bad in (common, weak, common+[row("X2", 1219, 421, .75)],
                        common+[row("X2", 1120, 421)], good+[row("兑换", 20, 300)]):
                session.rows = weak
                session.reader.read = Mock(side_effect=[good] + [bad] * 5)
                with self.assertRaises(RuntimeError):
                    session.safe()
            session.rows = weak
            session.reader.read = Mock(side_effect=[good, common, good, good])
            session.safe()
            self.assertEqual(session.reader.read.call_count, 4)
            self.assertEqual(session.rows, good)
            self.assertNotIn("$", session.text)
            session.tap.assert_not_called()

    def test_tablet_cost_still_requires_the_matching_digit(self):
        f = np.zeros((802, 1280, 3), dtype="uint8")
        paste(f, "cost_one_tablet", 229, 193)
        self.assertEqual(s.ticket_cost(f, IMAGES), 1)
        f[198:223,261:278] = 0
        self.assertIsNone(s.ticket_cost(f, IMAGES))

    def test_tablet_repeat_arrow_requires_badge_and_local_fraction(self):
        rect = (162, 509, 316, 569)
        for n in (1, 2):
            img = np.zeros((802, 1280, 3), np.uint8)
            paste(img, f"zero_of_{n}_tablet", 195, 519)
            valid = row(f"0/{n}", 236, 541, .99)
            def confirm(raw, words):
                return s._empty_cup_counter(img, raw, IMAGES, rect, 239, 56, lambda roi: words)
            for text in (f"50/{n}", "20/"):
                words = [row(text, 222, 541)]
                self.assertEqual(confirm(words, [valid]), (0, n))
                for bad in ([], [dict(valid, confidence=.94)], [dict(valid,text="1/2")],
                            [valid, row("购买", 245, 540)]):
                    self.assertIsNone(confirm(words, bad))
                self.assertIsNone(confirm(words+[row("1/2",236,540,.2)], [valid]))
            for text in ("2/1", "1/2", "0/3", "20/3", "51/1", "0/1", "¥0/1", f"50/{3-n}"):
                self.assertIsNone(confirm([row(text, 222, 541)], [valid]))
            img[522:555, 225:266] = 0
            self.assertIsNone(confirm([row("20/",222,541)], [valid]))

    def test_tall_half_cup_requires_arrow_fraction_and_independent_digits(self):
        raw = dict(text="31/2", box=[858,521,76,36], confidence=.80)
        valid = dict(text="1/2", box=[886,518,49,36], confidence=.984)
        rect = (828, 509, 982, 569)
        img = np.zeros((802,1280,3), np.uint8)
        badge = s._template(IMAGES, "one_of_two")
        img[517:563,856:943] = cv2.resize(badge,(87,46))
        def confirm(words, local, frame=img):
            return s._half_cup_counter(frame, words, IMAGES, rect, 905, 56, local)
        for text in ("31/2", "的1/2", "の1/2"):
            reading = [dict(raw, text=text)]
            crop = Mock(return_value=[valid])
            self.assertEqual(confirm(reading, crop), (1,2))
            crop.assert_called_once_with((886,510,70,63))
            for bad in ([], [dict(valid,text="0/2")], [dict(valid,text="1/3")],
                        [dict(valid,confidence=.94)], [dict(valid,box=[861,518,60,36])],
                        [valid,row("购买",893,540)]):
                self.assertIsNone(confirm(reading, lambda roi: bad))
        for bad in ("1/3", "0/2", "的2/2", "¥1/2", "购买1/2", "21/2", "3/2"):
            self.assertIsNone(confirm([dict(raw,text=bad)],lambda _: [valid]))
        for words in ([raw,row("0/2",906,541,.1)], [raw,raw], [dict(raw,confidence=.60)],
                      [dict(raw,box=[886,518,49,36])]):
            self.assertIsNone(confirm(words,lambda _: [valid]))
        for left, right in ((866,887),(891,901),(916,930)):
            damaged = img.copy()
            damaged[530:553,left:right] = (24,233,185)
            self.assertIsNone(confirm([raw],lambda _: [valid],damaged))
        self.assertIsNone(confirm([raw],None))

    def test_tablet_completed_counter_never_overrides_conflicting_fraction(self):
        f = np.zeros((802, 1280, 3), dtype="uint8")
        f[304:630, 85:390] = (29, 240, 193)
        paste(f, "earned_token", 198, 384)
        paste(f, "done_two_tablet", 192, 519)
        w = [row("60蓝币", 238, 320), row("60", 238, 491)]
        self.assertEqual(s.earned_card(f, w, IMAGES, 238), (2, 60))
        self.assertIsNone(s.earned_card(f, w + [row("1/2", 238, 542)], IMAGES, 238))
        full = dict(text="2/2", box=[220,531,35,23], confidence=.96)
        digit = dict(text="2", box=[246,533,15,14], confidence=.95)
        self.assertEqual(s.earned_card(f, w + [full, digit], IMAGES, 238), (2, 60))
        for bad in (dict(digit, text="1"), dict(digit, text="1/2"), dict(digit, confidence=.89),
                    dict(digit, box=[265,533,15,14]), dict(digit, text="2元")):
            self.assertIsNone(s.earned_card(f, w + [full, bad], IMAGES, 238))

    def test_numeric_plate_needs_picture_catalog_fuel_and_two_new_still_frames(self):
        obj = DailyEvents(None, ROOT, ROOT, SimpleNamespace(event="hunt", rounds=0))
        obj.frame = np.full((802,1280,3), 28, dtype="uint8")
        paste(obj.frame, "vision_plate_tablet", 1147, 618)
        rows = [row("车辆选择", 166, 98), row("选择参与此赛事的车辆。", 200, 135),
                dict(text="VISION", box=[1151,619,41,19], confidence=.98),
                dict(text="1789", box=[1156,635,46,19], confidence=.999)]
        obj.car_list = Mock(return_value=True)
        obj.record, obj.tap, obj.read = Mock(), Mock(), Mock()
        obj.rows = rows
        obj.text = "".join(r["text"] for r in rows)
        with patch("ma9_agent.daily_events._back_arrow", return_value=True), \
             patch("ma9_agent.daily_events.read_balances", return_value=(20, 80)), \
             patch.object(s, "fueled_cards", return_value=[s.Card(952, 598, "VISION1789", False)]) as cards:
            obj.safe()
            self.assertEqual(obj.read.call_count, 2)
            for word in ("价格", "确认", "充值", "¥", "6.00", "99", "1789", "广告", "蓝币"):
                obj.rows = rows + [row(word, 1215, 640, .1)]
                with self.assertRaises(RuntimeError, msg=word):
                    obj.safe()
            obj.rows = rows[:-1] + [dict(rows[-1], text="1799")]
            with self.assertRaises(RuntimeError):
                obj.safe()
            obj.rows = rows
            with patch("ma9_agent.car_slots.stationary_with_wallet", return_value=False):
                with self.assertRaises(RuntimeError):
                    obj.safe()
            cards.return_value = []
            with self.assertRaises(RuntimeError):
                obj.safe()
            cards.return_value = [s.Card(952, 598, "VISION1789", False)]
            obj.frame[618:655,1147:1205] = 0
            with self.assertRaises(RuntimeError):
                obj.safe()
            obj.tap.assert_not_called()

    def test_completed_yellow_card_requires_full_counter(self):
        f, w = cup()
        f[269:580, 687:956] = (29, 240, 193)
        paste(f, "earned_token", 783, 341)
        paste(f, "earned_tick", 780, 470)
        paste(f, "done_two", 789, 465)
        w[-5] = row("60蓝币", 822, 283)
        w[-3] = row("/212", 822, 483)
        known = s.cup_goals(f, w, IMAGES, CARS, "D")
        self.assertEqual(known[-1], replace(CUP[-1], done=2))
        self.assertFalse(known[-1].pending)
        self.assertFalse(any("蓝币" in a["text"] for a in reward_labels(f, w, IMAGES, False)))
        w[-3] = row("1/2", 822, 483)
        self.assertFalse(s.cup_goals(f, w, IMAGES, CARS, "D"))
        w[-3] = row("✓2/2", 822, 483)
        f[462:509, 765:893] = 0
        self.assertFalse(s.cup_goals(f, w, IMAGES, CARS, "D"))
        self.assertTrue(any("蓝币" in a["text"] for a in reward_labels(f, w, IMAGES, False)))

    def test_tall_trial_banner_requires_text_and_art_and_stays_inside_body(self):
        f = np.zeros((802,1280,3),np.uint8)
        f[570:598,1105:1225] = s._template(IMAGES, "trial")[0,0]
        paste(f, "trial", 1110, 575)
        banner = row("免费尝试！", 1134, 584, .98)
        # A clipped timer can still point to a fully visible trial banner.
        def choices(words):
            with patch.object(s, "timed_centers", return_value=[1190]):
                return [(x, art) for x, art, _ in s.gallery_choices(f, IMAGES, "hunt", [], rows=words)]
        self.assertEqual(choices([banner]), [(1164, True)])
        self.assertEqual(choices([dict(banner, text="免费领取")]), [])
        self.assertEqual(choices([dict(banner, confidence=.89)]), [])
        f[:] = 0
        self.assertEqual(choices([banner]), [])

    def test_gallery_ignores_old_claim_card(self):
        f, _ = cup()
        for x in (184, 362):
            paste(f, "cup_d", x-36, 543)
        f[482:510, 281:404] = (67, 0, 249)
        self.assertEqual(s.gallery_cards(f, IMAGES, "D"), [(362, 575)])
        self.assertFalse(s.gallery_cards(f, IMAGES, "C"))
        self.assertFalse(s.gallery_cards(f, IMAGES, "hunt"))

    def test_candidates_need_fuel_and_correct_row(self):
        f, w = cup()
        w = [row("KTM", 736, 579), row("X-BOW GTX", 741, 597)]
        self.assertIsNone(s.candidate(f, w, CUP[2].car, False))
        f[389:414, 405:470] = (12, 240, 176)
        self.assertIsNone(s.candidate(f, w, CUP[2].car, False))
        f[632:657, 405:470] = (12, 240, 176)
        self.assertEqual(s.candidate(f, w, CUP[2].car, False).y, 557)
        self.assertIsNone(s.candidate(f, w, CUP[0].car, False))

    def test_same_brand_and_similar_models_are_not_interchangeable(self):
        f, _ = cup()
        f[389:414, 405:470] = (12, 240, 176)
        for label in ("APOLLO", "APOLLO N", "APOLLO EVO"):
            self.assertIsNone(s.candidate(f, [row(label, 744, 352)], "Apollo IE", False, CARS))
        self.assertIsNotNone(s.candidate(f, [row("APOLLO IE", 744, 352)], "Apollo IE", False, CARS))
        self.assertIsNone(s.candidate(f, [row("Glickenhaus 003S", 744, 352)], CUP[0].car, False, CARS))
        self.assertIsNotNone(s.candidate(f, [row("Ginetto G60", 744, 352)], CUP[1].car, False, CARS))

    def test_only_two_unique_right_edge_prefixes_can_request_an_inspection(self):
        card = s.Card(1048, 314, "LAMBOREGOIS", False)
        words = [dict(text="LAMBOR", box=[1237, 329, 39, 13], confidence=.98),
                 dict(text="EGOIS", box=[1233, 341, 46, 24], confidence=.87)]
        self.assertEqual(s.clipped_card_identity(card, words, CARS), "Lamborghini Egoista")
        self.assertIsNone(s.clipped_card_identity(card, words, [*CARS, {"title": "Lamborghini Egoista LE"}]))
        for other in (words[:1], [words[0], dict(words[1], text="EGO")],
                      [words[0], dict(words[1], confidence=.5)],
                      [words[0], dict(words[1], box=[1190, 341, 44, 24])]):
            self.assertIsNone(s.clipped_card_identity(card, other, CARS))
        self.assertIsNone(s.verified_name(cup()[0], words, IMAGES, "Lamborghini Egoista", CARS))

    def test_three_pack_targets_do_not_imply_drift(self):
        f = np.zeros((720, 1280, 3), dtype="uint8")
        w = []
        for c, label in zip((148, 448, 748, 1048), ("48", "49", "50", "")):
            w.extend([row("寻车赛事包", c, 282),
                      row(f"打破比赛用时纪录：{label}秒" if label else "漂移米数：500", c, 541)])
            f[468:506, c-35:c+35] = (21, 241, 186) if label else (167, 100, 2)
        self.assertEqual(list(s.hunt_badges(f, w).values()), [True, True, True, False])
        epic = [dict(r, text=r["text"].replace("寻车赛事包", "史诗寻车包+")) for r in w]
        self.assertEqual(s.hunt_badges(f, epic), s.hunt_badges(f, w))
        self.assertFalse(s.hunt_badges(f, [r for r in epic if "包" not in r["text"]]))

    def test_trial_route_is_a_local_copy(self):
        import json
        base = json.loads((ROOT/"data/generated/all_261_strategies_v2.json").read_bytes())["tracks"]["西部牧场"]["曲直高速"]
        saved = json.dumps(base)
        plan = hunt_drift_plan(base, s.MACH, 3097)
        self.assertEqual(json.dumps(base), saved)
        self.assertEqual([p["id"] for a, p in zip(base["actions"], plan["actions"]) if a != p],
                         ["x2_drift_sw", "curve_drift_sw", "late_drift_sw"])
        self.assertIs(hunt_drift_plan(base, s.MACH, 3096), base)
        self.assertIs(hunt_drift_plan(base, CUP[-1].car, 3097), base)
        other = dict(base, event_id=34)
        self.assertIs(hunt_drift_plan(other, s.MACH, 3097), other)

    def test_multiline_prizes_and_rotation(self):
        frame, rows = cup()
        self.assertEqual(s.cup_goals(frame, rows[::-1], IMAGES, CARS, "D"), CUP)
        self.assertEqual(s.rotation("D", CUP), "急速之争")
        self.assertIsNone(s.rotation("D", CUP[::-1]))
        self.assertEqual(s.cup_goals(frame, rows, IMAGES, CARS, "C"), ())
        self.assertEqual(s.cup_goals(frame, rows[:-1], IMAGES, CARS, "D"), ())
        rows[-1]["text"] = "KTM X-Bow GTR"
        self.assertEqual(s.cup_goals(frame, rows, IMAGES, CARS, "D"), ())

    def test_rotation_has_catalogued_models_and_all_track_aliases(self):
        from ma9_agent.daily_loot import Loot
        probe = Loot(None, ROOT, ROOT)
        probe.prepare_tracks()
        self.assertEqual(len(s.ROTATIONS), 4)
        for city, group in zip(("花都疾驰", "樱花港", "热带天堂", "沙漠高速"), s.ROTATIONS):
            self.assertEqual(len(group), len(s.GRADES))
            for grade, (label, *models) in zip(s.GRADES, group):
                with self.subTest(grade=grade, label=label):
                    goals = tuple(s.Goal(model or "未知", 0, 1, 1) for model in models)
                    self.assertEqual(s.rotation(grade, goals), label)
                    for car in filter(None, models):
                        self.assertEqual(s.identify(car, CARS, grade), car)
                    hit = probe.recognizer.recognize_from_lines([city, label])
                    self.assertTrue(hit.in_strategy_catalog)
                    self.assertEqual(hit.city, city)
        self.assertFalse(probe.recognizer.recognize_from_lines(["城市穿梭"]).matched)
        self.assertNotEqual(probe.recognizer.recognize_from_lines(["花都疾驰", "城市穿梭"]).track,
                            probe.recognizer.recognize_from_lines(["樱花港", "城市穿梭"]).track)

    def test_must_win_and_have_token_art(self):
        frame, rows = cup()
        rows[-2]["text"] = "比赛用时纪录："
        self.assertFalse(s.cup_goals(frame, rows, IMAGES, CARS, "D"))
        frame, rows = cup()
        frame[300:420, 732:915] = 0
        self.assertFalse(s.cup_goals(frame, rows, IMAGES, CARS, "D"))

    def test_conflicting_counter_is_never_zero(self):
        f, w = cup()
        for text in ("1/2", "9/2"):
            self.assertFalse(s.cup_goals(f, w+[row(text, 822, 484)], IMAGES, CARS, "D"))
        self.assertIsNone(s.fraction([row("0/1", 10, 10, .4)], (0, 0, 40, 40)))

    def test_repeat_symbol_requires_entire_yellow_counter(self):
        f, w = cup()
        w[-3]["text"] = "の1/2"
        issues = []
        self.assertFalse(s.cup_goals(f, w, IMAGES, CARS, "D", issues=issues))
        self.assertEqual(issues, ["第 3 栏 KTM X-Bow GTX 的胜场未确认（の1/2）"])
        paste(f, "one_of_two", 783, 463)
        got = s.cup_goals(f, w, IMAGES, CARS, "D")
        self.assertEqual(got[-1], replace(CUP[-1], done=1))
        w[-3]["text"] = "的1/2"
        self.assertEqual(s.cup_goals(f, w, IMAGES, CARS, "D"), got)
        self.assertFalse(s.cup_goals(f, w+[row("0/2", 822, 484, .1)], IMAGES, CARS, "D"))
        w[-3]["text"] = "の2/2"
        self.assertFalse(s.cup_goals(f, w, IMAGES, CARS, "D"))

    def test_spend_veto_preserved(self):
        f, w = cup()
        clean = reward_labels(f, w, IMAGES, False)
        self.assertFalse(any(a["text"] == "蓝币" for a in clean))
        for line in (row("蓝币", 781, 316), row("购买", 278, 280, .05), row("确认支付", 420, 405)):
            self.assertTrue(guard_reason(f, reward_labels(f, w+[line], IMAGES, False)))

    def test_ticket_glyph_and_cost_are_specific(self):
        f, w = cup()
        w.append(row("8/10+", 1160, 104))
        self.assertIsNone(s.tickets(f, w, IMAGES))
        paste(f, "tickets", 1076, 90)
        self.assertEqual(s.tickets(f, w, IMAGES), 8)
        self.assertIsNone(s.tickets(f, w + [row("9/10", 1156, 108)], IMAGES))
        paste(f, "cost_one", 230, 176)
        paste(f, "start_two", 1047, 622)
        self.assertEqual(s.ticket_cost(f, IMAGES), 1)
        self.assertEqual(s.ticket_cost(f, IMAGES, True), 2)
        self.assertIsNone(s.start_status(f, [row("开始今1", 1100, 656)], IMAGES, 2))
        self.assertIsNone(s.start_status(f, [row("开始今2", 1100, 656)], IMAGES, 1))
        self.assertIsNone(s.start_status(f, [row("开始今2", 1100, 656), row("50", 1160, 655)], IMAGES, 2))

    def test_long_title_and_wrong_event(self):
        rows = [row("寻车赛事：Ford Mustang Mach", 327, 214), row("E1400", 152, 268)]
        self.assertEqual(s.event_title(rows, CARS, True), s.MACH)
        self.assertIsNone(s.event_title(rows[:-1], CARS, True))
        self.assertIsNone(s.event_title([row("D级进阶包", 231, 147)], CARS))

    def test_hunt_rotation_needs_the_full_event_and_model(self):
        for name in ("Nissan GTR-50 italdesign", "NISSAN GT-R50 ITALDESIGN", "Nissan GT-R50 by Italdesign"):
            with self.subTest(name=name):
                w = [row("寻车赛事：" + name, 301, 141)]
                self.assertEqual(s.event_title(w, CARS), s.GTR50)
                self.assertEqual(s.identify(name, CARS), s.GTR50)
        w = [row("寻车赛事：Nissan GT-R50", 308, 215), row("Italdesign", 183, 258)]
        self.assertEqual(s.event_title(w, CARS, True), s.GTR50)
        self.assertIsNone(s.event_title(w[:1], CARS, True))
        for title in ("JDM特殊赛事：Nissan Skyline GT-R R34", "惊艳亮相：Bugatti Chiron Pur Sport",
                      "狂飙寻宝：Hennessey Venom GT", "星路挑战赛：McLaren Speedtail",
                      "周末爆冲：Mazda RX-7 Spirit R", "寻车赛事包：Nissan GT-R50 Italdesign",
                      "寻车赛事：Nissan GT-R50 Italdesign充值奖励", "寻车赛事：GT-R"):
            self.assertIsNone(s.event_title([row(title, 411, 150)], CARS), title)

    def test_hunt_headings_and_dedicated_modes(self):
        from ma9_agent.daily_condition_event import is_excluded_daily_title
        for prefix, car in (("寻车赛事", "Nissan GT-R Nismo"), ("史诗寻车", "Mazda RX-7 Spirit R")):
            title = prefix + "：" + car
            self.assertTrue(is_excluded_daily_title(title))
            self.assertTrue(is_excluded_daily_title(car, prefix + "活动规则"))
            self.assertIsNone(s.event_title([row(title, 360, 141)], ()))
            for width, height in ((1280, 720), (1280, 802), (1584, 720), (1600, 720)):
                frame = np.zeros((height, width, 3), np.uint8)
                with self.subTest(prefix=prefix, size=(width, height)):
                    self.assertEqual(s.event_title([row(title, 360, 141)], CARS, frame=frame), car)
                    overlap = [row(prefix + ":" + car[0], 150, 230), row(car, 170, 228)]
                    self.assertEqual(s.event_title(overlap, CARS, True, frame=frame), car)
                    wrapped = [row(prefix + "：", 150, 270), row(car, 150, 290)]
                    self.assertEqual(s.event_title(wrapped, CARS, True, frame=frame), car)
                    self.assertIsNone(s.event_title(wrapped[:1], CARS, True, frame=frame))
            for bad in (prefix + "包：" + car, title + "充值奖励", prefix + "：GT-R"):
                self.assertIsNone(s.event_title([row(bad, 350, 145)], CARS))
        for title in ("新年登录礼", "周末爆冲：Mazda RX-7 Spirit R", "巅峰赛事：Nissan GT-R Nismo",
                      "狂飙寻宝：Koenigsegg Chimera", "限时充值活动"):
            self.assertTrue(is_excluded_daily_title(title))
        self.assertFalse(is_excluded_daily_title("极速回溯：Pagani Huayra R"))
        self.assertTrue(is_excluded_daily_title("极速回溯：Pagani Huayra R", "专属排名赛事"))

    def test_engine_hunt_objectives_and_ticket_checks(self):
        from ma9_agent.engine.chart import Finish, Wait
        from ma9_agent.engine.daily_event_flow import HuntRound
        from ma9_agent.engine.daily_event_pages import condition_event_hub, daily_hunt_hub
        from ma9_agent.engine.evidence import Observation
        from ma9_agent.engine.hunt_session import HuntSession, hunt_hub
        from test_hunt_objectives import Strip

        for prefix, car in (("史诗寻车", "Mazda RX-7 Spirit R"), ("寻车赛事", "Nissan GT-R Nismo")):
            with self.subTest(prefix=prefix):
                strip = Strip()
                strip.rows[0]["text"] = prefix + "：" + car
                strip.add("打破比赛用时纪录：35秒", prefix + "包+", None, "green")
                strip.add("使用" + car + "完成比赛", prefix + "包", None, "blue")
                view = strip.read(expected_title=car)
                timed, finish = view.cards
                self.assertEqual((timed.reward, timed.target_ms, timed.met), ("pack", None, True))
                self.assertEqual((finish.reward, finish.car, finish.met), ("pack", car, False))
                self.assertIsNone(strip.read(expected_title="Nissan Z GT4"))
                obs = Observation(1, 0., strip.frame, tuple(strip.rows))
                self.assertIsNone(condition_event_hub(obs, vehicles=CARS))
                read = daily_hunt_hub(obs, vehicles=CARS)
                self.assertEqual((read.facts["event_kind"], read.facts["car_title"]), ("hunt", car))
                state = HuntSession(ranked=False, plan=object())
                run = SimpleNamespace(memo=HuntRound(SimpleNamespace(hunt_session=state)), purse=Mock())
                now = SimpleNamespace(read=read, facts=dict(read.facts, tickets=0, ticket_cost=2))
                result = hunt_hub(run, now)
                self.assertIsInstance(result, Finish)
                self.assertEqual(result.facts["reason"], "insufficient_tickets")
                for cost in (0, None, 3):
                    now.facts.update(tickets=10, ticket_cost=cost)
                    self.assertIsInstance(hunt_hub(run, now), Wait)
                strip.rows[0] = dict(strip.rows[0], text=prefix + "包：" + car)
                self.assertIsNone(strip.read())
                self.assertIsNone(daily_hunt_hub(replace(obs, rows=tuple(strip.rows)), vehicles=CARS))

    def test_engine_wrapped_hunt_and_rank_prize_evidence(self):
        from ma9_agent.engine.daily_event_pages import match_gallery_daily_entry
        from ma9_agent.engine.evidence import Observation
        from ma9_agent.engine.hunt_ranking import hunt_rank_hub
        from test_hunt_ranking import extra, hub

        frame = np.zeros((720, 1280, 3), np.uint8)
        obs = Observation(1, 0., frame, (row("史诗寻车：", 150, 270), row("Mazda RX-7 Spirit R", 150, 290),
                                        row("精选奖励", 1140, 220), row("进入", 510, 660)))
        entry = match_gallery_daily_entry(obs, hunt_any=True, vehicles=CARS)
        self.assertEqual(entry.title, "Mazda RX-7 Spirit R")
        self.assertIsNone(match_gallery_daily_entry(replace(obs, rows=obs.rows[1:]), hunt_any=True, vehicles=CARS))
        ranked = hub()
        rows = tuple(dict(r, text="史诗寻车包") if r["text"] == "寻车赛事包" else r for r in ranked.rows)
        ranked = replace(ranked, rows=rows)
        self.assertEqual(hunt_rank_hub(ranked).status, "new")
        for token in ("购买", "¥6", "蓝币"):
            unsafe = hunt_rank_hub(extra(ranked, row(token, 900, 530)))
            self.assertEqual((unsafe.status, unsafe.explained), ("unknown", ()))

    def test_weekend_rail_uses_kind_and_catalog_not_adjacent_events(self):
        from ma9_agent.season_entry import find_sidebar_card, match_catalog_car
        mazda = "Mazda RX-7 Spirit R"
        for name in ("Koenigsegg Chimera", "Pagani Huayra R", "Nissan GT-R Nismo", mazda):
            self.assertEqual(match_catalog_car(name, CARS), name)
            self.assertIsNone(match_catalog_car(name, ()))
        rail = [row("Koenigsegg Chimera", 175, 120), row("狂飙寻宝", 175, 164),
                row(mazda, 175, 283), row("周末爆冲", 175, 327)]
        self.assertEqual(find_sidebar_card(rail, CARS, kind="weekend_rampage")[0], mazda)
        self.assertIsNone(find_sidebar_card(rail, CARS, kind="special_event"))
        self.assertIsNone(find_sidebar_card(rail, (), kind="weekend_rampage"))

    def test_retry_gap_requires_first_row_and_unambiguous_time(self):
        w = [row("01:25.043", 1120, 210), row("01:25.151", 1115, 253)]
        self.assertEqual(result_gap_ms(w, "01:25.151"), 108)
        for rows in (w[1:], w+[row("00:42.222", 1110, 207)], [row("01:25.043", 1110, 210, .75)],
                     [row("01:25.152", 1110, 210)], [row("00:00.000", 1110, 210)]):
            self.assertIsNone(result_gap_ms(rows, "01:25.151"))

    def test_marquee_wrap_needs_an_intact_blueprint_and_exact_endpoints(self):
        car = "Automobili Pininfarina Battista Edizione Nino Farina"
        for variant in ("valid", "other_photo", "wrong_head", "weak", "overlap", "other_rating", "gap",
                        "missing_figure", "other_tail"):
            with self.subTest(variant=variant):
                frame = np.zeros((720,1280,3),np.uint8)
                thumb = frame[101:172,78:147]
                thumb[:] = np.random.default_rng(340).integers(0,255,thumb.shape,dtype=np.uint8)
                scroll = s.ScrollingTitle()
                def read(brand, model, extra=None, rating="3,030", score=.98):
                    fields = [dict(text=brand,box=[172,109,222,23],confidence=.98),
                              dict(text=model,box=[172,133,152,27],confidence=score),
                              row(rating,987,148)]
                    if extra:
                        fields.append(extra)
                    return scroll.prove(fields,car,CARS,frame=frame)
                self.assertIsNone(read("TOMOBILI PININFARINA", "BATTISTA EDIZIONE"))
                if variant != "gap":
                    self.assertIsNone(read("AUTOMOBILI PININF", "EDIZIONE NINO FARI"))
                if variant == "other_photo":
                    thumb[:] = 255-thumb
                elif variant == "missing_figure":
                    thumb[:] = 0
                head = dict(text="BX" if variant=="wrong_head" else "BA",
                            box=[224 if variant=="overlap" else 373,131,39,33],confidence=.98)
                self.assertIsNone(read("AUTOMOBILI PININFARI", "NINO FARINO" if variant=="other_tail" else "NINO FARINA",
                                       head, "3,040" if variant=="other_rating" else "3,030",
                                       .82 if variant=="weak" else .98))
                self.assertFalse(scroll.proved)
                self.assertEqual(read("TOMOBILI PININFARINA", "BATTISTA EDIZI"), 3030 if variant=="valid" else None)

    def test_two_name_strips_on_tall_panels_do_not_include_stars(self):
        from ma9_agent.n74 import candidate_car
        car = "Automobili Pininfarina Battista Edizione Nino Farina"
        for height in (754,802,854,960):
            for factor in s.template_scales(height):
                with self.subTest(height=height,factor=factor):
                    frame = np.zeros((height,1280,3),np.uint8)
                    scroll = s.ScrollingTitle()
                    def observe(brand, model):
                        fields = [row(brand,266,round(119*factor)),row(model,265,round(146*factor)),
                                  row("3,030",987,round(148*factor)),row("日",452,round(96*factor))]
                        return fields,scroll.prove(fields,car,CARS,frame=frame)
                    self.assertIsNone(observe("Automobili Pininfarin","TA EDIZIONE NINO F")[1])
                    self.assertIsNone(observe("Tomobili Pininfarina","NE NINO FARINA")[1])
                    fields,rating = observe("Automobili Pininf","BATTISTA EDIZIONE")
                    self.assertEqual(rating,3030)
                    self.assertEqual(candidate_car(fields,CARS,frame=frame),car)

    def test_full_title_is_not_carried_to_another_blueprint_or_visible_typo(self):
        car = "Automobili Pininfarina Battista Edizione Nino Farina"
        scroll = s.ScrollingTitle()
        frame = np.zeros((720,1280,3),np.uint8)
        frame[101:172,78:147] = np.random.default_rng(901).integers(0,255,(71,69,3),dtype=np.uint8)
        def read(brand,model, *, x=170):
            words = [dict(text=brand,box=[x,108,181,23],confidence=.98),
                     dict(text=model,box=[211,132,197,26],confidence=.98),row("3,030",976,149)]
            return scroll.prove(words, car, CARS, frame=frame)
        self.assertIsNone(read("DBILI PININFARINA","BATTISTA EDIZI"))
        self.assertIsNone(read("Automobili Pininfarin","TA EDIZIONE NINO F"))
        self.assertIsNone(read("Tomobili Pininfarina","NE NINO FARINA"))
        self.assertEqual(read("Automobili Pininf","BATTISTA EDIZIONE"),3030)
        self.assertEqual(read("DBILI PININFARINA","BATTISTA EDIZI"),3030)
        self.assertIsNone(read("DBILI PININFARINA","BATTISTA EDIZI", x=184))
        self.assertIsNone(read("MOBILI PININFARINA","BATTISTX EDIZI"))
        self.assertIsNone(read("MOBILI PININFARINA","BATTISTA"))
        frame[101:172,78:147] = 255-frame[101:172,78:147]
        self.assertIsNone(read("Automobili Pininf","BATTISTA EDIZIONE"))

    def test_two_moving_name_rows_need_complete_unique_coverage(self):
        car = "Automobili Pininfarina Battista Edizione Nino Farina"
        def read(scroll, brand, model, rating="3,030", score=.98, catalog=CARS):
            words = [row(brand,266,119), row(model,265,145,score), row(rating,987,148)]
            return scroll.prove(words, car, catalog)
        a = "Automobili Pininfarin", "TA EDIZIONE NINO F"
        b = "Tomobili Pininfarina", "NE NINO FARINA"
        c = "Automobili Pininf", "BATTISTA EDIZIONE"
        for variant in ("valid","gap","no_suffix","weak","other_rating","ambiguous","wrong_brand"):
            with self.subTest(variant=variant):
                scroll = s.ScrollingTitle()
                if variant != "gap":
                    self.assertIsNone(read(scroll, *a))
                if variant != "no_suffix":
                    self.assertIsNone(read(scroll, *b, rating="3,040" if variant=="other_rating" else "3,030",
                                           score=.82 if variant=="weak" else .98))
                extra = ({"title":"Another Battista Edizione"},) if variant=="ambiguous" else ()
                value = read(scroll,"Fakebrandname" if variant=="wrong_brand" else c[0],c[1],catalog=(*CARS,*extra))
                self.assertEqual(value, 3030 if variant=="valid" else None)
                if value:
                    self.assertIsNone(read(scroll, c[0],"BATTISTA"))
                    self.assertIsNone(read(scroll, *c, rating="3,040"))
                    self.assertIsNone(read(scroll, *c))

    def test_scrolling_name_requires_unique_prefix_suffix_and_same_rating(self):
        car = "Donkervoort D8 GTO Individual Series"
        scroll = s.ScrollingTitle()

        def read(part, rating="2,991", manufacturer="DONKERVOORT"):
            words = [row(manufacturer, 213, 120), row(part, 271, 146), row(rating, 985, 145)]
            return scroll.prove(words, car, CARS)

        self.assertIsNone(read("DIVIDUAL SERIES"))
        self.assertIsNone(read("DIVIDUAL SERIES"))
        self.assertIsNone(read("D8 GTO INDIVIDUAL", "2,992"))
        self.assertIsNone(read("D8 GTO INDIVIDUAL"))
        self.assertIsNone(read("DIVIDUAL SERIE"))
        self.assertIsNone(read("DIVIDUAL SERlES"))
        self.assertEqual(read("DIVIDUAL SERIES"), 2991)
        self.assertEqual(read("8 GTO INDIVIDUAL S"), 2991)
        self.assertIsNone(read("D8 GTO"))
        self.assertIsNone(read("DIVIDUAL SERIES", manufacturer="OTHER"))
        self.assertIsNone(read("D8 GTO INDIVIDUAL"))

    def test_grey_entry_does_not_reopen_expired_event(self):
        e = DailyEvents(SimpleNamespace(tasker=SimpleNamespace(stopping=False)), ROOT, ROOT,
                        SimpleNamespace(event="D", rounds=0))
        e.rows = [row("D级杯", 143, 216), row("进入", 430, 658)]
        e.frame = np.zeros((720, 1280, 3), dtype="uint8")
        e.frame[701:706, 359:520] = (18, 251, 195)
        e.frame[631:689, 338:532] = (200, 200, 200)
        self.assertFalse(e.enter_point())
        e.rows.append(row("05天02小时", 155, 152))
        self.assertFalse(e.enter_point())
        e.frame[631:689, 338:532] = (18, 251, 195)
        self.assertEqual(e.enter_point(), (430, 658))
        e.rows.pop()
        self.assertFalse(e.enter_point())

    def test_rolling_mach_needs_fixed_caption(self):
        f, _ = cup()
        rows = [row("Ford", 201, 120), row("USTANG MACH-E1", 270, 147), row("3,097", 954, 141)]
        self.assertIsNone(s.verified_name(f, rows, IMAGES, s.MACH, CARS))
        paste(f, "mach_plate", 76, 167)
        self.assertEqual(s.verified_name(f, rows, IMAGES, s.MACH, CARS), 3097)
        self.assertIsNone(s.verified_name(f, rows, IMAGES, "Ford GT", CARS))


class TestDailyPayout(unittest.TestCase):
    def setUp(self):
        self.before = Hub("D", 1, 8, (100, 300), CUP)
        self.ready = Ready(CUP[2].car, 1600, 3, 6, 8)
        self.after = Hub("D", 1, 7, (160, 1200), CUP[:2]+(replace(CUP[2], done=1),))

    def test_tokens_and_counter_both_required(self):
        self.assertEqual(verify_receipt(self.before, self.after, self.ready), (True, 60))
        for altered in (dict(balance=(100, 1200)), dict(balance=(161, 1200)),
                        dict(goals=CUP), dict(title="C"), dict(tickets=6), dict(price=2),
                        dict(goals=CUP[::-1]), dict(balance=(160, 2))):
            with self.subTest(altered=altered), self.assertRaises(RuntimeError):
                verify_receipt(self.before, replace(self.after, **altered), self.ready)

    def test_loss_and_fresh_ticket(self):
        after = replace(self.before, balance=(100, 450))
        self.assertEqual(verify_receipt(self.before, after, self.ready), (False, 0))
        self.assertEqual(verify_receipt(self.before, replace(self.after, tickets=8), self.ready), (True, 60))

    def test_hunt_does_not_accept_blue_deduction(self):
        before = Hub(s.MACH, 2, 5, (100, 300), ())
        after = Hub(s.MACH, 2, 3, (100, 420), ())
        ready = Ready(s.MACH, 3000, 3, 5, 5)
        self.assertEqual(verify_receipt(before, after, ready), (True, 0))
        with self.assertRaises(RuntimeError):
            verify_receipt(before, replace(after, balance=(99, 420)), ready)


class TestRefill(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.before = Hub(s.MACH, 2, 1, (300, 2000), ())
        self.quote = Quote(1, 45, 300, 2000)
        self.after = Hub(s.MACH, 2, 10, (255, 2000), ())

    def test_only_once_when_short(self):
        self.assertTrue(allows(self.before, self.quote))
        self.assertTrue(allows(replace(self.before, tickets=0), replace(self.quote, tickets=0, price=50)))
        for before in (replace(self.before, tickets=2), replace(self.before, price=1),
                       replace(self.before, balance=(300, 2001)), replace(self.before, price=3)):
            self.assertFalse(allows(before, self.quote))
        for invalid in (dict(price=50), dict(price=100), dict(blue=20), dict(coins=9), dict(tickets=0)):
            self.assertFalse(allows(self.before, replace(self.quote, **invalid)))
        self.assertFalse(allows(replace(self.before, tickets=7), Quote(7, 15, 300, 2000)))
        for enabled in (False, None, 1, "true"):
            with self.assertRaises(RuntimeError):
                Refill(self.root, enabled).reserve(self.before, self.quote)
        self.assertFalse((self.root/"config").exists())
        book = Refill(self.root, True)
        path = book.reserve(self.before, self.quote)
        book.confirm(path, self.before, self.after, self.quote)
        with self.assertRaises(RuntimeError):
            book.reserve(self.before, self.quote)

    def test_unverified_receipt_blocks_restart(self):
        book = Refill(self.root, True)
        path = book.reserve(self.before, self.quote)
        for wrong in (dict(tickets=9), dict(balance=(255, 1900)), dict(balance=(254, 2000)),
                      dict(title="D"), dict(price=1)):
            with self.assertRaises(RuntimeError):
                book.confirm(path, self.before, replace(self.after, **wrong), self.quote)
        with self.assertRaises(RuntimeError):
            Refill(self.root, True).check()
        book.confirm(path, self.before, self.after, self.quote)
        Refill(self.root, True).check()

    def notice(self):
        f = np.zeros((720, 1280, 3), dtype="uint8")
        paste(f, "refill_title", 496, 153)
        paste(f, "tickets_full", 560, 246)
        paste(f, "refill_close", 1131, 151)
        w = [row("补充票券", 579, 182), row("10/10", 681, 275),
             row("太棒了！你的票券已满。", 625, 411), row("比赛等你来战。开始比赛吧！", 624, 455)]
        return f, w

    def test_ticket_receipt_requires_full_caption_debit_and_close(self):
        f, w = self.notice()
        with patch("ma9_agent.daily_event_tickets.parse_top_bar_currencies",
                   return_value=dict(blue_tokens=255, coins=2000)):
            self.assertEqual(full_notice(f, w, IMAGES, self.quote), (1160, 181))
            self.assertIsNone(full_notice(f, w, IMAGES, replace(self.quote, price=50)))
            self.assertIsNone(full_notice(f, w, IMAGES, replace(self.quote, coins=2001)))
            for bad in (w[:-1], w+[row("购买", 488, 491, .05)], w+[row("确认", 661, 200)],
                        w+[row("1/10", 693, 271)]):
                self.assertIsNone(full_notice(f, bad, IMAGES, self.quote))
            f[141:221, 1120:1206] = 0
            self.assertIsNone(full_notice(f, w, IMAGES, self.quote))

    def test_restart_only_closes_exact_full_notice_and_keeps_budget_spent(self):
        path = Refill(self.root, True).reserve(self.before, self.quote)
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        session = DailyEvents(ctx, ROOT, self.root, SimpleNamespace(event="hunt", rounds=1))
        session.refill = Refill(self.root, False)
        session.frame, session.rows = self.notice()
        session.text = "".join(r["text"] for r in session.rows)
        session.read, session.tap, session.note = Mock(), Mock(), Mock()
        session.stable_hub = Mock(return_value=self.after)
        with patch("ma9_agent.daily_event_tickets.parse_top_bar_currencies",
                   return_value=dict(blue_tokens=255, coins=2000)):
            session.resume_refill()
        session.tap.assert_called_once_with(1160, 181, "关闭票券已满提示")
        self.assertTrue(path.with_suffix(".verified").exists())
        self.assertTrue(session.refill.spent)
        self.assertEqual(session.base, self.after)
        with self.assertRaises(RuntimeError):
            session.resume_refill()
        session.tap.assert_called_once()

    def test_tile_alone_never_authorizes_purchase(self):
        f = np.zeros((720, 1280, 3), dtype="uint8")
        f[462:541, 94:431] = (18, 251, 195)
        paste(f, "refill_title", 496, 153)
        paste(f, "refill_blue", 216, 483)
        paste(f, "refill_all", 192, 431)
        w = [row("补充票券", 578, 182), row("补充等待时间", 543, 260),
             row("你想立即补满吗？", 637, 395), row("所有票券", 262, 445),
             row("每日免费补充", 661, 445), row("购买", 567, 488), row("传奇通行证", 610, 518),
             row("1张票券", 1013, 445), row("观看广告", 1009, 502),
             row("1/10", 655, 325), row("▲45", 268, 502), row("05分40秒", 712, 260)]
        price = [row("45", 278, 500, .99)]
        self.assertIsNone(parse_quote(f, w, price, IMAGES))
        with patch("ma9_agent.daily_event_tickets.parse_top_bar_currencies",
                   return_value=dict(blue_tokens=300, coins=2000)):
            self.assertEqual(parse_quote(f, w, price, IMAGES), self.quote)
            for bad in ([], [row("50", 280, 500, .99)], [row("45", 280, 500, .92)], price*2):
                self.assertIsNone(parse_quote(f, w, bad, IMAGES))
            for bad in (w[:-1], w[:-1]+[row("08秒", 700, 260)], w+[row("确认", 621, 337, .1)],
                        w+[row("购买", 268, 496, .2)], w+[row("充值", 651, 625, .1)],
                        w+[row("2/10", 678, 326)], w+[row("蓝币", 281, 496)], w[1:]):
                self.assertIsNone(parse_quote(f, bad, price, IMAGES))
            f[483:525, 214:254] = 0
            self.assertIsNone(parse_quote(f, w, price, IMAGES))


class TestHuntResources(unittest.TestCase):
    def setUp(self):
        self.checks = HuntResources()
        self.ready = Ready(s.MACH, 3097, 5, 5, 5)
        self.hub = Hub(s.MACH, 2, 3, (123,456), ())

    def test_real_two_race_sequence_and_variable_recovery(self):
        for fuel in (4,5):
            checks = HuntResources()
            checks.observe_tickets(5)
            checks.verify_detail(self.ready)
            checks.settled(self.ready, self.hub)
            second = replace(self.ready, fuel=fuel, tickets=3)
            checks.verify_detail(second)
            checks.settled(second, replace(self.hub, tickets=1))
            self.assertEqual(checks.last_count, 1)
            self.assertEqual(checks.previous, second)

    def test_two_recoveries_require_time_even_if_separate_frames_agree(self):
        c = self.checks
        c.observe_tickets(3, now=10)
        c.observe_tickets(4, now=11)
        with self.assertRaisesRegex(RuntimeError, "回升过快"):
            c.observe_tickets(3, used=2, now=140)
        c.observe_tickets(2, used=2, now=141)
        c.observe_tickets(3, now=610)
        with self.assertRaisesRegex(RuntimeError, "开赛次数"):
            c.observe_tickets(1, now=611)
        c.reset_tickets()
        c.observe_tickets(10, now=620)

    def test_never_assume_fuel_cost_from_elapsed_time(self):
        c = self.checks
        c.verify_detail(self.ready)
        c.settled(self.ready, self.hub)
        for fields in (dict(fuel=0), dict(fuel=3), dict(capacity=6), dict(rating=3098), dict(car=s.GTR50)):
            with self.assertRaisesRegex(RuntimeError, "寻车"):
                c.verify_detail(replace(self.ready, tickets=3, **fields))
        self.assertEqual(c.last_count, 3)

    def test_no_free_ticket_immediately_after_a_full_meter(self):
        c = self.checks
        c.observe_tickets(10, now=10)
        with self.assertRaisesRegex(RuntimeError, "回升过快"):
            c.observe_tickets(9, used=2, now=99)
        c.observe_tickets(8, used=2, now=100)
        c.observe_tickets(9, now=610)

    def test_direct_hunt_detail_requires_two_matching_empty_readings(self):
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        args = SimpleNamespace(event="hunt", rounds=2, mode="race")
        with tempfile.TemporaryDirectory() as log:
            e = DailyEvents(ctx, ROOT, Path(log), args)
            e.tap, e.record, e.read, e.note, e.safe = (Mock() for _ in range(5))
            e.frame, e.rows = cup()
            e.text = "性能分 TOUCHDRIVE"
            e.reader.read = Mock(return_value=[])
            e.base, e.remaining, e.event = self.hub, 2, s.MACH
            e.find_car = Mock(return_value=s.MACH)
            e.race = Mock()
            det = SimpleNamespace(playable=False, blocked_reason=None, touchdrive_on=True,
                                  fuel_cur=0, fuel_max=5, to_dict=lambda: {})
            with patch.object(s, "verified_name", return_value=3097), \
                    patch.object(s, "tickets", return_value=3), \
                    patch.object(s, "start_status", return_value=det), \
                    patch("ma9_agent.daily_events.read_balances", return_value=self.hub.balance):
                self.assertTrue(e.play_event())
                e.read.assert_called_once()
                self.assertIsNone(e.ready)
                det.blocked_reason = "spend_prompt"
                with self.assertRaisesRegex(RuntimeError, "车辆可用状态"):
                    e.verify_car(s.MACH)
            e.race.assert_not_called()
            e.tap.assert_not_called()

    def test_last_second_recovery_requires_two_reads_before_one_start(self):
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        args = SimpleNamespace(event="hunt", rounds=2, mode="race")
        with tempfile.TemporaryDirectory() as log:
            e = DailyEvents(ctx, ROOT, Path(log), args)
            e.tap, e.record, e.read = Mock(), Mock(), Mock()
            e.base, e.remaining = self.hub, 2
            e.ready = replace(self.ready, fuel=4, tickets=3)
            e.hunt_resources.verify_detail(e.ready)
            restored = replace(e.ready, tickets=4, fuel=5)
            e.observe_detail = Mock(side_effect=[restored, e.ready])
            with self.assertRaisesRegex(RuntimeError, "复核不一致"):
                e.start_race()
            e.tap.assert_not_called()
            self.assertEqual(e.remaining, 2)
            e.observe_detail = Mock(return_value=restored)
            e.start_race()
            self.assertEqual((e.ready, e.remaining), (restored, 1))
            e.tap.assert_called_once()


class TestHuntRecoveryWait(unittest.TestCase):
    def setUp(self):
        self.log = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        self.args = SimpleNamespace(event="hunt", mode="race", rounds=3, refill=False, wait_recovery=True)
        self.e = e = DailyEvents(self.ctx, ROOT, self.log, self.args)
        e.text = "寻车赛事"
        self.now = 100.
        self.wall_offset = 0.
        self.clock = SimpleNamespace(monotonic=lambda: self.now, time=lambda: self.now+self.wall_offset,
                                     sleep=self.advance)
        self.enterContext(patch("ma9_agent.daily_events.time", self.clock))
        e.remaining, e.event = 3, s.MACH
        e.base = Hub(e.event, 2, 1, (123, 456), ())
        e.hunt_resources.observe_tickets(1)
        e.refill.pending = Mock(return_value=[])
        for method in ("tap", "read", "safe", "record", "note", "home_to_gallery", "refill_tickets",
                       "find_car", "verify_car", "race", "observe_hub"):
            setattr(e, method, Mock())
        e.race.return_value = False
        e.find_car.return_value = e.event
        e.verify_car.return_value = True

    def advance(self, seconds):
        self.now += seconds

    def test_wait_for_one_before_resuming_selection(self):
        e = self.e
        recovered = replace(e.base, tickets=2)
        e.observe_hub.side_effect = [e.base, e.base, recovered, None, recovered, recovered]
        self.assertFalse(e.play_event())
        self.assertAlmostEqual(self.now, 700.)
        self.assertEqual(e.hunt_resources.waited, 600)
        e.find_car.assert_called_once()
        e.verify_car.assert_called_once_with(s.MACH)
        e.race.assert_called_once_with(1, recovered)
        e.refill_tickets.assert_not_called()
        e.tap.assert_not_called()

    def test_only_a_real_wait_can_explain_multiple_credits(self):
        c = HuntResources()
        c.observe_tickets(0, now=100)
        with self.assertRaisesRegex(RuntimeError, "回升过快"):
            c.observe_tickets(2, now=699, after_wait=True)
        with self.assertRaisesRegex(RuntimeError, "开赛次数"):
            c.observe_tickets(2, now=1300)
        c.observe_tickets(2, now=1300, after_wait=True)
        c.observe_tickets(3, now=1301)
        with self.assertRaisesRegex(RuntimeError, "回升过快"):
            c.observe_tickets(4, now=1302)

    def test_zero_tickets_waits_twenty_minutes_and_does_not_retry_on_missing_credit(self):
        e = self.e
        e.base = replace(e.base, tickets=0)
        e.hunt_resources.reset_tickets()
        e.hunt_resources.observe_tickets(0)
        e.observe_hub.return_value = e.base
        self.assertFalse(e.play_event())
        self.assertAlmostEqual(self.now, 1300.)
        e.find_car.assert_not_called()
        e.refill_tickets.assert_not_called()
        e.race.assert_not_called()

    def test_no_wait_for_unknown_or_missing_car(self):
        e = self.e
        e.base = replace(e.base, tickets=2)
        e.find_car.return_value = None
        self.assertTrue(e.play_event())
        self.assertEqual(self.now, 100.)
        e.home_to_gallery.assert_not_called()
        e.race.assert_not_called()

    def test_real_empty_then_two_fuel_rechecks_at_most(self):
        e = self.e
        e.base = replace(e.base, tickets=2)
        e.hunt_resources.verify_detail(Ready(s.MACH,3097,0,5,2), empty=True)
        e.observe_hub.return_value = e.base
        e.verify_car.return_value = False
        self.assertTrue(e.play_event())
        self.assertEqual(e.hunt_resources.waited, (5+10)*60)
        self.assertEqual(e.verify_car.call_count, 3)
        self.assertEqual(e.hunt_resources.fuel_checks, 2)
        self.assertEqual(e.hunt_resources.delay(e.base,"A",fuel=True),0)
        e.race.assert_not_called()
        e.refill_tickets.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "性能分"):
            e.hunt_resources.verify_detail(Ready(s.MACH,3096,1,5,2))

    def test_last_unit_then_reselect_same_higher_class_car_and_respect_total_cap(self):
        e = self.e
        e.event = s.GTR50
        e.base = replace(e.base, title=s.GTR50, tickets=2)
        c = e.hunt_resources
        c.observe_tickets(2)
        c.previous = Ready(e.event, 3000, 1, 4, 4)
        self.assertEqual([c.delay(e.base,k,fuel=True)//60 for k in "DCBAS"],[5,10,15,20,30])
        self.assertEqual(c.delay(e.base,"?",fuel=True),0)
        after = replace(e.base, tickets=4)
        e.find_car.side_effect = [None, e.event]
        e.observe_hub.side_effect = [e.base, e.base, after, after]
        e.play_event()
        e.home_to_gallery.assert_called_once()
        self.assertEqual(c.waited, 1200)
        self.assertEqual(e.find_car.call_count, 2)
        e.verify_car.assert_called_once_with(s.GTR50)
        e.race.assert_called_once_with(1, after)
        c.waited = 3500
        self.assertEqual(c.delay(replace(after,tickets=0), "A", fuel=False),0)
        self.assertEqual(c.delay(after, "A", fuel=True),0)

    def test_no_action_on_stop_sleep_gap_or_changed_event(self):
        e = self.e
        e.observe_hub.return_value = e.base
        def stop(seconds):
            self.advance(seconds)
            (self.log/"STOP").touch()
        self.clock.sleep = stop
        with self.assertRaisesRegex(RuntimeError, "stop"):
            e.play_event()
        self.assertLessEqual(self.now, 100.1)
        (self.log/"STOP").unlink()
        self.clock.sleep = lambda seconds: self.advance(1800)
        with self.assertRaisesRegex(RuntimeError, "系统时间变化"):
            e.play_event()
        self.clock.sleep = self.advance
        e.observe_hub.side_effect = [e.base, e.base, replace(e.base, title=s.GTR50, tickets=2)]
        with self.assertRaisesRegex(RuntimeError, "余票复核"):
            e.play_event()
        e.tap.assert_not_called()
        e.find_car.assert_not_called()
        e.refill_tickets.assert_not_called()
        e.race.assert_not_called()

    def test_recovery_never_pairs_with_refill_preview_cups_or_one_click(self):
        for options in (dict(refill=True), dict(mode="preview",rounds=0), dict(event="cups"),
                        dict(available_only=True), dict(wait_recovery=1)):
            invalid = SimpleNamespace(**(vars(self.args) | options))
            with self.assertRaisesRegex(RuntimeError, "等自然恢复"):
                DailyEvents(self.ctx, ROOT, self.log, invalid)

    def test_pending_receipt_or_payment_after_wait_blocks_all_input(self):
        e = self.e
        e.observe_hub.return_value = e.base
        e.refill.pending.side_effect = [[], [Path("unconfirmed.json")]]
        with self.assertRaisesRegex(RuntimeError, "账本变化"):
            e.play_event()
        e.refill.pending.side_effect = None
        e.safe.side_effect = [None, None, RuntimeError("消费弹窗")]
        with self.assertRaisesRegex(RuntimeError, "消费弹窗"):
            e.play_event()
        e.find_car.assert_not_called()
        e.tap.assert_not_called()
        e.refill_tickets.assert_not_called()
        e.race.assert_not_called()

    def test_expired_activity_with_unchanged_title_is_not_resumed(self):
        e = self.e
        e.observe_hub.return_value = e.base
        def expire(seconds):
            self.advance(seconds)
            e.text = "寻车赛事已结束"
        self.clock.sleep = expire
        with self.assertRaisesRegex(RuntimeError, "已结束"):
            e.play_event()
        e.race.assert_not_called()
        e.tap.assert_not_called()


class TestAvailableTickets(unittest.TestCase):
    def setUp(self):
        from ma9_agent.daily_event_options import daily_event_options
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        self.args = daily_event_options(self.ctx, '{"kind":"cup","rounds":"available"}')
        self.session = e = DailyEvents(self.ctx, ROOT, Path(tmp), self.args)
        e.frame, e.rows = cup()
        e.text = "精选奖励"
        e.track_digest = "test"
        for key in ("prepare_tracks", "record", "note", "read", "tap", "swipe", "race", "refill_tickets"):
            setattr(e, key, Mock())
        e.gallery = Mock(return_value=True)
        e.hub_button = Mock(return_value=None)
        e.enter_point = Mock(return_value=None)
        e.safe = Mock()
        e.stable_hub = Mock()
        e.find_car = Mock(return_value=None)
        self.balance = (123, 456)
        self.enterContext(patch("ma9_agent.daily_events.read_balances", return_value=self.balance))
        self.tickets = self.enterContext(patch.object(s, "tickets", return_value=3))
        self.enterContext(patch.object(s, "gallery_cards", return_value=[]))
        self.enterContext(patch("ma9_agent.drive_recovery.DriveSession")).return_value.review.return_value = False

    def test_gallery_art_before_slots_and_skip_previously_seen_art(self):
        e = self.session
        seen = []
        e.frame[542:616, 305:419] = 119
        e.frame[542:616, 765:879] = 230
        with patch.object(s, "gallery_cards", return_value=[(362, 575)]), \
                patch.object(s, "timed_centers", return_value=[76, 362, 822, 1194]):
            self.assertTrue(e.preview_gallery_card(seen, allow_slots=True))
            self.assertEqual(e.tap.call_args.args[:2], (362, 575))
            self.assertFalse(e.preview_gallery_card(seen, allow_slots=False))
            self.assertTrue(e.preview_gallery_card(seen, allow_slots=True))
            self.assertEqual(e.tap.call_args.args[:2], (822, 575))
            self.assertFalse(e.preview_gallery_card(seen, allow_slots=True))
            self.assertEqual(e.tap.call_count, 2)
            self.assertEqual(len(seen), 2)

    def test_lost_countdown_changed_artwork_or_balance_cannot_trigger_tap(self):
        e = self.session
        with patch.object(s, "timed_centers", side_effect=[[400], []]):
            self.assertTrue(e.preview_gallery_card([], allow_slots=True))
        with patch.object(s, "timed_centers", return_value=[400]):
            e.read.side_effect = lambda *_: e.frame.fill(40)
            self.assertTrue(e.preview_gallery_card([], allow_slots=True))
            e.read.side_effect = None
            with patch.object(e, "gallery_snapshot", side_effect=[(self.balance, 3), ((1, 456), 3)]):
                with self.assertRaisesRegex(RuntimeError, "余额"):
                    e.preview_gallery_card([], allow_slots=True)
        e.tap.assert_not_called()

    def test_two_zero_ticket_frames_skip_without_touching_an_event(self):
        self.tickets.return_value = 0
        e = self.session
        self.assertTrue(e.play())
        self.assertGreaterEqual(self.tickets.call_count, 2)
        for action in (e.tap, e.swipe, e.stable_hub, e.find_car, e.refill_tickets, e.race):
            action.assert_not_called()

    def test_zero_then_recharged_is_not_a_skip(self):
        # First pair tests availability, second pair protects the entry itself.
        self.tickets.side_effect = [0, 1, 1, 1]
        e = self.session
        e.enter_point.return_value = (200, 670)
        e.title = Mock(return_value="D")
        e.tap.side_effect = lambda *a: setattr(e.hub_button, "return_value", (1140, 650))
        self.assertIsNone(e.navigate(allow_skip=True))
        e.tap.assert_called_once()

    def test_entry_vetoes_ticket_decrease_and_title_drift_before_tapping(self):
        e = self.session
        self.tickets.side_effect = [5, 4]
        with self.assertRaisesRegex(RuntimeError, "余票"):
            e._confirm_gallery_entry((400, 660), "D", lambda: "D", lambda: (400, 660))
        self.tickets.side_effect = None
        with self.assertRaisesRegex(RuntimeError, "赛事卡片变化"):
            e._confirm_gallery_entry((400, 660), "D", lambda: "B", lambda: (400, 660))
        e.tap.assert_not_called()

    def test_condition_discovery_rechecks_the_same_tile_as_cups(self):
        e = self.session
        with patch.object(s, "timed_centers", side_effect=[[400], [470]]):
            self.assertTrue(e.preview_gallery_card([], condition=True, allow_slots=True))
        e.tap.assert_not_called()

    def test_only_a_clean_list_can_skip_an_absent_event(self):
        e = self.session
        self.assertEqual(e.navigate(allow_skip=True), "unavailable")
        e.tap.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "没有找到可进入"):
            e.navigate()
        e.safe.side_effect = RuntimeError("消费弹窗")
        with self.assertRaisesRegex(RuntimeError, "消费弹窗"):
            e.navigate(allow_skip=True)
        e.safe.side_effect = None
        self.tickets.return_value = None
        with self.assertRaisesRegex(RuntimeError, "没有找到可进入"):
            e.navigate(allow_skip=True)

    def test_missing_grade_and_unusable_vehicles_do_not_block_next_grade(self):
        e = self.session
        e.navigate = Mock(side_effect=["unavailable", None, None, None, None])
        done = tuple(replace(g, done=g.total) for g in CUP)
        e.stable_hub.side_effect = [Hub(g, 1, 3, self.balance, done if g == "B" else CUP)
                                    for g in "CBAS"]
        self.assertTrue(e.play())
        self.assertEqual(e.find_car.call_count, 3)
        self.assertEqual(e.stable_hub.call_count, 4)
        e.race.assert_not_called()
        e.refill_tickets.assert_not_called()

    def test_unverified_hub_or_pending_purchase_never_skipped(self):
        e = self.session
        e.navigate = Mock(return_value=None)
        e.stable_hub.side_effect = RuntimeError("开赛票价未确认")
        with self.assertRaisesRegex(RuntimeError, "开赛票价"):
            e.play()
        e.navigate.assert_called_once()
        e.refill.pending = Mock(return_value=[Path("test.json")])
        with self.assertRaisesRegex(RuntimeError, "扣款待核对"):
            e.play()
        e.navigate.assert_called_once()
        e.race.assert_not_called()

    def test_home_return_rechecks_wallet_and_refuses_an_unknown_screen(self):
        e = self.session
        e.base = Hub("D", 1, 3, (1, 2), CUP)
        e.gallery.return_value = False
        e.any_hub = Mock(return_value=True)
        with patch("ma9_agent.daily_events._back_arrow", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "余额变化"):
                e.home_to_gallery(allow_hub=False)
        e.tap.assert_not_called()
        e.any_hub.return_value = False
        with self.assertRaisesRegex(RuntimeError, "未能安全返回"):
            e.home_to_gallery(allow_hub=False)
        e.tap.assert_not_called()

    def test_hunt_with_one_ticket_keeps_that_ticket_for_another_event(self):
        from ma9_agent.daily_event_options import daily_event_options
        args = daily_event_options(self.ctx, '{"kind":"hunt","rounds":"available"}')
        e = DailyEvents(self.ctx, ROOT, self.session.log, args)
        e.base = Hub(s.MACH, 2, 1, self.balance, ())
        e.event = s.MACH
        e.text = "寻车赛事"
        e.remaining = args.rounds
        e.find_car, e.refill_tickets, e.note = Mock(), Mock(), Mock()
        e.safe, e.read, e.record = Mock(), Mock(), Mock()
        e.observe_hub = Mock(return_value=e.base)
        self.assertFalse(e.play_event())
        self.assertEqual(e.observe_hub.call_count, 2)
        e.refill_tickets.assert_not_called()
        e.find_car.assert_not_called()
        recovered = replace(e.base, tickets=2)
        e.observe_hub.side_effect = [e.base, None, recovered, recovered]
        e.find_car.return_value = None
        self.assertTrue(e.play_event())
        e.find_car.assert_called_once()
        self.assertEqual(e.base, recovered)
        e.refill_tickets.assert_not_called()
        e.observe_hub.side_effect = [replace(e.base, balance=(1,1))]
        with self.assertRaisesRegex(RuntimeError, "余额变化"):
            e.recheck_hunt_hub()
        args.refill = True
        with self.assertRaisesRegex(RuntimeError, "不允许补票"):
            DailyEvents(self.ctx, ROOT, self.session.log, args)

    def test_available_handoff_waits_for_matching_meter_and_rejects_loss(self):
        e = self.session
        e.base = Hub("D", 1, 3, self.balance, CUP)
        self.tickets.side_effect = [None, 3, 4, 4]
        e.finish_available()
        self.assertEqual(self.tickets.call_count, 4)
        self.tickets.side_effect = [2]
        with self.assertRaisesRegex(RuntimeError, "活动票数异常"):
            e.finish_available()
        self.tickets.side_effect = [None]*5
        with self.assertRaisesRegex(RuntimeError, "交接前"):
            e.finish_available()
        e.tap.assert_not_called()

class TestDailyLoop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        self.args = SimpleNamespace(event="D", rounds=3, mode="race")
        self.session = DailyEvents(self.ctx, ROOT, self.tmp, self.args)
        self.session.base = Hub("D", 1, 3, (500, 4000), CUP)
        self.session.remaining = 3
        self.session.ready = Ready(CUP[0].car, 2100, 4, 5, 3)
        for name in ("read", "tap", "note", "refill_tickets", "verify_car", "find_car", "race"):
            setattr(self.session, name, Mock())

    def test_pin_survives_navigation_and_rejects_changed_hunt(self):
        args = SimpleNamespace(event="hunt", mode="preview", rounds=0, hunt_car="Nissan GT-R50 Italdesign")
        e = DailyEvents(self.ctx, ROOT, self.tmp, args)
        self.assertTrue(e.wanted(s.GTR50))
        self.assertFalse(e.wanted(s.MACH))
        self.assertFalse(e.wanted("Nissan Skyline GT-R R34"))
        e.event = None
        self.assertFalse(e.wanted("Nissan GT-R Nismo"))
        for target in ("GT-R", "", "寻车赛事 Nissan GTR-50 Italdesign"):
            args.hunt_car = target
            with self.assertRaises(RuntimeError):
                DailyEvents(self.ctx, ROOT, self.tmp, args)
        args.hunt_car = None
        e = DailyEvents(self.ctx, ROOT, self.tmp, args)
        self.assertTrue(e.wanted(s.MACH))
        e.event = s.MACH
        self.assertFalse(e.wanted(s.GTR50))

    def test_hunt_selection_does_not_switch_cars_between_events(self):
        mazda, nissan = "Mazda RX-7 Spirit R", "Nissan GT-R Nismo"
        args = SimpleNamespace(event="hunt", mode="preview", rounds=0, hunt_car=mazda)
        e = DailyEvents(self.ctx, ROOT, self.tmp, args)
        e.frame = np.zeros((720, 1584, 3), np.uint8)
        e._active_enter_button = Mock(return_value=(755, 660))
        for name in ("寻车赛事：" + nissan, "周末爆冲：" + mazda, "史诗寻车包：" + mazda):
            e.rows = [row(name, 340, 226)]
            self.assertIsNone(e.enter_point())
        e._active_enter_button.assert_not_called()
        e.rows = [row("史诗寻车：" + mazda, 340, 226)]
        self.assertEqual(e.enter_point(), (755, 660))
        e.hunt_car, e.event = None, e.title(True)
        self.assertFalse(e.wanted(nissan))
        e.vehicles = ()
        self.assertIsNone(e.enter_point())

    def test_retry_is_deferred_for_other_cars_and_spent_once(self):
        e = self.session
        e.args.retry_close, e.gap_ms, e.map_conflict = True, 108, False
        e.record = Mock()
        e.cup_outcome(e.base, False)
        self.assertEqual(e.retry_due, {CUP[0].car})
        self.assertEqual(e.available(CUP), [CUP[1].car, CUP[2].car])
        e.skipped.update((CUP[1].car, CUP[2].car))
        self.assertEqual(e.available(CUP), [CUP[0].car])
        e.cup_outcome(e.base, False)
        self.assertFalse(e.available(CUP))
        self.assertEqual(e.retried, {CUP[0].car})
        self.assertFalse(e.retry_due)

    def test_no_bonus_attempt_for_big_miss_unreadable_map_or_exhausted_cap(self):
        e = self.session
        e.record = Mock()
        for gap, retry, remain, misses, conflict, expected in (
                (1500, True, 1, 0, False, True), (1501, True, 1, 0, False, False),
                (None, True, 1, 0, False, False), (0, True, 1, 0, False, False),
                (10, False, 1, 0, False, False), (10, True, 0, 0, False, False),
                (10, True, 1, 1, False, False), (10, True, 1, 0, True, False)):
            e.retry_due.clear()
            e.skipped.clear()
            e.args.retry_close, e.gap_ms, e.remaining = retry, gap, remain
            e.map_misses, e.map_conflict = misses, conflict
            e.cup_outcome(e.base, False)
            self.assertEqual(bool(e.retry_due), expected)
            self.assertEqual(bool(e.skipped), not expected)

    def test_previous_win_allows_one_retry_even_after_a_large_loss(self):
        e = self.session
        e.record = Mock()
        e.args.retry_close, e.gap_ms, e.map_conflict = True, 7401, False
        e.ready = replace(e.ready, car=CUP[1].car)
        before = replace(e.base, goals=(CUP[0], replace(CUP[1], done=1), CUP[2]))
        e.cup_outcome(before, False)
        self.assertEqual(e.retry_due, {e.ready.car})
        e.cup_outcome(before, True)
        self.assertFalse(e.retry_due)
        self.assertEqual(e.retried, {e.ready.car})
        e.cup_outcome(before, False)
        self.assertFalse(e.retry_due)

    def test_no_paid_refill_solely_for_a_second_chance(self):
        e = self.session
        e.retry_due.add(e.ready.car)
        e.skipped.update((CUP[1].car, CUP[2].car))
        e.refill.enabled = True
        e.base = replace(e.base, tickets=0)
        self.assertTrue(e.play_event())
        e.refill_tickets.assert_not_called()
        e.find_car.assert_not_called()
        e.race.assert_not_called()

    def test_totals_never_count_old_wins_or_a_natural_ticket_as_new_income(self):
        e = self.session
        e.record = Mock()
        e.receipts = [dict(tickets_used=1, tokens=0, cup_win=False, retry=False),
                      dict(tickets_used=1, tokens=75, cup_win=True, retry=True)]
        e.report_totals({"D": [5, 5], "C": [4, 5]})
        e.record.assert_called_once_with("event_totals", rounds=2, tickets_used=2,
                                         tickets_left=3, cup_wins=1, retries=1, tokens=75,
                                         progress={"D": [5, 5], "C": [4, 5]})
        self.assertIn("胜场奖励 +75 蓝币", e.note.call_args.args[0])

    def test_missing_regular_cars_recheck_hub_before_a_deferred_retry(self):
        e = self.session
        e.retry_due.add(e.ready.car)
        e.find_car.side_effect = [None, e.ready.car]
        e.home_to_gallery, e.stable_hub = Mock(), Mock(return_value=e.base)
        e.race.return_value = False
        self.assertFalse(e.play_event())
        self.assertEqual(e.skipped, {CUP[1].car, CUP[2].car})
        e.home_to_gallery.assert_called_once()
        e.race.assert_called_once_with(1, e.base)

    def test_cup_loading_normalizes_traditional_character_but_still_needs_two_frames(self):
        session = self.session
        session.prepare_tracks()
        session.frame = np.zeros((720, 1280, 3), np.uint8)
        variants = iter(("櫻花城堡", "樱花城堡"))

        def read(delay):
            session.text = next(variants)
            session.rows = [row(session.text, 491, 309)]

        session.read.side_effect = read
        self.assertEqual(session.loading_map()["event_id"], 296)
        self.assertEqual(session.read.call_count, 2)

    def test_same_name_requires_correct_grade_and_two_landmarks_on_both_frames(self):
        session = self.session
        session.grade = "S"
        session.prepare_tracks()
        f = np.zeros((720, 1280, 3), np.uint8)
        w = [row("限时", 478, 106), row("赛事", 481, 181),
             row("S级杯", 494, 259), row("城市穿梭", 491, 309)]
        self.assertIsNone(s.cup_loading_city(f, w, IMAGES, "S"))
        paste(f, "osaka_top", 1010, 74)
        self.assertIsNone(s.cup_loading_city(f, w, IMAGES, "S"))
        paste(f, "osaka_base", 929, 334)
        self.assertEqual(s.cup_loading_city(f, w, IMAGES, "S"), "樱花港")
        self.assertIsNone(s.cup_loading_city(f, w, IMAGES, "A"))
        f[:] = 0
        paste(f, "osaka_bridge", 641, 212)
        paste(f, "osaka_base", 929, 334)
        self.assertIsNone(s.cup_loading_city(f, w, IMAGES, "S"))
        paste(f, "osaka_tower", 910, 153)
        self.assertEqual(s.cup_loading_city(f, w, IMAGES, "S"), "樱花港")
        for bad in (w[1:], w[:-1], w[:-1]+[row("城市穿梭", 491, 309, .77)]):
            self.assertIsNone(s.cup_loading_city(f, bad, IMAGES, "S"))
        session.frame, session.rows, session.text = f, w, "限时赛事S级杯城市穿梭"
        session.record = Mock()
        self.assertEqual(session.loading_map()["event_id"], 291)
        self.assertEqual(session.read.call_count, 2)
        session.rows = w+[row("花都疾驰", 951, 436)]
        session.read.reset_mock()
        with patch("ma9_agent.td_hud_reader.is_race_hud_alive") as hud:
            hud.side_effect = [SimpleNamespace(alive=x) for x in (False, False, True)]
            self.assertIsNone(session.loading_map())

    def test_no_race_when_done(self):
        s1 = self.session
        s1.base = replace(s1.base, goals=tuple(replace(g, done=g.total) for g in CUP))
        self.assertTrue(s1.play_event())
        s1.race.assert_not_called()
        s1.find_car.assert_not_called()
        s1.refill_tickets.assert_not_called()

    def test_diagnostic_names_page_and_field_without_clicking(self):
        e = self.session
        e.frame, e.rows = cup()
        e.text = "单人奖励比赛"
        e.n = 127
        e.hub_button = Mock(return_value=True)
        with self.assertRaisesRegex(RuntimeError, "D级杯.*单场票价.*剩余票数.*帧 127"):
            e.stable_hub()
        e.safe, e.record = Mock(), Mock()
        with self.assertRaisesRegex(RuntimeError, "D级杯.*004C.*车辆详情.*帧 127"):
            DailyEvents.verify_car(e, CUP[0].car)
        e.tap.assert_not_called()

    def test_loss_skips_only_that_car_and_never_refills_when_all_skipped(self):
        e = self.session
        # Race receipts also update the notification digest. Keep its data off the asset root.
        e.root = self.tmp
        e.race = DailyEvents.race.__get__(e)
        e.drive = Mock(return_value=True)
        e.bound_map = {"track": "急速之争"}
        e.controls = Mock(report={})
        e.map_conflict = False
        e.settle = Mock(side_effect=lambda _: setattr(e, "after", replace(e.base, tickets=2)))
        self.assertTrue(e.race(1, e.base))
        self.assertEqual(e.available(e.base.goals), [CUP[1].car, CUP[2].car])
        e.skipped.update(e.available(e.base.goals))
        e.base = replace(e.base, tickets=0)
        e.refill.enabled = True
        self.assertTrue(e.play_event())
        e.refill_tickets.assert_not_called()
        e.find_car.assert_not_called()

    def test_unreadable_map_records_settled_win_but_does_not_report_task_success(self):
        e = self.session
        e.record = Mock()
        e.drive = Mock(return_value=True)
        e.bound_map = {"track": None}
        e.controls = Mock(report={})
        e.map_conflict, e.map_misses = False, 1
        after = replace(e.base, tickets=2, balance=(655, 4010), goals=(replace(CUP[0], done=1), *CUP[1:]))
        e.settle = Mock(side_effect=lambda _: setattr(e, "after", after))
        with self.assertRaisesRegex(RuntimeError, "赛道未能连续确认.*本局已结算"):
            DailyEvents.race(e, 1, e.base)
        self.assertIs(e.base, after)
        self.assertEqual(e.record.call_args.args, ("race_receipt",))
        self.assertEqual(e.record.call_args.kwargs["tokens"], 155)
        e.tap.assert_not_called()

    def test_missing_first_vehicle_without_tickets_never_charges(self):
        e = self.session
        e.base = replace(e.base, tickets=0)
        e.ready = None
        e.refill = Refill(self.tmp, True)
        e.refill_tickets = DailyEvents.refill_tickets.__get__(e)
        e.find_car.return_value = None
        self.assertTrue(e.play_event())
        e.tap.assert_not_called()
        e.race.assert_not_called()
        self.assertFalse(e.refill.spent)

    def test_repeat_win_looks_back_one_page_and_rechecks_positions(self):
        e = self.session
        e.base = replace(e.base, goals=(replace(CUP[0], done=1), replace(CUP[1], done=1), CUP[2]))
        e.ready = replace(e.ready, car=CUP[1].car)
        e.frame, e.rows = cup()
        e.swipe, e.record, e.safe = Mock(), Mock(), Mock()
        e.observe_hub = Mock(return_value=e.base)
        e.hub_button = Mock(return_value=(1100, 650))
        e.car_list = Mock(return_value=True)
        card = s.Card(671, 557, CUP[1].car, False)
        with patch("ma9_agent.daily_events.read_balances", return_value=e.base.balance), \
                patch.object(s, "candidate", side_effect=[None, None, card, card]) as search:
            self.assertEqual(DailyEvents.find_car(e, e.base.goals), CUP[1].car)
        self.assertEqual(search.call_count, 4)
        e.swipe.assert_called_once_with((254, 311), (1001, 311), 620)
        self.assertEqual(e.tap.call_args.args[:2], (671, 557))
        self.assertEqual(e.tap.call_count, 2)

    def test_event_changes_do_not_clear_control_review(self):
        e = self.session
        e.controls, e.navigate = Mock(), Mock()
        e.controls.review.return_value = True
        e.stable_hub = Mock(return_value=replace(e.base, goals=CUP[::-1]))
        with self.assertRaisesRegex(RuntimeError, "操控后赛事状态变化"):
            e.play_event()
        e.controls.returned.assert_not_called()
        e.find_car.assert_not_called()
        e.race.assert_not_called()

    def test_only_our_proven_cup_rewards_exempted_for_touch_review(self):
        e = self.session
        frame, rows = cup()
        paste(frame, "tickets", 1076, 90)
        paste(frame, "cost_one", 230, 176)
        rows.extend([row("3/10", 1160, 104), row("比赛", 1095, 659)])
        e.reader = Mock()
        e.reader.read.return_value = rows
        area = (0, 0, 1280, 720)
        with patch("ma9_agent.daily_events.read_balances", return_value=e.base.balance):
            self.assertFalse(guard_reason(frame, e.control_rows(None, frame, area)))
            rows.append(row("购买", 571, 427, .02))
            self.assertEqual(guard_reason(frame, e.control_rows(None, frame, area)), "购买")
            rows.pop()
            e.base = replace(e.base, goals=CUP[::-1])
            self.assertIs(e.control_rows(None, frame, area), rows)
        e.base = replace(e.base, goals=CUP)
        self.assertIs(e.control_rows(None, frame, area), rows)

    def test_edition_names_and_latin_currency_codes_never_need_plate_exceptions(self):
        e = self.session
        e.frame = np.zeros((720, 1280, 3), np.uint8)
        e.reader, e.record = Mock(), Mock()
        for name in ("GT CNY EDITION", "GT CNY ED", "FENYR SUPER SPORT CNY FOITION",
                     "SUPER SPORT CNY EO", "CNY", "USD", "RMB"):
            with self.subTest(name=name):
                e.rows = [row("车辆选择", 166, 98), row("选择参与此赛事的车辆。", 200, 135),
                          row("FORD", 377, 578), dict(text=name, box=[361, 588, 104, 19], confidence=.94)]
                e.text = "".join(r["text"] for r in e.rows)
                self.assertIsNone(guard_reason(e.frame, e.rows))
                e.safe()
                e.read.assert_not_called()
                e.reader.read.assert_not_called()
        e.tap.assert_not_called()

    def test_prices_and_account_warnings_still_block_a_new_year_car(self):
        e = self.session
        e.frame = np.zeros((720, 1280, 3), np.uint8)
        for text in ("购买", "50", "6.00", "确认", "价格", "充值", "支付", "¥", "￥", "$", "€", "£",
                     "6元", "6円", "蓝币", "点券", "断开连接"):
            e.rows = [row("车辆选择", 166, 98), row("选择参与此赛事的车辆。", 200, 135),
                      dict(text="GT CNY EDITION", box=[361, 588, 104, 19], confidence=.94),
                      row(text, 479, 595, .1)]
            e.text = "".join(r["text"] for r in e.rows)
            with self.assertRaises(RuntimeError, msg=text):
                e.safe()
        e.tap.assert_not_called()

    def test_promo_detour_only_switches_to_a_different_zero_ticket_card(self):
        e = self.session
        e.frame = np.zeros((720, 1280, 3), np.uint8)
        e.rows = [row("限时充值奖励", 199, 219), row("充值赛事 赛事期间进行购买，领取稀有奖励。", 337, 288),
                  row("0", 802, 496)]
        e.text = "".join(r["text"] for r in e.rows)
        e.gallery = Mock(return_value=True)
        paste(e.frame, "promo_title", 80, 192)
        paste(e.frame, "promo_loot_card", 694, 531)
        with patch("ma9_agent.mp_event_screen._back_arrow", return_value=True), \
                patch("ma9_agent.daily_loot.read_balances", return_value=e.base.balance), \
                patch.object(s, "tickets", return_value=8), patch.object(s, "timed_centers", return_value=[731]):
            self.assertIsNone(e.free_card_beside_promo())
            paste(e.frame, "promo_free_ticket", 770, 485)
            self.assertEqual(e.free_card_beside_promo(), (731, e.base.balance))
            for text in ("充值", "购买", "6元", "确认", "￥", "蓝币", "网络异常"):
                e.rows.append(row(text, 960, 581, .1))
                with self.assertRaises(RuntimeError):
                    e.leave_promo()
                e.rows.pop()
            e.tap.assert_not_called()
            # The unmarked badge can be read as a joined ticket icon and 0.
            paste(e.frame, "promo_loot_zero", 770, 485)
            e.rows[-1]["text"] = "今0"
            self.assertEqual(e.free_card_beside_promo(), (731, e.base.balance))
            for damaged in ("今1", "¥0", "2", "今O", "充值"):
                e.rows[-1]["text"] = damaged
                self.assertIsNone(e.free_card_beside_promo())
            e.rows[-1]["text"] = "0"
            with patch.object(e, "free_card_beside_promo", side_effect=[
                    (731, e.base.balance), (545, e.base.balance)]):
                with self.assertRaisesRegex(RuntimeError, "零票卡或余额变化"):
                    e.leave_promo()
            e.tap.assert_not_called()
            e.rows[-1]["text"] = "2"
            self.assertIsNone(e.free_card_beside_promo())
            e.rows[-1]["text"] = "0"
            with self.assertRaisesRegex(RuntimeError, "未确认离开"):
                e.leave_promo()
            self.assertEqual(e.tap.call_args.args[:2], (731, 570))
            self.assertEqual(e.tap.call_count, 1)
            self.assertEqual(guard_reason(e.frame, e.rows), "充值")

    def test_ticket_pass_symbol_needs_a_clean_contrast_read_and_full_counter(self):
        e = self.session
        e.frame = np.zeros((720, 1280, 3), np.uint8)
        e.car_list, e.record, e.reader = Mock(return_value=True), Mock(), Mock()
        headers = [row("车辆选择", 166, 98), row("选择参与此赛事的车辆。", 200, 135)]
        e.rows = headers+[dict(text="￥", box=[937, 91, 29, 28], confidence=.2)]
        e.text = "".join(r["text"] for r in e.rows)
        meter = [row("10/10+", 1060, 103)]
        paste(e.frame, "list_tickets_full", 925, 79)
        with patch("ma9_agent.daily_events.read_balances", return_value=e.base.balance):
            e.reader.read.side_effect = [meter, meter, headers, meter, headers]
            e.safe()
            self.assertEqual(e.read.call_count, 2)
            e.reader.read.side_effect = [meter, meter, e.rows]
            with self.assertRaisesRegex(RuntimeError, "疑似价格"):
                e.safe()
            e.reader.read.side_effect = [[row("0/10+", 1060, 103)]]
            with self.assertRaisesRegex(RuntimeError, "¥"):
                e.safe()
            for other in (row("60", 982, 102), row("购买", 512, 418, .2)):
                e.rows.append(other)
                with self.assertRaises(RuntimeError):
                    e.safe()
                e.rows.pop()
            e.rows[-1]["confidence"] = .92
            with self.assertRaisesRegex(RuntimeError, "¥"):
                e.safe()
        e.tap.assert_not_called()

    def test_hunt_scrolls_once_to_read_the_pack_panel(self):
        e = self.session
        e.hunt = True
        e.frame = np.zeros((720, 1280, 3), dtype="uint8")
        e.rows = [row("使用指定车", x, 531) for x in (218, 518, 818)] + [row("寻车赛事包", 1110, 278)]
        e.hub_button, e.ranking, e.swipe = Mock(return_value=True), Mock(return_value=False), Mock()
        base = Hub(s.MACH, 2, 3, (90, 1400), ())
        e.observe_hub = Mock(return_value=base)
        with patch.object(s, "hunt_badges", return_value={"漂移米数:500": True}):
            self.assertEqual(e.stable_hub(), base)
        e.swipe.assert_called_once()
        e.observe_hub.side_effect = [base, base, replace(base, balance=(89, 1400)), replace(base, balance=(89, 1400))]
        with patch.object(s, "hunt_badges", return_value={"漂移米数:500": True}), self.assertRaises(RuntimeError):
            e.stable_hub()

    def test_hunt_offset_pack_rechecks_tickets_when_strip_does_not_move(self):
        from ma9_agent.viewport import capture_canvas

        e = self.session
        e.hunt, e.grade = True, "hunt"
        e.hub_button, e.ranking = Mock(return_value=True), Mock(return_value=False)
        before = Hub(s.MACH, 2, 5, (90, 1400), ())
        after = replace(before, tickets=6)
        for label, width, inset in (("寻车赛事包", 1280, 0), ("史诗寻车包+", 1584, 71)):
            with self.subTest(label=label):
                e.frame, _ = capture_canvas(np.zeros((720, width, 3), np.uint8), safe_inset_left=inset)
                e.rows = [row("使用指定车", x+inset, 531) for x in (218, 518, 818)]
                e.rows += [row(label, 995+inset, 278), row("漂移米数：500", 1048+inset, 541)]
                e.frame[468:506, 1013+inset:1083+inset] = (167, 100, 2)
                self.assertEqual(s.hunt_badges(e.frame, e.rows), {"漂移米数:500": False})
                e.swipe = Mock()
                e.observe_hub = Mock(side_effect=[before] * 3 + [after] * 3)
                self.assertEqual(e.stable_hub(steady=3), after)
                e.swipe.assert_called_once()
                self.assertEqual(e.observe_hub.call_count, 6)

    def test_disabled_refill_and_preview(self):
        s1 = self.session
        s1.base = replace(s1.base, tickets=0)
        self.assertFalse(s1.play_event())
        s1.refill_tickets.assert_not_called()
        s1.race.assert_not_called()
        s1.base = replace(s1.base, tickets=1)
        s1.racing = False
        self.assertFalse(s1.play_event())
        s1.verify_car.assert_called_once()
        s1.race.assert_not_called()

    def test_missing_fuel_and_no_win(self):
        s1 = self.session
        s1.find_car.return_value = None
        self.assertTrue(s1.play_event())
        s1.race.assert_not_called()
        s1.find_car.return_value = CUP[0].car
        s1.race.return_value = False
        self.assertFalse(s1.play_event())
        s1.race.assert_called_once()
        s1.refill_tickets.assert_not_called()

    def test_start_is_gated_even_after_car_preview(self):
        s1 = self.session
        s1.observe_detail = Mock(return_value=s1.ready)
        s1.racing = False
        with self.assertRaises(RuntimeError):
            s1.start_race()
        s1.racing = True
        s1.remaining = 1
        s1.observe_detail.return_value = replace(s1.ready, tickets=0)
        with self.assertRaises(RuntimeError):
            s1.start_race()
        s1.tap.assert_not_called()
        s1.observe_detail.return_value = s1.ready
        s1.start_race()
        s1.tap.assert_called_once()
        with self.assertRaises(RuntimeError):
            s1.start_race()
        s1.tap.assert_called_once()

    def test_stop_file_prevents_input(self):
        s1 = self.session
        s1.stop_file = self.tmp/"STOP"
        s1.stop_file.touch()
        with self.assertRaisesRegex(RuntimeError, "stop"):
            s1.play_event()
        s1.find_car.assert_not_called()
        s1.tap.assert_not_called()

    def test_flash_before_reward_does_not_finish_the_race(self):
        s1 = self.session
        s1.hub_frames = 0
        s1.text = "比赛"
        s1.hub_button = Mock(side_effect=[True, False, True, True, True])
        self.assertEqual([s1.hub() for _ in range(5)], [False, False, False, False, True])

    def test_guide_waits_for_two_clean_frames_and_never_clicks_claim(self):
        session = self.session
        session.frame = np.zeros((720, 1280, 3), dtype="uint8")
        paste(session.frame, "claim_guide", 376, 385)
        paste(session.frame, "tickets", 1076, 90)
        session.rows = [row("可领取", 639, 416), row("领取", 639, 668), row("精选奖励", 1177, 226)]
        session.text = "可领取领取精选奖励"
        session.record = Mock()
        risk = "forbidden_purchase_no_safe_dismiss"
        with patch("ma9_agent.daily_loot.guard_reason", side_effect=[risk, None, risk, None, None]):
            session.close_guide()
        session.tap.assert_called_once_with(410, 192, "关闭领取说明")
        self.assertEqual(session.read.call_count, 5)
        session.tap.reset_mock()
        with patch("ma9_agent.daily_loot.guard_reason", return_value=risk), self.assertRaises(RuntimeError):
            session.close_guide()
        session.rows.append(row("购买", 700, 531, .05))
        with self.assertRaisesRegex(RuntimeError, "购买"):
            session.close_guide()
        session.tap.assert_not_called()

    def test_clock_requires_art_and_independent_reread(self):
        session = self.session
        session.frame = np.zeros((720, 1280, 3), dtype="uint8")
        session.rows = [row("238", 807, 545)]
        blocked = "forbidden_purchase_no_safe_dismiss"
        session.reader = Mock()
        session.reader.read.return_value = [row("2:38:", 807, 545)]
        with patch("ma9_agent.daily_loot.guard_reason", side_effect=[blocked]):
            self.assertEqual(session.guide_guard(), blocked)
        session.reader.read.assert_not_called()
        paste(session.frame, "gallery_timer", 767, 519)
        with patch("ma9_agent.daily_loot.guard_reason", side_effect=[blocked, None, None]):
            self.assertIsNone(session.guide_guard())
        self.assertEqual(session.rows[0]["text"], "238")
        for reread in ([row("238", 807, 545)], [row("2:38:", 807, 545, .2)],
                       [row("2:38:", 807, 545), row("购买", 661, 432, .1)]):
            session.reader.read.return_value = reread
            with patch("ma9_agent.daily_loot.guard_reason", side_effect=[blocked, "购买"]):
                self.assertEqual(session.guide_guard(), blocked)
        session.rows.append(row("购买", 661, 432, .1))
        self.assertEqual(session.guide_guard(), "购买")

    def test_custom_count_and_pinned_model_cannot_cross_tasks(self):
        import json
        from ma9_agent.daily_event_options import daily_event_options
        nodes = {"每日杯赛_局数": {"attach": {"rounds": "custom"}},
                 "每日寻车_局数": {"attach": {"rounds": "custom"}},
                 "每日杯赛_补试": {"attach": {"retry_close": True}},
                 "每日寻车_目标": {"attach": {"pin": True}},
                 "每日寻车_指定车型": {"attach": {"model": s.GTR50}}}
        ctx = SimpleNamespace(get_node_data=nodes.get)
        for title, kind, maximum in (("杯赛", "cup", 25), ("寻车", "hunt", 10)):
            arg = json.dumps(dict(kind=kind, rounds="configured"))
            counter = "每日"+title+"_自定义局数"
            for n in (0, -1, True, "5", 1.0, maximum+1, None):
                nodes[counter] = {"attach": {"rounds": n}}
                with self.assertRaises(ValueError):
                    daily_event_options(ctx, arg)
            for n in range(1, maximum+1):
                nodes[counter] = {"attach": {"rounds": n}}
                opt = daily_event_options(ctx, arg)
                self.assertEqual(opt.rounds, n)
                self.assertEqual(opt.hunt_car, s.GTR50 if kind == "hunt" else None)
                self.assertEqual(opt.retry_close, kind == "cup")
                self.assertFalse(opt.refill)
        nodes["每日寻车_指定车型"] = {"attach": {"model": ""}}
        with self.assertRaises(ValueError):
            daily_event_options(ctx, '{"kind":"hunt","rounds":0}')
        nodes["每日寻车_目标"]["attach"]["pin"] = False
        self.assertIsNone(daily_event_options(ctx, '{"kind":"hunt","rounds":1}').hunt_car)
        nodes["每日杯赛_补试"]["attach"]["retry_close"] = "true"
        with self.assertRaises(ValueError):
            daily_event_options(ctx, '{"kind":"cup","rounds":1}')

    def test_interface_uses_independent_scoped_options(self):
        import json
        from ma9_agent.daily_event_options import daily_event_options
        nodes = {"每日杯赛_范围": {"attach": {"grade": "cups"}},
                 "每日杯赛_补票": {"attach": {"refill": True}}}
        ctx = SimpleNamespace(get_node_data=nodes.get)
        options = daily_event_options(ctx, json.dumps(dict(kind="cup", rounds=0)))
        self.assertEqual((options.event, options.refill, options.rounds), ("cups", False, 0))
        options = daily_event_options(ctx, json.dumps(dict(kind="cup", rounds=25)))
        self.assertEqual((options.mode, options.refill), ("race", True))
        self.assertFalse(daily_event_options(ctx, '{"kind":"hunt","rounds":1}').refill)
        for bad in ('{}', '{"kind":"cup","rounds":true}', '{"kind":"hunt","rounds":25}'):
            with self.assertRaises(ValueError):
                daily_event_options(ctx, bad)
        nodes["每日杯赛_补票"]["attach"]["refill"] = "true"
        with self.assertRaises(ValueError):
            daily_event_options(ctx, '{"kind":"cup","rounds":5}')

    def test_identify_handles_nfkc_trademark_suffix_without_fuzzy_matching(self):
        vehicles = s.catalog(ROOT)
        self.assertEqual(s.identify("McLaren P1™", vehicles, "A"), "McLaren P1™")
        self.assertEqual(s.identify("MCLARENP1TM", vehicles, "A"), "McLaren P1™")
        self.assertIsNone(s.identify("MCLARENP1TM", vehicles, "B"))
        self.assertIsNone(s.identify("MCLARENP1GTRTM", vehicles, "A"))

    def test_verified_cup_shield_glyph_clears_only_bare_weak_euro_inside_matched_emblem(self):
        frame = np.full((720, 1280, 3), 24, np.uint8)
        tpl = s._template(ROOT / "assets/resource/image/daily_events", "cup_b")
        th, tw = tpl.shape[:2]
        frame[543:543 + th, 536:536 + tw] = tpl
        euro = {"text": "€", "confidence": 0.24, "box": [558, 557, 26, 25]}
        self.assertIs(s.verified_cup_shield_glyph(frame, [euro], ROOT / "assets/resource/image/daily_events"), euro)
        # Adjacent digit, high confidence, or outside shield must never pass
        self.assertIsNone(s.verified_cup_shield_glyph(
            frame, [euro, {"text": "6", "confidence": 0.9, "box": [588, 557, 18, 24]}],
            ROOT / "assets/resource/image/daily_events"))
        self.assertIsNone(s.verified_cup_shield_glyph(
            frame, [{**euro, "confidence": 0.85}], ROOT / "assets/resource/image/daily_events"))
        self.assertIsNone(s.verified_cup_shield_glyph(
            frame, [{"text": "€", "confidence": 0.24, "box": [220, 557, 26, 25]}],
            ROOT / "assets/resource/image/daily_events"))


