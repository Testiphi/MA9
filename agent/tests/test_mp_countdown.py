"""Countdown transitions use fake screens and a no-racing controller."""
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from ma9_agent import mp_event_runtime as runtime
from ma9_agent.mp_hub import adjacent_countdown
from test_mp_hub_layout import (DailyGuard, Event, EventSession, Halt, ROOT, _FakeContext, _FakeController,
                                blank, ghost_home, screen, trial_intro)
from test_mp_event_runtime import word


class CountdownBoundaryTests(TestCase):
    def inspect(self, cards, screens, *, perturb=None, elapsed=None, ranked=True):
        hub, wallet = screen(blank())
        lobby, rows = trial_intro(Event.TRIAL, score=1550, ranked=ranked)
        self.reads = [0, 0]
        self.taps = []
        now = 0.

        def pressed(kind, x, y):
            self.assertEqual((kind, x, y), ("click", 640, 416))
            self.assertFalse(self.taps)
            self.taps.append(tuple(self.reads))

        def ocr(*_):
            nonlocal now
            page = int(bool(self.taps))
            n = self.reads[page]
            self.reads[page] += 1
            now = elapsed(page, n) if elapsed else now + .4
            values = screens if page else cards
            stamp = values[min(n, len(values) - 1)]
            old = "01天05小时" if page else "06天17小时"
            source = rows if page else wallet + ghost_home()
            result = [dict(w, text=stamp) if w["text"] == old else dict(w) for w in source]
            return perturb(page, n, result) if perturb else result

        ctx = _FakeContext(_FakeController(pressed))
        guard = DailyGuard(ctx, lambda _: (lobby if self.taps else hub).copy(), ocr, lambda _: None, None)
        with patch.object(runtime, "time", SimpleNamespace(monotonic=lambda: now)):
            return EventSession(Event.TRIAL, ROOT).inspect_intro(guard, (1234, 22345))

    def test_no_tick_keeps_original_pair(self):
        result = self.inspect(["01天05小时"], ["01天05小时"])
        self.assertEqual(result.milestone_score, 1550)
        self.assertEqual((self.taps, self.reads), ([(2, 0)], [2, 2]))

    def test_tick_discards_transition_and_rechecks_same_ranked_card(self):
        for old, new in [("01天05小时", "01天04小时"), ("05小时09分", "05小时08分"),
                         ("01小时00分", "00小时59分"), ("02天00小时", "01天23小时")]:
            for cards, detail, expected in [([old, new], [new], [3, 3]),
                                            ([old], [new], [2, 3]),
                                            ([old], [old, new], [2, 4])]:
                with self.subTest(cards=cards, detail=detail):
                    self.assertEqual(self.inspect(cards, detail).remaining, new)
                    self.assertEqual(self.taps, [(expected[0], 0)])
                    self.assertEqual(self.reads, expected)

    def test_day_unit_change_jump_reset_zero_and_invalid_times_do_not_bind(self):
        for old, new in [("01天00小时", "23小时59分"), ("05小时09分", "05小时07分"),
                         ("01天04小时", "01天05小时"), ("00小时01分", "00小时00分"),
                         ("02天00小时", "01天24小时"), ("03小时00分", "02小时60分"),
                         ("00小时12分", "07天13小时"), ("05小时09分", "已结束")]:
            with self.subTest(old=old, new=new):
                self.assertFalse(adjacent_countdown(old, new, 1))
                with self.assertRaises(Halt):
                    self.inspect([old], [new])

    def test_long_pause_does_not_validate_an_old_card_or_lobby(self):
        old, new = "05小时09分", "05小时08分"
        for t in (12.01, 75., float("nan"), -1.):
            self.assertFalse(adjacent_countdown(old, new, t))
        for cards, pause in [([old, new], (0, 2)), ([old], (1, 2))]:
            with self.subTest(cards=cards), self.assertRaises(Halt):
                self.inspect(cards, [new], elapsed=lambda page, n: 14. if (page, n) >= pause else .7)
        self.assertEqual(self.reads, [2, 3])

    def test_two_ticks_or_reversal_fail_before_car_selection(self):
        old, new, other = "05小时09分", "05小时08分", "05小时07分"
        for cards, detail in [([old, new, old], [old]), ([old, new], [other]),
                              ([old], [old, new, old]), ([old], [new, other])]:
            with self.subTest(cards=cards, detail=detail), self.assertRaises(Halt):
                self.inspect(cards, detail)

    def test_hub_identity_and_price_are_checked_again_before_any_input(self):
        for change in ("试驾挑战", "确认购买", "其他设备登录", "余额", "移位"):
            def alter(page, n, rows):
                if page or n != 2:
                    return rows
                if change == "余额":
                    return [dict(w, text="22,344+") if w["text"] == "22,345+" else w for w in rows]
                if change == "移位":
                    return [dict(w, box=[w["box"][0]+27, *w["box"][1:]]) if w["text"] == "试驾挑战"
                            else w for w in rows]
                if change == "试驾挑战":
                    return [dict(w, text="其他赛事") if w["text"] == change else w for w in rows]
                return rows + [word(change, 641, 371)]
            with self.subTest(change=change), self.assertRaises(Halt):
                self.inspect(["05小时09分", "05小时08分"], ["05小时08分"], perturb=alter)
            self.assertEqual(self.taps, [])

    def test_change_to_rating_milestone_or_unranked_rejects_recheck(self):
        old, new = "05小时09分", "05小时08分"
        for text in ("1550", "1,030"):
            def alter(page, n, rows):
                if page and n:
                    return [dict(w, text="1,560") if w["text"] == text else w for w in rows]
                return rows
            with self.subTest(text=text), self.assertRaises(Halt):
                self.inspect([old], [old, new], perturb=alter)
        with self.assertRaises(Halt):
            self.inspect([old], [new], ranked=False)
