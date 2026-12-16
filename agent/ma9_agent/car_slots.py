"""Opt-in vehicle position hints. A number can locate a card, never prove a car."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

import cv2


def model_key(title):
    return "".join(c for c in unicodedata.normalize("NFKC", title).casefold() if c.isalnum())


def slot_number(value):
    if type(value) is not int or not 1 <= value <= 200:
        raise ValueError("选车顺位须为 1 到 200 的整数")
    return value


def unique_entries(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("选车顺位配置中存在重复项")
        result[k] = v
    return result


def read_slots(root, scope):
    """A local file is optional. Never borrow another event's vehicle order."""
    path = Path(root) / "config/car-slots.json"
    if not path.is_file():
        return {}
    if path.stat().st_size > 65536:
        raise ValueError("选车顺位配置过大")
    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_entries)
    if not isinstance(data, dict) or not isinstance(data.get(scope, {}), dict):
        raise ValueError("选车顺位须按玩法填写车型和顺位")
    indexed = {}
    for name, ordinal in data.get(scope, {}).items():
        key = model_key(name)
        if not key or len(name) > 120 or key in indexed or ordinal in indexed.values():
            raise ValueError("选车顺位的车型或编号重复或无效")
        indexed[key] = slot_number(ordinal)
    return indexed


def interface_slots(context):
    """An inactive child field can survive in MFA. Only the selected mode enables it."""
    read = getattr(context, "get_node_data", None)
    if not callable(read):
        return None

    def node(name):
        info = read(name) or {}
        if not isinstance(info, dict):
            return {}
        return info.get("attach") or {}

    mode = node("通用_配置_顺位模式").get("slot_mode", "local")
    if mode == "local":
        return None
    if mode == "off":
        return {}
    if mode != "number":
        raise ValueError("选车顺位模式无效")
    entry = node("通用_配置_指定顺位")
    title = entry.get("slot_car")
    if not isinstance(title, str) or not model_key(title) or len(title) > 120:
        raise ValueError("顺位兜底需要完整英文车名")
    return {model_key(title): slot_number(entry.get("slot_number"))}


def choose_hint(root, scope, allowed, explicit=None, *, context=None):
    """Bind a requested position to an already allowed target, never expand that list."""
    allowed = list(allowed)
    if explicit is not None:
        if len(allowed) != 1:
            raise ValueError("直接指定顺位时只能有一个目标车型")
        return allowed[0], slot_number(explicit)
    slots = interface_slots(context)
    if slots is None:
        slots = read_slots(root, scope)
    for car in allowed:
        if model_key(car) in slots:
            return car, slots[model_key(car)]


def displacement(before, after):
    """Measure a leftward, overlapping drag. Two independent patches must agree."""
    shifts = []
    for y in (263, 501):
        patch = before[y : y + 103, 666:1010]
        if patch.size == 0 or cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY).std() < 12:
            continue
        scores = cv2.matchTemplate(after[y : y + 103, :1030], patch, cv2.TM_CCOEFF_NORMED)
        _, peak, _, (x, _) = cv2.minMaxLoc(scores)
        scores[:, max(0, x - 28) : x + 29] = -1
        if peak < 0.94 or peak - scores.max() < 0.025:
            return None
        shifts.append(666 - x)
    if len(shifts) != 2 or abs(shifts[0] - shifts[1]) > 2 or not 0 <= min(shifts) <= max(shifts) <= 625:
        return None
    return round(sum(shifts) / 2)


def daily_head(frame):
    """Daily cards start at x=96, including blue and gold frames. Check both rows."""
    if frame.shape != (720, 1280, 3):
        return False
    for y in (210, 453):
        band = frame[y : y + 186]
        if (band[:, 49:89].max(axis=2) < 105).mean() < 0.92:
            return False
        edge = cv2.absdiff(band[:, 93:101], band[:, 87:95]).max(axis=2)
        if (edge > 65).mean(axis=0).max() < 0.78:
            return False
    return True


def daily_card(frame, rows, number, shifted, title, catalog):
    from . import daily_event_screen as screen
    from .mp_event_selection import card_warning

    col, row = divmod(slot_number(number) - 1, 2)
    tx, ty = 236 + col * 475 - shifted, (314, 557)[row]
    cards = [
        c
        for c in screen.fueled_cards(frame, rows)
        if c.y == ty and abs(c.x - tx) <= 6 and 145 <= c.x <= 1050
    ]
    if len(cards) != 1:
        return None
    card = cards[0]
    left, top = card.x - 140, card.y - 119
    labels = screen.text_in(rows, (left, top, min(left + 460, 1280), top + 230), 0)
    if re.search("购买|升星|升级|解锁|锁定|未拥有|广告|不可用|补充|补油|加油|钥匙", labels):
        return None
    if card_warning(frame, left, top):
        return None
    known = screen.identify(card.title, catalog) if card.title else None
    if known and model_key(known) != model_key(title):
        return None
    return card


def series_positions(pages, trial):
    """Track complete columns in an existing survey. Reject missing or ambiguous overlap."""
    positions, occupied = {}, {}
    previous = {}
    for page_no, page in enumerate(pages):
        if not page:
            return {}
        columns = []
        for info in sorted(page, key=lambda item: item["box"][0]):
            x, y, width, height = info["box"]
            if not 446 <= width <= 460 or height < 220 or y not in (195, 432):
                return {}
            if not columns or x - columns[-1][0] > 6:
                if columns and abs(x - columns[-1][0] - (591 if trial else 463)) > 8:
                    return {}
                columns.append((x, {}))
            cars = columns[-1][1]
            if y in cars:
                return {}
            cars[y] = info
        if not page_no:
            if abs(columns[0][0] - 210) > 8:
                return {}
            first = columns[0][1].values()
            if trial and not any(i.get("required_league") == "小白" for i in first):
                return {}
            offset = 0
        else:
            # Overlap is measured by a known vehicle and row, not by how
            # many swipes the controller sent. A hole never renumbers a car.
            offsets = {
                previous.get(i.get("vehicle_id")) - 2 * j - (1 if y == 195 else 2)
                for j, (_, cars) in enumerate(columns)
                for y, i in cars.items()
                if i.get("vehicle_id") in previous
            }
            if len(offsets) != 1:
                return {}
            offset = offsets.pop()
            if offset < 0 or offset % 2:
                return {}
        previous = {}
        for j, (_, cars) in enumerate(columns):
            for y, info in cars.items():
                vid = info.get("vehicle_id")
                if not vid:
                    continue
                slot = offset + 2 * j + (1 if y == 195 else 2)
                if positions.get(vid, slot) != slot or occupied.get(slot, vid) != vid:
                    return {}
                previous[vid] = positions[vid] = slot
                occupied[slot] = vid
    return positions


def series_fallback(options, mapping, pages, trial):
    if not mapping or not options:
        return None
    positions = series_positions(pages, trial)
    for car in options:
        number = mapping.get(model_key(car.title))
        if number and positions.get(car.vehicle_id) == number:
            return car, number


def classic_target(mapping, catalog, priorities, aliases, ordered):
    """Bind a configured order only to a unique catalog model inside this playlist."""
    if not mapping or not catalog:
        return None
    from .mp_card_screen import match_priority_car_index

    candidates = []
    for key, ordinal in mapping.items():
        models = [title for title, _, _ in catalog if model_key(title) == key]
        if len(models) != 1:
            continue
        index = match_priority_car_index(models[0], priorities, aliases=aliases)
        if ordered and index is None:
            continue
        candidates.append((index if index is not None else len(priorities), ordinal, models[0]))
    if candidates:
        _, ordinal, model = min(candidates)
        return model, ordinal


def classic_card(view, ordinal, offset):
    """Only owned-list, fully visible cards in the anchored league."""
    col, row = divmod(slot_number(ordinal) - 1, 2)
    x = 210 + 463 * col - offset
    cards = [
        c
        for c in view["cards"]
        if c.fully_visible and abs(c.box[0] - x) <= 7 and c.box[1] == (195, 432)[row]
    ]
    if len(cards) != 1 or any(330 <= d <= x + 450 for d in view["dividers"]):
        return None
    card = cards[0]
    if not card.is_event_free_try and card.fuel_status == "HAS_OIL" and card.rating:
        return card
