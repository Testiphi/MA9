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


def event_title(rows, vehicles, gallery=False):
    rect = (50, 192, 810, 278) if gallery else (37, 118, 978, 171)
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
        if all(identify(text_in(rows, (x, 360, x+125, 413)), vehicles) == MACH
               for x in (857, 990)):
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


def match(frame, directory, name, rect, threshold=.94):
    x, y, r, b = rect
    x, y, r, b = max(0, x), max(0, y), min(r, frame.shape[1]), min(b, frame.shape[0])
    needle = _template(directory, name)
    if b-y < needle.shape[0] or r-x < needle.shape[1]:
        return None
    _, score, _, (u, v) = cv2.minMaxLoc(cv2.matchTemplate(frame[y:b, x:r], needle, cv2.TM_CCOEFF_NORMED))
    if score >= threshold:
        return x+u+needle.shape[1]//2, y+v+needle.shape[0]//2


def cup_loading_city(frame, rows, directory, grade):
    """Disambiguate 城市穿梭 only on a cup load with both Osaka landmarks."""
    if grade not in tuple(GRADES) or frame.shape != (720, 1280, 3):
        return None
    if (text_in(rows, (405, 80, 590, 230), .80) != "限时赛事"
            or text_in(rows, (405, 230, 687, 290), .85) != grade + "级杯"
            or text_in(rows, (405, 290, 917, 355), .80) != "城市穿梭"):
        return None
    if (match(frame, directory, "osaka_top", (1006, 70, 1162, 171), .97)
            and match(frame, directory, "osaka_base", (925, 330, 1075, 429), .97)):
        return "樱花港"
    if (match(frame, directory, "osaka_bridge", (637, 208, 768, 326), .97)
            and match(frame, directory, "osaka_tower", (906, 149, 1064, 263), .97)):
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
    if frame.shape != (720, 1280, 3) or not 1164 <= x <= 1220:
        return None
    source = _template(directory, "ford_gt_cny")
    for left in range(x-7, x-2):
        width = 1280-left
        if not 63 <= width < source.shape[1]:
            continue
        patch = frame[y-134:y+20, left:]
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
    area = (1030, 613, 1200, 689) if detail else (214, 160, 345, 220)
    prefix = "start_" if detail else "cost_"
    found = []
    for n, name in enumerate(("one", "two"), 1):
        loc = match(frame, directory, prefix+name, area, .978 if detail else .955)
        if not loc:
            continue
        # A glyph on a large button can dominate the correlation. Independently
        # require its numeral so that a different ticket quantity cannot pass.
        template = _template(directory, prefix+name)
        x, y = loc[0]-template.shape[1]//2, loc[1]-template.shape[0]//2
        a, b, r, d = (99, 12, 118, 42) if detail else (32, 5, 49, 30)
        if cv2.absdiff(frame[y+b:y+d, x+a:x+r], template[b:d, a:r]).mean() < 11:
            found.append(n)
    return found[0] if len(found) == 1 else None


def tickets(frame, rows, directory, detail=False):
    if detail:
        icon = match(frame, directory, "detail_tickets", (988, 146, 1110, 214))
        rect = (1075, 154, 1203, 207)
    else:
        icon = match(frame, directory, "tickets", (1030, 68, 1153, 146))
        rect = (1100, 82, 1245, 135)
    pair = fraction(rows, rect, 10)
    if icon and pair:
        return pair[0]


def earned_card(frame, rows, directory, center):
    """Completed cards shrink the reward and draw a tick before the fraction."""
    edge = frame[295:501, center-128:center-87]
    if (edge[:, :, 1] > 190).mean() < .87:
        return None
    if not match(frame, directory, "earned_token", (center-69, 315, center+69, 426), .92):
        return None
    if not match(frame, directory, "earned_tick", (center-55, 456, center+13, 513), .90):
        return None
    header = text_in(rows, (center-110, 260, center+110, 300), .84)
    amount = text_in(rows, (center-58, 409, center+58, 454), .80)
    if not re.fullmatch(r"[1-9]\d{0,2}", amount) or header != amount+"蓝币":
        return None
    readings = region(rows, (center-66, 460, center+66, 506), .62)
    if len(readings) > 1:
        return None
    # A tick followed by 2/2 is often OCRed as "/212". Verify the complete
    # counter visually and veto any legible, conflicting fraction.
    value = readings[0][2] if readings else ""
    counter = re.fullmatch(r"[√✓✔/V]?(\d)/(\d)", value)
    for total, label in enumerate(("done_one", "done_two"), 1):
        if match(frame, directory, label, (center-50, 460, center+50, 511), .965):
            if counter and (int(counter[1]), int(counter[2])) != (total, total):
                return None
            return total, int(amount)


def cup_goals(frame, rows, directory, vehicles, grade, *, issues=None):
    """Bind the card image, prize, counter and win requirement within each column."""
    goals = []

    def reject(column, reason):
        if issues is not None:
            issues.append(f"第 {column} 栏{reason}")
        return ()

    for column, center in enumerate((224, 523, 822), 1):
        rect = (center-138, 508, center+138, 582)
        desc = text_in(rows, rect)
        rule = re.fullmatch(r"使用该车辆赢得比赛[:：]?(.+)", desc)
        car = identify(rule[1], vehicles, grade) if rule else None
        if not car:
            return reject(column, f"获胜条件或车型未确认（{desc[:55] or '空'}）")
        if any(goal.car == car for goal in goals):
            return reject(column, f"车型重复（{car}）")
        earned = earned_card(frame, rows, directory, center)
        if earned:
            goals.append(Goal(car, earned[0], earned[0], earned[1]))
            continue
        if not match(frame, directory, "token", (center-78, 277, center+78, 430), .91):
            return reject(column, f" {car} 的蓝币图标或完成标记未确认")
        counter = (center-77, 453, center+77, 513)
        pair = fraction(rows, counter)
        # The repeat icon to the left of 1/2 can be read as a kana character.
        # The entire yellow counter, including both digits, must also match.
        if (not pair and text_in(rows, counter, .62) == "の1/2"
                and match(frame, directory, "one_of_two", (center-55, 453, center+55, 513), .97)):
            pair = (1, 2)
        amount = text_in(rows, (center-58, 409, center+58, 454), .83)
        if not pair or pair[0] == pair[1]:
            raw = text_in(rows, counter, .20)
            return reject(column, f" {car} 的胜场未确认（{raw[:16] or '空'}）")
        if not re.fullmatch(r"[1-9]\d{0,2}", amount):
            return reject(column, f" {car} 的蓝币数量未确认（{amount[:12] or '空'}）")
        goals.append(Goal(car, *pair, int(amount)))
    return tuple(goals)


def timed_centers(frame):
    """Visible timed entries only. The bottom of the tile may contain a claim button."""
    # Filled red countdown strip at the top, including the small clock.
    b, g, r = cv2.split(frame[480:511])
    mask = ((r > 192) & (b < 140) & (g < 96)).astype("uint8")
    runs = cv2.connectedComponentsWithStats(mask)[2][1:]
    for start, _, width, _, area in runs:
        if not 111 <= width <= 133 or area < 1500:
            continue
        x = int(start) + 81
        if 60 < x < 1220:
            yield x


def loot_tiles(frame, rows, directory):
    """Unselected zero-cost cards only. Coordinates follow the live countdown strips."""
    for x in timed_centers(frame):
        if not 120 <= x <= 1150:
            continue
        if not match(frame, directory, "promo_loot_card", (x-48, 521, x+47, 619), .97):
            continue
        text = text_in(rows, (x+60, 486, x+84, 510), 0)
        if text not in ("", "0", "今0"):
            continue
        # Both references include the actual zero. The first carries a notification dot.
        if any(match(frame, directory, name, (x+35, 481, x+87, 512), .980)
               for name in ("promo_free_ticket", "promo_loot_zero")):
            yield x


def gallery_cards(frame, directory, kind):
    """Only the unselected timed cards. Old reward tiles have no countdown strip."""
    points = []
    for x in timed_centers(frame):
        if not 96 <= x <= 1184:
            continue
        if kind == "hunt":
            found = match(frame, directory, "trial", (x-87, 509, x+53, 546), .87)
        else:
            found = match(frame, directory, "cup_"+kind.lower(), (x-60, 526, x+60, 637), .93)
        if found:
            points.append((x, 575))
    return sorted(points, reverse=True)


def gallery_choices(frame, directory, kind, inspected, *, allow_slots=False):
    """Rank artwork first. A live slot is only a preview, never an event identity."""
    targets = {x for x, _ in gallery_cards(frame, directory, kind)}
    active = sorted(x for x in timed_centers(frame) if 96 <= x <= 1184)
    # Give the rightmost trial cards priority, then try the other live slots.
    for x in sorted(active, key=lambda p: (p in targets, p), reverse=True):
        if x not in targets and not allow_slots:
            continue
        tile = frame[542:616, x-56:x+56]
        if any(cv2.absdiff(tile, old).mean() < 9 for old in inspected):
            continue
        yield x, x in targets, tile


def hunt_badges(frame, rows):
    """Visible reward strips only. Never turn an inferred finish time into a pack count."""
    badges = {}
    for row in rows:
        x, y, w, h = row["box"]
        center = x+w//2
        if not 514 < y+h/2 < 575 or row.get("confidence", 0) < .80 or not 108 < center < 1172:
            continue
        label = compact(row["text"])
        if not re.fullmatch(r"(?:打破比赛用时纪?录:\d+秒|漂移米数:\d+)", label):
            continue
        if "寻车赛事包" not in text_in(rows, (center-102, 253, center+102, 315)):
            continue
        b, g, r = cv2.split(frame[467:509, center-48:center+48])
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
    cards = []
    for y in (389, 632):
        b, g, r = cv2.split(frame[y:y+25])
        mask = ((g > 185) & (b < 115) & (r > 125) & (g.astype("int16") > r+15.))
        for x, _, width, _, pixels in cv2.connectedComponentsWithStats(mask.astype("uint8"))[2][1:]:
            if not (45 <= width <= 77 and pixels > 260 and x < 1110):
                continue
            x = int(x)
            name = text_in(rows, (x+300, y-64, x+460, y-15), .46)
            trial = "免费试驾" in text_in(rows, (x, y-203, x+235, y-147))
            cards.append(Card(x+130, y-75, name, trial))
    return sorted(cards, key=lambda c: (-c.x, c.y))


def single_target(frame, rows, allowed, vehicles):
    """Only named events may inspect a lone card without a two-row origin."""
    if frame.shape != (720, 1280, 3) or (frame[460:640, 75:1205].max(axis=2) < 130).mean() < .98:
        return False
    cards = fueled_cards(frame, rows)
    return (len(cards) == 1 and cards[0].y == 314 and 145 <= cards[0].x <= 940
            and identify(cards[0].title, vehicles) in allowed)


def clipped_card_identity(card, rows, vehicles):
    """At the right edge both blueprint lines can end mid-word."""
    if not vehicles or not 977 <= card.x <= 1080:
        return None
    parts = []
    for r in rows:
        x, y, w, h = r["box"]
        if card.x+170 <= x+w/2 and card.y+11 < y+h/2 < card.y+56:
            if x+w < 1272 or r.get("confidence", 0) < .83:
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
                        clipped_card_identity(card, rows, vehicles) == car or
                        (len(name) >= 7 and len(target) >= 9
                         and SequenceMatcher(None, name, target).ratio() >= .84)
                        or (target == key(MACH) and card.trial and "mustang" in name))):
            found.append(card)
    if found:
        return found[0] if hunt or len(found) == 1 else None


def verified_name(frame, rows, directory, car, vehicles):
    from .mp_detail_match import Nameplate
    plate = Nameplate.read(rows)
    if plate.conflict or not plate.rating:
        return None
    name = vehicle_key("".join(s for _, _, s in sorted(plate.names)))
    if name == key(car):
        return plate.rating
    if (car == MACH and name.startswith("ford") and
            any(token in name for token in ("mach", "mustangm", "e1400")) and
            match(frame, directory, "mach_plate", (65, 155, 178, 204), .976)):
        return plate.rating
    # The scrolling model name can clip on the right. Require a unique catalog
    # prefix AND the fixed blueprint caption in the upper left.
    small = key(text_in(rows, (59, 167, 167, 200), .68))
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

    def prove(self, rows, car, vehicles):
        from .mp_detail_match import Nameplate
        plate = Nameplate.read(rows)
        if not plate.rating or plate.conflict:
            return None
        top = [s for _, _, s in region(rows, (150, 103, 480, 132), .83)]
        bottom = sorted((x, s) for _, x, s in region(rows, (150, 132, 480, 163), .83))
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
    if not expected_cost or ticket_cost(frame, directory, True) != expected_cost:
        return None
    clean = []
    start = False
    for word in rows:
        x, y, w, h = word["box"]
        text = compact(word["text"])
        if 1030 < x+w/2 < 1195 and 609 < y+h/2 < 686:
            if re.fullmatch(r"开始[今令又A]?[12]?", text) and word["confidence"] >= .65:
                if re.search(r"\d", text) and not text.endswith(str(expected_cost)):
                    return None
                start = True
                word = dict(word, text="开始")
            elif re.search(r"\d", text):
                return None
        clean.append(word)
    if start:
        return read_mp_detail_status(frame, clean, require_verified_fuel=True)
