"""Bounded trial recovery using the standard garage reader, policy and tap checks."""
from dataclasses import replace

from .chart import Fail, Go, Wait
from .menu_evidence import navigation_blocked
from .recovery import Fault


def resume_trial(approach):
    """Only an intentional detail return may bypass navigation to the introduction."""
    def garage(run, now):
        memo = run.memo
        if not getattr(memo, "rejected_trial", None):
            return approach.on["garage"](run, now)
        if run.launched or run.permit or memo.selection is not None:
            return Fail(Fault.LOST, "unexpected_trial_return")
        if navigation_blocked(now):
            return Fail(Fault.SPENDING, "trial_garage_risk")
        if not now.facts.get("trial_garage"):
            return Wait("confirm_trial_garage")
        return Go("choose")

    return replace(approach, on=dict(approach.on, garage=garage), exits=approach.exits | {"choose"})


def retry_trial(memo):
    from .canvas_gestures import swipe_canvas
    from .car_picker import (CarPicker, GarageScrollDriver, PickerStatus, TrialCardReader, TrialCarPolicy,
                             canonical_car_key, is_trial_left_origin, trial_swipe_points)
    from .classic_selection import switch_detail_touchdrive_on
    from .mp_flow import Choice, Selection

    host, league = getattr(memo.port, "host", None), memo.lobby["league"]
    key = canonical_car_key(memo.rejected_trial)
    if not host or not key or memo.selection is not None:
        return Selection(Choice.UNSURE, "trial_retry_unverified")
    host.observer.invalidate_cache()
    part = lambda roi: host.read_part(host.shown, roi)
    line = lambda roi: host.read_line(host.shown, roi)
    scroll = GarageScrollDriver(
        host.gateway, host.clock, lambda a, b, ms: swipe_canvas(host, a, b, ms),
        garage_pages=frozenset({"garage"}), origin_detector=None, swipe_planner=trial_swipe_points,
        origin_sighting_detector=lambda s: is_trial_left_origin(s.obs.frame, s.obs.evidence, reread=part, read_line=line))
    picker = CarPicker(host.gateway, host.clock, TrialCardReader(host.root, player_league=league), scroll,
                       TrialCarPolicy(player_league=league, allow_weak=memo.port.allow_weak), tap_fn=host.tap,
                       reread_roi=part, read_line=line, switch_td_on=lambda: switch_detail_touchdrive_on(host),
                       fuel_skipped={key}, max_swipes=14, journal=host.journal)
    result = picker.pick()
    candidate, car = result.candidate, result.car
    if result.status is not PickerStatus.READY or not candidate or not car:
        choice = Choice.EMPTY if result.status is PickerStatus.EMPTY else Choice.UNSURE
        return Selection(choice, result.reason, facts=result.facts, fault=result.fault)
    facts = dict(result.facts, league=league, max_score=candidate.max_score, rating=car.score,
                 access="free_try" if candidate.regulated else "own",
                 weak_fallback=car.score * 10 <= candidate.max_score * 9)
    return Selection(Choice.READY, "selected_ready", car.score, facts, car=car)
