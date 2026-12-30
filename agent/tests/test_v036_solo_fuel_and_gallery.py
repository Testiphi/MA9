"""Spec-Solo v0.3.6 Android fuel receipts, gallery bearings and guarded probe transitions."""
from dataclasses import replace
import os
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from ma9_agent import daily_event_screen as screen
from ma9_agent.android_host import AndroidTaskResult
from ma9_agent.daily_start_label import verified_start_rows
from ma9_agent.engine import daily_event_flow as daily, gallery_navigation as gallery
from ma9_agent.engine.bridge import BridgeSummary
from ma9_agent.engine.car_picker import CarCandidate, DailyEventCarPolicy, EventColumnMemory, PickerResult, PickerStatus, ScanSummary
from ma9_agent.engine.daily_event_host import DailyEventHost, run_android_daily_event_task
from ma9_agent.engine.daily_event_pages import HuntEntry
from ma9_agent.engine.cups_rotation import CupsRotation, pending_cup_cars
from ma9_agent.engine.chart import Finish, Go, Outcome
from ma9_agent.engine.condition_rotation import ConditionRotation, event_title
from ma9_agent.engine.daily_condition_parser import CarTimedStopLoss, ConditionCard, plan_condition_round
from ma9_agent.engine.evidence import Control, Observation, PageRead, Sighting
from ma9_agent.engine.hunt_efficiency import HuntEfficiency
from ma9_agent.engine.hunt_objectives import HuntObjective, _caption, gallery_blueprint_maxed
from ma9_agent.engine.hunt_refresh import _target
from ma9_agent.engine.hunt_session import HuntSession
from ma9_agent.engine.loot_flow import LootRound, at_daily_gallery, seek_gallery
from ma9_agent.engine.loot_cycle_bridge import condition_pool_result, format_android_loot_result
from ma9_agent.engine.loot_flow import LOOT_STATES
from ma9_agent.engine.loot_host import empty_pool_result
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.page_rois import PAGE_ROI_TABLE, DefaultRoiProvider, read_roi_batch
from ma9_agent.viewport import capture_canvas, layout_of_frame
from tools.replay_android_ocr import AndroidReplayOcr
from test_daily_credits import word
from test_v026_w4d_gallery_1584 import gallery as view

EMPTY = "selection_failed:no_playable_car_found"


def run_task(event, played=0, reason=None, term="empty", limit=5, ready=None, **facts):
    if reason:
        facts["reason"] = reason
    summary = BridgeSummary(bool(played), "completed" if played else EMPTY, term, played, 0, played,
                            NS(status="finished", reason=""), facts=facts, session="solo")
    summary.next_fuel_ready_at = ready
    session = NS(storage=NS(bundle_root=None), context=NS(), _emit_log=Mock())
    with patch("time.time", return_value=1000):
        if event == "loot":
            return format_android_loot_result(session, "战利品", live=True, rounds=limit, started=0,
                                              summary=summary, result_cls=AndroidTaskResult)
        options = dict(event=event, mode="race", rounds=limit)
        return run_android_daily_event_task(session, "daily_events", options, 0, "stop",
                                            Mock(return_value=summary), AndroidTaskResult)


@pytest.mark.parametrize("event", ["hunt", "condition", "D", "loot"])
@pytest.mark.parametrize("played", [0, 2])
def test_clean_exhaustion_and_preserved_progress(event, played):
    result = run_task(event, played)
    assert result.ok and result.status == ("completed" if played else "skipped")
    report = result.report
    assert report["completed_runs"] == report["rounds_settled"] == played
    assert report["fuel_exhausted"] is True and report["next_fuel_ready_at"] == 1300
    assert report["engine"] == "state_machine" and not report["race_in_flight"]
    if event == "loot":
        assert report["sessions"] == [report["session"]] and report["rounds_requested"] == 5
    report = run_task(event, played, "no_car_with_fuel", ready=1210.8, limit=-1).report
    assert type(report["next_fuel_ready_at"]) is int and report["next_fuel_ready_at"] == 1210


@pytest.mark.parametrize("event,reason,term,played", [
    ("cups_all", "all_open_cups_finished", "empty", 2), ("cups", "no_open_cups", "closed", 0),
    ("hunt", "hunt_stop_loss", "empty", 1), ("condition", "insufficient_tickets", "empty", 0),
    ("D", "refill_unavailable", "empty", 2), ("S", "cup_goals_completed", "goal", 1),
    ("loot", None, "round_limit", 5), ("loot", None, "empty", 5),
    ("condition", "score_below_threshold", "empty", 1), ("hunt", "no_eligible_car", "empty", 0),
])
def test_no_deferral_after_nonfuel_stop_or_limit(event, reason, term, played):
    result = run_task(event, played, reason, term, ready=1500)
    assert result.ok and result.status == ("completed" if played else "skipped")
    assert result.report["completed_runs"] == played
    assert result.report["fuel_exhausted"] is False and result.report.get("next_fuel_ready_at") is None


def test_only_eligible_empty_bookmarks_determine_first_ready_time():
    car = CarCandidate("a", "Alpha", 3000, 3200, 0, 3, 4, 4, (10, 10), (0, 0, 10, 10),
                       False, False, "no_fuel", tier="A")
    candidates = (car, replace(car, vehicle_id="b", title="Bravo", tier="B"),
                  replace(car, vehicle_id="d", title="Delta", tier="D", score=999))
    summary = ScanSummary(1, False, True, True, 0, candidates_seen=candidates)
    picked = PickerResult(PickerStatus.EMPTY, "no_car_with_fuel", summary=summary)
    memory = EventColumnMemory()
    with patch("time.time", return_value=900):
        memory.remember("test", candidates[1], 1)
    with patch("time.time", return_value=1000):
        result = empty_pool_result(picked, DailyEventCarPolicy(min_score=2000), memory, "test")
        assert result.facts["next_fuel_ready_at"] == 2700
        assert empty_pool_result(picked, DailyEventCarPolicy(min_score=4000), memory, "test").reason == "no_eligible_car"
    assert run_task("B", reason="no_car_with_fuel").report["next_fuel_ready_at"] == 2800


def test_condition_rotation_retains_only_confirmed_depletions():
    cooling = {}
    end = Outcome("finished", "empty", "gallery", facts={"exhausted_events": 2})
    for identity, reason, when in (("a", "score_below_threshold", None), ("b", "no_car_with_fuel", 6000),
                                   ("c", "no_car_with_fuel", 3000)):
        facts = dict(reason=reason, next_fuel_ready_at=when)
        condition_pool_result(replace(end, facts=facts), identity, cooling)
    assert condition_pool_result(end, None, cooling).facts["next_fuel_ready_at"] == 3000
    condition_pool_result(replace(end, result="goal"), "c", cooling)
    assert condition_pool_result(end, None, cooling).facts["next_fuel_ready_at"] == 6000
    assert condition_pool_result(end, None, {}).facts["reason"] == "no_eligible_car"


def landing(*labels, seq=1):
    seen = view(1280, 720)
    rows = tuple(word(text, x, 570) for text, x in labels)
    return replace(seen, obs=replace(seen.obs, rows=rows, seq=seq))


@pytest.mark.parametrize("label,target,direction", [
    ("促销海报", "loot", 1), ("金币争夺战", "loot", -1), ("寻车竞赛", "condition", -1),
    ("热带天堂", "loot", -1), ("S级杯", "condition", -1), ("车辆战利品", "D", 1),
    ("条件赛", "hunt", 1), ("车辆战利品", "credits", 1),
])
def test_first_bearing_from_landing(label, target, direction):
    sweep = gallery.GallerySweep(direction=-direction, targets=(target,), cup_search=target == "D")
    sweep.observe(NS(context=NS()), landing((label, 190)))
    assert sweep.direction == direction and sweep.directed


def test_shared_order_beats_default_cup_bearing_and_chooses_nearest():
    context = NS()
    first = gallery.GallerySweep()
    first.observe(NS(context=context), landing(("D级杯", 100), ("车辆战利品", 1000)))
    first.observe(NS(context=context), landing(("车辆战利品", 200), ("条件赛", 900), seq=2))
    first.observe(NS(context=context), landing(("条件赛", 200), ("S级杯", 1240), seq=3))
    for targets, direction in [(("D",), -1), (("S",), 1), (("S", "D"), -1)]:
        sweep = gallery.GallerySweep(direction=-direction, targets=targets, cup_search=True)
        sweep.observe(NS(context=context), landing(("车辆战利品", 540)))
        assert sweep.directed and sweep.direction == direction


def test_stationary_cards_reverse_despite_animation_outside_faces():
    seen = landing(("寻车", 240))
    frame = seen.obs.frame
    for x in (240, 520):
        frame[550:600, x:x+40] = (10, 200, 150)
    after = frame.copy()
    after[532:544] = 245
    host = Mock()
    sweep = gallery.GallerySweep()
    with patch("ma9_agent.daily_event_screen.timed_centers", return_value=[240, 520]), patch.object(
            gallery, "swipe_canvas", return_value=True), patch.object(gallery, "settled_frame", return_value=after), patch.object(
            gallery, "horizontal_shift", return_value=None):
        assert sweep.scroll(host, seen, 480)
        assert (sweep.direction, sweep.edges) == (1, 1)
        sweep.observe(host, landing(("寻车", 240), seq=2))
        assert sweep.direction == 1
        assert not gallery._same_cards(frame, np.roll(after, 80, axis=1))


@pytest.mark.parametrize("states,hub,garage", [
    (daily.CONDITION_EVENT_CHART.states, "condition_event_hub", "daily_event_garage"),
    (daily.CUPS_EVENT_CHART.states, "daily_cups_hub", "daily_event_garage"),
    (daily.HUNT_EVENT_CHART.states, "daily_hunt_hub", "daily_event_garage"),
    (LOOT_STATES, "loot_hub", "loot_garage"),
])
def test_post_input_roi_priorities(states, hub, garage):
    assert "daily_gallery" in states["approach"].probe_pages
    assert states["approach"].next_probes["daily_gallery"][0] == hub
    assert states["hub"].probe_pages[0] == hub and states["hub"].next_probes[hub][0] == garage
    assert "solo_result" in states["settle"].probe_pages
    assert "receipt" in states["settle"].next_probes["rewards"]
    assert states["settle"].next_probes["receipt"][0] == hub
    assert hub in states["reconcile"].probe_pages


PACK = HuntObjective(reward="pack", tone="green", met=True)
ROMA = HuntObjective(reward="blueprint", car="Ferrari Roma", done=0, total=8)


def test_hunt_slot_identity_ignores_caption_and_time():
    cars = ({"title": "Ferrari Roma"},)
    for caption in ("使用Ferrari Roma腾空超越对手", "使用Ferrari Roma打破01:35秒", "使用Ferrari Roma横向弹跳"):
        slot = _caption(caption, cars)
        assert slot.required_car == ROMA.car and slot.target_ms is None
        assert _target(replace(slot, done=0, total=8, reward="blueprint")) == _target(ROMA)
    for caption in ("三重腾空", "00:31.750", "34秒", ""):
        slot = replace(_caption(caption, cars), reward="pack")
        assert slot.repeat and _target(slot) == _target(PACK)
        assert not HuntEfficiency().plan((slot,), complete=True).stop


def test_hunt_finite_only_key_and_all_done_need_no_ticket():
    done = replace(ROMA, done=8)
    locked = replace(ROMA, locked=True)
    key = HuntObjective(reward="key", tone="complete")
    for cards, finite in [((ROMA, PACK, key), False), ((locked, done), False), ((PACK, done), True)]:
        session = HuntSession(False)
        session.efficiency.finite_only = finite
        with patch("ma9_agent.engine.hunt_session.read_hunt_board", return_value=(cards, True)):
            decision = session.prepare(NS(host=Mock()))
        assert decision == Finish("goal", {"reason": "hunt_car_maxed"})
    assert not HuntEfficiency().plan((done, PACK), complete=True).stop
    assert not HuntEfficiency().plan((replace(key, locked=True), PACK), complete=True).stop


def test_hunt_specific_skip_and_repeat_streak_uses_only_real_drops_and_deltas():
    eff = HuntEfficiency()
    board = (ROMA, replace(ROMA, car="Vencer Sarthe"), PACK)
    plan = eff.record(board, board, car=ROMA.car, complete=True)
    assert not plan.accepts(ROMA.car, 3500) and plan.priority_cars == ("Vencer Sarthe",)
    after = (ROMA, replace(board[1], done=1), PACK)
    assert not eff.record(board, after, car=board[1].car, complete=True).stop
    assert eff.zero_reward_streak == 0
    assert not eff.record(after, after, car=board[1].car, complete=True, reward_drop_seen=True).stop
    assert eff.zero_reward_streak == 0 and eff.missed == {"ferrariroma"}


def test_repeat_green_badge_alone_is_not_a_drop_and_receipt_resets_streak():
    state = HuntSession(False, title="Miura", cards=(PACK,))
    state.plan = state.efficiency.plan(state.cards, complete=True)
    port = NS(host=Mock(), ticket_refiller=object())
    for dropped in (False, True, False, False):
        assert not state.end_if_done()
        state.settled(port, dict(reward_drop_seen=dropped), NS(ok=True))
    stop = state.end_if_done()
    assert stop.result == "goal" and stop.facts["reason"] == "no_more_obtainable_rewards"
    assert not run_task("hunt", 4, stop.facts["reason"], term=stop.result).report["fuel_exhausted"]
    assert port.ticket_refiller is None


def trade_scene(page, label="图纸"):
    frame = np.full((720, 1280, 3), 24, np.uint8)
    frame[490:515, 580:700] = (95, 15, 230)
    frame[519:538, 595:620] = (95, 15, 230)
    frame[519:538, 625:675] = (15, 195, 240)
    frame[628:680, 1050:1220] = 255
    rows = (word("恭喜", 610, 48), word("你获得了这些奖励", 640, 90), word(label, 724, 224),
            word("交易价格：", 640, 504), word("F20", 640, 528), word("继续", 1130, 650))
    return Sighting(Observation(8, 2., frame, rows), page,
                    PageRead((page,), {}, {"继续": Control("继续", (1130, 650))}))


@pytest.mark.parametrize("page", ["receipt", "reveal"])
@pytest.mark.parametrize("ranked", [False, True])
def test_real_trade_pair_stops_hunt_without_another_ticket(page, ranked):
    state = HuntSession(ranked)
    port = NS(hunt_session=state, ticket_refiller=object())
    run = NS(memo=daily.HuntRound(port), race=NS(certain=True))
    scene = trade_scene(page)
    transition = daily.HUNT_EVENT_CHART.states["reconcile"].on[page]
    assert transition(run, scene) == Go("settle")
    daily.HUNT_EVENT_CHART.states["settle"].on[page](run, scene)
    assert run.memo.result == {"reward_drop_seen": True, "hunt_blueprint_maxed": True}
    assert port.ticket_refiller is None
    state.settled(port, run.memo.result, NS(ok=True))
    stop = state.end_if_done()
    assert stop.result == "goal" and stop.facts["reason"] == "hunt_car_maxed"
    assert not run_task("hunt", 1, stop.facts["reason"], term=stop.result).report["fuel_exhausted"]


def test_unrelated_conversion_and_unconfirmed_start_are_not_maxed():
    port = NS(hunt_session=HuntSession(False), ticket_refiller=object())
    run = NS(memo=daily.HuntRound(port), race=NS(certain=False))
    daily.reward_page(run, trade_scene("receipt"))
    assert not run.memo.result
    run.race.certain = True
    daily.reward_page(run, trade_scene("receipt", "进口零件"))
    assert run.memo.result == {"reward_drop_seen": True} and port.ticket_refiller


def test_condition_two_empty_rounds_rotate_before_refill_and_end_non_fuel():
    title = "独家赛事:REZVANIBEASTX4/4天"
    cards = (ConditionCard("a", 0, 2, "general"), ConditionCard("b", 0, 2, "general"))
    rot = ConditionRotation(set(), set())
    port = NS(condition_rotation=rot, ticket_refiller=object(), _inspected_tiles=[], _sweep=gallery.GallerySweep())
    memo = daily.ConditionRound(port)
    run = NS(memo=memo, purse=Mock())
    now = NS(facts=dict(cards=cards, title=title, tickets=0, event_kind="condition"))
    loss = memo.stop_loss
    for dropped in (False, True, False, False):
        loss.observe_race(None, before_cards=cards, after_cards=cards, reward_drop_seen=dropped)
    stop = daily.at_condition_hub(run, now)
    assert stop == Finish("goal", {"reason": "no_more_obtainable_rewards"})
    assert rot.advance(memo, Outcome("finished", stop.result, "hub", facts=stop.facts), Mock())
    assert not rot.accepts(event_title("独家赛事:REZVANIBEASTX")) and rot.accepts("独家赛事:CADILLACCIEN")
    port._sweep.complete = True
    assert rot.exhausted_search(port).facts["reason"] == stop.facts["reason"]
    assert not run_task("condition", 2, stop.facts["reason"], term="goal").report["fuel_exhausted"]


def test_condition_specific_progress_and_drop_break_miss_sequence():
    loss = CarTimedStopLoss()
    car = ROMA.car
    cards = (ConditionCard("a", 0, 2, "car", car=car),)
    for delta, drop in ((0, False), (1, False), (0, False), (0, True), (0, False)):
        loss.observe_race(car, before_cards=cards, after_cards=(replace(cards[0], done=delta),), reward_drop_seen=drop)
        assert not loss.is_blocked(car)
    loss.observe_race(car, before_cards=cards, after_cards=cards)
    assert loss.is_blocked(car) and plan_condition_round(cards, stop_loss=loss).all_done


def test_gallery_tick_requires_featured_blueprint_and_green_check():
    frame = np.zeros((720, 1280, 3), np.uint8)
    rows = (word("精选奖励", 1170, 220), word("图纸", 1200, 270))
    obs = Observation(1, 0., frame, rows)
    cv2.circle(frame, (1240, 367), 22, (45, 230, 160), 2)
    assert not gallery_blueprint_maxed(obs)
    cv2.polylines(frame, [np.array([[1228, 367], [1237, 375], [1254, 356]])], False, (45, 230, 160), 4)
    assert gallery_blueprint_maxed(obs)
    assert not gallery_blueprint_maxed(replace(obs, rows=rows[:1]))
    ctrl = HuntEntry("进入", (215, 665), title="Miura", ranked=False)
    state = HuntSession(False)
    host = Mock()
    host.gateway.look.return_value = replace(landing(("寻车赛事", 190)), obs=obs)
    port = NS(host=host, hunt_session=state, _match_gallery_entry=Mock(return_value=ctrl))
    with patch("ma9_agent.engine.daily_event_host.button_risk", return_value=False):
        assert DailyEventHost._tap_confirmed_gallery_entry(port, ctrl)
    assert state.stopped == "hunt_car_maxed"
    host.tap.assert_not_called()


def exercise_stuck_gallery(seen):
    sweep = gallery.GallerySweep(edges=1)
    host = Mock(context=NS())
    port = NS(_sweep=sweep, searching_art=False, seek_gallery=lambda: sweep.scroll(host, seen, 480))
    run = NS(memo=LootRound(port), inputs=0, streak=3, purse=Mock())
    controls = {f"预览赛事卡{i}": Control("预览赛事卡", (x, 574)) for i, x in [(2, 414), (3, 600), (4, 785)]}
    now = replace(seen, read=replace(seen.read, controls=controls))
    for index in (2, 3):
        press = at_daily_gallery(run, now)
        assert press.control == f"预览赛事卡{index}"
        press.on_dispatch({}, True)
        # Even if a selection highlight makes the thumbnail unrecognizable, the slot is spent.
        run.memo.inspected.clear()
    assert at_daily_gallery(run, now) == Go("gallery_seek")
    frame = np.roll(seen.obs.frame, 190, axis=1)
    with patch.object(gallery, "swipe_canvas", return_value=True) as swipe, patch.object(
            gallery, "settled_frame", return_value=frame), patch.object(gallery, "correction", return_value=None):
        assert seek_gallery(run) == Go("approach")
        swipe.assert_called_once()
    assert not sweep.preview_slots


def test_unchanged_preview_never_repeats_and_two_misses_force_swipe():
    seen = landing(("独家赛事:REZVANIBEASTX", 230), ("D级杯", 600))
    seen.obs.frame[545:610, 440:510] = 180
    exercise_stuck_gallery(seen)


def test_direct_hunt_preview_no_change_blacklists_slot():
    seen = landing(("D级杯", 260))
    sweep = gallery.GallerySweep()
    port = NS(host=Mock(), _inspected_tiles=[], last_error_facts={})
    tile = np.zeros((30, 40, 3), np.uint8)
    with patch("ma9_agent.engine.menu_evidence.button_risk", return_value=False):
        assert sweep.preview(port, seen, (320, False, tile))
        assert sweep.confirm_preview(seen)
        assert not sweep.preview(port, seen, (323, False, tile))
        assert sweep.preview(port, seen, (545, False, tile))
        assert not sweep.preview(port, seen, (735, False, tile))
        assert port.host.tap.call_count == 2


def test_cup_skips_red_and_failed_cars_before_asking_for_tickets():
    frame = np.full((720, 1280, 3), 25, np.uint8)
    frame[456:510, 175:270] = (75, 5, 245)
    goals = [NS(car="locked", pending=True), NS(car="miss", pending=True), NS(car="done", pending=False)]
    pending = pending_cup_cars(Observation(1, 0., frame, ()), goals)
    assert pending == ("miss",)
    memo = daily.CupsRound(NS(), target_grade="D", skipped_cars={"miss"})
    facts = dict(grade="D", tickets=0, goals=goals, pending_cars=pending)
    decision = daily.at_cups_hub(NS(memo=memo, purse=Mock()), NS(facts=facts, read=None))
    assert decision == Finish("goal", {"reason": "cup_goals_completed", "grade": "D"})


def test_deferred_condition_delta_after_gallery_is_consumed_once():
    loss = CarTimedStopLoss()
    cards = (ConditionCard("a", 0, 2, "general"),)
    loss.observe_race(None, before_cards=cards, after_cards=())
    assert loss.zero_reward_streak == 0
    loss.check_return(cards)
    loss.check_return(cards)
    assert loss.zero_reward_streak == 1


@pytest.fixture(scope="module")
def m124_replay():
    root = Path(__file__).resolve().parents[2]
    debug = root.parents[1] if root.parent.name == "worktrees" else root / "debug"
    samples = debug / "codex_pipeline/runs/v036_wave1"
    ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", root / "assets/resource/model/ocr")))
    catalog = DEFAULT_REGISTRY.catalog_for(
        ("daily.cups",), root=root, read_part=ocr,
        read_line=lambda f, r, *, model="": ocr(f, r, only_rec=True, model=model))
    provider = DefaultRoiProvider(PAGE_ROI_TABLE)

    def replay(name, page):
        raw = cv2.imdecode(np.fromfile(samples / f"m124_{name}.png", np.uint8), cv2.IMREAD_COLOR)
        frame, _ = capture_canvas(raw)
        roi = read_roi_batch(ocr, frame, provider.rois_for(page, frame))
        return (Observation(1, 0., frame, tuple(roi)), Observation(2, .2, frame, tuple(ocr(frame))))

    return catalog, replay


def test_m124_cup_split_baseline_opens_garage_and_missing_goals_request_full_ocr(m124_replay):
    catalog, replay = m124_replay
    roi, full = replay("hubstall", "daily_cups_hub")
    for obs in (roi, full):
        seen = catalog.read(obs)
        assert seen.page == "daily_cups_hub" and not seen.read.prefer_full_ocr
        assert [(g.car.upper(), g.done, g.total) for g in seen.facts["goals"]] == [
            ("PORSCHE PANAMERA TURBO S", 0, 1),
            ("NISSAN 370Z NISMO NEON EDITION", 0, 2),
            ("BOLWELL MK X NAGARI 500", 1, 2),
        ]
        memo = daily.CupsRound(NS(), target_grade="cups")
        run = NS(memo=memo, inputs=0, purse=Mock())
        assert daily.at_cups_hub(run, seen).control == "选车"
    incomplete = tuple(row for row in roi.rows if "NAGARI" not in screen.compact(row["text"]))
    missing = catalog.read(replace(roi, rows=incomplete))
    assert missing.page == "daily_cups_hub" and not missing.facts["goals"]
    assert missing.read.prefer_full_ocr


def test_m124_verified_one_ticket_detail_supports_both_read_modes(m124_replay):
    catalog, replay = m124_replay
    directory = screen.image_folder(Path(__file__).resolve().parents[2]) / "daily_events"
    for obs in replay("priceguard", "detail"):
        assert screen.ticket_cost(obs.frame, directory, True) == 1
        seen = catalog.read(obs)
        assert seen.page == "detail" and seen.facts["price"] == 1 and seen.facts["blocked"] is None
        assert "票券发车" in seen.read.controls


@pytest.mark.parametrize("label", ["开始今！", "开始!", "开始令!", "开始又！", "开始A!"])
def test_start_exclamation_is_one_verified_digit_only(label):
    layout = layout_of_frame(np.zeros((720, 1280, 3), np.uint8))
    rows = [word(label, 1100, 648)]
    assert verified_start_rows(layout, rows, 1) == [dict(rows[0], text="开始")]
    for cost in (0, 2, None, True):
        assert verified_start_rows(layout, rows, cost) is None
    for extra in ("1", "11", "蓝币", "¥6", "购买", "补油"):
        assert verified_start_rows(layout, rows + [word(extra, 1160, 648)], 1) is None
    for cost in (0, 1, 2):
        for bad in ("开始今11", "开始10", "开始!1", "开始1!", "开始!!"):
            assert verified_start_rows(layout, [word(bad, 1100, 648)], cost) is None


def test_cups_all_carries_earliest_recovery_across_completed_and_closed_cups():
    rotation = CupsRotation()
    with patch("time.time", return_value=1000):
        for grade, ready in (("C", None), ("A", 1550), ("S", 8200)):
            facts = dict(reason="no_car_with_fuel", next_fuel_ready_at=ready)
            rotation.record(NS(grade=grade), Outcome("finished", "empty", "choose", facts=facts))
            if grade == "C":
                partial = rotation.exhausted_search(confirmed=True)
                assert partial.facts["exhausted_cup_grades"] == ["C"]
                report = run_task("cups_all", term=partial.result, **partial.facts).report
                assert report["fuel_exhausted"] is True and report["next_fuel_ready_at"] == 1900
    rotation.record(NS(grade="D"), Outcome("finished", "goal", "hub"))
    end = Outcome("finished", "closed", "hub", facts={"grade": "B", "reason": "pass_required"})
    rotation.record(NS(grade="B"), end)
    final = rotation.finalize(end)
    assert final.facts["reason"] == "all_open_cups_finished"
    assert final.facts["next_fuel_ready_at"] == 1550
    report = run_task("cups_all", played=2, term=final.result, **final.facts).report
    assert report["fuel_exhausted"] is True and report["next_fuel_ready_at"] == 1550
    assert not run_task("cups_all", played=5, term=final.result, **final.facts).report["fuel_exhausted"]


def test_cups_all_fully_completed_does_not_defer():
    end = CupsRotation(completed=set("DCBAS")).exhausted_search()
    assert end.result == "goal" and end.facts["exhausted_cup_grades"] == []
    assert "next_fuel_ready_at" not in end.facts
    for terminal in ("goal", "empty"):
        report = run_task("cups_all", played=2, term=terminal, **end.facts).report
        assert report["fuel_exhausted"] is False and "next_fuel_ready_at" not in report
