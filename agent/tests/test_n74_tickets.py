"""No device. The chapter countdown can only schedule another observation."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ma9_agent.n74_options import player_options, ticket_wait_budget
from ma9_agent.n74 import Season, valid
from ma9_agent.n74_tickets import chapter_tickets, wait_at_chapter, _idle


def word(text, x, y, w=103, h=29, score=.99):
    return dict(text=text, box=[x,y,w,h], confidence=score)


def page(n, timer="03分47秒"):
    return [word("阶段17",303,221), word("阶段18",659,221),
            word("补充：",830,87,50,28,.86), word(timer,898,87,118,28),
            word(f"{n}/10+",917,124)]


class ChapterTickets(unittest.TestCase):
    def setUp(self):
        self.icon = self.enterContext(patch("ma9_agent.n74_tickets.screen.match", return_value=(896,140)))
        self.balance = self.enterContext(patch("ma9_agent.n74_tickets.read_balances", return_value=(22,660)))
        self.sleep = self.enterContext(patch("ma9_agent.n74_tickets._idle"))
        self.s = SimpleNamespace(
            args=SimpleNamespace(evidence=False), gate=(21,None), auto=True, racing=True, remaining=3,
            done=307, total=428, ticket_wait_remaining=1200, rows=page(0), frame=None, directory=None,
            check=Mock(), tap=Mock(), record=Mock(), read=Mock(), overview=Mock(return_value=[307,428]),
            refill=Mock(enabled=False, spent=False, pending=Mock(return_value=[])))

    def tearDown(self):
        self.s.tap.assert_not_called()
        self.s.refill.reserve.assert_not_called()

    def sequence(self, pages):
        it = iter(pages)
        self.s.rows = next(it)
        self.s.read = Mock(side_effect=lambda _: setattr(self.s,"rows",next(it)))

    def test_wait_is_opt_in_cli_only_and_cannot_pay(self):
        for value in ("preview","available","wait","once","five"):
            args = player_options('{"plan":"%s"}'%value)
            self.assertEqual(ticket_wait_budget(args),0)
        args = player_options('{"plan":"available"}')
        args.ticket_wait_minutes = 120
        self.assertEqual(ticket_wait_budget(args),7200)
        for changes in (dict(auto=False),dict(mode="inspect"),dict(stage=12),dict(rounds=0),
                        dict(refill=True),dict(refill_limit=1),dict(backfill=True),
                        *(dict(ticket_wait_minutes=v) for v in (-1,121,True,None,2.0,"2"))):
            with self.assertRaises(ValueError):
                ticket_wait_budget(SimpleNamespace(**(vars(args)|changes)))

    def test_fraction_timer_and_single_zero(self):
        def read(rows):
            return chapter_tickets(None,rows,None)

        self.assertEqual(read(page(0)), (0,227))
        self.assertEqual(read(page(1,"28秒")), (1,28))
        self.assertEqual(read(page(2,"")), (2,None))
        self.assertEqual(read(page(10,"")), (10,None))
        for value in ("01分60秒","10分01秒","00分00秒","60秒","1",""):
            self.assertIsNone(read(page(0,value)))
        for value in ("/10+","0/10+"):
            short = [*page(0)[:2], word("补充：",869,87,51,28,.88),word("19秒",937,87,79,28),
                     word("0",924,129,17,20),word(value,936,125,84,28)]
            self.assertEqual(read(short),(0,19))
            for bad in ("1/10+","2/10+","/8+","00/10+"):
                self.assertIsNone(read(short[:-1]+[dict(short[-1],text=bad)]))
        for duplicate in ("0", "1", "3/10+", "40"):
            self.assertIsNone(read(page(2)+[word(duplicate,924,129,17,20)]))
        self.assertEqual(read(page(2)+[word("-",934,135,11,10,.35)]),(2,None))
        self.icon.return_value = (895,125)
        self.assertIsNone(read(page(2)))
        self.icon.return_value = None
        self.assertIsNone(read(page(0)))

    def test_two_rollovers_each_need_an_independent_matching_pair(self):
        self.sequence([page(0),page(0,"03分46秒"),page(1,"09分58秒"),page(1,"09分57秒"),page(2),page(2)])
        self.assertTrue(wait_at_chapter(self.s,receipt=SimpleNamespace(tickets=0,balance=(22,660))))
        self.assertEqual([c.args[1] for c in self.sleep.call_args_list],[228,599])
        self.assertEqual(self.s.ticket_wait_remaining,373)
        self.assertEqual(self.s.overview.call_count,6)
        self.assertEqual(self.s.read.call_count,5)

    def test_inadequate_budget_and_already_available(self):
        self.s.ticket_wait_remaining = 828
        self.assertFalse(wait_at_chapter(self.s))
        self.assertEqual(self.s.ticket_wait_remaining,828)
        self.s.rows = page(2)
        self.assertTrue(wait_at_chapter(self.s))
        self.sleep.assert_not_called()

    def test_no_timer_entitlement_or_recovery_from_a_changed_screen(self):
        for changed in (page(0),page(3),page(2)[:-1],page(2)[1:],page(2)+[word("是否",15,20)],
                        page(2)+[word("¥",20,440,15,20,.02)],page(2)+[word("购买",500,320)]):
            self.sequence([page(1),page(1),page(2)]+[changed]*6)
            with self.assertRaises(RuntimeError):
                wait_at_chapter(self.s)
            self.s.ticket_wait_remaining=1200
        self.sequence([page(0),page(0),page(2),page(2)])
        with self.assertRaises(RuntimeError):
            wait_at_chapter(self.s)
        self.sequence([page(1),page(1,"04分47秒")])
        with self.assertRaises(RuntimeError):
            wait_at_chapter(self.s)

    def test_no_unverified_debit_or_balance_or_chapter_change(self):
        for receipt in (SimpleNamespace(tickets=1,balance=(22,660)),SimpleNamespace(tickets=0,balance=(23,660))):
            with self.assertRaises(RuntimeError):
                wait_at_chapter(self.s,receipt=receipt)
        self.sleep.assert_not_called()
        for component in ("wallet","progress","ledger"):
            self.sequence([page(1),page(1),page(2),page(2)])
            self.balance.side_effect = [(22,660)]*4+[(21,660)] if component=="wallet" else None
            self.s.overview.side_effect = [[307,428]]*3+[[308,428]] if component=="progress" else None
            self.s.refill.pending.side_effect = [[],[],["pending"]] if component=="ledger" else None
            with self.assertRaises(RuntimeError):
                wait_at_chapter(self.s)
            self.s.ticket_wait_remaining = 1200

    def test_stop_during_wait_prevents_another_observation(self):
        self.sleep.side_effect = RuntimeError("stop")
        with self.assertRaisesRegex(RuntimeError,"stop"):
            wait_at_chapter(self.s)
        self.s.read.assert_called_once()
        with patch("ma9_agent.n74_tickets.time.sleep") as sleep:
            self.s.check.side_effect = [None, RuntimeError("stop")]
            with self.assertRaisesRegex(RuntimeError, "stop"):
                _idle(self.s,500)
            sleep.assert_called_once_with(.25)

    @patch("ma9_agent.n74_entry.open_from_home")
    def test_sweep_rechecks_available_stages_after_natural_recovery(self, home):
        with TemporaryDirectory() as folder:
            levels = [i for i in range(2,21) if valid(i)]
            history = {str(i):dict(goals={"完成比赛":[n,n]}) for i,n in
                       zip(levels,[30]*8 + [21,22,22,22,25,26,25,25])}
            history["18"] = dict(goals={"赢得比赛":[1,2],"用时":[2,24]},
                                 car="Rimac",reason="缺油",fuel_due=1350)
            history["7"] = dict(goals={"完美氮气":[4,30]},car="Ares")
            data = dict(history=history,gate=[21,None],done=379,total=428,stage=7,resume=7,status="tickets")
            s = object.__new__(Season)
            vars(s).update(vars(self.s))
            s.state = Path(folder)/"resume.json"
            s.state.write_text(json.dumps(data),encoding="utf8")
            saved = s.state.read_bytes()
            s.setup,s.recover = Mock(),Mock()
            s.args = player_options('{"plan":"available"}')
            s.hub = s.title74 = s.hall_reward = lambda:False
            s.text,s.done = "",379
            s.overrides,s.unavailable_levels = {},set()
            s.visit = Mock(side_effect=lambda target:setattr(s,"level",None))
            s.overview = Mock(return_value=[379,428])
            s.ticket_wait_remaining = 1
            s.play()
            s.visit.assert_not_called()
            self.sleep.assert_not_called()
            self.assertTrue(s.no_tickets)
            self.assertEqual(s.state.read_bytes(),saved)
            s.no_tickets = False
            s.ticket_wait_remaining = 1200
            s.rows = page(1,"07分01秒")
            s.read = Mock(side_effect=lambda _:setattr(s,"rows",page(2) if self.sleep.called else page(1,"07分00秒")))
            with patch("ma9_agent.n74.time.time",side_effect=lambda:1425 if self.sleep.called else 1000):
                self.assertEqual(s.pick_recovery(379),7)
                s.play()
            s.visit.assert_called_once_with(18)
            self.assertEqual(s.state.read_bytes(),saved)
            self.assertFalse(s.no_tickets)

    def test_settled_one_persists_before_idle_and_reselects_on_fresh_tickets(self):
        s = object.__new__(Season)
        vars(s).update(vars(self.s))
        s.level,s.backfill,s.no_tickets = 18,False,True
        s.unavailable_levels,s.refresh_empty,s.visit = set(),Mock(),Mock()
        s.state,s.checkpoint = Mock(),Mock()
        s.state.read_bytes.return_value = b'{"status":"tickets","stage":18}'
        s.after = SimpleNamespace(tickets=1,balance=(22,660))
        s.pick_recovery = Mock(side_effect=[19,17])
        s.rows = page(1,"05分30秒")
        s.read = Mock(side_effect=lambda _:setattr(s,"rows",page(2) if self.sleep.called else page(1,"05分30秒")))
        def waiting(*args):
            s.checkpoint.assert_called_once_with("tickets", 19)
            s.visit.assert_not_called()
        self.sleep.side_effect = waiting
        s.advance()
        self.assertFalse(s.no_tickets)
        self.assertEqual(s.pause_checkpoint,{"status":"tickets","stage":18})
        self.assertEqual(s.ticket_wait_remaining,868)
        s.visit.assert_called_once_with(17)
