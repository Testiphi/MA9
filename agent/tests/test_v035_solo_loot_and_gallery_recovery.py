"""Offline chart replays with a real gallery strip and a scripted input channel."""
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np
import pytest

from engine_kit import VirtualClock
from test_loot_degraded_gallery import _fixture
from test_ultrawide_cutout_loot import ROOT, _row
from ma9_agent.engine.car_picker import PickerResult, PickerStatus
from ma9_agent.engine.daily_event_flow import ConditionCard, ConditionEventJob, CupsEventJob, HuntEventJob
from ma9_agent.engine.evidence import Control, Observation, PageCatalog, PageRead, PageSpec, Risk
from ma9_agent.engine.gallery_navigation import GallerySweep
from ma9_agent.engine.gateway import Gateway, Observer
from ma9_agent.engine.ledger import StartLedger, PRESSED
from ma9_agent.engine.loot_flow import LOOT_CHART, LootJob, LootRound
from ma9_agent.engine.loot_pages import daily_gallery
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.season_special import SpecialEventSession
from ma9_agent.viewport import ViewportLayout, action_layout, bind_capture


class Replay:
    def __init__(self, mode="daily.loot", *, stuck=False, viewport=(1570, 720, 81)):
        self.mode, self.stuck = mode, stuck
        self.clock, self.actions, self.events = VirtualClock(), [], []
        self.ledger = StartLedger(None, self.clock.wall)
        self.page = "home"
        self._sweep = GallerySweep()
        self.host = self
        self.event_context_verified = False
        self.poster, self.rows, _ = _fixture(viewport, "empty")
        self.layout = action_layout(self.poster)
        self.rows.append(_row(205, 220, 240, 45, "购买传奇通行证"))
        self.rows.append(_row(130, 95, 150, 30, "每日赛事"))
        for x in range(220, viewport[0]-180, 188):
            self.poster[475:690, x:x+176] = (190, 115, 60)
            self.rows.append(_row(x+15, 482, 116, 25, "08天22小时"))
        self.selected, self.entry_rows, self.entry = _fixture(viewport, "selected")
        self.blank = bind_capture(np.full_like(self.poster, 60), layout=self.layout)
        self.hub, self.job, self.facts = {
            "daily.loot": ("loot_hub", LootJob, dict(ticket_cost=0, zero_ticket_verified=True)),
            "daily.condition": ("condition_event_hub", ConditionEventJob,
                                dict(title="条件赛", ticket_cost=2, cards=(ConditionCard("完赛", 0, 1, "finish"),))),
            "daily.hunt": ("daily_hunt_hub", HuntEventJob, dict(car_title="LEAF", ticket_cost=2, pending_count=1, event_kind="hunt")),
            "daily.cups": ("daily_cups_hub", CupsEventJob, dict(grade="D", ticket_cost=1, goals=(NS(car="LEAF", pending=True),))),
        }[mode]
        self.garage = "loot_garage" if mode == "daily.loot" else "daily_event_garage"
        pages = DEFAULT_REGISTRY.catalog_for((mode,)).pages
        specs = [PageSpec(p.name, lambda obs, name=p.name: self.read_page(obs, name), p.modal, p.hazard)
                 for p in pages.values()]
        self.catalog = PageCatalog(specs)
        self.observer = Observer(self.capture, self.ocr, self.catalog, self.clock, lambda: False)
        self.gateway = Gateway(self.observer, self.tap, self.ledger, journal=self.journal)

    def journal(self, event, **fields):
        self.events.append((event, fields))

    def capture(self):
        self.clock.sleep(.12)
        return {"poster": self.poster, "target": self.selected}.get(self.page, self.blank)

    def ocr(self, frame):
        return self.rows if self.page == "poster" else self.entry_rows if self.page == "target" else []

    def read_page(self, obs, name):
        if self.page in ("poster", "target"):
            if name != "daily_gallery":
                return None
            if self.page == "poster" or self.mode == "daily.loot":
                return daily_gallery(obs, root=ROOT)
            return PageRead(("event",), {}, {"赛事入口": Control("进入", self.entry)})
        if name != self.page:
            return None
        if name == "home":
            return PageRead(("daily",), dict(active_tab="home.daily"), {"探索赛事": Control("探索赛事", (950, 480))})
        if name == self.hub:
            return PageRead(("hub",), dict(tickets=5, coins=5000, blue_tokens=300, **self.facts), {"选车": Control("比赛", (980, 650), navigates=True)})
        return PageRead(("garage",))

    def tap(self, x, y):
        self.actions.append((self.page, x, y))
        if self.page == "home":
            assert (x, y) == (950, 480) and not self.event_context_verified
            self.page = "poster" if len(self.actions) == 1 else "target"
        elif self.page == "target":
            assert abs(x-self.entry[0]) < 10 and abs(y-self.entry[1]) < 10
            self.page = self.hub
        elif self.page == self.hub:
            assert (x, y) == (980, 650)
            self.page = "home" if sum(a[0] == self.hub for a in self.actions) == 1 else self.garage
        else:
            assert self.stuck and self.page == "poster" and self.layout.safe_inset_left <= x and y < 80
            self.page = "home"
        return True

    def swipe(self, host, start, end, duration):
        assert self.page == "poster"
        self.actions.append(("swipe", start, end))
        if not self.stuck:
            self.page = "target"
        return True

    def choose(self, run, *args):
        assert self.page == self.garage
        if self.mode == "daily.loot":
            assert self.event_context_verified and run.memo.garage_request_input == 0
        else:
            assert run.memo.hub_seen
        return PickerResult(PickerStatus.EMPTY, "garage_reached")

    def run(self):
        with patch("ma9_agent.engine.gallery_navigation.swipe_canvas", self.swipe):
            return self.job(self.gateway, self.clock, self, preview=True, journal=self.journal).run()


@pytest.mark.parametrize("mode", ["daily.loot", "daily.condition", "daily.hunt", "daily.cups"])
def test_offer_then_stray_home_reenters_verified_garage(mode):
    replay = Replay(mode)
    replay.page = "poster"
    seen = replay.catalog.read(Observation(1, 0., replay.poster, tuple(replay.rows)))
    assert seen.page == "daily_gallery" and seen.risk.level == Risk.OFFER
    assert not {"战利品卡片", "战利品入口", "赛事入口"}.intersection(seen.read.controls)
    replay.page = "home"
    result = replay.run()
    assert result.result == "empty" and result.facts["reason"] == "garage_reached", (result, replay.events[-10:])
    assert [a[0] for a in replay.actions] == ["home", "swipe", "target", replay.hub, "home", "target", replay.hub]
    _, start, end = replay.actions[1]
    assert replay.layout.canvas_width == 1570
    assert replay.layout.active_left + replay.layout.safe_inset_left == 81
    assert 81 <= end[0] < start[0] < 1570
    assert start[1] == end[1] == replay.layout.y_to_canvas(585, "bottom")
    assert not replay.ledger.entries


def test_full_canvas_cutout_stays_inside_safe_content():
    replay = Replay()
    layout = ViewportLayout(1570, 720, 1570, 720, 0, 1570, safe_inset_left=81)
    bind_capture(replay.poster, layout=layout)
    assert action_layout(replay.poster) == layout
    assert replay.run().result == "empty"
    kind, start, end = replay.actions[1]
    assert kind == "swipe" and 81 <= end[0] < start[0] < 1570
    assert start[1] == end[1] == layout.y_to_canvas(585, "bottom")


def test_stalled_poster_exits_only_through_header():
    replay = Replay(stuck=True, viewport=(1280, 720, 0))
    result = replay.run()
    assert result.result == "empty", (result, replay.events[-8:])
    assert [a[0] for a in replay.actions[:6]] == ["home", "swipe", "swipe", "swipe", "poster", "home"]


def test_approach_relocation_drops_stale_approval_and_cursor():
    port = NS(event_context_verified=True, _sweep=GallerySweep(edges=1, complete=True))
    memo = LootRound(port, garage_request_input=4, legacy_hub_entry=True, gallery_sweeps=14, preview_requested=True)
    memo.recovery.visit = 1
    run = NS(memo=memo, launched=False, permit=None, state_visits=3, streak=2)
    now = NS(page="loot_garage", facts={})
    action = LOOT_CHART.states["approach"].on[now.page](run, now)
    assert action.control == "返回" and not port.event_context_verified
    assert memo.garage_request_input is None and not memo.preview_requested and not memo.legacy_hub_entry
    assert memo.gallery_sweeps == port._sweep.edges == 0 and not port._sweep.complete


def test_stuck_poster_without_safe_top_control_stops():
    replay = Replay(stuck=True)
    with patch("ma9_agent.engine.menu_evidence.button_risk", side_effect=lambda obs, pt, **kw: pt[1] < 80):
        result = replay.run()
    assert result.result == "gallery_uncertain"
    assert [a[0] for a in replay.actions] == ["home", "swipe", "swipe", "swipe"]


def test_spending_dialog_never_scrolls_or_taps():
    replay = Replay()
    replay.rows.append(_row(650, 340, 160, 40, "确认购买"))
    result = replay.run()
    assert result.kind == "failed" and result.result == "gallery_risk"
    assert replay.actions == [("home", 950, 480)]


def season(tmp_path):
    s = object.__new__(SpecialEventSession)
    s.ledger = StartLedger(tmp_path / "starts.jsonl", VirtualClock().wall)
    s.level, s.featured_car, s.assigned = 3, "LEAF", None
    s.frame = np.full((720, 1280, 3), 80, np.uint8)
    s.rows = [_row(x, 650, 100, 30, label) for x, label in
              ((300, "赛季赛事"), (510, "每日赛事"), (730, "多人游戏"))]
    s.read, s.stable = Mock(), Mock()
    s._car_detail_open = Mock(return_value=False)
    s.is_overview, s.enter = Mock(return_value=True), Mock(return_value=True)
    s.stage = Mock(return_value=3)
    return s


def test_season_reopens_original_stage_with_a_two_attempt_limit(tmp_path):
    s = season(tmp_path)
    with patch("ma9_agent.season_special.open_season_event", return_value="LEAF") as reopen:
        with pytest.raises(RuntimeError, match="反复回到主页"):
            s.inspect_car()
        assert reopen.call_count == s.enter.call_count == 2
        assert reopen.call_args.kwargs["target_car"] == "LEAF"
        s.enter.assert_called_with(3)
        assert not s.ledger.entries


def test_season_home_during_car_lookup_rechecks_the_stage(tmp_path):
    s = season(tmp_path)
    home, s.rows = s.rows, []
    s.snapshot, s.wait_for_ticket_rollover = Mock(), Mock()
    s.button, s.save, s.safe = Mock(return_value=(1050, 650)), Mock(), Mock()
    s.car_list, s.star_detail_hint = Mock(return_value=False), Mock(return_value=False)
    s.record, s.back, s.unavailable, s.vehicles = Mock(), Mock(), Mock(return_value=True), []
    s.tap = Mock(side_effect=lambda *_: setattr(s, "rows", home if s.tap.call_count == 1 else []))
    def reopen(*args, **kwargs):
        s.rows = []
        return "LEAF"
    with patch("ma9_agent.season_special.open_season_event", side_effect=reopen) as entry, \
            patch("ma9_agent.season_special.candidate_car", return_value="LEAF"), \
            patch("ma9_agent.season_special.required_conditions", return_value=None):
        assert s.inspect_car() is False  # The recovered vehicle is explicitly unavailable.
        assert s.assigned == "LEAF" and s.tap.call_count == 2
        entry.assert_called_once()
        s.enter.assert_called_once_with(3)
        s.stable.assert_called_once_with(expected=3)
        s.unavailable.assert_called_once()
        assert not s.ledger.entries


@pytest.mark.parametrize("sent", [False, True])
def test_season_never_reopens_after_start(tmp_path, sent):
    s = season(tmp_path)
    s.ledger.arm(s.ledger.reserve("season.special"))
    if sent:
        s.ledger.advance(PRESSED)
    with patch("ma9_agent.season_special.open_season_event") as reopen:
        with pytest.raises(RuntimeError, match="发车未结算"):
            s.inspect_car()
        reopen.assert_not_called()
        assert s.ledger.in_flight and len(s.ledger.entries) == 1
