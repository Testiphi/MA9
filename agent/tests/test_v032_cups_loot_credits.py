"""Offline regressions for daily-event discovery, identity, start and settlement."""
from dataclasses import replace
import json
from pathlib import Path
import time
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np
import pytest

from ma9_agent import daily_credit_screen as screen, daily_credits as credits
from ma9_agent.daily_events import Hub, Ready
from ma9_agent.engine import daily_event_flow as daily, gallery_navigation as gallery, loot_flow as loot
from ma9_agent.engine.car_picker.card_reader import _read_card_score
from ma9_agent.engine.chart import Go, Press
from ma9_agent.engine.daily_event_host import DailyEventHost
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.ledger import BOOKED, StartLedger
from ma9_agent.engine.loot_host import LootHost
from ma9_agent.screen_evidence import Evidence
from ma9_agent.vehicle_screen import card_roi, current_score, match_vehicle, score_parts
from ma9_agent.viewport import capture_canvas
from test_daily_credits import goals, word
from test_v026_w4d_gallery_1584 import gallery as view

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("grade,model", [("D", "Camaro LT"), ("D", "370Z Nismo"), ("C", "AMG GT S")])
def test_cup_single_card_model_reaches_picker(grade, model):
    port = DailyEventHost(Mock(root=ROOT, data_root=ROOT), Mock(bundle={}), event_arg=grade)
    _, reader = port._build_picker_policy_and_reader(grade)
    assert reader.event_grid and all(c["class"] == grade for c in reader.catalog.values())
    frame = np.full((720, 1280, 3), 24, np.uint8)
    box = (100, 195, 465, 233)
    x, y, w, h = card_roi(box, 12, 190, 68, 24)
    frame[y:y+h, x:x+w] = (20, 220, 180)
    rows = [dict(text=t, confidence=.98, box=card_roi(box, *roi)) for t, roi in (
        (model, (309, 133, 125, 20)), ("534", (24, 34, 50, 31)), ("/812", (80, 34, 52, 31)),
        ("6/6", (30, 183, 45, 35)))]
    with patch("ma9_agent.engine.car_picker.card_reader.detect_cards", return_value=[]), patch(
            "ma9_agent.engine.car_picker.card_reader.event_card_boxes", return_value=[box]):
        card, = reader.read_visible(frame, rows)
    assert card.title.endswith(model) and card.score == 534 and card.playable and not card.uncertain
    assert port._sweep.direction == 1


def test_ambiguous_model_or_inconsistent_score_stays_unverified():
    cars = [dict(id=i, title=brand+" Camaro LT") for i, brand in enumerate(("Chevrolet", "Test"))]
    assert match_vehicle([word("Camaro LT", 300, 300)], cars) is None
    assert match_vehicle([word("LT", 300, 300)], cars[:1]) is None
    assert current_score("534／812") == 534 and score_parts("534/1,210") == (534, 1210)
    assert not score_parts("812/534") and not score_parts("/812")
    box = (100, 195, 465, 233)
    def read(*items):
        return _read_card_score(Evidence.read(items), box, 1300, lambda _: "")
    assert read(word("/812", 220, 241), word("534", 151, 241)) == (534, False)
    assert read(word("534", 151, 241), word("/500", 220, 241)) == (None, True)
    assert read(word("534", 151, 241), word("535", 170, 241), word("/812", 220, 241)) == (None, True)
    assert read(word("/812", 220, 241))[0] is None


@pytest.mark.parametrize("width,height", [(1280, 720), (1280, 802), (1606, 720)])
def test_cup_swipe_stops_sprinting_at_title_or_any_shield(width, height):
    seen = view(width, height)
    sweep = gallery.GallerySweep(direction=1, cup_search=True, cup_directory=ROOT)
    host = Mock()
    with patch("ma9_agent.daily_event_screen.gallery_cards", return_value=[]) as shields, patch.object(
            gallery, "swipe_canvas", return_value=True) as swipe, patch.object(
            gallery, "settled_frame", return_value=seen.obs.frame), patch.object(
            gallery, "correction", return_value=None) as trim:
        assert sweep.scroll(host, seen, 520)
        start, end, duration = swipe.call_args.args[1:]
        assert (start, end, duration) == ((width//2+480, height-135), (width//2-480, height-135), 280)
        trim.assert_not_called()
        assert (sweep.edges, sweep.direction) == (1, -1)
        assert not sweep._fast_cups(seen)
        sweep.reset()
        titled = replace(seen, obs=replace(seen.obs, rows=(word("S级杯", 400, 220),)))
        assert not sweep._fast_cups(titled)
        assert not sweep._fast_cups(seen)
        sweep.reset()
        shields.side_effect = lambda frame, path, grade: [(330, 575)] if grade == "C" else []
        assert sweep.scroll(host, seen, 520)
        assert swipe.call_args.args[-1] == 520
        trim.assert_called_once()


def test_foreign_ktm_garage_and_detail_back_out_until_zero_ticket_hub():
    with patch.object(LootHost, "__post_init__", return_value=None):
        port = LootHost(Mock(), None)
    run = Mock(memo=loot.LootRound(port), inputs=0, streak=3, last_input_at=0)
    run.clock.monotonic.return_value = 4.
    approach = loot.LOOT_STATES["approach"].on
    garage = NS(page="loot_garage", facts={"vehicle_title": "KTM X-Bow GTX"})
    for page in ("loot_garage", "detail"):
        assert approach[page](run, NS(page=page)) == Press("返回", Effect.BACK)
    assert run.memo.garage_arrival is None
    hub = NS(page="loot_hub", facts={"ticket_cost": 1}, read=NS(controls={"选车": True}))
    loot.at_loot_approach_hub(run, hub)
    assert not port.event_context_verified
    hub.facts = {}
    hub.read.controls["选车"] = NS(label="比赛")
    loot.at_loot_hub(run, hub)
    assert approach["loot_garage"](run, garage) == Press("返回", Effect.BACK)
    hub.facts = {"ticket_cost": 0}
    assert loot.at_loot_approach_hub(run, hub).control == "选车"
    run.memo = loot.LootRound(port)
    assert approach["loot_garage"](run, garage) == Go("choose")
    with patch.object(loot, "Engine"):
        loot.LootJob(Mock(), Mock(), port)
    assert not port.event_context_verified


@pytest.mark.parametrize("chart,round_type", [
    (daily.CUPS_EVENT_CHART, daily.CupsRound), (daily.CONDITION_EVENT_CHART, daily.ConditionRound),
    (daily.HUNT_EVENT_CHART, daily.HuntRound)])
def test_delegated_picker_must_return_to_observer_before_back(chart, round_type):
    run = NS(memo=round_type(Mock()), carry_sighting=Mock())
    assert chart.states["choose"].run(run) == Go("hub")
    run.memo.port.choose.assert_not_called()
    for page in ("daily_event_garage", "loot_garage"):
        handler = chart.states["hub"].on[page]
        run.memo.hub_seen = False
        assert handler(run, NS(page=page)) == Press("返回", Effect.BACK)
        run.memo.hub_seen = True
        assert handler(run, NS(page=page)) == Go("choose")


def test_credits_canvas_projection_and_stable_return_callback():
    for h, w, inset in ((802, 1280, 0), (720, 1606, 71)):
        frame, layout = capture_canvas(np.full((h, w, 3), 28, np.uint8), safe_inset_left=inset)
        x, y = layout.point_to_canvas((330, 210), "left", "center")
        frame[y, x] = 180
        local, rows = screen._control_view(frame, [word("已拥有", x, y)], "left", "center")
        assert local[210, 330, 0] == 180 and rows[0] == word("已拥有", 330, 210)
        session = NS(frame=frame, record=Mock(), tap=Mock(), read=Mock())
        initial = replace(screen.HIGHEST_OWNED, owned=False)
        with patch.object(screen, "stable_sort", side_effect=[initial, screen.HIGHEST_OWNED]):
            screen.apply_sort(session, (1, 2), screen.HIGHEST_OWNED)
        assert session.tap.call_args_list[0].args[:2] == layout.point_to_canvas((337, 212), "left", "center")
        run = credits.DailyCredits.__new__(credits.DailyCredits)
        run.frame, run.args, run.read, run.record = frame, NS(evidence=False), Mock(), Mock()
        run.rows = []
        run.observe_hub = Mock(return_value=Hub("金币争夺战:神山垭口", 1, 9, (500, 50000), goals(True)))
        callback = Mock()
        assert run.stable_hub_balance(steady=3, on_balance=callback) == (500, 50000)
        assert callback.call_count == 3


@pytest.fixture
def android(tmp_path, monkeypatch):
    ctx = NS(storage=NS(data_root=tmp_path, bundle_root=ROOT))
    log = tmp_path / "run"
    base = Hub("金币争夺战:神山垭口", 1, 10, (500, 10000), goals(False))
    state = NS(base=base, empty=True, taps=[], ctx=ctx, log=log)
    cls = credits.DailyCredits
    state.native_navigation = cls.navigate
    def hub(run):
        run.event, run.empty_record = base.title, state.empty
        return state.base
    def select(run):
        run.initial_sort = screen.HIGHEST_OWNED
        run.leader = screen.Leader("CAR", 5368, 5000, (236, 314))
        run.ready = Ready("CAR", 5368, 4, 4, 10)
    def drive(run, strategy):
        run.start_race()
        run.bind_map(None)
        return True
    def settle(run, balance):
        run.after = replace(base, tickets=9, balance=(500, 424200), goals=goals(True))
        run.race_time = run.best_time = "01:17.617"
        run.empty_record = False
    def prepare(run):
        run.controls = Mock()
        run.loading_source = "loading_ocr"
    for name in ("navigate", "open_garage", "change_sort", "read", "note"):
        monkeypatch.setattr(cls, name, Mock())
    for name, fn in dict(stable_hub=hub, select_leader=select, prepare_driver=prepare, drive=drive,
                         settle=settle, _launch_observation=lambda run: run.ready,
                         loading_map=lambda run: dict(city="神山垭口", track="冰封路径"),
                         tap=lambda run, *args: state.taps.append(args)).items():
        monkeypatch.setattr(cls, name, fn)
    state.play = lambda opts=None: credits.run_android_daily_credits(ctx, ROOT, log, opts)
    state.report = lambda: json.loads((log / "report.json").read_bytes())
    state.ledger = lambda: StartLedger(tmp_path / "debug/engine/starts.jsonl", time.time)
    return state


@pytest.fixture
def booked_android(android, monkeypatch, tmp_path, request):
    # Drive the public native job. The embedded fallback has no independent
    # proof of the pre-tap tariff and must never supply queue accounting.
    from engine_kit import FIGURES, Screen, car
    from ma9_agent.engine.car_picker import PickerResult, PickerStatus
    from ma9_agent.engine.daily_event_host import reconcile_ticket_round
    from ma9_agent.engine.evidence import Car
    from ma9_agent.engine.mp_flow import Drive
    from test_v0312_solo_declarative_credits_and_hunt import rig_for

    monkeypatch.setenv("MA9_ACCOUNT_MEMO_PATH", str(tmp_path / "memo.json"))
    state = NS(page="daily_credits_hub", done=False)

    def current():
        if state.page == "daily_credits_hub":
            return Screen(state.page, dict(blue_tokens=500, coins=424200 if state.done else 10000,
                title=android.base.title, event_kind="credits", ticket_cost=1, zero_ticket_verified=False,
                tickets=9 if state.done else 10, goals=goals(state.done),
                best_time="01:17.617" if state.done else None, empty_record=not state.done), ("比赛#选车",))
        if state.page == "detail":
            return car((500, 10000), buttons=("开始#票券发车",), score=5000, price=1, tickets=10)
        if state.page == "solo_result":
            return Screen(state.page, dict(race_time="01:17.617"), ("继续",))
        return Screen(state.page, buttons=("返回",))

    def tap(x, y):
        if state.page == "detail":
            state.page = "race"
            return rig.start_tap_wrapper(lambda: android.taps.append((x, y)) or True)
        state.done = state.page == "solo_result"
        state.page = "daily_credits_hub" if state.done else "daily_event_garage"
        return True

    rig = rig_for(current, tap)
    request.addfinalizer(rig.close)
    rig.root, rig.data_root = ROOT, tmp_path
    rig.clock.offset = time.time()
    rig.ledger = rig.gateway.ledger = android.ledger()

    class Port:
        def choose(self, run, minimum):
            assert minimum == goals()[-1].rating
            state.page = "detail"
            return PickerResult(PickerStatus.READY, "selected_ready", car=Car(FIGURES, 5000, 3, 3),
                                facts={"vehicle_title": "Ferrari Roma"})

        def drive(self, entered, *, joining):
            assert not joining
            entered()
            state.page = "solo_result"
            return Drive.FINISHED

    def build(host, strategies, **options):
        assert options["mode_key"] == credits.JOB and not options["preview"]
        port = Port()
        job = daily.CreditsEventJob(rig.gateway, rig.clock, port, journal=rig.journal)
        def run():
            outcome = job.run()
            if outcome.result == "round":
                port.reconciliations = [reconcile_ticket_round(credits.JOB, outcome.facts)]
            return outcome
        return port, NS(run=run), None

    monkeypatch.setattr(credits.DailyCredits, "navigate", android.native_navigation)
    monkeypatch.setattr("ma9_agent.engine.host.Host", lambda *a, **kw: rig)
    monkeypatch.setattr("ma9_agent.engine.daily_event_host.build_bridged_daily_event_job", build)
    return android


@pytest.mark.usefixtures("booked_android")
@pytest.mark.parametrize("key", ["event", "daily_event"])
def test_host_dispatches_credits_with_queue_proof(android, tmp_path, key):
    from ma9_agent.android_host import AndroidHostSession
    host = AndroidHostSession(ROOT, tmp_path, supports_multitouch=True)
    result = host.run_task("daily_events", {key: "credits", "mode": "race", "rounds": 1})
    assert result.ok and result.status == "completed", result.summary
    assert result.report["event"] == "credits" and result.report["rounds_settled"] == 1


@pytest.mark.usefixtures("booked_android")
def test_android_credits_books_exactly_once_and_emits_queue_proof(android):
    ok, message = android.play()
    assert ok, message
    report = android.report()
    assert report["session"] and report["status"] == "completed" and report["event"] == "credits"
    assert report["starts_sent"] == report["rounds_settled"] == 1 and report["race_in_flight"] is False
    row, = report["ticket_reconciliations"]
    assert row["ok"] and row["solo_finish"] and row["coins_known"]
    assert (row["ticket_cost"], row["tickets_spent_net"], row["blue_delta"], row["coins"]) == (1, 1, 0, 414200)
    assert android.ledger().last(credits.JOB).phase == BOOKED
    assert android.play() == (True, credits.DONE)
    assert android.report()["ticket_reconciliations"] == [] and len(android.taps) == 1


def test_android_credits_no_record_or_claimed_and_no_spend(android):
    android.empty = False
    assert android.play() == (True, credits.DONE)
    android.empty = True
    android.base = replace(android.base, goals=goals(True))
    assert android.play() == (True, credits.DONE)
    android.base = replace(android.base, goals=goals(False), price=2)
    for options in ({"rounds": 2}, {"refill": True}, {"ticket_refill": {"enabled": True}}, {}):
        assert not android.play(options)[0]
    assert not android.taps and not android.ledger().entries


def test_interrupted_credit_start_remains_locked(android, monkeypatch):
    monkeypatch.setattr(credits.DailyCredits, "tap", Mock(side_effect=RuntimeError("uncertain")))
    assert not android.play()[0]
    assert android.report()["race_in_flight"] and android.ledger().in_flight
    assert not android.play()[0]
    assert credits.DailyCredits.tap.call_count == 1


def test_credits_refuse_premium_wallet_debit_and_do_not_book(android, monkeypatch):
    original = credits.DailyCredits.settle
    def debit(run, balance):
        original(run, balance)
        run.after = replace(run.after, balance=(499, run.after.balance[1]))
    monkeypatch.setattr(credits.DailyCredits, "settle", debit)
    assert not android.play()[0]
    assert android.ledger().in_flight and not android.ledger().income()
    assert android.report()["ticket_reconciliations"] == []


def test_credits_payment_popup_blocks_sort_before_control_reads():
    frame, _ = capture_canvas(np.full((720, 1606, 3), 28, np.uint8))
    with patch("ma9_agent.currency_guard.is_forbidden_purchase_visual", return_value=True):
        assert screen.sort_panel(frame, [word("确认支付", 800, 360)], (500, 10000)) is None


def test_full_blank_time_needs_ink_and_no_competing_digits():
    frame, layout = capture_canvas(np.full((720, 1606, 3), 28, np.uint8), safe_inset_left=71)
    x, y = layout.point_to_canvas((65, 670), "left", "bottom")
    rows = [word("最佳用时纪录", x+37, y-30), word("--:--", x+27, y)]
    assert not screen.no_best_time(frame, rows)
    for dx in (0, 12, 35, 47):
        frame[y:y+3, x+dx:x+dx+9] = 250
    for dy in (-4, 4):
        frame[y+dy:y+dy+3, x+26:x+29] = 250
    assert screen.no_best_time(frame, rows)
    assert not screen.no_best_time(frame, rows+[word("01:17.617", x+40, y)])
