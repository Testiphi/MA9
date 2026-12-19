"""Bounded re-reads of complete, unresolved garage names. Saved pixels only."""
from copy import deepcopy
from difflib import SequenceMatcher
import re

import cv2

from . import global_garage_screen as screen
from .vehicle_screen import _key


def provisional_c(card):
    """A detected C glyph only authorizes a same-card re-read, not a candidate."""
    grade = card["class_observation"]
    pixel = grade.get("pixel_c_observation") or {}
    if (grade.get("value") is None and grade.get("source") == "none"
            and grade.get("reason") == "no_confident_badge_letter_in_roi"
            and not grade.get("source_conflict") and pixel.get("value") == "C"
            and (pixel.get("evidence") or {}).get("accepted") is True):
        return pixel


def _eligible(card):
    grade = card["class_observation"]
    return (card.get("owned") == "owned" and card["identity_status"] == "unknown"
            and card["identity_reasons"] in (["no_confident_catalog_match"], ["no_readable_complete_name"])
            and not card["candidate_ids"] and not card["conflicts"] and not card["geometry_uncertain"]
            and not card["out_of_bounds"] and not any(card["clipped"].values())
            and ((grade.get("value") in screen.CLASS_LABELS and grade.get("source") not in (None, "none"))
                 or provisional_c(card) is not None)
            and not grade.get("source_conflict"))


def _ordered(words, card):
    return sorted(screen._name_items(words, card["card"]), key=lambda word: (word["box"][1], word["box"][0]))


def prepare(image, words, card):
    """Use a full field for missing brands/wrapped names, a full printed row for tiny captions."""
    if not _eligible(card):
        return None
    names = _ordered(words, card)
    if not 1 <= len(names) <= 3:
        return None
    left, top, right, bottom = screen._field_roi(card["card"], "name")
    brand = _key(names[0]["text"])
    # A short marque may have disappeared entirely, leaving only the model.
    recover_brand = len(brand) <= 3 or names[0]["box"][1] >= top + 16
    if recover_brand or len(names) == 3:
        scale = 6 if recover_brand else 3
        crop = cv2.resize(image[top:bottom, left:right], None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        patch = cv2.copyMakeBorder(crop, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=(255, 255, 255))
        return patch, dict(model_crop=[left, top, right, bottom], scale=scale, only_rec=False)
    if not screen._trusted(names[0], .9) or names[0]["box"][1] >= top + 10:
        return None
    if len(names) == 2 and (len(_key(names[1]["text"])) < 15 or names[1]["box"][1] < top+19):
        return None
    # The thin model caption sits below the brand. Its entire version suffix
    # must be read together. The contour checks are made on the original image.
    if brand == "ford" and len(names) == 1 and card["class_observation"]["value"] == "B":
        y0, y1, sy = top+25, top+31, 7
    elif len(names) == 2 and names[1]["box"][1] >= top+24 and names[1]["box"][3] <= 8:
        # The lower caption can be under eight pixels high. Normalize its
        # height without cutting off the version at either end of the row.
        y0, y1, sy = top+25, top+32, 7
    else:
        y0, y1, sy = top+24, top+32, 4
        # Long numeric model prefixes lose the bottoms of digits on some
        # cards. Keep the whole caption and use the same one OCR request.
        model = _key(names[1]["text"]) if len(names) == 2 else ""
        if len(model) >= 18 and sum(c.isdigit() for c in model[:4]) >= 2:
            y1, sy = top+33, 5
    x0, x1 = left+8, left+102
    patch = cv2.resize(image[y0:y1, x0:x1], None, fx=4, fy=sy, interpolation=cv2.INTER_CUBIC)
    return patch, dict(model_crop=[x0, y0, x1, y1], scale=4, scale_y=sy, only_rec=True)


def _version_conflict(words):
    for word in words:
        text = _key(word["text"])
        if ("fd" in text or re.search(r"spec[0-46-9]", text)
                or any(year != "10" for year in re.findall(r"([0-9]{2})th", text))):
            return True
    return False


def exact_rtr_brand(brand_words, box):
    return (len(brand_words) == 1 and brand_words[0]["box"] == box
            and screen._trusted(brand_words[0], .9) and _key(brand_words[0]["text"]) == "ford")


def prepare_rtr(image, words, card, attempts):
    """One same-frame retry for a B Ford with a complete printed caption under a moving highlight."""
    grade = card["class_observation"]
    if (grade.get("value") != "B" or grade.get("source") != "ocr_badge" or not screen._trusted(grade, .9)
            or not _eligible(card) or not any(a.get("words_source") == "saved_long_label_english"
                                               for a in attempts)):
        return None
    primary = _ordered(words, card)
    if not primary or not screen._trusted(primary[0], .9):
        return None
    brand = _key(primary[0]["text"])
    # A rounded final D can prompt another OCR call, but only the exact
    # FORD reading on this same original brand box may qualify.
    if brand not in ("ford", "foro"):
        return None
    prior = primary + [w for a in attempts for w in a["raw_words"]]
    if (_version_conflict(prior) or not any(re.match(r"^([a-z]ustang|mustan[a-z])", _key(w["text"]))
                                            for w in prior) or screen._rtr_body_errors(image, card["card"]) is None):
        return None
    left, top, right, bottom = screen._field_roi(card["card"], "name")
    area = image[top:bottom, left:right]
    for saved, template in ((False, screen._RTR_MODEL_NAME_TEMPLATE), (True, screen._RTR_SAVED_RENDERING_TEMPLATE)):
        h, w = template.shape[:2]
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED))
        if score < .82 or x < 1 or x + w >= area.shape[1] or not 24 <= y <= 26:
            continue
        start = screen._RTR_MODEL_NAME_SOURCE["suffix_start_x"]
        suffix = area[y:y+h, x+start:x+w]
        if cv2.matchTemplate(suffix, template[:, start:], cv2.TM_CCOEFF_NORMED)[0, 0] < .82:
            continue
        # Keep the whole matched caption, including both ends. The native
        # reference has clear margins. The saved rendering is a tighter row.
        pad, sx, sy = (0, 6, 9) if saved else (2, 4, 4)
        crop = [left+x-1, top+y-pad, left+x+w+1, top+y+h+pad]
        x0, y0, x1, y1 = crop
        blue = cv2.resize(image[y0:y1, x0:x1, 0], None, fx=sx, fy=sy, interpolation=cv2.INTER_CUBIC)
        mapping = dict(model_crop=crop, scale=sx, scale_y=sy, only_rec=True, review_ink=True,
                       saved_rendering=saved)
        if brand != "ford":
            mapping["brand_box"] = primary[0]["box"]
        return cv2.cvtColor(blue, cv2.COLOR_GRAY2BGR), mapping


def _long_name_identity(names, primary, grade, catalog):
    """Refuse truncations, numeric changes, close siblings and competing full names."""
    brand = _key(names[0]["text"])
    observed = _key(" ".join(w["text"] for w in names))
    if (not brand or len(observed) - len(brand) < 15 or not screen._trusted(names[0], .9)
            or not all(screen._trusted(w, .8) for w in names[1:])):
        return None
    identity = screen.resolve_identity(observed, grade, catalog)
    if identity["status"] != "unique" or len(identity["candidates"]) != 1:
        return None
    words = identity["candidate"]["title"].split()
    title = _key(" ".join(words))
    if (len(observed) != len(title)
            or not any(brand == _key(" ".join(words[:i])) for i in range(1, len(words)))):
        return None
    changes = [(a, b) for a, b in zip(observed, title) if a != b]
    if (len(changes) > 2 or changes and len(title) < 20
            or any((a.isdigit() or b.isdigit()) and (a, b) not in {("o", "0"), ("s", "5")}
                   for a, b in changes)):
        return None
    old = _key(" ".join(w["text"] for w in primary))
    if len(old) > len(brand) and (SequenceMatcher(None, old, title).ratio() < .70
            or len(old) > len(title) and old.startswith(title)
            or len(old) == len(title) and any(a != b and a.isdigit() and b.isdigit()
                                               for a, b in zip(old, title))):
        return None
    for entry in catalog:
        if entry["id"] == identity["candidate"]["id"]:
            continue
        other = _key(entry["title"])
        if not other:
            continue
        # An OCR crop cannot take a suffix away. The earlier reading must
        # not already be an exact alternative (including an ordinary version).
        if other.startswith(title) or other == old or other == observed:
            return None
        if title.startswith(other) and not observed[len(other):].startswith(title[len(other):len(other)+3]):
            return None
        if len(other) == len(title) and sum(a != b for a, b in zip(other, title)) <= 2:
            return None
    return identity


def adopt(image, words, catalog, card, local, mapping, *, badge_words=(), parser_flags=None, brand_words=()):
    """Keep non-name fields untouched. Never consult a neighbour or prior inventory."""
    receipt = {"adopted": False, "reason": "ineligible_primary", "method_version": "saved_long_label_v1"}
    if not _eligible(card):
        return card, receipt
    primary = _ordered(words, card)
    if not primary:
        return card, receipt
    names = _ordered(local, card)
    if mapping["only_rec"]:
        if len(local) != 1 or len(names) != 1 or not screen._trusted(primary[0], .9):
            return card, receipt
        names = [primary[0], *names]
    if mapping.get("review_ink"):
        if mapping.get("brand_box"):
            if (mapping["brand_box"] != primary[0]["box"]
                    or not exact_rtr_brand(brand_words, mapping["brand_box"])):
                return card, receipt
            names[0] = brand_words[0]
        if (len(names) != 2 or _key(names[0]["text"]) != "ford"
                or card["class_observation"].get("value") != "B" or _version_conflict(primary + names)):
            return card, receipt
        receipt["method_version"] = "saved_rtr_complete_blue_caption_v1"
    if not 2 <= len(names) <= 3:
        return card, receipt
    first = _key(primary[0]["text"])
    brand = _key(names[0]["text"])
    if (first != brand and screen._trusted(primary[0]) and
            any(_key(row["title"]).startswith(first) for row in catalog)):
        receipt["reason"] = "existing_valid_brand_field_conflict"
        return card, receipt
    evidence = screen._complete_name_pixels(image, [names[0], names[-1]], card["card"],
                                            photo_corroboration=True, allow_model_terminal_period=True)
    receipt["name_panel"] = evidence
    if not evidence.get("name_panel_complete"):
        receipt["reason"] = "local_name_not_complete"
        return card, receipt
    px, py, pw, ph = evidence["panel"]
    if (any(not (px-2 <= x and py-2 <= y and x+w <= px+pw+2 and y+h <= py+ph+2)
            for x, y, w, h in (v["box"] for v in names))
            or any(b["box"][1] - a["box"][1] < 6 for a, b in zip(names, names[1:]))):
        return card, receipt
    provisional = provisional_c(card)
    grade = provisional or card["class_observation"]
    contract = None
    if brand == "ford" and len(names) == 2 and grade["value"] == "B":
        if any("fd" in _key(row["text"]) for row in (*primary, *names)):
            receipt["reason"] = "conflicting_version_text"
            return card, receipt
        original = screen.resolve_identity(" ".join(card["name_text"]), "B", catalog)
        identity, contract = screen._rtr_complete_model_image_identity(
            image, names, card["card"], catalog, original, grade, review_small_label=True,
            review_ink=mapping.get("review_ink", False), _saved_rendering=mapping.get("saved_rendering", False))
    elif brand == "formulae" and grade["value"] == "A":
        identity, contract = screen._remaining_complete_label_image_identity(
            image, names, card["card"], catalog, grade, review_small_label=True)
    else:
        identity = _long_name_identity(names, primary, grade["value"], catalog)
    if identity is None:
        receipt["reason"] = "local_candidate_not_supported_original_identity_contract"
        return card, receipt
    result = deepcopy(card)
    if provisional:
        # Require the OCR letter, square, independent pixel glyph and the
        # original resolver on the new name to agree on this frame.
        if len(badge_words) != 1 or not screen._trusted(badge_words[0], .9):
            return card, receipt
        roi = screen._field_roi(card["card"], "name")
        alternative = [w for w in words if not screen._inside(w, roi)] + names
        result, check = screen.adopt_selective_roi(
            image, alternative, catalog, card, "badge", badge_words, parser_flags=parser_flags)
        if (not check["adopted"] or result["class_observation"]["value"] != provisional["value"]
                or check["candidate_id"] != identity["candidate"]["id"]):
            return card, receipt
        receipt["badge_review"] = check
    receipt.update(adopted=True, reason="same_frame_name_box_supported_original_contract",
                   candidate_id=identity["candidate"]["id"], primary_words=primary,
                   local_words=names, image_contract=contract)
    _, name_text, name_boxes = screen._observed_name_fields(names)
    result.update(identity_status="unique", candidate=identity["candidate"], candidate_ids=identity["candidates"],
                  identity_reasons=identity["reasons"], identity_basis=identity["basis"],
                  name_text=name_text, name_boxes=name_boxes,
                  name_completeness_evidence=contract or evidence)
    result.setdefault("processing_name_adoption_receipts", []).append(deepcopy(receipt))
    return result, receipt
