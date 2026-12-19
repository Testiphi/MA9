"""Ended MP titles are hidden by the reward. Only live navigation may claim it."""
from unittest import TestCase
from unittest.mock import patch
import test_mp_entry as ui
from ma9_agent.mp_closed import season_cards
from ma9_agent.navigation import recover_navigation, route


def lobby(*ended):
    f, w = ui.screen(ui.blank(), ("多人", 797, 656), ("对决", 924, 414), ("赛区V", 925, 448),
                     ("03天01小时", 924, 90))
    f[630:685, 690:810] = 246
    for x, title, series in ((355, "经典系列赛", "世界系列赛"), (640, "试驾挑战", "大师系列赛")):
        if x in ended:
            f[507:548, x-116:x+116] = (0, 217, 245)
            w += [ui.word(t, x, y) for t, y in (("赛事结束", 90), ("奖励已就绪", 484), ("领取", 527))]
        else:
            w += [ui.word(t, x, y) for t, y in (("01天12小时", 90), (title, 414), (series, 450))]
    return f, w


class SeasonNavigation(TestCase):
    def run_pages(self, pages, *, enabled=True, stop=False):
        ctrl = ui._FakeController()
        ctx = ui._FakeContext(ctrl)
        feed = iter(pages)
        def capture(_):
            self.f, self.w = next(feed, pages[-1])
            return self.f
        def wait(_):
            if stop:
                ctx.tasker.stopping = True
        with patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
            ok = recover_navigation(ctx, ui.ROOT, "gauntlet", capture=capture, ocr=lambda *_:self.w,
                                    sleep=wait, collect_ended=enabled)
        return ok, ctrl.actions

    def test_each_claim_requires_its_own_three_frames(self):
        first = lobby(355, 640)
        second = lobby(640)
        self.assertEqual(self.run_pages([first]*4+[second]*3+[lobby()]),
                         (True, [("click", 355, 527), ("click", 640, 527)]))
        self.assertEqual(self.run_pages([second], enabled=False), (True, []))
        self.assertEqual(self.run_pages([first], stop=True), (False, []))
        self.assertEqual(self.run_pages([first]), (False, [("click", 355, 527)]))

    def test_end_state_button_and_selected_tab_are_required(self):
        f, rows = lobby(355, 640)
        self.assertEqual(len(season_cards(f, rows)), 2)
        for i in range(2, len(rows)):
            self.assertFalse(season_cards(f, rows[:i]+rows[i+1:]))
        for extra in (ui.word("领取", 925, 527), ui.word("30", 582, 523), ui.word("01天01小时", 355, 89)):
            self.assertFalse(season_cards(f, rows+[extra]))
        f[505:546, 235:475] = 0
        self.assertFalse(season_cards(f, rows))
        self.assertFalse(season_cards(ui.blank(), rows))

    def test_final_check_denies_weak_spend_and_changed_balance(self):
        f, rows = lobby(355, 640)
        for w in (rows+[ui.word("购买", 120, 300, .05)], rows+[ui.word("确认", 525, 640, .05)],
                  [dict(r, text="1,233+") if r["text"] == "1,234+" else r for r in rows]):
            self.assertEqual(self.run_pages([(f, rows)]*2+[(f, w)]), (False, []))
        g, fresh = lobby(640)
        low = [dict(r, text="20,123+") if r["text"] == "22,345+" else r for r in fresh]
        self.assertEqual(self.run_pages([(f, rows)]*3+[(g, low)]), (False, [("click", 355, 527)]))

    def test_league_reward_and_return_are_separate_verified_actions(self):
        f = ui.blank()
        f[616:689, 1018:1241] = (0, 216, 252)
        words = [ui.word(t, x, y) for t, x, y in (
            ("联赛奖励", 292, 53), ("联赛最终排名的奖励", 331, 156),
            ("评级分", 112, 634), ("排名", 313, 634), ("1,867", 119, 662),
            ("11,592", 372, 663), ("领取", 1129, 652))]
        first, rows = lobby(355, 640)
        rows.append(ui.word("11592", 354, 381))
        tail = [(f, words)]*3+[lobby(640)]*3+[lobby()]
        self.assertEqual(self.run_pages(tail), (True, [("click", 1129, 652), ("click", 640, 527)]))
        self.assertEqual(self.run_pages([(first, rows)]*3+tail),
                         (True, [("click", 355, 527), ("click", 1129, 652), ("click", 640, 527)]))
        from ma9_agent.mp_closed import league_award
        for i in range(len(words)):
            self.assertFalse(league_award(f, words[:i]+words[i+1:]))
        for extra in ("确认", "购买", "升级", "¥", "领取"):
            self.assertFalse(league_award(f, words+[ui.word(extra, 160, 188, .05)]))
        changed = [dict(w, text="2,222") if w["text"] == "11,592" else w for w in words]
        self.assertEqual(self.run_pages([(first, rows)]*3+[(f, changed)]), (False, [("click", 355, 527)]))

    def test_badge_yuan_is_wait_only(self):
        f, rows = lobby(355, 640)
        for x in (625, 654):
            for j, width in enumerate([2, 3, 3, 6, 13, 12, 10, 9, 8, 8, 8, 4]):
                f[172+j, x-width//2:x-width//2+width] = (121, 192, 225)
        rows += [dict(text="菜鸟", confidence=.99, box=[600, 197, 77, 45])]
        suspicious = rows+[dict(text="￥", confidence=.38, box=[640, 165, 25, 25])]
        self.assertEqual(route(f, suspicious, "gauntlet", None), ("recheck_price", None))
        self.assertEqual(self.run_pages([(f, suspicious)]), (False, []))
        self.assertEqual(self.run_pages([(f, suspicious)]+[(f, rows)]*3+[lobby(640)]*3+[lobby()]),
                         (True, [("click", 355, 527), ("click", 640, 527)]))
