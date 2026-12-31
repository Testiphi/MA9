"""Daily credits race evidence: read the actual menu, never a weekday or card index."""
from __future__ import annotations

from dataclasses import dataclass, replace
import re

from .screen_evidence import Evidence
from .screen_risk import event_menu_warning, risk_words
from .viewport import REF_HEIGHT, REF_WIDTH, action_layout, layout_of_frame, snapshot_canvas
from .vision import stable_control


@dataclass(frozen=True)
class SortState:
    owned: bool
    rating: bool
    descending: bool


HIGHEST_OWNED = SortState(True, True, True)
SORT_CONTROLS = {
    "owned": (314, 188, 47, 48),
    "rating": (314, 394, 47, 47),
    "descending": (313, 265, 47, 36),
    "done": (58, 563, 303, 82),
}
_column = SORT_CONTROLS["owned"][0]
_direction_y = SORT_CONTROLS["descending"][1]
PANEL_TITLE = (42, 70, _column, 126)
PANEL_BODY = (48, 76, _column, sum(SORT_CONTROLS["done"][1::2])-76)


def _control_view(frame, rows, anchor, vertical):
    """Translate the control readers' reference window without resizing the glyphs."""
    layout = action_layout(frame)
    if not layout:
        raise RuntimeError("金币赛车库画布未确认")
    x, y = layout.point_to_canvas((0, 0), anchor, vertical)
    if layout.x_to_canvas(0, anchor) < 0 or x+REF_WIDTH > layout.canvas_width:
        import cv2
        dx = round(layout.x_to_canvas(0, anchor))
        frame = cv2.copyMakeBorder(frame, 0, 0, max(0, -dx), max(0, dx+REF_WIDTH-layout.canvas_width),
                                   cv2.BORDER_CONSTANT)
    local = []
    for item in rows:
        if len(box := item.get("box") or ()) == 4:
            local.append(dict(item, box=[box[0]-x, box[1]-y, *box[2:]]))
    return frame[y:y+REF_HEIGHT, x:x+REF_WIDTH], local


def filter_frame(session, balance):
    from .daily_loot import read_balances
    from .garage_reset import verify_list_risk
    from .global_garage_prepare_executor import observe_filter_control

    session.guard()
    verify_list_risk(session)
    frame, rows = session.frame, session.rows
    proof = Evidence.for_frame(rows, frame)
    title = session._bounds((75, 70, _column, PANEL_TITLE[-1]), "left", "top")
    view, _ = _control_view(frame, (), "right", "top")
    if (not session.garage_visible() or not proof.unique(title, {"车辆选择"}, .85)
            or "选择参与此赛事的车辆" not in proof.all_text or read_balances(frame, rows) != balance
            or not observe_filter_control(view)[0]):
        raise RuntimeError("金币赛车库或筛选按钮未核实")
    return snapshot_canvas(frame)


def sort_panel(frame, rows, balance):
    """Bind the actual checkbox state, labels and direction to the filter sheet."""
    from .common_popups import classify_common_popup, CommonPopupKind
    from .currency_guard import is_forbidden_purchase_visual
    from .daily_loot import guard_reason
    from .global_garage_prepare_executor import observe_done_control, observe_owned_control
    from .global_garage_prepare_observation import CONTROL_ROIS, _cell_state
    from .mp_stats import parse_top_bar_currencies

    # Only verified control geometry is actionable. Reject a different arrangement.
    layout = action_layout(frame)
    if (not layout or is_forbidden_purchase_visual(frame) or event_menu_warning(frame, rows)
            or risk_words(rows) or re.search(r"购买|刷新|交易|是否|解锁|跳过|立即|收取|获得|券|付费|花费|[¥￥$€£]",
                                            Evidence.for_frame(rows, frame).all_text)):
        return None
    popup = classify_common_popup(rows, frame=frame, allow_settlement=False)
    close_x, close_y = layout.point_to_canvas((1211, 85), "right", "top")
    if (not popup or popup.kind != CommonPopupKind.GENERIC_MODAL_CLOSE_X or not popup.target
            or abs(popup.target[0]-close_x) > 4 or abs(popup.target[1]-close_y) > 10
            or guard_reason(frame, rows) != "generic_dimmed_modal_pink_close_x"):
        return None
    amounts = parse_top_bar_currencies(rows, frame=frame)
    if amounts["blue_tokens"] not in (None, balance[0]) or amounts["coins"] not in (None, balance[1]):
        return None
    # All risks and the wallet are checked on the complete capture above.
    frame, rows = _control_view(frame, rows, "left", "center")
    proof = Evidence.for_frame(rows, frame)
    if not observe_done_control(frame, rows)[0] or not proof.unique(PANEL_TITLE, {"筛选条件"}, .90):
        return None
    for key, label in (("brand", "品牌"), ("stars", "星级"), ("performance", "性能分")):
        x, y, _, height = CONTROL_ROIS[key]
        if not proof.unique((40, y, x, y+height), {label}, .85):
            return None
    cells = {key: _cell_state(frame, rect)["state"] for key, rect in CONTROL_ROIS.items()}
    if cells["brand"] != "unchecked" or cells["stars"] != "unchecked":
        return None
    owned = observe_owned_control(frame, rows)[0]
    if not proof.unique((40, _direction_y-9, _column, _direction_y+36), {"排序方式"}, .85):
        return None
    direction = proof.unique((40, _direction_y+34, _column, _direction_y+64), {"升序", "降序"}, .85)
    if (owned not in ("on", "off") or not direction
            or cells["performance"] not in ("unchecked", "checked")):
        return None
    return SortState(owned == "on", cells["performance"] == "checked", direction.text == "降序")


def sort_step(current, wanted):
    for key in ("owned", "rating", "descending"):
        if getattr(current, key) != getattr(wanted, key):
            return key, replace(current, **{key: getattr(wanted, key)})
    return "done", current


def stable_sort(session, balance):
    from .global_garage_prepare_observation import CONTROL_ROIS
    column, top, _, height = CONTROL_ROIS["stars"]
    label = (44, top, column, top+height)
    crop = (67, top-2, 124, height+8)
    previous = None
    for _ in range(6):
        session.check()
        session.read(.28)
        rows = session.rows
        # The vertical decoration sometimes joins 星级. Keep the entire raw
        # reading and add a second reading only if the positive label is absent.
        proof = Evidence.for_frame(rows, session.frame)
        if (proof.unique(session._bounds(PANEL_TITLE, "left", "center"), {"筛选条件"}, .9)
                and not proof.unique(session._bounds(label, "left", "center"), {"星级"}, .85)):
            rows = rows + session.reader.read(session.ctx, session.frame, session._roi(crop, "left", "center"))
        state = sort_panel(session.frame, rows, balance)
        if state is None:
            raise RuntimeError("筛选面板未核实，已停止操作")
        x, y, w, h = session._roi(PANEL_BODY, "left", "center")
        if previous is not None and state == previous[0] and stable_control(
                (previous[1], session.frame), (y, x, w, h)):
            return state
        previous = state, snapshot_canvas(session.frame)
    raise RuntimeError("车辆排序面板不稳定")


def apply_sort(session, balance, wanted, *, expected=None, save_before=None):
    """One bounded sequence. Never toggle again after an ambiguous action."""
    initial = None
    for _ in range(4):
        current = stable_sort(session, balance)
        if expected is not None and current != expected and not (initial is None and current == wanted):
            raise RuntimeError("排序状态与预期不符")
        if initial is None:
            initial = current
            if save_before:
                save_before(initial)
        key, expected = sort_step(current, wanted)
        x, y, w, h = layout_of_frame(session.frame).roi_xywh_to_canvas(SORT_CONTROLS[key], "left", v_anchor="center")
        session.record("credit_sort", control=key, owned=current.owned,
                       rating=current.rating, descending=current.descending)
        session.tap(x+w//2, y+h//2, "车辆排序 · " + {
            "owned": "已拥有", "rating": "性能分", "descending": "排序方向", "done": "完成",
        }[key])
        if key == "done":
            session.read(1.25)
            return initial
        session.read(.45)
    raise RuntimeError("车辆排序未完成")


@dataclass(frozen=True)
class Leader:
    name: str
    rating: int
    second: int
    point: tuple[int, int]
    threshold: int | None = None
    observed: tuple = ()


@dataclass(frozen=True)
class EmptyRoster:
    threshold: int
    last_rating: int
    grade: str | None
    next_column: int
    point: tuple[int, int]
    done: bool = False
    observed: tuple = ()


def credit_choice(priority, roster, catalog):
    """Resolve only after reaching the end of the highest attainable reward band."""
    ready, dry, fallback = {}, [], None
    for name, rating, fueled in roster.observed:
        if fueled and not fallback:
            fallback = name
        key = priority.key(name)
        if key not in priority.ordered:
            continue
        if fueled:
            ready[key] = name
        else:
            dry.append(name)
    for key in priority.ordered:
        if key in ready:
            return ready[key]
    if dry and priority.wait:
        grade = next((v.get("class") for v in catalog if v["title"] == dry[0]), roster.grade)
        return replace(roster, grade=grade, done=True)
    return fallback or roster


def _owned_slot(frame, rows, catalog, local, area, evidence, dx, dy):
    """Return a verified playable or empty slot. An unreadable badge proves neither."""
    from . import daily_event_screen as screen
    from .engine.car_picker.card_reader import _read_card_fuel
    from .screen_evidence import compact

    def bounds(left, top, right, bottom):
        return area(left+dx, top+dy, right+dx, bottom+dy)

    if any(re.search(r"解锁|购买|升星|补油|免费试驾|规定车辆|不可用|尚未拥有|钥匙|广告", w.text)
           for w in evidence.region(bounds(94, 193, 560, 427), 0)):
        return None
    plate = bounds(421, 319, 552, 375)
    wide = bounds(408, 319, 558, 377)

    def exact(words):
        names = sorted((t for t in Evidence.for_frame(words, frame).region(wide, .78)
                        if re.search(r"[A-Za-z0-9]", t.text)), key=lambda t: (t.y, t.x))
        return screen.identify("".join(compact(t.text) for t in names), catalog)

    near, known = exact(local(plate)), exact(rows)
    if not near or (known and known != near):
        return None
    x, y, right, bottom = bounds(96, 195, 556, 422)
    point = x+140, y+119
    card = screen.candidate(frame, rows, near, False, catalog)
    if card:
        if card.trial or abs(card.x-point[0]) > 5 or abs(card.y-point[1]) > 3:
            return None
        return near, (card.x, card.y), True

    def number(roi):
        x, y, width, height = roi
        return "".join(compact(w["text"]) for w in local((x, y, x+width, y+height)))

    pair, conflict = _read_card_fuel(evidence, frame, (x, y, right-x, bottom-y), number)
    if not conflict and pair and pair[0] == 0:
        return near, point, False


def highest_owned(frame, rows, catalog, reread, goals=(), *, cursor=None, shifted=0, priority=None, target=None):
    """Walk verified descending columns only as far as the best attainable reward."""
    from .car_slots import daily_head
    from .vehicle_screen import current_score

    if cursor is None and not daily_head(frame):
        return None
    layout = layout_of_frame(frame)
    evidence = Evidence.for_frame(rows, frame)

    def area(left, top, right, bottom):
        return layout.bounds_ltrb_to_canvas((left, top, right, bottom), "left", v_anchor="center")

    def local(rect):
        x, y, r, b = rect
        return reread((x, y, r-x, b-y))

    def score(left, top):
        rect = area(left, top, left+160, top+43)
        digits = {current_score(t.text) for t in evidence.region(rect, 0)} - {None}
        if len(digits) > 1:
            return None
        result = evidence.value(rect, current_score, .86)
        if result:
            return result
        result = Evidence.for_frame(local(rect), frame).value(rect, current_score, .86)
        return result if not digits or result in digits else None

    column = cursor.next_column if cursor else 0
    dx = column*475 - shifted
    if layout.x_to_canvas(94+dx, "left") < layout.active_left:
        return None
    if layout.x_to_canvas(560+dx, "left") > layout.active_right:
        return cursor
    if cursor:
        threshold, last, grade = cursor.threshold, cursor.last_rating, cursor.grade
        second = None
    else:
        best, second = score(115, 226), score(115, 469)
        if not best or not second or best < second:
            return None
        for top in (226, 469):
            other = score(590, top)
            if other and other > second:
                return None
        threshold = next((g.rating for g in goals if g.rating <= best), best)
        last, grade = best, None
    while layout.x_to_canvas(560+dx, "left") <= layout.active_right:
        for dy in (0, 243):
            rating = score(115+dx, 226+dy) if column else (second if dy else best)
            if not rating and cursor:
                # A blank list tail needs both absent labels and a dark, empty card area.
                rect = area(94+dx, 193+dy, 560+dx, 427+dy)
                x, y, right, bottom = rect
                patch = frame[y:bottom, x:right]
                if patch.size and not any(evidence.region(rect, 0)) and (patch.max(axis=2) < 105).mean() > .98:
                    return replace(cursor, done=True)
            if not rating or rating > last:
                return None
            if rating < threshold:
                return replace(cursor, done=True)
            slot = _owned_slot(frame, rows, catalog, local, area, evidence, dx, dy)
            if not slot:
                return None
            name, point, fueled = slot
            requested = target == name if target else not priority or priority.key(name) == priority.ordered[0]
            if fueled and requested:
                return Leader(name, rating, second or rating, point, threshold if goals else None,
                              cursor.observed if cursor else ())
            observed = (cursor.observed if cursor else ()) + ((name, rating, fueled),)
            if cursor is None:
                grade = next((v.get("class") for v in catalog if v["title"] == name), None)
            last = rating
            cursor = EmptyRoster(threshold, last, grade, column+1, point, observed=observed)
        column += 1
        dx += 475
    return cursor


def credit_title(frame, rows, *, gallery=False):
    """The rotating illustration and gallery position provide no entry authority."""
    from .track_recognizer import canonical_city_of
    from .engine.event_runtime import text_in

    layout = layout_of_frame(frame)
    title_area = (50, 192, 810, 278) if gallery else (37, 118, 978, 171)
    area = layout.bounds_ltrb_to_canvas(title_area, "left", v_anchor="top")
    line = text_in(rows, area, .86)
    match = re.fullmatch(r"金币争夺战:([\u3400-\u9fff]{2,12})", line)
    if not match or not canonical_city_of(match[1]):
        return None
    if gallery:
        caption = text_in(rows, layout.bounds_ltrb_to_canvas(
            (60, 270, 870, 377), "left", v_anchor="center"), .77)
        if not all(part in caption for part in ("收集金币", "车库等级")):
            return None
    return line


@dataclass(frozen=True)
class CreditGoal:
    rating: int
    seconds: int
    coins: int
    done: int


def _empty_counter(frame, rows, x, y, reread):
    """Reject an extra glyph unless the repeat badge and two digit-only crops agree."""
    from .n74_cards import badge
    from .ocr_regions import verified_lines
    from .viewport import template_scales
    if not callable(reread):
        return False
    area = (x-107, y-70, x+107, y-25)
    tokens = tuple(Evidence.for_frame(rows, frame).region(area, 0))
    if len(tokens) != 1 or tokens[0].text not in ("20/1", "50/1"):
        return False
    u, v = round(tokens[0].x), round(tokens[0].y)
    if abs(u-x) > 7 or abs(y-v-47) > 8 or badge(frame, u, counter_y=v) != "blue":
        return False
    matches = set()
    for s in template_scales(frame.shape[0]):
        crops = [(u-round(left*s), v-round(top*s), round(w*s), round(h*s))
                 for left, top, w, h in ((11, 13, 38, 26), (10, 12, 36, 25))]
        value = verified_lines(reread, crops)
        if value:
            matches.add(value)
    return matches == {("0/1", "0/1")}


def credit_goals(frame, rows, *, reread=None):
    """Associate each score, time and counter with its own visible reward column."""
    from .engine.event_runtime import text_in
    layout = layout_of_frame(frame)
    anchor = layout.bounds_ltrb_to_canvas((52, 494, 1260, 546), "center", v_anchor="center")
    criteria = []
    for token in Evidence.for_frame(rows, frame).region(anchor, .84):
        match = re.fullmatch(r"使用最低性能分为([1-5]\d{3})的车辆打破", token.text)
        if match:
            criteria.append((round(token.x), round(token.y), int(match[1])))
    if len(criteria) != 4:
        return ()
    result = []
    old_x = None
    for x, y, score in sorted(criteria):
        if old_x is not None and not 258 <= x - old_x <= 352:
            return ()
        old_x = x

        def field(low, high, threshold=.8):
            return text_in(rows, (x-107, y+low, x+107, y+high), threshold)

        target = re.fullmatch(r"(\d{2}):([0-5]\d)秒的纪?录", field(10, 38))
        amount = re.fullmatch(r"([1-9]\d{0,2}),?(\d{3})", field(-119, -73))
        value = field(-70, -25)
        if value in ("20/1", "50/1") and _empty_counter(frame, rows, x, y, reread):
            value = "0/1"
        counter = re.fullmatch(r"(?::?0|[✓✔/√]?1)/1", value)
        if not target or not amount or not counter:
            return ()
        # A completed card shows a tick and 1/1. The tick often reads as a slash.
        # Require the green background and the independently repeated amount.
        b, g, r = frame[y-254:y-70, x-128:x+128].transpose(2, 0, 1)
        lime = ((g > 185) & (r > 130) & (b < 85)).mean()
        done = int(counter[0].endswith("1/1"))
        if done:
            if lime < .55 or field(-265, -235) != amount[0]:
                return ()
        elif lime > .10:
            return ()
        goals = CreditGoal(score, 60*int(target[1])+int(target[2]), int(amount[1]+amount[2]), done)
        if not 1 <= goals.seconds <= 300 or (result and result[-1].rating <= score):
            return ()
        result.append(goals)
    return tuple(result)


def no_best_time(frame, rows):
    """Require printed dashes. Missing OCR alone is not an empty time."""
    import cv2
    from .engine.event_runtime import text_in
    from .viewport import template_scales
    layout = layout_of_frame(frame)
    label = layout.bounds_ltrb_to_canvas((47, 627, 163, 656), "left", v_anchor="bottom")
    if text_in(rows, label, .8) not in ("最佳用时纪录", "最佳用时记录"):
        return False
    box = layout.bounds_ltrb_to_canvas((47, 656, 154, 688), "left", v_anchor="bottom")
    if re.search(r"\d", text_in(rows, box, 0)):
        return False
    x, y, r, b = box
    ink = frame[y:b, x:r].min(axis=2)
    components = cv2.connectedComponentsWithStats((ink >= 160).astype("uint8"))[2][1:]
    if len(components) == 6 and text_in(rows, box, .86) == "--:--":
        first, second, dot, other, third, fourth = sorted(components, key=lambda s: s[0])
        if (abs(dot[0]-other[0]) > 2 or abs(dot[1]-other[1]) < 4
                or not all(1 <= w <= 6 and 1 <= h <= 6 for _, _, w, h, _ in (dot, other))):
            return False
        dashes = first, second, third, fourth
        return any(all(abs(y-first[1]) <= 2 and 7*s <= w <= 11*s and 2*s <= h <= 5*s and n >= .75*w*h
                       for _, y, w, h, n in dashes) for s in template_scales(frame.shape[0]))
    if len(components) != 2:
        return False
    left, right = sorted(components, key=lambda s: s[0])
    return any(
        abs(left[0]-18*s) <= 3 and abs(right[0]-left[0]-12*s) <= 2
        and abs(left[1]-right[1]) <= 1 and all(
            7*s <= w <= 11*s and 2*s <= h <= 5*s and n >= .75*w*h
            for _, _, w, h, n in (left, right))
        for s in template_scales(frame.shape[0])
    )


def best_time(frame, rows):
    from .engine.event_runtime import text_in
    layout = layout_of_frame(frame)
    rect = layout.bounds_ltrb_to_canvas((45, 656, 239, 699), "left", v_anchor="bottom")
    value = text_in(rows, rect, .86)
    match = re.fullmatch(r"(\d\d:[0-5]\d)[.:](\d{3})", value)
    return f"{match[1]}.{match[2]}" if match else None
