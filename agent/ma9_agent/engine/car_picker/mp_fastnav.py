'''Shortcuts for discovery only. All taps still require an independent live observation.'''
from __future__ import annotations

from collections.abc import Mapping

from ..evidence import Car
from .mp_memo_adapter import current_pick, record_owned
from .policy import canonical_car_key, candidate_keys
from .priority_selector import exact_vehicle, is_blacklisted, match_priority_rank
from .types import CarCandidate, PickerResult, PickerStatus, ScanSummary, SwipeOpenedDetail


def identity(value):
    return exact_vehicle(value).get("id") or canonical_car_key(value)


def car_key(card):
    title = getattr(card, "vehicle_title", None) or getattr(card, "title", None)
    key = identity(getattr(card, "vehicle_id", None) or title)
    if key:
        return key
    slot = getattr(card, "slot", None)
    rating = getattr(card, "rating", None) or getattr(card, "score", None)
    return (slot, getattr(card, "row", None), rating, None if slot or rating else card.box)


def plate(rows, frame):
    from ...mp_detail_match import detail_identity
    names, _ = detail_identity(rows, frame=frame)
    return "".join(text for _, _, text in sorted(names))


def conflict(expected, actual):
    if not expected or not actual:
        return False
    a, b = exact_vehicle(expected), exact_vehicle(actual)
    if a and b:
        return a["id"] != b["id"]
    return str(expected).startswith("car_") and str(actual).startswith("car_") and expected != actual


def detail_conflict(expected, seen):
    if isinstance(expected, Mapping):
        raw = expected.get("raw") or {}
        name = expected.get("vehicle_id") or expected.get("vehicle_title") or (raw.get("performance") or {}).get("model")
    else:
        name = expected.vehicle_id or expected.title
    facts = seen.facts
    actual = facts.get("vehicle_id") or facts.get("vehicle_title")
    if conflict(name, actual):
        return True
    rows = getattr(getattr(seen, "obs", None), "rows", None)
    return bool(name and rows and conflict(name, plate(rows, seen.obs.frame)))


def direct_detail(picker, seen):
    if not seen or seen.page != "detail":
        return None
    facts, policy = seen.facts, picker.policy
    if not picker._clean(seen) or any(facts.get(k) for k in ("blocked", "spend_prompt", "locked")):
        return PickerResult(PickerStatus.UNSURE, "detail_blocked")
    priorities = getattr(policy, "priority_cars", ())
    denied = (*(getattr(policy, "excluded", None) or ()), *picker.fuel_skipped, *getattr(policy, "drained_ids", ()))
    if (priorities or denied) and not (facts.get("single_car_pool") is True or getattr(policy, "single_car_pool", False) is True):
        key = identity(facts.get("vehicle_id") or facts.get("vehicle_title") or plate(seen.obs.rows, seen.obs.frame))
        if not key or key in map(identity, denied) or priorities and key != identity(priorities[0]):
            return PickerResult(PickerStatus.UNSURE, "detail_identity_mismatch")
    car = Car.of(facts)
    if type(car.fuel) is int and car.fuel == 0:
        return PickerResult(PickerStatus.EMPTY, "no_fuel", car=car)
    if (picker._can_hand_off(seen, car) and not policy.slot_order and policy.required_keys is None
            and not hasattr(policy, "detail_facts") and (not policy.min_score or
            type(car.score) is int and car.score >= policy.min_score)):
        return PickerResult(PickerStatus.READY, "selected_ready", car=car, detail_sighting=seen,
                            facts=dict(score=car.score, fuel=car.fuel, tank=car.tank, swipes=0))
    return PickerResult(PickerStatus.UNSURE, "detail_not_confirmed")


def wait_return(picker):
    from .scroll_driver import carousel_distance
    previous = None
    deadline = picker.clock.monotonic() + .8
    for _ in range(8):
        left = deadline - picker.clock.monotonic()
        if left <= 0:
            break
        picker.clock.sleep(min(.10, left))
        seen = picker.gateway.look()
        if seen.page not in picker.scroller.garage_pages or not picker._clean(seen):
            if seen.page not in picker.detail_pages:
                return
            previous = None
        elif previous is not None and carousel_distance(previous, seen.obs.frame) < 2.8:
            return
        else:
            previous = seen.obs.frame.copy()


def stable_card(before, fresh, target, read):
    from ...car_slots import stationary_with_wallet
    from ...mp_card_screen import _same_ordered_card
    if not stationary_with_wallet(before, fresh):
        return False
    if _same_ordered_card(before, fresh, target):
        return True
    return any(c.fully_visible and c.box == target.box and c.safe_target == target.safe_target and c.rating == target.rating
               and c.fuel_status == target.fuel_status and car_key(c) == car_key(target)
               for c in read(fresh)["cards"])


def observe_legacy(frame, cards, tier, scan, skipped, *, track=True, shift=None, rows=()):
    from ...screen_evidence import Evidence
    from .mp_memo_adapter import classic_tile_evidence
    from ...mp_card_screen import is_owned_filter_enabled_visual
    from ...mp_event_selection import card_warning
    active = current_pick.get()
    evidence = Evidence.for_frame(rows, frame)
    owned = active and tier is not None and is_owned_filter_enabled_visual(frame)
    page = []
    for card in cards:
        if not card.fully_visible:
            continue
        if card.fuel_status == "NO_OIL":
            skipped.add(car_key(card))
        if card.is_event_free_try:
            continue
        locked, fuel, tank = classic_tile_evidence(evidence, card)
        if locked or card_warning(frame, *card.box[:2]):
            skipped.add(car_key(card))
            if active:
                active.locked.add(car_key(card))
            continue
        if not owned or card.fuel_status not in ("HAS_OIL", "NO_OIL"):
            continue
        row = exact_vehicle(card.vehicle_id or card.vehicle_title, active.rule.root)
        if not row or row["id"] in active.locked or bool(fuel) != (card.fuel_status == "HAS_OIL"):
            continue
        ready = card.fuel_status == "HAS_OIL"
        info = scan.performance(card) if scan.catalog else {}
        c = CarCandidate(row["id"], row["title"], card.rating, info.get("max_rank"), fuel, tank,
                         card.stars_lit or None, card.stars_total or None, card.safe_target, card.box,
                         ready, False, "ready" if ready else "no_fuel", tier=tier.label)
        record_owned(c, active.rule.root)
        page.append(c)
    if page and track:
        active.columns.observe("classic:" + tier.label, page, shift=shift)


def jump_steps(distance):
    # Shorten the last step. A landing is a hint, never proof of traversing the skipped columns.
    remaining = abs(distance or 0)
    for _ in range(8):
        if remaining < 1:
            return
        wide = remaining >= 3
        yield distance < 0, wide
        remaining -= 2 if wide else 1


def probe_classic(active, host, nav, tier, scan):
    from .mp_memo_adapter import _classic_cards
    from ...mp_classic_screen import selected_league
    pool = "classic:" + tier.label
    if pool in active.jumped or selected_league(nav.frame) != tier:
        return
    distance = active.columns.distance(pool, active.rule, active.session_skip_set)
    if not distance:
        return
    active.jumped.add(pool)
    for reverse, wide in jump_steps(distance):
        delta, tab = nav.drag(reverse, wide, tier)
        if not delta or tab != tier:
            return
        page = _classic_cards(host, nav, tier, scan)
        if any(c.playable and (match_priority_rank(c, active.rule) == 0 if active.rule.ordered
               else c.score and c.max_score and 10*c.score > 9*c.max_score) for c in page):
            yield page
            return


def jump_legacy(context, capture, ocr, sleep, tier, scan):
    from ...mp_slot_search import SlotBlocked, SlotNavigator
    active = current_pick.get()
    pool = "classic:" + tier.label
    if not active or pool in active.jumped or active.rule.ordered:
        return
    distance = active.columns.distance(pool, active.rule, active.session_skip_set)
    if not distance:
        return
    active.jumped.add(pool)
    nav = SlotNavigator(context, capture, ocr, sleep, {}, 12, require_wallet=False)
    try:
        if nav.sample() != tier:
            return
        for reverse, wide in jump_steps(distance):
            delta, tab = nav.drag(reverse, wide, tier)
            if not delta or tab != tier:
                break
            cards = nav.view["cards"]
            observe_legacy(nav.frame, cards, tab, scan, active.session_skip_set, rows=nav.rows)
            if any(c.fully_visible and c.fuel_status == "HAS_OIL" and not scan.performance(c)["reason"]
                   and car_key(c) not in active.session_skip_set for c in cards):
                break
        return nav.frame
    except SlotBlocked:
        return None



def trial_page(picker, cards):
    active = current_pick.get()
    if active:
        active.columns.observe("trial:" + picker.policy.player_league, cards,
                               origin=0 if getattr(picker.reader, "last_at_origin", False) else None)
    for c in cards:
        if c.uncertain or not picker.policy._within_league(c):
            continue
        if c.reason == "no_fuel" or c.reason == "locked_or_upgrade":
            (picker.dry if c.reason == "no_fuel" else picker.blocked_skipped).update(candidate_keys(c))
            if active:
                active.session_skip_set.add(car_key(c))


def trial_target(policy, visible):
    rule = policy.rule
    allowed = [c for c in visible if not is_blacklisted(c, rule) and policy._within_league(c)]
    ready = [c for c in allowed if policy.is_eligible(c)]
    if rule.ordered:
        for idx in range(len(rule.ordered)):
            target = next((c for c in ready if match_priority_rank(c, rule) == idx), None)
            if target:
                return target
            if not any(c.reason in ("no_fuel", "locked_or_upgrade") and match_priority_rank(c, rule) == idx for c in allowed):
                break
        return None
    return max((c for c in ready if policy._preferred(c)), key=lambda c: c.score, default=None)


def trial_fast(picker, run, seen):
    active, policy = current_pick.get(), picker.policy
    pool = "trial:" + policy.player_league
    steps = None
    for n in range(min(8, picker.max_swipes) + 1):
        visible = tuple(picker._exclude(picker._visible(seen)))
        target = trial_target(policy, visible)
        if target:
            summary = ScanSummary(n, False, False, False, 0, candidates_seen=visible)
            if picker.on_page:
                picker._trial_pages.append(visible)
            if not picker._reconfirm_and_tap_card(seen, target, discovery=True):
                return PickerResult(PickerStatus.UNSURE, "car_not_ready"), seen, visible
            picker._log(run, "pick", "selected_ready", visible, summary)
            return picker._confirm_detail_landing(target, summary), seen, visible
        if not active or n == min(8, picker.max_swipes):
            break
        if steps is None:
            if pool in active.jumped:
                break
            steps = jump_steps(active.columns.distance(pool, policy.rule, active.session_skip_set))
            active.jumped.add(pool)
        step = next(steps, None)
        if not step:
            break
        reverse, wide = step
        moved = picker.scroller.seek_step("prev" if reverse else "next", wide=wide, before=seen)
        if isinstance(moved, SwipeOpenedDetail):
            return moved, seen, visible
        seen = picker.scroller.last_settled
        if not moved[0]:
            steps = iter(())
    return None, seen, visible



def obscured(frame):
    import cv2
    from ...popup_recognition import PopupObservation
    panel = PopupObservation(frame, ())
    if not panel.dimmed:
        return False
    # A uniform empty header carries no brightness evidence. The separately verified
    # saturated league underline and the modal/purchase checks still apply.
    x0, y0, x1, y1 = panel.layout.bounds_ltrb_to_canvas((25, 8, 1255, 53), "center", v_anchor="top")
    header = cv2.getRectSubPix(frame, (x1-x0, y1-y0), ((x0+x1-1)/2, (y0+y1-1)/2))
    return bool(not header.size or (header != header.min(axis=(0, 1))).any()
                or panel.close_evidence.candidate or panel.purchase_visual)



def lock_marker(reason):
    import re
    return bool(reason == "car_unavailable_in_league" or re.fullmatch(
        r"forbidden_button:(升星|解锁|需要图纸|缺少图纸|缺少钥匙|段位不可用|未解锁|STAR ?UP|UNLOCK|LOCKED|BLUEPRINT)",
        str(reason), re.I))


def detail_dry(seen, car):
    label = seen.facts.get("dry_label_visible") or seen.facts.get("start_lit")
    return car.fuel == 0 and car.tank and label is True and not seen.facts.get("price")



def wrong_classic(card, actual, model, scan):
    expected = card.vehicle_id or card.vehicle_title
    if conflict(expected, actual) or conflict(expected, model):
        return True
    if not scan.catalog or not card.vehicle_title:
        return False
    from ...mp_detail_match import performance_gate
    listed = performance_gate(scan.catalog, card.vehicle_title, card.rating).get("model")
    arrived = performance_gate(scan.catalog, actual, card.rating).get("model") or model
    return bool(listed and arrived and listed != arrived)


def skip_trial(found):
    if active := current_pick.get():
        key = car_key(found.candidate)
        active.session_skip_set.add(key)
        if found.reason == "locked_or_upgrade":
            active.locked.add(key)
