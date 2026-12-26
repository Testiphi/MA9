"""Native ``engine/car_picker/`` adapter for Trial Challenge (``series.trial``).

Opens the Trial car list from the ``series`` introduction screen, scans unlocked
multi-column tiers via ``CarPicker(TrialCardReader, GarageScrollDriver, TrialCarPolicy)``
without hardcoded ``pitch=591`` assumptions, switches TouchDrive ON when OFF on
``detail``, and returns a ``Selection`` (never pressing Start).
"""
from __future__ import annotations

from typing import Any

from ..mp_control import touch_swipe
from ..mp_event_pool import Event
from ..viewport import layout_of_frame
from .car_picker import (
    CarPicker,
    GarageScrollDriver,
    PickerStatus,
    TrialCarPolicy,
    TrialCardReader,
    is_trial_left_origin,
    trial_swipe_points,
)
from .classic_selection import switch_detail_touchdrive_on
from .evidence import Risk
from .mp_flow import Choice, Selection
from .recovery import Fault


def _open_trial_garage(host: Any) -> Selection | None:
    """Open the Trial car list from ``series`` lobby if not already on ``garage``."""
    for attempt in range(8):
        if attempt:
            host.clock.sleep(0.25)
        seen = host.gateway.look(force_ocr=True)
        if seen.page == "garage":
            return None
        if seen.spec is not None and seen.spec.hazard:
            return Selection(Choice.UNSURE, f"trial_lobby_hazard:{seen.page}", fault=Fault.SPENDING)
        if seen.risk.level >= Risk.OFFER:
            return Selection(Choice.UNSURE, "trial_lobby_spend_risk", fault=Fault.SPENDING)
        if seen.page != "series":
            continue
        if seen.facts.get("series") != Event.TRIAL.value:
            return Selection(Choice.UNSURE, "another_series")
        if seen.risk.level != Risk.CLEAR:
            continue
        if "blue_tokens" in seen.facts or "coins" in seen.facts:
            host.gateway.purse.read(seen.facts)
        pt = layout_of_frame(seen.obs.frame).point_to_canvas((1110, 650), "right", v_anchor="bottom")
        if not host.tap(*pt):
            return Selection(Choice.UNSURE, "trial_open_list_failed")
        host.gateway.foreign_input()
        for wait_idx in range(18):
            host.clock.sleep(0.35 if wait_idx else 0.70)
            after = host.gateway.look(force_ocr=True)
            if after.page == "garage":
                return None
            if after.spec is not None and after.spec.hazard:
                return Selection(Choice.UNSURE, f"trial_list_hazard:{after.page}", fault=Fault.SPENDING)
            if after.risk.level >= Risk.OFFER:
                return Selection(Choice.UNSURE, "trial_list_spend_risk", fault=Fault.SPENDING)
        return Selection(Choice.UNSURE, "trial_garage_not_opened")
    return Selection(Choice.UNSURE, "trial_lobby_unverified")


def choose_trial_car(
    host: Any,
    league: str,
    *,
    allow_weak: bool = True,
) -> tuple[Selection, dict[str, Any]]:
    """Select the strongest eligible fuelled Trial car via ``CarPicker`` (zero Start taps)."""
    if failed := _open_trial_garage(host):
        return failed, {"phase": failed.reason}
    # Clear page ROI hint so CarPicker's initial garage card scan reads full visible car rows.
    host.observer.invalidate_cache()

    reread_roi = lambda roi: host.read_part(host.shown, roi)
    read_line = lambda roi: host.read_line(host.shown, roi)

    def swipe_canvas(start: tuple[int, int], end: tuple[int, int], duration_ms: int) -> bool:
        ctrl = getattr(getattr(host.context, "tasker", None), "controller", None)
        if ctrl is not None and getattr(ctrl, "supports_multitouch", True) is False and hasattr(ctrl, "post_swipe"):
            from ..viewport import canvas_point_to_controller

            p1 = canvas_point_to_controller(ctrl, int(start[0]), int(start[1]))
            p2 = canvas_point_to_controller(ctrl, int(end[0]), int(end[1]))
            job = ctrl.post_swipe(p1[0], p1[1], p2[0], p2[1], int(duration_ms), contact=0)
            return bool(getattr(job.wait() if hasattr(job, "wait") else job, "succeeded", False))
        return bool(touch_swipe(
            host.context, start, end, duration_ms, end_hold_ms=180, sleep=host.clock.sleep
        ))

    def origin_sighting(seen: Any) -> bool:
        return is_trial_left_origin(
            seen.obs.frame, seen.obs.evidence, reread=reread_roi, read_line=read_line
        )

    reader = TrialCardReader(host.root, player_league=league)
    scroller = GarageScrollDriver(
        host.gateway,
        host.clock,
        swipe_canvas,
        garage_pages=frozenset({"garage"}),
        origin_detector=None,
        origin_sighting_detector=origin_sighting,
        swipe_planner=trial_swipe_points,
    )
    policy = TrialCarPolicy(player_league=league, allow_weak=allow_weak)
    picker = CarPicker(
        host.gateway,
        host.clock,
        reader,
        scroller,
        policy,
        tap_fn=host.tap,
        reread_roi=reread_roi,
        read_line=read_line,
        switch_td_on=lambda: switch_detail_touchdrive_on(host),
        max_swipes=14,
    )
    res = picker.pick()
    if res.status is PickerStatus.READY and res.car is not None and res.candidate is not None:
        cand = res.candidate
        score = res.car.score or cand.score
        max_score = cand.max_score
        weak = bool(
            type(score) is int and type(max_score) is int and max_score > 0
            and score * 10 <= max_score * 9
        )
        facts = dict(
            league=league,
            max_score=max_score,
            vehicle_id=cand.vehicle_id,
            vehicle_title=cand.title,
            access="free_try" if cand.regulated else "own",
            rating=score,
            tier=cand.tier,
            weak_fallback=weak,
        )
        return Selection(Choice.READY, "selected_ready", score, facts, car=res.car), {}

    info = {"phase": res.reason, **dict(res.facts)}
    if res.status is PickerStatus.EMPTY:
        return Selection(Choice.EMPTY, res.reason or "event_no_available_car", facts=info), info
    return Selection(Choice.UNSURE, res.reason or "trial_picker_unsure", fault=res.fault, facts=info), info
