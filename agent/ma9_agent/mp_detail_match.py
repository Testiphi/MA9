"""Confirm model, class, fuel and performance across list and detail observations."""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata
from typing import Any, Mapping

import numpy as np

from .screen_evidence import Evidence, center, confidence, only
from .screen_risk import risk_words, vehicle_risk_rows
from .mp_classic_screen import _DETAIL_PLAY_TOKENS, _parse_comma_int, detail_label_state, read_mp_detail_status
from .mp_card_screen import _norm_car_key
from .vehicle_screen import normalize_vehicle_key
from .vehicle_detail_stars import detail_star_check as detail_star_check
from .viewport import infer_row_bounds, layout_of_frame, try_to_height_720p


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
    def read(cls, words, *, frame=None):
        if isinstance(words, cls):
            return words
        layout = layout_of_frame(frame)
        mw, mh = infer_row_bounds(words, frame)
        rx0, ry0, rx1, ry1 = layout.bounds_ltrb_to_canvas((840, 108, 1050, 175), "right", v_anchor="top")
        nx0, ny0, nx1, ny1 = layout.bounds_ltrb_to_canvas((150, 100, 480, 164), "left", v_anchor="top")
        if layout.is_tall:
            scale = layout.canvas_height / 720.0
            ry1 = max(ry1, int(round(178 * scale)))
            ny1 = max(ny1, int(round(168 * scale)))
            nx1 = max(nx1, int(round(480 * scale)))
        names = []
        ratings = set()
        strong = False
        for word in words:
            point = center(word.get("box"), max_width=mw, max_height=mh)
            if point is None:
                continue
            x, y = point
            text = unicodedata.normalize("NFKC", str(word.get("text", "")))
            confident = confidence(word, 1.) >= .65
            if rx0 < x < rx1 and ry0 < y < ry1:
                value = _parse_comma_int(text.split("/")[0], lo=500, hi=6000)
                if value:
                    ratings.add(value)
                    strong |= confident
            if confident and nx0 < x < nx1 and ny0 < y < ny1:
                names.append((y, word["box"][0], text))
        return cls(tuple(names), only(ratings) if strong else None, len(ratings) > 1)


def detail_score_field(frame, rows):
    """Only one complete high-quality number or fraction in the right-hand nameplate."""
    from .vehicle_screen import score_parts
    layout = layout_of_frame(frame)
    area = layout.bounds_ltrb_to_canvas((840, 108, 1050, 175), "right", v_anchor="top")
    if layout.is_tall:
        area = (*area[:3], round(178 * layout.canvas_height / 720))
    token = only(w for w in Evidence.for_frame(rows, frame).region(area, 0) if re.search(r"\d", w.text))
    return score_parts(token.text) if token and token.score >= .94 else ()


def detail_identity(words, *, frame=None):
    plate = Nameplate.read(words, frame=frame)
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


def position_title(rows):
    """Resolve a clipped scrolling model only from an independent full miniature."""
    plate = Nameplate.read(rows)
    if plate.conflict:
        return ""
    shown = _norm_car_key(" ".join(t for _, _, t in sorted(plate.names)))
    make, model, miniature = _labels(rows)
    if len(plate.names) != 2 or not all(w and w.score >= .90 for w in (make, model, miniature)):
        return shown
    part, full = _norm_car_key(model.text), _norm_car_key(miniature.text)
    if (len(part) >= 6 and 1 <= len(full)-len(part) <= 2
            and (full.startswith(part) or full.endswith(part))):
        words = {center(r.get("box")): r.get("text", "") for r in rows}
        return _norm_car_key(words[make.x, make.y] + " " + words[miniature.x, miniature.y])
    return shown


def nameplate_area(layout):
    x0, y0, x1, y1 = layout.bounds_ltrb_to_canvas((142, 98, 482, 170), "left", v_anchor="top")
    if layout.is_tall:
        y1 = round(170 * layout.canvas_height / 720)
        x1 = min(layout.canvas_width, round(layout.x_to_canvas(
            round(482*layout.canvas_height/720), "left")))
    return x0, y0, x1, y1


def moving_nameplate(frame):
    """Detect separated or offset white title strips. This can only postpone verification."""
    import cv2
    from .viewport import action_layout

    layout = action_layout(frame)
    if not layout:
        return None
    x0, y0, x1, y1 = nameplate_area(layout)
    roi = frame[y0:y1, x0:x1, :3]
    if not roi.size:
        return None
    white = (roi.min(axis=2) > 168).astype(np.uint8)
    strips = [(int(x), int(y+h//2), int(w), int(h))
              for x,y,w,h,n in cv2.connectedComponentsWithStats(white)[2][1:]
              if w >= 34 and 13 <= h <= 36 and .39 <= n / (w*h) <= .91]
    if len(strips) < 2:
        return None
    strips.sort(key=lambda s: s[1])
    left, top, _, height = strips[0]
    # A moving model may wrap into two white blocks under the brand.
    models = [s for s in strips[1:] if 15 <= s[1]-top <= 38]
    return (len(models) > 1 or abs(models[0][0]-left) > max(3, round(height*.18))) if models else None


def event_title_phase(rows, expected, frame, *, reviewed_score=None):
    """Classify a moving plate for bounded *observation only*. Never approve a car."""
    plate = Nameplate.read(rows, frame=frame)
    # The full page may split 4,061 into two fragments. Reuse the same
    # frame's narrow score read only when a complete rating is absent.
    rating = plate.rating if plate.rating is not None else reviewed_score
    if (plate.conflict or rating != expected.score or risk_words(rows)
            or (reviewed_score is not None and reviewed_score != expected.score)
            or len(plate.names) < 2):
        return None
    key = normalize_vehicle_key
    brand, model = sorted(plate.names)[-2:]
    make, label = key(brand[2]), key(model[2])
    title = key(expected.title)
    if not (make and title.startswith(make) and 15 <= model[0] - brand[0] <= 38):
        return None
    target = title[len(make):]
    if label == target:
        return "full"
    if len(label) >= 6 and (target.startswith(label) or target.endswith(label)):
        return "scroll"
    return None


def _exact_two_lines(frame, visible, reread, expected_key, weak, trace):
    """A tall canvas may place background art above the two white name strips."""
    from .viewport import action_layout

    layout = action_layout(frame)
    if not layout or not layout.is_tall or not reread:
        return False
    box = layout.bounds_ltrb_to_canvas((150, 100, 480, 164), "left", v_anchor="top")
    top = sorted(visible.region((box[0], box[1], round(box[2]*layout.canvas_height/720),
                                 round(168*layout.canvas_height/720)), .65), key=lambda w: w.y)
    trace["title_lines"] = [(w.x, w.y, w.width, w.height, round(w.score, 3)) for w in top[:3]]
    trace["noise_xy"] = [w.point for w in weak[:3]]
    if len(top) != 2 or min(w.score for w in top) < .90:
        return False
    brand, model = top
    left = round(brand.x-brand.width/2)
    if (not 17 <= model.y-brand.y <= 36 or not 156 <= left <= 215
            or abs(left-model.x+model.width/2) > 12 or not 10 <= brand.height <= 36):
        return False
    y0 = round(brand.y-brand.height/2)-2
    if any(w.y >= y0 for w in weak):
        return False
    y1 = round(model.y+model.height/2)+3
    x0 = min(left-10, round(model.x-model.width/2)-10)
    x1 = max(round(model.x+model.width/2)+18, round(layout.x_to_canvas(480, "left")))
    if x0 < 140 or x1 > layout.canvas_width or y0 < 100 or y1 > 205:
        return False
    for w in top:
        x,y = w.point
        pixels = frame[y-7:y+7, x-round(w.width*.42):x+round(w.width*.42), :3]
        if (not pixels.size or (pixels.min(axis=2) > 162).mean() < .28
                or (pixels.max(axis=2) < 95).mean() < .08):
            return False
    local = reread((x0,y0,x1-x0,y1-y0))
    trace["title_crop"] = len(local)
    if risk_words(local):
        return False
    checked = sorted(Evidence.for_frame(local, frame).words, key=lambda w: w.y)
    return (len(checked) == 2 and len(local) == 2
            and all(a.text == b.text and b.score >= .90 and abs(a.y-b.y) <= 5
                    and abs(a.x-b.x) <= 10 for a,b in zip(top, checked))
            and normalize_vehicle_key(" ".join(w.text for w in checked)) == expected_key)


def event_title_proof(rows, expected, catalog, reread, *, frame=None, trace=None):
    """Prove the full title. A spelling hypothesis never supplies positive evidence.

    For a disputed glyph, require a unique catalog identity and two *exact*
    labels on different parts of the same screen. The fresh title crop does
    not count as an independent capture for the later pre-start checks.
    """
    key = normalize_vehicle_key
    expected_key = key(expected.title)
    plate = Nameplate.read(rows, frame=frame)
    shown = key(" ".join(t for _, _, t in sorted(plate.names)))
    if not shown or plate.conflict:
        return None
    if moving_nameplate(frame):
        if trace is not None:
            trace["title_shift"] = True
        return None
    from .viewport import layout_of_frame
    visible = Evidence.for_frame(rows, frame)
    plate_roi = layout_of_frame(frame).bounds_ltrb_to_canvas((151, 101, 480, 164), "left")
    weak = [w for w in visible.region(plate_roi, 0) if w.score < .65]
    if weak:
        trace = trace if trace is not None else {}
        trace["title_noise"] = len(weak)
        if (shown == expected_key and not risk_words(rows)
                and _exact_two_lines(frame, visible, reread, expected_key, weak, trace)):
            return "title_rechecked"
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


def _one_model_glyph(a, b):
    """A single O/0 inside a word, never a number, suffix or token boundary."""
    if len(a) != len(b):
        return False
    idx = only(i for i, (x, y) in enumerate(zip(a, b)) if x != y)
    return (idx is not None and 0 < idx < len(a)-1 and {a[idx], b[idx]} == {"O", "0"}
            and a[idx-1].isalpha() and a[idx+1].isalpha())


def _unique_model(model, title, catalog):
    # Fold only for rejecting collisions, including same-name special editions.
    key = model.replace("0", "O").replace(" ", "")
    return [t for t, _, _ in catalog if key in t.replace("0", "O").replace(" ", "")] == [title]


def list_glyph_hint(label, catalog):
    """A negative filter or a position hint only. Never resolve a race from this."""
    raw = _norm_car_key(label)
    if len(raw.replace(" ", "")) < 7 or not re.search(r"[A-Z][O0][A-Z]", raw):
        return None
    matches = []
    for title, _, _ in catalog:
        tail = title[-len(raw):]
        if (title == tail or title.endswith(" " + tail)) and _one_model_glyph(raw, tail):
            matches.append(title)
    hint = only(matches)
    if hint and _unique_model(raw, hint, catalog):
        return hint
    return None


def _list_stem_proof(raw, make, shown, model, title, card, max_rank, catalog, printed):
    """A mixed-case card can read a lower-case l as I. Reject non-unique models."""
    if (not card.get("fully_visible") or shown != model or not raw.startswith(make + " ")
            or len(raw) != len(title) or max_rank is None):
        return False
    i = only(i for i, (x, y) in enumerate(zip(raw, title)) if x != y)
    if (i is None or not len(make)+1 < i < len(title)-1 or (raw[i], title[i]) != ("I", "L")
            or not title[i-1].isalpha() or not title[i+1].isalpha()):
        return False
    # This is an OCR error in a mixed-case word, not a general I/L alias.
    listed = str(card.get("vehicle_title") or "")
    if (len(listed) != len(raw) or listed[i] != "I" or len(printed) != len(model)
            or printed[i-len(make)-1] != "l"):
        return False
    # Collision rejection only. Never use folding to choose a slot, model, or rating.
    key = model.replace(" ", "").replace("I", "L")
    return [(name, score) for name, score, _ in catalog
            if key in name.replace(" ", "").replace("I", "L")] == [(title, max_rank)]


def _read_list_model(frame, card, recognize):
    import cv2
    from .vehicle_screen import card_roi
    from .viewport import action_layout
    if not action_layout(frame) or not card.get("fully_visible"):
        return None
    box = card.get("box")
    if not box or len(box) != 4:
        return None
    x, y, w, h = box
    if (x < 0 or y < 0 or x+w > frame.shape[1] or y+h > frame.shape[0]
            or abs(w-2*h) > 5 or h < 210):
        return None
    # Use the dark ink on the white model line, not the tiny thumbnail in the detail.
    x0, y0, rw, rh = card_roi(box,315,149,110,14)
    patch = frame[y0:y0+rh,x0:x0+rw]
    ys, xs = np.where(cv2.cvtColor(patch,cv2.COLOR_BGR2GRAY) < 140)
    if not len(xs) or np.ptp(ys) < rh*.43 or np.ptp(xs) < rw*.48:
        return None
    pad = round(5*h/227)
    _, top, _, height = card_roi(box,315,147,110,18)
    roi = x0+int(xs.min())-pad, top, int(np.ptp(xs))+1+2*pad, height
    if roi[0] < x or roi[0]+roi[2] > x+w:
        return None
    lines = recognize(frame, roi)
    if len(lines) != 1 or lines[0].get("confidence",0) < .92:
        return None
    return str(lines[0].get("text") or "").strip()


def confirms_list_rating(frame, card, catalog, rating, recognize):
    """A separate line can support a numeric recheck, never identify a car by score."""
    printed = _read_list_model(frame, card, recognize)
    model = _norm_car_key(printed)
    if not printed or len(model.replace(" ", "")) < 7:
        return False
    raw = _norm_car_key(card.get("vehicle_title"))
    matches = [(name, score) for name, score, _ in catalog if name.endswith(" " + model)]
    if len(matches) != 1 or matches[0][1] != rating:
        return False
    title = matches[0][0]
    make = title[:-(len(model)+1)]
    return _list_stem_proof(raw, make, model, model, title, card, rating, catalog, printed)


def checked_list_title(frame, selection, catalog, recognize):
    """Resolve a single disputed list stem by reading the actual line in English.

    This cannot pick a car. The selected whole card, the initial full detail,
    current rating and unique catalog entry must all be independently known.
    """
    from .viewport import action_layout
    card = selection.get("card") or {}
    actual = str(card.get("vehicle_title") or "")
    if not (frame is not None and card.get("fully_visible") and re.search(r"[A-Za-z]I[a-z]", actual)):
        return None
    perf = selection.get("performance") or {}
    title = perf.get("model")
    raw = _norm_car_key(actual)
    score = card.get("rating")
    if (not title or raw == title or not action_layout(frame) or perf.get("reason") or perf.get("rank_fallback")
            or not score or score != perf.get("rating") or selection.get("initial_detail_title") != title):
        return None
    printed = _read_list_model(frame, card, recognize)
    if not printed:
        return None
    model = _norm_car_key(printed)
    if len(model.replace(" ","")) < 7 or not title.endswith(" "+model):
        return None
    make = title[:-(len(model)+1)]
    if not _list_stem_proof(raw,make,model,model,title,card,perf.get("max_rank"),catalog,printed):
        return None
    return title


def model_glyph_evidence(rows, selection, catalog):
    """One exact source plus an independent, high-quality read from the detail panel."""
    card, perf = selection["card"], selection.get("performance") or {}
    plate = Nameplate.read(rows)
    if (plate.conflict or not plate.rating or plate.rating < 1000 or len(plate.names) != 2
            or plate.rating != card.get("rating") or plate.rating != perf.get("rating")
            or perf.get("reason") or not perf.get("model")):
        return False
    title = perf["model"]
    make, shown = [_norm_car_key(t) for _, _, t in sorted(plate.names)]
    if not make or not title.startswith(make + " "):
        return False
    model = title[len(make)+1:]
    raw = _norm_car_key(card.get("vehicle_title"))
    listed = raw.removeprefix(make + " ")
    stem = _list_stem_proof(raw, make, shown, model, title, card, perf.get("max_rank"), catalog, sorted(plate.names)[1][2])
    if len(model.replace(" ", "")) < 7 or not (
            stem or (listed == model and _one_model_glyph(shown, model))
            or (shown == model and _one_model_glyph(listed, model))):
        return False
    brand, label, badge = _labels(rows)
    if not brand or not label or min(brand.score, label.score) < (.94 if stem else .88):
        return False
    # An independently visible miniature may corroborate, never contradict.
    if badge and badge.score >= .88 and _norm_car_key(badge.text).replace(" ", "") not in (
            shown.replace(" ", ""), model.replace(" ", "")):
        return False
    return (make + " " + shown == selection.get("initial_detail_title")
            and _unique_model(model, title, catalog))


def repeated_model_proof(rows, selection, catalog, evidence, *, previous=False, frame=None):
    """Resolve a single glyph only with a full canonical name from the other view.

    When the initial OCR is weak, collect a new pair of independent matching
    observations. A second spelling or a conflicting score cannot seed the pair.
    """
    if not model_glyph_evidence(rows, selection, catalog):
        return False, False
    perf = selection.get("performance") or {}
    canonical = selection.get("initial_detail_title") == perf.get("model")
    if (not canonical and frame is not None and not selection.get("car_slot")
            and _repeated_detail_zero_match(rows, selection, catalog)):
        # The card has the exact make and model. Both independently printed
        # detail names must agree on the same embedded zero, never a numeral.
        brand, label, miniature = _labels(rows)
        scores = detail_score_field(frame, rows)
        canonical = bool(brand and brand.score >= .95 and label and miniature
                         and label.text.upper() == miniature.text.upper()
                         and min(label.score, miniature.score) >= .90
                         and scores and scores[0] == perf.get("rating")
                         and scores[-1] <= (perf.get("max_rank") or 0))
    exact = (selection["card"].get("fully_visible") is True
             and canonical
             and evidence.get("rating") == perf.get("rating") and not perf.get("rank_fallback"))
    if not selection.get("_model_seed") and not (previous and exact):
        return False, exact
    evidence.update(title_match=True, repeated_model_glyph=True)
    if exact:
        evidence["model_and_rating_match"] = True
        evidence["catalog_title_verified"] = perf["model"]
    return True, False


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
    return _unique_model(corrected, title, catalog)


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


def list_make_candidate(raw, title, catalog):
    """One O/0 discrepancy in the make only. This is a lookup hint, never a start proof."""
    raw = _norm_car_key(raw)
    make, _, model = title.partition(" ")
    prefix, _, shown = raw.partition(" ")
    if (not re.fullmatch("[A-Z]{3,}", make) or len(model) < 3 or shown != model
            or prefix.count("0") != 1 or prefix.replace("0", "O") != make):
        return False
    return [t for t, _, _ in catalog if t.replace("0", "O") == title.replace("0", "O")] == [title]


def exact_make_reread(rows, selection, catalog):
    """Require exact, independently read manufacturer, entire model and score."""
    card, expected = selection["card"], selection.get("performance") or {}
    plate = Nameplate.read(rows)
    if (plate.conflict or not plate.rating or plate.rating != card.get("rating")
            or plate.rating != expected.get("rating") or expected.get("reason")
            or len(plate.names) != 2):
        return False
    brand, label, _ = _labels(rows)
    if not brand or not label or brand.score < .80 or label.score < .95:
        return False
    make, model = [_norm_car_key(t) for _, _, t in sorted(plate.names)]
    title = make + " " + model
    return (title == expected.get("model") == selection.get("initial_detail_title")
            and make == title.partition(" ")[0] and plate.rating >= 1000
            and list_make_candidate(card.get("vehicle_title"), title, catalog))


def miniature_model(frame, rows, selection, catalog, read_line):
    """Join a clipped marquee head to a separately printed, overlapping suffix."""
    from .screen_evidence import compact
    from .viewport import action_layout
    layout = action_layout(frame)
    card = selection["card"]
    expected = selection["performance"]
    title = expected.get("model")
    if (not layout or not title or expected.get("reason") or selection.get("car_slot")
            or not card.get("fully_visible") or _norm_car_key(card.get("vehicle_title")) != title
            or not expected.get("rating") or expected["rating"] != card.get("rating")
            or detail_score_field(frame, rows) != (expected["rating"], expected.get("max_rank"))):
        return None
    plate = Nameplate.read(rows, frame=frame)
    if plate.conflict or plate.rating != expected["rating"] or len(plate.names) != 2:
        return None
    ev = Evidence.for_frame(rows, frame)
    # The vehicle artwork and title are positioned vertically together.
    offset = round((layout.canvas_height-720)/6) if layout.is_tall else 0
    def area(bounds):
        x0, y0, x1, y1 = layout.bounds_ltrb_to_canvas(bounds, "left", v_anchor="top")
        return x0, y0+offset, x1, y1+offset
    brand = only(ev.region(area((151, 105, 480, 132)), 0))
    label = only(ev.region(area((151, 132, 480, 164)), 0))
    make = _norm_car_key(sorted(plate.names)[0][2])
    if (not brand or not label or brand.score < .95 or label.score < .85
            or not make or not title.startswith(make+" ") or compact(make) != brand.text.upper()):
        return None
    model = compact(title[len(make)+1:])
    head = label.text.upper()
    if not (12 <= len(head) < len(model) and model.startswith(head)):
        return None
    if any(w.score >= .90 and w.text.upper() not in model
           for w in ev.region(area((65, 175, 150, 194)), 0)):
        return None

    def line(bounds, minimum):
        x, y, x1, y1 = area(bounds)
        roi = (x, y, x1-x, y1-y)
        local = read_line(roi)
        if (not local or len(local) != 1 or risk_words(local) or confidence(local[0]) < minimum
                or tuple(local[0].get("box") or ()) != roi):
            return "", 0
        return compact(local[0].get("text")).upper(), confidence(local[0])

    if line((156, 129, 481, 164), .95)[0] != head:
        return None
    tail, score = line((88, 182, 152, 191), .80)
    if score < .90:
        # The left edge can cut through a letter on the small card. A weak
        # read can only trigger a narrower independent read. Neither a strong
        # mismatch nor a competing catalogue title can enter this path.
        if (len(tail) < 15 or not tail.isascii() or not tail.isalnum()
                or any(tail in compact(t) for t, _, _ in catalog)):
            return None
        inner, _ = line((94, 183, 147, 190), .90)
        if (len(inner) < 14 or not 1 <= len(tail)-len(inner) <= 3
                or tail[-len(inner)+1:-1] != inner[1:-1]
                or line((93, 183, 147, 191), .90)[0] != inner):
            return None
        tail = inner
    if not (12 <= len(tail) <= len(model) and model.endswith(tail)
            and len(head)+len(tail)-len(model) >= 8 and model.count(tail) == 1):
        return None
    # Each piece must identify this one catalogue model independently.
    if any([t for t, _, _ in catalog if part in compact(t)] != [title] for part in (head, tail)):
        return None
    return title


def _marquee_occlusion(parts, pieces, full, coverage, catalog, scale):
    """Hold an overlapping read across clipped edge glyphs. Never add letters."""
    if not coverage or not parts:
        return False

    def seen(start, end):
        return max(0, min(coverage[2], end) - max(coverage[1], start))

    def overlaps(text, minimum=8):
        if full.count(text) != 1:
            return False
        start = full.index(text)
        return seen(start, start+len(text)) >= minimum

    if len(parts) > 1:
        # At the wrap the two clipped edges are the OUTER edges of the
        # viewport. Both sides of the gap must agree with the same title.
        if len(parts) > 3:
            return False
        left, right = parts[0], parts[-1]
        if (abs(left.x - left.width/2 - 172*scale) > 12*scale
                or abs(right.x + right.width/2 - 410*scale) > 12*scale):
            return False
        # A single entering/exiting glyph can be split into several OCR
        # boxes. Treat only the outermost glyph width as missing, never
        # discard a word in the middle or accept the remaining line here.
        def sliver(w):
            return len(w.text.strip()) == 1 and (
                w.x + w.width/2 <= 196*scale or w.x - w.width/2 >= 386*scale)
        visible = [(w, part) for w, part in zip(parts, pieces) if not sliver(w)]
        if len(visible) == 1:
            w, piece = visible[0]
            aligned = full.endswith if w is left else full.startswith
            return w.score >= .90 and aligned(piece) and overlaps(piece)
        if (len(visible) != 2 or min(w.score for w, _ in visible) < .65
                or max(w.score for w, _ in visible) < .90):
            return False
        (_, tail), (_, head) = visible
        tail = tail if full.endswith(tail) else tail[1:]
        head = head if full.startswith(head) else head[:-1]
        if (not tail or not head or not full.endswith(tail) or not full.startswith(head)
                or not 9 <= len(head) + len(tail) <= len(full)):
            return False
        return seen(len(full)-len(tail), len(full)) + seen(0, len(head)) >= 4

    part, = pieces
    score = parts[0].score
    if score < .85 or len(part) < 10:
        return False
    hits = sum(part in t.replace(" ", "") for t, _, _ in catalog)
    if part in full:
        return (score < .90 and coverage[1:3] != [0, len(full)] and len(part) >= 12
                and hits == 1 and overlaps(part))
    if hits:
        return False
    # Either edge can be cut through the middle of a glyph. A substitution
    # inside the visible word, or a real alternative model, breaks the chain.
    clipped_left = abs(parts[0].x - parts[0].width/2 - 172*scale) <= 12*scale
    candidates = (part[:-1], part[1:], part[1:-1]) if clipped_left else (part[:-1],)
    return any(overlaps(inner, 4 if score >= .90 else 8) for inner in candidates if len(inner) >= 9)



def rolling_title(rows, selection, catalog, coverage, *, frame=None):
    """Join overlapping exact slices within a single uninterrupted vehicle selection."""
    plate = Nameplate.read(rows, frame=frame)
    expected = selection["performance"]
    card = selection["card"]
    ev = Evidence.for_frame(rows, frame)
    layout = layout_of_frame(frame)
    dy = round((layout.canvas_height-720)/6) if layout.is_tall else 0
    def band(y0, y1):
        l, t, r, b = layout.bounds_ltrb_to_canvas((151, y0, 480, y1), "left", v_anchor="top")
        return ev.region((l, t+dy, r, b+dy), 0)
    brand = only(band(105, 132))
    parts = sorted(band(132, 164), key=lambda w: w.x)
    if (plate.conflict or not plate.rating or plate.rating != expected["rating"]
            or plate.rating != card.get("rating") or expected.get("reason")
            or not brand or brand.score < .90 or len(plate.names) not in (2, 3)
            or len(plate.names) != 1 + sum(w.score >= .65 for w in parts)):
        coverage.clear()
        return False
    make = _norm_car_key(sorted(plate.names)[0][2])
    title = expected["model"]
    model = title[len(make)+1:]
    raw = _norm_car_key(card.get("vehicle_title"))
    if (not make or not title.startswith(make+" ") or len(model) < 14
            or not (raw == title or (title.endswith(" "+raw) and len(raw) >= len(model)))
            or [t for t, _, _ in catalog if model in t] != [title]):
        coverage.clear()
        return False
    full = model.replace(" ", "")
    pieces = [_norm_car_key(w.text).replace(" ", "") for w in parts]
    if coverage and coverage[0] != make:
        coverage.clear()
    wrap = len(pieces) == 2
    exact = (len(pieces) == 1 and len(pieces[0]) >= 7 and full.count(pieces[0]) == 1)
    if wrap:
        tail, head = pieces
        exact = bool(tail and head and len(tail)+len(head) <= len(full)
                     and full.endswith(tail) and full.startswith(head))
    if (not exact or len(plate.names) != len(parts)+1 or min(w.score for w in parts) < .90):
        if not _marquee_occlusion(parts, pieces, full, coverage, catalog, layout.canvas_height/720):
            coverage.clear()
        return False

    def complete():
        return bool(coverage and coverage[1:3] == [0, len(full)] and coverage[3] >= 2)

    if wrap and complete():
        return min(map(len, pieces)) >= 4 or max(map(len, pieces)) >= 7
    for piece in pieces:
        if len(piece) < 7 or full.count(piece) != 1:
            continue
        start = full.index(piece)
        end = start + len(piece)
        if not coverage or min(coverage[2], end) - max(coverage[1], start) < 4:
            coverage[:] = [make, start, end, 1]
        elif start < coverage[1] or end > coverage[2]:
            coverage[:] = [make, min(start, coverage[1]), max(end, coverage[2]), coverage[3]+1]
    return complete()



def clipped_make_proof(rows, selection, catalog):
    """A single stray make glyph on an edge card needs two exact detail reads."""
    card = selection["card"]
    expected = selection.get("performance") or {}
    title = expected.get("model") or ""
    prefix, _, model = _norm_car_key(card.get("vehicle_title")).partition(" ")
    if (card.get("fully_visible") is not False or not re.fullmatch("[A-Z]", prefix)
            or not re.fullmatch("[A-Z0-9]{3,}", model) or not any(c.isdigit() for c in model)
            or not any(c.isalpha() for c in model) or expected.get("reason")
            or title != selection.get("initial_detail_title") or "LEGO" in title):
        return False
    plate = Nameplate.read(rows)
    make, label, _ = _labels(rows)
    if (plate.conflict or len(plate.names) != 2 or not make or not label
            or make.score < .80 or label.score < .95 or not plate.rating or plate.rating < 1000
            or plate.rating != card.get("rating") or plate.rating != expected.get("rating")
            or _norm_car_key(label.text) != model or _norm_car_key(make.text)+" "+model != title):
        return False
    # An extended edition may share the prefix, but never the entire model line.
    key = " " + model.replace("0", "O")
    return [t for t, _, _ in catalog if t.replace("0", "O").endswith(key)] == [title]


def split_score_read(rows, selection):
    """Read a right-aligned thousands group with an overlapping detector box.

    Only for rechecks after both the card and the first detail supplied a full
    score. Never infer a missing digit. Keep the original rows for popup guards.
    """
    expected = (selection.get("performance") or {}).get("rating")
    if not expected or expected != selection["card"].get("rating"):
        return None
    parts = []
    for row in rows:
        pos = center(row.get("box"))
        if not pos or not (840 < pos[0] < 1050 and 108 < pos[1] < 175):
            continue
        text = unicodedata.normalize("NFKC", str(row.get("text", ""))).strip()
        if re.search(r"[0-9/]", text):
            parts.append((pos[0], pos[1], text, row))
    if len(parts) != 3:
        return None
    parts.sort(key=lambda part: part[0])
    (_, y, a, head), (_, ym, b, bridge), (_, yr, c, tail) = parts
    x, _, w, h = head["box"]
    u, _, v, k = bridge["box"]
    r, _, width, height = tail["box"]
    if (not re.fullmatch(r"[1-5][.,]", a) or not re.fullmatch("[0-9]{3}", c)
            or b not in (c[0], "."+c[0], ","+c[0]) or int(a[0]+c) != expected
            or confidence(head) < .95 or confidence(bridge) < .85 or confidence(tail) < .92
            or max(y, ym, yr)-min(y, ym, yr) > 5 or not 132 <= y <= 150
            or not (18 <= min(h,k,height) <= max(h,k,height) <= 40)
            or not (935 <= x < u < x+w < r < u+v < r+width)
            or not 0 < r-x-w <= 16 or not 1020 <= r+width <= 1040):
        return None
    return [dict(row, text=a[0]+c, confidence=min(confidence(head), confidence(tail)))
            if row is tail else row for row in rows]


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


def _verify_detail(frame, words, selection, *, name_rows=None):
    """Compare independent detail OCR to the selected card before authorizing a race."""
    detail = read_mp_detail_status(frame, words, require_verified_fuel=True)
    previous = selection["detail"]
    card = selection["card"]
    plate = Nameplate.read(words if name_rows is None else name_rows, frame=frame)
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
    if model_and_rating and len(names) >= 2:
        # A scrolling suffix is not the whole model. The list can itself
        # drop the leading word of the make. Use the catalogue spelling
        # only as an additional veto, never to supply missing letters.
        make = _norm_car_key(sorted(names)[0][2])
        canonical = (selection.get("performance") or {}).get("model") or ""
        for title in (before, canonical):
            if (make and title.startswith(make+" ") and (title == before or title.endswith(" "+before))
                    and key(name) != key(title)):
                model_and_rating = False
    # Short designations (e.g. IE) cannot identify a car on their own.
    # Bind the complete two-line plate to the full card and catalogue entry.
    if (not model_and_rating and len(names) == 2 and 2 <= len(key(model)) < 4
            and len(key(name)) >= 6 and name.endswith(" "+model)
            and name == before == (selection.get("performance") or {}).get("model")
            and rating and rating == card.get("rating") == selection["performance"].get("rating")):
        model_and_rating = True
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
    if slot := selection.get("car_slot"):
        name = position_title(words if name_rows is None else name_rows)
        perf = selection.get("performance") or {}
        if (not name or slot.get("league") != selection.get("league")
                or not (slot.get("model") == name == selection.get("initial_detail_title") == perf.get("model"))
                or not rating or rating != perf.get("rating") or perf.get("reason")
                or (card.get("rating") and card["rating"] != rating)):
            return "position_detail_changed", evidence
        evidence["title_match"] = True
        return None, evidence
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
    canvas, layout = try_to_height_720p(frame)
    if (type(expected) is not int or type(score) is not int or not 500 <= score < 1000 <= expected
            or expected % 1000 != score or selection["performance"].get("rating") != expected
            or not evidence.get("title_match") or evidence.get("blocked_reason")
            or not evidence.get("fuel_cur") or evidence.get("touchdrive_on") is not True
            or any(evidence.get(k) != prior.get(k) for k in ("fuel_cur", "fuel_max", "touchdrive_on"))
            or label_state(evidence.get("play_button_text"), _DETAIL_PLAY_TOKENS) == "conflict"
            or canvas is None or risk_words(vehicle_risk_rows(words, canvas))):
        return False
    plate = Nameplate.read(words, frame=canvas)
    if plate.conflict or plate.rating != score:
        return False
    # Read the whole score, including the possible leading digit to the left of
    # the detected box. A maximum on the right of a slash is never a substitute.
    rx, ry, rw, rh = layout.roi_xywh_to_canvas((821, 118, 219, 47), "right", v_anchor="top")
    for scale in (2, 3):
        zoom = cv2.resize(canvas[ry:ry+rh, rx:rx+rw], None, fx=scale, fy=scale,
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


def resolve_detail(failure, evidence, words, selection, catalog, previous, index, *, limit=8, frame=None):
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
                evidence.update(title_match=True, model_and_rating_match=True, scrolling_pair=[previous[2], fragment[2]])
                failure = None
            elif index + 1 < limit:
                return DetailDecision(failure, "identity_retry", .1 if fragment else .4, fragment)
    if failure == "vehicle_unverified" and index + 1 < limit:
        return DetailDecision(failure, "identity_retry", .4)
    rating = evidence["rating"]
    if failure == "unsafe_detail" and index + 1 < limit:
        label = (evidence["play_button_text"] or "").upper()
        same_car = (evidence["title_match"] or (rating is not None and rating == selection["card"].get("rating"))
                    or _missing_card_rank_match(plate, selection, catalog))
        from .button_frames import retry_delay
        state = detail_label_state(frame, words, label)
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
    if performance.get("rank_fallback") is True:
        title = _norm_car_key(" ".join(t for _, _, t in sorted(plate.names)))
        if title != performance["model"] or title != _norm_car_key(selection["card"].get("vehicle_title")):
            return DetailDecision("vehicle_unverified")
        if rating != selection["card"].get("rating") or current["reason"] != "below_rank_floor":
            return DetailDecision("rating_changed")
        current = dict(performance)
    evidence["performance"] = current
    return DetailDecision(current["reason"])
