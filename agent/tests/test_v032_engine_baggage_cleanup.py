"""Offline navigation, season and host regression checks for the v0.3.2 cleanup."""
from datetime import datetime
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock, call, patch

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))

from engine_kit import Rig, Screen, VirtualClock, spec
from ma9_agent import android_season, daily_events, daily_loot, nav_index, navigation, season_entry, season_special
from ma9_agent.android_host import AndroidHostSession
from ma9_agent.engine import bridge
from ma9_agent.engine.chart import Engine
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.ledger import StartBlocked, StartLedger
from ma9_agent.engine.nav.navigator import _NavTracker, menu_exit_wait, run_navigate_to
from ma9_agent.engine.purse import Purse
from ma9_agent.engine.recovery import CHINA, FaultError
from ma9_agent.game_client import CLIENTS
from ma9_agent.viewport import action_layout


def frame(value=60):
    return np.full((720, 1280, 3), value, np.uint8)


@pytest.mark.parametrize("channel", ["小米", "华为"])
def test_channel_from_request_or_host(channel):
    package = CLIENTS[channel][0]
    ctx = NS(daily_game_port=NS(inspect=Mock(return_value=package)))
    assert navigation.huawei_target(ctx, NS(target_package=package)) == (channel == "华为")
    ctx.daily_game_port.inspect.assert_not_called()
    session = NS(hub=lambda: False, text="", frame=frame(), bundle_root=ROOT, read=Mock())
    with patch.object(navigation.hms, "candidate", return_value=True), patch.object(navigation, "recover_navigation") as go:
        daily_loot._prepare_loot(ctx, session, NS(auto_navigate=True))
    assert go.call_args.kwargs.get("huawei", False) == (channel == "华为")
    assert go.call_args.kwargs.get("interrupted", False) == (channel == "华为")
    session.ctx, session.check, session.rows = ctx, Mock(), []
    session.text, session.gallery = navigation.hms.LABEL, lambda: True
    with (patch.object(navigation.hms, "candidate", return_value=True),
          patch.object(navigation.hms, "observe", return_value=True),
          patch.object(navigation, "recover_navigation") as recover):
        daily_events.DailyEvents.home_to_gallery(session)
    assert recover.call_count == int(channel == "华为")


def test_two_distinct_back_pages_one_recheck_each():
    images = [frame(45), frame(140), frame(200)]
    ocr = Mock(return_value=[])
    trace = {}
    with (patch.object(navigation.DailyGuard, "tap") as tap,
          patch.object(navigation, "route", side_effect=lambda *_a, **_k:
                       ("back_event", (40, 30)) if tap.call_count < 2 else ("ready", "daily_tab")),
          patch("ma9_agent.mp_runtime._emit_mp_gui_log")):
        ok = navigation.recover_navigation(NS(), ROOT, "daily", capture=lambda _: images[tap.call_count],
                                           ocr=ocr, sleep=lambda _: None, report=trace)
    assert ok and tap.call_count == 2, trace
    assert ocr.call_count == 6  # Four action observations and two ready observations.


def test_new_spend_warning_before_back_vetoes_tap():
    with (patch.object(navigation.DailyGuard, "tap") as tap,
          patch.object(navigation, "route", side_effect=[("home", (80, 30)), navigation.Halt("popup:purchase")]),
          patch("ma9_agent.mp_runtime._emit_mp_gui_log")):
        assert not navigation.recover_navigation(NS(), ROOT, "daily", capture=lambda _: frame(),
                                                 ocr=lambda *_: [], sleep=lambda _: None)
    tap.assert_not_called()


def test_two_round_trips_and_stalls():
    tracker = _NavTracker(("state", 1))
    for i, node in enumerate("ABAB"):
        assert tracker.check_next(node, "back", max_stalls=3) is None
        tracker.pending = node, "back", i
        tracker.sync_sent(i + 1)
    assert tracker.check_next("A", "back", max_stalls=3).startswith("nav_oscillation")
    tracker.sent_hops = [("A", "back")] * 3
    assert tracker.check_next("A", "back", max_stalls=3).startswith("nav_no_progress")


def test_generic_menu_confirmation():
    run = NS(streak=2, watched=.8, last_input_at=0, clock=NS(monotonic=lambda: .8))
    view = NS(page="menu", obs=Observation(2, .8))
    assert menu_exit_wait(run, view, node="menu.subpage") is None
    for kwargs in (dict(ocr_reused=True), dict(reused_from=1), dict(complete=False)):
        view.obs = Observation(2, .8, **kwargs)
        assert menu_exit_wait(run, view, node="menu.subpage") is not None


def test_opening_title_does_not_trigger_premature_back():
    slides = iter([Screen("menu", {"subpage": "menu.subpage"}, ("返回",), words=("试驾挑战",))] * 3)
    hub = Screen("hub", buttons=("试驾挑战",))
    lobby = Screen("series", {"series": "试驾挑战"})
    rig = Rig([spec("hub"), spec("menu"), spec("series")], lambda: next(slides, lobby) if rig.taps else hub)
    try:
        assert run_navigate_to(rig, "mp.trial_lobby").result == "arrived"
        assert rig.taps == ["试驾挑战"]
    finally:
        rig.close()


def test_explorer_polls_early_and_flushes_once():
    x = object.__new__(nav_index.NavExplorer)
    x.port, x.graph, x.store = Mock(), Mock(), Mock()
    x.sleep, x.emit_log, x.stop_check = Mock(), Mock(), lambda: False
    x.total_edges_executed, x.max_total_edges = 0, 10
    image = frame()
    nodes = [nav_index.ScreenObservation(n, layout=action_layout(image), anchors={"go": (80, 30)}) for n in "ABC"]
    edges = [nav_index.NavEdge("go", a, b, "tap") for a, b in ("AB", "BC")]
    x.observe = lambda **_: (image, [], nodes[x.port.tap.call_count])
    x.graph._applicable_edges.side_effect = x.graph.plan_route.side_effect = lambda *_, **kwargs: [edges[x.port.tap.call_count]]
    with patch.object(nav_index, "control_allowed", return_value=True):
        assert x.navigate_to("C").node_id == "C"
    assert x.sleep.call_args_list == [call(.32), call(.35)] * 2
    assert x.store.record_transition.call_count == 2
    x.store.save.assert_called_once()


@pytest.mark.parametrize("parked,preview,enabled", [(False, False, False), (True, True, False), (True, False, True)])
def test_midnight_policy_shared_by_campaign_and_engine(tmp_path, parked, preview, enabled):
    host = Mock(folder=tmp_path, ledger=StartLedger(None, lambda: 0), local_android=True)
    job = NS(name="classic", engine=NS())
    with (patch.object(bridge, "session_roots", return_value=(ROOT, tmp_path)),
          patch.object(bridge, "_StatusMirror"), patch.object(bridge, "Host", return_value=host),
          patch("ma9_agent.runtime_config.load_resolved_strategies"),
          patch.object(bridge, "_build_mode_job", return_value=(NS(), job, {})),
          patch.object(bridge, "Campaign") as campaign):
        campaign.return_value.run.return_value = bridge.Report("finished", "done", {}, {})
        bridge.execute_bridged_job(NS(), ROOT, mode_key="classic", module_label="多人上",
                                   preview=preview, wait_when_parked=parked)
    assert campaign.call_args.kwargs["midnight_silence"] is job.engine.midnight_silence is enabled
    job.engine.preview, job.engine.ledger = preview, NS(in_flight=enabled)
    assert Engine._wait_midnight_refresh(job.engine, NS(launched=False), NS()) is None
    clock = VirtualClock(datetime(2026, 12, 30, 23, 58, tzinfo=CHINA).timestamp())
    engine = NS(midnight_silence=enabled, preview=preview, clock=clock, ledger=host.ledger, journal=Mock(),
                gateway=Mock(), chart=NS(start="menu"), _deadline=60)
    Engine._wait_midnight_refresh(engine, NS(launched=False, entered=0), NS(name="menu"))
    assert clock.monotonic() == (240 if enabled else 0)


def test_season_one_read_per_action_and_guard_on_every_frame():
    s = NS(root=ROOT, images=ROOT, frame=frame(), rows=[], vehicles={}, tap=Mock(), swipe=Mock(), read=Mock())
    hero = NS(car="Car", subtitle="特殊赛事", cta_point=(900, 550))
    with (patch.object(season_entry, "navigation_template"), patch.object(season_entry, "season_label", return_value=True),
          patch.object(season_entry, "event_menu_warning", return_value=False),
          patch.object(season_entry, "guard_reason", return_value=None) as guard,
          patch.object(season_entry, "route", return_value=("ready", "hub")),
          patch.object(season_entry, "season_tab_selected", side_effect=[False, True, True, True]),
          patch.object(season_entry, "season_tab_point", return_value=(300, 660)),
          patch.object(season_entry, "observe_hero", side_effect=[None, None, hero]),
          patch.object(season_entry, "find_sidebar_card", side_effect=[None, ("Car", (160, 350))])):
        assert season_entry.open_season_event(s, kind="special_event") == "Car"
    assert s.tap.call_count == 3 and guard.call_count == 5
    s.swipe.assert_called_once()
    assert s.read.call_args_list == [call(.6), call(.6), call(.65)]


@pytest.mark.parametrize("warning", ["购买", "￥68", "支付", "立即补充"])
def test_season_spend_veto(warning):
    assert season_entry.guard_reason(frame(), [dict(text=warning, confidence=.99, box=[600, 350, 80, 30])])


def test_stage_entry_reads_only_after_tap_and_png_is_optional(tmp_path):
    s = object.__new__(season_special.SpecialEventSession)
    s.args, s.log, s.frame, s.rows, s.n = NS(evidence=False), tmp_path, frame(), [], 1
    s.done, s.total, s.overview = 12, 300, Mock(return_value=[12, 300])
    s.is_overview = s._ranking_stage_open = lambda: False
    s.stable, s.stage, s.tap, s.read, s.record = Mock(), lambda: 30, Mock(), Mock(), Mock()
    with patch.object(season_special, "stage_cards", return_value={30: 500}):
        assert s.enter(30)
    s.tap.assert_called_once()
    s.overview.assert_called_once()
    s.read.assert_called_once_with(1.6)
    assert not list(tmp_path.iterdir())
    s.save(force=True)
    s.args.evidence, s.n = True, 2
    s.save()
    assert len(list(tmp_path.glob("*.png"))) == 2


def test_weekend_valid_strip_does_not_require_a_second_sweep():
    s = object.__new__(season_special.WeekendRampageSession)
    goals = {"完成比赛": [1, 3]}
    s.scan_pages, s.percent = Mock(return_value=goals), None
    assert s.scan() == goals
    s.scan_pages.assert_called_once()
    assert s.next_stage(1) is None


def test_weekend_stationary_strip_only_resets_once():
    s = object.__new__(season_special.WeekendRampageSession)
    s.long_strip_reset, s.level, s.text, s.rows, s.frame = True, 1, "", [], frame()
    s.stable, s.stage, s.record, s._scroll_cards = Mock(), lambda: 1, Mock(), Mock()
    goals = {"完成比赛": [1, 3]}
    s.read_card_page = Mock(side_effect=[(goals, False), (goals, True)])
    with patch.object(season_special, "condition_card_frames", return_value=((300, 250, 280, 330),)):
        assert s.scan() == goals
    assert s._scroll_cards.call_args_list.count(call(290, 1120)) == 1


def test_android_auto_and_stage_range(tmp_path):
    host = AndroidHostSession(ROOT, tmp_path)
    opts = dict(auto=True, backfill=True, stage=30, event="special", mode="preview", evidence=True)
    with (patch.object(host, "_probe_live_account_conflict", return_value=False),
          patch.object(android_season, "_AndroidSpecial") as cls,
          patch.object(daily_loot.Loot, "read"), patch.object(android_season, "is_mp_weekend_showdown", return_value=False),
          patch.object(android_season, "recover_navigation", return_value=True), patch.object(android_season, "_format_season")):
        host._run_ticket_event("season_events", opts, 0)
        args = cls.call_args.args[3]
        assert args.stage == 30 and args.auto and args.backfill and args.evidence and not args.refill
        s = object.__new__(season_special.SpecialEventSession)
        s.done, s.required, s.total, s.auto = 12, 20, 300, args.auto
        s.unavailable_levels, s.failed, s.gate = set(), {}, None
        s.enter, s.pick_recovery = Mock(side_effect=[False, True]), Mock(return_value=29)
        s.note, s.checkpoint = Mock(), Mock()
        s.visit(args.stage)
        assert s.enter.call_args_list == [call(30), call(29)] and s.gate == (30, 20)
        for invalid in (True, 0, 31):
            with pytest.raises(ValueError):
                host._run_ticket_event("season_events", dict(opts, stage=invalid), 0)


def test_android_zero_cost_options_and_round_limits(tmp_path):
    host = AndroidHostSession(ROOT, tmp_path, supports_multitouch=True)
    opts = dict(mode="race", car_browse_mode="detail_arrow", inter_race_rest_sec=7, min_car_score=900, preferred_car_keywords=["GT"],
                hunt_stop_on_finite_done=False, condition_keyword="速度", allow_weak=True,
                allow_rank_fallback=True, upload_race_tape_enabled=True)
    with (patch.object(host, "_probe_live_account_conflict", return_value=False),
          patch.object(host, "_can_live_drive", return_value=True),
          patch("ma9_agent.android_host._engine_progress"), patch.object(bridge, "gray_engine_enabled", return_value=True),
          patch.object(bridge, "execute_bridged_job", side_effect=StopIteration) as execute):
        for rounds in (21, 999, -1):
            with pytest.raises(StopIteration):
                host._run_daily_loot(dict(opts, rounds=rounds), 0)
            assert execute.call_args.kwargs["max_rounds"] == (None if rounds == -1 else rounds)
            daily = execute.call_args.kwargs["daily_options"]
            assert all(daily[k] == opts[k] for k in bridge.ANDROID_UI_OPTIONS if k in opts)
        with pytest.raises(StopIteration):
            host._run_ticket_event("daily_events", dict(opts, event="condition"), 0)
        assert execute.call_args.kwargs["daily_options"]["event_keyword"] == "速度"
        with pytest.raises(StopIteration):
            host._run_multiplayer(dict(opts, event="trial"), 0)
        assert execute.call_args.kwargs["allow_weak"]
        assert execute.call_args.kwargs["selection_options"]["allow_rank_fallback"]
        for invalid in (True, 0, -2, 1000):
            with pytest.raises(ValueError):
                host._run_daily_loot(dict(opts, rounds=invalid), 0)
        for method in (host._run_daily_loot, host._run_multiplayer):
            with pytest.raises(ValueError):
                method(dict(opts, refill=True), 0)
        with pytest.raises(ValueError):
            host._run_ticket_event("season_events", dict(opts, refill=True), 0)


def test_blue_fuse_and_single_start_remain_hard_stops(tmp_path):
    purse = Purse(blue_fuse=True)
    purse.check((100, 1000))
    with pytest.raises(FaultError):
        purse.check((99, 2000))
    ledger = StartLedger(tmp_path / "starts.jsonl", lambda: 1.)
    permit = ledger.reserve("daily.loot")
    ledger.arm(permit)
    with pytest.raises(StartBlocked):
        ledger.arm(permit)
    with pytest.raises(StartBlocked):
        ledger.reserve("daily.loot")
