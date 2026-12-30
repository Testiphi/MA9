"""Exercise the Android daily bridge with virtual cup screens and real ticket budgets."""
from unittest.mock import patch

import numpy as np
import pytest

from test_daily_event_ticket_refill import Scenario
from ma9_agent.daily_event_screen import Goal
from ma9_agent.engine.cups_rotation import CupsRotation
from ma9_agent.engine.daily_event_flow import CONDITION_EVENT_CHART, CUPS_EVENT_CHART, HUNT_EVENT_CHART
from ma9_agent.engine.daily_event_host import DailyEventHost, resolve_daily_event_route
from ma9_agent.engine.fast_roi_probe import MAX_PROBE_PIXEL_RATIO, probe_plan_for
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, roi_union_pixels
from ma9_agent.event_refill import ticket_refill_for
from ma9_agent.event_refill_budget import TicketRefillError, refill_budget_for


def grant(event, limit):
    return dict(event=event, mode="race", ticket_refill=dict(event=event, mode="blue", limit=limit))


@pytest.mark.parametrize("limit", [-1, 2])
def test_explicit_all_cups_budget(tmp_path, limit):
    budget = refill_budget_for(grant("cups_all", limit), "daily_events", "cups_all", tmp_path)
    assert budget.limit == limit and budget.can_use("paid", 50)
    assert not budget.can_use("fuel", 50)


@pytest.mark.parametrize("event", ["credits", "loot", "cups", "fuel"])
def test_ineligible_grant(tmp_path, event):
    with pytest.raises(TicketRefillError):
        refill_budget_for(grant(event, 1), "daily_events", event, tmp_path)


class OpenCups(Scenario):
    grade = "C"

    def screen(self):
        progress = self.launches if self.grade == "C" else self.launches - 10
        self.hub_overrides.update(grade=self.grade, goals=(Goal(self.car_title, progress, 10, 10),))
        return super().screen()


@pytest.fixture
def cups():
    trial = OpenCups("cups_all")
    try:
        yield trial
    finally:
        trial.rig.close()


@pytest.mark.parametrize("limit,paid,free,starts", [(1, 1, 0, 10), (-1, 2, 0, 11), (0, 0, 2, 11)])
def test_one_grant_across_open_cups(cups, limit, paid, free, starts):
    # Let the first cup use all ten tickets, then expose A only after C retires.
    advance = CupsRotation.advance

    def next_cup(rotation, memo, outcome, journal):
        more = advance(rotation, memo, outcome, journal)
        if more and "C" in rotation.completed:
            cups.grade = "A"
        return more

    cups.result = "paid" if paid else "ok"
    mode = "blue" if paid else "free"
    with patch.object(CupsRotation, "advance", next_cup):
        result = cups.execute(custom_rounds=11, ticket_refill=dict(event="cups_all", mode=mode, limit=limit))
    assert cups.factory.call_count == 1
    assert [call.args[0].identity[:2] for call in cups.refill.call_args_list] == [("C", "C"), ("A", "A")]
    assert cups.button.call_count == paid + free
    assert result.report["rounds_settled"] == cups.launches == starts
    assert result.report["completed_cup_grades"] == ["C"]
    assert result.report["ticket_refill"] == dict(event="cups_all", mode=mode, limit=limit, paid_used=paid,
                                                free_used=free, blue_spent=50 * paid, pending=False)


def test_no_grant_never_opens_ticket_panel(cups):
    result = cups.execute(configured=False)
    assert "ticket_refill" not in result.report and not cups.rig.taps
    cups.factory.assert_not_called()
    cups.refill.assert_not_called()


def test_route_alias_preserves_original_grant(cups):
    def routed_service(*args):
        service = cups.make_service(*args)
        service.scope = ("daily_events", "cups", *service.scope[2:])
        return service

    cups.factory.side_effect = routed_service
    result = cups.execute()
    assert result.report["ticket_refill"]["event"] == "cups_all"
    assert result.report["ticket_refill"]["free_used"] == cups.launches == 1


def test_no_fuel_never_authorizes_a_ticket_or_fuel_purchase(cups):
    cups.result = "paid"
    cups.detail_overrides["fuel"] = 0
    result = cups.execute()
    assert result.report["ticket_refill"]["blue_spent"] == cups.launches == 0
    assert cups.rig.taps == ["比赛#选车"]
    cups.refill.assert_not_called()


@pytest.mark.parametrize("target", ["C", "hunt", "cups_all"])
def test_wrong_scope_fails_before_input(cups, target):
    service = ticket_refill_for(grant("D", 1), "daily_events", "D", cups.rig.folder)
    mode, _, route = resolve_daily_event_route(target)
    with pytest.raises(ValueError, match="补票授权"):
        DailyEventHost(cups.rig, {}, mode_key=mode, event_arg=route, options=dict(ticket_refiller=service))
    assert not cups.rig.taps


def test_relabeling_single_grade_budget_cannot_enable_rotation(cups):
    service = ticket_refill_for(grant("D", 1), "daily_events", "D", cups.rig.folder)
    service.scope = ("daily_events", "cups_all", *service.scope[2:])
    with pytest.raises(ValueError, match="补票授权"):
        DailyEventHost(cups.rig, {}, event_arg="cups", options=dict(ticket_refiller=service))


def test_scope_change_after_detail_blocks_payment(cups):
    def change_scope(before):
        cups.service.scope = ("daily_events", "C", *cups.service.scope[2:])
        cups.check()

    cups.result = "paid"
    cups.open = change_scope
    result = cups.execute()
    cups.refill.assert_called_once()
    cups.button.assert_not_called()
    assert result.report["ticket_refill"]["blue_spent"] == cups.launches == 0


@pytest.mark.parametrize("chart", [CUPS_EVENT_CHART, HUNT_EVENT_CHART, CONDITION_EVENT_CHART])
@pytest.mark.parametrize("height", [720, 802])
def test_approach_keeps_receipt_in_bounded_probe(chart, height):
    pages = chart.states["approach"].probe_pages
    assert max(map(pages.index, ("receipt", "reveal"))) < min(map(pages.index, ("daily_event_garage", "loot_garage")))
    frame = np.full((height, 1280, 3), 175, np.uint8)
    selected, rects = probe_plan_for(pages, frame, DEFAULT_ROI_PROVIDER)
    assert "receipt" in selected
    receipt = DEFAULT_ROI_PROVIDER.rois_for("receipt", frame)
    area = roi_union_pixels(rects, frame.shape)
    assert roi_union_pixels((*rects, *receipt), frame.shape) == area <= MAX_PROBE_PIXEL_RATIO * height * 1280
