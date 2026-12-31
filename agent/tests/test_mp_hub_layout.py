"""Regression geometry from three live panels and archived four-panel weekends."""
from unittest import TestCase
from unittest.mock import patch

from ma9_agent.mp_classic_screen import read_mp_lobby_status
from ma9_agent.mp_closed import closed_cards
from ma9_agent.gauntlet_guard import DailyGuard, Halt
from ma9_agent.mp_event_pool import Event, canonical_goal, hub_title
from ma9_agent.mp_event_runtime import EventSession
from ma9_agent.mp_event_screen import locate_entry
from ma9_agent.mp_hub import read_hub, upper_entry
from ma9_agent.mp_runtime import _navigate_home_to_classic_intro
from ma9_agent.mp_workflows import milestone_events
from ma9_agent.navigation import route
from test_mp_entry import blank, word
from test_mp_event_runtime import intro as trial_intro, screen
from test_mp_runtime import ROOT, _FakeContext, _FakeController


def hub(weekend=False, title="新规则轮换"):
    x, trial, arena = (211, 497, 1067) if weekend else (355, 640, 925)
    labels = [
        ("多人", 798, 654), ("赛季", 377, 656), ("赛事", 374, 682), ("每日", 585, 655),
        (title, x, 418), ("世界系列赛", x, 455), ("02天04小时", x, 91),
        ("试驾挑战", trial, 417), ("大师系列赛", trial, 452), ("02天04小时", trial, 91),
        ("对决", arena, 414), ("赛区V", arena, 447),
    ]
    if weekend:
        labels += [("周末对决", 785, 229), ("无敌滑流", 782, 416),
                   ("周末系列赛", 782, 452), ("13小时29分", 782, 91)]
    return [word(*item) for item in labels]


def intro(title="新规则轮换", series="世界系列赛"):
    return [word(*item) for item in (
        (title, 175, 143), (series, 151, 186), ("结束倒计时", 121, 102),
        ("02天04小时", 239, 104), ("我的评级分", 163, 334), ("1,867", 150, 300),
        ("系列赛分数", 371, 603), ("排行榜", 171, 655), ("里程碑", 404, 655), ("奖励", 644, 655))]


def ghost_home():
    # Only public titles and layout from the December three-card rotation.
    return [dict(text=name, box=list(box), confidence=.99) for name, box in (
        ("幽灵系列赛", (269, 397, 171, 37)), ("世界系列赛", (297, 436, 115, 31)),
        ("13天17小时", (296, 79, 116, 24)), ("试驾挑战", (572, 397, 137, 38)),
        ("大师系列赛", (582, 440, 114, 24)), ("06天17小时", (581, 79, 116, 24)),
        ("对决", (885, 393, 79, 43)), ("赛区V", (889, 432, 72, 32)),
        ("03天01小时", (866, 76, 116, 27)), ("多人", (772, 639, 53, 33)))]


def inspect_master(controller, first, second):
    frame, wallet = screen(blank())
    intro_frame, intro_rows = trial_intro(Event.TRIAL)
    intro_rows = [dict(w, text="06天17小时") if w["text"] == "01天05小时" else w for w in intro_rows]
    frames = iter([frame]*3 + [intro_frame]*8)
    words = iter([wallet+first, wallet+second]+[intro_rows]*8)
    guard = DailyGuard(_FakeContext(controller), lambda _: next(frames),
                       lambda *_: next(words), lambda _: None, None)
    return EventSession(Event("大师系列赛"), ROOT).inspect_intro(guard, (1234, 22345))


def world_pair(dx=0, dy=0):
    labels = (("幽灵系列赛", 497, 416), ("世界系列赛", 496, 452), ("10天12小时", 497, 91),
              ("对决", 783, 412), ("赛区V", 782, 446), ("06天19小时", 782, 91))
    return [word(t, x+dx, y+dy//2) for t, x, y in labels] + [word("多人", 799+dx, 656+dy)]


class HubLayoutTests(TestCase):
    def test_world_and_arena_pair_never_borrows_the_middle_or_weekend_column(self):
        import numpy as np
        for w, h in ((1280, 720), (1280, 802), (1280, 960), (1600, 720)):
            dx, dy = (w - 1280)//2, h - 720
            f = np.zeros((h, w, 3), np.uint8)
            rows = world_pair(dx, dy)
            self.assertEqual(upper_entry(rows, f).point, (497 + dx, 416 + dy//2))
            self.assertEqual(milestone_events(rows, frame=f), ())
            self.assertEqual(route(f, rows, "classic", None), ("ready", "hub"))
            for goal in (Event.TRIAL, Event.WEEKEND):
                self.assertIsNone(locate_entry(rows, goal, frame=f))
                self.assertEqual(route(f, rows, goal, None, skip_unlisted=True), ("ready", "event_absent"))
                self.assertNotEqual(route(f, rows, goal, None), ("ready", "hub"))
        self.assertEqual(route(blank(), hub(), Event.WEEKEND, None, skip_unlisted=True), ("ready", "event_absent"))

    def test_two_cards_reject_missing_anchors_motion_conflicts_and_price_before_input(self):
        rows = world_pair()
        for i in range(len(rows)):
            self.assertIsNone(read_hub(rows[:i] + rows[i+1:]))
            self.assertIsNone(upper_entry(rows[:i] + [dict(rows[i], confidence=.5)] + rows[i+1:]))
        for extra in (word("试驾挑战", 497, 418, .05), word("02天01小时", 216, 91),
                      word("周末系列赛", 781, 452, .1), word("对决", 1067, 413),
                      word("赛区IV", 782, 446), word("领取", 496, 521),
                      word("大师系列赛", 635, 449), word("赛事结束", 497, 91)):
            self.assertIsNone(read_hub(rows + [extra]), extra)
        for i, label in ((0, "试驾挑战"), (2, "00天00小时"), (4, "赛区VI"), (5, "00天25小时")):
            self.assertIsNone(read_hub(rows[:i] + [dict(rows[i], text=label)] + rows[i+1:]))
        ctx = _FakeContext(_FakeController())
        for other in (hub(), rows + [word("购买", 800, 525)]):
            reads = iter((rows, other))
            with patch("ma9_agent.mp_runtime._tap") as tap:
                _navigate_home_to_classic_intro(ctx, [], capture_fn=lambda _: blank(),
                    ocr_fn=lambda *_: next(reads), sleep=lambda _: None)
                tap.assert_not_called()

    def test_ghost_world_and_trial_master_are_different_home_cards(self):
        rows = ghost_home()
        self.assertEqual(upper_entry(rows).point, (354, 416))
        self.assertEqual(locate_entry(rows, Event.TRIAL).point, (640, 416))
        self.assertEqual(hub_title(rows, Event.TRIAL), (572, 397, 137, 38))
        self.assertEqual(milestone_events(rows), (Event.TRIAL,))
        self.assertIsNone(locate_entry(rows, Event.WEEKEND))
        for goal in ("多人上", "幽灵系列赛", "多人中", "大师系列赛"):
            self.assertEqual(route(blank(), rows, goal, None), ("ready", "hub"))
        self.assertEqual(canonical_goal("幽灵系列赛"), "classic")
        self.assertIs(canonical_goal("大师系列赛"), Event.TRIAL)
        self.assertTrue(read_mp_lobby_status(intro("幽灵系列赛")).on_intro_screen)
        self.assertFalse(read_mp_lobby_status(intro("幽灵系列赛", "大师系列赛")).on_intro_screen)
        self.assertFalse(read_mp_lobby_status(intro("试驾挑战", "大师系列赛")).on_intro_screen)
        ctx = _FakeContext(_FakeController())
        reads = iter((rows, rows, intro("幽灵系列赛")))
        with patch("ma9_agent.mp_runtime._tap", return_value=True) as tap:
            _, _, lobby = _navigate_home_to_classic_intro(
                ctx, [], capture_fn=lambda _: blank(), ocr_fn=lambda *_: next(reads), sleep=lambda _: None)
            self.assertTrue(lobby.on_intro_screen)
            tap.assert_called_once_with(ctx, 354, 376)
        self.assertEqual(inspect_master(ctx.tasker.controller, rows, rows).event, Event.TRIAL)
        self.assertEqual(ctx.tasker.controller.actions, [("click", 640, 416)])

    def test_ghost_master_swaps_and_reward_covers_never_authorize_input(self):
        home = ghost_home()
        for bad in (home+[word("幽灵系列赛", 640, 414, .25)],
                    home+[word("世界系列赛", 640, 452, .25)],
                    home+[word("大师系列赛", 355, 451, .25)],
                    home+[word("经典系列赛", 355, 418, .25)],
                    [dict(w, text={"世界系列赛":"大师系列赛", "大师系列赛":"世界系列赛"}.get(
                        w["text"], w["text"])) for w in home]):
            self.assertIsNone(upper_entry(bad))
            self.assertIsNone(locate_entry(bad, Event.TRIAL))
            self.assertIsNone(hub_title(bad, Event.TRIAL))
        for label, y in (("赛事结束", 91), ("奖励已就绪", 484), ("领取", 527)):
            middle = home + [word(label, 640, y, .3)]
            self.assertIsNone(locate_entry(middle, Event.TRIAL))
            self.assertIsNone(hub_title(middle, Event.TRIAL))
            self.assertIsNone(upper_entry(home+[word(label, 355, y, .3)]))
            self.assertEqual(upper_entry(middle).text, "幽灵系列赛")
            controller = _FakeController()
            with self.assertRaises(Halt):
                inspect_master(controller, home, middle)
            self.assertFalse(controller.actions)
        no_master = [w for w in home if w["text"] != "大师系列赛"]
        self.assertIsNone(upper_entry(no_master))
        self.assertIsNone(locate_entry(no_master, Event.TRIAL))
        self.assertIsNone(route(blank(), no_master, "幽灵系列赛", None))

    def test_aliases_map_to_series_not_to_neighbor_or_duel(self):
        for label in ("多人上", "多人左", "多人做", "多人1"):
            self.assertEqual(canonical_goal(label), "classic")
        for label in ("多人中", "多人2"):
            self.assertIs(canonical_goal(label), Event.TRIAL)
        self.assertIs(canonical_goal("多人下"), Event.WEEKEND)
        self.assertIs(canonical_goal("多人右"), Event.WEEKEND)
        self.assertEqual(canonical_goal("对决"), "对决")
        for weekend in (False, True):
            for title in ("经典系列赛", "幽灵系列赛", "新规则轮换", "无敌滑流"):
                rows = hub(weekend, title)
                self.assertEqual(upper_entry(rows).point, (211 if weekend else 355, 418))
                self.assertEqual(locate_entry(rows, Event.TRIAL).point, (497 if weekend else 640, 417))
                self.assertEqual(route(blank(), rows, "多人2", None), ("ready", "hub"))
                self.assertEqual(route(blank(), rows, "多人1", None), ("ready", "hub"))
                if weekend:
                    self.assertEqual(locate_entry(rows, Event.WEEKEND).point, (782, 416))
                    self.assertEqual(milestone_events(rows), (Event.WEEKEND, Event.TRIAL))
                    self.assertEqual(route(blank(), rows, "多人右", None), ("ready", "hub"))
                else:
                    self.assertIsNone(locate_entry(rows, Event.WEEKEND))
                    self.assertIsNone(route(blank(), rows, "多人右", None))
                    self.assertEqual(milestone_events(rows), (Event.TRIAL,))

    def test_ambiguity_or_an_unreadable_fourth_panel_is_not_a_three_panel_hub(self):
        rows = hub(True)
        for label in ("周末对决", "周末系列赛", "13小时29分"):
            incomplete = [w for w in rows if w["text"] != label]
            self.assertIsNone(locate_entry(incomplete, Event.WEEKEND))
            self.assertIsNone(milestone_events(incomplete))
        for extra in (word("世界系列赛", 785, 452, .2), word("试驾挑战", 211, 418, .2),
                      word("周末对决", 497, 230), word("擂台", 1069, 412)):
            self.assertIsNone(read_hub(rows + [extra]))
        self.assertIsNone(read_hub(hub() + [word("周末对决", 782, 228)]))
        self.assertIsNone(upper_entry([w for w in rows if w["text"] != "世界系列赛"]))
        self.assertIsNone(upper_entry([w for w in rows if w["text"] != "大师系列赛"]))

    def test_closed_upper_and_rotating_lobby_require_independent_evidence(self):
        ended = [w for w in hub() if w["text"] != "02天04小时" or w["box"][0] > 420]
        ended.append(word("赛事结束", 355, 91))
        self.assertIsNone(upper_entry(ended))
        self.assertEqual(set(closed_cards(ended)), {None})
        self.assertEqual(route(blank(), ended, "多人上", None), ("ready", "event_ended"))
        self.assertTrue(read_mp_lobby_status(intro()).on_intro_screen)
        for other in ("周末系列赛", "大师系列赛"):
            for title in ("新规则轮换", "经典系列赛"):
                self.assertFalse(read_mp_lobby_status(intro(title, other)).on_intro_screen)
        for label in ("世界系列赛", "结束倒计时", "我的评级分", "系列赛分数", "排行榜"):
            self.assertFalse(read_mp_lobby_status([w for w in intro() if w["text"] != label]).on_intro_screen)

    def test_runtime_confirms_same_position_before_tapping(self):
        for first, second, target in (
            (hub(), hub(), (355, 378)), (hub(True), hub(True), (211, 378)), (hub(True), hub(), None),
            (hub(), hub() + [word("充值", 410, 342, .11)], None), (hub(), hub(False, "幽灵"), None)):
            reads = iter((first, second, intro()))
            ctx = _FakeContext(_FakeController())
            with patch("ma9_agent.mp_runtime._tap", return_value=True) as tap:
                _, _, lobby = _navigate_home_to_classic_intro(
                    ctx, [], capture_fn=lambda _: blank(), ocr_fn=lambda *_: next(reads), sleep=lambda _: None)
            if target:
                tap.assert_called_once_with(ctx, *target)
                self.assertTrue(lobby.on_intro_screen)
            else:
                tap.assert_not_called()
                self.assertFalse(lobby.on_intro_screen)
