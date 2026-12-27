"""Read a ranking hunt's prescribed car when the game opens detail without a garage.

This observer makes no inputs. A successful selection still has to pass the
ordinary ticket, refill (if requested), launch, and final dispatch checks.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
import re

from .. import daily_event_screen as screen
from ..mp_detail_match import Nameplate
from ..screen_evidence import only
from ..vehicle_screen import normalize_vehicle_key, score_parts
from ..viewport import action_layout, capture_overlay
from .car_picker import CarCandidate, PickerResult, PickerStatus
from .chart import Fail, Run, Wait
from .evidence import Car, Observation, Risk, Sighting
from .purse import balance_of
from .recovery import Fault


@dataclass(frozen=True)
class _Plate:
    make: str
    model: str
    spans: tuple[tuple[int, int], ...]
    box: tuple[int, int, int, int]
    cap: int | None


def _visible(frame, word):
    """Require actual light name strip and dark print under a located OCR word."""
    x, y = word.point
    w, h = round(word.width*.43), round(word.height*.32)
    if w < 6 or h < 3 or word.score < .90:
        return False
    if overlay := capture_overlay(frame):
        l, t, r, b = overlay
        if (l < word.x+word.width/2 and r > word.x-word.width/2
                and t < word.y+word.height/2 and b > word.y-word.height/2):
            return False
    ink = frame[y-h:y+h, x-w:x+w]
    return bool(ink.size and (ink.min(axis=2) > 162).mean() >= .28 and (ink.max(axis=2) < 95).mean() >= .08)


def _name_spans(model, parts, vehicles, title):
    """Retain only literal model fragments. No fuzzy substitutions, reconstructed glyphs or rating matches."""
    pieces = [normalize_vehicle_key(word.text) for word in parts]
    if not all(pieces):
        return ()
    if len(parts) == 2:
        a, b = parts
        if abs(a.y-b.y) > 6:
            return ()
        if b.x-a.x-(a.width+b.width)/2 <= min(a.height, b.height)*.65:
            pieces = ["".join(pieces)]
        elif not (model.endswith(pieces[0]) and model.startswith(pieces[1])):
            return ()  # scrolling wrap shows the tail at the left, head at the right
    spans = []
    for piece in pieces:
        if model.count(piece) != 1:
            return ()
        if piece != model:
            if len(piece) < (4 if len(pieces) == 2 else 8):
                return ()
            if len(pieces) == 1 and only(v["title"] for v in vehicles if piece in screen.vehicle_key(v["title"])) != title:
                return ()
        start = model.index(piece)
        spans.append((start, start+len(piece)))
    return tuple(spans)


def _plate(obs, car, vehicle, vehicles, layout):
    nameplate = Nameplate.read(obs.rows, frame=obs.frame)
    if nameplate.conflict or nameplate.rating != car.score:
        return None
    # The ticket recovery timer sits below this field on tablets.
    score_area = layout.bounds_ltrb_to_canvas((840, 108, 1050, 175), "right", v_anchor="top")
    score = only(w for w in obs.evidence.region(score_area, 0) if re.search(r"\d", w.text))
    rating = score_parts(score.text) if score and score.score >= .94 else ()
    if not rating or rating[0] != car.score:
        return None
    top, bottom = screen.title_rows(obs.rows, layout)
    make = only(obs.evidence.region(top, 0))
    parts = sorted(obs.evidence.region(bottom, 0), key=lambda word: word.x)
    if (not make or not 1 <= len(parts) <= 2 or len(nameplate.names) != len(parts)+1
            or any(not _visible(obs.frame, word) for word in (make, *parts))
            or any(re.search(r"[\u3400-\u9fff?]", word.text) for word in (make, *parts))
            or any(not 15 <= word.y-make.y <= 40 for word in parts)):
        return None
    title = vehicle["title"]
    brand = normalize_vehicle_key(make.text)
    if not brand or not any(normalize_vehicle_key(title[:i]) == brand for i, c in enumerate(title) if c == " "):
        return None
    model = screen.vehicle_key(title)[len(brand):]
    spans = _name_spans(model, parts, vehicles, title)
    if not spans:
        return None
    x = round(min(w.x-w.width/2 for w in (make, *parts)))
    y = round(make.y-make.height/2)
    right = round(max(w.x+w.width/2 for w in (make, *parts)))
    base = round(max(w.y+w.height/2 for w in parts))
    return _Plate(brand, model, spans, (x, y, right-x, base-y), rating[1] if len(rating) == 2 else None)


def _resources(run, now):
    memo, facts = run.memo, now.facts
    cost, tickets = facts.get("price"), facts.get("tickets")
    if cost is None or type(tickets) is not int or type(memo.tickets_before) is not int:
        return Wait("rank_ticket_meter_unreadable")
    if (type(cost) is not int or type(memo.ticket_cost) is not int or cost not in (1, 2)
            or cost != memo.ticket_cost or facts.get("zero_ticket_verified")):
        return Fail(Fault.SPENDING, "rank_ticket_cost_changed")
    if not 0 <= memo.tickets_before <= tickets <= min(10, memo.tickets_before+1):
        return Fail(Fault.LOST, "rank_ticket_count_changed")
    wallet = balance_of(facts)
    known = run.purse.known
    if run.purse.has_steady:
        run.purse.read(facts)  # Let a confirmed drop raise the ordinary wallet fault.
    if wallet is None or known != wallet:
        return Wait("rank_detail_wallet_unconfirmed")
    if tickets < cost:
        req = memo.refill_request
        if (not req or memo.preview or memo.refill_attempted or req.event != "hunt_rank"
                or req.identity != memo.car_title or req.cost != cost or req.tickets != tickets
                or req.session != run.purse.session or req.balance != wallet
                or not callable(getattr(req.service, "refill", None))
                or req.service is not getattr(memo.port, "ticket_refiller", None)):
            return Fail(Fault.SPENDING, "rank_refill_unconfirmed")
    elif "票券发车" not in now.read.controls:
        return Wait("rank_ticket_control_unready")
    return None


class HuntRankDetail:
    """One hub visit. Only two adjacent, fresh and consistent details can authorize a selection."""

    def __init__(self):
        self._previous = None

    def observe(self, run: Run, now: Sighting) -> PickerResult | Wait | Fail:
        memo, obs = run.memo, now.obs
        previous, self._previous = self._previous, None
        if (not memo.hub_seen or not memo.car_title or memo.event_identity != memo.car_title
                or run.launched or run.race is not None or run.permit is not None
                or run.inputs < 1 or not isfinite(run.last_input_at)):
            return Fail(Fault.LOST, "rank_hub_unconfirmed")
        if (now.page != "detail" or not now.complete or now.read.provisional or obs.ocr_reused
                or obs.reused_from is not None or obs.at <= run.last_input_at or obs.seq < 1):
            return Wait("rank_detail_stale")
        if (now.raw.level is not Risk.CLEAR or now.risk.level is not Risk.CLEAR
                or now.spec is not None and (now.spec.modal or now.spec.hazard)):
            return Fail(Fault.SPENDING, "rank_detail_risk")
        if now.facts.get("blocked") or now.facts.get("pulse"):
            return Wait("rank_detail_blocked")
        if issue := _resources(run, now):
            return issue
        car = Car.of(now.facts)
        if (not all(type(v) is int for v in (car.fuel, car.tank, car.score))
                or not 0 < car.fuel <= car.tank or car.score <= 0 or not car.figures or len(car.figures) != 4
                or not all(isinstance(value, str) and re.fullmatch(r"\d{1,3}(?:\.\d{1,2})?", value) for value in car.figures)
                or now.facts.get("touchdrive") is not True or now.facts.get("playable") is not True):
            return Wait("rank_car_unready")
        vehicles = getattr(memo.port, "_vehicles", ())
        vehicle = only(v for v in vehicles if screen.vehicle_key(v["title"]) == screen.vehicle_key(memo.car_title))
        if (not vehicle or not vehicle.get("id")
                or (memo.target_car and screen.vehicle_key(memo.target_car) != screen.vehicle_key(memo.car_title))):
            return Fail(Fault.LOST, "rank_car_not_unique")
        layout = action_layout(obs.frame)
        plate = layout and _plate(obs, car, vehicle, vehicles, layout)
        if not plate:
            return Wait("rank_name_unconfirmed")
        stamp = (run.purse.session, run.state_visits, run.inputs, run.last_input_at, layout,
                 memo.event_identity, vehicle["id"], car, plate.make, plate.model, plate.cap,
                 now.facts["price"], now.facts["tickets"], balance_of(now.facts))
        timing = Observation(obs.seq, obs.at, done=obs.done, ocr_done=obs.ocr_done)
        self._previous = timing, stamp, plate.spans
        if (previous is None or previous[1] != stamp or obs.seq != previous[0].seq+1
                or obs.at <= previous[0].at or obs.apart(previous[0])):
            return Wait("rank_detail_pair")
        if not screen.ScrollingTitle._covered(previous[2] + plate.spans, 0, len(plate.model)):
            return Wait("rank_title_scrolling")
        # Coordinates describe the verified label only; this result has no garage action.
        x, y, w, h = plate.box
        candidate = CarCandidate(vehicle["id"], vehicle["title"], car.score, plate.cap, car.fuel, car.tank,
                                 None, None, (x+w//2, y+h//2), plate.box, True, False, "rank_detail")
        return PickerResult(PickerStatus.READY, "rank_detail_confirmed", car=car, candidate=candidate,
                            facts=dict(vehicle_id=candidate.vehicle_id, vehicle_title=candidate.title,
                                       score=car.score, fuel=car.fuel, tank=car.tank, swipes=0))
