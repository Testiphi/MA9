"""Trial and weekend: their pages, and whole rounds with the real EventSession inside the engine.

The repository has no captures of these two introductions, car lists or of the promotion page. Those boards are the
drawn ones that already test EventSession. Everything after the start uses the committed captures.
"""
from dataclasses import replace
import unittest
from unittest import mock

import numpy as np

from engine_kit import Rig, VirtualClock
from test_engine_pages import CATALOG, ROOT, shot
from test_mp_event_runtime import details, intro, selection, word
from test_mp_hub_layout import hub
from test_mp_runtime import _make_detail_frame
from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort, StoragePaths
from ma9_agent.engine import ledger as L
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.host import Host, SeriesHost, build_campaign
from ma9_agent.engine.mp_flow import Drive, Goal, MultiplayerJob
from ma9_agent.engine.recovery import Fault
from ma9_agent.mp_event_pool import Event
from ma9_agent.popup_model import CommonPopupKind
from ma9_agent.popup_recognition import classify_common_popup
from ma9_agent.runtime_config import RuntimeConfig

TRIAL, WEEKEND = Event.TRIAL.value, Event.WEEKEND.value


def see(frame, rows):
    return CATALOG.read(Observation(1, 0.0, frame, tuple(rows)))


def cards(words, colour):
    frame = np.zeros((720, 1280, 3), np.uint8)
    frame[615:703, 1020:1250] = colour
    return frame, [word(*w) for w in words]


def weekend_hub():
    """Four cards. The other drawn hub has fewer tabs than the page needs."""
    return np.zeros((720, 1280, 3), np.uint8), [*hub(weekend=True), word("俱乐部", 975, 676), word("单人", 1213, 650)]


PROMOTION = [("小白", 110, 80), ("晋级奖励", 310, 48), ("小白联赛", 310, 90), ("在系列赛中晋级新联赛的奖励", 381, 155),
             ("蓝币", 695, 270), ("15", 640, 440), ("领取", 1120, 652)]
TOKENS = [("恭喜!", 627, 48), ("你获得了这些奖励", 639, 90), ("蓝币", 710, 240), ("15", 640, 476), ("继续", 1153, 658)]


class PageTests(unittest.TestCase):
    def test_introductions(self):
        for event, title in ((Event.TRIAL, "试驾挑战"), (Event.WEEKEND, "无敌滑流")):
            for score, ranked in ((0, False), (40, True)):
                seen = see(*intro(event, score, ranked))
                self.assertEqual((seen.page, seen.risk.level), ("series", Risk.CLEAR), seen.note)
                self.assertEqual({k: seen.facts[k] for k in ("series", "title", "milestone", "rating", "blue_tokens")},
                                 dict(series=event.value, title=title, milestone=score, blue_tokens=1234,
                                      rating=1030 if ranked else None))
                self.assertNotIn("选车", seen.read.controls)  # The session opens the list, the gateway cannot.

    def test_the_hub_names_open_closed_and_illegible_series(self):
        frame, rows = shot("主页选中_无奖励")
        seen = see(frame, rows)
        self.assertEqual(
            (set(seen.read.controls), seen.facts["closed"]),
            ({"经典系列赛", TRIAL, "对决", "通行证", "赛季", "每日", "俱乐部", "单人"}, (WEEKEND,)),
        )
        self.assertEqual(seen.read.controls[TRIAL].point, (640, 418))
        for change in (dict(confidence=.3), dict(text="试驾")):
            blurred = [dict(r, **change) if r["text"] == TRIAL else r for r in rows]
            seen = see(frame, blurred)
            self.assertEqual(seen.page, "hub")
            self.assertNotIn(TRIAL, (*seen.read.controls, *seen.facts["closed"]))
        seen = see(*weekend_hub())
        self.assertEqual(
            (set(seen.read.controls), seen.facts["closed"]),
            ({"经典系列赛", TRIAL, WEEKEND, "对决", "赛季", "每日", "俱乐部", "单人"}, ()),
        )
        self.assertEqual([seen.read.controls[n].point[0] for n in ("经典系列赛", TRIAL, WEEKEND)], [211, 497, 782])

    def test_a_promotion_is_only_claimed_when_the_whole_page_is_accounted_for(self):
        seen = see(*cards(PROMOTION, (0, 201, 255)))
        self.assertEqual((seen.page, seen.risk.level, seen.facts["blue_award"]), ("promotion", Risk.CLEAR, 15))
        self.assertEqual(seen.read.controls["领取"].point, (1120, 652))
        for extra in ("购买", "消耗", "点券", "¥5", "确认"):
            seen = see(*cards([*PROMOTION, (extra, 640, 560)], (0, 201, 255)))
            self.assertNotIn("领取", seen.read.controls, extra)
        seen = see(*cards(TOKENS, 255))
        self.assertEqual((seen.page, seen.risk.level, set(seen.read.controls)), ("receipt", Risk.CLEAR, {"继续"}))

    def test_a_rating_loss_read_as_yen_belongs_to_the_result_and_any_other_yen_does_not(self):
        frame, rows = shot("结算_成绩")
        rows = [dict(r, text="你的排名评级分：1,166", box=[44, 566, 278, 30]) if "评级分" in r["text"] else r for r in rows]
        loss = lambda text, x, y: dict(text=text, confidence=.7, box=[x, y, 50, 28])
        for text in ("¥12", "￥12", "5¥2"):
            seen = see(frame, [*rows, loss(text, 330, 567)])
            self.assertGreaterEqual(seen.risk.level, Risk.OFFER, text)
            self.assertNotIn("继续", seen.read.controls)
        for stray in (loss("¥12", 330, 420), loss("¥12", 700, 567), loss("¥328", 330, 567), loss("购买", 330, 567)):
            self.assertGreaterEqual(see(frame, [*rows, stray]).risk.level, Risk.OFFER, stray)

    def test_car_paint_on_the_loading_grid_is_not_a_purchase(self):
        frame, rows = shot("赛道加载_神山垭口_坠落")
        frame = frame.copy()
        frame[536:559, 738:798], frame[184:233, 860:912] = (235, 111, 35), (45, 53, 213)
        popup = classify_common_popup(rows, frame=frame, allow_settlement=True, inspect_loading_overlay=True)
        self.assertEqual(popup.kind, CommonPopupKind.FORBIDDEN_PURCHASE)
        popup = replace(popup, reason="forbidden_purchase_close_x", target=(887, 207))
        with mock.patch("ma9_agent.engine.mp_pages.classify_common_popup", return_value=popup):
            seen = see(frame, rows)
            self.assertEqual((seen.page, dict(seen.read.controls)), ("loading", {}))
            silent = [r for r in rows if "载入" not in r["text"]]
            self.assertEqual(see(frame, silent).page, "purchase")


def paid(board, coins="24,865+"):
    """The same page after a race. The reward page shows 2,520 coins, and the drawn boards begin with 22,345."""
    frame, rows = board
    changed = [dict(r, text=coins) if r["text"] == "22,345+" else r for r in rows]
    assert changed != rows
    return frame, changed


def same_account(name):
    """A captured page with the balances of the drawn boards."""
    frame, rows = shot(name)
    drawn = {"22,606": "1,234", "17,743,118": "22,345"}
    return frame, [dict(r, text=next((new for old, new in drawn.items() if r["text"].startswith(old)), r["text"]))
                   for r in rows]


class Table:
    """Boards of one series round behind an Android port. Only expected taps move it on."""

    def __init__(self, case, event=Event.TRIAL, *, score=0, final=60, **options):
        self.case, self.event, self.clock, self.taps = case, event, VirtualClock(), []
        self.boards = dict(home=same_account("主页未选中_无奖励"), intro=intro(event, score, score > 0), list=selection(event),
                           detail=details(), done=paid(intro(event, final, True)), promotion=cards(PROMOTION, (0, 201, 255)),
                           tokens=cards(TOKENS, 255))
        self.boards["hub"] = same_account("主页选中_无奖励") if event is Event.TRIAL else weekend_hub()
        arrow = self.boards["list"][0]
        arrow[:48, :58] = 255
        for x, y in ((32, 28), (42, 16), (42, 40)):
            arrow[y:y + 4, x:x + 4] = 0
        self.after = dict(home="hub", hub="intro", intro="list", list={(554, 320): "detail", (40, 30): "intro"},
                          detail=("匹配中", "赛道加载_神山垭口_坠落", "比赛中_神山垭口_坠落_进度18"),
                          结算_成绩="结算_奖励", 结算_奖励="done")
        self.page, self.later, self.numbers, self.stopping = "intro", [], None, False
        temp = Rig([])
        case.addCleanup(temp.close)
        port = CallableDevicePort(capture_fn=self.capture, ocr_fn=self.read, tap_fn=self.tap, map_inputs_to_raw=True,
                                  stop_fn=lambda: self.stopping)
        storage = StoragePaths.android(bundle_root=ROOT, data_root=temp.folder)
        with mock.patch("ma9_agent.engine.host.SystemClock", lambda stopping: self.clock):
            self.host = Host(AndroidContextBridge(port, storage=storage), temp.folder)
        self.events = []
        self.host.journal = lambda event, **fields: self.events.append((event, fields))
        self.port = SeriesHost(self.host, RuntimeConfig.load(ROOT).load_race_strategies("all_261"), event=event,
                               **options)
        self.port.drive = self.drive

    def show(self, *pages):
        self.later = [(self.clock.monotonic() + 3.0 * i, p) for i, p in enumerate(pages)]

    def board(self):
        return self.boards.get(self.page) or shot(self.page)

    def capture(self):
        self.clock.sleep(.2)
        while self.later and self.later[0][0] <= self.clock.monotonic():
            self.page = self.later.pop(0)[1]
        return self.board()[0].copy()

    def read(self, image, roi, *, only_rec=False, **_):
        if only_rec:
            return [dict(text=self.numbers, confidence=.99, box=list(roi))] if self.numbers and roi[2:] == (45, 35) else []
        return list(self.board()[1])

    def tap(self, x, y, *_):
        self.taps.append((self.page, (x, y)))
        following = self.after[self.page]
        following = following[x, y] if isinstance(following, dict) else following
        self.show(*((following,) if isinstance(following, str) else following))
        return True

    def drive(self, entered, *, joining):
        entered()
        self.show("结算_成绩")
        return Drive.FINISHED

    def run(self, **options):
        job = MultiplayerJob(self.host.gateway, self.host.clock, self.port, Goal(milestone=6000), series=self.event.value,
                             name="series", journal=self.host.journal, **options)
        return job.run()

    @property
    def phases(self):
        return [e.phase for e in self.host.ledger.entries.values()]


class RoundTests(unittest.TestCase):
    def test_a_whole_round_from_the_home_page(self):
        for event, card in ((Event.TRIAL, (640, 418)), (Event.WEEKEND, (782, 416))):
            with self.subTest(event):
                table = Table(self, event)
                table.page = "home"
                outcome = table.run()
                self.assertEqual((outcome.kind, outcome.result), ("finished", "round"), table.events[-6:])
                self.assertEqual([p for p, _ in table.taps], ["home", "hub", "intro", "list", "detail", "结算_成绩",
                                                              "结算_奖励"])
                self.assertEqual([at for _, at in table.taps[1:5]], [card, (1110, 650), (554, 320), (1110, 650)])
                entry, = table.host.ledger.entries.values()
                self.assertEqual((entry.phase, entry.job, entry.facts["score"], entry.facts["coins"], entry.facts["net"]),
                                 (L.BOOKED, "series", 4393, 2520, 2520))

    def test_a_returned_round_with_no_visible_income_counts_without_invented_coins(self):
        table = Table(self)
        table.boards["done"] = intro(Event.TRIAL, 60, True)   # The balance from before the race.
        outcome = table.run()
        self.assertEqual((outcome.result, outcome.facts["coins"], table.phases), ("round", None, [L.BOOKED]))

    def test_a_smaller_counter_after_the_race_is_not_a_second_launch(self):
        table = Table(self)
        table.boards["done"] = paid(intro(Event.TRIAL, 60, True), "12,345+")
        outcome = table.run()
        self.assertIsNone(outcome.fault)
        self.assertEqual((outcome.result, table.phases), ("round", [L.BOOKED]))
        self.assertFalse(table.host.ledger.in_flight)

    def test_a_promotion_is_claimed_once_on_the_way_back(self):
        table = Table(self)
        table.after.update(结算_奖励="promotion", promotion="tokens", tokens="done")
        self.assertEqual(table.run().result, "round")
        self.assertEqual([p for p, _ in table.taps][-3:], ["结算_奖励", "promotion", "tokens"])

    def test_the_first_rating_shows_five_pages_after_the_result(self):
        """The order the existing workflow recorded: coins, league preview, promotion, tokens, coins."""
        table = Table(self)
        thanks = [w for w in TOKENS if w[0] not in ("蓝币", "15")]
        table.boards.update(
            coins=cards([*thanks, ("金币", 601, 244), ("38,888", 533, 472), ("金币", 815, 244), ("288,888", 747, 472)], 255),
            league=cards([("小白", 115, 85), ("小白联赛", 328, 68), ("赛季完赛奖励", 319, 124),
                          ("保持该联赛级别以在赛季结束时获得超凡奖励！", 266, 653), ("继续", 1132, 654)], 255),
            more=cards([*thanks, ("金币", 715, 241), ("18,888", 640, 476)], 255))
        table.after.update(结算_奖励="coins", coins="league", league="promotion", promotion="tokens", tokens="more",
                           more="done")
        self.assertEqual(table.run().result, "round")
        self.assertEqual([p for p, _ in table.taps][-6:],
                         ["结算_奖励", "coins", "league", "promotion", "tokens", "more"])

    def test_a_preview_stops_on_the_verified_car(self):
        table = Table(self)
        self.assertEqual(table.run(preview=True).result, "preview")
        self.assertEqual(([p for p, _ in table.taps], table.phases), (["intro", "list"], []))

    def test_a_full_score_ends_the_day_without_any_input(self):
        table = Table(self, score=6000)
        self.assertEqual((table.run().result, table.taps), ("goal", []))

    def test_the_introduction_of_another_series_is_left(self):
        table = Table(self)
        frame, rows = table.boards["other"] = intro(Event.WEEKEND, 40, True)
        frame[:48, :58] = table.boards["list"][0][:48, :58]
        table.page, table.after["other"] = "other", "hub"
        self.assertEqual(table.run().result, "round")
        self.assertEqual([p for p, _ in table.taps][:3], ["other", "hub", "intro"])

    def test_no_fuel_is_empty_only_after_a_complete_survey(self):
        table = Table(self)
        table.boards["list"] = (table.boards["list"][0], [dict(r, text="0/4") if r["text"] == "4/4" else r
                                                          for r in table.boards["list"][1]])
        table.numbers = "0/4"
        outcome = table.run()
        self.assertEqual((outcome.result, outcome.facts["reason"]), ("empty", "event_no_available_car"))
        verdict = outcome.facts["availability"]
        self.assertTrue(verdict["switch_item_eligible"] and verdict["wait_eligible"])
        self.assertEqual(verdict["counts"]["confirmed_zero_fuel"], 1)
        self.assertEqual(outcome.facts["lobby"]["league"], "未排名")
        table.page, table.numbers = "intro", None  # The second reading of the tank is missing.
        outcome = table.run()
        self.assertEqual((outcome.fault, outcome.result), (None, "empty"))
        self.assertEqual(table.phases, [])

    def test_anything_unexpected_on_the_car_page_prevents_the_start(self):
        for text in ("购买", "加油", "¥6", "解锁"):
            with self.subTest(text):
                table = Table(self)
                frame, rows = table.boards["detail"]
                table.boards["detail"] = frame, [*rows, word(text, 1110, 690, .4)]
                self.assertEqual(table.run().kind, "failed")
                self.assertEqual((table.phases, [p for p, _ in table.taps]), ([], ["intro", "list"]))

    def test_a_refused_match_is_not_counted_and_the_next_round_starts_from_the_car_list(self):
        table = Table(self)
        race = table.after["detail"]
        table.after.update(detail=("匹配中", "服务器错误"), 服务器错误="list")
        outcome = table.run()
        self.assertEqual((outcome.fault, table.phases, table.page), (Fault.REFUSED, [L.REJECTED], "list"))
        table.after["detail"] = race
        self.assertEqual((table.run().result, table.phases), ("round", [L.REJECTED, L.BOOKED]))

    def test_touchdrive_is_switched_on_when_the_session_finds_it_off(self):
        table = Table(self)
        on, rows = table.boards["detail"]
        off = _make_detail_frame(td_on=False)
        off[18:43, 648:673] = on[18:43, 648:673]
        table.boards.update(off=(off, rows))
        table.after.update(list="off", off="detail")
        self.assertEqual(table.run().result, "round")
        self.assertEqual([p for p, _ in table.taps][:4], ["intro", "list", "off", "detail"])

    def test_a_stop_request_during_the_choice_is_a_stop(self):
        table = Table(self)
        read = table.read
        def stop_on_the_list(*args, **options):
            table.stopping = table.page == "list"
            return read(*args, **options)
        with mock.patch.object(table.host.context.port, "_ocr_fn", stop_on_the_list):
            self.assertEqual(table.run().kind, "stopped")
        self.assertEqual(table.phases, [])


class CampaignTests(unittest.TestCase):
    def test_series_run_before_daily_events_and_classic_comes_last(self):
        table = Table(self)
        campaign = build_campaign(table.host, classic={}, daily=("loot",), strategies=table.port.catalog,
                                  series=dict(weekend={}, trial=dict(allow_weak=False)))
        self.assertEqual([p.job.name for p in campaign.plans],
                         ["series.weekend", "series.trial", "daily.loot", "classic"])
        weekend, trial = campaign.plans[:2]
        self.assertEqual((weekend.job.series, weekend.job.goal.milestone, weekend.job.port.allow_weak),
                         (WEEKEND, 3000, True))
        self.assertEqual((trial.job.series, trial.job.goal.milestone, trial.job.port.allow_weak), (TRIAL, 6000, False))
        self.assertTrue(weekend.goal_is_daily and trial.goal_is_daily)
        with self.assertRaises(ValueError):
            SeriesHost(table.host, table.port.catalog, allow_weak=1)


if __name__ == "__main__":
    unittest.main()
