"""Daily event frame reuse and classic two-pass rank/fuel regression tests."""
from dataclasses import replace
from unittest.mock import Mock, patch

import pytest

from ma9_agent import mp_car_selection as mp
from ma9_agent.engine.car_picker import EventColumnMemory, PickerStatus
from ma9_agent.engine.chart import Run
from ma9_agent.device_port import AndroidContextBridge
from ma9_agent.engine.classic_selection import advance_classic_fuel, build_classic_strategy_and_ranks, choose_classic_car
from ma9_agent.engine.evidence import Car, Risk, RiskReport
from ma9_agent.models import League
from ma9_agent.mp_car_policy import build_effective_car_strategy
from ma9_agent.mp_detail_match import resolve_detail
from test_car_picker_column_memory import _detail_sighting, _garage_sighting
from test_mp_runtime import _FakeContext, _FakeController, _make_detail_frame, _make_list_frame
from test_v038_ocr_car_picker_and_compat import FIRST, picker


def ticket(price=1):
    seen = _detail_sighting(3)
    return replace(seen, read=replace(seen.read, facts=dict(seen.facts, price=price), controls={"票券发车": (1, 1)}))


@pytest.mark.parametrize("remembered", [False, True])
@pytest.mark.parametrize("price", [1, 2])
def test_daily_arrival_and_memory_hit(remembered, price):
    memory = EventColumnMemory()
    if remembered:
        memory.remember("event", FIRST, 0)
    p = picker([FIRST], memory=memory)
    p.scroller.garage_pages = {"daily_event_garage"}
    arrival = _garage_sighting(1, "daily_event_garage", frame=p.scroller.viewports[0][0])
    p.gateway.observer.glance.return_value = replace(arrival.obs, seq=2, at=1.2)
    p.gateway.tracker.streak = 1
    detail = ticket(price)
    p.gateway.look.side_effect = [detail]
    run = Mock(spec=Run)
    run.log = Mock()
    result = p.pick(run, arrival=arrival)
    assert result.status is PickerStatus.READY and result.detail_sighting is detail
    run.carry_sighting.assert_called_once_with(detail)
    assert run.log.call_args.kwargs["action"] == ("memory_hit" if remembered else "pick")
    assert not p.scroller.steps and not p.scroller.origin_calls
    p.gateway.observer.glance.assert_called_once()
    p.gateway.look.assert_called_once_with()
    p.tap_fn.assert_called_once()


def test_changed_garage_requires_recheck_and_offer_preempts_handoff():
    p = picker([FIRST])
    arrival = _garage_sighting(1)
    p.gateway.observer.glance.return_value = _garage_sighting(2).obs
    p.gateway.look.side_effect = [replace(arrival, obs=replace(arrival.obs, seq=3)),
                                  replace(ticket(), risk=RiskReport(Risk.OFFER))]
    result = p.pick(arrival=arrival)
    assert p.gateway.look.call_args_list[0].kwargs == {"force_ocr": True}
    assert result.reason == "detail_spend_risk" and result.detail_sighting is None


@pytest.mark.parametrize("changes", [
    {"price": 0}, {"price": True}, {"price": 3}, {"fuel": 0}, {"touchdrive": False}, {"blocked": True},
])
def test_ticket_handoff_refuses_unsafe_details(changes):
    p = picker([FIRST])
    d = ticket()
    d = replace(d, read=replace(d.read, facts={**d.facts, **changes}))
    assert not p._can_hand_off(d, Car.of(d.facts))


BRONZE, SILVER = League.BRONZE, League.SILVER
MAIN, LOW, BEST = "MAKE PRIME", "MAKE BASIC", "MAKE LONG MODEL"
CATALOG = [(name, 4000, 6) for name in (MAIN, LOW, BEST)]
FLOORS = {name: 2000 for name, _, _ in CATALOG}


def card(name, rating, fuel="HAS_OIL", x=360, priority=None):
    return mp.MPCardVisual(0, (x-110, 195, 450, 227), True, fuel, 1000, False, False, 3, 6,
                           rating, (x, 300), vehicle_title=name, priority_index=priority)


def plate(title, rating):
    make, model = title.split(" ", 1)
    return [dict(text=make, box=[172, 107, 120, 22]), dict(text=model, box=[172, 134, 176, 22]),
            dict(text=f"{rating:,}/4,000", box=[880, 120, 145, 24])]


def select(pages, *, actual=BEST, score=3500, rows=None, **options):
    player = max(pages)
    screens = {lg: _make_list_frame(lg) for lg in pages}
    visits = []
    ctrl = _FakeController()
    detail = Mock(playable=True, touchdrive_on=True, fuel_cur=3, blocked_by_star_up_or_unlock=False, blocked_reason=None)
    detail.to_dict.return_value = dict(playable=True, fuel_cur=3, fuel_max=6)
    rows = rows or plate(actual, score)

    def anchor(_, league, **kwargs):
        visits.append(league)
        return {"anchored": True}

    def capture(_):
        return screens[visits[-1] if visits else player]

    def scan(*args, **kwargs):
        return dict(cards=pages[visits[-1]], dividers=[])

    with (patch.object(mp, "anchor_league_right_end", anchor), patch.object(mp, "scan_mp_viewport", scan),
          patch.object(mp, "poll_classic_detail", return_value=(_make_detail_frame(), rows, detail, False)),
          patch.object(mp, "_return_to_list", return_value=True)):
        result = mp.select_mp_car_smart(_FakeContext(ctrl), player, rank_catalog=CATALOG,
            selection_strategy=dict(_stock_ranks=FLOORS, zero_swipe_fast_reuse=False, **options),
            capture_fn=capture, ocr_fn=lambda *_: rows, sleep=lambda _: None, max_pages_per_league=1)
    assert not result["starts_race"]
    return result, ctrl.actions, visits


def check_wait(found, delay=300):
    with patch.object(mp, "select_mp_car_smart", return_value=found), patch("time.time", return_value=10000):
        _, facts = choose_classic_car(Mock(root=None), found["league"], strategy={}, ranks=CATALOG, options={})
    assert facts["availability"]["kind"] == "confirmed_no_fuel"
    assert facts["next_fuel_ready_at"] == 10000 + delay


def test_main_dry_even_in_lower_league_prevents_downgrade():
    result, clicks, visits = select({SILVER: [card(LOW, 3200), card(BEST, 3300)],
                                     BRONZE: [card(MAIN, 3601, "NO_OIL")]})
    assert not clicks and visits == [SILVER, BRONZE]
    assert result["card_counts"]["owned_above_floor_dry"] == 1
    check_wait(result)


def test_last_unit_protects_main_and_preserves_recovery_deadline():
    strategy = {}
    raw = dict(card=dict(vehicle_title=MAIN, grade="A"), performance=dict(model=MAIN, rating=3800))
    with patch("time.time", return_value=9940):
        advance_classic_fuel(strategy, dict(selection=dict(raw=raw), lobby=dict(league=BRONZE.label),
                                           detail=dict(fuel=1, tank=4)))
    found, clicks, _ = select({BRONZE: [card(LOW, 3200)]}, **strategy)
    assert not clicks and found["card_counts"]["no_oil"] == 1
    check_wait(found, 3540)


@pytest.mark.parametrize("ordered", [True, False])
def test_best_actual_rating_relocated_then_verified_and_empty_returns_to_fuel(ordered):
    pages = {SILVER: [card(LOW, 3000, priority=0)], BRONZE: [card("LONG MODEL", 3500, x=820)]}
    options = dict(cross_page_priority=ordered, leagues={SILVER.label: [LOW]})
    found, clicks, visits = select(pages, **options)
    assert visits == [SILVER, BRONZE, BRONZE] and clicks == [("click", 820, 300)]
    assert found["performance"]["rank_fallback"] and found["list_title_raw"] == "LONG MODEL"
    assert found["card"]["vehicle_title"] == BEST
    assert resolve_detail(None, dict(rating=3500), plate(BEST, 3500), found, CATALOG, None, 0).failure is None
    assert resolve_detail(None, dict(rating=3500), plate(LOW, 3500), found, CATALOG, None, 0).failure
    empty = {lg: [replace(c, fuel_status="NO_OIL") for c in cars] for lg, cars in pages.items()}
    for mode in ("low_garage_auto", "always"):
        found, clicks, _ = select(empty, rank_fallback_policy=mode, **options)
        assert not clicks
        check_wait(found)


def test_always_still_prefers_strict_first_pass_and_accepts_exact_boundary_only_in_second():
    weak = card(BEST, 3600)
    found, _, visits = select({BRONZE: [weak, card(MAIN, 3601, x=820)]},
                              actual=MAIN, score=3601, rank_fallback_policy="always")
    assert visits == [BRONZE] and not found["performance"].get("rank_fallback")
    found, _, visits = select({BRONZE: [weak, card(MAIN, 3601, "NO_OIL")]},
                              score=3600, rank_fallback_policy="always")
    assert visits == [BRONZE, BRONZE] and found["performance"]["rank_fallback"]


@pytest.mark.parametrize("options", [{"rank_fallback_policy": "strict_90"}, {"allow_rank_fallback": False}])
def test_strict_legacy_and_named_reject_boundary(options):
    found, clicks, _ = select({BRONZE: [card(BEST, 3600)]}, **options)
    assert not clicks and found["attempts"][0]["strength"]["reason"] == "below_rank_floor"


def test_unknown_fuel_and_unverified_detail_never_authorize_auto():
    found, clicks, _ = select({BRONZE: [card(MAIN, 3800, "UNKNOWN"), card(BEST, 3500)]})
    assert not clicks and found["card_counts"]["fuel_unknown"]
    found, _, _ = select({BRONZE: [card("LONG MODEL", 3500)]}, actual=LOW)
    assert found["status"] != "selected_ready"


def test_policy_precedence():
    build = lambda **kw: build_effective_car_strategy({}, **kw)["rank_fallback_policy"]
    assert build() == "low_garage_auto"
    assert build(allow_rank_fallback=True) == "always"
    assert build(allow_rank_fallback=False, rank_fallback_explicit=False) == "low_garage_auto"
    assert build(allow_rank_fallback=False, rank_fallback_explicit=True) == "strict_90"
    assert build(allow_rank_fallback=True, rank_fallback_policy="strict_90") == "strict_90"


def test_bridge_defaults_and_explicit_limits(tmp_path):
    host = Mock(root=tmp_path, data_root=tmp_path, context=Mock(spec=AndroidContextBridge))
    options = dict(allow_rank_fallback=False, auto_enable_td=True, allow_lower_league_fallback=True)
    with (patch("ma9_agent.engine.classic_selection.interface_slots", return_value={}),
          patch("ma9_agent.engine.classic_selection.max_rank_catalog", return_value=CATALOG)):
        strategy, _ = build_classic_strategy_and_ranks(host, {}, options)
        assert strategy["rank_fallback_policy"] == "low_garage_auto"
        strategy, _ = build_classic_strategy_and_ranks(host, {}, dict(options, rank_fallback_explicit=True))
        assert strategy["rank_fallback_policy"] == "strict_90"
        host.context = object()
        strategy, _ = build_classic_strategy_and_ranks(host, {}, options)
        assert strategy["rank_fallback_policy"] == "strict_90"


def test_unique_glyph_hint_needs_exact_detail_and_legal_rating():
    for actual, expected in ((BEST, True), (LOW, False)):
        found, clicks, _ = select({BRONZE: [card("L0NG MODEL", 3500)]}, actual=actual)
        assert clicks and (found["status"] == "selected_ready") is expected
    _, clicks, _ = select({BRONZE: [card("L0NG MODEL", 1999)]})
    assert not clicks


def test_lower_league_toggle_scopes_ownership_evidence():
    found, _, visits = select({SILVER: [card(BEST, 3500)], BRONZE: [card(MAIN, 3601, "NO_OIL")]},
                              allow_lower_league_fallback=False)
    assert visits == [SILVER, SILVER] and found["performance"]["rank_fallback"]


def test_truncated_card_requires_full_two_line_detail():
    rows = plate(BEST, 3500)
    single = [dict(rows[0], text=BEST), rows[-1]]
    found, _, _ = select({BRONZE: [card("LONG MODEL", 3500)]}, rows=single)
    assert found["status"] != "selected_ready"
    assert found["card_counts"]["uncertain_detail"] > 0


def test_unreadable_league_cannot_prove_low_garage():
    found, clicks, _ = select({SILVER: [], BRONZE: [card(BEST, 3500)]})
    assert not clicks and found["status"] != "selected_ready"
