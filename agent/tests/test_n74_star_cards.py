"""N74 later chapters, with synthetic cards and no live accounts."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ma9_agent.n74 import Season, conditions, recovery_target, zero_strip
from ma9_agent.n74_cards import detail_stars, recovery_goals, requirement_stars, star_columns, star_glint


def column(x=856, count=3, tint=(35, 220, 250)):
    frame = np.zeros((720, 1280, 3), np.uint8)
    cv2.circle(frame, (x, 242), 16, (255, 255, 255), -1)
    for i in range(count):
        cv2.circle(frame, (x, round(279 + 22.4*i)), 7, tint, -1)
    return frame


def word(text, x=856, y=300, confidence=.62):
    return dict(text=text, box=[x-13, y-13, 26, 26], confidence=confidence)


class LateChapterTest(unittest.TestCase):
    def test_unknown_bonus_never_requests_a_detour_but_unknown_timer_still_vetoes(self):
        from ma9_agent.n74 import progress_percent, special_targets
        goals = {"完成比赛": [1, 2], "完美氮气:2": [1, 6], "氮气爆发:3": [0, 6]}
        locks = {"氮气爆发:3": 5}
        for stars, expected in ((None, {"perfect"}), (4, {"perfect"}), (5, {"perfect", "shockwave"})):
            self.assertEqual(special_targets(goals, progress_percent(goals), requirements=locks, stars=stars),
                             expected)
        timer = "打破比赛用时纪录:01:03"
        goals[timer] = [0, 1]
        locks[timer] = None
        self.assertEqual(special_targets(goals, progress_percent(goals), requirements=locks, stars=6), set())

    def test_last_gated_goal_cannot_pay_on_behalf_of_a_different_override(self):
        from ma9_agent.n74 import progress_percent
        s = object.__new__(Season)
        s.racing, s.level, s.remaining = True, 4, 5
        s.inspect_car = Mock(return_value=True)
        s.assigned, s.car_stars = "Test", 3
        s.ready = SimpleNamespace(rating=2700)
        s.current_goals = {"氮气爆发:3": [0, 6], "累计桶滚:3": [0, 1], "赢得比赛": [2, 2]}
        s.required_stars = {"氮气爆发:3": None}
        s.override = dict(condition="累计桶滚:3", car="Another", rating=2700)
        s.override_only = False
        s.percent = progress_percent(s.current_goals)
        s.base = SimpleNamespace(tickets=0)
        s.refill = SimpleNamespace(enabled=True, spent=False)
        s.back, s.refill_tickets, s.drive = Mock(), Mock(), Mock()
        self.assertFalse(s.play_one())
        self.assertTrue(s.override_only)
        self.assertNotIn("shockwave", s.targets)
        s.back.assert_called_once()
        s.refill_tickets.assert_not_called()
        s.drive.assert_not_called()

    @patch("ma9_agent.n74_entry.open_from_home")
    def test_two_misses_stay_bounded_even_when_stage_priority_alternates(self, home):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from ma9_agent.n74_options import player_options
        s = object.__new__(Season)
        s.args = player_options('{"plan":"available"}')
        s.auto = s.racing = True
        s.remaining, s.gate, s.level = 10, (21, None), None
        s.overrides, s.failed, s.unavailable_levels = {}, {}, set()
        s.setup = s.recover = s.note = s.record = s.back = s.stable = s.save = Mock()
        s.hall_reward = s.hub = s.title74 = lambda: False
        s.overview, s.text = Mock(return_value=(300, 428)), ""
        s.visit = Mock(side_effect=lambda target: setattr(s, "level", 17))
        s.checkpoint, s.rearm_fuel_check = Mock(), Mock()
        s.history = Mock(return_value={})
        s.scan = Mock(return_value={"赢得比赛": [1, 2]})
        s.percent, s.no_tickets = 50, False
        s.refill = SimpleNamespace(enabled=False)
        s.after = SimpleNamespace(tickets=8)
        runs = []
        def play_one():
            self.assertLess(len(runs), 4, "lost the stage miss counter")
            runs.append(s.level)
            s.ready = SimpleNamespace(fuel=4)
            s.remaining -= 1
            return True
        def advance():
            s.level = None if 17 in s.unavailable_levels else 35 - s.level
        s.play_one, s.advance = play_one, advance
        s.pick_recovery = Mock(side_effect=[17, 18, 18, 17, 17])
        with TemporaryDirectory() as tmp:
            s.state = Path(tmp) / "resume.json"
            s.play()
        self.assertEqual(runs, [17, 18, 17])
        self.assertEqual(s.failed, {17: "连续无进展"})

    def test_first_chapter_reads_a_star_gate_without_zero_strip_and_filters_backfill(self):
        from ma9_agent.n74 import backfill_target
        frame = column(count=4)
        frame[466:504, 1005:1055] = (84, 0, 255)
        rows = [word("0/2", 1030, 486, .98), word("赢得比赛", 1030, 546, .96)]
        requirements = {}
        goals = conditions(rows, frame, required_stars=requirements)
        self.assertEqual(requirements, {"赢得比赛": 4})
        history = {"4": dict(goals=goals, required_stars=requirements, car_stars=3),
                   "5": dict(goals={"完成比赛": [0, 1]})}
        self.assertEqual(backfill_target(80, history, set(), 4), 5)
        self.assertIsNone(backfill_target(80, history, {5}))
        history["4"]["car_stars"] = 4
        self.assertEqual(backfill_target(80, history, set(), 4), 4)

    def test_clipped_red_card_needs_the_full_column_before_it_can_authorize_a_ticket(self):
        from ma9_agent.n74_cards import available_goals
        s = object.__new__(Season)
        s.level, s.required_stars = 19, {}
        s.frame = column(count=5)
        s.frame[466:504, 1005:1055] = (84, 0, 255)
        s.rows = [word("0/2", 1030, 486, .98), word("赢得比赛", 1030, 546, .96)]
        s.directory = None
        s.stable, s.stage = Mock(return_value=(10, 20)), Mock(return_value=19)
        s.n, s.save, s.read, s.record = 1, Mock(), Mock(), Mock()
        original = s.frame.copy()
        s.frame[218:265] = 0
        goals, _, _ = s.read_card_page({}, 0)
        self.assertEqual(s.required_stars, {"赢得比赛": None})
        self.assertFalse(available_goals(goals, s.required_stars, 6, verified_only=True))
        s.frame = original
        s.read_card_page(goals, 1)
        self.assertEqual(s.required_stars, {"赢得比赛": 5})
        s.frame[218:265] = 0
        s.read_card_page(goals, 2)
        self.assertEqual(s.required_stars, {"赢得比赛": 5})
        s.frame = column(count=3)
        s.frame[466:504, 1005:1055] = (84, 0, 255)
        with self.assertRaises(RuntimeError):
            s.read_card_page(goals, 3)
        self.assertEqual(s.required_stars, {"赢得比赛": 5})

    def test_only_verified_actionable_cards_can_trigger_start_refill_or_custom_route(self):
        from ma9_agent.n74 import progress_percent
        timer = "打破比赛用时纪录:01:03"
        s = object.__new__(Season)
        s.racing, s.remaining = True, 10
        s.refill = SimpleNamespace(enabled=True, spent=False)
        s.base = SimpleNamespace(tickets=0, title="N74-20")
        s.assigned = "Test"
        s.inspect_car = Mock(return_value=True)
        s.back, s.refill_tickets, s.drive = Mock(), Mock(return_value=False), Mock()
        for level in (4, 17, 18, 19, 20):
            for minimum, measured in ((5, 3), (5, None), (None, 6), (4, True), (6, 9)):
                s.level, s.car_stars = level, measured
                s.current_goals = {"赢得比赛": [2, 2], timer: [0, 1], "累计桶滚:3": [0, 6]}
                s.required_stars = {timer: minimum}
                s.percent = progress_percent(s.current_goals)
                s.override = {"condition": timer}
                self.assertFalse(s.play_one())
                self.assertIsNone(s.override)
        self.assertEqual(s.back.call_count, 25)
        s.refill_tickets.assert_not_called()
        s.drive.assert_not_called()
        # An ordinary win is still possible even if the timed card is locked.
        s.current_goals["赢得比赛"] = [1, 2]
        s.car_stars = 3
        s.base.tickets = 2
        s.drive.side_effect = InterruptedError()
        with self.assertRaises(InterruptedError):
            s.play_one()
        s.drive.assert_called_once()
        s.refill_tickets.assert_not_called()

    @patch("ma9_agent.n74.fuel_seconds", return_value=None)
    @patch("ma9_agent.n74.required_count", return_value=None)
    @patch("ma9_agent.n74.candidate_car", return_value="Test")
    @patch("ma9_agent.n74.detail_stars")
    @patch("ma9_agent.n74.DailyEvents.observe_detail")
    def test_detail_recheck_binds_stars_to_current_ready_pair_and_clears_old_permit(
            self, observe, measure, candidate, required, timer):
        s = object.__new__(Season)
        s.level, s.assigned, s.car_stars = 4, None, 6
        s.args, s.notation = SimpleNamespace(), {}
        s.frame, s.rows, s.vehicles = None, [], []
        s.required_stars = {"用时": 4}
        s.snapshot, s.button = Mock(return_value=object()), Mock(return_value=(1030, 660))
        s.safe = s.note = s.save = s.wait_for_ticket_rollover = Mock()
        s.star_detail_hint = s.unavailable = lambda: False
        s.tap, s.read, s.record = Mock(), Mock(), Mock()
        ready = SimpleNamespace(rating=1200, fuel=3)
        def verify(car):
            s.ready = ready
            for _ in range(2):
                s.observe_detail(car)
            return True
        s.verify_car = verify
        for samples, result in (([(3, 6), (3, 6)], 3), ([None, (4, 6), (4, 6)], 4),
                                ([(3, 6), (5, 6), (3, 6)], None)):
            measure.side_effect = samples
            observe.return_value = ready
            self.assertTrue(s.inspect_car())
            self.assertEqual(s.car_stars, result)
        observe.side_effect = [ready, ready, None]
        measure.side_effect = [None, (4, 6)]
        with self.assertRaisesRegex(RuntimeError, "车辆页变化"):
            s.inspect_car()
        self.assertIsNone(s.car_stars)

    @patch("ma9_agent.n74_entry.open_from_home")
    def test_reordering_without_progress_is_bounded_and_never_uses_a_ticket(self, home):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from ma9_agent.n74_options import player_options
        s = object.__new__(Season)
        s.args = player_options('{"plan":"available"}')
        s.auto = s.racing = True
        s.remaining, s.gate, s.level = 10, (21, None), None
        s.overrides, s.failed, s.unavailable_levels = {}, {}, set()
        s.setup = s.recover = s.note = s.record = s.back = s.stable = s.save = Mock()
        s.hall_reward = s.hub = s.title74 = lambda: False
        s.overview, s.text = Mock(return_value=(300, 428)), ""
        s.visit = Mock(side_effect=lambda target: setattr(s, "level", 17))
        s.checkpoint = Mock()
        s.history = Mock(return_value={})
        s.pick_recovery = Mock(return_value=18)
        s.scan = Mock(return_value={"赢得比赛": [1, 2]})
        s.percent, s.play_one = 50, Mock()
        def advance():
            if s.scan.call_count > 2:
                self.fail("unbounded re-entry")
            s.level = None if 17 in s.unavailable_levels else 17
        s.advance = advance
        with TemporaryDirectory() as temp:
            s.state = Path(temp) / "resume.json"
            s.play()
        self.assertEqual(s.failed[17], "连续无进展")
        s.play_one.assert_not_called()

    @patch("ma9_agent.n74.read_balances",return_value=(200,300))
    @patch("ma9_agent.n74.screen.tickets",return_value=7)
    @patch("ma9_agent.n74.detail_stars",return_value=(3,6))
    @patch("ma9_agent.mp_event_screen._back_arrow",return_value=True)
    def test_star_up_instead_of_start_only_allows_verified_back(self,arrow,stars,tickets,wallet):
        from ma9_agent.n74 import Hub
        s = object.__new__(Season)
        car = "Bugatti Mistral"
        s.directory = None
        s.vehicles = [{"title":car}]
        s.frame = np.zeros((720,1280,3),np.uint8)
        s.frame[595:681,907:1231] = (12,242,190)
        s.stage,s.stable = Mock(return_value=20),Mock(return_value=(200,300))
        s.back,s.tap,s.check,s.record,s.save = Mock(),Mock(),Mock(),Mock(),Mock()
        hub = Hub("N74-20",2,7,(200,300),())
        rows = [word(text,x,y,.98) for text,x,y in (
            ("BUGATTI",210,115),("MISTRAL",211,144),("性能分",1000,117),("58/58",301,178),
            ("提升车辆星级来解锁更多升级阶段！",300,641),("升星！",1065,641))]
        def leave(frames, expected=car):
            s.star_blocked,s.unavailable_levels = {},set()
            s.back.reset_mock()
            s.rows = frames[0]
            future = iter(frames[1:])
            s.read = Mock(side_effect=lambda _:setattr(s,"rows",next(future)))
            s.leave_star_detail(20,expected,hub)
        leave([rows,rows[:-1],rows,rows])
        self.assertEqual(s.read.call_count,3)
        s.back.assert_called_once()
        self.assertEqual(s.star_blocked,{20:car})
        s.level = 20
        s.snapshot = Mock()
        self.assertFalse(s.inspect_car())
        s.snapshot.assert_not_called()
        for bad in (rows[:-2],rows[:3]+[word("57/58",301,178,.98)]+rows[4:],
                    *[rows+[word(t,444,416,.97)] for t in ("购买","确认","开始","升星就绪","¥9","登录","解锁车辆")]):
            with self.assertRaises(RuntimeError):
                leave([rows,bad])
            s.back.assert_not_called()
        with self.assertRaises(RuntimeError):
            leave([rows],"Other")
        s.back.assert_not_called()
        for guard,bad in ((wallet,(200,301)),(tickets,3),(stars,(6,6)),(arrow,False)):
            guard.side_effect = [guard.return_value,bad]
            with self.assertRaises(RuntimeError):
                leave([rows,rows])
            s.back.assert_not_called()
            guard.side_effect = None
        s.tap.assert_not_called()

    @patch("ma9_agent.n74.card_swipe_end", return_value=(462,519))
    def test_missing_zero_overlap_resets_both_passes_once(self, end):
        s = object.__new__(Season)
        s.level, s.rows, s.frame, s.text = 19, [], None, ""
        s.record, s.note, s.tap, s.swipe = Mock(), Mock(), Mock(), Mock()
        s.stable, s.stage = Mock(return_value=(10,20)), Mock(return_value=19)
        def page(x, keys, repeated=False):
            return ({k:[0,2] for k in keys}, [(x+297*i,k,2) for i,k in enumerate(keys)], repeated)
        first, mid = page(296,"ABC"), page(274,"CDE")
        full = [first, mid, page(214,"CDEF"), page(214,"CDEF",True)]
        gap = [first, page(511,"EF")]
        goals = {k:[0,2] for k in "ABCDEF"}
        short = page(260,"ABC")
        for pages in (gap + full * 2, full + gap + full * 2, [short] + full * 2):
            s.read_card_page = Mock(side_effect=pages)
            self.assertEqual(s.scan(),goals)
            self.assertEqual(s.read_card_page.call_count,len(pages))
        for pages, prior in ((gap * 2,None),(gap,goals),(full + gap + full + gap,None),([short]*2,None)):
            s.read_card_page = Mock(side_effect=pages)
            with self.assertRaisesRegex(RuntimeError,"条件读数"):
                s.scan(prior)
        for balances, stages, reason in (([(10,20)]*2+[(9,20)],[19,19],"余额变化"),
                                         ([(10,20)]*3,[19,18],"stage mismatch")):
            s.read_card_page = Mock(side_effect=gap)
            s.stable.side_effect, s.stage.side_effect = balances, stages
            with self.assertRaisesRegex(RuntimeError,reason):
                s.scan()
        s.tap.assert_not_called()

    def test_only_a_proven_trade_prize_waits_for_the_passive_notice(self):
        s = object.__new__(Season)
        s.frame, s.settling, s.ctx = column(), True, None
        s.title74, s.record, s.check = Mock(return_value=True), Mock(), Mock()
        s.text = "单人奖励俱乐部奖励继续"
        self.assertTrue(s.condition_page())
        for text in ("红币", "额外图纸"):
            s.text = "单人奖励俱乐部奖励继续" + text
            self.assertFalse(s.condition_page())
        s.read = Mock()
        s.trade_prize = Mock(return_value=(((620, "160"),), (1156, 658)))
        with patch("ma9_agent.daily_loot.Loot.tap") as tap, patch("ma9_agent.mp_control.wait_or_stop") as wait:
            s.tap(1156, 658, "prize")
            self.assertEqual(sum(c.args[1] for c in wait.call_args_list),7)
            tap.assert_called_once()
            wait.reset_mock()
            s.tap(1052, 648, "reward")
            wait.assert_not_called()
            s.check.side_effect = [None,RuntimeError("stop")]
            with self.assertRaisesRegex(RuntimeError, "stop"):
                s.tap(1156, 658, "prize")
            wait.assert_called_once()
            self.assertEqual(tap.call_count,3)

    def test_only_the_first_wide_strip_swipe_preserves_more_overlap(self):
        from ma9_agent.n74_cards import card_swipe_end
        wide = column(771,2) + column(1122,2)
        self.assertEqual(card_swipe_end(wide,0), (540,519))
        self.assertEqual(card_swipe_end(wide,1), (462,519))
        late = column(242,4) + column(593,4) + column(944,5)
        self.assertEqual(card_swipe_end(late,2), (352,519))
        self.assertEqual(card_swipe_end(late,1), (462,519))
        self.assertEqual(card_swipe_end(column(242,4) + column(944,5),2), (462,519))
        shifted = column(205,2) + column(556,3) + column(907,4)
        self.assertEqual(card_swipe_end(shifted,1), (413,519))
        self.assertEqual(card_swipe_end(shifted,2), (462,519))
        self.assertEqual(card_swipe_end(column(205,2) + column(556,3),1), (462,519))
        self.assertEqual(card_swipe_end(column(205,2) + column(556,3) + column(907,5),1), (462,519))
        for image in (column(771,2), column(1122,2), column(771,2)+column(1122,3),
                      column(856,3)+column(1207,4)):
            self.assertEqual(card_swipe_end(image,0), (462,519))

    def test_flashing_condition_strip_does_not_confirm_a_return_or_press_continue(self):
        s = object.__new__(Season)
        s.n, s.frame, s.level, s.count = 92, column(), 14, 6
        s.rows = [word("￥")]
        s.condition_page, s.stage = Mock(return_value=True), Mock(return_value=14)
        s.save, s.record, s.tap = Mock(), Mock(), Mock()
        s.read = Mock(side_effect=lambda _: setattr(s, "rows", [word("继续")]))
        with patch("ma9_agent.n74.read_balances",return_value=(10,20)):
            s.wait_return_animation()
        self.assertEqual(s.count, 0)
        s.read.assert_called_once()
        for other in (word("40",x=884),word("取消",x=540),word("确认",x=440)):
            s.rows = [word("￥"),other]
            s.read.reset_mock()
            with self.assertRaisesRegex(RuntimeError,"¥"):
                s.wait_return_animation()
            s.read.assert_not_called()
        s.rows = [word("￥")]
        s.read.side_effect = None
        with patch("ma9_agent.n74.read_balances",side_effect=[(10,20),(9,20)]):
            with self.assertRaisesRegex(RuntimeError,"余额变化"):
                s.wait_return_animation()
        s.tap.assert_not_called()

    def test_receipt_only_counts_fresh_clean_hub_reads_after_a_persistent_star(self):
        s = object.__new__(Season)
        s.n, s.frame, s.level, s.count = 188, column(928,5), 15, 6
        s.title74, s.stage = Mock(return_value=True), Mock(return_value=15)
        s.tap, s.save, s.record = Mock(), Mock(), Mock()
        s.wait_for_card_shine = Mock(return_value=True)
        s.return_samples, s.settling = 0, True
        s.text = "单人奖励俱乐部奖励"
        s.rows = [word("￥", x=928, y=346)]
        def read(t):
            s.n += 1
            if t == 0:
                s.text = "单人奖励俱乐部奖励继续"
                s.rows = [word("继续")]
        s.read = read
        with patch("ma9_agent.n74.read_balances", return_value=(10,20)) as wallet:
            s.wait_return_animation()
            self.assertEqual(s.count, 0)
            for i in range(7):
                if i:
                    s.read_settlement()
                    s.wait_return_animation()
                self.assertEqual(s.hub(), i == 6)
            self.assertEqual(s.wait_for_card_shine.call_count, 7)
            self.assertEqual(s.return_samples, 7)
            for veto in ("账号登录", "¥40", "充值", "购买"):
                s.rows = [word(veto, x=443)]
                with self.assertRaises(RuntimeError):
                    s.wait_return_animation()
            s.rows = [word("继续")]
            wallet.return_value = (9,20)
            with self.assertRaises(RuntimeError):
                s.wait_return_animation()
            wallet.return_value = (10,20)
            s.stage.return_value = 14
            with self.assertRaises(RuntimeError):
                s.wait_return_animation()
            s.return_samples = 14
            with self.assertRaises(RuntimeError):
                s.read_settlement()
        s.tap.assert_not_called()

    def test_vertical_one_is_never_a_clean_frame_even_with_two_icon_reads(self):
        s = object.__new__(Season)
        s.ctx, s.level, s.n = None, 14, 1
        s.frame = column(x=928,count=5)
        s.rows = [dict(text="￥",confidence=.37,box=[914,330,28,30]),
                  dict(text="1",confidence=.73,box=[920,349,17,21])]
        s.hub, s.stage = Mock(return_value=True), Mock(return_value=14)
        s.tap, s.reader, s.record, s.save = Mock(), Mock(), Mock(), Mock()
        self.assertFalse(star_columns(s.frame, s.rows))
        first = [dict(text="👍"*5, confidence=.79, box=[29,33,81,332])]
        second = [dict(text="👍"*5, confidence=.58, box=[44,43,100,444])]
        with patch("ma9_agent.n74_cards.star_glint", return_value=(928,5)), \
                patch("ma9_agent.n74_cards.requirement_stars", return_value=4), \
                patch("ma9_agent.n74.read_balances", return_value=(10,20)):
            s.reader.read.side_effect = [first,second]
            reviews = []
            self.assertIsNone(s.check_page(reviews,14))
            self.assertEqual(reviews, [(928,5,(10,20))])
            for bad in ([],[dict(second[0],text="1")], [dict(second[0],text="¥1")],second+[word("取消")]):
                s.reader.read.side_effect = [first,bad]
                with self.assertRaises(RuntimeError):
                    s.check_page([],14)
            for bad in (dict(s.rows[1],box=[940,341,17,21]), dict(s.rows[1],text="10")):
                self.assertFalse(star_columns(s.frame,[s.rows[0],bad],verify_column=lambda _:True))
        s.tap.assert_not_called()

    def test_last_two_stars_require_four_icon_reads_and_unbroken_layout(self):
        from ma9_agent.screen_risk import price_near, risk_words
        s = object.__new__(Season)
        s.frame = column(226,3)+column(577,4)+column(928,5)
        s.ctx, s.n, s.level = None, 1, 15
        s.hub, s.stage = Mock(return_value=True),Mock(return_value=15)
        s.reader, s.record, s.save, s.tap = Mock(),Mock(),Mock(),Mock()
        mark = dict(text="￥",confidence=.872,box=[914,330,28,30])
        digit = dict(text="4",confidence=.3,box=[921,354,16,17])
        reads = [[dict(text="👍"*5, confidence=.64, box=b)] for b in
                 ([29,33,81,332], [44,43,100,444], [57,55,127,549], [74,63,144,665])]
        self.assertTrue(price_near([digit],mark))
        with patch("ma9_agent.n74_cards.star_glint",return_value=(928,5)), \
                patch("ma9_agent.n74.read_balances",return_value=(10,20)):
            s.rows = [mark,digit]
            s.reader.read.side_effect = reads
            held = []
            self.assertIsNone(s.check_page(held,15))
            self.assertEqual(held,[(928,5,(10,20))])
            self.assertEqual(s.reader.read.call_count,4)
            self.assertEqual(risk_words(s.rows),("¥",))
            s.rows = [dict(mark,confidence=.374),dict(digit,box=[921,353,16,18],confidence=.195)]
            s.reader.read.side_effect = reads
            self.assertIsNone(s.check_page([],15))
            self.assertEqual(s.reader.read.call_count,8)
            self.assertEqual(risk_words(s.rows),("¥",))
            s.rows = [mark,digit]
            for bad in ([],[word("四")],[word("¥4")],[dict(reads[-1][0],confidence=.54)]):
                s.reader.read.side_effect = reads[:-1] + [bad]
                with self.assertRaises(RuntimeError):
                    s.check_page([],15)
            for near in (dict(digit,text="40"),dict(digit,confidence=.96),word("4",x=948,y=345),
                         dict(digit,box=[921,353,16,17]),dict(digit,box=[921,352,16,19])):
                self.assertFalse(star_columns(s.frame,[mark,near],verify_column=Mock(return_value=True)))
            for extra in (word("取消"),word("售价"),word("购买"),word("1",x=945,y=345)):
                self.assertFalse(star_columns(s.frame,[mark,digit,extra],verify_column=Mock(return_value=True)))
            s.frame[:,:350] = 0
            self.assertFalse(star_columns(s.frame,[mark,digit],verify_column=Mock(return_value=True)))
        s.tap.assert_not_called()

    def test_star_sampling_is_passive_and_never_supplies_an_ocr_decision(self):
        s = object.__new__(Season)
        s.reader, s.record, s.check, s.tap, s.n = Mock(), Mock(), Mock(), Mock(), 1
        s.ctx = None
        ordinary = column(x=928,count=5)
        hot = ordinary.copy()
        hot[266:386,912:946,0] = 68
        s.reader.capture.side_effect = [ordinary, hot]
        with patch("ma9_agent.mp_control.wait_or_stop"):
            self.assertTrue(s.wait_for_card_shine(928))
            s.check.side_effect = RuntimeError("stop")
            with self.assertRaisesRegex(RuntimeError,"stop"):
                s.wait_for_card_shine(928)
        self.assertEqual(s.reader.capture.call_count, 2)
        s.tap.assert_not_called()

    def test_sixth_star_can_only_time_a_fresh_read_not_supply_evidence(self):
        s = object.__new__(Season)
        s.reader, s.record, s.check, s.tap, s.n = Mock(), Mock(), Mock(), Mock(), 1
        s.ctx = None
        five, six = column(1030,5), column(1030,6)
        for f in (five,six):
            f[266:386,1014:1048,0] = 65
        s.reader.capture.side_effect = [five,six]
        with patch("ma9_agent.mp_control.wait_or_stop"):
            self.assertTrue(s.wait_for_card_shine(1030,count=6))
        self.assertEqual(s.reader.capture.call_count,2)
        self.assertFalse(hasattr(s,"frame"))
        s.tap.assert_not_called()

    @patch("ma9_agent.n74.read_balances", return_value=(100,200))
    @patch("ma9_agent.mp_control.wait_or_stop")
    def test_four_star_alert_needs_two_native_clean_reads_after_timing_probe(self, wait, wallet):
        s = object.__new__(Season)
        s.ctx, s.level, s.n = None, 19, 1
        s.hub, s.stage = Mock(return_value=True), Mock(return_value=19)
        s.record, s.save, s.tap, s.check = Mock(), Mock(), Mock(), Mock()
        f = column(205,4)
        flash = f.copy()
        flash[266:386,189:223,0] = 52
        def replay(second):
            s.frame, s.rows = f, [word("￥",205,322)]
            s.read, s.reader = Mock(), Mock()
            s.reader.capture.side_effect = [f,flash,flash,flash]
            s.reader.read.side_effect = [[],second]
            return s.stable()
        self.assertEqual(replay([]),(100,200))
        self.assertEqual(s.read.call_count,2)
        self.assertEqual(s.reader.capture.call_count,4)
        self.assertEqual(s.reader.read.call_count,2)
        for risk in ("购买","¥40","确认","授权","取消"):
            with self.assertRaises(RuntimeError):
                replay([word(risk,x=500)])
        s.tap.assert_not_called()

    @patch("ma9_agent.n74.read_balances", return_value=(100,200))
    @patch("ma9_agent.mp_control.wait_or_stop")
    def test_single_tall_stack_uses_one_flash_but_never_reuses_a_partial_pair(self, wait, wallet):
        s = object.__new__(Season)
        s.ctx, s.level, s.n = None, 20, 1
        s.hub, s.stage = Mock(return_value=True), Mock(return_value=20)
        s.record, s.save, s.tap, s.check = Mock(), Mock(), Mock(), Mock()
        for n in (5,6):
            mark = [word("￥",928,346)]
            for rows in ([[],[]],[mark,[],[],[]]):
                s.frame, s.rows = column(928,n), mark
                s.wait_for_card_shine = Mock(return_value=True)
                s.reader, s.read = Mock(), Mock()
                s.reader.capture.return_value = s.frame
                s.reader.read.side_effect = rows
                self.assertEqual(s.stable(),(100,200))
                self.assertEqual(s.reader.read.call_count,len(rows))
                self.assertEqual(s.wait_for_card_shine.call_count,len(rows)//2)
                s.wait_for_card_shine.assert_called_with(928,count=n)
                s.read.assert_not_called()
        s.tap.assert_not_called()

    @patch("ma9_agent.n74.read_balances", return_value=(100,200))
    @patch("ma9_agent.mp_control.wait_or_stop")
    def test_adjacent_tall_columns_capture_independent_frames_and_veto_the_second(self, wait, wallet):
        from ma9_agent.mp_observation import FULL
        s = object.__new__(Season)
        s.ctx, s.level, s.n = None, 18, 1
        s.hub, s.stage = Mock(return_value=True), Mock(return_value=18)
        s.record, s.save, s.tap, s.check = Mock(), Mock(), Mock(), Mock()
        s.wait_for_card_shine = Mock(return_value=True)
        f = column(678,5) + column(1029,6)
        marks = [word("￥",678,323),word("￥",1029,346)]
        def replay(end, first=None):
            s.frame, s.rows = f, marks
            s.reader = Mock()
            def reuse(_):
                f[1,1,0] += 1
                return f
            s.reader.capture.side_effect = reuse
            s.reader.read.side_effect = [first or [],end]
            return s.stable()
        self.assertEqual(replay([]),(100,200))
        self.assertEqual(s.reader.capture.call_count,2)
        one, two = s.reader.read.call_args_list
        self.assertEqual((one.args[2],two.args[2]),(FULL,FULL))
        self.assertEqual(int(two.args[1][1,1,0])-int(one.args[1][1,1,0]),1)
        for risk in ("¥40","购买","授权","取消","账号登录"):
            with self.assertRaises(RuntimeError):
                replay([word(risk,500)])
        wallet.side_effect = [(100,200),(100,200),(99,200)]
        with self.assertRaises(RuntimeError):
            replay([])
        wallet.side_effect = None
        with patch("ma9_agent.n74.time.monotonic",side_effect=[0.,3.]):
            with self.assertRaisesRegex(RuntimeError,"N74 conditions"):
                replay([])
        s.check.side_effect = [None,RuntimeError("stop")]
        with self.assertRaisesRegex(RuntimeError,"stop"):
            replay([])
        self.assertEqual(s.reader.capture.call_count,1)
        s.tap.assert_not_called()

    def test_clipped_prefix_cannot_create_an_extra_timer_card(self):
        partial = [dict(text="0/3",box=[168,469,66,30],confidence=.98),
                   dict(text="赛用时纪录：",box=[126,532,110,18],confidence=.98),
                   dict(text="01:10.500",box=[230,532,98,18],confidence=.98)]
        self.assertFalse(conditions(partial))
        s = object.__new__(Season)
        s.frame, s.n, s.ctx = column(), 35, None
        s.reader, s.record, s.tap = Mock(), Mock(), Mock()
        raw = "打破比赛时纪录：01:04秒"
        label = "打破比赛用时纪录：01:04秒"
        rows = [word("0/2", 766, 482, .98), word(raw, 766, 540, .98)]
        self.assertEqual(conditions(rows), {})
        good = [word(label, confidence=.96)]
        s.reader.read.return_value = good
        self.assertEqual(conditions(rows, read_timer=s.read_timer_card),
                         {"打破比赛用时纪录:01:04": [0, 2]})
        self.assertEqual([c.args[2] for c in s.reader.read.call_args_list],
                         [(0,0,840,153),(0,0,1120,204)])
        self.assertEqual(rows[1]["text"], raw)
        for bad in ([], [word(raw, confidence=.99)], [word(label, confidence=.8)],
                    [word(label.replace("04","05"), confidence=.99)], good+[word("¥6")]):
            s.reader.read.side_effect = [good, bad]
            with self.assertRaises(RuntimeError):
                conditions(rows, read_timer=s.read_timer_card)
        s.tap.assert_not_called()

    def test_timer_crop_is_bound_to_the_printed_line_when_the_counter_is_narrow(self):
        raw = "打破比赛时纪录：01:01秒"
        row = dict(text=raw,box=[653,529,229,22],confidence=.98)
        rows = [dict(text="0/1",box=[733,468,64,30],confidence=.97),row]
        zoom = Mock(return_value="打破比赛用时纪录:01:01秒")
        self.assertEqual(conditions(rows,read_timer=zoom),{"打破比赛用时纪录:01:01":[0,1]})
        zoom.assert_called_once_with(767,"打破比赛时纪录:01:01秒")
        for different in (dict(row,confidence=.75),dict(row,box=[689,529,229,22])):
            zoom.reset_mock()
            conditions([rows[0],different],read_timer=zoom)
            zoom.assert_called_once_with(765,"打破比赛时纪录:01:01秒")

    def test_two_distinct_stars_allow_wait_only_and_never_override_an_amount(self):
        from ma9_agent.screen_risk import risk_words, weak_receipt_symbol
        frame = column(count=2)
        pair = [word("￥", y=y, confidence=.33) for y in (279, 300)]
        self.assertEqual(star_columns(frame, pair), ((856, 2), (856, 2)))
        self.assertEqual(risk_words(pair), ("¥", "¥"))
        self.assertFalse(weak_receipt_symbol(frame, pair))
        self.assertFalse(star_columns(frame, [pair[0], pair[0]]))
        for wrong in [word("购买", x=330), word("￥40"), word("40", x=884), word("确定"),
                      word("其他设备登录", x=430), word("€", y=324), word("￥", x=744)]:
            self.assertFalse(star_columns(frame, [*pair, wrong]))
        with patch("ma9_agent.currency_guard.is_forbidden_purchase_visual", return_value=True):
            self.assertFalse(star_columns(frame, pair))

    def test_shared_pair_discards_interrupted_evidence_and_propagates_veto(self):
        from ma9_agent.screen_risk import clean_pair
        probe = Mock(side_effect=[True, None, True, False, True, True])
        self.assertTrue(clean_pair(probe, interval=.4))
        self.assertEqual(probe.call_count, 6)
        waits = {call.args[0] for call in probe.call_args_list}
        self.assertGreater(len(waits), 1)
        self.assertGreaterEqual(min(waits), .4)
        for veto in ("stop", "changed", "price"):
            probe = Mock(side_effect=[True, RuntimeError(veto), True, True])
            with self.assertRaisesRegex(RuntimeError, veto):
                clean_pair(probe, interval=.4)
            self.assertEqual(probe.call_count, 2)

    def test_red_zero_needs_stars_and_must_not_raise_priority(self):
        frame = column()
        rows = [word("0/2", 1030, 486, .98), word("赢得比赛", 1030, 546, .96)]
        frame[466:504, 1005:1055] = (84, 0, 255)
        z, locks = [], {}
        goals = conditions(rows, frame, zero_cards=z, required_stars=locks)
        self.assertEqual(z, [(1030, "赢得比赛", 2, 3, True)])
        self.assertEqual(locks, {"赢得比赛": 3})
        item = dict(goals=goals, required_stars=locks)
        self.assertEqual(recovery_goals(item), goals)
        self.assertEqual(recovery_goals(dict(item, car_stars=5)), goals)
        item["car_stars"] = 2
        self.assertEqual(recovery_goals(item), {})
        skipped = set(range(2, 13)) - {12}
        self.assertIsNone(recovery_target(13, {"12": item}, skipped))
        goals["完成比赛"] = [0, 1]
        self.assertEqual(recovery_target(13, {"12": item}, skipped), 12)
        self.assertEqual(recovery_goals(item), {"完成比赛": [0, 1]})
        frame[218:265] = 0
        z.clear()
        conditions(rows, frame, zero_cards=z)
        self.assertEqual(z, [])

    def test_locked_timers_do_not_block_a_stunt_after_the_achievable_timers(self):
        from ma9_agent.n74 import progress_percent, special_targets

        t = "打破比赛用时纪录:"
        goals = {"赢得比赛":[2,2], "完美氮气:2":[0,6], t+"01:04.750":[6,6],
                 t+"01:03.750":[2,2], t+"01:02.250":[0,3], t+"01:01":[0,1],
                 t+"00:59.750":[0,4], t+"00:59":[0,1]}
        locks = {t+"01:02.250":4, t+"01:01":4, t+"00:59.750":5, t+"00:59":5}
        percent = progress_percent(goals)
        self.assertEqual(percent, 40)
        self.assertEqual(special_targets(goals,percent,requirements=locks,stars=3),{"perfect"})
        for stars in (None,4,5,6,True,0):
            self.assertFalse(special_targets(goals,percent,requirements=locks,stars=stars))
        for pct in (None,39,63):
            self.assertFalse(special_targets(goals,pct,requirements=locks,stars=3))
        for key, pair in ((t+"01:04.750",[5,6]), (t+"01:02.250",[1,3]), ("赢得比赛",[1,2])):
            changed = {**goals,key:pair}
            self.assertFalse(special_targets(changed,progress_percent(changed),requirements=locks,stars=3))

    def test_observed_stars_filter_only_unsatisfied_goals_before_buying(self):
        from types import SimpleNamespace
        f = np.zeros((720, 1280, 3), np.uint8)
        for i, x in enumerate([181, 205, 228, 252, 275]):
            f[92:101, x-4:x+5] = (10, 200, 255) if i < 2 else (120, 120, 120)
        self.assertEqual(detail_stars(f), (2, 5))
        f[92:101, 271:280] = (10, 200, 255)
        self.assertIsNone(detail_stars(f))
        s = object.__new__(Season)
        s.racing, s.level, s.remaining = True, 12, 2
        s.inspect_car = Mock(return_value=True)
        s.refill = SimpleNamespace(enabled=True, spent=False)
        s.base = SimpleNamespace(tickets=0)
        s.current_goals = {"赢得比赛": [2, 2], "打破比赛用时纪录:01:33.250": [0, 2]}
        s.required_stars = {"打破比赛用时纪录:01:33.250": 4}
        s.car_stars, s.assigned, s.override, s.targets = 2, "Test", None, set()
        s.back, s.refill_tickets, s.tap = Mock(), Mock(), Mock()
        self.assertFalse(s.play_one())
        s.back.assert_called_once()
        s.refill_tickets.assert_not_called()
        s.tap.assert_not_called()

    def test_all_pages_require_matching_labels_star_counts_state_and_spacing(self):
        goals = {k: [0, 2] for k in "ABCDEFG"}
        first = [(296, "A", 2), (594, "B", 2), (944, "C", 2, 2, True)]
        mid = [(329, "C", 2, 2, True), (679, "D", 2, 2, True), (1030, "E", 2, 3, True)]
        last = [(402, "E", 2, 3, True), (754, "F", 2, 4, True), (1104, "G", 2, 4, True)]
        self.assertTrue(zero_strip([first, mid, last, last], goals))
        for c in ((329, "C", 2), (329, "C", 2, 2, False), (329, "C", 2, 3, True),
                  (360, "C", 2, 2, True), (329, "B", 2, 2, True)):
            self.assertIsNone(zero_strip([first, [c] + mid[1:], last, last], goals))
        self.assertIsNone(zero_strip([first, mid, last], goals))
        self.assertIsNone(zero_strip([first, mid, last[:2], last[:2]], goals))

    def test_red_zero_requires_two_whole_identical_high_confidence_counters(self):
        s = object.__new__(Season)
        s.n, s.ctx, s.reader, s.record = 27,None,Mock(),Mock()
        s.frame = column(856,4)
        s.frame[466:504,1005:1055] = (80,5,245)
        first = dict(text="0/1",confidence=.988,box=[110,47,164,73])
        second = dict(text="0/1",confidence=.988,box=[134,64,232,97])
        def verify(last,raw=":0/1"):
            s.reader.read.side_effect = [[first],last]
            z = []
            conditions([dict(text=raw,box=[996,464,68,37],confidence=.736),
                        word("打破比赛用时纪录:01:11秒",1030,540,.98)],s.frame,zero_cards=z,
                       read_zero=s.read_zero_badge)
            return z
        self.assertEqual(verify([second]),[(1030,"打破比赛用时纪录:01:11",1,4,True)])
        for bad in ([],[dict(second,text="1/1")],[dict(second,text="0/2")],[dict(second,text="00/1")],
                    [dict(second,confidence=.92)],[dict(second,box=[0,0,232,97])],[first,second]):
            self.assertFalse(verify(bad))
        for raw in ("10/1","50/1","0/2","A0/1"):
            self.assertFalse(verify([second],raw))
        with self.assertRaises(RuntimeError):
            verify([second,word("购买")])
        s.frame[:]=0
        self.assertFalse(verify([second]))

    def test_low_confidence_zero_is_reread_on_the_same_page_without_relaxing_the_badge(self):
        s = object.__new__(Season)
        s.level, s.n, s.directory = 18, 27, None
        s.frame = column(856,4)
        s.frame[466:504,1005:1055] = (80,5,245)
        s.hub, s.stage, s.stable = Mock(return_value=True),Mock(return_value=18),Mock(return_value=(1,2))
        s.record, s.tap, s.swipe, s.save = Mock(),Mock(),Mock(),Mock()
        label = "打破比赛用时纪录:01:11"
        s.required_stars = {}
        def page(score):
            return [dict(text=":0/1",box=[996,464,68,37],confidence=score),word(label+"秒",1030,540,.99)]
        for recovered in (False,True):
            s.rows = page(.73)
            s.read = Mock(side_effect=lambda t: setattr(s,"rows",page(.98 if recovered else .73)))
            goals,zeros,repeated = s.read_card_page({},1)
            self.assertEqual(goals,{label:[0,1]})
            self.assertEqual(zeros,[(1030,label,1,4,True)] if recovered else [])
            self.assertEqual(s.read.call_count,1 if recovered else 2)
            self.assertFalse(repeated)
        s.tap.assert_not_called()
        s.swipe.assert_not_called()

    def test_glint_requires_same_star_column_and_two_new_clean_frames(self):
        s = object.__new__(Season)
        s.level, s.n = 12, 1
        s.hub = Mock(return_value=True)
        s.stage = Mock(return_value=12)
        s.record, s.save, s.tap = Mock(), Mock(), Mock()
        symbol = word("￥")
        s.frame, s.rows = column(), [symbol]
        self.assertIsNone(star_glint(s.frame, word("￥", confidence=.95)))
        self.assertIsNone(star_glint(s.frame, word("￥", y=320+12)))
        self.assertEqual(requirement_stars(column(tint=(255, 255, 255)), 856), 3)
        calls = iter([[], [symbol], [], []])

        def read(delay):
            s.rows = next(calls)

        s.read = Mock(side_effect=read)
        with patch("ma9_agent.n74.read_balances", return_value=(10, 20)):
            self.assertEqual(s.stable(), (10, 20))
            self.assertEqual(s.read.call_count, 4)
            for rows in ([symbol, word("购买")], [word("￥", x=395)], [word("￥40")], [symbol, symbol]):
                s.rows = rows
                with self.assertRaises(RuntimeError):
                    s.stable()
            s.rows = [symbol]
            s.read = Mock(side_effect=lambda delay: setattr(s, "rows", []))
            s.stage.side_effect = [12, 13]
            with self.assertRaises(RuntimeError):
                s.stable()
        s.rows = [symbol]
        s.stage.side_effect = None
        with patch("ma9_agent.n74.read_balances", side_effect=[(10, 20), (9, 20)]):
            with self.assertRaises(RuntimeError):
                s.stable()
        s.tap.assert_not_called()

    def test_stronger_symbol_needs_three_matching_gold_silhouettes(self):
        frame = column()
        frame[265:] = 0
        symbol = word("￥", confidence=.78)
        for y in (279, 301, 324):
            for j, length in enumerate([1, 2, 4, 6, 8, 13, 15, 14, 12, 10, 10, 10, 10, 9, 1]):
                left = 856 - length//2
                frame[y-7+j, left:left+length] = (73, 230, 255)
        self.assertEqual(star_glint(frame, symbol), (856, 3))
        self.assertIsNone(star_glint(frame, word("￥", y=279, confidence=.85)))
        frame[315:334, 840:870] = 0
        self.assertIsNone(star_glint(frame, symbol))

    def test_repeated_star_shimmer_never_authorizes_a_tap(self):
        s = object.__new__(Season)
        s.level, s.n, s.frame = 12, 1, column()
        s.hub = Mock(return_value=True)
        s.stage = Mock(return_value=12)
        s.record, s.save, s.tap = Mock(), Mock(), Mock()
        s.rows = [word("￥")]
        s.read = Mock()
        with patch("ma9_agent.n74.read_balances", return_value=(10, 20)):
            with self.assertRaisesRegex(RuntimeError, "¥"):
                s.stable()
        self.assertEqual(s.read.call_count, 23)
        self.assertTrue(all(c.args[0] >= .55 for c in s.read.call_args_list))
        s.tap.assert_not_called()

    def test_independent_neighbouring_columns_wait_for_two_full_native_reads(self):
        s = object.__new__(Season)
        s.level, s.n, s.frame = 15, 1, column(856,3) + column(1207,4)
        s.hub, s.stage = Mock(return_value=True), Mock(return_value=15)
        s.record, s.save, s.tap = Mock(), Mock(), Mock()
        pair = [word("￥"),word("￥",x=1207)]
        def replay(tail):
            s.rows = pair
            frames = iter([pair[:1], pair[1:]] * 14 + [[], pair] + tail)
            s.read = Mock(side_effect=lambda delay: setattr(s, "rows", next(frames)))
            return s.stable()
        with patch("ma9_agent.n74.read_balances", return_value=(10,20)):
            self.assertEqual(replay([[],[]]), (10,20))
            self.assertEqual(s.read.call_count, 32)
            self.assertGreaterEqual(s.read.call_args_list[-1].args[0], .55)
            for risk in ("购买", "￥40", "取消", "账号登录", "连接失败"):
                with self.assertRaises(RuntimeError):
                    replay([[], [word(risk, x=630)], [], []])
            s.rows = pair
            s.read = Mock()
            with self.assertRaisesRegex(RuntimeError, "¥"):
                s.stable()
            self.assertEqual(s.read.call_count,95)
        s.tap.assert_not_called()

    def test_first_frame_binds_the_new_stage_even_when_the_old_level_is_still_set(self):
        for old, expected in ((12, 13), (None, None)):
            s = object.__new__(Season)
            s.level, s.n, s.frame, s.rows = old, 1, column(), [word("￥")]
            s.hub, s.stage = Mock(return_value=True), Mock(return_value=13)
            s.record, s.save, s.tap = Mock(), Mock(), Mock()
            s.read = Mock(side_effect=lambda delay: setattr(s, "rows", []))
            with patch("ma9_agent.n74.read_balances", return_value=(10,20)):
                self.assertEqual(s.stable(expected=expected), (10,20))
            self.assertEqual(s.level, old)
            self.assertEqual(s.read.call_count, 2)
            self.assertGreaterEqual(s.stage.call_count, 3)
            s.tap.assert_not_called()

    def test_claimed_tokens_require_matching_print_and_icons_twice(self):
        from pathlib import Path
        s = object.__new__(Season)
        s.n, s.frame, s.directory = 1, column(), Path(".")
        s.hub = Mock(return_value=True)
        s.record, s.read, s.tap = Mock(), Mock(), Mock()
        s.frame[300:476, 505:525, 1] = 240
        for amount in ("18", "38"):
            caption = dict(text=amount + "蓝币", confidence=.99, box=[562,275,64,20])
            base = dict(text=amount, confidence=.94, box=[584,431,22,16])
            s.rows = [caption, base]
            with patch("ma9_agent.n74.screen.match", return_value=(590,365)) as icon, \
                    patch("ma9_agent.n74.read_balances", return_value=(30,40)):
                s.read.reset_mock()
                self.assertEqual(s.stable(), (30,40))
                s.read.assert_called_once()
                self.assertEqual([c.args[2] for c in icon.call_args_list],
                                 ["earned_token", "earned_tick"] * 2)
                for extra in (word("¥1"), word("价格"), word("取消"), word("确认"), caption):
                    s.rows = [caption, base, extra]
                    with self.assertRaises(RuntimeError):
                        s.check_page()
                s.rows = [caption, {**base, "text": "38" if amount == "18" else "18"}]
                self.assertIsNone(s.check_page())
                s.rows = [caption, base]
                icon.side_effect = [(590,365), None]
                self.assertIsNone(s.check_page())
        s.tap.assert_not_called()

    def test_claimed_token_may_repeat_its_caption_inside_the_same_illustration(self):
        from pathlib import Path
        s = object.__new__(Season)
        s.n, s.frame, s.directory = 101, column(), Path(".")
        s.hub, s.record, s.tap = Mock(return_value=True), Mock(), Mock()
        s.frame[300:476,334:354,1] = 240
        cyan = (210,170,35)
        s.frame[310,433:481] = cyan
        s.frame[316:395,481] = cyan
        s.frame[335:400,367] = cyan
        s.frame[452,390:451] = cyan
        s.frame[311:320,455:475] = 240
        title = dict(text="38蓝币",confidence=.99,box=[392,275,62,20])
        base = dict(text="38",confidence=.99,box=[413,431,21,16])
        tab = dict(text="蓝币",confidence=.69,box=[452,309,29,11])
        def locate(frame, directory, key, *args):
            return {"earned_token":(425,375), "earned_tick":(398,486)}[key]
        with patch("ma9_agent.n74.screen.match",side_effect=locate), \
                patch("ma9_agent.n74.read_balances",return_value=(30,40)):
            s.rows = [tab,base,title]
            s.read = Mock()
            self.assertEqual(s.stable(), (30,40))
            s.read.assert_called_once()
            for bad in ([title,base,tab,tab], [title,dict(base,text="18"),tab],
                        [title,base,dict(tab,box=[480,310,29,11])],
                        [title,base,tab,word("40",x=493,y=315)],
                        [title,base,tab,word("购买")], [title,base,tab,word("确认")],
                        [title,base,tab,word("¥40")], [title,base,tab,word("其他设备登录")]):
                s.rows = bad
                with self.assertRaises(RuntimeError):
                    s.check_page()
            s.rows = [title,base,tab]
            s.frame[310] = 0
            self.assertIsNone(s.check_page())
            weak = dict(tab, confidence=.41)
            s.rows = [title,base,weak]
            self.assertIsNone(s.check_page())
            for score in (.397014, .08):
                s.rows = [title,base,dict(tab,confidence=score)]
                self.assertIsNone(s.check_page())
            s.rows = [title,base,dict(tab,confidence=.397014)]
            s.read = Mock()
            with self.assertRaises(RuntimeError):
                s.stable()
            self.assertEqual(s.read.call_count, 7)
            s.tap.assert_not_called()
            for extra in (word("40",x=493,y=315), word("确认"), word("购买"), word("￥")):
                s.rows = [title,base,weak,extra]
                with self.assertRaises(RuntimeError):
                    s.check_page()
            s.frame[310,433:481] = cyan
            s.rows = [title,base,weak]
            self.assertIsNone(s.check_page())
            s.read = Mock(side_effect=lambda t: setattr(s, "rows", [title,base,tab]))
            self.assertEqual(s.stable(), (30,40))
            self.assertEqual(s.read.call_count, 2)
            s.frame[339:348,367] = 0
            self.assertIsNone(s.check_page())
            s.frame[316:395,481] = 0
            with self.assertRaises(RuntimeError):
                s.check_page()
        s.tap.assert_not_called()

    def test_unverified_reward_cannot_delay_an_actual_price_or_dialog(self):
        from pathlib import Path
        s = object.__new__(Season)
        s.n, s.frame, s.directory = 1, column(), Path(".")
        s.hub = Mock(return_value=True)
        s.record, s.read, s.tap = Mock(), Mock(), Mock()
        caption = dict(text="18蓝币", confidence=.97, box=[186,275,60,20])
        with patch("ma9_agent.n74.screen.match", return_value=None):
            s.rows = [caption]
            self.assertIsNone(s.check_page())
            for extra in (word("￥40"), word("购买"), word("确认"), word("取消"), word("充值")):
                s.rows = [caption, extra]
                with self.assertRaises(RuntimeError):
                    s.stable()
        s.read.assert_not_called()
        s.tap.assert_not_called()
