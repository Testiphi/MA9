"""Global garage only. Pure observations, with no navigation or purchase capability."""
from __future__ import annotations

import re
import unicodedata

import cv2
import numpy as np

from .currency_guard import is_forbidden_purchase_visual
from .garage_stars import observe_stars, possible_banner, upgrade_ribbon_pixels, valid_pair
from .global_garage_screen import PAGE_GARAGE_LIST, classify_page, detect_card_boxes
from .mp_stats import parse_top_bar_currencies
from .popup_recognition import classify_common_popup
from .screen_evidence import back_arrow, center, compact, confidence, merged
from .screen_risk import PRICE_OR_CONFIRMATION, risk_words, store_grid
from .user_garage_processing import initial_list_read, owned_parser_flags, project_card, review_list_names
from .vehicle_detail_stars import confirmed_star_row, detail_stars
from .vehicle_screen import normalize_vehicle_key as key

FULL = (0, 0, 1280, 720)
BACK = (38, 30)
# This point is inside the car photograph, away from fuel, banner and blueprints.
PHOTO = (138, 113)


def vehicle_bounds(root, catalog):
    """The same unique domestic title, grade and star curve used in vehicle selection."""
    from .duel_selection import duel_limits
    limits = duel_limits(root, include_base=True)
    result = {}
    for car in catalog:
        row = limits.get(car["title"])
        if row and row[2] == car["class"]:
            result[car["id"]] = dict(title=car["title"], grade=row[2], cap=row[1],
                                     top=row[0], tier_ranks=row[3], stock=row[4])
    return result


def complete(box):
    if not isinstance(box, (list, tuple)) or len(box) != 4 or not all(type(n) is int for n in box):
        return False
    x, y, w, h = box
    return (0 <= x <= 1280-w and y in (225, 441) and 397 <= w <= 402 and 197 <= h <= 201)


def slots(frame):
    if frame.shape != (720, 1280, 3) or classify_page(frame)["page"] != PAGE_GARAGE_LIST:
        return []
    return [s["box"] for s in detect_card_boxes(frame) if complete(s["box"])
            and not (s["clipped_left"] or s["clipped_right"] or s["geometry_uncertain"])]


def artwork(frame, box):
    x, y = box[:2]
    scaled = cv2.resize(frame[y+9:y+144, x+276:x+384], (82, 101), interpolation=cv2.INTER_AREA)
    return scaled[8:73, 6:76].copy()


def similarity(left, right):
    if left.shape != right.shape or min(left.std(), right.std()) < 8:
        return -1.
    return float(cv2.matchTemplate(left, right, cv2.TM_CCOEFF_NORMED)[0, 0])


def candidates(frame, boxes, visited):
    for box in sorted(boxes, key=lambda b: (b[0], b[1])):
        x, y = box[:2]
        if not possible_banner(frame[y:y+28, x:x+200]):
            continue
        # Photo matching can save redundant OCR but never supplies an identity.
        thumb = artwork(frame, box)
        if not any(similarity(thumb, previous) >= .93 for previous in visited):
            yield box


def same_slot(before, after, box, current):
    if not (complete(box) and complete(current) and max(abs(a-b) for a, b in zip(box, current)) <= 2):
        return False
    x, y = box[:2]
    u, v = current[:2]
    first = before[y+71:y+160, x+24:x+247]
    second = after[v+71:v+160, u+24:u+247]
    return (float(cv2.absdiff(first, second).mean()) < 12
            and similarity(artwork(before, box), artwork(after, current)) >= .93)


def matched_slot(before, after, box, boxes):
    found = [other for other in boxes if same_slot(before, after, box, other)]
    if len(found) == 1:
        return found[0]


def neighbor(before, after, box, old, new):
    # One additional, distinct fully visible car must have remained at its own position.
    for other in sorted(old, key=lambda b: abs(b[0]-box[0]) + abs(b[1]-box[1])):
        if (other != box and similarity(artwork(before, box), artwork(before, other)) < .90
                and matched_slot(before, after, other, new)):
            return other


def read_list(frame, catalog, preparation, ocr):
    boxes = detect_card_boxes(frame)
    flags = owned_parser_flags(preparation)
    page, words, _, _ = initial_list_read(frame, boxes, catalog, flags, ocr, lambda: False)
    if page.get("page") != PAGE_GARAGE_LIST or not page.get("supported"):
        return []
    cards = page["cards"]
    if "english_v4" in getattr(ocr, "named_model_pins", {}):
        selected = {i for i, card in enumerate(cards) if complete(card["card"])
                    and observe_stars(frame, card)[1] and not project_card(card, catalog)[0]}
        if selected:
            review_list_names(frame, words, cards, catalog, flags, [], ocr, lambda: False,
                              selected=selected, limit=2)
    return cards


def list_target(frame, cards, box, catalog, bounds):
    found = [card for card in cards if card.get("card") == box]
    if len(found) != 1 or not complete(box):
        return
    card = found[0]
    if card.get("stars") is not None or type(card.get("fuel")) is not int:
        return
    lit, cover = observe_stars(frame, card)
    if lit or not cover:
        return
    vid, _ = project_card(card, catalog)
    entry = bounds.get(vid)
    if not entry or not entry["cap"] or not entry["top"]:
        return
    grade = card.get("class_observation") or {}
    score = card.get("performance")
    if (grade.get("source_conflict") or grade.get("value") not in (None, entry["grade"])
            or not isinstance(score, list) or len(score) != 2 or not all(type(n) is int for n in score)
            or not entry.get("stock", 100) <= score[0] <= score[1] <= entry["top"]):
        return
    return dict(vehicle_id=vid, title=entry["title"], grade=entry["grade"], cap=entry["cap"],
                score=score, cover=cover)


def has_upgrade_label(rows):
    return any(compact(r.get("text")).rstrip("!！") == "升星就绪" for r in rows if isinstance(r, dict))


def _banner_label(frame, row, cards):
    # Resolve the list ribbon, never remove it from the risk/price checks.
    if compact(row.get("text")).rstrip("!！") != "升星就绪" or confidence(row) < .85:
        return False
    if not center(row.get("box")):
        return False
    x, y, w, h = row["box"]
    for card in cards:
        left, top, width, height = card["card"]
        if not (left+25 <= x < x+w <= left+163 and top-3 <= y < y+h <= top+31):
            continue
        if complete(card["card"]):
            return observe_stars(frame, card)[1] == "upgrade_ready"
        # A right-clipped neighbour can show its *whole* ribbon. The full-screen
        # OCR must locate the exact caption inside it, and both rows must end at
        # this same edge. It remains excluded from all candidates and estimates.
        if (top in (225, 441) and height in (198, 199) and width >= 200 and left+width == 1280
                and card.get("clipped", {}).get("right") and not card.get("conflicts")
                and any(c["card"][0] == left and c["card"][1] == (441 if top == 225 else 225)
                        and c.get("clipped", {}).get("right") for c in cards)
                and upgrade_ribbon_pixels(frame[top:top+28, left:left+200])):
            return True
    return False


def guard_wallet(frame, rows, cards=()):
    """All words, including weak hits, can veto. No dismissal or exemption for spend words."""
    if (not rows or risk_words(rows) or store_grid(rows) or is_forbidden_purchase_visual(frame)
            or PRICE_OR_CONFIRMATION.search(merged(rows))
            or re.search("稍后查看|不再提示|点按任意|点击任意|解锁车辆|重新登录", merged(rows))):
        return
    popup_rows = [r for r in rows if not _banner_label(frame, r, cards)] if cards else rows
    if (re.search("升星|STARUP|UNLOCKCAR", merged(popup_rows))
            or classify_common_popup(popup_rows, frame=frame, inspect_loading_overlay=True)):
        return
    wallet = parse_top_bar_currencies(rows, frame=frame)
    if (all(type(wallet.get(k)) is int and wallet[k] >= 0 for k in ("blue_tokens", "coins"))
            and parse_top_bar_currencies(reversed(rows), frame=frame) == wallet):
        return wallet["blue_tokens"], wallet["coins"]


def list_layout(frame, words):
    text = merged(words)
    return (frame.shape == (720, 1280, 3) and back_arrow(frame)
            and "车库等级" in text and "仓库" in text and len(slots(frame)) >= 2)


def detail_layout(frame, words):
    if not garage_controls(frame):
        return False
    text = merged(words)
    return (not re.search("TOUCHDRIVE|规定车辆|开始|选择|比赛|对手|挑战|出战|SELECT|PLAY|RACE", text)
            and "性能分" in text
            and sum(s in text for s in ("最大速度", "加速", "操控性", "氮气")) >= 3)


def garage_controls(frame):
    if frame.shape != (720, 1280, 3) or not back_arrow(frame):
        return False
    # Global garage has two white workshop controls and no drive/selection panel.
    # Testing their position also excludes the raised, shorter multiplayer footer.
    return bool(np.mean(frame[624:691, 78:298].min(axis=2) > 214) > .83
            and np.mean(frame[624:691, 315:426].min(axis=2) > 214) > .83
            and np.mean(frame[686:694, 79:298].min(axis=2) > 214) > .86
            and np.mean(frame[600:700, 800:1240, 1] > 205) < .055
            and np.mean(frame[110:154, 1040:1083].min(axis=2) > 210) > .40
            and np.mean(frame[108:155, 1103:1149].min(axis=2) > 210) > .40
            and np.mean(frame[108:155, 1167:1212].min(axis=2) > 210) > .28)


def _rating(row):
    raw = unicodedata.normalize("NFKC", str(row.get("text", ""))).replace(" ", "")
    if confidence(row) >= .78 and re.fullmatch(r"(?:\d,?)?\d{3}/(?:\d,?)?\d{3}", raw):
        return [int(part.replace(",", "")) for part in raw.split("/")]


def _grade_and_rank(rows, target):
    letters = set()
    for row in rows:
        point = center(row.get("box"))
        if not point:
            continue
        x, y = point
        if 1038 <= x <= 1086 and 108 <= y <= 159 and confidence(row) >= .80:
            letters.add(compact(row["text"]).upper())
        if 820 <= x <= 1037 and 116 <= y <= 163:
            value = _rating(row)
            if value and value != target["score"]:
                return False
    return letters == {target["grade"]}


def read_detail(frame, rows, target, before, box, other_boxes, ocr):
    """An independent name (possibly scrolling), class, two ratings, art and two star readers."""
    if not detail_layout(frame, rows) or not _grade_and_rank(rows, target):
        return
    return read_fields(frame, target, before, box, other_boxes, ocr)


def read_fields(frame, target, before, box, other_boxes, ocr):
    """Deterministic field check for both the guarded visit and saved pixels."""
    art = frame[98:163, 81:151]
    score = similarity(artwork(before, box), art)
    others = [similarity(artwork(before, b), art) for b in other_boxes if b != box]
    if score < .89 or not others or score - max(others) < .08:
        return
    ranks = ocr(frame, (830, 122, 214, 41))
    if len(ranks) != 1 or _rating(ranks[0]) != target["score"]:
        return
    parts = ocr(frame, (170, 107, 303, 58))
    if len(parts) != 2 or min(confidence(r) for r in parts) < .85:
        return
    parts = sorted(parts, key=lambda r: r["box"][1])
    if not all(center(r.get("box")) for r in parts):
        return
    brand_line, model_line = (center(r["box"])[1] for r in parts)
    if not 105 <= brand_line < 132 <= model_line <= 164:
        return
    make, model = (key(r["text"]) for r in parts)
    if not make or not model:
        return
    stars = detail_stars(frame)
    pair = list(stars) if valid_pair(stars) and confirmed_star_row(frame, *stars) else None
    return dict(name=[make, model], stars=pair, score=target["score"], grade=target["grade"])


def same_title(first, second, target, catalog):
    """Two complete names or a unique, long overlap. No edit distance or ranking tie-break."""
    make, a = first
    brand, b = second
    if not make or not a or not b or make != brand:
        return False
    possible = {make+a} if a == b else set()
    for left, right in ((a, b), (b, a)):
        for overlap in range(8, min(len(left), len(right))):
            if (overlap >= .65*max(len(left), len(right))
                    and left[-overlap:] == right[:overlap]):
                possible.add(make+left+right[overlap:])
    return [c["id"] for c in catalog if key(c["title"]) in possible] == [target["vehicle_id"]]


def title_frames(readings, target, catalog):
    """Shortest valid suffix of an uninterrupted detail streak, ending at the latest frame."""
    names = [r["name"] for r in readings]
    if len(names) < 2:
        return 0
    if same_title(*names[-2:], target, catalog):
        return 2
    # A long marquee may need more than two views. Every slice must be literal,
    # uniquely placed, in order, and cover the entire title without filling gaps.
    make, _ = names[-1]
    title = key(target["title"])
    if (not make or not title.startswith(make)
            or [c["id"] for c in catalog if key(c["title"]) == title] != [target["vehicle_id"]]):
        return 0
    model = title[len(make):]
    spans = []
    for brand, part in reversed(names):
        if (brand != make or len(part) < 8 or model.count(part) != 1):
            return 0
        start = model.index(part)
        end = start + len(part)
        if spans:
            left, right = spans[-1]
            overlap = min(right, end) - max(start, left)
            if overlap < 5 or 2*overlap < min(len(part), right-left):
                return 0
        spans.append((start, end))
        if len(spans) < 3 or len({a for a, _ in spans}) < 3:
            continue
        ordered = sorted(spans)
        if (ordered[0][0] == 0 and ordered[-1][1] == len(model)
                and (ordered == spans or ordered == spans[::-1])):
            return len(spans)
    return 0
