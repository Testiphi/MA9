"""Dispatch multiplayer selection and resume a verified trial list with round exclusions."""
from os import PathLike
from typing import Mapping

from ..mp_event_pool import Event
from ..mp_detail_match import detail_identity
from .canvas_gestures import swipe_canvas
from .car_picker import (CarPicker, GarageScrollDriver, PickerStatus, TrialCarPolicy, canonical_car_key,
                         is_trial_left_origin, trial_swipe_points)
from .evidence import Car, Risk
from .mp_flow_helpers import Choice, Selection
from .mp_pages import CLASSIC
from .mp_preview_explain import with_preview
from .picker import RotatingTrialReader


def retry_trial(memo):
    from .classic_selection import switch_detail_touchdrive_on

    host, league = getattr(memo.port, "host", None), memo.lobby["league"]
    if not host or memo.selection is not None:
        return with_preview(Selection(Choice.UNSURE, "trial_retry_unverified"))

    def dry_on_arrival(card, seen):
        if (seen.page == "detail" and seen.complete and not seen.obs.ocr_reused and host.gateway.tracker.streak >= 3
                and seen.risk.level == Risk.CLEAR and not seen.facts.get("blocked") and not seen.facts.get("price")
                and Car.of(seen.facts)[1:] == (card.score, card.capacity, 0) and canonical_car_key(card.vehicle_id)):
            memo.rejected_trial[canonical_car_key(card.vehicle_id)] = True
            return "skip"

    host.observer.invalidate_cache()
    part = lambda roi: host.read_part(host.shown, roi)
    line = lambda roi: host.read_line(host.shown, roi)
    scroll = GarageScrollDriver(
        host.gateway, host.clock, lambda a, b, ms: swipe_canvas(host, a, b, ms),
        garage_pages=frozenset({"garage"}), origin_detector=None, swipe_planner=trial_swipe_points,
        origin_sighting_detector=lambda s: is_trial_left_origin(s.obs.frame, s.obs.evidence, reread=part, read_line=line))
    result = CarPicker(host.gateway, host.clock, RotatingTrialReader(host.root, player_league=league), scroll,
                       TrialCarPolicy(league, memo.port.allow_weak), tap_fn=host.tap, reread_roi=part, read_line=line,
                       switch_td_on=lambda: switch_detail_touchdrive_on(host), fuel_skipped=set(memo.rejected_trial),
                       fuel_popup=dry_on_arrival, max_swipes=14, journal=host.journal).pick()
    if result.status is PickerStatus.EMPTY:
        drained = {"fuel_temporarily_skipped", "no_fuel", "higher_league"}
        if not all(memo.rejected_trial.values()) or any(c.reason not in drained for c in result.summary.candidates_seen):
            return with_preview(Selection(Choice.UNSURE, "trial_exhaustion_unverified"), result)
        return with_preview(Selection(Choice.EMPTY, result.reason, facts=result.facts), result)
    candidate, car = result.candidate, result.car
    if result.status is not PickerStatus.READY or not candidate or not car:
        return with_preview(Selection(Choice.UNSURE, result.reason, facts=result.facts, fault=result.fault), result)
    if candidate.vehicle_id.startswith("trial:"):
        seen = host.gateway.look(force_ocr=True, force_full=True)
        names, _ = detail_identity(seen.obs.rows, frame=seen.obs.frame)
        if (seen.page != "detail" or seen.raw.level != Risk.CLEAR or "免费试驾" not in seen.obs.text
                or seen.facts.get("price") or seen.facts.get("score") != candidate.score or Car.of(seen.facts).doubt(car)
                or canonical_car_key(" ".join(t for _, _, t in sorted(names))) != canonical_car_key(candidate.title)):
            return with_preview(Selection(Choice.UNSURE, "trial_detail_unverified"), result)
    facts = dict(result.facts, league=league, max_score=candidate.max_score, rating=car.score,
                 access="free_try" if candidate.regulated else "own",
                 weak_fallback=car.score * 10 <= candidate.max_score * 9)
    return with_preview(Selection(Choice.READY, "selected_ready", car.score, facts, car=car), result)


def _host_path(host, name):
    value = getattr(host, name, None)
    return value if isinstance(value, (str, PathLike)) else None


def dispatch_pick(run, memo, active, pick_car, retry_trial):
    from .car_picker.priority_selector import LEAGUES, is_blacklisted, match_priority_rank, priority_rule, trial_context
    from .trial_selection import choose_classic_with_memo, wait_for_selected
    port, league = memo.port, memo.lobby["league"]
    host = getattr(port, "host", None)
    options = getattr(port, "selection_options", None) or getattr(port, "options", None)
    explicit = options.get("car_priority_overrides") if isinstance(options, Mapping) else None
    if host and (memo.series == Event.TRIAL.value or
                 memo.series == CLASSIC and league in LEAGUES and isinstance(getattr(port, "_strategy", None), dict)):
        trial = memo.series == Event.TRIAL.value
        rule = priority_rule("mp2_trial" if trial else "mp1", "" if trial else league, explicit,
                             data_dir=_host_path(host, "data_root"), root=_host_path(host, "root"))
        active.rule = rule
        if not trial:
            return choose_classic_with_memo(memo, rule, lambda msg: run.log("choice", message=msg))
        token = trial_context.set(rule)
        try:
            picked = retry_trial(memo) if memo.rejected_trial else pick_car(memo)
            dry = [k for k, confirmed in memo.rejected_trial.items() if confirmed
                   and match_priority_rank(k, rule) is not None and not is_blacklisted(k, rule)]
            if ((picked.reason == "wait_selected" and not picked.facts.get("availability")) or
                    (dry and rule.empty_fuel_behavior == "wait_selected" and picked.reason == "trial_exhaustion_unverified")):
                if memo.rejected_trial and not dry:
                    return Selection(Choice.UNSURE, "trial_exhaustion_unverified")
                waiting = wait_for_selected(True, dry)
                port.last_error_facts = dict(waiting.facts)
                return waiting
            return picked
        finally:
            trial_context.reset(token)
    return retry_trial(memo) if memo.rejected_trial else pick_car(memo)
