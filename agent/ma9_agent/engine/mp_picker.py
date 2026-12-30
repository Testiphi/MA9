"""Resume a verified trial garage with all exclusions from this round."""
from ..mp_detail_match import detail_identity
from .canvas_gestures import swipe_canvas
from .car_picker import (CarPicker, GarageScrollDriver, PickerStatus, TrialCarPolicy, canonical_car_key,
                         is_trial_left_origin, trial_swipe_points)
from .evidence import Car, Risk
from .mp_preview_explain import with_preview
from .picker import RotatingTrialReader


def retry_trial(memo):
    from .classic_selection import switch_detail_touchdrive_on
    from .mp_flow import Choice, Selection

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
