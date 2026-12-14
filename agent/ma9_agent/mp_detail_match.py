"""Confirm model, class, fuel and performance across list and detail observations."""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata
from typing import Any, Mapping

import numpy as np

from .screen_evidence import Evidence, center, confidence, only
from .screen_risk import risk_words, vehicle_risk_rows
from .mp_classic_screen import _DETAIL_PLAY_TOKENS, _parse_comma_int, read_mp_detail_status
from .mp_card_screen import _norm_car_key
from .vehicle_screen import normalize, normalize_vehicle_key


def performance_gate(catalog, title, rating, strength=None, *, list_only=False):
    """MP only. Legacy star arguments never determine eligibility."""
    del strength, list_only
    key = _norm_car_key(title)
    matches = [item for item in catalog if key and item[0] == key]
    if not matches and len(key) >= 5:
        matches = [item for item in catalog if item[0].endswith(" " + key)
                   and ("LEGO" in item[0]) == ("LEGO" in key)]
    if len(matches) != 1:
        return dict(reason="unknown_max_rank")
    name, maximum, _ = matches[0]
    evidence = dict(model=name, max_rank=maximum, min_rank=9 * maximum // 10 + 1, rating=rating)
    if type(rating) is not int or not 0 < rating <= maximum:
        return dict(evidence, reason="rating_unverified")
    return dict(evidence, ratio=round(rating / maximum, 5),
                reason="below_rank_floor" if rating * 10 <= 9 * maximum else None)


@dataclass(frozen=True)
class Nameplate:
    names: tuple
    rating: int | None
    conflict: bool

    @classmethod
    def read(cls, words):
        if isinstance(words, cls):
            return words
        names = []
        ratings = set()
        strong = False
        for word in words:
            point = center(word.get("box"))
            if point is None:
                continue
            x, y = point
            text = unicodedata.normalize("NFKC", str(word.get("text", "")))
            confident = confidence(word, 1.) >= .65
            if 840 < x < 1050 and 108 < y < 175:
                value = _parse_comma_int(text.split("/")[0], lo=500, hi=6000)
                if value:
                    ratings.add(value)
                    strong |= confident
            if confident and 150 < x < 480 and 100 < y < 164:
                names.append((y, word["box"][0], text))
        return cls(tuple(names), only(ratings) if strong else None, len(ratings) > 1)


def detail_identity(words):
    plate = Nameplate.read(words)
    return list(plate.names), plate.rating


TITLE_PANEL = (0, 65, 520, 130)


def _embedded_zero(label):
    """Letter-shaped zero between letters only. Never a digit in a model number."""
    glyph = "o" if label.islower() else "O"
    return re.subn(r"(?<=[a-zA-Z])0(?=[a-zA-Z])", glyph, label)


def _labels(rows):
    # The main title is two lines. The miniature under the artwork is a
    # physically separate model label. Never join it into the main title.
    area = Evidence.read(rows)
    return (only(area.region((151, 105, 480, 132), 0)),
            only(area.region((151, 132, 480, 164), 0)),
            only(area.region((65, 175, 150, 194), 0)))


def event_title_proof(rows, expected, catalog, reread):
    """Prove the full title. A spelling hypothesis never supplies positive evidence.

    For a disputed glyph, require a unique catalog identity and two *exact*
    labels on different parts of the same screen. The fresh title crop does
    not count as an independent capture for the later pre-start checks.
    """
    key = normalize_vehicle_key
    expected_key = key(expected.title)
    plate = Nameplate.read(rows)
    shown = key(" ".join(t for _, _, t in sorted(plate.names)))
    if not shown or plate.conflict:
        return None
    visible = Evidence.read(rows)
    if not all(w.score >= .65 for w in visible.region((151, 101, 480, 164), 0)):
        return None
    if shown == expected_key:
        return "title"
    if not catalog or not reread:
        return None
    make, model, thumbnail = _labels(visible)
    if not all(w and w.score >= .88 for w in (make, model, thumbnail)):
        return None
    exact_model = key(thumbnail.text)
    resolved, errors = _embedded_zero(key(model.text))
    if (len(exact_model) < 5 or errors != 1 or resolved != exact_model
            or key(make.text) + exact_model != expected_key):
        return None
    # Search all brands, classes and editions. A shared model may not be
    # disambiguated by the currently selected vehicle or by its rating.
    matches = [car["id"] for car in catalog.values()
               if resolved in _embedded_zero(key(car["title"]))[0]]
    if matches != [expected.vehicle_id]:
        return None
    local = reread(TITLE_PANEL)
    if risk_words(local):
        return None
    brand, label, badge = _labels(local)
    if (all(w and w.score >= .90 for w in (brand, label, badge))
            and key(label.text) == key(badge.text) == exact_model
            and key(brand.text) + exact_model == expected_key):
        return "title_and_card"
    return None


def detail_star_check(frame: np.ndarray, strategy: Mapping[str, Any]) -> dict[str, Any]:
    """Standalone diagnostic only. Multiplayer selection does not call this reader."""
    frame = normalize(frame)
    states = []
    for x in (181, 205, 228, 252, 275, 299):
        b, g, r = np.moveaxis(frame[92:101, x-4:x+5].astype(np.int16), 2, 0)
        gold = np.count_nonzero((r > 195) & (g > 155) & (b < 158))
        gray = np.count_nonzero((r > 85) & (r < 175) & (abs(g-r) < 24) & (abs(b-g) < 30))
        states.append("L" if gold >= 42 else "G" if gray >= 42 else "?" if max(gold, gray) >= 15 else "-")
    pattern = "".join(states)
    lit = pattern.count("L")
    slots = lit + pattern.count("G")
    minimum = max(1, min(6, int(strategy.get("min_stars", 3))))
    missing = max(0, min(1, int(strategy.get("max_missing_stars", 1))))
    required = max(minimum, slots - missing)
    if slots < 3 or not re.fullmatch("L*G*-*", pattern):
        reason = "stars_unverified"
    elif lit < required:
        reason = "below_star_floor"
    else:
        reason = None
    return dict(lit=lit, total=slots, required=required, reason=reason)


def _unique_model_label(label, title, catalog):
    """Only the manufacturer may be noisy. Reject any shared model or variant."""
    make, _, model = title.partition(" ")
    raw_make, _, raw_model = _norm_car_key(label).partition(" ")
    return bool(len(make) >= 6 and len(model) >= 5 and raw_model == model
                and "LEGO" not in title and "LEGO" not in raw_make
                and len(raw_make) == len(make)
                and sum(a != b for a, b in zip(raw_make, make)) <= 2
                and [t for t, _, _ in catalog if model in t] == [title])


def _clipped_card_match(words, selection, catalog):
    """Confirm a clipped make and a single O/0 OCR error against exact detail text."""
    names, rating = detail_identity(words)
    card, expected = selection["card"], selection["performance"]
    if (not rating or rating != card.get("rating") or rating != expected["rating"]
            or len(names) != 2):
        return False
    (by, _, make), (my, _, model) = sorted(names)
    make, model = _norm_car_key(make), _norm_car_key(model)
    title = make + " " + model
    if not (105 <= by < 132 <= my <= 162 and title == expected["model"] and len(model) >= 7):
        return False
    raw = _norm_car_key(card.get("vehicle_title"))
    # List labels can be cropped on both sides. Require independent full
    # detail reads and reject every shared model fragment, including variants.
    if selection.get("initial_detail_title") == title:
        for offset, char in enumerate(raw):
            if char != " ":
                continue
            brand, part = raw[:offset], raw[offset + 1:]
            if (len(brand) >= 4 and brand in make and len(make) - len(brand) <= 3
                    and len(part.replace(" ", "")) >= 7 and part in model
                    and len(model) - len(part) <= 2
                    and [t for t, _, _ in catalog if part in t] == [title]):
                return True
    prefix, suffix = raw[:-len(model)].rstrip(), raw[-len(model):]
    if not (len(prefix) >= 7 and raw == prefix + " " + suffix):
        return False
    differences = [(a, b) for a, b in zip(suffix, model) if a != b]
    if differences not in ([("0", "O")], [("O", "0")]):
        return False
    if not make.startswith(prefix):
        # Noisy make plus O/0 on the list. Require a unique make prefix,
        # exact full name on both detail reads and the same score on all three.
        if (selection.get("initial_detail_title") != title or "LEGO" in title
                or len(model) < 8 or not make.startswith(prefix[:3])
                or len(prefix) > len(make) or not prefix.replace(" ", "").isalpha()
                or any(t.startswith(prefix[:3]) and not t.startswith(make + " ")
                       for t, _, _ in catalog)):
            return False
    matches = [t for t, _, _ in catalog if model.replace("0", "O") in t.replace("0", "O")]
    return matches == [title]


def _repeated_detail_zero_match(words, selection, catalog):
    """Only a repeated zero embedded in a word on an otherwise exact nameplate."""
    names, rating = detail_identity(words)
    card, expected = selection["card"], selection["performance"]
    if (len(names) != 2 or not rating or rating != card.get("rating")
            or rating != expected["rating"] or expected.get("reason")):
        return False
    (by, _, brand), (my, _, model) = sorted(names)
    brand, model = _norm_car_key(brand), _norm_car_key(model)
    if (not (105 <= by < 132 <= my <= 162) or not brand or len(model) < 8
            or brand + " " + model != selection.get("initial_detail_title")):
        return False
    corrected, count = _embedded_zero(model)
    title = brand + " " + corrected
    if count != 1 or title != expected["model"] or title != _norm_car_key(card.get("vehicle_title")):
        return False
    # Reject competing variants, including entries whose digits are intentional.
    key = corrected.replace("0", "O").replace(" ", "")
    matches = [t for t, _, _ in catalog if key in t.replace("0", "O").replace(" ", "")]
    return matches == [title]


def _missing_card_rank_match(words, selection, catalog):
    """Require the exact, unique model on the card and two full detail reads."""
    card, expected = selection["card"], selection["performance"]
    names, rating = detail_identity(words)
    if card.get("rating") is not None or not rating or rating != expected["rating"] or len(names) != 2:
        return False
    (by, _, make), (my, _, model) = sorted(names)
    make, model = _norm_car_key(make), _norm_car_key(model)
    title = make + " " + model
    raw = _norm_car_key(card.get("vehicle_title"))
    # A list card can lose the final make glyph and its score together.
    # Restrict this exception to repeated full details, never list targeting.
    clipped_make = (len(make) >= 8 and len(model) >= 7 and "LEGO" not in title
                    and raw == make[:-1] + " " + model)
    return bool(105 <= by < 132 <= my <= 162 and make and len(model) >= 5
                and title == expected["model"] == selection.get("initial_detail_title")
                and ((len(raw) == len(model) + 2 and raw[1:] == " " + model)
                     or clipped_make
                     or _unique_model_label(raw, title, catalog))
                and [t for t, _, _ in catalog if model in t] == [title])


def rolling_title(rows, selection, catalog, coverage):
    """Join overlapping exact slices only within one uninterrupted detail check."""
    plate = Nameplate.read(rows)
    expected = selection["performance"]
    card = selection["card"]
    brand, label, _ = _labels(rows)
    if (plate.conflict or plate.rating != expected["rating"] or plate.rating != card.get("rating")
            or not brand or not label or min(brand.score, label.score) < .90 or len(plate.names) != 2):
        coverage.clear()
        return False
    make = _norm_car_key(sorted(plate.names)[0][2])
    title = expected["model"]
    model = title[len(make)+1:]
    if (not make or not title.startswith(make+" ") or len(model) < 14
            or _norm_car_key(card.get("vehicle_title")) not in (model, title)
            or [t for t, _, _ in catalog if model in t] != [title]):
        coverage.clear()
        return False
    part = _norm_car_key(label.text).replace(" ", "")
    full = model.replace(" ", "")
    if len(part) < 7 or full.count(part) != 1:
        coverage.clear()
        return False
    start = full.index(part)
    end = start + len(part)
    if coverage and (coverage[0] != make or min(coverage[2], end) - max(coverage[1], start) < 4):
        coverage.clear()
    if not coverage:
        coverage[:] = [make, start, end, 1]
    elif start < coverage[1] or end > coverage[2]:
        coverage[:] = [make, min(start, coverage[1]), max(end, coverage[2]), coverage[3]+1]
    return coverage[1] == 0 and coverage[2] == len(full) and coverage[3] >= 2


def clipped_pair(selection, evidence):
    """A matching suffix buys a reread or exclusion only, never a score."""
    score = evidence.get("rating")
    expected = selection["card"].get("rating")
    return (type(score) is int and type(expected) is int and 500 <= score < 1000 <= expected
            and expected % 1000 == score and expected == selection["performance"]["rating"]
            and not evidence.get("blocked_reason") and evidence.get("touchdrive_on") is True
            and evidence.get("fuel_cur") and all(evidence.get(k) == selection["detail"].get(k)
                                                for k in ("fuel_cur", "fuel_max")))


def _scroll_fragment(words, selection, catalog):
    """One independently readable, catalog-unique slice of a scrolling model."""
    names, rating = detail_identity(words)
    card, expected = selection["card"], selection["performance"]
    title = expected["model"]
    if (not rating or rating != card.get("rating") or rating != expected["rating"]
            or _norm_car_key(card.get("vehicle_title")) != title or len(names) != 2):
        return None
    (by, _, brand), (my, _, part) = sorted(names)
    brand, part = _norm_car_key(brand), _norm_car_key(part)
    if not (105 <= by < 132 <= my <= 162 and brand and title.startswith(brand + " ")):
        return None
    model = title[len(brand) + 1:].replace(" ", "")
    part = part.replace(" ", "")
    if len(part) < 8 or model.count(part) != 1 or len(part) == len(model):
        return None
    # Include other manufacturers, LEGO and special editions in the ambiguity check.
    if [t for t, _, _ in catalog if part in t.replace(" ", "")] != [title]:
        return None
    return brand, model, part


def _scroll_pair(previous, current):
    if not previous or not current or previous[:2] != current[:2]:
        return False
    model = current[1]
    left, right = sorted((previous[2], current[2]), key=model.index)
    a, b = model.index(left), model.index(right)
    # The leading glyph can already be offscreen. Require two distinct offsets,
    # the entire suffix and a substantial exact overlap, never fuzzy spelling.
    return a <= 1 and a < b and a + len(left) >= b + 4 and model.endswith(right)


def _verify_detail(frame, words, selection):
    """Compare independent detail OCR to the selected card before authorizing a race."""
    detail = read_mp_detail_status(frame, words, require_verified_fuel=True)
    previous = selection["detail"]
    card = selection["card"]
    plate = Nameplate.read(words)
    names, rating = plate.names, plate.rating
    name = _norm_car_key(" ".join(t for _, _, t in sorted(names)))
    before = _norm_car_key(card.get("vehicle_title"))
    def key(text):
        return re.sub(r"\s+", "", text)

    title_ok = bool(name and before and min(len(key(name)), len(key(before))) >= 3
                    and (key(name) in key(before) or key(before) in key(name)))
    # Card OCR can fragment the manufacturer. Accept an exact full model line
    # only together with the same independent performance rating.
    model = _norm_car_key(" ".join(t for y, x, t in sorted(names) if 132 <= y <= 162))
    model_and_rating = bool(rating and rating == card.get("rating") and len(key(model)) >= 4
                            and (before == model or before.endswith(" " + model)))
    title_ok = title_ok or model_and_rating
    evidence = dict(detail.to_dict(), rating=rating, title_match=title_ok,
                    model_and_rating_match=model_and_rating)
    if plate.conflict:
        evidence["blocked_reason"] = "conflicting_score"
        return "rating_changed", evidence
    if (not detail.playable or not detail.play_button_text or detail.touchdrive_on is not True
            or previous.get("touchdrive_on") is not True):
        return "unsafe_detail", evidence
    if (detail.fuel_cur, detail.fuel_max) != (previous.get("fuel_cur"), previous.get("fuel_max")):
        return "fuel_changed", evidence
    if card.get("rating") and rating and card["rating"] != rating:
        return "rating_changed", evidence
    if before and name and not title_ok:
        return "vehicle_changed", evidence
    if not title_ok and not (rating and rating == card.get("rating")):
        return "vehicle_unverified", evidence
    return None, evidence


@dataclass(frozen=True)
class DetailDecision:
    failure: str | None
    wait: str | None = None
    delay: float = 0
    fragment: tuple | None = None


# Each proof is scoped to one mismatch. No proof can override a fuel,
# eligibility, button, TouchDrive or score veto. All use the same nameplate.
_IDENTITY_PROOFS = (
    ("repeated_detail_match", _missing_card_rank_match),
    ("clipped_card_match", _clipped_card_match),
    ("repeated_detail_zero", _repeated_detail_zero_match),
)


def clipped_rating_retry(frame, words, selection, evidence, recognize):
    """Explain a clipped thousands digit. Never promote the suspect frame to a Start proof."""
    import cv2
    from .button_frames import label_state
    prior = selection["detail"]
    expected = selection["card"].get("rating")
    score = evidence.get("rating")
    if (type(expected) is not int or type(score) is not int or not 500 <= score < 1000 <= expected
            or expected % 1000 != score or selection["performance"].get("rating") != expected
            or not evidence.get("title_match") or evidence.get("blocked_reason")
            or not evidence.get("fuel_cur") or evidence.get("touchdrive_on") is not True
            or any(evidence.get(k) != prior.get(k) for k in ("fuel_cur", "fuel_max", "touchdrive_on"))
            or label_state(evidence.get("play_button_text"), _DETAIL_PLAY_TOKENS) == "conflict"
            or frame.shape != (720,1280,3) or risk_words(vehicle_risk_rows(words, frame))):
        return False
    plate = Nameplate.read(words)
    if plate.conflict or plate.rating != score:
        return False
    # Read the whole score, including the possible leading digit to the left of
    # the detected box. A maximum on the right of a slash is never a substitute.
    for scale in (2, 3):
        zoom = cv2.resize(frame[118:165,821:1040], None, fx=scale, fy=scale,
                          interpolation=cv2.INTER_CUBIC)
        rows = recognize(zoom, (0,0,zoom.shape[1],zoom.shape[0]))
        digits = [r for r in rows if re.search(r"[0-9]", str(r.get("text", "")))]
        if len(digits) != 1 or risk_words(rows) or confidence(digits[0]) < .95:
            return False
        text = unicodedata.normalize("NFKC", digits[0]["text"]).strip()
        match = re.fullmatch(r"([1-5],?[0-9]{3})(?:/([1-6],?[0-9]{3}))?", text)
        if not match or int(match[1].replace(",", "")) != expected:
            return False
        if match[2] and int(match[2].replace(",", "")) != selection["performance"].get("max_rank"):
            return False
    return True


def resolve_detail(failure, evidence, words, selection, catalog, previous, index):
    """Adjudicate a single verification. Only uncertainty can request more evidence."""
    if failure not in (None, "vehicle_changed", "vehicle_unverified", "unsafe_detail"):
        return DetailDecision(failure)
    plate = Nameplate.read(words)
    if plate.conflict:
        return DetailDecision("rating_changed")
    if failure == "vehicle_changed":
        proof = next((name for name, match in _IDENTITY_PROOFS if match(plate, selection, catalog)), None)
        if proof:
            evidence.update(title_match=True, **{proof: True})
            failure = None
        else:
            fragment = _scroll_fragment(plate, selection, catalog)
            if _scroll_pair(previous, fragment):
                evidence.update(title_match=True, scrolling_pair=[previous[2], fragment[2]])
                failure = None
            elif index < 7:
                return DetailDecision(failure, "identity_retry", .1 if fragment else .4, fragment)
    if failure == "vehicle_unverified" and index < 7:
        return DetailDecision(failure, "identity_retry", .4)
    rating = evidence["rating"]
    if failure == "unsafe_detail" and index < 7:
        label = (evidence["play_button_text"] or "").upper()
        same_car = (evidence["title_match"] or (rating is not None and rating == selection["card"].get("rating"))
                    or _missing_card_rank_match(plate, selection, catalog))
        from .button_frames import label_state, retry_delay
        state = label_state(label, _DETAIL_PLAY_TOKENS)
        # A missing list score and a scrolling title can coincide with the
        # sweep. The independent detail score buys time, never a Start proof.
        expected = (selection.get("performance") or {}).get("rating")
        if rating and any(other and rating != other for other in (selection["card"].get("rating"), expected)):
            return DetailDecision("rating_changed")
        if ((same_car or (rating and rating == expected))
                and not evidence["blocked_reason"] and evidence["touchdrive_on"] is True
                and state != "conflict"
                and evidence.get("fuel_max") == selection["detail"].get("fuel_max")
                and evidence["fuel_cur"] and evidence["fuel_cur"] == selection["detail"]["fuel_cur"]):
            return DetailDecision(failure, "button_fragment" if state == "fragment" else "play_unlit",
                                  retry_delay(index))
    if failure:
        return DetailDecision(failure)
    performance = selection["performance"]
    if not rating and index < 3:
        return DetailDecision("rating_unverified", "rating_retry", .2)
    if rating != performance["rating"]:
        return DetailDecision("rating_changed")
    current = performance_gate(catalog, " ".join(t for _, _, t in sorted(plate.names)), rating)
    if current.get("model") and current["model"] != performance["model"]:
        return DetailDecision("vehicle_changed")
    if current["reason"] == "unknown_max_rank":
        current = performance_gate(catalog, performance["model"], rating)
    evidence["performance"] = current
    return DetailDecision(current["reason"])
