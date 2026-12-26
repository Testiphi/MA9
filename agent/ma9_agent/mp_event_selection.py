"""Live list evidence and independent detail checks for the two rotating MP series."""
from __future__ import annotations

import csv
from dataclasses import dataclass
import json
import re

import cv2
import numpy as np

from .currency_guard import is_forbidden_purchase_visual
from .gauntlet_guard import Halt
from .popup_vision import is_modal_top_bar_dimmed, find_modal_pink_close_x
from .screen_risk import risk_words
from .mp_event_pool import Access, Car, Event
from .mp_event_screen import TRIAL_TIERS
from .screen_evidence import Evidence, only, words_in
from .vehicle_screen import card_patch, card_region, card_roi, detect_cards, read_page
from .viewport import action_layout, layout_of_frame
from .vehicle_screen import current_score
from .vision import changed_fraction


def catalog_for_events(root):
    from .mp_car_selection import _cn_rank_catalog_path
    with _cn_rank_catalog_path(root).open(encoding="utf-8-sig", newline="") as f:
        limits = {(r["title"], r["class"]): int(r["score"]) for r in csv.DictReader(f)}
    cars = json.loads((root / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
    return {r["id"]: {**r, "maximum": limits[(r["title"], r["class"])]}
            for r in cars if (r["title"], r["class"]) in limits}


@dataclass(frozen=True)
class ListObservation:
    """Proof of the non-interactive regions of an unobscured vehicle list."""

    cards: tuple
    emblem: tuple
    confidence: float

    @classmethod
    def unresolved(cls, sample, event):
        """Return a passive-only observation for ambiguous punctuation on artwork.

        A risk phrase, amount, control, modal, partial card or missing balance
        can never qualify. Never remove the token or act on this observation.
        """
        cues = risk_words(sample.words)
        if len(cues) != 1 or cues[0] not in ("¥", "$", "€", "£"):
            return None
        rows, frame = Evidence.for_frame(sample.words, sample.frame), sample.frame
        if (not sample.blue or sample.coins is None or is_forbidden_purchase_visual(frame)
                or find_modal_pink_close_x(frame) or is_modal_top_bar_dimmed(frame)
                or re.search("取消|确认|确定|价格|出售|解锁车辆|CANCEL|CONFIRM|PRICE", rows.all_text)):
            return None
        if not rows.unique((65, 103, 440, 149), {"选择参与此赛事的车辆。"}, .90):
            return None
        list_identity(sample, event, first=False)
        glyph = only(w for w in rows.words if w.text == cues[0])
        if not glyph or glyph.score >= .5 or max(glyph.width, glyph.height) > 26:
            return None
        cards = tuple(detect_cards(frame))
        if len(cards) < 2:
            return None
        box = only(box for box in cards if glyph.inside((box[0]+314, box[1]+12, box[0]+356, box[1]+56)))
        if not box:
            return None
        x, y, _, _ = box
        if any(w != glyph for w in rows.region((x+246, y, x+395, y+92), 0)):
            return None
        if not any(w.text.isascii() and any(c.isalpha() for c in w.text)
                   for w in rows.region((x+299, y+116, x+443, y+172), .90)):
            return None
        return cls(cards, (x+309, y+10, 52, 52), round(glyph.score, 3))

    def same_artwork(self, frame, other):
        if not self.emblem or self.cards != tuple(detect_cards(other)):
            return False
        x, y, w, h = self.emblem
        delta = cv2.absdiff(frame, other)
        return (delta[y:y+h, x:x+w].mean() < 8
                and (delta[75:662].mean(axis=2) > 35).mean() < .02)


def _fuel(text):
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})", text)
    if match:
        cur, capacity = map(int, match.groups())
        if 0 <= cur <= capacity <= 12:
            return cur, capacity
    return None


def _numeric_field(rows, area, threshold, crop, read_number, parse):
    """A narrow read may fill an absence, never erase a contradictory observation."""
    rows = Evidence.read(rows)
    values = {parse(w.text) for w in rows.region(area, 0)} - {None}
    if len(values) > 1:
        return None, True
    observed = only(values)
    if observed is not None and any(parse(w.text) == observed for w in rows.region(area, threshold)):
        return observed, False
    local = parse(read_number(crop) or "")
    return local, observed is not None and local is not None and observed != local


def _fuel_evidence(rows, area, threshold, crop, read_number):
    # An empty reading is always a veto, even if a second pass would find more.
    seen = {_fuel(t) for t, _, _ in words_in(rows, area, 0)} - {None}
    if len(seen) == 1 and not only(seen)[0]:
        return only(seen), False
    return _numeric_field(rows, area, threshold, crop, read_number, _fuel)


def _confirmed_empty_tank(rows, box, read_number):
    """An unlit gauge or faint zero vetoes selection, but cannot by itself prove an empty tank."""
    area = card_region(box, 6, 177, 97, 224)
    values = {_fuel(text) for text, _, _ in words_in(rows, area, 0)} - {None}
    if len(values) != 1:
        return None
    pair = only(values)
    if pair[0] or not pair[1] or not any(_fuel(t) == pair for t, _, _ in words_in(rows, area, .7)):
        return None
    return pair if _fuel(read_number(card_roi(box, 30, 183, 45, 35)) or "") == pair else None


def _lime(frame):
    b, g, r = np.moveaxis(frame, 2, 0)
    return float(((g >= 180) & (r >= 110) & (b <= 90)).mean())


def list_identity(sample, event, *, first):
    """Trial has five shield tabs. Weekend has a named leading divider and no league tabs."""
    rows, frame = Evidence.for_frame(sample.words, sample.frame), sample.frame
    layout = layout_of_frame(frame)
    if not any(t == "车辆选择" for t, _, _ in words_in(rows, layout.bounds_ltrb_to_canvas((65, 65, 310, 172) if layout.is_ultrawide else (65, 65, 285, 128), "left"))):
        raise Halt("event_list_missing")
    centers = [round(layout.x_to_canvas(x, "center")) for x in range(784, 1006, 55)]
    icons = [float((frame[83:124, x-15:x+15, 2] > 110).mean()) for x in centers]
    trial = all(v > .06 for v in icons)
    empty = all(v < .015 for v in icons)
    dividers = [x for t, x, _ in words_in(rows, layout.bounds_ltrb_to_canvas((0, 351, 289, 508), "left", v_anchor="center"), .8) if t == "周末对决"]
    if len(dividers) > 1:
        raise Halt("wrong_event_list")
    weekend = bool(dividers)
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
        return card_roi(self.box, 144, 125, 0, 0)[:2]

    def same(self, other):
        return bool(other and self.vehicle_id == other.vehicle_id and self.score == other.score
                    and (self.fuel, self.capacity, self.fixed) == (other.fuel, other.capacity, other.fixed))


def _blocked_label(text):
    return re.search(r"升星|升级|解锁|锁定|未拥有|尚未获得|钥匙|购买|补充|加油|补油|门票|不可用|缺少|广告", text)


def card_warning(frame, x, y, height=227):
    """Veto the solid lime unlock or yellow star-up ribbon even with missing OCR.

    Normal gold cards have a gradient and the regulated-car ribbon is orange.
    Colour can only exclude a card, it can never make it playable.
    """
    b, g, r = np.moveaxis(card_patch(frame, (x, y, 0, height), 8, 3, 183, 22), 2, 0)
    return ((b < 44) & (g > 174) & (r > 160)).mean() > .55


def _read_shield_line(frame, x, dy, read_line, proof=None):
    """Locate the white two-character line, excluding the crest, stars and pistons."""
    if frame is None or not read_line or not action_layout(frame):
        return None
    left, top = x-95, 394+dy
    patch = frame[top:top+27, left:left+51, :3]
    if patch.shape != (27, 51, 3):
        return None
    ink = patch.min(axis=2) > 145
    ys, xs = np.where(ink)
    if not 85 <= len(xs) <= 340:
        return None
    w, h = int(np.ptp(xs))+1, int(np.ptp(ys))+1
    if (not 26 <= w <= 39 or not 14 <= h <= 20 or xs.min() < 4 or ys.min() < 2
            or xs.max()+4 >= 51 or ys.max()+2 >= 27 or abs(xs.min()+xs.max()-50) > 6):
        return None
    # A detector can split or join the glyphs. Two reads with different
    # padding must agree exactly, independent of a subsequent fresh frame.
    x0, y0 = left+int(xs.min()), top+int(ys.min())
    regions = ((x0-4, y0-2, w+7, h+4), (x0-5, y0-3, w+8, h+5))
    values = []
    for roi in regions:
        lines = read_line(roi)
        if risk_words(lines):
            raise Halt("event_region_risk")
        label = lines[0].get("text") if len(lines) == 1 else None
        conf = lines[0].get("confidence", 0) if len(lines) == 1 else 0
        if proof is not None:
            proof.setdefault("ink", []).append([label if label in TRIAL_TIERS else None, round(conf, 3)])
        if label not in TRIAL_TIERS or conf < .93:
            return None
        values.append(label)
    return values[0] if values[0] == values[1] else None


def _column_tier(rows, x, reread, *, frame=None, read_line=None, proof=None):
    """Bind the shield directly to its column. A gap or conflict cannot grant access."""
    if x < 117:
        return None
    dy = layout_of_frame(frame).extra_height // 2
    area = (x-117, 384+dy, x-21, 428+dy)

    def levels(evidence):
        return {w.text for w in evidence.region(area, 0) if w.text in TRIAL_TIERS}

    seen = levels(rows)
    if proof is not None:
        proof["full"] = sorted(seen)
    if len(seen) > 1:
        return None
    badge = only(w.text for w in rows.region(area, .85) if w.text in TRIAL_TIERS)
    if badge or not reread:
        return badge
    # Keep the crest and dotted separator out of the two-character label.
    crop = (x-105, 388+dy, 72, 38) if dy > 5 else (x-117, 391+dy, 96, 30)
    region = reread(crop)
    if risk_words(region):
        raise Halt("event_region_risk")
    local = Evidence.for_frame(region, frame)
    observed = seen | levels(local)
    if proof is not None:
        proof["crop"] = sorted(levels(local))
    if len(observed) > 1:
        return None
    badge = only(w.text for w in local.region(area, .90) if w.text in TRIAL_TIERS)
    if badge:
        return badge
    # Never infer a tier from column order or turn a weak label into authority.
    direct = _read_shield_line(frame, x, dy, read_line, proof)
    return direct if direct and (not observed or observed == {direct}) else None


def series_origin(sample, event, *, numbered=False, reread=None, read_line=None, proof=None):
    """Require the first complete column's own tier marker, not a player's current tier."""
    from .car_slots import series_head_x
    weekend = list_identity(sample, event, first=False)
    if event is Event.WEEKEND and (not weekend or not numbered):
        return weekend
    boxes = detect_cards(sample.frame)
    if not boxes:
        raise Halt("no_complete_cards")
    x = min(box[0] for box in boxes)
    if proof is not None:
        proof["column"] = x
    if not series_head_x(x) and (numbered or abs(x - 410) > 8):
        return False
    if event is Event.WEEKEND:
        return weekend
    tier = _column_tier(Evidence.for_frame(sample.words, sample.frame), x, reread, frame=sample.frame,
                        read_line=read_line, proof=proof)
    if proof is not None:
        proof["tier"] = tier
    return tier == TRIAL_TIERS[0]


def survey_page(sample, lobby, catalog, read_number, check, *, reread=None, read_line=None):
    """Only inspect complete, identified, fuelled cards. A listing is not launch authority."""
    f, rows = sample.frame, sample.words
    records = read_page(f, rows, list(catalog.values()), retry_ocr=reread)
    rows = Evidence.for_frame(rows, f)
    if not records:
        raise Halt("no_complete_cards")
    tiers, proofs = {}, {}
    result = []
    for rec in records:
        check()
        box = rec["card"]
        x, y, w, h = box
        v = rec["vehicle"]
        item = dict(box=rec["card"], title=v["title"] if v else None, reason=None)
        if f.shape[0] > 730:
            item["canvas_height"] = f.shape[0]
        if v:
            item.update(vehicle_id=v["id"], grade=catalog[v["id"]]["class"],
                        identity_confidence=v["confidence"])
        # A locked or empty-tank column still occupies physical slots. Read
        # its shield independently of the vehicle's eligibility.
        if lobby.event is Event.TRIAL:
            if x not in tiers:
                proofs[x] = {}
                tiers[x] = _column_tier(rows, x, reread, frame=f, read_line=read_line, proof=proofs[x])
            item["required_league"] = tiers[x]
        labels = "".join(t for t, _, _ in words_in(rows, (x, y, x+w, y+h), 0))
        if not v or v["confidence"] < .87:
            item["reason"] = "identity_unknown"
        elif _blocked_label(labels) or card_warning(f, x, y, h):
            item["reason"] = "locked_or_upgrade"
        elif _lime(card_patch(f, box, 12, 190, 59, 22)) < .43:
            item.update(reason="no_fuel_indicator", fuel=_confirmed_empty_tank(rows, box, read_number))
        elif lobby.event is Event.TRIAL:
            required = tiers[x]
            if not required or lobby.league not in TRIAL_TIERS:
                item["reason"] = "league_unverified"
                proof = proofs[x]
                item["shield_reads"] = proof
                # A detector miss can request another observation, never access.
                # Even a weak, conflicting or unreadably cropped tier remains a veto.
                if (lobby.league in TRIAL_TIERS and proof.get("full") == proof.get("crop") == []
                        and not any(label for label, _ in proof.get("ink", ()))):
                    item["shield_missing"] = True
            elif TRIAL_TIERS.index(required) > TRIAL_TIERS.index(lobby.league):
                item["reason"] = "higher_league"
        if item["reason"] and not item.get("shield_missing"):
            result.append((item, None))
            continue
        car = catalog[v["id"]]
        fuel, conflict = _fuel_evidence(rows, card_region(box, 6, 177, 97, 224), .7,
                                        card_roi(box, 30, 183, 45, 35), read_number)
        if conflict or not fuel or not fuel[0]:
            if not conflict and fuel and fuel[0] == 0:
                fuel = _confirmed_empty_tank(rows, box, read_number)
            item.update(reason="conflicting_fuel" if conflict else "fuel_unverified", fuel=fuel)
            result.append((item, None))
            continue
        score, conflict = _numeric_field(rows, card_region(box, 10, 28, 201, 86), .8,
                                         card_roi(box, 24, 34, 69, 31), read_number, current_score)
        if conflict:
            item["reason"] = "conflicting_score"
        elif score is None or score > car["maximum"]:
            item["reason"] = "score_unverified"
        item.update(score=score, fuel=fuel, maximum=car["maximum"], fixed="规定车辆" in labels)
        listing = None if item["reason"] else Listing(
            car["id"], car["title"], car["class"], car["maximum"], score,
            *fuel, tuple(rec["card"]), "规定车辆" in labels)
        result.append((item, listing))
    return result


def _score_line(frame, box):
    """Trim blank space for a single right-aligned rating. Never isolate the cap of a fraction."""
    x, y, width, height = box
    # Expand portraits shift the baseline down and slightly right. Locate
    # whole digit strokes on the panel, independently of the expected score.
    band = frame[y:y+height+20, x:x+width+12, :3]
    if not band.size:
        return box
    mask = (band.max(axis=2) >= 142).astype(np.uint8)
    components = cv2.connectedComponentsWithStats(mask)[2][1:]
    digits = sorted((l, t, l+w, t+h) for l, t, w, h, area in components.tolist()
                    if 5 <= w <= 22 and 17 <= h <= 29 and area >= 50)
    if len(digits) != 4:
        return box
    left, right = digits[0][0], digits[-1][2]
    top, bottom = min(d[1] for d in digits), max(d[3] for d in digits)
    if (not 58 <= right-left <= 92 or not width-16 <= right <= width+7 or top < 4
            or any(t-top > 3 or bottom-b > 3 for _,t,_,b in digits)):
        return box
    # A faint numerator or separator to the left must not be cropped away.
    # Leave the original full-field OCR in charge whenever the margin is not empty.
    if (band[top:bottom, :left-2].max() >= 106 or mask[top:bottom, right:right+4].any()
            or any(a[2] >= b[0] or b[0]-a[2] > 15 for a,b in zip(digits, digits[1:]))):
        return box
    return x+left-6, y+top-5, right-left+11, bottom-top+10


def detail_car(sample, listing, read_number, *, catalog=None, reread=None, evidence=None):
    """Require the detail's exact identity, affirmative PLAY, TouchDrive and live fuel."""
    from .mp_detail_match import event_title_proof, event_title_phase
    from .mp_classic_screen import read_mp_detail_status
    evidence = evidence if evidence is not None else {}
    rows, f = sample.words, sample.frame
    detail = read_mp_detail_status(f, rows, require_verified_fuel=True)
    rows = Evidence.for_frame(rows, f)
    layout = layout_of_frame(f)
    def area(box, anchor, vertical="bottom"):
        return layout.bounds_ltrb_to_canvas(box, anchor, v_anchor=vertical)

    button = list(words_in(rows, area((956, 589, 1260, 703), "right"), 0))
    evidence.update(lit=detail.play_button_lit, td=detail.touchdrive_on, stage="controls")
    if detail.blocked_reason == "conflicting_fuel":
        raise Halt("event_fuel_conflict")
    if (detail.blocked_reason or any(_blocked_label(t) for t, _, _ in button)
            or any(t in TRIAL_TIERS for t, _, _ in button)):
        raise Halt("event_car_unavailable")
    if detail.touchdrive_on is not True:
        return None
    # Read the performance field once. A separately verified local value
    # can postpone input during a marquee even when the button is pulsing.
    score_box = layout.roi_xywh_to_canvas((843, 125, 192, 33), "right", v_anchor="top")
    score, conflict = _numeric_field(rows, area((812, 125, 1037, 163), "right", "top"), .75,
                                     score_box, lambda box: read_number(_score_line(f, box)), current_score)
    if conflict:
        raise Halt("event_score_conflict")
    evidence["plate"] = event_title_phase(sample.words, listing, f, reviewed_score=score)
    if (not detail.play_button_lit
            or [t for t, _, _ in button if t != "开始"]
            or [t for t, _, _ in words_in(rows, area((1000, 611, 1210, 691), "right"), .9)] != ["开始"]):
        return None
    evidence["stage"] = "identity"
    proof = event_title_proof(sample.words, listing, catalog, reread, frame=f, trace=evidence)
    if not proof:
        return None
    evidence.update(title=proof, stage="touchdrive")
    if not any(t.upper() == "TOUCHDRIVE" for t, _, _ in words_in(rows, area((700, 590, 970, 649) if layout.is_ultrawide else (780, 590, 970, 649), "right"), .78)):
        return None
    grades = {t for t, _, _ in words_in(rows, area((950, 101, 1050, 172) if layout.is_ultrawide else (1036, 101, 1091, 164), "right", "top"), .65) if t in tuple("DCBASR")}
    if grades and grades != {listing.grade}:
        raise Halt("event_grade_changed")
    evidence["stage"] = "score"
    if not score:
        return None
    if score != listing.score or not 0 < score <= listing.maximum:
        raise Halt("event_score_changed")
    evidence["stage"] = "fuel"
    fuel_box = layout.roi_xywh_to_canvas((515, 642, 65, 38), "center", v_anchor="bottom")
    fuel, conflict = _fuel_evidence(rows, area((475, 638, 692, 693), "center"), .65,
                                    fuel_box, read_number)
    if conflict:
        raise Halt("event_fuel_conflict")
    if fuel is None:
        return None
    if not fuel[0] or fuel != (listing.fuel, listing.capacity):
        raise Halt("event_fuel_changed")
    evidence["stage"] = "eligibility"
    # Fixed-layout clients attach the ribbon to the footer. Expanded layouts
    # put it next to the centred stats panel. Conflicts veto both readings.
    positions = ("bottom", "center") if layout.is_tall else ("bottom",)
    tags, marked = [], False
    for anchor in positions:
        zone = area((65,502,403,553), "left", anchor)
        for label in words_in(rows, zone, .82):
            if label not in tags:
                tags.append(label)
        l,t,r,b = area((108,516,340,536), "left", anchor)
        marked |= (f[t:b,l:r,2] > 180).mean() > .45
    tags = [text for text, _, _ in tags]
    if tags == ["免费试驾"]:
        access = Access.FREE
    elif tags == ["规定车辆"]:
        access = Access.REGULATED
    elif (not tags and not listing.fixed
          and any(t == "升级" for t, _, _ in words_in(rows, area((58, 602, 295, 693), "left")))
          and not marked):
        access = Access.OWNED
    else:
        return None
    evidence["stage"] = "ready"
    return Car(listing.vehicle_id, listing.title, "", listing.grade, score, listing.maximum,
               access, fuel[0], True, True)


def _card_still_safe(frame, fresh, card):
    """Protect the small status ribbon and fuel tile that a whole-page diff may miss."""
    x, y, _, _ = card.box
    layout = action_layout(frame)
    if (layout is None or action_layout(fresh) != layout
            or card_warning(fresh, x, y, card.box[3]) or card.box not in detect_cards(fresh)):
        return False
    for left, top, w, h in ((6, 2, 199, 69), (10, 185, 76, 31), (86, 94, 116, 62)):
        region = card.box, left, top, w, h
        if changed_fraction(card_patch(frame, *region), card_patch(fresh, *region)) > .05:
            return False
    return True
