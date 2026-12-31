"""Solo mode integration, with no account, device or wall-clock dependencies."""
from dataclasses import replace
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np
import pytest

from engine_kit import Rig
from ma9_agent.engine import condition_rotation as conditions, daily_event_host as daily
from ma9_agent.engine import solo_memo_and_priority as solo
from ma9_agent.engine.car_picker import DailyEventCarPolicy, PolicyAction, PickerResult, PickerStatus, ScanSummary
from ma9_agent.engine.chart import Outcome
from ma9_agent.engine.cups_rotation import cup_goals, CupsRotation
from ma9_agent.engine.daily_event_flow import CupsEventJob, CupsRound, ConditionRound, at_condition_hub
from ma9_agent.engine.daily_event_pages import HuntEntry
from ma9_agent.engine.hunt_efficiency import HuntPlan
from ma9_agent.engine.hunt_picker import hunt_policy
from ma9_agent.engine.loot_fastpick import LootPicker, _LootPolicy
from ma9_agent.engine.loot_flow import LootJob
from ma9_agent.engine.loot_host import empty_pool_result
from ma9_agent.engine.daily_condition_parser import ConditionCard, ConditionCarPolicy
from test_car_picker_column_memory import _FakeGateway, _FakeReader, _FakeScroller, _cand
from test_v0310_dual_hunt_and_loot_sink import Hunts
from test_v0310_w3_fast_loot_ktm_and_arch import Replay, card

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def store(monkeypatch):
    memo = solo._LocalMemo()
    monkeypatch.setitem(sys.modules, "ma9_agent.engine.account_memo", NS(get_account_memo_store=lambda: memo))
    monkeypatch.setitem(sys.modules, "ma9_agent.engine.bridge_priority_options", NS(get_active_car_priority_overrides=dict))
    monkeypatch.delenv("MA9_CAR_PRIORITY_JSON", raising=False)
    monkeypatch.delenv("MA9_DATA_DIR", raising=False)
    return memo


def port(payload):
    return NS(host=NS(root=ROOT, journal=Mock()), options={"car_priority_overrides": payload}, preview=False)


def policy(mode, tier="", wait=False, names=("first", "second", "third")):
    base = DailyEventCarPolicy()
    if mode == "loot":
        base = _LootPolicy(allow_cross_grade=True)
    if mode == "condition":
        base = ConditionCarPolicy()
    if mode == "hunt":
        base = hunt_policy(HuntPlan(allow_any_fallback=True), ())
    row = {"ordered_titles": list(names), "empty_fuel_behavior": "wait_selected" if wait else "fallback_auto"}
    config = {mode: {tier: row} if mode == "cups" else row}
    return solo.ordered_policy(base, mode, port(config), tier)


def scan(cards, swept=True):
    return ScanSummary(0, True, swept, swept, 0, candidates_seen=tuple(cards))


@pytest.mark.parametrize("mode,tier", [(m, "") for m in ("credits", "condition", "loot", "hunt")]
                         + [("cups", g) for g in "DCBAS"])
def test_order_and_both_dry_modes(mode, tier):
    base, wait = policy(mode, tier), policy(mode, tier, True)
    for n in range(4):
        cards = [card("other", score=4600)] + [card(name, 0 if i < n else 4)
                                                for i, name in enumerate(("first", "second", "third"))]
        pool = list(reversed(cards))
        assert base.decide(pool, scan(pool))[1] == cards[(n+1) % 4]
        decision = wait.decide(pool, scan(pool))
        if n < 3:
            assert decision[1] == cards[n+1]
        else:
            assert decision == (PolicyAction.EMPTY, None, "no_car_with_fuel")
            picked = PickerResult(PickerStatus.EMPTY, decision[2], summary=scan(pool))
            assert empty_pool_result(picked, wait, NS(events={}), "x").facts["next_fuel_ready_at"] > 0


def test_wait_missing_or_locked_never_deadlocks(caplog):
    p = policy("loot", wait=True)
    visible = [card("other"), replace(card("first", 0), reason="locked_or_upgrade")]
    assert p.decide(visible, scan(visible, False))[0] == PolicyAction.SCROLL_NEXT
    assert p.decide(visible, scan(visible))[1] == visible[0]
    assert "回退自动选车" in caplog.text


def test_original_constraints_take_precedence():
    p = port({"cups": {"S": {"ordered_titles": ["first"]}}})
    base = DailyEventCarPolicy(priority_cars=("second",), allow_any_fallback=False)
    picker = solo.ordered_policy(base, "cups", p, "S")
    visible = [card("first"), card("second")]
    assert picker.decide(visible, scan(visible))[1] == visible[1]
    assert solo.ordered_policy(base, "cups", p, "D") is base


def test_names_ids_and_source_precedence(monkeypatch, tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "car_priority_overrides.json").write_text('{"loot":{"ordered_titles":["PS龙"]}}', "utf8")
    assert solo.solo_priority("loot", {}, data_dir=tmp_path).rank(card("Bugatti Chiron Pur Sport")) == 0
    monkeypatch.setenv("MA9_CAR_PRIORITY_JSON", '{"loot":{"ordered_titles":["Proqo R1"]}}')
    assert solo.solo_priority("loot", {}, data_dir=tmp_path).rank(card("Praga R1")) == 0
    bridge = sys.modules["ma9_agent.engine.bridge_priority_options"]
    bridge.get_active_car_priority_overrides = lambda: {"loot": {"ordered_ids": ["car_8c010e6779476e49"]}}
    assert solo.solo_priority("loot", {}).rank(card("KTM X-Bow GTX")) == 0
    assert solo.solo_priority("loot", {"car_priority_overrides": "{}"}) is None
    source = tmp_path / "data/sources"
    source.mkdir(parents=True)
    (source / "vehicle_cn_nicknames.json").write_text('{"car_123":{"aliases":["电驴"]}}', "utf8")
    options = {"car_priority_overrides": json.dumps({"loot": {"ordered_titles": ["电驴"]}})}
    assert solo.solo_priority("loot", options, root=tmp_path).rank(card("car_123")) == 0


@pytest.mark.parametrize("last,expected,steps", [("first", "first", ["next", "next"]),
                                                 ("other", "second", ["next", "next", "prev", "prev"])])
def test_real_loot_picker_across_pages(last, expected, steps):
    cards = [_cand(x, x, 400) for x in ("second", "third", last)]
    scroll = _FakeScroller([(np.full((720, 1280, 3), 40+i, np.uint8), [c]) for i, c in enumerate(cards)])
    gateway = _FakeGateway(scroll)

    def tap(*args):
        gateway.in_detail = True
        return True

    picker = LootPicker(gateway, Mock(), _FakeReader(scroll), scroll, policy("loot"), tap_fn=tap)
    result = picker.pick()
    assert result.status is PickerStatus.READY and result.candidate.title == expected
    assert scroll.steps == steps


def test_default_loot_zero_rewind():
    rig = Rig([])
    try:
        game = Replay(rig)
        game.loot.options = {**game.loot.options, "car_priority_overrides": {"loot": {"ordered_ids": [], "ordered_titles": []}}}
        game.loot._card_reader.read_visible.return_value = (card(),)
        assert game.job.run().result == "round"
        assert game.picked.summary.swipes == game.picked.summary.rewinds == 0
    finally:
        rig.close()


def test_prescribed_detail_does_not_search(monkeypatch):
    p = port({"condition": {"ordered_titles": ["other"], "empty_fuel_behavior": "wait_selected"}})
    p.choose = Mock(side_effect=AssertionError)
    memo = ConditionRound(p, hub_seen=True, event_identity=conditions.TRIAL)
    monkeypatch.setattr(conditions, "navigation_blocked", lambda _: False)
    monkeypatch.setattr(conditions.events, "lookup", lambda *args: None)
    now = NS(obs=NS(text="规定车辆"), facts=dict(playable=True, fuel=4, tank=6, score=3250, touchdrive=True),
             read=NS(controls={"票券发车": True}))
    assert conditions.direct_condition_car(NS(memo=memo, log=Mock()), now).state == "launch"
    p.choose.assert_not_called()


@pytest.mark.parametrize("first,status", [("pass", "pass_locked"), ("maxed", "reward_exhausted"),
                                          ("notice", "reward_exhausted")])
def test_hunt_return_then_next_gallery_never_enters(first, status, store, monkeypatch):
    game = Hunts(first)
    try:
        assert game.play().status == "completed"
        assert store.events["hunt", "ferrarij50"][1] == status
        if first == "pass":
            assert store.active is False
        p = daily.DailyEventHost(Mock(root=ROOT, data_root=ROOT), Mock(bundle={}),
                                 mode_key="daily.hunt", event_arg="hunt")
        entry = HuntEntry("进入", (230, 650), title="Ferrari J50", ranked=False)
        monkeypatch.setattr(daily, "match_gallery_daily_entry", lambda *a, **kw: entry)
        assert p._match_gallery_entry(NS(frame=None)) is None
        p.host.tap.assert_not_called()
        assert "[记忆跳过]" in p.host.journal.call_args.kwargs["message"]
        assert not solo.should_skip_solo_event("hunt", "nissanzgt4")
    finally:
        game.rig.close()


def test_cup_finished_queue_without_observations(store):
    p = port({})
    p.cups_rotation = CupsRotation(target_grades=("D",))
    memo = CupsRound(p)
    run = NS(memo=memo, purse=Mock())
    goal = NS(car="one", pending=False, done=1, total=1)
    cup_goals(run, NS(facts={"goals": [goal]}), "D")
    assert not store.events
    goals = [goal, NS(car="two", pending=False, done=1, total=1), NS(car="three", pending=False, done=1, total=1)]
    cup_goals(run, NS(facts={"goals": goals}), "D")
    assert store.events["cups", "cup_d"][1] == "reward_exhausted"
    with patch("ma9_agent.engine.daily_event_flow.Engine"):
        job = CupsEventJob(Mock(), Mock(), p, target_grade="cups", journal=p.host.journal)
    job.engine = Mock(ledger=NS(in_flight=False), journal=p.host.journal)
    assert job.run().facts["reason"] == "solo_memo_skip"
    job.engine.run.assert_not_called()
    assert not p.cups_rotation.accepts("D")
    assert "08:00" in p.host.journal.call_args.kwargs["message"]


def test_condition_complete_full_board_and_skip(monkeypatch):
    p = port({})
    rotation = p.condition_rotation = conditions.ConditionRotation(set(), set())
    cards = (ConditionCard("目标", 1, 1, "general"),)
    memo = ConditionRound(p, surveyed=cards, event_identity=conditions.TRIAL)
    now = NS(facts=dict(title=conditions.TRIAL, event_kind="condition", cards=cards))
    assert at_condition_hub(NS(memo=memo, purse=Mock()), now).result == "goal"
    monkeypatch.setattr(conditions, "_gallery_title", lambda _: conditions.TRIAL)
    monkeypatch.setattr(conditions, "match_gallery_daily_entry", Mock(side_effect=AssertionError))
    assert rotation._enter(object(), p) is None
    assert "[记忆跳过]" in p.host.journal.call_args.kwargs["message"]


def test_only_full_unambiguous_lock_proof_then_skip_loot(store):
    p = port({})
    dry = replace(card("one", 0), reason="no_fuel")
    locked = replace(dry, reason="locked_or_upgrade", capacity=None)
    for c, swept, unsure, proof in [(dry, True, 0, True), (locked, False, 0, True),
                                    (locked, True, 1, True), (locked, True, 0, False)]:
        summary = replace(scan([c], swept), uncertain_count=unsure)
        picked = PickerResult(PickerStatus.EMPTY, "no_car_with_fuel", summary=summary)
        solo.observe_pick(p, "loot", "daily.loot", picked, NS(unowned_only=proof))
        assert not store.events
    picked = replace(picked, summary=scan([locked]))
    solo.observe_pick(p, "loot", "daily.loot", picked, NS(unowned_only=True))
    assert store.events["loot", "daily.loot"][1] == "garage_ineligible"
    with patch("ma9_agent.engine.loot_flow.Engine"):
        job = LootJob(Mock(), Mock(), p, journal=p.host.journal)
    job.engine = Mock(ledger=NS(in_flight=False), journal=p.host.journal)
    assert job.run().facts["reason"] == "solo_memo_skip"
    job.engine.run.assert_not_called()


@pytest.mark.parametrize("label,proof", [("未解锁", True), ("未拥有", True), ("升级", False), ("补充燃油", False)])
def test_card_evidence_distinguishes_locked_from_upgrade_or_fuel(label, proof):
    from ma9_agent.screen_evidence import Evidence
    from test_loot_fast_path import word

    frame = np.zeros((720, 1280, 3), np.uint8)
    evidence = Evidence.for_frame([word(label, 260, 250, 100)], frame)
    locked = replace(card("first", 0), box=(200, 200, 454, 227), reason="locked_or_upgrade", capacity=None)
    assert solo._unowned(locked, evidence) is proof


def test_condition_wait_does_not_reopen_for_non_selected_cars():
    p = port({})
    rotation = conditions.ConditionRotation(set(), set())
    memo = ConditionRound(p, event_identity=conditions.TRIAL, board_visible=True)
    memo.plan = NS(priority_cars=("first", "other"), general_pending=False)
    out = Outcome("finished", "empty", "choose", facts={"reason": "no_car_with_fuel", "waiting_selected": True})
    rotation.record(memo, out)
    assert not rotation.accepts(conditions.TRIAL)
    assert not rotation.depleted and conditions.TRIAL in rotation.exhausted


def test_incomplete_pass_exit_and_wrong_heading_do_not_poison_next_card(store):
    p = port({})
    p.hunt_rotation = NS(active_key="ferrarij50")
    p.hunt_session = NS(stopped="", ranked=False, title="")
    memo = NS(port=p, preview=False, car_title="Ferrari J50")
    result = Outcome("finished", "closed", "hub", facts={"reason": "pass_required"})
    solo.remember_hunt(memo, result)
    memo.car_title = "Nissan Z GT4"
    solo.remember_hunt(memo, replace(result, state="pass_exit"))
    assert not store.events and store.active is None


def test_owned_and_confirmed_free_triple(store):
    p = port({})
    c = replace(card(), stars=5, capacity=7)
    solo.observe_pick(p, "hunt", "abc", PickerResult(PickerStatus.READY, candidate=c), None)
    assert store.owned[c.vehicle_id]["rank"] == c.score and store.active
    store.active = None
    memo = NS(preview=False, result={"free_triple": True})
    solo.observe_finish(p, memo, Outcome("failed", "uncredited", "settle"))
    assert store.active is None
    solo.observe_finish(p, memo, Outcome("finished", "round", "settle"))
    assert store.active
