"""Evidence for ticketed solo events. The rotation never authorizes a car or a start."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata

import cv2
import numpy as np

from .vehicle_screen import normalize_vehicle_key as key
from .viewport import layout_of_frame, try_to_height_720p, template_scales


GRADES = "DCBAS"
MACH = "Ford Mustang Mach-E1400"
GTR50 = "Nissan GTR-50 Italdesign"

# The player's four rotations, D through S. Two independent vehicle names
# identify a row. Nicknames and check marks are never used as car identities.
ROTATIONS = (
    (("地铁冲刺", "Glickenhaus 004C", "Lotus Emira", "Praga R1"),
     ("铁塔飞跃", "Ford Shelby GR-1", "Ferrari Monza SP1", "Ferrari F50"),
     ("都市艺术", "McLaren Elva", "McLaren Artura", "Bugatti EB110"),
     ("大桥时速", "Raesr Tachyon Speed", "Chevrolet Corvette Grand Sport", "Ferrari FXX K"),
     ("光明大道", "Ferrari F8 Tributo", "Bugatti Veyron 16.4 Grand Sport Vitesse", "Lamborghini SC20")),
    (("急速之争", "Glickenhaus 004C", "Ginetta G60", "KTM X-Bow GTX"),
     ("工业之旅", "Mercedes-Benz CLK-GTR", "Donkervoort D8 GTO Individual Series", "Arash AF10"),
     ("樱花城堡", "McLaren 765LT", "Kepler Motion", "Lamborghini Diablo GT"),
     ("崭露头角", "Porsche Carrera GT", "Ferrari 488 Challenge EVO", "Apollo IE"),
     ("城市穿梭", "FV Frangivento Sorpasso GT3", "Lamborghini Egoista", "Jaguar XJ220S TWR")),
    (("酒店大道", "Glickenhaus 004C", "Ginetta G60", "BMW i8 Roadster"),
     ("桥墩压力", "Arash AF8 Falcon Edition", "Jaguar XE SV Project 8", "Ferrari F50"),
     ("天堂度假村", "Nissan R390 GT1", "Renault R.S. 01", "Ferrari 488 GTB"),
     ("酒店大道", "Citroën GT by Citroën", "Jaguar C-X75", "McLaren P1™"),
     ("海滩登陆", "Naran Hyper Coupe", "Ferrari LaFerrari Aperta", "Jaguar XJ220S TWR")),
    (("发夹弯冲刺", "Glickenhaus 004C", "Lotus Emira", "BMW i8 Roadster"),
     ("沙漠狂奔", "Porsche Panamera Turbo S", "Nissan 370Z Nismo Neon Edition", "Bolwell MK X Nagari 500"),
     # Two nicknames cannot be resolved uniquely from the reference.
     ("长路漫漫", None, "Drako GTE", "Dodge Viper GTS"),
     ("大坝克星", "Puritalia Berlinetta", None, "Lamborghini Aventador SV Coupe"),
     ("蜿蜒之路", "Lamborghini Terzo Millennio", "McLaren 570S Spider", "Vanda Electrics Dendrobium")),
)


def compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def region(rows, rect, minimum=.70):
    left, top, right, bottom = rect
    found = []
    for row in rows:
        if len(row.get("box") or []) != 4 or row.get("confidence", 0) < minimum:
            continue
        x, y, w, h = row["box"]
        if left <= x+w/2 < right and top <= y+h/2 < bottom:
            found.append((y+h/2, x, compact(row["text"])))
    return sorted(found)


def text_in(rows, rect, minimum=.70):
    return "".join(t for _, _, t in region(rows, rect, minimum))


@lru_cache(maxsize=4)
def catalog(root):
    return tuple(json.loads((Path(root)/"data/generated/vehicle_catalog.json").read_bytes())["vehicles"])


def vehicle_key(title):
    name = key(title)
    # The full GTR-50 name also appears with the design credit spelled out.
    # Do not use a bare GT-R, a model year, or an event date as an alias.
    return key(GTR50) if name == "nissangtr50byitaldesign" else name


def identify(title, vehicles, grade=None):
    """No fuzzy matching, particularly for LE/LEGO variants and short model codes."""
    name = vehicle_key(title)
    matches = [v["title"] for v in vehicles if (not grade or v["class"] == grade)
               and key(v["title"]).replace("o", "0") == name.replace("o", "0")]
    return matches[0] if name and len(matches) == 1 else None


def event_title(rows, vehicles, gallery=False, *, frame=None):
    layout = layout_of_frame(frame)
    rect = layout.bounds_ltrb_to_canvas(
        (50, 192, 810, 278) if gallery else (37, 118, 978, 171), "left", v_anchor="top"
    )
    title = text_in(rows, rect)
    if re.fullmatch("[DCBAS]级杯", title):
        return title[0]
    match = re.fullmatch(r"寻车赛事[:：]?(.+)", title)
    if not match or re.search(r"[\u3400-\u9fff]", match[1]):
        return None
    car = identify(match[1], vehicles)
    if gallery and not car and key(match[1]) == "fordmustangimache1400":
        # Vertical background line in the banner. Require both independent
        # readable featured-prize captions before opening this card.
        if all(
            identify(
                text_in(rows, layout.bounds_ltrb_to_canvas((x, 360, x + 125, 413), "right", v_anchor="center")),
                vehicles,
            ) == MACH
            for x in (857, 990)
        ):
            return MACH
    return car


@dataclass(frozen=True)
class Goal:
    car: str
    done: int
    total: int
    tokens: int

    @property
    def pending(self):
        return self.done < self.total


def rotation(grade, goals):
    if grade not in tuple(GRADES) or len(goals) != 3:
        return None
    hits = []
    for group in ROTATIONS:
        track, *models = group[GRADES.index(grade)]
        if sum(bool(model) for model in models) >= 2 and all(
                not model or model == goal.car for model, goal in zip(models, goals)):
            hits.append(track)
    return hits[0] if len(hits) == 1 else None


def fraction(rows, rect, maximum=None, minimum=.70):
    values = set()
    for _, _, text in region(rows, rect, minimum):
        match = re.fullmatch(r"[:：]?(\d{1,2})/(\d{1,2})\+?", text)
        if match:
            values.add((int(match[1]), int(match[2])))
    if len(values) == 1:
        a, b = values.pop()
        if 0 <= a <= b and b and (maximum is None or b == maximum):
            return a, b
    return None


@lru_cache(maxsize=64)
def _template(directory, name):
    return cv2.imdecode(np.fromfile(directory/(name+".png"), np.uint8), cv2.IMREAD_COLOR)


def _tall_scales(frame):
    fh = int(frame.shape[0]) if getattr(frame, "ndim", 0) >= 2 else 720
    return template_scales(fh, rounded=True)


@lru_cache(maxsize=128)
def _scaled_template(directory, name, scale):
    base = _template(directory, name)
    if base is None or scale == 1.0:
        return base
    nh = max(4, int(round(base.shape[0] * scale)))
    nw = max(4, int(round(base.shape[1] * scale)))
    return cv2.resize(base, (nw, nh), interpolation=cv2.INTER_LINEAR if scale > 1.0 else cv2.INTER_AREA)


def match(frame, directory, name, rect, threshold=.94, *, smooth=False):
    x, y, r, b = rect
    x, y, r, b = max(0, int(x)), max(0, int(y)), min(int(r), frame.shape[1]), min(int(b), frame.shape[0])
    best_score = -1.0
    best_pt = None
    haystack = frame[y:b, x:r]
    if smooth and haystack.size:
        haystack = cv2.GaussianBlur(haystack, (3, 3), 0)
    for scale in _tall_scales(frame):
        needle = _scaled_template(directory, name, scale)
        if needle is None or b - y < needle.shape[0] or r - x < needle.shape[1]:
            continue
        if smooth:
            needle = cv2.GaussianBlur(needle, (3, 3), 0)
        _, score, _, (u, v) = cv2.minMaxLoc(cv2.matchTemplate(haystack, needle, cv2.TM_CCOEFF_NORMED))
        if score >= threshold and score > best_score:
            best_score = score
            best_pt = (x + u + needle.shape[1] // 2, y + v + needle.shape[0] // 2)
    return best_pt


def cup_loading_city(frame, rows, directory, grade):
    """Disambiguate 城市穿梭 only on a cup load with both Osaka landmarks."""
    canvas, layout = try_to_height_720p(frame)
    if grade not in tuple(GRADES) or canvas is None:
        return None
    if (text_in(rows, layout.bounds_ltrb_to_canvas((405, 80, 590, 230), "center", v_anchor="top"), .80) != "限时赛事"
            or text_in(rows, layout.bounds_ltrb_to_canvas((405, 230, 687, 290), "center", v_anchor="top"), .85) != grade + "级杯"
            or text_in(rows, layout.bounds_ltrb_to_canvas((405, 290, 917, 355), "center", v_anchor="top"), .80) != "城市穿梭"):
        return None
    if (match(canvas, directory, "osaka_top", layout.bounds_ltrb_to_canvas((1006, 70, 1162, 171), "center", v_anchor="center"), .97)
            and match(canvas, directory, "osaka_base", layout.bounds_ltrb_to_canvas((925, 330, 1075, 429), "center", v_anchor="center"), .97)):
        return "樱花港"
    if (match(canvas, directory, "osaka_bridge", layout.bounds_ltrb_to_canvas((637, 208, 768, 326), "center", v_anchor="center"), .97)
            and match(canvas, directory, "osaka_tower", layout.bounds_ltrb_to_canvas((906, 149, 1064, 263), "center", v_anchor="center"), .97)):
        return "樱花港"
    return None


def fenyr_nameplate(frame, directory, point, template_name):
    """Match both printed lines independently of the large blueprint image."""
    x, y = point
    template = _template(directory, template_name)
    for top, bottom, score in ((116, 134, .975), (138, 151, .95)):
        title = template[top:bottom, 1:119]
        patch = frame[y-77+top:y-77+bottom, x-59:x+59]
        if (patch.shape != title.shape or cv2.absdiff(patch, title).mean() > 12
                or cv2.matchTemplate(patch, title, cv2.TM_CCOEFF_NORMED)[0, 0] < score):
            return False
    return True


def clipped_ford_plate(frame, directory, x, y):
    """Require the visible artwork, Ford badge and both lines at one alignment."""
    canvas, _ = try_to_height_720p(frame)
    if canvas is None:
        return None
    canvas_w = canvas.shape[1]
    if not canvas_w - 116 <= x <= canvas_w - 60:
        return None
    source = _template(directory, "ford_gt_cny")
    for left in range(x-7, x-2):
        width = canvas_w - left
        if not 63 <= width < source.shape[1]:
            continue
        patch = canvas[y-134:y+20, left:]
        template = source[:, :width]
        if patch.shape != template.shape:
            continue
        for start, end, threshold in ((0, 116, .965), (116, 133, .95), (134, 154, .895)):
            a, b = patch[start:end], template[start:end]
            if (cv2.absdiff(a, b).mean() > 15
                    or cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0] < threshold):
                break
        else:
            return left, y


def ticket_cost(frame, directory, detail=False):
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    area = (
        layout.bounds_ltrb_to_canvas((1030, 613, 1200, 689), "right", v_anchor="bottom")
        if detail
        else layout.bounds_ltrb_to_canvas((214, 160, 345, 220), "left", v_anchor="top")
    )
    prefix = "start_" if detail else "cost_"
    tall = canvas.shape[0] > 730
    if tall and not detail:
        area = layout.bounds_ltrb_to_canvas((214, 160, 345, round(220 * canvas.shape[0]/720)), "left", v_anchor="top")
    found = set()
    l, top, right, bottom = area
    crop = canvas[top:bottom, l:right]
    for n, name in enumerate(("one", "two"), 1):
        variants = [prefix + name]
        if tall and (directory / (prefix + name + "_tablet.png")).is_file():
            variants.append(prefix + name + "_tablet")
        for variant in variants:
            for scale in _tall_scales(canvas):
                template = _scaled_template(directory, variant, scale)
                h, w = template.shape[:2]
                if h > crop.shape[0] or w > crop.shape[1]:
                    continue
                _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(crop, template, cv2.TM_CCOEFF_NORMED))
                if score < (.978 if detail else .955):
                    continue
                # Check the numeral in the exact template scale used for this match.
                box = (99, 12, 118, 42) if detail else (32, 5, 49, 30)
                a, b, r, d = (round(v * scale) for v in box)
                if cv2.absdiff(crop[y+b:y+d, x+a:x+r], template[b:d, a:r]).mean() < 11:
                    found.add(n)
    return found.pop() if len(found) == 1 else None


def _meter_plus(frame, rows, rect, token):
    """A trailing OCR dash is only admissible at a separately located green plus."""
    y, x, text = token
    words = region(rows, rect, 0)
    if any(t not in (text, "+", "A", "今", "令") for _, _, t in words):
        return False
    plus = [(cy, cx) for cy, cx, t in region(rows, rect, .70)
            if t == "+" and abs(cy - y) <= 5 and 50 <= cx - x <= 105]
    if len(plus) != 1:
        return False
    cy, left = plus[0]
    candidates = [row["box"] for row in rows if compact(row.get("text", "")) == "+"
                  and len(row.get("box", ())) == 4 and row["box"][0] == left
                  and row["box"][1] + row["box"][3] / 2 == cy]
    if len(candidates) != 1:
        return False
    return _green_cross(frame, candidates[0])


def _green_cross(frame, box):
    l, t, w, h = map(int, box)
    if not (12 <= w <= 45 and 12 <= h <= 38):
        return False
    patch = frame[t:t+h, l:l+w]
    if patch.shape[:2] != (h, w):
        return False
    b, g, r = cv2.split(patch)
    bright = (g > 175) & (r > 125) & (b < 100)
    # Require a thin cross through the middle, not a minus sign or filled button.
    xs = np.flatnonzero(bright.sum(axis=0) >= h * .70)
    ys = np.flatnonzero(bright.sum(axis=1) >= w * .55)
    return bool(1 <= xs.size <= 5 and 1 <= ys.size <= 5 and
                abs(xs.mean() - w/2) <= 4 and abs(ys.mean() - h/2) <= 4 and
                bright.mean() < .35)


def _confirm_meter(layout, rect, token, reread, *, require_plus):
    raw = re.fullmatch(r"[A今令]?(10|[0-9])/10-", token[2])
    if not raw:
        return None
    allowed = (raw[1]+"/10+",) if require_plus else (raw[1]+"/10", raw[1]+"/10+")
    scans = [(1054, 74, 200, 84)]
    if require_plus:
        scans.append((1060, 58, 203, 104))
    for roi in scans:
        local = reread(layout.roi_xywh_to_canvas(roi, "right", v_anchor="top"))
        confirmed = [(x, y) for y, x, t in region(local, rect, .97 if require_plus else .90)
                     if t in allowed and abs(y - token[0]) <= 6 and abs(x - token[1]) <= 12]
        if (len(confirmed) != 1 or any(compact(r["text"]) not in (*allowed, "A", "令", "今", "+")
                                        for r in local)
                or sum(any(c.isdigit() for c in r["text"]) for r in local) != 1):
            return None
    return int(raw[1])


def tickets(frame, rows, directory, detail=False, *, reread=None):
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    if detail:
        icon = match(canvas, directory, "detail_tickets",
                     layout.bounds_ltrb_to_canvas((988, 146, 1110, 214), "right", v_anchor="top"), .85)
        rect = layout.bounds_ltrb_to_canvas((1075, 154, 1203, 207), "right", v_anchor="top")
    else:
        icon = match(canvas, directory, "tickets",
                     layout.bounds_ltrb_to_canvas((1030, 68, 1153, 152), "right", v_anchor="top"), .85)
        rect = layout.bounds_ltrb_to_canvas((1100, 82, 1245, 142), "right", v_anchor="top")
    pair = fraction(rows, rect, 10)
    if icon and pair:
        if layout.canvas_height > 730 and any(
                re.search(r"[0-9/]", t) and not re.fullmatch(rf"[:：]?{pair[0]}/10[+]?", t)
                for _, _, t in region(rows, rect, 0)):
            return None
        return pair[0]
    if not icon or layout.canvas_height <= 730:
        return None
    # PP-OCR can split a single fraction into "10/" and "10" beside the +.
    tokens = sorted((y, x, t) for y, x, t in region(rows, rect, 0) if re.search(r"[0-9/]", t))
    strong = region(rows, rect, .90)
    # Only a split green plus can request a separate local OCR. Never repair a
    # digit, change the denominator, or accept the low-confidence read alone.
    if (not detail and reread is not None and len(tokens) == 1 and tokens[0] in region(rows, rect, .70)
            and tokens[0][2].endswith("-")):
        token = tokens[0]
        split = _meter_plus(canvas, rows, rect, token)
        if token not in strong and split:
            return _confirm_meter(layout, rect, token, reread, require_plus=False)
        if token in strong and not split:
            # The full meter shifts left. Never trust a weak standalone plus.
            # Verify the shape at its right-hand anchor, then require a complete
            # high-confidence fraction WITH plus in each of two different crops.
            words = region(rows, rect, 0)
            boxes = [r["box"] for r in rows if compact(r.get("text", "")) == "+" and region([r], rect, 0)]
            cx, cy = layout.point_to_canvas((1217, 112), "right", v_anchor="top")
            if (len(boxes) == 1 and all(t in (token[2], "+", "A", "今", "令") for _, _, t in words)
                    and abs(boxes[0][0] + boxes[0][2]/2 - cx) <= 5
                    and abs(boxes[0][1] + boxes[0][3]/2 - cy) <= 5
                    and abs(token[0] - cy) <= 5 and 50 <= boxes[0][0]-token[1] <= 105
                    and _green_cross(canvas, boxes[0])):
                return _confirm_meter(layout, rect, token, reread, require_plus=True)
    if not tokens or len(tokens) > 2 or any(token not in strong for token in tokens):
        return None
    tokens.sort(key=lambda token: token[1])
    if len(tokens) == 2 and (abs(tokens[0][0] - tokens[1][0]) > 5
                             or not 12 <= tokens[1][1] - tokens[0][1] <= 75
                             or not tokens[0][2].endswith("/")):
        return None
    text = "".join(t for _, _, t in tokens)
    if not detail and len(tokens) == 1 and text.endswith("-") and _meter_plus(canvas, rows, rect, tokens[0]):
        text = text[:-1]
    meter = re.fullmatch(r"[A今令]?(10|[0-9])/10[+]?", text)
    return int(meter[1]) if meter else None


def cup_column(layout, ref_center):
    # On tall tablets the strip grows from its left margin; header and counters
    # have different offsets relative to the centre of the enlarged panel.
    ratio = layout.canvas_height / 720 if layout.canvas_height > 730 else 1.
    center = round(layout.x_to_canvas(95 + (ref_center - 95) * ratio, "left"))
    header = round(layout.y_to_canvas(295, "center") - 295)
    return center, header, header + round(136 * (ratio - 1))


def earned_card(frame, rows, directory, center):
    """Completed cards shrink the reward and draw a tick before the fraction."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    _, header_dy, dy = cup_column(layout, 224)
    edge = canvas[295+dy:501+dy, max(0, center-128):max(0, center-87)]
    if edge.size == 0 or (edge[:, :, 1] > 190).mean() < .87:
        return None
    if not match(canvas, directory, "earned_token", (center-69, 315+dy, center+69, 426+dy), .92):
        return None
    if not match(canvas, directory, "earned_tick", (center-55, 456+dy, center+13, 513+dy), .90):
        return None
    header = text_in(rows, (center-110, 260+header_dy, center+110, 300+header_dy), .84)
    amount = text_in(rows, (center-58, 409+dy, center+58, 454+dy), .80)
    if not re.fullmatch(r"[1-9]\d{0,2}", amount) or header != amount+"蓝币":
        return None
    rect = (center-66, 460+dy, center+66, 506+dy)
    readings = region(rows, rect, .62)
    if len(readings) > 1:
        # A small overlapping box can repeat only the last digit of a complete
        # fraction. The tick, prize, full counter template and amount must still agree.
        if layout.canvas_height <= 730 or len(readings) != 2 or len(region(rows, rect, 0)) != 2:
            return None
        full, suffix = sorted(readings, key=lambda r: r[1])
        if (full[2], suffix[2]) not in (("1/1", "1"), ("2/2", "2")):
            return None
        boxes = {r[1]: row["box"] for row in rows for r in region([row], rect, .90)}
        if len(boxes) != 2:
            return None
        x, y, w, h = boxes[full[1]]
        u, v, a, b = boxes[suffix[1]]
        if not (x+w*.5 < u < x+w and u+a <= x+w+7 and 0 < a <= w*.6
                and y-3 <= v and v+b <= y+h+3 and abs(full[0] - suffix[0]) <= 4):
            return None
        readings = [full]
    # A tick followed by 2/2 is often OCRed as "/212". Verify the complete
    # counter visually and veto any legible, conflicting fraction.
    value = readings[0][2] if readings else ""
    counter = re.fullmatch(r"[√✓✔/V]?(\d)/(\d)", value)
    for total, label in enumerate(("done_one", "done_two"), 1):
        variants = [label]
        if layout.canvas_height > 730 and (directory / (label + "_tablet.png")).is_file():
            variants.append(label + "_tablet")
        half = 56 if layout.canvas_height > 730 else 50
        if any(match(canvas, directory, variant, (center-half, 460+dy, center+half, 511+dy), .965)
               for variant in variants):
            if counter and (int(counter[1]), int(counter[2])) != (total, total):
                return None
            return total, int(amount)


def _empty_cup_counter(canvas, rows, directory, rect, center, dy, reread):
    """The blue repeat arrow may join the 0. Require the full badge AND separate digits."""
    if canvas.shape[0] <= 730 or reread is None:
        return None
    raw = region(rows, rect, 0)
    if len(raw) > 1:
        return None
    if raw:
        y, x, text = raw[0]
        # Never repair a legible alternative fraction or an unexpected prefix.
        if (not re.fullmatch(r"[25]0/[12]?", text) or abs(y - (485+dy)) > 6
                or not center-47 <= x <= center-24):
            return None
    totals = [total for total in (1, 2) if match(canvas, directory, f"zero_of_{total}_tablet", rect, .985)]
    if len(totals) != 1:
        return None
    total = totals[0]
    if raw and text[-1] != "/" and text[-1] != str(total):
        return None
    local = reread((center-19, 454+dy, 70, 63))
    if len(local) != 1:
        return None
    digits = region(local, rect, .95)
    if (len(digits) == 1 and digits[0][2] == f"0/{total}" and abs(digits[0][0] - (485+dy)) <= 6
            and center-19 <= digits[0][1] <= center-6):
        return 0, total
    return None


def cup_goals(frame, rows, directory, vehicles, grade, *, issues=None, reread=None):
    """Bind the card image, prize, counter and win requirement within each column."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return ()
    _, header_dy, dy = cup_column(layout, 224)
    goals = []

    def reject(column, reason):
        if issues is not None:
            issues.append(f"第 {column} 栏{reason}")
        return ()

    for column, ref_center in enumerate((224, 523, 822), 1):
        center, _, dy = cup_column(layout, ref_center)
        rect = (center-138, 508+dy, center+138, 582+dy)
        desc = text_in(rows, rect)
        if layout.canvas_height > 730:
            # OCR may split the model off the same baseline a few pixels higher.
            parts = region(rows, rect)
            lines = []
            for y, x, text in parts:
                if not lines or y - lines[-1][0][0] > 6:
                    lines.append([])
                lines[-1].append((y, x, text))
            desc = "".join(t for line in lines for _, _, t in sorted(line, key=lambda p: p[1]))
        rule = re.fullmatch(r"使用该车辆赢得比赛[:：]?(.+)", desc)
        car = identify(rule[1], vehicles, grade) if rule else None
        if not car:
            return reject(column, f"获胜条件或车型未确认（{desc[:55] or '空'}）")
        if any(goal.car == car for goal in goals):
            return reject(column, f"车型重复（{car}）")
        earned = earned_card(canvas, rows, directory, center)
        if earned:
            goals.append(Goal(car, earned[0], earned[0], earned[1]))
            continue
        if not match(canvas, directory, "token", (center-78, 277+dy, center+78, 430+dy), .91):
            return reject(column, f" {car} 的蓝币图标或完成标记未确认")
        counter = (center-77, 453+dy, center+77, 513+dy)
        pair = fraction(rows, counter)
        if layout.canvas_height > 730:
            if pair and any(re.search(r"[0-9/]", t) and not re.fullmatch(rf"[:：]?{pair[0]}/{pair[1]}", t)
                            for _, _, t in region(rows, counter, 0)):
                return reject(column, f" {car} 的胜场读数冲突")
            if not pair:
                pair = _empty_cup_counter(canvas, rows, directory, counter, center, dy, reread)
        # The repeat icon to the left of 1/2 can be read as a kana character.
        # The entire yellow counter, including both digits, must also match.
        if (not pair and text_in(rows, counter, .62) == "の1/2"
                and match(canvas, directory, "one_of_two", (center-55, 453+dy, center+55, 513+dy), .97)):
            pair = (1, 2)
        amount = text_in(rows, (center-58, 409+dy, center+58, 454+dy), .83)
        if not pair or pair[0] == pair[1]:
            raw = text_in(rows, counter, .20)
            return reject(column, f" {car} 的胜场未确认（{raw[:16] or '空'}）")
        if not re.fullmatch(r"[1-9]\d{0,2}", amount):
            return reject(column, f" {car} 的蓝币数量未确认（{amount[:12] or '空'}）")
        goals.append(Goal(car, *pair, int(amount)))
    return tuple(goals)


def timed_centers(frame):
    """Visible timed entries only. The bottom of the tile may contain a claim button."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return
    canvas_h, canvas_w = canvas.shape[:2]
    ratio = canvas_h / 720.0 if canvas_h > 730 else 1.0
    if ratio > 1.0:
        y0 = max(0, int(round(480 * ratio)) - 6)
        y1 = min(canvas_h, int(round(511 * ratio)) + 6)
        w_min, w_max = int(round(105 * ratio)), int(round(140 * ratio))
        area_min = int(round(1350 * ratio * ratio))
        center_dx = int(round(81 * ratio))
    else:
        y0 = int(round(layout.y_to_canvas(480, "bottom")))
        y1 = int(round(layout.y_to_canvas(511, "bottom")))
        w_min, w_max, area_min, center_dx = 111, 133, 1500, 81
    # Filled red countdown strip at the top, including the small clock.
    b, g, r = cv2.split(canvas[y0:y1])
    mask = ((r > 180) & (b < 145) & (g < 105)).astype("uint8")
    runs = cv2.connectedComponentsWithStats(mask)[2][1:]
    for start, _, width, _, area in runs:
        if not w_min <= width <= w_max or area < area_min:
            continue
        x = int(start) + center_dx
        if 60 < x < canvas_w - 60:
            yield x


def _unique_template_match(canvas, directory, name, rect, threshold):
    """Return unique (cx, cy) match inside rect (supporting tall-tablet scale), or None."""
    x0, y0, x1, y1 = rect
    x0, y0 = max(0, int(x0)), max(0, int(y0))
    x1, y1 = min(int(x1), canvas.shape[1]), min(int(y1), canvas.shape[0])
    best_score = -1.0
    best_pt = None
    for scale in _tall_scales(canvas):
        needle = _scaled_template(directory, name, scale)
        if needle is None or y1 - y0 < needle.shape[0] or x1 - x0 < needle.shape[1]:
            continue
        scores = cv2.matchTemplate(canvas[y0:y1, x0:x1], needle, cv2.TM_CCOEFF_NORMED)
        _, score, _, (u, v) = cv2.minMaxLoc(scores)
        if score < threshold:
            continue
        h, w = needle.shape[:2]
        scores[max(0, v - h // 2):v + h // 2, max(0, u - w // 2):u + w // 2] = -1.0
        if float(scores.max()) >= threshold:
            return None
        if score > best_score:
            best_score = score
            best_pt = (x0 + u + w // 2, y0 + v + h // 2)
    return best_pt


_ZERO_TICKET_FORBIDDEN_CHARS = frozenset(
    "0123456789"
    "¥￥$€£₩¢₽₹฿₫₴₦₱₲₪₵₸₺₼₾₿"
    "元円币券购买充值付费折价金蓝红点钻解锁跳过广告礼包确认是否免费"
    "一二三四五六七八九十百千万亿两壹贰叁肆伍陆柒捌玖拾〇零"
    "+-.,/:;%@#&*=?!~"
)


def is_zero_ticket_badge_text(cost_text: str) -> bool:
    """Validate OCR text over a visually matched zero-ticket ``[icon]0`` card badge.

    Permits ``("", "0", "今0", "今0面")`` plus on-device PP-OCRv5 readings of the tilted
    white ticket icon joined to digit ``0`` and optional 1-char right-edge card-border bleed
    (e.g. ``△0``, ``◇0``, ``▲0``, ``令0``, ``A0``, ``令0工``, ``令0T``), while strictly rejecting
    any ``[1-9]`` digit, multi-digit number, letter ``O``, currency symbol/unit, Chinese numeral,
    or spend/price keyword (e.g. ``"今1"``, ``"¥0"``, ``"0元"``, ``"2"``, ``"10"``, ``"今O"``, ``"充值"``).
    """
    t = compact(cost_text or "")
    if t in ("", "0", "今0", "今0面"):
        return True
    if not 1 <= len(t) <= 3:
        return False
    zero_positions = [idx for idx, ch in enumerate(t) if ch == "0"]
    if len(zero_positions) != 1:
        return False
    z_idx = zero_positions[0]
    lead = t[:z_idx]
    tail = t[z_idx + 1:]
    if len(lead) > 1 or len(tail) > 1:
        return False
    for ch in lead + tail:
        if ch in _ZERO_TICKET_FORBIDDEN_CHARS or ch.isdigit():
            return False
        if unicodedata.category(ch) == "Sc":
            return False
    if lead and lead.isascii() and lead != "A":
        return False
    if tail and tail.isascii() and tail not in ("T", "I", "|", "]"):
        return False
    return True


def locate_loot_tile_points(frame, rows, directory, *, diag=None):
    """Locate unselected zero-cost Daily Car Loot cards as exact ``(cx, cy)`` points.

    Uses countdown-anchored search first, then falls back to full lower-half image matching
    with ``promo_loot_card.png`` + relative zero-ticket badge verification so neither slot
    order nor ``center`` vs ``bottom`` vertical anchoring on 16:10/3:2/20:9 is hardcoded.
    """
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return []
    canvas_h, canvas_w = canvas.shape[:2]
    ratio = canvas_h / 720.0 if canvas_h > 730 else 1.0
    badge_thr = .85 if ratio > 1.0 else .88
    cost_rx = 86 if ratio > 1.0 else 98
    dy = int(round(481 * ratio - 481)) if ratio > 1.0 else int(round(layout.y_to_canvas(481, "bottom") - 481))
    centers = list(timed_centers(canvas))
    if isinstance(diag, dict):
        diag.update(centers=len(centers), card_hit=0, cost_text=None, zero_badge=0)
    def badge_text(cx, cy):
        rect = (cx + int(42 * ratio), cy - int(96 * ratio),
                cx + int(cost_rx * ratio), cy - int(44 * ratio))
        words = region(rows, rect, 0)
        # An adjacent row can contribute a standalone zero above the badge.
        # Keep all nonzero digits, symbols and same-line duplicates as vetoes.
        if ratio == 1 and [w[2] for w in words] == ["0", "A", "0"]:
            above, icon, digit = words
            if (icon[0] - above[0] >= 16 and abs(icon[0] - digit[0]) <= 3
                    and icon[1] < digit[1] and abs(digit[0] - (cy - 74)) <= 5):
                words = words[1:]
        return "".join(w[2] for w in words)

    found = []
    for x in centers:
        if not 120 <= x <= canvas_w - 130:
            continue
        card_pt = match(canvas, directory, "promo_loot_card",
                        (x - int(62 * ratio), int(505 * ratio), x + int(62 * ratio), int(640 * ratio)), .88)
        if not card_pt:
            continue
        cx, cy = card_pt
        cost_text = badge_text(cx, cy)
        has_badge = any(match(canvas, directory, name,
                              (cx + int(22 * ratio), cy - int(104 * ratio), cx + int(102 * ratio), cy - int(42 * ratio)), badge_thr)
                        for name in ("promo_free_ticket", "promo_loot_zero"))
        if isinstance(diag, dict):
            diag["card_hit"] = 1
            diag["cost_text"] = cost_text
            diag["zero_badge"] = int(bool(has_badge))
        if not is_zero_ticket_badge_text(cost_text) or not has_badge:
            continue
        found.append((x if ratio == 1.0 else cx, 570 + dy if ratio == 1.0 else cy))
    if found:
        return found

    # Direct image fallback across the full lower half (covers slot #1/#2/#3/... and
    # any vertical anchoring or card scaling on 16:10 / 3:2 / 20:9).
    strip = (60, 470, max(61, canvas_w - 60), max(471, canvas_h - 10))
    hit = _unique_template_match(canvas, directory, "promo_loot_card", strip, .88)
    if not hit:
        return []
    cx, cy = hit
    if not 120 <= cx <= canvas_w - 130:
        return []
    cost_text = badge_text(cx, cy)
    has_badge = any(match(canvas, directory, name,
                          (cx + int(22 * ratio), cy - int(104 * ratio), cx + int(102 * ratio), cy - int(42 * ratio)), badge_thr)
                    for name in ("promo_free_ticket", "promo_loot_zero"))
    if isinstance(diag, dict):
        diag["card_hit"] = 1
        diag["cost_text"] = cost_text
        diag["zero_badge"] = int(bool(has_badge))
    if is_zero_ticket_badge_text(cost_text) and has_badge:
        return [(cx, cy)]
    return []


def loot_tiles(frame, rows, directory):
    """Unselected zero-cost Daily Car Loot cards only (image-driven, slot-order independent)."""
    for cx, _cy in locate_loot_tile_points(frame, rows, directory):
        yield cx


def gallery_cards(frame, directory, kind):
    """Only the unselected timed cards. Old reward tiles have no countdown strip."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return []
    canvas_w = canvas.shape[1]
    dy = int(round(layout.y_to_canvas(509, "bottom") - 509))
    points = []
    pad = round(layout.extra_height * .20)
    for x in timed_centers(canvas):
        if not 96 <= x <= canvas_w - 96:
            continue
        if kind == "hunt":
            found = match(canvas, directory, "trial", (x-87, 509+dy-pad, x+53, 546+dy+pad), .87)
        else:
            found = match(canvas, directory, "cup_"+kind.lower(), (x-60, 526+dy-pad, x+60, 637+dy+pad), .93)
        if found:
            points.append((x, 575 + dy))
    return sorted(points, reverse=True)


def _trial_body(canvas, rows, directory, layout, x):
    """Locate the PC trial banner after downsampling. Only the tile body is eligible."""
    if layout.canvas_height <= 730 or not rows:
        return None
    cy = round(layout.y_to_canvas(503, "bottom"))
    rect = (x-96, cy-27, x+64, cy+34)
    labels = region(rows, rect, .90)
    if len(labels) != 1 or labels[0][2] != "免费尝试!":
        return None
    # Match the existing desktop artwork at all three scales. Symmetrical
    # antialiasing reduces interpolation noise on the small Chinese strokes.
    pos = match(canvas, directory, "trial", rect, .93, smooth=True)
    if (not pos or abs(pos[1]-labels[0][0]) > 4 or not 32 <= pos[0]-labels[0][1] <= 56
            or not 10 <= x-pos[0] <= 35 or not 96 <= pos[0] <= canvas.shape[1]-96):
        return None
    return pos[0]


def gallery_choices(frame, directory, kind, inspected, *, allow_slots=False, rows=()):
    """Rank artwork first. A live slot is only a preview, never an event identity."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return
    canvas_w = canvas.shape[1]
    dy = int(round(layout.y_to_canvas(542, "bottom") - 542))
    condition = kind == "condition"
    targets = {x for x, _ in gallery_cards(canvas, directory, "hunt" if condition else kind)}
    active = set()
    for x in timed_centers(canvas):
        target = x
        if (kind in ("hunt", "condition") and x not in targets and 96 <= x <= canvas_w - 80):
            trial = _trial_body(canvas, rows, directory, layout, x)
            if trial:
                target = trial
                targets.add(target)
        if 96 <= target <= canvas_w - 96:
            active.add(target)
    # Gallery order differs across rotations. Condition discovery works left
    # to right, car hunt right to left. Neither route enters a card by slot.
    for x in sorted(active, key=lambda p: (p in targets, -p if condition else p), reverse=True):
        if x not in targets and not allow_slots:
            continue
        tile = canvas[542+dy:616+dy, x-56:x+56]
        if any(tile.shape == old.shape and cv2.absdiff(tile, old).mean() < 9 for old in inspected):
            continue
        yield x, x in targets, tile


def hunt_badges(frame, rows):
    """Visible reward strips only. Never turn an inferred finish time into a pack count."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return {}
    canvas_w = canvas.shape[1]
    dy = int(round(layout.y_to_canvas(514, "center") - 514))
    badges = {}
    for row in rows:
        x, y, w, h = row["box"]
        center = x+w//2
        if not 514+dy < y+h/2 < 575+dy or row.get("confidence", 0) < .80 or not 108 < center < canvas_w - 108:
            continue
        label = compact(row["text"])
        if not re.fullmatch(r"(?:打破比赛用时纪?录:\d+秒|漂移米数:\d+)", label):
            continue
        if "寻车赛事包" not in text_in(rows, (center-102, 253+dy, center+102, 315+dy)):
            continue
        b, g, r = cv2.split(canvas[467+dy:509+dy, center-48:center+48])
        if ((g > 185) & (r > 125) & (b < 100)).mean() > .31:
            badges[label] = True
        elif ((g > 64) & (r < 55) & (b > 112)).mean() > .30:
            badges[label] = False
    return badges


@dataclass(frozen=True)
class Card:
    x: int
    y: int
    title: str
    trial: bool


def fueled_cards(frame, rows):
    """The daily list has a different pitch from multiplayer. Anchor on fuel badges."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return []
    canvas_h, canvas_w = canvas.shape[:2]
    cards = []
    for ref_y in (389, 632):
        y = int(round(layout.y_to_canvas(ref_y, "center")))
        if y < 0 or y + 25 > canvas_h:
            continue
        b, g, r = cv2.split(canvas[y:y+25])
        mask = ((g > 185) & (b < 115) & (r > 125) & (g.astype("int16") > r+15.))
        for x, _, width, _, pixels in cv2.connectedComponentsWithStats(mask.astype("uint8"))[2][1:]:
            if not (45 <= width <= 77 and pixels > 260 and x < canvas_w - 170):
                continue
            x = int(x)
            name = text_in(rows, (x+300, y-64, x+460, y-15), .46)
            trial = "免费试驾" in text_in(rows, (x, y-203, x+235, y-147))
            cards.append(Card(x+130, y-75, name, trial))
    return sorted(cards, key=lambda c: (-c.x, c.y))


def single_target(frame, rows, allowed, vehicles):
    """Only named events may inspect a lone card without a two-row origin."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return False
    canvas_w = canvas.shape[1]
    y0 = int(round(layout.y_to_canvas(460, "center")))
    y1 = int(round(layout.y_to_canvas(640, "center")))
    if (canvas[y0:y1, 75:canvas_w-75].max(axis=2) < 130).mean() < .98:
        return False
    cards = fueled_cards(canvas, rows)
    expected_y = int(round(layout.y_to_canvas(314, "center")))
    return (len(cards) == 1 and cards[0].y == expected_y and 145 <= cards[0].x <= canvas_w - 340
            and identify(cards[0].title, vehicles) in allowed)


def clipped_card_identity(card, rows, vehicles, *, frame=None):
    """At the right edge both blueprint lines can end mid-word."""
    canvas_w = layout_of_frame(frame).canvas_width
    if not vehicles or not canvas_w - 303 <= card.x <= canvas_w - 200:
        return None
    parts = []
    for r in rows:
        x, y, w, h = r["box"]
        if card.x+170 <= x+w/2 and card.y+11 < y+h/2 < card.y+56:
            if x+w < canvas_w - 8 or r.get("confidence", 0) < .83:
                return None
            parts.append((y+h/2, key(r["text"])))
    if len(parts) != 2:
        return None
    (y1, brand), (y2, model) = sorted(parts)
    if len(brand) < 4 or len(model) < 5 or not 12 <= y2-y1 <= 25:
        return None
    matches = []
    for v in vehicles:
        make, _, rest = v["title"].partition(" ")
        if key(make).startswith(brand) and key(rest).startswith(model):
            matches.append(v["title"])
    return matches[0] if len(matches) == 1 else None


def candidate(frame, rows, car, hunt, vehicles=()):
    # A partial label may open a detail for inspection, never a race.
    from difflib import SequenceMatcher
    target = key(car)
    brand = key(car.split()[0])
    found = []
    for card in fueled_cards(frame, rows):
        name = vehicle_key(card.title)
        if not name or (name == brand and name != target):
            continue
        if name != target and vehicles and identify(card.title, vehicles) not in (None, car):
            continue
        if (target and (name == target or
                        clipped_card_identity(card, rows, vehicles, frame=frame) == car or
                        (len(name) >= 7 and len(target) >= 9
                         and SequenceMatcher(None, name, target).ratio() >= .84)
                        or (target == key(MACH) and card.trial and "mustang" in name))):
            found.append(card)
    if found:
        return found[0] if hunt or len(found) == 1 else None


def verified_name(frame, rows, directory, car, vehicles):
    from .mp_detail_match import Nameplate
    canvas, layout = try_to_height_720p(frame)
    plate = Nameplate.read(rows, frame=canvas)
    if plate.conflict or not plate.rating:
        return None
    name = vehicle_key("".join(s for _, _, s in sorted(plate.names)))
    if name == key(car):
        return plate.rating
    if (canvas is not None and car == MACH and name.startswith("ford") and
            any(token in name for token in ("mach", "mustangm", "e1400")) and
            match(canvas, directory, "mach_plate", layout.bounds_ltrb_to_canvas((65, 155, 178, 204), "left", v_anchor="top"), .976)):
        return plate.rating
    # The scrolling model name can clip on the right. Require a unique catalog
    # prefix AND the fixed blueprint caption in the upper left.
    small = key(text_in(rows, layout.bounds_ltrb_to_canvas((59, 167, 167, 200), "left", v_anchor="top"), .68))
    if (len(name) >= 10 and key(car).startswith(name)
            and sum(key(v["title"]).startswith(name) for v in vehicles) == 1
            and len(small) >= 4 and key(car).endswith(small)):
        return plate.rating


class ScrollingTitle:
    """Full model coverage from two exact marquee slices on one detail page."""
    def __init__(self):
        self.identity = None
        self.slices = set()
        self.proved = False

    def prove(self, rows, car, vehicles, *, frame=None):
        from .mp_detail_match import Nameplate
        layout = layout_of_frame(frame)
        plate = Nameplate.read(rows, frame=frame)
        if not plate.rating or plate.conflict:
            return None
        top = [s for _, _, s in region(rows, layout.bounds_ltrb_to_canvas((150, 103, 480, 132), "left", v_anchor="top"), .83)]
        bottom = sorted((x, s) for _, x, s in region(rows, layout.bounds_ltrb_to_canvas((150, 132, 480, 163), "left", v_anchor="top"), .83))
        if len(top) != 1 or len(bottom) != 1 or len(plate.names) != 2:
            return None
        brand, part = key(top[0]), key(bottom[0][1])
        identity = car, brand, plate.rating
        if self.identity != identity:
            self.identity, self.slices, self.proved = identity, set(), False
        if (not brand or not key(car).startswith(brand)
                or not any(key(car[:i]) == brand for i, c in enumerate(car) if c == " ")):
            return None
        model = key(car)[len(brand):]
        if (not 8 <= len(part) < len(model) or model.count(part) != 1
                or [v["title"] for v in vehicles if part in key(v["title"])] != [car]):
            return None
        self.slices.add(part)
        self.proved = self.proved or any(
            model.startswith(left) and model.endswith(right) and left != right
            and len(left)+len(right) >= len(model)+4
            for left in self.slices for right in self.slices)
        return plate.rating if self.proved else None


def start_status(frame, rows, directory, expected_cost):
    """Permit only the exact ticket glyph and numeral. Leave the MP guard intact."""
    from .mp_classic_screen import read_mp_detail_status
    canvas, layout = try_to_height_720p(frame)
    if canvas is None or not expected_cost or ticket_cost(canvas, directory, True) != expected_cost:
        return None
    bx0, by0, bx1, by1 = layout.bounds_ltrb_to_canvas((1030, 609, 1195, 686), "right", v_anchor="bottom")
    clean = []
    start = False
    for word in rows:
        x, y, w, h = word["box"]
        text = compact(word["text"])
        if bx0 < x+w/2 < bx1 and by0 < y+h/2 < by1:
            if re.fullmatch(r"开始[今令又A]?[12]?", text) and word["confidence"] >= .65:
                if re.search(r"\d", text) and not text.endswith(str(expected_cost)):
                    return None
                start = True
                word = dict(word, text="开始")
            elif re.search(r"\d", text):
                return None
        clean.append(word)
    if start:
        return read_mp_detail_status(canvas, clean, require_verified_fuel=True)
