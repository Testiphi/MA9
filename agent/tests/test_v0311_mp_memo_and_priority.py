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
    with adapter.pick_session():
        page = adapter._classic_cards(host, nav, League.ELITE, scan)
    assert any(c.score == 4709 and c.capacity == c.fuel == 4 for c in page)
    assert not any(raw.is_event_free_try for raw in page.values())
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


@pytest.mark.parametrize("preferred", [False, True])
def test_arrival_picks_without_rewind_or_swipe(monkeypatch, store, preferred):
    config = {"mp1": {"bronze": {"ordered_titles": ["KTM", "电驴"]}}} if preferred else {}
    visible = [car("电驴", 950), car("KTM", 800)]
    pages = Mock(side_effect=AssertionError("no rewind"))
    memo, opened = setup_classic(monkeypatch, visible, pages, config)
    assert mp_flow._pick_with_rules(Mock(), memo).choice == Choice.READY
    nav = opened.call_args.args[1]
    assert opened.call_args.args[3] == visible[int(preferred)]
    assert nav.drag.call_count == nav.anchor.call_count == 0
    pages.assert_not_called()


def test_persisted_aim_and_garage_recalibration(tmp_path, monkeypatch, store):
    from ma9_agent.engine.car_picker import mp_fastnav
    from ma9_agent.engine.car_picker.column_memory import MpColumnMemory
    from ma9_agent import mp_classic_screen
    state = tmp_path / "state"
    state.mkdir()
    anchor = state / "account_memo.json"
    anchor.write_text(json.dumps(dict(garage_anchor=dict(total_cars=32))))
    start, target = car("电驴", slot=1), car("KTM", 975, slot=17)
    pool = "classic:青铜"
    with adapter.pick_session(tmp_path) as active:
        active.classic("青铜", {start: None})
        active.classic("青铜", {target: None})
    assert (state / "mp_column_memory.json").exists()
    rule = parse_rule({"ordered_titles": ["KTM"]})
    monkeypatch.setattr(mp_classic_screen, "selected_league", lambda frame: League.BRONZE)
    nav = Mock()
    def drag(reverse, wide, tier):
        assert not reverse
        return (940 if wide else 470), tier
    nav.drag.side_effect = drag
    def landing(*args):
        return {target: None} if nav.drag.call_count == 5 else {}
    monkeypatch.setattr(adapter, "_classic_cards", landing)
    with adapter.pick_session(tmp_path, rule=rule) as active:
        active.classic("青铜", {replace(start, slot=None): None})
        assert active.columns.distance(pool, parse_rule({}), set()) == 8
        result = list(mp_fastnav.probe_classic(active, None, nav, League.BRONZE, None))
        assert result == [{target: None}]
        assert [c.args[1] for c in nav.drag.call_args_list] == [True, True, True, False, False]
        assert nav.drag.call_count < 8
        assert active.columns.distance(pool, rule, {target.vehicle_id}) is None
    anchor.write_text(json.dumps(dict(garage_anchor=dict(total_cars=33))))
    assert not MpColumnMemory(tmp_path).pools


def test_trial_first_visible_rejects_overlap_and_blacklist(store):
    from ma9_agent.engine.car_picker import mp_fastnav
    from ma9_agent.engine.car_picker.picker import CarPicker
    rule = parse_rule(dict(preferred_titles=["KTM", "莲花"], blacklisted_titles=["电驴"]))
    dry, ready, blocked = car("KTM", 999, 0), car("莲花", 920), car("电驴", 999)
    picker = Mock(policy=TrialCarPolicy("小白", rule=rule), max_swipes=8, on_page=None,
                  dry=set(), fuel_skipped=set(), blocked_skipped=set(), tap_skipped=set())
    picker._exclude.side_effect = lambda v: CarPicker._exclude(picker, v)
    picker._visible.return_value = [replace(dry, fuel=1, playable=True, reason="ready"), ready, blocked]
    with adapter.pick_session(rule=rule) as active:
        mp_fastnav.trial_page(picker, [dry, replace(blocked, reason="locked_or_upgrade", playable=False)])
        assert dry.vehicle_id in active.session_skip_set
        assert blocked.vehicle_id in active.session_skip_set
        mp_fastnav.trial_fast(picker, None, Mock())
        assert picker._reconfirm_and_tap_card.call_args.args[1] == ready
        picker.scroller.seek_step.assert_not_called()


def test_owned_batch_single_atomic_merge_across_pages(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from ma9_agent.engine.car_picker import mp_fastnav
    from ma9_agent import mp_event_selection
    from test_mp_runtime import _make_list_frame

    writes = []
    class AtomicStore:
        @contextmanager
        def _transaction(self, now):
            data = {}
            yield data, now
            temp = tmp_path / "new.json"
            temp.write_text(json.dumps(data))
            writes.append(temp.replace(tmp_path / "owned.json"))

        def record_owned_vehicle(self, **row):
            with self._transaction(None) as (data, _):
                data[row["vehicle_id"]] = row

    monkeypatch.setattr(adapter, "memo_store", lambda: AtomicStore())
    monkeypatch.setattr(mp_card_screen, "is_owned_filter_enabled_visual", lambda _: True)
    monkeypatch.setattr(mp_event_selection, "card_warning", lambda _, x, y: x == 222)
    frame = _make_list_frame(League.BRONZE)
    def tile(name, x, **kw):
        return mp_card_screen.MPCardVisual(0, (x, 195, 450, 227), True, "HAS_OIL", 1000, False, False,
                                           3, 6, 2800, (x+110, 300), vehicle_title=name, **kw)
    a, b, c = tile("KTM", 100), tile("电驴", 550), tile("莲花", 550)
    with adapter.pick_session() as active:
        for page in ([a, b, tile("PS龙", 222)], [b, c, tile("五菱", 120), tile("Prag R1", 730)]):
            page = [replace(r, is_event_free_try=True) if r.vehicle_title == "五菱" else r for r in page]
            mp_fastnav.observe_legacy(frame, page, League.BRONZE, Mock(catalog=None), active.session_skip_set)
        assert not writes
    assert len(writes) == 1
    rows = json.loads(writes[0].read_text())
    assert set(rows) == {vehicle_info(k)["id"] for k in ("KTM", "电驴", "莲花")}
    assert all(r["rank"] == 2800 and r["stars"] == 3 for r in rows.values())


def test_stale_target_and_detail_rejection_force_new_read(monkeypatch, store):
    from ma9_agent import mp_car_selection as mp
    from ma9_agent.mp_classic_screen import MPDetailStatus
    from test_mp_runtime import _FakeContext, _FakeController, _make_detail_frame, _make_list_frame
    from test_v039_mp_low_garage_and_picker_fastpath import card, plate
    frame = _make_list_frame(League.BRONZE)
    ctrl = _FakeController()
    a, b = car("KTM").title, car("电驴").title
    old = card(a, 3960, x=330)
    dry = card(a, 3960, x=510)
    shifted = card(a, 3960, x=355)
    fresh = card(b, 3890, x=795)
    def scan(*args, **kwargs):
        if ctrl.actions:
            return dict(cards=[shifted, fresh], dividers=[])
        return dict(cards=[old if scan_count() == 1 else dry, card(b, 3890, x=850)], dividers=[])
    scan_count = Mock(side_effect=iter(range(1, 12)))
    monkeypatch.setattr(mp, "scan_mp_viewport", scan)
    monkeypatch.setattr(mp, "anchor_league_right_end", Mock(side_effect=AssertionError("unexpected rewind")))
    monkeypatch.setattr(mp, "_return_to_list", Mock(return_value=True))
    monkeypatch.setattr(mp, "poll_classic_detail", Mock(side_effect=[
        (_make_detail_frame(), plate(a, 3960), MPDetailStatus(True, "PLAY", False, None, 0, 6, True, False), False),
        (_make_detail_frame(), plate(b, 3890), MPDetailStatus(True, "PLAY", False, None, 2, 6, True, True), False)]))
    with adapter.pick_session() as active:
        result = mp.select_mp_car_smart(_FakeContext(ctrl), League.BRONZE, capture_fn=lambda _: frame.copy(),
                                        ocr_fn=lambda *_: [], sleep=lambda _: None, selection_strategy={})
        assert car("KTM").vehicle_id in active.session_skip_set
    assert result["status"] == "selected_ready"
    assert ctrl.actions == [("click", 510, 300), ("click", 795, 300)]


def test_detail_guards_and_transient_marker(monkeypatch):
    from ma9_agent.engine import classic_detail_reader as detail
    from ma9_agent.engine.car_picker import mp_fastnav
    from ma9_agent.mp_classic_screen import MPDetailStatus
    from test_mp_runtime import _make_detail_frame, _make_list_frame
    from test_v039_mp_low_garage_and_picker_fastpath import plate
    frame = _make_detail_frame()
    assert not detail.is_same_list_semantic(_make_list_frame(League.BRONZE), League.BRONZE, is_dimmed_fn=lambda _: True)
    rows = plate("Mitsubishi Lancer Evolution", 2300)
    seen = SimpleNamespace(facts={}, obs=SimpleNamespace(rows=rows, frame=frame))
    assert mp_fastnav.detail_conflict(car("KTM"), seen)
    assert not mp_fastnav.detail_conflict(car("KTM"), SimpleNamespace(facts={"vehicle_title": "KTM"}))
    lock = MPDetailStatus(True, "升星", True, "forbidden_button:升星", 2, 6, True, False)
    ready = MPDetailStatus(True, "PLAY", False, None, 2, 6, True, True)
    for sequence in ((lock, ready), (lock, lock), (ready,), (replace(ready, playable=False, fuel_cur=0),),
                     (replace(lock, blocked_reason="currency_guard:price_on_play_button"),)):
        reader = Mock(side_effect=sequence)
        monkeypatch.setattr(detail, "read_mp_detail_status", reader)
        result = detail.poll_classic_detail(None, frame, capture_fn=lambda _: frame.copy(), ocr_fn=lambda *_: rows,
                                            sleep=lambda _: None, require_verified_fuel=True, is_stopping=lambda _: False)
        assert reader.call_count == len(sequence)
        assert result[2] == sequence[-1]
    run = SimpleNamespace(inputs=1, memo=SimpleNamespace(lobby={"league": "青铜"}), streak=1)
    now = SimpleNamespace(risk=SimpleNamespace(level=mp_flow.Risk.CLEAR))
    assert isinstance(mp_flow.lobby_detail(run, now), mp_flow.Wait)
    run.streak = 2
    assert isinstance(mp_flow.lobby_detail(run, now), mp_flow.Press)



def test_direct_detail_respects_exclusion_and_first_choice():
    from ma9_agent.engine.car_picker import mp_fastnav
    from ma9_agent.engine.car_picker.types import PickerStatus
    from test_v039_mp_low_garage_and_picker_fastpath import ticket
    policy = SimpleNamespace(priority_cars=["KTM", "电驴"], excluded=[], slot_order=(), min_score=0, required_keys=None)
    picker = Mock(policy=policy, fuel_skipped=set())
    detail = ticket()
    def attempt(title, **facts):
        read = replace(detail.read, facts=dict(detail.facts, vehicle_title=title, **facts))
        return mp_fastnav.direct_detail(picker, replace(detail, read=read)).status
    assert attempt("电驴") == PickerStatus.UNSURE
    assert attempt("KTM X-Bow GTX") == PickerStatus.READY
    policy.excluded = [car("KTM").vehicle_id]
    assert attempt("KTM") == PickerStatus.UNSURE
    assert attempt("电驴", single_car_pool=True) == PickerStatus.READY


def test_legacy_wrong_detail_never_selected_or_charged(monkeypatch, store):
    from ma9_agent import mp_car_selection as mp
    from ma9_agent.mp_classic_screen import MPDetailStatus
    from test_mp_runtime import _FakeContext, _FakeController, _make_detail_frame, _make_list_frame
    from test_v039_mp_low_garage_and_picker_fastpath import card, plate
    frame = _make_list_frame(League.BRONZE)
    ctrl = _FakeController()
    expected = car("KTM").title
    def scan(*args, **kwargs):
        return dict(cards=[card(expected, 3950, x=320 if not ctrl.actions else 810)], dividers=[])
    monkeypatch.setattr(mp, "scan_mp_viewport", scan)
    back = Mock(return_value=True)
    monkeypatch.setattr(mp, "_return_to_list", back)
    ready = MPDetailStatus(True, "PLAY", False, None, 3, 6, True, True)
    monkeypatch.setattr(mp, "poll_classic_detail", Mock(side_effect=[
        (_make_detail_frame(), plate("Mitsubishi Lancer Evolution", 3950), ready, False),
        (_make_detail_frame(), plate(expected, 3950), ready, False)]))
    result = mp.select_mp_car_smart(_FakeContext(ctrl), League.BRONZE, capture_fn=lambda _: frame.copy(),
                                    ocr_fn=lambda *_: [], sleep=lambda _: None, selection_strategy={})
    assert result["status"] == "selected_ready" and not result["starts_race"]
    assert result["attempts"][0]["strength"]["reason"] == "detail_identity_mismatch"
    assert ctrl.actions == [("click", 320, 300), ("click", 810, 300)]
    back.assert_called_once()


def test_wide_step_restores_fine_alignment_and_short_return():
    from ma9_agent.engine.car_picker import mp_fastnav
    from ma9_agent.engine.car_picker.scroll_driver import GarageScrollDriver
    from test_mp_runtime import _make_list_frame
    frame = _make_list_frame(League.BRONZE)
    planner = lambda *_: ((900, 430), (440, 430), 410)
    driver = GarageScrollDriver(Mock(), Mock(), Mock(), swipe_planner=planner)
    def drag(direction, *, wide, before):
        start, end, duration = driver.swipe_planner(frame, direction, wide)
        return abs(start[0]-end[0]), duration
    driver.step = drag
    wide = driver.seek_step("next", wide=True, before=None)
    near = driver.seek_step("next", wide=False, before=None)
    assert wide[0] > near[0] and wide[1] < near[1]
    assert driver.swipe_planner is planner
    picker = Mock(scroller=driver, detail_pages={"detail"})
    picker.gateway.look.return_value = SimpleNamespace(page="garage", obs=SimpleNamespace(frame=frame))
    picker.clock.monotonic.return_value = 1.0
    mp_fastnav.wait_return(picker)
    assert sum(call.args[0] for call in picker.clock.sleep.call_args_list) == pytest.approx(.2)
