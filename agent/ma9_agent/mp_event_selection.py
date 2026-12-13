"""Live list evidence and independent detail checks for the two rotating MP series."""
from __future__ import annotations

import csv
from dataclasses import dataclass
import json
import re
import unicodedata

import numpy as np

from .gauntlet_guard import Halt
from .mp_event_pool import Access, Car, Event
from .mp_event_screen import TRIAL_TIERS, only, words_in
from .vehicle_screen import normalize_vehicle_key, read_page


def catalog_for_events(root):
    with (root / "data/sources/国服_a9mmgj_top.csv").open(encoding="utf-8-sig", newline="") as f:
        limits = {(r["title"], r["class"]): int(r["score"]) for r in csv.DictReader(f)}
    cars = json.loads((root / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
    return {r["id"]: {**r, "maximum": limits[(r["title"], r["class"])]}
            for r in cars if (r["title"], r["class"]) in limits}


def current_score(text):
    """Read a complete score only. Never take the trailing star cap as a score."""
    clean = unicodedata.normalize("NFKC", str(text)).strip()
    if not re.fullmatch(r"\d[,.]?\d{3}(?:/\d[,.]?\d{3})?", clean):
        return None
    numbers = [int(n.replace(",", "").replace(".", "")) for n in clean.split("/")]
    if len(numbers) == 2 and numbers[0] > numbers[1]:
        return None
    return numbers[0] if 1000 <= numbers[0] <= 6000 else None


def _fuel(text):
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})", text)
    if match:
        cur, capacity = map(int, match.groups())
        if 0 <= cur <= capacity <= 12:
            return cur, capacity
    return None


def _fuel_evidence(rows, area, threshold, crop, read_number):
    """A second pass may fill a gap, never erase an empty tank or a conflicting read."""
    evidence = {_fuel(t) for t, _, _ in words_in(rows, area, 0) if _fuel(t)}
    if len(evidence) > 1:
        return None, True
    observed = only(evidence)
    if observed and (not observed[0] or any(_fuel(t) for t, _, _ in words_in(rows, area, threshold))):
        return observed, False
    local = _fuel(read_number(crop) or "")
    return local, bool(observed and local and observed != local)


def _lime(frame):
    b, g, r = np.moveaxis(frame, 2, 0)
    return float(((g >= 180) & (r >= 110) & (b <= 90)).mean())


def list_identity(sample, event, *, first):
    """Trial has five shield tabs. Weekend has a named leading divider and no league tabs."""
    rows, frame = sample.words, sample.frame
    if not any(t == "车辆选择" for t, _, _ in words_in(rows, (65, 65, 285, 128))):
        raise Halt("event_list_missing")
    icons = [float((frame[83:124, x-15:x+15, 2] > 110).mean()) for x in range(784, 1006, 55)]
    trial = all(v > .06 for v in icons)
    empty = all(v < .015 for v in icons)
    weekend = any(t == "周末对决" for t, _, _ in words_in(rows, (0, 351, 289, 508), .8))
    if event is Event.TRIAL:
        if not trial or weekend:
            raise Halt("wrong_event_list")
    elif not empty or (first and not weekend):
        raise Halt("wrong_event_list")
    return weekend


@dataclass(frozen=True)
class Listing:
    vehicle_id: str
    title: str
    grade: str
    maximum: int
    score: int
    fuel: int
    capacity: int
    box: tuple[int, int, int, int]
    fixed: bool

    @property
    def point(self):
        x, y, _, _ = self.box
        return x + 144, y + 125

    def same(self, other):
        return bool(other and self.vehicle_id == other.vehicle_id and self.score == other.score
                    and (self.fuel, self.capacity, self.fixed) == (other.fuel, other.capacity, other.fixed))


def _blocked_label(text):
    return re.search(r"升星|升级|解锁|锁定|未拥有|尚未获得|钥匙|购买|补充|加油|补油|门票|不可用|缺少|广告", text)


def card_warning(frame, x, y):
    """Veto the solid lime unlock or yellow star-up ribbon even with missing OCR.

    Normal gold cards have a gradient and the regulated-car ribbon is orange.
    Colour can only exclude a card, it can never make it playable.
    """
    b, g, r = np.moveaxis(frame[y+3:y+25, x+8:x+191], 2, 0)
    return ((b < 44) & (g > 174) & (r > 160)).mean() > .55


def survey_page(sample, lobby, catalog, read_number, check):
    """Only inspect complete, identified, fuelled cards. A listing is not launch authority."""
    f, rows = sample.frame, sample.words
    records = read_page(f, rows, list(catalog.values()))
    if not records:
        raise Halt("no_complete_cards")
    badges = [(bx, t) for t, bx, _ in words_in(rows, (0, 369, 1280, 437), .72) if t in TRIAL_TIERS]
    result = []
    for rec in records:
        check()
        x, y, w, h = rec["card"]
        v = rec["vehicle"]
        item = dict(box=rec["card"], title=v["title"] if v else None, reason=None)
        if v:
            item.update(vehicle_id=v["id"], grade=catalog[v["id"]]["class"],
                        identity_confidence=v["confidence"])
        labels = "".join(t for t, _, _ in words_in(rows, (x, y, x+w, y+h), 0))
        if not v or v["confidence"] < .87:
            item["reason"] = "identity_unknown"
        elif _blocked_label(labels) or card_warning(f, x, y):
            item["reason"] = "locked_or_upgrade"
        elif _lime(f[y+190:y+212, x+12:x+71]) < .43:
            item["reason"] = "no_fuel_indicator"
        elif lobby.event is Event.TRIAL and lobby.league in TRIAL_TIERS and any(
                bx < x and TRIAL_TIERS.index(t) > TRIAL_TIERS.index(lobby.league) for bx, t in badges):
            item["reason"] = "higher_league"
        if item["reason"]:
            result.append((item, None))
            continue
        car = catalog[v["id"]]
        fuel, conflict = _fuel_evidence(rows, (x+6, y+177, x+97, y+224), .7,
                                        (x+30, y+183, 45, 35), read_number)
        if conflict or not fuel or not fuel[0]:
            item.update(reason="conflicting_fuel" if conflict else "fuel_unverified", fuel=fuel)
            result.append((item, None))
            continue
        values = {current_score(t) for t, _, _ in words_in(rows, (x+10, y+28, x+201, y+86), .8)
                  if current_score(t)}
        score = only(values) if values else current_score(read_number((x+24, y+34, 69, 31)))
        if len(values) > 1:
            item["reason"] = "conflicting_score"
        elif score is None or score > car["maximum"]:
            item["reason"] = "score_unverified"
        item.update(score=score, fuel=fuel, maximum=car["maximum"], fixed="规定车辆" in labels)
        listing = None if item["reason"] else Listing(
            car["id"], car["title"], car["class"], car["maximum"], score,
            *fuel, tuple(rec["card"]), "规定车辆" in labels)
        result.append((item, listing))
    return result


def detail_car(sample, listing, read_number):
    """Require the detail's exact identity, affirmative PLAY, TouchDrive and live fuel."""
    from .mp_runtime import detail_identity, read_mp_detail_status
    rows, f = sample.words, sample.frame
    detail = read_mp_detail_status(f, rows, require_verified_fuel=True)
    button = list(words_in(rows, (956, 589, 1260, 703), 0))
    if (detail.blocked_reason or any(_blocked_label(t) for t, _, _ in button)
            or any(t in TRIAL_TIERS for t, _, _ in button)):
        raise Halt("event_car_unavailable")
    if (not detail.play_button_lit or detail.touchdrive_on is not True
            or [t for t, _, _ in button if t != "开始"]
            or [t for t, _, _ in words_in(rows, (1000, 611, 1210, 691), .9)] != ["开始"]):
        return None
    names, _ = detail_identity(rows)
    if normalize_vehicle_key(" ".join(t for _, _, t in sorted(names))) != normalize_vehicle_key(listing.title):
        return None
    if not any(t.upper() == "TOUCHDRIVE" for t, _, _ in words_in(rows, (780, 590, 970, 649), .78)):
        return None
    grades = {t for t, _, _ in words_in(rows, (1036, 101, 1091, 164), .65) if t in tuple("DCBASR")}
    if grades and grades != {listing.grade}:
        raise Halt("event_grade_changed")
    scores = {current_score(t) for t, _, _ in words_in(rows, (812, 125, 1037, 163), .75)
              if current_score(t)}
    if len(scores) > 1:
        raise Halt("event_score_conflict")
    score = only(scores) or current_score(read_number((843, 125, 192, 33)))
    if not score:
        return None
    if score != listing.score or not 0 < score <= listing.maximum:
        raise Halt("event_score_changed")
    fuel, conflict = _fuel_evidence(rows, (475, 638, 692, 693), .65,
                                    (515, 642, 65, 38), read_number)
    if conflict:
        raise Halt("event_fuel_conflict")
    if fuel is None:
        return None
    if not fuel[0] or fuel != (listing.fuel, listing.capacity):
        raise Halt("event_fuel_changed")
    tags = [t for t, _, _ in words_in(rows, (65, 502, 403, 553), .82)]
    if tags == ["免费试驾"]:
        access = Access.FREE
    elif tags == ["规定车辆"]:
        access = Access.REGULATED
    elif (not tags and not listing.fixed
          and any(t == "升级" for t, _, _ in words_in(rows, (58, 602, 295, 693)))
          and not (f[516:536, 108:340, 2] > 180).mean() > .45):
        access = Access.OWNED
    else:
        return None
    return Car(listing.vehicle_id, listing.title, "", listing.grade, score, listing.maximum,
               access, fuel[0], True, True)
