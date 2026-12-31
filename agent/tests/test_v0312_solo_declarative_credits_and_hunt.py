"""Offline credits/hunt chart regressions. No device, model changes, or network."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

from engine_kit import FIGURES, Rig, Screen, car, spec
from test_daily_credits import goals, panel, word

from ma9_agent import daily_event_screen as screen
from ma9_agent.engine import daily_credits_pages as credits, daily_event_flow as flow
from ma9_agent.engine import daily_screen_recognizers as badges, gallery_semantics as gallery
from ma9_agent.engine import daily_event_host as hosts
from ma9_agent.engine.car_picker import PickerResult, PickerStatus
from ma9_agent.engine.chart import Fail, Finish, Wait
from ma9_agent.engine.evidence import Car, Observation, PageRead, Sighting, Risk, assess_risk
from ma9_agent.engine.ledger import BOOKED
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Drive
from ma9_agent.viewport import capture_canvas

ROOT = Path(__file__).resolve().parents[2]
IMAGES = ROOT / "assets/resource/image"
TITLE = "金币争夺战:神山垭口"


def wide_gallery():
    frame, layout = capture_canvas(np.full((720, 1576, 3), 35, np.uint8), safe_inset_left=79)
    frame[633:682, 538:735] = (28, 245, 195)
    rows = (word(TITLE, 355, 228, 290, 43), word("收集金币，根据车库等级获得奖励", 377, 311, 412, 28),
            word("3小时16分", 206, 150, 130, 25), word("进入", 638, 657, 60, 28),
            word("限时充值奖励", 1340, 244, 170, 30))
    return Observation(1, 1., frame, rows)


def test_magic7pro_no_featured_no_loot_no_meter_and_inert_poster():
    obs = wide_gallery()
    read = credits.credit_gallery(obs, None, None)
    assert read and read.controls["赛事入口"].title == TITLE
    assert read.explained == (obs.rows[-1],)
    assert assess_risk(obs.rows, obs.frame).level >= Risk.OFFER
    assert not credits.credit_entry(replace(obs, rows=obs.rows + (word("购买", 620, 655),)))
    assert not credits.credit_entry(replace(obs, rows=obs.rows + (word("¥6", 1400, 360),)))
    assert not credits.credit_entry(replace(obs, rows=obs.rows[1:]))
    assert not credits.credit_entry(replace(obs, ocr_reused=True))
    assert not credits.credit_entry(replace(obs, rows=obs.rows[:3] + obs.rows[4:]))
    jitter = replace(obs, rows=obs.rows[:3]+(word("进入", 647, 658, 60, 28),)+obs.rows[4:])
    assert read.controls["赛事入口"].same(credits.credit_entry(jitter))


@pytest.mark.parametrize("price", (0, 1))
def test_wide_hub_real_ticket_art_and_conflict(price):
    frame, rows = panel(720, False)
    wide, layout = capture_canvas(np.full((720, 1576, 3), 27, np.uint8), safe_inset_left=79)
    x, y = layout.point_to_canvas((0, 0), "center", "center")
    wide[:, x:x+1280] = frame
    rows = [dict(r, box=[r["box"][0]+x, *r["box"][1:]]) for r in rows]
    rows += [word(TITLE, 338, 143, 270, 34), word("比赛", 1370, 655, 65, 30)]
    art = gallery._template(IMAGES/("daily_events" if price else "daily_loot"), "cost_one" if price else "hub_zero")
    x, y = layout.point_to_canvas((245, 180), "left", "top")
    h, w = art.shape[:2]
    wide[y:y+h, x:x+w] = art
    ticket = gallery._template(IMAGES/"daily_events", "tickets")
    tx, ty = layout.point_to_canvas((1070, 91), "center", "top")
    wide[ty:ty+ticket.shape[0], tx:tx+ticket.shape[1]] = ticket
    rows.append(word("3/10", tx+100, ty+17, 83, 26))
    obs = Observation(1, 1., wide, tuple(rows))
    hub = credits.daily_credits_hub(obs, root=ROOT)
    assert hub and hub.facts["tickets"] == 3
    assert credits.displaced_meter(replace(obs, rows=obs.rows+(word("5/10", tx+105, ty+14),)), IMAGES) is None
    assert hub and hub.facts["ticket_cost"] == price and hub.facts["goals"] == goals()
    from ma9_agent.engine.purse import ticket_admission
    assert hub.facts["zero_ticket_verified"] is (price == 0)
    assert ticket_admission(hub.facts) is None
    if price == 0:
        missing = dict(hub.facts, zero_ticket_verified=False)
        assert ticket_admission(missing) == "zero_ticket_unconfirmed"
        assert ticket_admission(dict(missing, free_play_verified=True)) == "zero_ticket_unconfirmed"
        assert ticket_admission(missing, hub.facts) == "zero_ticket_unconfirmed"
    assert credits.credit_cost(replace(obs, rows=obs.rows+(word("2", x+15, y+9),)), IMAGES, price or None) is None
    wide[y:y+h, x:x+w] = 27
    assert credits.credit_cost(obs, IMAGES, None) is None
    unidentified = credits.daily_credits_hub(replace(obs, seq=3), root=ROOT)
    assert "选车" not in unidentified.controls
    assert not unidentified.facts["zero_ticket_verified"] and ticket_admission(unidentified.facts)


def rig_for(screen, tap):
    pages = DEFAULT_REGISTRY.catalog_for(("daily.hunt",)).pages
    return Rig([spec(p.name, modal=p.modal, hazard=p.hazard) for p in pages.values()], screen, tap)


@pytest.mark.parametrize("price", (0, 1))
def test_single_launch_and_same_event_booking(tmp_path, monkeypatch, price):
    monkeypatch.setenv("MA9_ACCOUNT_MEMO_PATH", str(tmp_path/"memo.json"))
    state = NS(page=credits.HUB, done=False)
    start = "开始#票券发车" if price else "开始#发车"

    def current():
        if state.page == credits.HUB:
            return Screen(credits.HUB, dict(blue_tokens=500, coins=424200 if state.done else 10000,
                title=TITLE, event_kind="credits", ticket_cost=price, zero_ticket_verified=price == 0,
                tickets=0 if state.done else price,
                goals=goals(state.done), best_time="01:17.617" if state.done else None, empty_record=not state.done),
                ("比赛#选车",))
        if state.page == "detail":
            return car((500, 10000), buttons=(start,), score=5000, price=price or None,
                       zero_ticket_verified=not price, tickets=price or None)
        if state.page == "solo_result":
            return Screen("solo_result", dict(race_time="01:17.617"), ("继续",))
        return Screen(state.page, buttons=("返回",))

    def tap(x, y):
        if state.page == "solo_result":
            state.done = True
        state.page = {credits.HUB: "daily_event_garage", "detail": "race", "solo_result": credits.HUB}[state.page]
        return True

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

    rig = rig_for(current, tap)
    try:
        job = flow.CreditsEventJob(rig.gateway, rig.clock, Port(), journal=rig.journal)
        out = job.run()
        assert out.result == "round", (out, rig.events[-10:])
        assert rig.taps == ["比赛#选车", start, "继续"]
        assert rig.ledger.last(credits.JOB).phase == BOOKED and not rig.ledger.in_flight
        assert rig.ledger.last(credits.JOB).facts.get("solo_start_sent") is True
        assert out.facts["ticket_cost"] == price and out.facts["coins"] == 414200
        from ma9_agent.daily_credits import _ticket_row
        from ma9_agent.engine.daily_event_host import reconcile_ticket_round
        entry = rig.ledger.last(credits.JOB)
        race = NS(ledger=rig.ledger, start_entry=entry, session=rig.gateway.purse.session, day=entry.facts["day"])
        rec = reconcile_ticket_round(credits.JOB, out.facts)
        receipt = dict(coins=414200, tickets_used=price,
                       ticket_reconciliations=[dict(rec.to_dict(), coins=414200, solo_finish=True)])
        row = _ticket_row(race, receipt)
        assert row["ticket_cost"] == price and row["zero_ticket_verified"] is (price == 0)
        assert row["ledger_phase"] == "booked" and row["tickets_spent_net"] == price
        with pytest.raises(RuntimeError):
            _ticket_row(race, dict(receipt, tickets_used=1-price))
        assert job.run().facts["reason"] == "already_attempted"
        assert rig.taps.count(start) == 1
    finally:
        rig.close()


@pytest.mark.parametrize("price,zero,cost", [(None, False, 0), (0, False, 0), (1, True, 1),
                                            (2, False, 1), (1, False, 0), (False, True, 0)])
def test_conflicting_detail_cannot_launch(price, zero, cost):
    memo = NS(hub_seen=True, event_identity=TITLE, selection=NS(car=object()), ticket_cost=cost)
    now = Sighting(wide_gallery(), "detail", PageRead(facts=dict(price=price, zero_ticket_verified=zero)))
    assert isinstance(credits.credits_start(NS(memo=memo), now), (Wait, Fail))


@pytest.mark.parametrize("left,cost", [(0, 2), (1, 2), (0, 1)])
def test_hunt_shortage_never_enters_refill_or_launch(left, cost):
    port = NS(ticket_refiller=None)
    memo = flow.HuntRound(port, hub_seen=True, ticket_cost=cost)
    run = NS(memo=memo, launched=False, race=None, purse=Mock())
    now = Sighting(wide_gallery(), "detail", PageRead(facts=dict(price=cost, tickets=left)))
    assert flow._check_car(run, now).facts["reason"] == "tickets_exhausted"
    assert flow._start_event(run, now).facts["reason"] == "tickets_exhausted"
    hub = replace(now, page="daily_hunt_hub", read=PageRead(facts=dict(car_title="Roma", ticket_cost=cost, tickets=left)))
    assert flow.at_hunt_hub(run, hub).facts["reason"] == "tickets_exhausted"
    assert not flow.hunt_shortage(run, replace(now, read=PageRead(facts=dict(price=cost))), "price")
    port.ticket_refiller = object()
    assert not flow.hunt_shortage(run, now, "price")


def test_hunt_confirmed_prompt_only_closes_x():
    state = NS(page="purchase")

    def current():
        return Screen(state.page, dict(reason="event_tickets_empty"), ("X", "购买"))

    def tap(x, y):
        state.page = "detail"
        return True

    rig = rig_for(current, tap)
    try:
        out = flow.HuntEventJob(rig.gateway, rig.clock, NS(ticket_refiller=None), journal=rig.journal).run()
        assert out.kind == "finished" and out.facts["reason"] == "tickets_exhausted", rig.events[-8:]
        assert rig.taps == ["X"] and not rig.ledger.entries
    finally:
        rig.close()


def test_reexports_and_native_route():
    assert screen.is_zero_ticket_badge_text is badges.is_zero_ticket_badge_text
    assert screen.selected_claim_tile is gallery.selected_claim_tile
    assert hosts.resolve_daily_event_route("credits")[0] == credits.JOB
    assert not flow.CREDITS_EVENT_CHART.problems(DEFAULT_REGISTRY.catalog_for(("daily.cups",)).pages)


def test_hunt_recognizes_paid_panel_as_close_only():
    from test_event_ticket_panel import panel as refill_panel

    frame, rows, _ = refill_panel(1576, 720, 79, tickets="0/10")
    obs = Observation(2, .1, frame, tuple(rows))
    spec = DEFAULT_REGISTRY.catalog_for(("daily.hunt",), root=ROOT).pages["purchase"]
    seen = badges.ticket_prompt_reader(spec, IMAGES).read(obs)
    assert seen and seen.facts.get("reason") == "event_tickets_empty"
    assert set(seen.controls) == {"X"}


def test_native_adapter_catalog_and_same_day_memo(tmp_path, monkeypatch):
    from ma9_agent.daily_credits import run_android_daily_credits
    from ma9_agent.device_port import StoragePaths
    from ma9_agent.engine.chart import Outcome
    from ma9_agent.engine.gallery_navigation import gallery_blocked

    monkeypatch.setenv("MA9_ACCOUNT_MEMO_PATH", str(tmp_path/"memo.json"))
    context = NS(storage=StoragePaths.android(ROOT, tmp_path))
    calls = []

    def exhausted(job):
        calls.append(job.port.mode_key)
        catalog = job.port.host.observer.catalog
        assert credits.HUB in catalog.pages
        job.port.host.read_line = lambda *_: []
        with flow.daily_reward_controls(job.port, None):
            seen = catalog.read(wide_gallery())
            assert seen.page == "daily_gallery", (seen.page, seen.note)
            assert seen.risk.level <= Risk.GLYPH and not gallery_blocked(seen)
            bad = replace(seen.obs, rows=seen.obs.rows+(word("购买", 644, 646),))
            assert catalog.read(bad).page != "daily_gallery"
            assert job.port._match_gallery_entry(seen.obs).same(seen.read.controls["赛事入口"])
        all_done = tuple(replace(g, done=1) for g in goals())
        hub = Sighting(wide_gallery(), credits.HUB, PageRead(facts=dict(
            event_kind="credits", title=TITLE, goals=all_done)))
        decision = credits.at_credits_hub(NS(memo=flow.CreditsRound(job.port), streak=2), hub)
        assert decision.facts["reason"] == "reward_exhausted"
        return Outcome("finished", "goal", "done", facts=decision.facts)

    monkeypatch.setattr(flow.CreditsEventJob, "run", exhausted)
    for i in range(2):
        ok, msg = run_android_daily_credits(context, ROOT, tmp_path/str(i))
        assert ok, msg
    assert calls == [credits.JOB]


@pytest.mark.parametrize("played", (0, 3))
def test_no_implicit_pass_refill_and_hunt_handoff(played, tmp_path, monkeypatch):
    monkeypatch.setenv("MA9_ACCOUNT_MEMO_PATH", str(tmp_path/"memo.json"))
    session = NS(context=NS(), storage=NS(bundle_root=ROOT, data_root=tmp_path), _emit_log=Mock())
    opts = dict(event="hunt", mode="race", rounds=5, allow_pass_free_refill=True)
    if played:
        opts["ticket_refill"] = False

    def execute(*args, **kw):
        assert not kw["daily_options"].get("ticket_refiller")
        return NS(loot_meta={}, report=NS(status="finished"), facts=dict(reason="tickets_exhausted"),
                  terminal="empty", status_code="empty", race_in_flight=False, starts_sent=played,
                  session="test", booked_rounds=played, booked_coins=0, settled_facts=[])
    out = hosts.run_android_daily_event_task(session, "daily_events", opts, 0, None, execute, lambda *args: args)
    assert out[0] and out[2] == ("completed" if played else "skipped")
    assert out[4] == "tickets_exhausted" and not out[-1]["fuel_exhausted"]

    def unknown(*args, **kwargs):
        report = execute(*args, **kwargs)
        report.terminal, report.facts, report.report.status = "halted", {}, "halted"
        report.status_code = "stop_safety_blocked"
        report.report.reason = "wallet: refill_unconfirmed"
        return report

    lost = hosts.run_android_daily_event_task(session, "daily_events", opts, 0, None, unknown, lambda *args: args)
    assert not lost[0] and lost[2] == "safety_stopped"


def test_direct_preview_from_poster_has_no_loot_dependency():
    from ma9_agent.engine.gallery_navigation import GallerySweep

    obs = replace(wide_gallery(), rows=(
        word("限时充值奖励", 233, 228, 247, 44), word("充值赛事 赛事期间进行购买，领取稀有奖励。", 338, 286, 452, 28),
        word("3小时36分", 484, 484, 108, 24), word("2小时16分", 786, 484, 108, 24),
        word("金币争夺战", 500, 570, 145, 24)))
    catalog = DEFAULT_REGISTRY.catalog_for(("daily.cups",), root=ROOT)
    host = NS(read_line=lambda *_: [], tap=Mock(return_value=True), clock=Mock(), gateway=Mock())
    port = NS(host=host, _sweep=GallerySweep(), _inspected_tiles=[], _ev_dir=IMAGES/"daily_events")
    with credits.credits_controls(port, catalog.pages):
        seen = catalog.read(obs)
        assert seen.page == "daily_gallery" and seen.risk.level == Risk.CLEAR
        assert "赛事入口" not in seen.read.controls
        host.gateway.look.return_value = catalog.read(replace(obs, seq=2, rows=obs.rows+(word("充值", 501, 565),)))
        assert not credits.preview_credits(port, seen, screen.gallery_choices)
        host.tap.assert_not_called()
        host.gateway.look.return_value = catalog.read(replace(obs, seq=3))
        assert credits.preview_credits(port, seen, screen.gallery_choices)
        host.tap.assert_called_once_with(500, 575)


def test_wide_entry_survives_gateway_recheck():
    from engine_kit import VirtualClock
    from ma9_agent.engine.gateway import Gateway, Observer, Effect, Verdict
    from ma9_agent.engine.ledger import StartLedger

    obs, clock, send = wide_gallery(), VirtualClock(), Mock(return_value=True)
    catalog = DEFAULT_REGISTRY.catalog_for(("daily.cups",), root=ROOT)
    rows = list(obs.rows)
    reader = Observer(lambda: obs.frame, lambda _: rows, catalog, clock, lambda: False)
    gate = Gateway(reader, send, StartLedger(None, clock.wall))
    with credits.credits_controls(NS(host=NS(read_line=None)), reader.catalog.pages):
        seen = gate.look(force_full=True)
        assert seen.page == "daily_gallery"
        clock.sleep(gate.NAVIGATION_FRESH + .05)
        rows[3] = word("进入", 647, 658, 60, 28)
        result = gate.press("赛事入口", Effect.OPEN)
        assert result.verdict is Verdict.SENT, result
        send.assert_called_once_with(*seen.read.controls["赛事入口"].point)
        assert reader.ocr_calls >= 2


def test_ticket_prompt_resolves_only_current_unaccepted_launch():
    from ma9_agent.engine.ledger import PRESSED, REJECTED, ENTERED

    entry = NS(id=5, phase=PRESSED, facts={"price": 1, "tickets": 0})
    run = NS(race=entry, start=5, idle_until=0., permit=NS(entry=entry, used=True, price=1), saw=Mock())
    prompt = Sighting(replace(wide_gallery(), at=1.), "purchase", PageRead(
        facts=dict(reason="event_tickets_empty", ticket_panel_verified=True, tickets=0), controls={"X": object()}))
    close = flow._event_purchase(run, prompt)
    assert close.control == "X" and close.then == "tickets_empty"
    run.saw.assert_called_once_with(REJECTED, code="insufficient_tickets")
    entry.phase = ENTERED
    run.saw.reset_mock()
    assert flow._event_purchase(run, prompt).then is None
    run.saw.assert_not_called()


def test_wide_wallet_requires_one_consistent_pair():
    from ma9_agent.currency_guard import top_bar_currency_rois

    obs = wide_gallery()
    x, y, w, h = top_bar_currency_rois(obs.frame, anchor="stretch")["blue_token_icon"]
    obs.frame[y:y+h, x:x+w] = (245, 170, 14)
    blue, gold = word("123+", 905, 32, 58, 24), word("45,678+", 1189, 32, 92, 24)
    obs = replace(obs, rows=(blue, gold))
    assert obs.once(credits._wallet) == dict(blue_tokens=123, coins=45678)
    wallet = credits.credit_wallet(obs, None)
    assert (wallet["blue_tokens"], wallet["coins"]) == (123, 45678)
    # Both anchors see only half a wallet. Even from the same image, do not splice them.
    partial = replace(obs, rows=(blue, word("45,678+", 1260, 32, 60, 24)))
    assert credits.balance_of(credits.credit_wallet(partial, None)) is None
    conflict = replace(obs, rows=(blue, word("44,444+", 1090, 32, 50, 24), gold))
    assert credits.balance_of(credits.credit_wallet(conflict, None)) is None
