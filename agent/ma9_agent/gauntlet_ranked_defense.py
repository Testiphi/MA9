"""Explicit defense improvement for an already ranked account. No task defaults."""
import re

import cv2
import numpy as np

from .currency_guard import has_blue_token_pixels
from .duel_map_screen import read_defense_overview
from .gauntlet_budget import game_day
from .gauntlet_controls import _pending_prompt, _rows, center, credible, nearby, race_button_lit
from .gauntlet_guard import Halt, Sample, compact, require_clear
from .viewport import REF_HEIGHT, REF_WIDTH, action_layout, layout_of_frame


def _area(frame, x, y, w, h, anchor="right", vertical="bottom"):
    layout = action_layout(frame)
    if not layout:
        raise Halt("invalid_frame")
    return layout.roi_xywh_to_canvas((x, y, w, h), anchor, v_anchor=vertical)


def _crop(frame, x, y, w, h, vertical="top"):
    x, y, w, h = _area(frame, x, y, w, h, vertical=vertical)
    return frame[y:y+h, x:x+w]


def _label(sample, roi, text):
    rows = _rows(sample, roi)
    if len(rows) != 1 or not credible(rows[0]) or compact(rows[0]["text"]) != text:
        raise Halt("race_button_unverified")
    return center(rows[0], frame=sample.frame)


def _defense_button(frame, point):
    # Both defense buttons are red-orange. The adjacent challenge is yellow.
    x, y = point
    patch = frame[y-20:y+20,x-106:x+106]
    if patch.shape != (40,212,3):
        return False
    b,g,r = cv2.split(patch)
    orange = (r>=240)&(g>=80)&(g<=100)&(b<=40)
    return orange.mean()>.60 and orange[:,:25].mean()>.90 and orange[:,-25:].mean()>.90


def _check(sample, screen, classify, balance):
    require_clear(sample)
    page = classify(sample)
    if (page.screen.value != screen or page.popup or _pending_prompt(sample.words)
            or sample.blue is None or sample.coins is None
            or (sample.blue, sample.coins) != balance):
        raise Halt("race_button_or_page_changed")
    return page


def ranked_slot(sample, strategy_data, expected_tracks, *, io=None):
    """Cross-check the active defense's map header against its one car button."""
    from .duel_lineup_slot import _button_candidates
    from .duel_slot_entry import _button_labels
    from .mea_map_layout import parse_ma9_gauntlet_screen

    require_clear(sample, allow_close_x=False)
    vp = action_layout(sample.frame)
    if not vp or _pending_prompt(sample.words):
        return None
    for label, roi in (("防御", (55,72,82,70)), ("离开", (1050,70,190,75)),
                       ("自动选车", (64,618,262,74)), ("开始", (990,618,250,74))):
        horizontal = "left" if label in ("防御", "自动选车") else "right"
        vertical = "top" if label in ("防御", "离开") else "bottom"
        hits = _rows(sample, vp.roi_xywh_to_canvas(roi, horizontal, v_anchor=vertical))
        if len(hits)!=1 or not credible(hits[0]) or compact(hits[0]["text"])!=label:
            return None
    # The map parser and button detector share a centred reference strip.
    dx, dy = vp.point_to_canvas((0, 0), "center", "center")
    strip = sample.frame[dy:dy+REF_HEIGHT, dx:dx+REF_WIDTH]
    words = []
    for row in sample.words:
        if not center(row, frame=sample.frame):
            return None
        x, y, w, h = row["box"]
        if compact(row["text"]) == "防御":
            x, y = vp.x_from_canvas(x), vp.y_from_canvas(y)
        else:
            x, y = x-dx, y-dy
        words.append(dict(row, box=[x, y, w, h]))
    sample = Sample(strip, words, sample.blue, sample.coins)
    size = strip.shape[1], strip.shape[0]
    layout = parse_ma9_gauntlet_screen(size, words, strategy_data)
    if io is not None and layout.get("status")!="complete" and layout.get("layout")=="defense_cards":
        replaced = []
        extra = io.missing_map_rows(sample, layout, ranked_tracks=expected_tracks, replaced=replaced)
        if extra:
            rows = [r for r in sample.words if r not in replaced]
            layout = parse_ma9_gauntlet_screen(size, [*rows,*extra], strategy_data)
    diag = layout.get("diagnostics", {})
    slot = diag.get("expanded_slot")
    anchor = diag.get("anchor") or {}
    if (layout.get("layout")!="defense_cards" or layout.get("status")!="complete"
            or slot not in range(1,6) or anchor.get("kind")!="horizontal_map_header"
            or anchor.get("slot")!=slot or len(diag.get("cells", ()))!=5
            or len(expected_tracks)!=5 or len(set(expected_tracks))!=5
            or [(s["big"],s["small"]) for s in layout["slots"]]!=list(expected_tracks)):
        return None
    buttons = _button_candidates(sample.frame)
    if len(buttons)!=1:
        return None
    button = buttons[0]
    left,right = map(round, diag["cells"][slot-1])
    if (abs(button["center_x"]-(right-167))>6 or abs(button["box"][1]-484)>5
            or abs(right-left-735)>3):
        return None
    labels = _button_labels(sample.words,tuple(button["box"]))
    if not labels or len(labels)!=1 or not labels.issubset({"选择车辆","更换车辆"}):
        return None
    cells = [dict(slot=i, expanded=i==slot, left=round(a)+dx, right=round(b)+dx-1)
             for i,(a,b) in enumerate(diag["cells"],1)]
    x, y, w, h = button["box"]
    return dict(slot=slot, label=next(iter(labels)), box=(x+dx, y+dy, w, h), cells=cells,
                panel=dict(left=left+dx,right=right+dx-1))


def open_overview(io, sample, classify, *, day, tickets):
    """Verify the two distinct lobby buttons, then use only the defense label."""
    balance = sample.blue, sample.coins

    def target(current):
        page = _check(current, "ranked_lobby", classify, balance)
        if ((page.tickets_cur, page.tickets_max) != (tickets, 5)
                or type(tickets) is not int or not 0 <= tickets <= 5):
            raise Halt("challenge_ticket_unverified")
        area = _area(current.frame, 690,650,254,68)
        project = layout_of_frame(current.frame).point_to_canvas
        point = _label(current, area, "防御")
        other = _label(current, _area(current.frame, 960,650,300,68), "挑战")
        if (not nearby(point, project((818,684), "right", "bottom"), 12)
                or not nearby(other, project((1115,684), "right", "bottom"), 14)
                or not _defense_button(current.frame, point)
                or has_blue_token_pixels(current.frame, area)[0]):
            raise Halt("race_button_unverified")
        return point

    one = target(sample)
    io.wait(.35)
    two = target(io.read("defense_lobby_recheck"))
    if not nearby(one, two) or day != game_day():
        raise Halt("race_button_or_page_changed")
    io.tap(two, "defense_overview_failed")
    io.wait(1.25)
    current = io.read("defense_overview")
    for _ in range(5):
        require_clear(current)
        page = classify(current)
        if (page.screen.value != "unknown" or page.popup or _pending_prompt(current.words)
                or (current.blue, current.coins) != balance):
            break
        io.wait(.45)
        current = io.read("defense_overview")
    _check(current, "defense_overview", classify, balance)
    return current


def _matching_ticket(frame):
    # The dark glyph on Improve must match the orange ticket beside the counter.
    # Check the notch and both ends of the tilted silhouette.
    def glyph(mask, area, size):
        _, _, boxes, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
        if len(boxes) != 2:
            return None
        x,y,w,h,n = boxes[1]
        if (abs(n-area)>40 or abs(w-size)>2 or abs(h-size-2)>2 or abs(x-5)>3):
            return None
        shape = cv2.resize(mask[y:y+h,x:x+w].astype(np.uint8), (30,30))
        if (shape[4:7,21:25].mean()>.1 or shape[4:7,14:18].mean()<.8
                or shape[9:12,22:27].mean()<.8 or shape[20:23,3:8].mean()<.8):
            return None
        return shape

    b,g,r = cv2.split(_crop(frame, 1116,95,38,36))
    a = glyph((b<60)&(g>80)&(g<190)&(r>200), 383, 27)
    b,g,r = cv2.split(_crop(frame, 1116,647,38,36,"bottom"))
    second = glyph((b<115)&(g<65)&(r<40), 313, 24)
    return a is not None and second is not None and np.mean(a == second) >= .91


def _check_ticket(io, current):
    rows = _rows(current, _area(current.frame, 1154,94,94,39, vertical="top"))
    if (len(rows)!=1 or not re.fullmatch("1?/5", compact(rows[0]["text"]))
            or not _matching_ticket(current.frame)):
        raise Halt("challenge_ticket_unverified")
    for factor in (3,4):
        io.check()
        # Leave a margin around the narrow red 1; a crop flush with its top
        # can lose the digit at 4x even on a steady 1/5 board.
        zoom = cv2.resize(_crop(current.frame, 1156,94,80,38), None, fx=factor, fy=factor,
                          interpolation=cv2.INTER_CUBIC)
        check = io.ocr_fn(io.context, zoom, (0,0,zoom.shape[1],zoom.shape[0]))
        io.check()
        if len(check)!=1 or not credible(check[0]) or compact(check[0]["text"]) != "1/5":
            raise Halt("challenge_ticket_unverified")


def open_setup(io, sample, classify, reference, expected_tracks, *, day):
    """Consume at most one verified duel ticket. Return the receipt without starting."""
    balance = sample.blue, sample.coins

    def target(current):
        page = _check(current, "defense_overview", classify, balance)
        if page.tickets_cur not in (None,1) or page.tickets_max not in (None,5):
            raise Halt("challenge_ticket_unverified")
        area = _area(current.frame, 994,632,246,65)
        point = _label(current, area, "提升1")
        if (not nearby(point, layout_of_frame(current.frame).point_to_canvas((1114,666), "right", "bottom"), 10)
                or not _defense_button(current.frame, point)
                or has_blue_token_pixels(current.frame, area)[0]):
            raise Halt("challenge_cost_unverified")
        _check_ticket(io, current)
        region = io.ocr_fn(io.context, current.frame, _area(current.frame, 55,165,1190,160,"center","center"))
        io.check()
        tracks = read_defense_overview(current.words, region, reference, frame=current.frame)
        if (not tracks or len(expected_tracks)!=5
                or [(t["big"],t["small"]) for t in tracks["tracks"]] != expected_tracks):
            raise Halt("race_button_or_page_changed")
        return point

    one = target(sample)
    io.wait(.35)
    two = target(io.read("defense_improve_recheck"))
    if not nearby(one, two) or day != game_day():
        raise Halt("race_button_or_page_changed")
    io.evidence("defense_improve", "one_ticket")
    io.tap(two, "defense_improve_failed")
    io.wait(1.5)
    receipt = io.read("defense_improve_receipt")
    require_clear(receipt)
    if (receipt.blue, receipt.coins) != balance or game_day() != day:
        raise Halt("daily_baseline_changed")
    return receipt


_TIME = re.compile(r"(?:00|01|02):[0-5]\d\.\d{3}")


def lineup_identity(slots, tracks):
    """Bind the verified cars to five distinct tracks in the observed order."""
    if (not isinstance(slots, list) or len(slots)!=5 or len(tracks)!=5
            or not all(tracks) or len(set(tracks))!=5):
        return ()
    cars = set()
    identity = []
    for i, (slot, pair) in enumerate(zip(slots,tracks), 1):
        if (not isinstance(slot, dict) or slot.get("slot")!=i or type(slot["slot"]) is not int
                or slot.get("verified") is not True or not isinstance(slot.get("track"),dict)):
            return ()
        vid = slot.get("vehicle_id")
        grade = slot.get("class")
        time = slot.get("reference_seconds")
        zone = slot.get("zone")
        if (not isinstance(vid,str) or not vid or vid in cars
                or (slot["track"].get("big"),slot["track"].get("small"))!=pair):
            return ()
        if i <= 3:
            if grade != "D":
                return ()
        elif (grade not in ("R","S","A","B","C") or slot.get("tier")!="高手"
              or type(time) not in (float,int) or not 0<time<=180
              or not zone or zone!=slots[3].get("zone")):
            return ()
        cars.add(vid)
        identity.append((vid, grade, zone, time))
    return tuple(identity)


def leg_time(sample, classify, slot, catalog, *, previous=None):
    """Match the numbered result to its car, map, and prior home time if ranked."""
    from .gauntlet_bo5 import qualification_receipt, attack_receipt
    from .vehicle_screen import match_vehicle
    require_clear(sample, allow_close_x=False)
    page = classify(sample)
    kind = "ranked_defense" if previous is not None else "qualification"
    if (page.screen.value != "bo5_race_result" or page.bo5_race_kind != kind
            or page.bo5_race_index != slot["slot"]
            or page.popup or _pending_prompt(sample.words)):
        raise Halt("bo5_finish_receipt_unverified")
    receipt = (attack_receipt if previous is not None else qualification_receipt)(sample.words, frame=sample.frame)
    time = receipt.get("race_time")
    car = match_vehicle(receipt["car_words"], catalog)
    pair = tuple((receipt[k] or "").replace("櫻","樱") for k in ("city","track"))
    if (not time or not _TIME.fullmatch(time) or time=="00:00.000"
            or pair!=(slot["track"]["big"],slot["track"]["small"])
            or not car or car.get("id")!=slot["vehicle_id"] or car.get("confidence",0)<.98):
        raise Halt("bo5_finish_receipt_unverified")
    if previous is not None:
        if (not _TIME.fullmatch(previous) or previous=="00:00.000" or receipt["opponent_time"]!=previous
                or page.bo5_race_won is not (time < previous)):
            raise Halt("bo5_result_changed")
    elif page.bo5_race_won is not None:
        raise Halt("bo5_finish_receipt_unverified")
    return time


def _clock_rows(sample, area):
    # The three millisecond digits are sometimes separated by an OCR comma.
    # Keep all digits, require a full clock, and compare to the independent
    # race receipt. Do not normalize numeric labels elsewhere on the page.
    rows = [dict(r, text=compact(r["text"]).replace(",", ".")) for r in _rows(sample, area)]
    if len(rows)!=5 or any(not credible(r) or not _TIME.fullmatch(compact(r["text"]))
                           or compact(r["text"])=="00:00.000" for r in rows):
        raise Halt("bo5_finish_receipt_unverified")
    return sorted(rows, key=lambda r: center(r, frame=sample.frame)[1])


def submission_target(sample, classify, tracks, old_times, new_times):
    """Require both five-row columns to match the home and numbered race receipts."""
    require_clear(sample)
    page = classify(sample)
    if (page.screen.value != "defense_result_summary" or page.popup or _pending_prompt(sample.words)
            or len(tracks)!=5 or len(set(map(tuple, tracks)))!=5
            or len(old_times)!=5 or len(new_times)!=5 or list(old_times)==list(new_times)):
        raise Halt("bo5_finish_receipt_unverified")
    frame = sample.frame
    _label(sample, _area(frame, 64,88,185,150,"left","top"), "防御结果")
    vp = layout_of_frame(frame)
    left = _clock_rows(sample, _area(frame, 375,209,199,365,"center","center"))
    right = _clock_rows(sample, _area(frame, 718,209,189,365,"center","center"))
    previous = None
    for (big,small), old, new, a, b in zip(tracks, old_times, new_times, left, right):
        y = center(a, frame=sample.frame)[1]
        if (abs(center(b, frame=sample.frame)[1]-y)>6 or compact(a["text"])!=old or compact(b["text"])!=new
                or previous is not None and not 42 <= y-previous <= 72):
            raise Halt("bo5_result_changed")
        labels = sorted(_rows(sample, _area(frame, 564,y-21,153,42,"center","top")), key=lambda r: center(r, frame=sample.frame)[1])
        if (len(labels)!=2 or not all(credible(r) for r in labels)
                or [compact(r["text"]).replace("櫻","樱") for r in labels]!=[big,small]):
            raise Halt("bo5_result_changed")
        previous = y
    keep = _label(sample, _area(frame, 66,620,355,98,"left"), "保持主场时间")
    submit = _label(sample, _area(frame, 877,620,354,98), "提交时间")
    if (not nearby(keep,vp.point_to_canvas((238,676),"left","bottom"),20)
            or not nearby(submit,vp.point_to_canvas((1056,676),"right","bottom"),20)
            or abs(keep[1]-submit[1])>5
            or not all(race_button_lit(sample.frame, p, start=False) for p in (keep,submit))
            or has_blue_token_pixels(sample.frame,_area(frame, 877,620,354,98))[0]):
        raise Halt("race_button_unverified")
    return submit


def submit_result(io, sample, classify, tracks, old_times, new_times, *, day):
    """One submission only. The caller verifies the new home board separately."""
    point = submission_target(sample, classify, tracks, old_times, new_times)
    io.wait(.4)
    fresh = io.read("defense_result_recheck")
    second = submission_target(fresh, classify, tracks, old_times, new_times)
    if (day!=game_day() or not nearby(point,second)
            or sample.coins is None or sample.blue is None
            or (sample.blue,sample.coins)!=(fresh.blue,fresh.coins)):
        raise Halt("race_button_or_page_changed")
    io.evidence("defense_result", "five_times_verified")
    io.tap(second, "defense_submit_failed")
    io.wait(2)
    after = io.read("defense_submitted")
    require_clear(after)
    return after
