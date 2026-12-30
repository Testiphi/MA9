"""Offline multiplayer fuel deferral, navigation probes and ticket-button safety."""
import os
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from ma9_agent.android_host import AndroidTaskResult
from ma9_agent.engine import mp_pages, trial_selection
from ma9_agent.engine.bridge import BridgeSummary
from ma9_agent.engine.campaign import Report
from ma9_agent.engine.car_picker import CarCandidate, EventColumnMemory, PickerStatus
from ma9_agent.engine.classic_selection import fuel_ready_at
from ma9_agent.engine.cycle_bridge import format_android_mp_result
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.fast_roi_probe import probe_plan_for
from ma9_agent.engine.host import ClassicHost, SeriesHost
from ma9_agent.engine.mp_flow import Choice, MULTIPLAYER
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER
from ma9_agent.gauntlet_guard import Halt
from ma9_agent.mp_event_pool import Event
from ma9_agent.viewport import capture_canvas
from test_engine_pages import ROOT, shot
from test_mp_runtime import _make_detail_frame


NOW = 1_800_000_000


def report(event, facts, done, term="empty", *, limit=4, port_error=None, live=True):
    summary = BridgeSummary(True, "completed", term, done, 0, done, Report("finished", "", {}),
                            facts=facts, settled_facts=({},) * done)
    return format_android_mp_result(
        None, event, event, live=live, started=0, summary=summary, port_error=port_error or {},
        cycle=None, pilot=None, evidence_fn=None, result_cls=AndroidTaskResult, max_rounds=limit,
    ).report


def classic(locked):
    host = Mock(root=ROOT)
    with patch.object(ClassicHost, "__post_init__"):
        port = ClassicHost(host, {})
    port._strategy, port._ranks = {}, []
    attempts = [dict(card={"grade": grade}, detail=dict(fuel_cur=0, blocked_by_star_up_or_unlock=locked))
                for grade in ("S", "B")]
    found = dict(status="no_playable_car_found", attempts=attempts,
                 card_counts=dict(complete=2, fuel_known=2, no_oil=0))
    with patch("ma9_agent.mp_car_selection.select_mp_car_smart", return_value=found):
        return port, port.choose("黄金")


def trial(locked):
    host = Mock(root=ROOT, data_root=None)
    with patch.object(SeriesHost, "__post_init__"):
        port = SeriesHost(host, {}, event=Event.TRIAL)
    memory = host._trial_memory = EventColumnMemory()
    key = "series.trial:小白:True"
    memory.catalog = {vid: {"class": vid} for vid in "ASD"}
    cards = []
    for vid in "ASD":
        card = CarCandidate(vid, vid, 3900, 4000, 0, 3, None, None, (250, 300), (10, 50, 240, 250),
                            False, False, "locked_or_upgrade" if locked else "no_fuel",
                            tier="大师" if vid == "D" else "小白")
        memory.remember(key, card, 0)
        cards.append(card)
    next(r for r in memory.events[key] if r["vehicle_id"] == "A")["updated_at"] = NOW - 120
    scan = NS(swept_to_end=True, swipes=0)
    result = NS(status=PickerStatus.EMPTY, summary=scan, reason="event_no_available_car", facts={})
    with (patch.object(trial_selection, "_open_trial_garage", return_value=None),
          patch.object(trial_selection, "_trial_memory", return_value=memory),
          patch.object(trial_selection, "CarPicker") as picker):
        def scan_cards():
            picker.call_args.kwargs["on_page"](cards)
            return result
        picker.return_value.pick.side_effect = scan_cards
        return port, port.choose("小白")


def weekend(locked):
    host = Mock(root=ROOT, data_root=None)
    host.stopping.return_value = False
    with patch.object(SeriesHost, "__post_init__"):
        port = SeriesHost(host, {}, event=Event.WEEKEND)

    def survey(session, row):
        row["event_candidates"] = 0
        row["event_pages"] = [[dict(vehicle_id=g, grade=g, fuel=(0, 4),
                                    reason="locked_or_upgrade" if locked or g == "D" else "no_fuel_indicator")
                               for g in "SCD"]]
        raise Halt("event_no_available_car")

    with patch.object(port, "_prepare", side_effect=survey):
        return port, port.choose("小白")


@pytest.mark.parametrize("factory,delay", [(classic, 1800), (trial, 3480), (weekend, 900)])
@pytest.mark.parametrize("done", [0, 2])
def test_fuel_contract(factory, delay, done):
    with patch("time.time", return_value=NOW):
        port, picked = factory(False)
        assert picked.choice is Choice.EMPTY
        assert port.next_fuel_ready_at == NOW + delay
        result = report(factory.__name__, picked.facts if not done else {}, done, port_error=port.last_error_facts)
        assert result["completed_runs"] == result["rounds_settled"] == done
        assert result["fuel_exhausted"] is True
        assert type(result["next_fuel_ready_at"]) is int
        assert result["next_fuel_ready_at"] == NOW + delay


@pytest.mark.parametrize("factory", [classic, trial, weekend])
def test_only_locked(factory):
    port, picked = factory(True)
    assert picked.choice is Choice.EMPTY
    assert port.next_fuel_ready_at is None
    result = report(factory.__name__, picked.facts, 0)
    assert result["fuel_exhausted"] is False
    assert "next_fuel_ready_at" not in result


@pytest.mark.parametrize("term,done", [("closed", 0), ("guarded", 2), ("rating_guard", 1),
                                      ("goal", 0), ("round_limit", 4), ("empty", 4)])
def test_non_fuel_stop_ignores_stale_deadline(term, done):
    stale = dict(availability={"kind": "confirmed_no_fuel"}, next_fuel_ready_at=NOW + 600)
    result = report("weekend", {}, done, term, port_error=stale)
    assert result["completed_runs"] == done
    assert result["fuel_exhausted"] is False
    assert "next_fuel_ready_at" not in result


def test_unknown_grade_only_defers_confirmed_dry_live_run():
    with patch("time.time", return_value=NOW):
        assert fuel_ready_at([("D", None)]) == NOW + 300
        assert fuel_ready_at([("S", None)]) == NOW + 7200
        facts = dict(phase="event_no_available_car", availability={"kind": "confirmed_no_fuel"})
        assert report("trial", facts, 0)["next_fuel_ready_at"] == NOW + 300
        assert not report("trial", facts, 0, live=False)["fuel_exhausted"]
        facts["availability"] = {"reason": "no_usable_car_seen", "wait_eligible": True}
        assert not report("trial", facts, 0)["fuel_exhausted"]


def test_classic_last_unit_uses_booked_car_grade_only_in_same_league():
    with patch.object(ClassicHost, "__post_init__"):
        port = ClassicHost(Mock(root=ROOT), {})
    port._strategy, port._ranks = {}, []
    raw = dict(card=dict(vehicle_title="Ferrari J50"), league="黄金")
    with patch("time.time", return_value=NOW - 60):
        port.advance_fuel(dict(selection=dict(raw=raw), lobby=dict(league="黄金"), detail=dict(fuel=1, tank=5)))
    found = dict(status="no_playable_car_found", card_counts=dict(complete=1, fuel_known=1, no_oil=1))
    with (patch("ma9_agent.mp_car_selection.select_mp_car_smart", return_value=found),
          patch("time.time", return_value=NOW)):
        assert port.choose("黄金").facts["next_fuel_ready_at"] == NOW + 1740
        assert port.choose("白银").facts["next_fuel_ready_at"] == NOW + 300
        found["card_counts"]["no_oil"] = 0
        assert port.choose("黄金").choice is Choice.EMPTY
        assert port.next_fuel_ready_at is None


def test_trial_retry_needs_a_dry_car():
    facts = dict(reason="event_no_available_car", picker_counts={"locked_count": 3})
    assert not report("trial", facts, 1)["fuel_exhausted"]
    assert report("trial", dict(facts, retry_dry=True), 1)["fuel_exhausted"]
    assert not report("trial", dict(facts, retry_dry=True, rating_guard=True), 1)["fuel_exhausted"]


@pytest.mark.parametrize("reader,name", [(mp_pages.lobby, "经典系列赛_首页_白金"),
                                         (mp_pages.detail, "车辆详情_Ferrari J50_可开始_TouchDrive开")])
def test_home_requires_visible_icon(reader, name):
    frame, rows = shot(name)
    controls = reader(Observation(1, 0., frame, rows), root=ROOT).controls
    assert {"主页", "返回"} <= controls.keys()
    hidden = frame.copy()
    hidden[:65, -75:] = 0
    fallback = reader(Observation(2, 0., hidden, rows), root=ROOT).controls
    assert "主页" not in fallback
    assert fallback["返回"] == controls["返回"]


def test_first_frame_probes_fit_the_roi_budget():
    approach, lobby = (MULTIPLAYER.states[k] for k in ("approach", "lobby"))
    frame, _ = shot("经典系列赛_首页_白金")
    for pages, expected in ((approach.probe_pages, ("hub",)), (approach.next_probes["hub"], ("lobby", "series")),
                            (lobby.probe_pages, ("lobby", "series"))):
        assert probe_plan_for(pages, frame, DEFAULT_ROI_PROVIDER)[0] == expected
    assert "garage" in lobby.next_probes["lobby"]


def _word(text, x=1046, y=623, w=120, h=50, confidence=.99):
    return dict(text=text, box=[x, y, w, h], confidence=confidence)


def _button_frame(*labels, shimmer=True):
    frame = _make_detail_frame()
    if shimmer:
        frame[622:678, 1080:1190] = (205, 251, 233)
    rows = (_word("TOUCHDRIVE", 830, 614, 140, 30), _word("开", 819, 656, 32, 30),
            _word("5/5", 510, 650, 60, 28), *labels)
    return Observation(1, 0., frame, rows)


def _assert_no_start(page, *, pulse):
    assert not {"发车", "票券发车"}.intersection(page.controls)
    assert page.facts["playable"] is False and page.facts["start_lit"] is False
    assert page.facts["pulse"] is pulse
    if pulse:
        assert page.facts["blocked"] is None
    else:
        assert page.facts["blocked"] in {"currency_guard:blue_token_on_play_button",
                                         "currency_guard:price_on_play_button"}


@pytest.mark.parametrize("cost,name", [(1, "start_one"), (2, "start_two")])
def test_shimmer_waits_for_fresh_verified_ticket(cost, name):
    label = _word(f"开始今{cost}")
    frame = _button_frame(label)
    _assert_no_start(mp_pages.detail(frame, root=ROOT), pulse=True)
    split = _button_frame(_word("开始", w=62), _word(str(cost), 1134, 634, 16, 22))
    _assert_no_start(mp_pages.detail(split, root=ROOT), pulse=True)
    assert mp_pages._start(split, mp_pages.image_folder(ROOT))[0] is None
    # Green alone cannot authorize a ticket start. The real template and the OCR digit must agree.
    clean = _button_frame(label, shimmer=False)
    _assert_no_start(mp_pages.detail(clean, root=ROOT), pulse=False)
    path = mp_pages.image_folder(ROOT) / "daily_events" / (name + ".png")
    template = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    h, w = template.shape[:2]
    clean.frame[625:625+h, 1045:1045+w] = template
    current = Observation(2, .25, clean.frame, clean.rows)
    confirmed = mp_pages.detail(current, root=ROOT)
    assert confirmed.facts["price"] == cost and confirmed.facts["playable"]
    assert "票券发车" in confirmed.controls and "发车" not in confirmed.controls
    wrong = Observation(3, .5, clean.frame, (*clean.rows[:-1], _word(f"开始今{3-cost}")))
    _assert_no_start(mp_pages.detail(wrong, root=ROOT), pulse=False)


def test_local_label_replaces_stale_box_and_retains_other_rows():
    obs = _button_frame(_word("开始", confidence=.5), shimmer=False)
    def read(_frame, roi):
        return [_word("开始今1")] if roi == (972, 608, 268, 85) else []
    with patch.object(mp_pages, "ticket_cost", return_value=1):
        page = mp_pages.detail(obs, root=ROOT, read_part=read)
        assert page.facts["fuel"] == 5 and page.facts["touchdrive"] is True
        assert "票券发车" in page.controls and not page.facts["blocked"]
    with patch.object(mp_pages, "ticket_cost", return_value=1):
        bad = _button_frame(_word("开始20"))
        _assert_no_start(mp_pages.detail(bad, root=ROOT, read_part=read), pulse=False)


def test_unverified_label_is_never_clickable_even_with_cost_template():
    obs = _button_frame(_word("开始今1", confidence=.52))
    with patch.object(mp_pages, "ticket_cost", return_value=1):
        _assert_no_start(mp_pages.detail(obs, root=ROOT), pulse=True)
    with patch.object(mp_pages, "ticket_cost", return_value=2):
        _assert_no_start(mp_pages.detail(obs, root=ROOT), pulse=False)


@pytest.mark.parametrize("label", [
    "开始今3", "开始5", "开始15", "开始20", "开始50", "开始11", "开始¥1", "开始$2", "开始€1", "开始£2",
    "开始点券1", "开始蓝币1", "购买", "补充", "跳过", "加油", "开始解锁1", "开始升级1",
])
def test_shimmer_vetoes_first_frame_even_if_other_read_looks_safe(label):
    unsafe = _word(label)
    safe = _word("开始今1")
    for first, second in ((unsafe, safe), (safe, unsafe)):
        def read(_frame, roi):
            return [second] if roi == (972, 608, 268, 85) else []
        _assert_no_start(mp_pages.detail(_button_frame(first), root=ROOT, read_part=read), pulse=False)


def test_blue_token_and_wrong_background_are_not_shimmer():
    _assert_no_start(mp_pages.detail(_button_frame(_word("1")), root=ROOT), pulse=False)
    obs = _button_frame(_word("开始今1"))
    pentagon = np.array([(1125, 632), (1140, 642), (1135, 662), (1115, 662), (1110, 642)])
    cv2.fillConvexPoly(obs.frame, pentagon, (245, 125, 15))
    _assert_no_start(mp_pages.detail(obs, root=ROOT), pulse=False)
    dark = _button_frame(_word("开始今1"))
    dark.frame[622:678, 1000:1140] = (20, 30, 40)
    _assert_no_start(mp_pages.detail(dark, root=ROOT), pulse=False)


@pytest.mark.parametrize("old,cost", [("开始今！", 1), ("开始今!", 2), (" 开始\t😄 1 ", 1), ("开始😄", 2)])
def test_noisy_full_read_accepts_only_verified_ticket(old, cost):
    obs = _button_frame(_word(old), shimmer=False)
    name = "start_one.png" if cost == 1 else "start_two.png"
    path = mp_pages.image_folder(ROOT) / "daily_events" / name
    template = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    h, w = template.shape[:2]
    obs.frame[625:625+h, 1045:1045+w] = template

    def read(_frame, roi):
        return [_word(f"开始A{cost}")] if roi == (972, 608, 268, 85) else []

    page = mp_pages.detail(obs, root=ROOT, read_part=read)
    assert page.facts["price"] == cost and page.facts["blocked"] is None
    assert page.facts["playable"] is True and "票券发车" in page.controls
    assert "发车" not in page.controls
    # Keep the ticket template intact while placing a blue pentagon on the button.
    cv2.fillConvexPoly(obs.frame, np.array([(1020, 632), (1035, 642), (1030, 662),
                                           (1010, 662), (1005, 642)]), (245, 125, 15))
    unsafe = Observation(2, .2, obs.frame, obs.rows)
    _assert_no_start(mp_pages.detail(unsafe, root=ROOT, read_part=read), pulse=False)


@pytest.mark.parametrize("unsafe", ["开始A20", "开始A5", "开始¥6", "补油", "购买", "跳过"])
def test_either_read_can_veto_green_ticket(unsafe):
    for old, fresh in (("开始今！", unsafe), (unsafe, "开始A1")):
        obs = _button_frame(_word(old), shimmer=False)
        def read(_frame, roi):
            return [_word(fresh)] if roi == (972, 608, 268, 85) else []
        with patch.object(mp_pages, "ticket_cost", return_value=1):
            _assert_no_start(mp_pages.detail(obs, root=ROOT, read_part=read), pulse=False)


def test_exclamation_cannot_turn_an_unverified_ticket_into_free_play():
    obs = _button_frame(_word("开始今！"), shimmer=False)
    def read(_frame, roi):
        return [_word("开始")] if roi == (972, 608, 268, 85) else []
    _assert_no_start(mp_pages.detail(obs, root=ROOT, read_part=read), pulse=False)


_WAVE = Path("codex_pipeline/runs/v036_wave1")
_CAPTURES = ROOT / "debug" / _WAVE if (ROOT / "debug" / _WAVE).is_dir() else ROOT.parent.parent / _WAVE


def _cups_replay(name):
    from tools.replay_android_ocr import AndroidReplayOcr
    from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY

    models = (r / "assets/resource/model/ocr" for r in (ROOT, ROOT.parent.parent.parent))
    ocr = AndroidReplayOcr(os.getenv("MA9_OCR_MODELS") or next(p for p in models if (p / "det.onnx").is_file()))
    frame, _ = capture_canvas(cv2.imdecode(np.fromfile(_CAPTURES / name, np.uint8), cv2.IMREAD_COLOR))
    catalog = DEFAULT_REGISTRY.catalog_for(root=ROOT, read_part=ocr,
        read_line=lambda f, roi, **kw: ocr(f, roi, only_rec=True, **kw))
    return catalog, frame, tuple(ocr(frame))


if (_CAPTURES / "m124_priceguard.png").is_file():
    def test_m124_green_ticket_onnx():
        catalog, frame, rows = _cups_replay("m124_priceguard.png")
        seen = catalog.read(Observation(1, 0., frame, rows))
        assert seen.page == "detail" and seen.facts["blocked"] is None
        assert seen.facts["playable"] is True and seen.facts["price"] == 1
        assert (seen.facts["fuel"], seen.facts["tank"], seen.facts["tickets"]) == (5, 5, 10)
        assert seen.read.controls["票券发车"].label == "开始"
        assert "发车" not in seen.read.controls


if (_CAPTURES / "mumu_cups_price_halt.png").is_file():
    def test_mumu_cups_shimmer_onnx():
        catalog, frame, rows = _cups_replay("mumu_cups_price_halt.png")
        seen = catalog.read(Observation(1, 0., frame, rows))
        assert seen.page == "detail"
        _assert_no_start(seen.read, pulse=True)
        # Some OCR builds still match the badge on the original capture. Exercise a miss on the same pixels.
        with patch.object(mp_pages, "ticket_cost", return_value=None):
            retry = catalog.read(Observation(2, .2, frame, rows))
            assert retry.page == "detail" and retry.facts["price"] is None
            _assert_no_start(retry.read, pulse=True)
