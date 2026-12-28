"""Player-defined vehicle positions. Only the current list determines the layout."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

import cv2

from .viewport import layout_of_frame, template_scales


def parse_car_slot_spec(text, *, max_per_range: int = 200, max_total: int = 500, max_slot: int | None = None):
    from .engine.car_picker.slot_ranges import parse_car_slot_spec as _impl
    return _impl(text, max_per_range=max_per_range, max_total=max_total, max_slot=max_slot)


def _is_canonical_expand_canvas(frame) -> bool:
    if getattr(frame, "ndim", 0) != 3 or frame.shape[2] != 3:
        return False
    h, w = int(frame.shape[0]), int(frame.shape[1])
    return (h == 720 and 1280 <= w <= 2160) or (w == 1280 and 720 <= h <= 1080)


def model_key(title):
    return "".join(c for c in unicodedata.normalize("NFKD", title).casefold() if c.isalnum())


class SlotOrder(tuple):
    """Explicit positions only. Never implicitly replace a failed order with other cars."""


class LeagueOrders(dict):
    """Only a named, explicitly configured player league owns its list."""


def league_order(value):
    # Optional total counts the occupied positions, including empty-tank
    # cars. It is never inferred from the personal garage or another tier.
    if not isinstance(value, str):
        return slot_order(value)
    sequence, sep, total = unicodedata.normalize("NFKC", value).partition("/")
    order = slot_order(sequence)
    if sep:
        if not re.fullmatch(r"[1-9][0-9]{0,2}", total.strip()):
            raise ValueError("斜杠后请填写该段位仅拥有列表的总车数")
        order.total = slot_number(int(total))
        if max(order) > order.total:
            raise ValueError("选车顺位超出该段位总车数")
    return order


def slot_order(value):
    if isinstance(value, str):
        text = re.sub(r"\s*[-－–—~～]\s*", "-", unicodedata.normalize("NFKC", value).strip())
        token = r"[1-9][0-9]{0,2}(?:-[1-9][0-9]{0,2})?"
        if not re.fullmatch(rf"{token}(?:(?:\s*[,、;]\s*|\s+){token})*", text):
            raise ValueError("请按优先顺序填写顺位，多个编号用逗号或短横线区间分隔")
        expanded = []
        for part in re.findall(token, text):
            if "-" in part:
                lo, hi = (int(x) for x in part.split("-", 1))
                if lo > hi or hi > 200 or hi - lo + 1 > 200:
                    raise ValueError("选车顺位区间无效")
                expanded.extend(range(lo, hi + 1))
            else:
                expanded.append(int(part))
        value = expanded
    if not isinstance(value, (list, tuple)) or not 1 <= len(value) <= 200:
        raise ValueError("请至少填写一个选车顺位")
    order = SlotOrder(slot_number(n) for n in value)
    if len(set(order)) != len(order):
        raise ValueError("选车顺位不能重复")
    return order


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
    if scope.startswith("classic.") and isinstance(data, dict) and isinstance(data.get(scope), str):
        return league_order(data[scope])
    if isinstance(data, dict) and isinstance(data.get(scope), list):
        return slot_order(data[scope])
    if not isinstance(data, dict) or not isinstance(data.get(scope, {}), dict):
        raise ValueError("选车顺位须按玩法填写车型和顺位")
    indexed = {}
    for name, ordinal in data.get(scope, {}).items():
        key = model_key(name)
        if not key or len(name) > 120 or key in indexed or ordinal in indexed.values():
            raise ValueError("选车顺位的车型或编号重复或无效")
        indexed[key] = slot_number(ordinal)
    return indexed


def interface_slots(context, *, scope=None):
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
    if mode == "order":
        if scope in ("classic", "trial"):
            return {}
        return slot_order(node("通用_配置_指定顺位").get("slot_order"))
    if mode in ("classic", "trial"):
        if scope is not None and scope != mode:
            return {}
        from .models import League
        from .mp_event_screen import TRIAL_TIERS
        labels = [league.label for league in League] if mode == "classic" else TRIAL_TIERS
        entry = node("通用_配置_指定顺位")
        orders = LeagueOrders()
        for i, label in enumerate(labels):
            raw = entry.get(f"{mode}_{i}", "")
            if not isinstance(raw, str):
                raise ValueError("请按段位填写选车顺位")
            if raw.strip():
                orders[label] = (league_order if mode == "classic" else slot_order)(raw)
        return orders
    if mode != "number":
        raise ValueError("选车顺位模式无效")
    entry = node("通用_配置_指定顺位")
    title = entry.get("slot_car")
    if not isinstance(title, str) or not model_key(title) or len(title) > 120:
        raise ValueError("顺位兜底需要完整英文车名")
    return {model_key(title): slot_number(entry.get("slot_number"))}


def choose_hint(root, scope, allowed, explicit=None, *, context=None, order=None):
    """Separate a direct position order from an optional, model-bound fallback."""
    allowed = list(allowed)
    if order is not None:
        if explicit is not None:
            raise ValueError("不能同时指定两组选车顺位")
        return slot_order(order)
    if explicit is not None:
        if len(allowed) != 1:
            raise ValueError("直接指定顺位时只能有一个目标车型")
        return allowed[0], slot_number(explicit)
    slots = interface_slots(context, scope=scope)
    if slots is None:
        slots = read_slots(root, scope)
    if isinstance(slots, SlotOrder):
        return slots
    for car in allowed:
        if model_key(car) in slots:
            return car, slots[model_key(car)]


def overlap_patches(frame, *, wide=False):
    """Both rows must carry enough texture for the chosen drag distance."""
    if not _is_canonical_expand_canvas(frame):
        return []
    layout = layout_of_frame(frame)
    dx = int(round(layout.x_to_canvas(0, "center")))
    r0, r1 = (995, 1223) if wide else (666, 1010)
    start, end = r0 + dx, r1 + dx
    patches = []
    for ref_y in (263, 501):
        y = int(round(layout.y_to_canvas(ref_y, "center")))
        patch = frame[y : y + 103, start:end]
        if patch.size == 0 or cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY).std() < 12:
            return []
        patches.append((y, start, end, patch))
    return patches


def displacement(before, after, *, wide=False):
    """Measure a leftward, overlapping drag. Two independent patches must agree."""
    if not _is_canonical_expand_canvas(before) or after.shape != before.shape:
        return None
    return matched_shift(overlap_patches(before, wide=wide), after, 974 if wide else 625)


def matched_shift(patches, after, limit):
    """A repeated texture or two rows that disagree cannot authorize a correction."""
    shifts = []
    for y, start, end, patch in patches:
        lane = after[y:y + patch.shape[0], :min(after.shape[1], end + 20)]
        scores = cv2.matchTemplate(lane, patch, cv2.TM_CCOEFF_NORMED)
        _, peak, _, (x, _) = cv2.minMaxLoc(scores)
        scores[:, max(0, x - 28) : x + 29] = -1
        if peak < 0.94 or peak - scores.max() < 0.025:
            return None
        shifts.append(start - x)
    if len(shifts) != 2 or abs(shifts[0] - shifts[1]) > 2 or not 0 <= min(shifts) <= max(shifts) <= limit:
        return None
    return round(sum(shifts) / 2)


def stationary(before, after):
    """No OCR while coasting. Compare car bodies in both rows before another action."""
    if not _is_canonical_expand_canvas(before) or after.shape != before.shape:
        return False
    layout = layout_of_frame(before)
    dx = int(round(layout.x_to_canvas(0, "center")))
    for ref_y in (261, 502):
        y = int(round(layout.y_to_canvas(ref_y, "center")))
        a, b = before[y : y + 101], after[y : y + 101]
        if (cv2.absdiff(a[:, 143 + dx : 1191 + dx : 2], b[:, 143 + dx : 1191 + dx : 2]).max(axis=2) > 18).mean() < .015:
            continue
        # Animated foil highlights move while the car itself stays put.
        # Both halves must independently peak at zero, with detailed texture.
        for rx in (163, 671):
            x = rx + dx
            patch = a[:, x : x + 448]
            if cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY).std() < 12:
                return False
            scores = cv2.matchTemplate(b[:, x - 6 : x + 454], patch, cv2.TM_CCOEFF_NORMED)
            _, peak, _, point = cv2.minMaxLoc(scores)
            if point != (6, 0) or peak < .97:
                return False
    return True


def stationary_with_wallet(before, after):
    """Protect both rows and the currency bar up to the final pre-input capture."""
    if not stationary(before, after):
        return False
    # The animated free pack begins at x=1007 (16:9) / x=1244 (20:9), outside both balance fields.
    layout = layout_of_frame(before)
    rect = (550, 8, 916, 52) if layout.is_ultrawide else (635, 8, 1003, 52)
    x0, y0, x1, y1 = layout.bounds_ltrb_to_canvas(rect, "right", v_anchor="top")
    wallet = cv2.absdiff(before[y0:y1, x0:x1], after[y0:y1, x0:x1])
    return (wallet.max(axis=2) > 18).sum() <= 6


def daily_head(frame):
    """Daily cards start at x=96, including blue and gold frames. Check both rows."""
    if not _is_canonical_expand_canvas(frame):
        return False
    layout = layout_of_frame(frame)
    ch, cw = int(frame.shape[0]), int(frame.shape[1])
    dx = int(round(layout.x_to_canvas(49, "left") - 49))
    scales = template_scales(ch)
    for sc in scales:
        ok = True
        m0, m1 = int(round(49 * sc)) + dx, int(round(89 * sc)) + dx
        e0_a, e1_a = int(round(93 * sc)) + dx, int(round(101 * sc)) + dx
        span = e1_a - e0_a
        e0_b = int(round(87 * sc)) + dx
        e1_b = e0_b + span
        bh = int(round(186 * sc))
        for ref_y in (210, 453):
            y = int(round(layout.y_to_canvas(ref_y, "center"))) if sc == 1.0 else int(round(ref_y * sc))
            band = frame[max(0, y) : min(ch, y + bh)]
            if band.shape[0] < 150 or e1_a > cw or e1_b > cw:
                ok = False
                break
            if (band[:, m0:m1].max(axis=2) < 105).mean() < 0.92:
                ok = False
                break
            edge = cv2.absdiff(band[:, e0_a:e1_a], band[:, e0_b:e1_b]).max(axis=2)
            if (edge > 65).mean(axis=0).max() < 0.78:
                ok = False
                break
        if ok:
            return True
    return False


def daily_card(frame, rows, number, shifted, title, catalog):
    from . import daily_event_screen as screen
    from .mp_event_selection import card_warning

    layout = layout_of_frame(frame)
    cw = layout.canvas_width
    col, row = divmod(slot_number(number) - 1, 2)
    tx = int(round(layout.x_to_canvas(236, "left"))) + col * 475 - shifted
    ty = int(round(layout.y_to_canvas((314, 557)[row], "center")))
    cards = [
        c
        for c in screen.fueled_cards(frame, rows)
        if abs(c.y - ty) <= 2 and abs(c.x - tx) <= 6 and 145 <= c.x <= cw - 230
    ]
    if len(cards) != 1:
        return None
    card = cards[0]
    left, top = card.x - 140, card.y - 119
    labels = screen.text_in(rows, (left, top, min(left + 460, cw), top + 230), 0)
    if re.search("购买|升星|升级|解锁|锁定|未拥有|广告|不可用|补充|补油|加油|钥匙", labels):
        return None
    if card_warning(frame, left, top):
        return None
    known = screen.identify(card.title, catalog) if card.title else None
    if title and known and model_key(known) != model_key(title):
        return None
    return card


def series_head_x(x):
    return abs(x - 210) <= 8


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
            fh = info.get("canvas_height", 720)
            if type(fh) is not int or fh < 720 or fh > 1280:
                return {}
            if fh > 730:
                dy = (fh - 720) // 2
                if (not 227 <= height <= round(227 * fh / 720) + 3
                        or abs(width - 2 * height) > 8):
                    return {}
                if abs(y + height - (422 + dy)) <= 4:
                    y = 195
                elif abs(y - (432 + dy)) <= 3:
                    y = 432
                else:
                    return {}
            elif not 446 <= width <= 460 or height < 220 or y not in (195, 432):
                return {}
            pitch = (591 if trial else 463) + (2 * (height - 227) if fh > 730 else 0)
            if not columns or x - columns[-1][0] > 6:
                if columns and abs(x - columns[-1][0] - pitch) > 8:
                    return {}
                columns.append((x, {}))
            cars = columns[-1][1]
            if y in cars:
                return {}
            cars[y] = info
        if not page_no:
            if not series_head_x(columns[0][0]):
                return {}
            first = columns[0][1].values()
            if trial and {i.get("required_league") for i in first if i.get("required_league")} != {"小白"}:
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
    if isinstance(mapping, SlotOrder):
        for number in mapping:
            matches = [car for car in options if positions.get(car.vehicle_id) == number]
            if len(matches) == 1:
                return matches[0], number
        return None
    for car in options:
        key = model_key(car.title)
        number = mapping.get(key)
        if number and positions.get(car.vehicle_id) == number:
            return car, number


def classic_target(mapping, catalog, priorities, aliases, ordered):
    """Bind a configured order only to a unique catalog model inside this playlist."""
    if not mapping or not catalog or isinstance(mapping, SlotOrder):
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


def classic_card(view, ordinal, offset, *, direct=False):
    """Only owned-list, fully visible cards in the anchored league."""
    col, row = divmod(slot_number(ordinal) - 1, 2)
    x = 210 + 463 * col - offset
    cards = [
        c
        for c in view["cards"]
        if c.fully_visible and abs(c.box[0] - x) <= 7 and c.box[1] == view.get("row_tops", (195, 432))[row]
    ]
    if len(cards) != 1 or any(max(85, 210-offset-18) <= d <= x + 450 for d in view["dividers"]):
        return None
    card = cards[0]
    if not card.is_event_free_try and card.fuel_status == "HAS_OIL" and (direct or card.rating):
        return card
