"""N74 condition cards with a minimum car-star requirement."""
import cv2

from .viewport import layout_of_frame, ocr_bounds_for_frame, try_to_height_720p, template_scales


def earned_token_tab(frame, rows, row, center, token, tick):
    """The small white tab inside an already verified blue-token reward."""
    from .screen_evidence import compact, confidence
    from .screen_risk import price_near

    canvas, layout = try_to_height_720p(frame)
    score = confidence(row)
    if (compact(row.get("text")) != "蓝币" or score <= 0
            or canvas is None or price_near(rows, row)):
        return False
    dy = int(round(layout.y_to_canvas(375, "center") - 375))
    x, y = token
    left, top, w, h = row["box"]
    if (abs(x-center) > 4 or abs(y-(375 + dy)) > 3
            or abs(tick[0]-x+27) > 4 or abs(tick[1]-(486 + dy)) > 4
            or not 25 <= w <= 32 or not 8 <= h <= 13
            or abs(left+w/2-x-42) > 3 or abs(top+h/2-y+60) > 2):
        return False
    white = cv2.inRange(canvas[y-64:y-55, x+26:x+56], (175,175,175), (255,255,255))
    if not 165 <= cv2.countNonZero(white) <= 210:
        return False
    # Require all four cyan edges around the same illustration. A second
    # price or caption elsewhere on the card cannot be part of this tab.
    present = 0
    for edge, axis in ((canvas[y-67:y-63, x+8:x+56], 0),
                       (canvas[y-59:y+20, x+54:x+59], 1),
                       (canvas[y-40:y+25, x-60:x-55], 1),
                       (canvas[y+75:y+82, x-35:x+26], 0)):
        cyan = cv2.inRange(edge, (166,105,0), (255,229,99))
        present += int(cyan.any(axis=axis).mean() >= .94)
    # The same glint can obscure the upper edge and lower the OCR score.
    # A weak caption may only request another observation, even with four
    # intact edges. The original score and four edges are needed to proceed.
    if present < 3:
        return False
    return True if present == 4 and score >= .5 else None


def card_swipe_end(frame, step):
    canvas, layout = try_to_height_720p(frame)
    dy = int(round(layout.y_to_canvas(519, "center") - 519))
    sy = 519 + dy
    # Two consecutive 2-star dividers identify the wide strip. Keep the
    # overlapping card visible without parking a fourth divider on the
    # right edge, where its clipped stars repeatedly look like prices.
    if (step == 0 and requirement_stars(frame, 771) == 2
            and requirement_stars(frame, 1122) == 2):
        return (540, sy)
    # If the first swipe fell short, align the next page by its visible
    # dividers. Do not infer a card, a fraction or a star from this offset.
    if step == 1 and canvas is not None:
        mask = cv2.inRange(canvas[218+dy:262+dy, 140:262], (209, 209, 209), (255, 255, 255))
        left, _, width, height = cv2.boundingRect(mask)
        x = 140 + left + width//2
        if (174 <= x <= 226 and 29 <= width <= 35 and 29 <= height <= 35
                and tuple(requirement_stars(canvas, x+351*i) for i in range(3)) == (2, 3, 4)):
            return (462 - (x-156), sy)
    # Two more cards remain beyond the 4/4/5 view on the nine-card
    # strip. Move by two 351 px pitches, keeping its last card as overlap.
    if step == 2 and tuple(requirement_stars(frame, x) for x in (242, 593, 944)) == (4, 4, 5):
        return (352, sy)
    return (462, sy)


def requirement_stars(frame, x):
    """Count the gold column below the round information icon, if present."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None or not 141 <= x <= canvas.shape[1] - 31:
        return 0
    dy = int(round(layout.y_to_canvas(218, "center") - 218))
    icon = cv2.inRange(canvas[218+dy:262+dy, x-21:x+22], (209, 209, 209), (255, 255, 255))
    if not 775 <= cv2.countNonZero(icon) <= 900:
        return 0
    # The highlight can turn the gold fill white. Its outline stays in
    # the same position. Exclude the thin vertical rule below the stars.
    bright = cv2.inRange(canvas[265+dy:410+dy, x-16:x+17], (0, 196, 215), (255, 255, 255))
    boxes = [box for box in cv2.connectedComponentsWithStats(bright)[2][1:] if box[2] > 4]
    if not 1 <= len(boxes) <= 6:
        return 0
    for i, (left, top, w, h, area) in enumerate(sorted(boxes, key=lambda b: b[1])):
        if (abs(left + w/2 - 16) > 5 or abs(top + h/2 - (14 + 22.4*i)) > 2
                or not 14 <= w <= 18 or not 13 <= h <= 18 or not 104 <= area <= 182):
            return 0
    return len(boxes)


def star_glint(frame, row, *, strict=False):
    """Nominate an isolated OCR glyph for passive review. Never authorize input."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    dy = int(round(layout.y_to_canvas(279, "center") - 279))
    left, top, w, h = row["box"]
    x = round(left + w/2)
    if not (15 <= w <= 34 and 15 <= h <= 34):
        return None
    count = requirement_stars(canvas, x)
    i = round((top + h/2 - (279 + dy)) / 22.4)
    if not 0 <= i < count or abs(top + h/2 - (279 + dy + 22.4*i)) > 4:
        return None
    if not strict and row.get("confidence", 1) < .7:
        return x, count
    # Check the entire stack of gold silhouettes. An end star lacks
    # one neighbour, so also require the printed 'i' and another column.
    if i in (0, count - 1):
        icon = cv2.inRange(canvas[218+dy:262+dy, x-21:x+22], (209, 209, 209), (255, 255, 255))
        holes = cv2.connectedComponentsWithStats(255-icon)[2][1:]
        if (count < 2 or len(holes) != 3
                or not any(requirement_stars(canvas, x+dx) >= 2 for dx in (-351, 351))):
            return None
        dot, stem = sorted(holes, key=lambda b: b[4])[:2]
        if not (10 <= dot[4] <= 24 and 39 <= stem[4] <= 68 and 13 <= stem[3] <= 17
                and abs(dot[0]-stem[0]) <= 2 and abs(dot[1]-14) <= 2 and abs(stem[1]-20) <= 2):
            return None
    for index in range(count):
        y = round(279 + dy + 22.4*index)
        mask = cv2.inRange(canvas[y-10:y+11, x-13:x+14], (0, 190, 214), (145, 255, 255))
        boxes = cv2.connectedComponentsWithStats(mask)[2][1:]
        if len(boxes) != 1:
            return None
        a, b, width, height, size = boxes[0]
        if not (14 <= width <= 16 and 14 <= height <= 16 and 112 <= size <= 134):
            return None
        spans = (mask[b:b+height, a:a+width] > 0).sum(axis=1)
        if not (max(spans[:2]) <= 4 and max(spans[5:8]) >= 14
                and 8 <= min(spans[9:12]) <= max(spans[9:12]) <= 11 and spans[-1] <= 6):
            return None
    return x, count


def stacked_star_marks(frame, rows, verify_column):
    """A five-star column can split vertically into two OCR rows. Wait only."""
    from .screen_evidence import center, compact, confidence, only
    from .screen_risk import isolated_symbols, price_near

    mw, mh = ocr_bounds_for_frame(frame)
    dy = int(round(layout_of_frame(frame).y_to_canvas(342, "center") - 342))
    mark = only(r for r in rows if compact(r.get("text")) == "¥")
    if (not mark or not verify_column or not center(mark.get("box"), max_width=mw, max_height=mh)
            or not price_near(rows, mark)):
        return ()
    column = star_glint(frame, mark, strict=True)
    if not column or column[1] != 5 or not requirement_stars(frame, column[0] - 351):
        return ()
    x, y = center(mark["box"], max_width=mw, max_height=mh)
    digit = only(r for r in rows if compact(r.get("text")) in ("1", "4") and price_near([r], mark))
    if not digit or not (pt := center(digit.get("box"), max_width=mw, max_height=mh)):
        return ()
    u, v = pt
    w, h = digit["box"][2:]
    # Both boxes lie on the same vertical axis. Keep rejecting horizontal
    # amounts, boxes on the same star, or a second numerical neighbour.
    if (abs(x-u) > 2 or not 342 + dy <= y <= 349 + dy or not 359 + dy <= v <= 370 + dy
            or not 14 <= v-y <= 18 or not 15 <= w <= 19 or not 16 <= h <= 23
            or not isolated_symbols(frame, [r for r in rows if r is not digit])):
        return ()
    if 0 < confidence(mark) < .5 and compact(digit["text"]) == "1":
        return (column,) if verify_column(column[0]) else ()
    # On the final page the last two stars can also be segmented as
    # "￥" and "4". Require the complete 3/4/5 layout and four independent
    # readings of the entire vertical icon strip. Never use this frame.
    # The lower glyph shares a fixed baseline with the final star.
    # Its top edge shifts by one pixel as the highlight fades.
    left, top, width, height = digit["box"]
    if (tuple(mark["box"]) != (914, 330 + dy, 28, 30) or left != 921 or width != 16
            or top + height != 371 + dy or height not in (17, 18)
            or not 0 < confidence(mark) < .9 or not 0 < confidence(digit) < .32
            or requirement_stars(frame, 226) != 3 or requirement_stars(frame, 577) != 4):
        return ()
    return (column,) if verify_column(column[0], terminal=True) else ()


def star_columns(frame, rows, *, verify_column=None):
    """All isolated glyphs must fall on distinct stars. Never remove a veto."""
    from .screen_evidence import center, compact
    from .screen_risk import isolated_symbols

    mw, mh = ocr_bounds_for_frame(frame)
    columns = []
    positions = []
    marks = isolated_symbols(frame, rows, limit=4)
    if not marks:
        return stacked_star_marks(frame, rows, verify_column)
    for row in marks:
        if compact(row["text"]) != "¥":
            return ()
        column = star_glint(frame, row)
        if not column:
            return ()
        x, y = center(row["box"], max_width=mw, max_height=mh)
        if any(abs(x-a) < 15 and abs(y-b) < 15 for a, b in positions):
            return ()
        positions.append((x, y))
        columns.append(column)
    return tuple(columns)


def badge(frame, x):
    """Return the observed state, not a guess from the player's garage."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    dy = int(round(layout.y_to_canvas(466, "center") - 466))
    states = set()
    for scale in template_scales(layout.canvas_height):
        top, bottom = (round(360 + dy + offset * scale) for offset in (106, 144))
        half = round(25 * scale)
        area = canvas[top:bottom, max(0, x-half):min(canvas.shape[1], x+half)]
        if area.size == 0:
            continue
        if (cv2.inRange(area, (155, 87, 0), (179, 112, 16)) > 0).mean() >= .65:
            states.add("blue")
        if (cv2.inRange(area, (68, 0, 230), (105, 17, 255)) > 0).mean() >= .65:
            states.add("red")
    return states.pop() if len(states) == 1 else None


def detail_stars(frame):
    from .mp_detail_match import detail_star_check

    info = detail_star_check(frame, {"min_stars": 1})
    if info["reason"] in (None, "below_star_floor") and 1 <= info["lit"] <= info["total"]:
        return info["lit"], info["total"]


def available_goals(goals, requirements, stars, *, verified_only=False):
    """Keep uncertain cards for scouting, never as a reason to spend a ticket.

    A red badge may outlive a clipped star column. Missing a measurement is
    different from seeing a normal card. Partial progress is independent
    evidence that a card has already been accessible.
    """
    measured = type(stars) is int and 1 <= stars <= 6

    def available(key, pair):
        if pair[0] or key not in requirements:
            return True
        minimum = requirements[key]
        if not measured or type(minimum) is not int or not 1 <= minimum <= 6:
            return not verified_only
        return minimum <= stars

    return {key: pair for key, pair in goals.items() if available(key, pair)}


def recovery_goals(item):
    return available_goals(item.get("goals", {}), item.get("required_stars", {}), item.get("car_stars"))
