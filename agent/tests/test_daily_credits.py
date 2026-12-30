"""Portable counter, roster, start and settlement regressions for the credits event."""
from dataclasses import replace
import itertools
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from ma9_agent import daily_credit_screen as screen, daily_credits as credits
from ma9_agent import daily_event_screen as daily
from ma9_agent.daily_events import Hub, Ready


def word(text, x, y, w=40, h=14, conf=.99):
    return dict(text=text, confidence=conf, box=[x-w//2, y-h//2, w, h])


def blank(height=720):
    return np.full((height, 1280, 3), 27, np.uint8)


def goals(done=False):
    return tuple(screen.CreditGoal(r, t, value, int(done and i >= 2))
                 for i, (r, t, value) in enumerate(((4700,73,100000),(4400,76,90000),
                                                   (4100,78,80000),(3700,79,60000))))


def panel(height, done):
    frame = blank(height)
    y = 530 + (height-720)//2
    rows = []
    for i, g in enumerate(goals(done)):
        x = 222+300*i
        rows.extend([word(f"使用最低性能分为{g.rating}的车辆打破", x, y, 242),
                     word(f"01:{g.seconds-60:02}秒的纪录", x, y+20),
                     word(f"{g.coins:,}", x, y-95),
                     word("/1/1" if g.done else "0/1", x, y-47)])
        if g.done:
            frame[y-254:y-70,x-128:x+128] = (35,240,210)
            rows.append(word(f"{g.coins:,}", x, y-250))
        else:
            frame[y-67:y-27,x-36:x+36] = (166,99,6)
    return frame, rows


class CreditScreenTests(unittest.TestCase):
    def test_four_independent_columns_both_aspects(self):
        for h, done in itertools.product((720,802), (True,False)):
            f, w = panel(h, done)
            self.assertEqual(screen.credit_goals(f,list(reversed(w))),goals(done))
            self.assertFalse(screen.credit_goals(f,w[1:]))
            self.assertFalse(screen.credit_goals(f,w+[w[0]]))
            self.assertFalse(screen.credit_goals(f,w[0:2]+w[3:]))
            self.assertFalse(screen.credit_goals(f,w[:3]+[word("1/1",222,483+(h-720)//2)]+w[4:]))
            if done:
                self.assertFalse(screen.credit_goals(blank(h),w))

    def test_clock_arrow_is_not_a_digit(self):
        f,w=panel(720,False)
        w[3]["text"]="50/1"
        def read(roi):
            return [dict(text="0/1",confidence=.99,box=roi)]
        self.assertFalse(screen.credit_goals(f,w))
        self.assertEqual(screen.credit_goals(f,w,reread=read),goals(False))
        self.assertFalse(screen.credit_goals(blank(),w,reread=read))
        def conflict(roi):
            return [dict(text="0/1" if roi[2]==36 else "1/1",confidence=.99,box=roi)]
        self.assertFalse(screen.credit_goals(f,w,reread=conflict))
        for bad in ("2/1","0/2","51/1","0/10","1/1"):
            w[3]["text"]=bad
            self.assertFalse(screen.credit_goals(f,w,reread=read))

    def test_no_empty_record_from_missing_ocr(self):
        for h in (720,802):
            f,off=blank(h),h-720
            w=[word("最佳用时纪录",102,640+off)]
            self.assertFalse(screen.no_best_time(f,w))
            for x in (65,77):
                f[670+off:673+off,x:x+9]=250
            self.assertTrue(screen.no_best_time(f,w))
            w.append(word("01:17:617",121,675+off))
            self.assertFalse(screen.no_best_time(f,w))
            self.assertEqual(screen.best_time(f,w),"01:17.617")

    def test_daily_artwork_and_position_are_not_identity(self):
        for h in (720,802):
            f=blank(h)
            y=575+h-720
            f[y-46:y+22,645:755]=(10,200,245)
            with patch.object(daily,"timed_centers",return_value=[40,260,720,1040]):
                choices=list(daily.gallery_choices(f,Path("."),"credits",[],allow_slots=True,rows=[]))
            self.assertEqual([(x,strong) for x,strong,_ in choices],[(720,True),(1040,False),(260,False)])
            self.assertIsNone(screen.credit_title(f,[],gallery=True))
            title=word("金币争夺战：神山垭口",310,229)
            self.assertIsNone(screen.credit_title(f,[title],gallery=True))
            label=word("收集金币，根据车库等级获得奖励",304,330+(h-720)//2)
            self.assertEqual(screen.credit_title(f,[title,label],gallery=True),"金币争夺战:神山垭口")
            for bad in ("金币争夺战：不明地名","金币争夺战","金币争夺战：神山垭口购买","金币杯：神山垭口"):
                self.assertIsNone(screen.credit_title(f,[dict(title,text=bad),label],gallery=True))

    def test_sort_order_restored_and_unknown_transition_stops(self):
        all_states=[screen.SortState(*v) for v in itertools.product([True,False], repeat=3)]
        for before in all_states:
            for initial,target in ((before,screen.HIGHEST_OWNED),(screen.HIGHEST_OWNED,before)):
                state=initial
                path=[]
                for _ in range(4):
                    path.append(state)
                    step,state=screen.sort_step(state,target)
                    if step=="done":
                        break
                self.assertEqual(state,target)
                callbacks=Mock()
                with patch.object(screen,"stable_sort",side_effect=path):
                    self.assertEqual(screen.apply_sort(callbacks,(500,1234),target,expected=initial),initial)
                self.assertEqual(callbacks.tap.call_count,len(path))
        callbacks=Mock()
        with patch.object(screen,"stable_sort",return_value=all_states[-1]):
            self.assertRaises(RuntimeError,screen.apply_sort,callbacks,(500,1234),screen.HIGHEST_OWNED)
        self.assertEqual(callbacks.tap.call_count,1)

    def test_sort_requires_top_left_current_not_max_or_next_car(self):
        f=blank()
        data=[word("5368/5664",167,243),word("4859/4930",167,483),word("TEST",465,345)]
        def read(roi):
            return [data[2]]
        car=SimpleNamespace(trial=False,x=236,y=314)
        with patch("ma9_agent.car_slots.daily_head",return_value=True), patch.object(
                daily,"identify",return_value="TEST"), patch.object(daily,"candidate",return_value=car):
            def run(rows):
                return screen.highest_owned(f,rows,{},read)
            self.assertEqual(run(data),screen.Leader("TEST",5368,4859,(236,314)))
            self.assertIsNone(run(data[1:]))
            self.assertIsNone(run([word("4000/5664",167,243)]+data[1:]))
            self.assertIsNone(run(data+[word("5999",622,243)]))
            self.assertIsNone(run(data+[word("5888",167,243)]))
            for text in ("免费试驾","升星","钥匙","购买","解锁","补油"):
                self.assertIsNone(run(data+[word(text,196,300)]))
            car.trial=True
            self.assertIsNone(run(data))


class CreditFallbackTests(unittest.TestCase):
    def roster(self, ratings, fuels, *, cursor=None, shifted=0):
        frame, rows = blank(), []
        cars = []
        for i, (rating, fuel) in enumerate(zip(ratings, fuels)):
            dx, dy = (i//2)*475-shifted, (i%2)*243
            if dx < -90:
                continue
            name = f"VEHICLE{i}"
            cars.append({"title": name, "class": "S"})
            rows += [word(str(rating), 167+dx, 243+dy), word(name, 465+dx, 345+dy)]
            if fuel is not None:
                rows.append(word(f"{fuel}/3", 145+dx, 399+dy))
                frame[389+dy:414+dy, 106+dx:168+dx] = (20, 220, 180) if fuel else (65, 15, 210)
        with patch("ma9_agent.car_slots.daily_head", return_value=True):
            return screen.highest_owned(frame, rows, cars, lambda roi: rows, goals(), cursor=cursor, shifted=shifted)

    def test_fallback_uses_current_score_and_highest_attainable_tier(self):
        for top, second in ((5300, 4700), (4600, 4400)):
            leader = self.roster([top, second], [0, 2])
            self.assertEqual((leader.name, leader.rating, leader.point), ("VEHICLE1", second, (236, 557)))
            dry = self.roster([top, second-1], [0, 2])
            self.assertTrue(dry.done)
            self.assertEqual((dry.threshold, dry.grade), (second, "S"))
        leader = self.roster([5000, 4900, 4800, 4600], [0, 0, 1, 1])
        self.assertEqual(leader.point, (711, 314))
        self.assertIsNone(self.roster([5300, 4800], [None, 1]))
        self.assertTrue(self.roster([5300, 4800], [0, 0]).done)

    def test_next_column_keeps_original_reward_threshold(self):
        dry = self.roster([5120, 5000, 4850, 4800], [0]*4)
        self.assertFalse(dry.done)
        self.assertEqual(dry.next_column, 2)
        for fifth in (4700, 4699):
            result = self.roster([5120, 5000, 4850, 4800, fifth, 4600], [0]*4+[2, 3], cursor=dry, shifted=510)
            if fifth == 4700:
                self.assertEqual((result.name, result.point), ("VEHICLE4", (676, 314)))
            else:
                self.assertTrue(result.done)

    def test_dry_roster_returns_to_hub_without_start_or_marker(self):
        dry = self.roster([5200, 4700, 4600, 4200], [0, 0, 3, 3])
        self.assertTrue(dry.done)
        with TemporaryDirectory() as td:
            root = Path(td)
            run = credits.DailyCredits.__new__(credits.DailyCredits)
            run.root, run.log, run.marker = root, root, root/"attempt.json"
            run.day, run.session, run.racing = credits.game_day(), "credits-test", True
            run.args = SimpleNamespace(mode="race", evidence=False)
            run.refill, run.start_entry, run.receipts = Mock(pending=lambda: []), None, []
            run.empty_record, run.best_time, run.skip_reason = True, None, ""
            run.frame, run.rows, run.vehicles = blank(), [], []
            hub = Hub("金币争夺战:神山垭口", 1, 10, (500, 10000), goals())
            run.stable_hub, run.car_list = Mock(return_value=hub), Mock(return_value=True)
            actions = Mock()
            for name in ("read", "navigate", "change_sort", "open_garage", "safe", "record",
                         "restore_list", "back_to_hub", "tap", "race_once"):
                setattr(run, name, getattr(actions, name))
            with patch.object(credits, "DailyCredits", return_value=run), patch.object(
                    credits, "read_balances", return_value=hub.balance), patch.object(
                    screen, "highest_owned", return_value=dry), patch.object(credits.time, "time", return_value=1000):
                ok, message = credits.run_android_daily_credits(None, root, root)
            self.assertTrue(ok, message)
            self.assertIn("回油", message)
            calls = [c[0] for c in actions.mock_calls if c[0] in ("restore_list", "back_to_hub", "tap", "race_once")]
            self.assertEqual(calls, ["restore_list", "back_to_hub"])
            self.assertFalse(run.marker.exists())
            self.assertIsNone(run.ledger.last(credits.JOB))
            report = json.loads((root/"report.json").read_bytes())
            self.assertEqual(report["status"], "skipped")
            self.assertEqual(report["skip_reason"], "no_fuel")
            self.assertEqual(report["status_code"], "selection_failed:no_playable_car_found")
            self.assertEqual(report["next_fuel_ready_at"], 8200)
            self.assertIs(report["fuel_exhausted"], True)
            for key in ("starts_sent", "rounds_settled", "completed_runs"):
                self.assertEqual(report[key], 0)


class CreditStartTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.marker = Path(tmp.name) / "day" / "attempt.json"
        self.before = Hub("金币争夺战:神山垭口",1,10,(500,10000),goals(False))
        self.ready = Ready("CAR",5368,4,4,10)
        self.after = replace(self.before,balance=(500,424200), tickets=9, goals=goals(True))
        self.c = SimpleNamespace(marker=self.marker, day=credits.game_day(), base=self.before,
            event=self.before.title, after=self.after, ready=self.ready, race_time="01:17.617",
            best_time="01:17.617", empty_record=False, bound_map={"city":"神山垭口","track":"冰封路径"},
            map_source="loading_ocr", without_hall=lambda v:v, receipts=[], record=Mock(), note=Mock())

    def test_modes(self):
        args = dict(event="credits", mode="race", rounds=1)
        credits.validate_options(SimpleNamespace(**args))
        for bad in (dict(rounds=2),dict(rounds=True),dict(mode="preview"),dict(rounds=-1),
                    dict(allow_weak=True),dict(refill=True),dict(retry_close=True),dict(repeat=True),
                    dict(unlimited_fuel=True),dict(available_only=True)):
            self.assertRaises(ValueError,credits.validate_options,SimpleNamespace(**dict(args,**bad)))

    def test_reserved_exactly_once_no_debit_on_recovery(self):
        c = self.c
        for before in (replace(c.base,price=2),replace(c.base,tickets=0),self.after,
                       replace(c.base,goals=tuple(c.base.goals[:3]))):
            self.assertRaises(RuntimeError,credits.reserve_start,c.marker,c.day,before,c.ready)
        for ready in (replace(c.ready,fuel=0),replace(c.ready,fuel=5),replace(c.ready,tickets=0),
                      replace(c.ready,tickets=8)):
            self.assertRaises(RuntimeError,credits.reserve_start,c.marker,c.day,c.base,ready)
        self.assertRaises(RuntimeError,credits.reserve_start,c.marker,"previous",c.base,c.ready)
        self.assertFalse(c.marker.exists())
        credits.reserve_start(c.marker,c.day,c.base,c.ready)
        self.assertRaises(RuntimeError,credits.reserve_start,c.marker,c.day,c.base,c.ready)
        self.assertTrue(credits.DailyCredits.finish(c))
        saved = json.loads(c.marker.with_name("receipt.json").read_bytes())
        self.assertEqual((saved["tickets_used"],saved["visible_goal_coins"],saved["coins"]),(1,140000,414200))
        self.assertEqual(saved["track"],"冰封路径")
        self.assertRaises(FileExistsError,credits.DailyCredits.finish,c)
        self.assertEqual(len(c.receipts),1)

    def test_missing_map_competing_score_or_unknown_wallet_blocks(self):
        c = self.c
        credits.reserve_start(c.marker,c.day,c.base,c.ready)
        for after in (replace(c.after,tickets=8),replace(c.after,balance=(499,424200)),
                      replace(c.after,balance=(500,20000)),replace(c.after,goals=goals(False)),
                      replace(c.after,title="金币争夺战:罗马")):
            c.after=after
            self.assertRaises(RuntimeError,credits.DailyCredits.finish,c)
        c.after = self.after
        for change in (dict(empty_record=True),dict(best_time="01:10.102"),dict(bound_map=None),
                       dict(map_source="weekly"),dict(bound_map={"city":"罗马","track":"冰封路径"})):
            other=SimpleNamespace(**dict(vars(c),**change))
            self.assertRaises(RuntimeError,credits.DailyCredits.finish,other)
        self.assertFalse(c.marker.with_name("receipt.json").exists())

    def test_completed_attempt_cannot_reenter_navigation(self):
        c = self.c
        credits.reserve_start(c.marker,c.day,c.base,c.ready)
        c.racing=True
        c.args=SimpleNamespace(mode="race")
        c.refill=SimpleNamespace(pending=lambda:[])
        c.read,c.navigate=Mock(),Mock()
        self.assertTrue(credits.DailyCredits.play(c))
        c.navigate.assert_not_called()
