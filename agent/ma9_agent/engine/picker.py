"""Multiplayer selection with bounded recovery for rotating trial pools."""
from dataclasses import replace

from ..mp_event_pool import Event, TRIAL_TITLES
from ..mp_detail_match import detail_identity
from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND
from ..vehicle_screen import card_region
from .car_picker import TrialCardReader, canonical_car_key, is_regulated_ribbon
from .car_picker.card_reader import _BLOCKED, _card_warning_ribbon, _read_card_fuel
from .car_picker.trial_vision import _read_trial_score
from .chart import Fail, Go, Wait
from .evidence import Car, Risk
from .menu_evidence import navigation_blocked
from .mp_preview_explain import with_preview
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


class RotatingTrialReader(TrialCardReader):
    """An unlisted model needs its own readable name, regulated ribbon and maximum badge."""
    def _read_one_card(self, frame, ev, rows, box, slot, tiers, catalog, league, read_num, reread):
        card = super()._read_one_card(frame, ev, rows, box, slot, tiers, catalog, league, read_num, reread)
        if card.reason != "identity_unknown" or not card.tier:
            return card
        x, y, w, h = box
        labels = "".join(word.text for word in ev.region((x, y, x+w, y+h), 0))
        if (_BLOCKED.search(labels) or SPEND.search(labels) or PRICE_OR_CONFIRMATION.search(labels)
                or _card_warning_ribbon(frame, box)
                or not is_regulated_ribbon(frame, box, labels)
                or not any(t.text in {"最高", "MAX"} for t in ev.region(card_region(box, 370, 180, 454, 227), .9))):
            return card
        names = sorted(ev.region(card_region(box, 305, 122, 440, 174), .9), key=lambda t: (t.y, t.x))
        title = " ".join(t.text for t in names)
        key = canonical_car_key(title)
        score, bad = _read_trial_score(ev, box, None, read_num, True)
        fuel, conflict = _read_card_fuel(ev, frame, box, read_num)
        if len(key) < 4 or key.isdigit() or bad or not score or conflict or not fuel or not fuel[0]:
            return card
        return replace(card, vehicle_id="trial:"+key, title=title, score=score, max_score=score, fuel=fuel[0],
                       capacity=fuel[1], regulated=True, playable=True, uncertain=False, reason="ready")


def pick_car(memo):
    from .canvas_gestures import swipe_canvas
    from .car_picker import CarPicker, GarageScrollDriver, PickerStatus, TrialCarPolicy, is_trial_left_origin, trial_swipe_points
    from .classic_selection import switch_detail_touchdrive_on
    from .mp_flow import Choice, Selection

    host, league = getattr(memo.port, "host", None), memo.lobby["league"]
    if not memo.rejected_trial:
        if memo.series != Event.TRIAL.value or not host:
            return with_preview(memo.port.choose(league))
        if memo.lobby.get("title") in TRIAL_TITLES - {Event.TRIAL.value}:
            from .trial_selection import _open_trial_garage
            if failed := _open_trial_garage(host):
                return with_preview(failed)
        else:
            initial = memo.port.choose(league)
            if initial.choice is not Choice.UNSURE or initial.reason != "uncertain_cards_seen":
                return initial if "preview_skip_summary" in initial.facts else with_preview(initial)
    key = canonical_car_key(memo.rejected_trial)
    if not host or (memo.rejected_trial and not key) or memo.selection is not None:
        return with_preview(Selection(Choice.UNSURE, "trial_retry_unverified"))
    host.observer.invalidate_cache()
    part = lambda roi: host.read_part(host.shown, roi)
    line = lambda roi: host.read_line(host.shown, roi)
    scroll = GarageScrollDriver(
        host.gateway, host.clock, lambda a, b, ms: swipe_canvas(host, a, b, ms),
        garage_pages=frozenset({"garage"}), origin_detector=None, swipe_planner=trial_swipe_points,
        origin_sighting_detector=lambda s: is_trial_left_origin(s.obs.frame, s.obs.evidence, reread=part, read_line=line))
    picker = CarPicker(host.gateway, host.clock, RotatingTrialReader(host.root, player_league=league), scroll,
                       TrialCarPolicy(player_league=league, allow_weak=memo.port.allow_weak), tap_fn=host.tap,
                       reread_roi=part, read_line=line, switch_td_on=lambda: switch_detail_touchdrive_on(host),
                       fuel_skipped={key} if key else set(), max_swipes=14, journal=host.journal)
    result = picker.pick()
    candidate, car = result.candidate, result.car
    if result.status is not PickerStatus.READY or not candidate or not car:
        choice = Choice.EMPTY if result.status is PickerStatus.EMPTY else Choice.UNSURE
        return with_preview(Selection(choice, result.reason, facts=result.facts, fault=result.fault), result)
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
