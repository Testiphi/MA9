"""Daily credits race evidence: read the actual menu, never a weekday or card index."""
from __future__ import annotations

from dataclasses import dataclass, replace
import re

from .screen_evidence import Evidence
from .screen_risk import event_menu_warning, filter_brand_art, risk_words
from .viewport import layout_of_frame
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


def sort_panel(frame, rows, balance):
    """Bind the actual checkbox state, labels and direction to the filter sheet."""
    from .common_popups import classify_common_popup, CommonPopupKind
    from .currency_guard import is_forbidden_purchase_visual
    from .daily_loot import guard_reason
    from .global_garage_prepare_executor import observe_done_control, observe_owned_control
    from .global_garage_prepare_observation import CONTROL_ROIS, _cell_state
    from .mp_stats import parse_top_bar_currencies

    # Only verified control geometry is actionable. Reject a different arrangement.
    if (not filter_brand_art(rows, frame) or is_forbidden_purchase_visual(frame)
            or event_menu_warning(frame, rows) or risk_words(rows)):
        return None
    popup = classify_common_popup(rows, frame=frame, allow_settlement=False)
    if (not popup or popup.kind != CommonPopupKind.GENERIC_MODAL_CLOSE_X or not popup.target
            or abs(popup.target[0]-1211) > 4 or abs(popup.target[1]-85) > 10
            or guard_reason(frame, rows) != "generic_dimmed_modal_pink_close_x"):
        return None
    amounts = parse_top_bar_currencies(rows, frame=frame)
    if amounts["blue_tokens"] not in (None, balance[0]) or amounts["coins"] not in (None, balance[1]):
        return None
    if not observe_done_control(frame, rows)[0]:
        return None
    cells = {key: _cell_state(frame, rect)["state"] for key, rect in CONTROL_ROIS.items()}
    if cells["brand"] != "unchecked" or cells["stars"] != "unchecked":
        return None
    owned = observe_owned_control(frame, rows)[0]
    direction = Evidence.for_frame(rows, frame).unique((40, 299, 148, 329), {"升序", "降序"}, .85)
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
    previous = None
    for _ in range(6):
        session.check()
        session.read(.28)
        rows = session.rows
        # The vertical decoration sometimes joins 星级. Keep the entire raw
        # reading and add a second reading only if the positive label is absent.
        proof = Evidence.for_frame(rows, session.frame)
        if (proof.unique((42, 70, 245, 126), {"筛选条件"}, .9)
                and not proof.unique((44, 331, 215, 378), {"星级"}, .85)):
            rows = rows + session.reader.read(session.ctx, session.frame, (67, 327, 124, 55))
        state = sort_panel(session.frame, rows, balance)
        if state is None:
            raise RuntimeError("筛选面板未核实，已停止操作")
        if previous is not None and state == previous[0] and stable_control(
                (previous[1], session.frame), (76, 48, 320, 584)):
            return state
        previous = state, session.frame.copy()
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
        x, y, w, h = SORT_CONTROLS[key]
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


def highest_owned(frame, rows, catalog, reread):
    """A descending list must begin at the verified head and actually be descending.

    A missing fuel badge on the first car never promotes a weaker car. Local
    reads can repair a missing number but cannot override a different value.
    """
    from . import daily_event_screen as screen
    from .car_slots import daily_head
    from .vehicle_screen import current_score
    from .screen_evidence import compact

    if not daily_head(frame):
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

    best, second = score(115, 226), score(115, 469)
    if not best or not second or best < second:
        return None
    for top in (226, 469):
        other = score(590, top)
        if other and other > second:
            return None
    # Titles are often split into brand and model. Bind the two lines in
    # display order, never by OCR iteration order.
    plate = area(421, 319, 552, 375)
    wide = area(408, 319, 558, 377)

    def exact(words):
        names = sorted((t for t in Evidence.for_frame(words, frame).region(wide, .78)
                        if re.search(r"[A-Za-z0-9]", t.text)), key=lambda t: (t.y, t.x))
        return screen.identify("".join(compact(t.text) for t in names), catalog)

    near = exact(local(plate))
    known = exact(rows)
    if not near or (known and known != near):
        return None
    card = screen.candidate(frame, rows, near, False, catalog)
    if not card or card.trial or abs(card.x-layout.x_to_canvas(236, "left")) > 5 or abs(
            card.y-layout.y_to_canvas(314, "center")) > 3:
        return None
    if any(re.search(r"解锁|购买|升星|补油|免费试驾|规定车辆|不可用|尚未拥有|钥匙|广告", w.text)
           for w in evidence.region(area(94, 193, 560, 427), 0)):
        return None
    return Leader(near, best, second, (card.x, card.y))


def credit_title(frame, rows, *, gallery=False):
    """The rotating illustration and gallery position provide no entry authority."""
    from .track_recognizer import canonical_city_of
    from .daily_event_screen import text_in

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
    from .daily_event_screen import text_in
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
    """Both printed dashes are required. Missing OCR is not an empty time."""
    import cv2
    from .daily_event_screen import text_in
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
    from .daily_event_screen import text_in
    layout = layout_of_frame(frame)
    rect = layout.bounds_ltrb_to_canvas((45, 656, 239, 699), "left", v_anchor="bottom")
    value = text_in(rows, rect, .86)
    match = re.fullmatch(r"(\d\d:[0-5]\d)[.:](\d{3})", value)
    return f"{match[1]}.{match[2]}" if match else None
