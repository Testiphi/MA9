"""Identify a bounded set of usable cars already visible in the current garage."""
from __future__ import annotations

from collections import Counter

import cv2

from .fuel_ocr import fuel_pair
from .global_garage_screen import SUPPORTED_SIZE, _field_roi, _inside, detect_card_boxes

from .duel_position import CarRank, DuelPositionIndex
from .duel_vehicle_runtime import CLASS_X
from .gauntlet_controls import center, credible, inside
from .gauntlet_guard import Halt, compact, require_clear
from .gauntlet_mobile_ledger import wallet
from .global_garage_screen import PAGE_GARAGE_LIST, classify_page, read_page
from .mp_control import touch_swipe
from .mp_event_screen import _back_arrow
from .user_garage_processing import project_card
from .viewport import capture_overlay, layout_of_frame


def garage_views(frame, rows):
    """Keep the measured card scale and offset OCR boxes into each full view."""
    layout = layout_of_frame(frame)
    if frame.shape[1::-1] == SUPPORTED_SIZE and not (layout.safe_inset_left or layout.safe_inset_right):
        yield frame, rows
        return
    if frame.shape[0] != 720 or layout.active_width < 1280:
        return
    left = layout.active_left + layout.safe_inset_left
    right = layout.active_right - layout.safe_inset_right
    if right - left < 1280:
        return
    for x in dict.fromkeys((left, right-1280)):
        translated = []
        for row in rows:
            if center(row, frame=frame) is None:
                continue
            px, py, width, height = row["box"]
            if x <= px and px+width <= x+1280:
                translated.append(dict(row, box=[px-x, py, width, height]))
        yield frame[:, x:x+1280], translated


def _measured_views(frame, words):
    """Retain fixed-pitch views and also measure the safe-width, stretched two-row grid."""
    yield from garage_views(frame, words)
    layout = layout_of_frame(frame)
    left = layout.active_left + layout.safe_inset_left
    right = layout.active_right - layout.safe_inset_right
    width, height = SUPPORTED_SIZE
    if not layout.is_ultrawide or right - left == width or right - left < width * .9:
        return
    canvas = cv2.resize(frame[:, left:right], SUPPORTED_SIZE, interpolation=cv2.INTER_AREA)
    if {c["row"] for c in detect_card_boxes(canvas) if not c["geometry_uncertain"]} != {0, 1}:
        return
    sx, sy = width/(right-left), height/frame.shape[0]
    translated = []
    for row in words:
        if center(row, frame=frame) is not None:
            x, y, w, h = row["box"]
            if left <= x and x+w <= right:
                translated.append(dict(row, box=[round((x-left)*sx), round(y*sy), round(w*sx), round(h*sy)]))
    yield canvas, translated


def _fuel_count(card, words):
    # The generic inventory parser rejects overflow fractions. Recover only inside
    # its own fuel pill, never from the adjacent performance or blueprint counter.
    known = card.get("fuel")
    if not card.get("card"):
        return known
    roi = _field_roi(card["card"], "fuel")
    pairs = {fuel_pair(row["text"]) for row in words if row.get("box") and _inside(row, roi)
             and credible(row)} - {(None, None)}
    if not pairs:
        return known
    if len(pairs) != 1:
        return None
    current, tank = pairs.pop()
    if not tank or known is not None and current != known:
        return None
    return current


def garage_page(frame, words):
    """Positive garage label and card art are both needed on expanded phones."""
    layout = layout_of_frame(frame)
    if frame.shape[1::-1] == SUPPORTED_SIZE and not (layout.safe_inset_left or layout.safe_inset_right):
        return classify_page(frame)["page"] == PAGE_GARAGE_LIST
    area = layout.roi_xywh_to_canvas((55, 54, 380, 106), "left", v_anchor="top")
    names = {compact(row["text"]) for row in words if credible(row)
             and inside(center(row, frame=frame), area)}
    footer = layout.roi_xywh_to_canvas((50, 595, 450, 125), "left", v_anchor="bottom")
    warehouse = any(credible(row) and compact(row["text"]) == "仓库"
                    and inside(center(row, frame=frame), footer) for row in words)
    if not names.intersection(("车库", "我的车库", "GARAGE")) and not (
            "车库等级" in names and warehouse and _back_arrow(frame)):
        return False
    return any(classify_page(view)["page"] == PAGE_GARAGE_LIST for view, _ in _measured_views(frame, words))


def visible_owned(sample, catalog):
    require_clear(sample, allow_close_x=False)
    if not garage_page(sample.frame, sample.words):
        raise Halt("未确认当前车库列表")
    by_id = {row["id"]: row for row in catalog}
    observed = {}
    for view, words in _measured_views(sample.frame, sample.words):
        page = read_page(view, words, catalog, enable_pixel_badge_c=True, enable_pixel_badge_bas=True)
        candidates = []
        for card in page["cards"]:
            fuel = _fuel_count(card, words)
            if (type(fuel) is not int or fuel < 1 or card["owned"] == "not_owned"
                    or card["explicit_state"] in ("conflict", "unlockable", "key_required", "placeholder")):
                continue
            vid, basis = project_card(card, catalog)
            car = by_id.get(vid)
            grade = card.get("class_observation", {}).get("value")
            performance = card.get("performance") or []
            if (car is None or grade not in CLASS_X or car["class"] != grade
                    or basis in (None, "existing_parser:fuzzy_full_name") or not performance
                    or type(performance[0]) is not int or not 100 <= performance[0] <= 7000):
                continue
            candidates.append((vid, (grade, performance[0], fuel)))
        counts = Counter(vid for vid, _ in candidates)
        if any(count > 1 for count in counts.values()):
            raise Halt("当前车库存在重复车型识别，未扣券")
        for vid, proof in candidates:
            if observed.setdefault(vid, proof) != proof:
                raise Halt("当前车库的车型信息不一致，未扣券")
    return observed


def read_current_garage(io, catalog):
    confirmed = {}
    previous = balance = None
    for page in range(3):
        first = io.read("mobile_garage_visible")
        cars = visible_owned(first, catalog)
        io.wait(.35)
        sample = io.read("mobile_garage_recheck")
        fresh = visible_owned(sample, catalog)
        if page == 0 and (not fresh or cars != fresh):
            if wallet(first) != wallet(sample):
                raise Halt("车库核对期间余额发生变化")
            first, cars = sample, fresh
            io.wait(.35)
            sample = io.read("mobile_garage_resample")
            fresh = visible_owned(sample, catalog)
            if sample is first:
                raise Halt("车库复核未获得新画面")
        if wallet(first) != wallet(sample):
            raise Halt("车库独立复核未通过")
        stable = {vid: proof for vid, proof in cars.items() if fresh.get(vid) == proof}
        if balance is not None and (wallet(first) != balance or wallet(sample) != balance):
            raise Halt("车库核对期间余额发生变化")
        if previous is not None and stable == previous:
            break
        for vid, proof in stable.items():
            if confirmed.setdefault(vid, proof) != proof:
                raise Halt("车库翻页后同一车辆的数据发生变化")
        if len(confirmed) >= 5 or page == 2 or not stable:
            break
        balance = wallet(first)
        if balance != wallet(sample):
            raise Halt("车库核对期间余额发生变化")
        layout = layout_of_frame(sample.frame)
        left = layout.active_left + layout.safe_inset_left
        span = layout.active_right - layout.safe_inset_right - left
        y = round(layout.y_to_canvas(364, "center"))
        start, end = (left + round(span*.78), y), (left + round(span*.47), y)
        overlay = capture_overlay(sample.frame)
        if (overlay and overlay[1] <= start[1] < overlay[3]
                and overlay[0] < start[0] and end[0] < overlay[2]):
            raise Halt("悬浮窗遮住了车库车辆列表")
        if not touch_swipe(io.context, start, end, 430):
            raise Halt("未确认车库翻页")
        previous = stable
        io.wait(.5)
    return DuelPositionIndex({vid: CarRank(grade, None, score) for vid, (grade, score, _) in confirmed.items()})


def bounded_lineup(obs, owned, position_index):
    """Use five distinct currently confirmed cars when reference times give no plan."""
    snapshot = obs.attack_snapshot or {}
    tracks = snapshot.get("tracks") or ()
    if (len(tracks) != 5 or snapshot.get("complete") is not True
            or snapshot.get("slot_outcomes") != ["pending"]*5
            or any(not isinstance(track, (tuple, list)) or len(track) != 2 or not all(track) for track in tracks)):
        return None
    if snapshot.get("round_used_cars") or any(snapshot.get("slot_used_cars") or ()):
        return None
    available = sorted(((vid, metadata) for vid, metadata in position_index.cars.items() if vid in owned),
                       key=lambda row: (-(row[1].current or 0), row[0]))
    if len(available) < 5:
        return None
    return [dict(slot=index, track=dict(big=track[0], small=track[1]),
                 vehicle_id=vid, vehicle_class=car.grade, outcome="pending")
            for index, (track, (vid, car)) in enumerate(zip(tracks, available), 1)]
