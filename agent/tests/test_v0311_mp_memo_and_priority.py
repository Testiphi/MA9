"""MP rule, proof, dispatch and fuel-wait regressions without a device or live profile."""
from dataclasses import replace
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ma9_agent import mp_slot_search, mp_card_screen
from ma9_agent.engine import mp_flow, pass_free_refill, trial_selection
from ma9_agent.engine.car_picker import mp_memo_adapter as adapter
from ma9_agent.engine.car_picker.policy import MpCarPolicy, TrialCarPolicy
from ma9_agent.engine.car_picker.priority_selector import (
    ROOT, LEAGUES, is_blacklisted, match_priority_rank, parse_rule, priority_rule, vehicle_info,
)
from ma9_agent.engine.car_picker.types import CarCandidate, PolicyAction, ScanSummary
from ma9_agent.engine.mp_flow import Choice, Selection
from ma9_agent.models import League


def car(title, score=800, fuel=2, **changes):
    row = vehicle_info(title)
    return replace(CarCandidate(row.get("id", title), row.get("title", title), score, 1000, fuel, 6, 3, 4,
                                (10, 10), (0, 0, 20, 20), fuel > 0, False, "ready" if fuel else "no_fuel",
                                tier="小白"), **changes)


def summary(*cards, swept=True):
    return ScanSummary(0, False, swept, swept, 0, candidates_seen=cards)


@pytest.fixture
def store(monkeypatch):
    local = adapter.MemoryStore()
    monkeypatch.setitem(sys.modules, "ma9_agent.engine.account_memo",
                        SimpleNamespace(get_account_memo_store=lambda: local))
    return local


@pytest.mark.parametrize("alias,title", [
    ("电驴", "DS Automobiles DS E-Tense"), ("莲花", "Lotus Elise Sprint 220"),
    ("PS龙", "Bugatti Chiron Pur Sport"), ("KTM", "KTM X-Bow GTX"), ("五菱", "Chevrolet Corvette Grand Sport"),
    ("Proqo R1", "Praga R1"), ("eLiSe SpRiNt", "Lotus Elise Sprint 220"),
])
def test_catalog_and_aliases(alias, title):
    row = vehicle_info(alias)
    assert row["title"] == title
    assert match_priority_rank(row["id"], {"ordered_titles": [alias]}) == 0
    assert is_blacklisted(alias, {"blacklisted_ids": [row["id"]]})
    assert not is_blacklisted("LEGO Technic Bugatti Chiron Pur Sport", {"blacklisted_titles": ["PS龙"]})
    assert match_priority_rank("DS E-Tense Performance", {"ordered_titles": ["电驴"]}) is None


def test_config_sources(tmp_path, monkeypatch):
    def payload(name):
        return {"cups": {"D": {"ordered_titles": [name]}}}

    active = {}
    monkeypatch.setitem(sys.modules, "ma9_agent.engine.bridge_priority_options",
                        SimpleNamespace(get_active_car_priority_overrides=lambda: active))
    monkeypatch.delenv("MA9_CAR_PRIORITY_JSON", raising=False)
    (tmp_path / "state").mkdir()
    (tmp_path / "state/car_priority_overrides.json").write_text(json.dumps(payload("KTM")), encoding="utf-8")
    assert match_priority_rank("KTM", priority_rule("cups", "D", data_dir=tmp_path)) == 0
    monkeypatch.setenv("MA9_CAR_PRIORITY_JSON", json.dumps(payload("电驴")))
    assert match_priority_rank("电驴", priority_rule("cups", "D")) == 0
    active.update(payload("莲花"))
    assert match_priority_rank("莲花", priority_rule("cups", "D")) == 0
    assert match_priority_rank("PS龙", priority_rule("cups", "D", json.dumps(payload("PS龙")))) == 0


@pytest.mark.parametrize("league", LEAGUES)
def test_ordered_three_across_leagues_and_pages(league):
    first, second, third = car("电驴"), car("莲花", 950), car("KTM", 990)
    rule = priority_rule("mp1", league, {"mp1": {LEAGUES[league]: {
        "ordered_ids": [first.vehicle_id], "ordered_titles": ["电驴", "莲花", "KTM"]}}})
    policy = MpCarPolicy(rule, False)
    assert policy.decide([third, second], summary(swept=False))[0] == PolicyAction.SCROLL_NEXT
    assert policy.decide([third, second, first], summary())[1] == first
    assert policy.decide([third, second], summary(car("电驴", fuel=0)))[1] == second
    assert policy.decide([third], summary(car("电驴", fuel=0), car("莲花", fuel=0)))[1] == third
    assert policy.decide([third], summary(second))[:2] == (PolicyAction.SCROLL_PREV, second)


def test_positive_immediate_negative_only_on_complete(store):
    memory = adapter.LeagueMemo("青铜")
    memory.observe([car("莲花")], swept=False)
    assert store.get_mp_league_has_90pct("bronze") is None
    memory.observe([], swept=True)
    assert store.get_mp_league_has_90pct("bronze") is False
    memory.observe([car("KTM", score=901, fuel=0)], swept=False)
    assert store.get_mp_league_has_90pct("青铜") is True
    memory.observe([], swept=True)
    assert store.get_mp_league_has_90pct("青铜") is True


def test_owned_and_pass(store):
    for c in [car("PS龙", regulated=True), car("电驴", uncertain=True),
              car("莲花", fuel=0, reason="locked_or_upgrade")]:
        adapter.record_owned(replace(c, capacity=7))
    assert not store.owned_vehicles and not store.pass_profile
    owned = car("KTM", capacity=7, fuel=0)
    adapter.record_owned(owned)
    row = store.owned_vehicles[owned.vehicle_id]
    assert (row["title"], row["stars"], row["rank"], row["max_fuel_seen"]) == ("KTM X-Bow GTX", 3, 800, 7)
    assert store.pass_profile["status"] == "active"
    pass_free_refill._observe_gate([{"text": "购买传奇通行证"}])
    assert store.pass_profile["status"] == "inactive_today"
    purse = Mock(known=(100, 100), blue_dropped=False)
    policy = pass_free_refill.PassFreeRefill(True)
    policy.reserve(purse, purse.known)
    assert store.pass_profile["status"] == "inactive_today"
    policy.finish(purse, purse.known, purse.known)
    assert store.pass_profile["evidence"] == "pass_free_refill"


def setup_classic(monkeypatch, visible, pages, config=None):
    nav = Mock()
    nav.sample.return_value = League.BRONZE
    monkeypatch.setattr(mp_slot_search, "SlotNavigator", Mock(return_value=nav))
    monkeypatch.setattr(mp_card_screen, "is_owned_filter_enabled_visual", lambda frame: True)
    monkeypatch.setattr(adapter, "_classic_cards", lambda *a: {c: SimpleNamespace(vehicle_title=c.title) for c in visible})
    monkeypatch.setattr(adapter, "league_pages", pages)
    opened = Mock(return_value=Selection(Choice.READY, "selected_ready"))
    monkeypatch.setattr(trial_selection, "_open_classic", opened)
    host = Mock(root=ROOT, context=SimpleNamespace(), data_root=None)
    port = SimpleNamespace(host=host, _strategy={}, _ranks=[], selection_options={"car_priority_overrides": config or {}},
                           choose=Mock(return_value=Selection(Choice.READY, "automatic")))
    memo = SimpleNamespace(port=port, lobby={"league": "青铜"}, series=mp_flow.CLASSIC, rejected_trial={})
    return memo, opened


def test_zero_swipe_dispatch(monkeypatch, store):
    store.record_mp_league_sweep("青铜", True, 0)
    pages = Mock(side_effect=AssertionError("unexpected survey"))
    memo, opened = setup_classic(monkeypatch, [car("KTM"), car("电驴", 890), car("莲花", 900, 0)], pages)
    run = Mock()
    assert mp_flow._pick_with_rules(run, memo).choice == Choice.READY
    assert opened.call_args.args[3].score == 890
    run.log.assert_called_once_with("choice", message=adapter.FAST_LOG)
    memo.port.choose.assert_not_called()


@pytest.mark.parametrize("behavior,owned,expected", [
    ("fallback_auto", True, Choice.READY), ("wait_selected", True, Choice.EMPTY),
    ("wait_selected", False, Choice.READY),
])
def test_empty_preference_and_missing_target(monkeypatch, store, behavior, owned, expected):
    cards = [car("莲花")] + ([car("KTM", fuel=0)] if owned else [])
    pages = Mock(return_value=[({c: SimpleNamespace(vehicle_title=c.title) for c in cards}, True)])
    config = {"mp1": {"bronze": {"ordered_titles": ["KTM"], "empty_fuel_behavior": behavior}}}
    memo, opened = setup_classic(monkeypatch, [], pages, config)
    run = Mock()
    result = mp_flow._pick_with_rules(run, memo)
    assert result.choice == expected
    opened.assert_not_called()
    if expected == Choice.EMPTY:
        memo.port.choose.assert_not_called()
        assert result.facts["next_fuel_ready_at"] and result.facts["availability"]["wait_eligible"]
    else:
        memo.port.choose.assert_called_once()
    if not owned:
        assert "未找到已解锁" in run.log.call_args.kwargs["message"]


def test_interrupted_survey_never_allows_an_unrelated_car(monkeypatch, store):
    def interrupted(*args):
        yield {car("KTM"): SimpleNamespace(vehicle_title="KTM")}, False
        raise mp_slot_search.SlotBlocked("mp_sweep_incomplete")

    config = {"mp1": {"bronze": {"ordered_titles": ["莲花"], "empty_fuel_behavior": "wait_selected"}}}
    memo, opened = setup_classic(monkeypatch, [], interrupted, config)
    assert mp_flow._pick_with_rules(Mock(), memo).choice == Choice.UNSURE
    memo.port.choose.assert_not_called()
    assert store.get_mp_league_has_90pct("bronze") is None


@pytest.mark.parametrize("behavior", ["wait_selected", "fallback_auto"])
def test_trial_filter_priority_and_wait(behavior):
    blocked, first, second, other = [car(title, score, regulated=True)
                                     for title, score in [("PS龙", 999), ("电驴", 800), ("莲花", 850), ("KTM", 950)]]
    rule = parse_rule(dict(preferred_ids=[blocked.vehicle_id, first.vehicle_id], preferred_titles=["莲花"],
                           blacklisted_titles=["PS龙"], empty_fuel_behavior=behavior))
    policy = TrialCarPolicy("小白", rule=rule)
    assert policy.decide([blocked, first, second, other], summary())[1] == first
    assert policy.decide([blocked, second, other], summary(first))[0] == PolicyAction.SCROLL_PREV
    dry = replace(first, fuel=0, playable=False, reason="no_fuel")
    assert policy.decide([blocked, second, other, dry], summary())[1] == second
    action, picked, reason = policy.decide([blocked, other, dry], summary())
    if behavior == "wait_selected":
        assert (action, picked, reason) == (PolicyAction.EMPTY, None, "wait_selected")
    else:
        assert picked == other
    assert policy.decide([blocked], summary())[1] == blocked


def test_remembered_main_fleet_never_enables_fallback(monkeypatch, store):
    from ma9_agent.engine import classic_selection
    store.record_mp_league_sweep("bronze", True, 1)
    memo, opened = setup_classic(monkeypatch, [car("KTM")], Mock())
    strict = Mock(return_value=(Selection(Choice.EMPTY, "no_playable_car_found"), {}))
    monkeypatch.setattr(classic_selection, "choose_classic_car", strict)
    assert mp_flow._pick_with_rules(Mock(), memo).choice == Choice.EMPTY
    assert strict.call_args.kwargs["strategy"]["rank_fallback_policy"] == "strict_90"
    assert "rank_fallback_policy" not in memo.port._strategy
    opened.assert_not_called()


def test_physical_end_requires_contiguous_slots(monkeypatch):
    from ma9_agent import mp_slot_screen
    nav = SimpleNamespace(page_limit=1, anchor=lambda tier: mp_slot_screen.FIRST, frame=None, rows=(), view={})
    monkeypatch.setattr(mp_slot_screen, "last_column", lambda *a: 2)
    monkeypatch.setattr(mp_slot_screen, "measured_columns", lambda *a: 1)
    page = {car("KTM", slot=1): None}
    monkeypatch.setattr(adapter, "_classic_cards", lambda *a, **k: page)
    seq = adapter.league_pages(None, nav, League.BRONZE, None)
    assert not next(seq)[1]
    with pytest.raises(mp_slot_search.SlotBlocked):
        next(seq)
    page[car("电驴", slot=2, fuel=0)] = None
    assert list(adapter.league_pages(None, nav, League.BRONZE, None)) == [(page, True)]


def test_rejected_trial_cannot_escape_wait(monkeypatch):
    from ma9_agent.engine.car_picker import canonical_car_key
    from ma9_agent.engine.car_picker.priority_selector import trial_context
    key = canonical_car_key(car("电驴").vehicle_id)
    rule = dict(preferred_titles=["电驴"], empty_fuel_behavior="wait_selected")
    port = SimpleNamespace(host=SimpleNamespace(root=ROOT), options={"car_priority_overrides": {"mp2_trial": rule}})
    memo = SimpleNamespace(port=port, lobby={"league": "小白"}, rejected_trial={key: True},
                           series=mp_flow.Event.TRIAL.value)
    monkeypatch.setattr(mp_flow, "retry_trial", lambda _: Selection(Choice.UNSURE, "trial_exhaustion_unverified"))
    result = mp_flow._pick_with_rules(Mock(), memo)
    assert result.choice == Choice.EMPTY and result.facts["phase"] == "event_no_available_car"
    assert result.facts["availability"]["counts"]["confirmed_zero_fuel"] == 1
    assert trial_context.get() is None


def test_first_survey_relocates_highest_and_remembers_zero(monkeypatch, store):
    a = car("KTM", 890, slot=1, tier="青铜")
    b = car("电驴", 810, slot=2, tier="青铜")
    pages = Mock(return_value=[({a: SimpleNamespace(vehicle_title=a.title)}, False),
                               ({b: SimpleNamespace(vehicle_title=b.title)}, True)])
    memo, opened = setup_classic(monkeypatch, [], pages)
    assert mp_flow._pick_with_rules(Mock(), memo).choice == Choice.READY
    assert opened.call_args.args[3:5] == (a, None)
    assert store.get_mp_league_has_90pct("bronze") is False


def test_classic_onnx_visible_owned(monkeypatch, store):
    """Recorded 20:9 card. The animated body contains several spurious vertical lines."""
    import os
    from pathlib import Path
    import cv2
    from ma9_agent.mp_car_policy import ClassicRankScan
    from ma9_agent.mp_car_selection import stock_ranks, max_rank_catalog
    from ma9_agent.viewport import capture_canvas
    from tools.replay_android_ocr import AndroidReplayOcr

    fixture = ROOT.parent / "v02-integration/debug/v024/M20mp_04.png"
    models = Path(os.environ.get("MA9_OCR_MODELS") or ROOT.parents[2] / "assets/resource/model/ocr")
    if not fixture.is_file() or not (models / "rec.onnx").is_file():
        pytest.skip("optional classic MP capture and Android OCR assets")
    frame, _ = capture_canvas(cv2.imread(str(fixture)))
    ocr = AndroidReplayOcr(models)
    nav = SimpleNamespace(frame=frame, rows=ocr(frame))
    scan = ClassicRankScan({"_stock_ranks": stock_ranks(ROOT)}, max_rank_catalog(ROOT), None, None)
    host = SimpleNamespace(root=ROOT, read_line=lambda f, r, **kw: ocr(f, r, only_rec=True, **kw))
    page = adapter._classic_cards(host, nav, League.ELITE, scan)
    assert any(c.score == 4709 and c.capacity == c.fuel == 4 for c in page)
    assert not any(raw.is_event_free_try for raw in page.values())
    for c in page:
        adapter.record_owned(c)
    assert vehicle_info("FORD TEAM FORDZILLA P1")["id"] in store.owned_vehicles


def test_visible_dry_priority_falls_back_without_redundant_search(monkeypatch, store):
    pages = Mock(side_effect=AssertionError("only target is already confirmed dry"))
    config = {"mp1": {"bronze": {"ordered_titles": ["KTM"]}}}
    memo, opened = setup_classic(monkeypatch, [car("KTM", fuel=0)], pages, config)
    assert mp_flow._pick_with_rules(Mock(), memo).reason == "automatic"
    assert store.get_mp_league_has_90pct("bronze") is None
    opened.assert_not_called()


def test_locked_targets_do_not_trigger_wait():
    locked = car("电驴", fuel=0, reason="locked_or_upgrade")
    rule = {"ordered_titles": ["电驴"], "empty_fuel_behavior": "wait_selected"}
    assert MpCarPolicy(rule, None).decide([locked, car("KTM")], summary()) is None
    assert match_priority_rank("chIRON pur sport", {"ordered_titles": ["PS龙"]}) == 0
    assert not is_blacklisted("LEGO Technic Bugatti Chiron Pur Sport", {"blacklisted_titles": ["PS龙"]})
