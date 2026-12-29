"""N Vision 74 chapter races. Only condition stages can enter the race path."""

import re
import json
import time
import cv2

from .daily_events import DailyEvents, Hub, read_balances, screen, require, guard_reason
from .daily_loot import Loot
from .n74_cards import (available_goals, badge, card_swipe_end, condition_count, counter_stars, detail_stars, earned_token_tab, recovery_goals,
                        requirement_stars, star_columns, token_reward)
from .screen_risk import review_delay
from .n74_options import (eligible_override, load_overrides, match_override, refill_budget,
                          ticket_wait_budget, wait_budget)
from .n74_report import progress_text
from .n74_tickets import wait_at_chapter
from .viewport import layout_of_frame, template_scales, try_to_height_720p


def condition_dialog(rows):
    from .screen_evidence import merged
    return re.search("确认|确定|取消|是否|价格|售价|兑换|账号|帐号|登录|授权|重试|退出|"
                     "CONFIRM|CANCEL|PRICE|ACCOUNT|LOGIN|SIGNIN|RETRY", merged(rows))


def conditions(rows, frame=None, directory=None, *, zero_cards=None, required_stars=None,
               read_timer=None, read_zero=None, skippable=False):
    """One counter reader for normal cards and cards with a paid skip button below."""
    layout = layout_of_frame(frame)
    canvas_w = layout.canvas_width
    dy = round(layout.y_to_canvas(467, "center") - 467)
    count_top, count_bottom, tick_top, tick_bottom, title_top, title_bottom = (
        (405, 456, 400, 458, 456, 522) if skippable else (467, 506, 456, 513, 507, 580)
    )
    out = {}
    for row in rows:
        x, y, w, h = row["box"]
        mid = x + w / 2
        counter_y = y + h / 2
        if not (198 < mid < canvas_w - 125 and count_top+dy < counter_y < count_bottom+dy):
            continue
        pair = condition_count(screen.compact(row["text"]), frame, directory, mid, (tick_top+dy,tick_bottom+dy))
        if pair is None:
            continue
        a, b = pair
        caption = (max(140, mid-145), title_top+dy, mid+145, title_bottom+dy)
        words = screen.region(rows, caption, .53)
        if skippable and any("跳过" in word for _, _, word in words):
            continue
        label = "".join(t for y, x, t in sorted(words, key=lambda v: v[1]))
        if label and not label.endswith(":"):
            if label.startswith("打破比赛时纪录"):
                # The same timer can otherwise appear twice after a short
                # swipe. Never supply a missing glyph from the goal history.
                if read_timer is None or skippable:
                    continue
                # A 0/1 counter is narrower than 0/2. Centre the two zooms
                # on the printed line when it is a single, aligned box.
                center = round(mid)
                if len(words) == 1:
                    for line in rows:
                        u, v, width, height = line["box"]
                        if (line.get("confidence", 0) >= .90 and screen.compact(line["text"]) == label
                                and title_top + dy <= v+height/2 < title_bottom + dy and abs(u+width/2-mid) <= 5):
                            center = int(u+width/2)
                            break
                label = read_timer(center, label)
            # Whole times below a minute use "59秒" beside a separate
            # "00:59.750" goal. A cropped clock without 秒 is ambiguous.
            seconds = re.fullmatch(r"打破比赛用时纪录:([1-5]\d)秒", label)
            if seconds:
                clear = screen.region(rows, caption, .90)
                if clear != words:
                    continue
                label = "打破比赛用时纪录:00:" + seconds[1]
            label = label.removesuffix("秒")
            # Either edge can be clipped. A partial title with an intact
            # clock must not create a second condition on the next page.
            if ("用时" in label or "纪录" in label) and not re.fullmatch(
                    r"打破比赛用时纪录:\d{1,2}:[0-5]\d(?:\.\d{3})?", label):
                continue
            out[label] = [a, b]
            if frame is not None and a == 0 and (zero_cards is not None or required_stars is not None):
                x = round(mid)
                color = badge(frame, x, counter_y=counter_y)
                stars = counter_stars(frame, x)
                if color is None and required_stars is not None:
                    # A missing colour is not proof that a star-locked card is available.
                    required_stars.setdefault(label, None)
                if color == "red" and required_stars is not None:
                    # The left divider can be off screen even when the whole
                    # counter is visible. Keep the gate until an overlap proves it.
                    required_stars[label] = stars or required_stars.get(label)
                if zero_cards is None:
                    continue
                score = row.get("confidence", 0)
                confirmed = score >= .80
                if (.7 <= score < .80 and read_zero and color == "red" and stars
                        and screen.compact(row["text"]) in (f"0/{b}", f":0/{b}")):
                    confirmed = read_zero(x, b)
                if (confirmed
                        and re.fullmatch(r"[^0-9]*0/[1-9]\d?", screen.compact(row["text"]))
                        and (color == "blue" or color == "red" and stars)):
                    zero_cards.append((x, label, b, stars, color == "red") if stars else (x, label, b))
    return out


def zero_strip(pages, goals):
    """An untouched stage has no sidebar number. Verify both ends, pitch and overlaps."""
    if not goals or len(pages) < 3 or not all(pages) or any(a for a, _ in goals.values()):
        return None
    if abs(pages[0][0][0] - 296) > 9 or abs(pages[-1][-1][0] - 1105) > 9:
        return None
    if (len(pages[-1]) != len(pages[-2]) or
            any(abs(x-y) > 5 or a != b for (x, *a), (y, *b) in zip(pages[-2], pages[-1]))):
        return None
    order = []
    for page in pages:
        # A star requirement adds a 54 px divider immediately before its card.
        if (len(page) < 2 or any(abs(x[0]-y[0]-(351 if len(x) == 5 else 297)) > 10
                                for x, y in zip(page[1:], page))
                or any(goals.get(k) != [0, b] for _, k, b, *_ in page)):
            return None
        names = [tuple(card[1:]) for card in page]
        if not order:
            order = names
            continue
        if names[0] not in order:
            return None
        overlap = order[order.index(names[0]):]
        if names[:len(overlap)] != overlap:
            return None
        order.extend(names[len(overlap):])
    if len(order) == len({card[0] for card in order}) == len(goals):
        return tuple(order)


def candidate_car(rows, vehicles, *, frame=None):
    # A partial marquee can nominate a unique candidate only. verify_car
    # independently requires the complete name or two overlapping slices.
    layout = layout_of_frame(frame)
    def plate(rect, confidence=.70):
        return screen.text_in(rows, layout.bounds_ltrb_to_canvas(rect, "left", v_anchor="top"), confidence)
    make, model = screen.title_rows(rows, layout)
    caption = (screen.text_in(rows, (make[0], make[1], model[2], model[3]))
               if layout.is_tall else plate((165, 99, 452, 163)))
    direct = screen.identify(caption, vehicles)
    if direct:
        return direct
    brand = screen.key(screen.text_in(rows, make, .83))
    part = screen.key(screen.text_in(rows, model, .83))
    if (
        brand == "wmotors"
        and part.startswith("fenyrsuperspor")
        and plate((59, 165, 167, 201), 0.90) == "FENYRSUPERSPORT"
    ):
        return screen.identify("W Motors Fenyr Supersport", vehicles)
    if not brand or len(part) < 10:
        return None
    choices = [
        v["title"]
        for v in vehicles
        if screen.key(v["title"]).startswith(brand) and part[1:-1] in screen.key(v["title"])[len(brand) :]
    ]
    return choices[0] if len(choices) == 1 else None


def valid(level):
    return type(level) is int and 2 <= level <= 20 and level % 5 != 1


def pending(goals):
    # Eight clean wins and no shockwave progress on the standard route:
    # do not buy more attempts just to reproduce that outcome.
    if goals.get("赢得比赛") == [8, 8] and all(
        a == b or (a == 0 and "氮气爆发" in label) or re.search("桶滚|氮气瓶", label)
        for label, (a, b) in goals.items()
    ):
        return False
    return any(a < b and not re.search("桶滚|氮气瓶|收集.*氮气", label) for label, (a, b) in goals.items())


def next_level(level):
    require(valid(level), "非法阶段")
    if level < 20:
        return level + 2 if level % 5 == 0 else level + 1


def stage_cards(rows, *, frame=None):
    layout = layout_of_frame(frame)
    x0 = int(round(layout.x_to_canvas(297, "left")))
    # The tag and its lock belong to the same centred Unity card.
    # The tallest card raises the top of the tag while the 1x tag ends lowest.
    y0 = _card_y(layout, 209, template_scales(layout.canvas_height)[-1])
    y1 = _card_y(layout, 266, 1.)
    result = {}
    for _, x, text in screen.region(rows, (x0, y0, layout.canvas_width, y1)):
        match = re.fullmatch(r"阶段(\d{1,2})", text)
        if match:
            stage = int(match[1])
            if stage in result and result[stage] != int(x):
                return {}  # sliding cards or two different OCR positions
            result[stage] = int(x)
    return result


def chapter_selected(frame, cards, chapter):
    """Veto inputs during a tab animation or while the cards are sliding."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    visible = {(k - 1) // 5 + 1 for k in cards}
    if len(visible) != 1 or not visible <= {1, 2, 3, 4}:
        return None
    # The selected tab can flash yellow or blue. Cards can only block
    # a click or swipe here, never substitute for the active tab.
    px, py = layout.point_to_canvas((90, 223 + 108 * (chapter - 1)), "left", v_anchor="center")
    active = bool(canvas[py, px].min() >= 210)
    if active == (chapter in visible):
        return active


def _card_y(layout, y, scale):
    return round(layout.y_to_canvas(360 + (y - 360) * scale, "center"))


def stage_gate_visible(layout, left):
    """A visible leading digit alone cannot distinguish 2 from a clipped 25."""
    end = min(layout.active_right, layout.canvas_width - layout.safe_inset_right)
    return (max(layout.active_left, layout.safe_inset_left) <= left and
            left + round(235 * template_scales(layout.canvas_height)[-1]) <= end)


def stage_card_padlocked(frame, left):
    """Check the complete white and cyan badge relative to the observed tag."""
    from .vision import control_pixels
    canvas, layout = try_to_height_720p(frame)
    if canvas is None or not stage_gate_visible(layout, left):
        return False
    for scale in template_scales(layout.canvas_height):
        x1, x2 = left + round(165 * scale), left + round(235 * scale)
        y1, y2 = _card_y(layout, 355, scale), _card_y(layout, 428, scale)
        roi = control_pixels(canvas, canvas[y1:y2, x1:x2])
        white = roi.min(axis=2) > 215
        cyan = (roi[:, :, 0] > 110) & (roi[:, :, 1] > 75) & (roi[:, :, 2] < 55)
        # Preserve the 720p evidence density at each candidate size.
        if int(white.sum()) >= 250 * scale**2 and int(cyan.sum()) >= 900 * scale**2:
            return True
    return False


def required_count(rows, left=None, *, frame=None, max_total=428):
    """Read one unambiguous gate count, on an overview or inside a locked stage."""
    layout = layout_of_frame(frame)
    if left is None:
        label = screen.text_in(rows, layout.bounds_ltrb_to_canvas((815, 415, 1245, 566), "right", v_anchor="center"), 0.85)
        m = re.fullmatch(r"你需要达成(\d{1,3})个条件来解锁该赛事[。.!]?", label)
    else:
        if not stage_gate_visible(layout, left):
            return None
        # Include each physical line once even when the three projected windows overlap.
        boxes = [(left + round(72 * s), _card_y(layout, 359, s),
                  left + round(169 * s), _card_y(layout, 425, s))
                 for s in template_scales(layout.canvas_height)]
        words = {word for box in boxes for word in screen.region(rows, box, .90) if word[2]}
        require(len(words) <= 1, "阶段门槛多处读数，无法确认")
        m = re.fullmatch(r"(\d{1,3})", words.pop()[2] if words else "")
    return int(m[1]) if m and 0 < int(m[1]) <= max_total else None


def special_targets(goals, percent, *, requirements=None, stars=None):
    # Missing/ambiguous cards must never turn a timed race into a stunt attempt.
    if percent is None or progress_percent(goals) != percent:
        return set()
    # The sidebar includes locked cards. Validate its complete denominator
    # first, then use only the requirements and vehicle seen on this visit.
    if requirements:
        goals = available_goals(goals, requirements, stars)
        verified = available_goals(goals, requirements, stars, verified_only=True)
    else:
        verified = goals
    targets = set()
    for label, (a, b) in goals.items():
        if a == b:
            continue
        if re.search("用时|时间|纪录|秒|赢得|名次", label):
            return set()
        # An unreadable timer can veto a detour. An unreadable bonus card
        # cannot request one when another ordinary goal permits a start.
        if label not in verified:
            continue
        if "漂移" in label:
            targets.add("drift")
        elif "氮气爆发" in label:
            targets.add("shockwave")
        elif "完美氮气" in label:
            targets.add("perfect")
        elif re.search("水平螺旋|360", label):
            targets.add("spin")
        elif not re.search("桶滚|氮气瓶|完成比赛", label):
            return set()
    return targets


def progress_percent(goals):
    # The stage sidebar rounds up: 25/30 is displayed as 84%.
    total = sum(b for a, b in goals.values())
    return (sum(a for a, b in goals.values()) * 100 + total - 1) // total if total else None


def completed_sidebar(frame):
    """The percentage becomes a lime check badge at 100%. Never authorizes a start."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return False
    x0, y0, x1, y1 = layout.bounds_ltrb_to_canvas((67, 625, 105, 660), "left", v_anchor="bottom")
    badge = cv2.inRange(canvas[y0:y1, x0:x1], (0, 213, 163), (75, 255, 255))
    x, y, w, h = cv2.boundingRect(badge)
    return (
        7 <= x <= 11
        and 10 <= y <= 14
        and 22 <= w <= 26
        and 21 <= h <= 25
        and 346 <= cv2.countNonZero(badge) <= 443
    )


def consistent_goals(level, goals, percent, prior=None):
    """Reject clipped/missed cards before selecting a car, including at 0%."""
    if not goals or any(not (0 <= a <= b and b > 0) for a, b in goals.values()):
        return False
    if level <= 10 and (len(goals) != 6 or sum(b for a, b in goals.values()) != 30):
        return False
    if percent is None:
        if any(a for a, b in goals.values()) or level > 10:
            return False
    elif percent != progress_percent(goals):
        return False
    if not prior:
        return True
    return goals.keys() == prior.keys() and all(
        b == prior[k][1] and prior[k][0] <= a <= prior[k][0] + 1 for k, (a, b) in goals.items()
    )


def fuel_seconds(rows, *, frame=None):
    """For a next-check hint only. A timestamp can never assert positive fuel."""
    layout = layout_of_frame(frame)
    text = screen.text_in(rows, layout.bounds_ltrb_to_canvas((452, 593, 690, 639), "center", v_anchor="bottom"), 0.85)
    match = re.fullmatch(r"(?:(\d{1,2})小时)?(?:(\d{1,2})分)?(?:(\d{1,2})秒)?后补充", text)
    if match:
        hours, minutes, seconds = (int(v or 0) for v in match.groups())
        value = hours * 3600 + minutes * 60 + seconds
        if 0 < value <= 12 * 3600 and minutes < 60 and seconds < 60:
            return value


def ramp_ends(rows):
    runs = []
    for row in rows:
        p = row.get("accepted")
        if type(p) is not int or not 5 <= p <= 92:
            continue
        for icon in row.get("icons") or ():
            field = icon.get if isinstance(icon, dict) else lambda k: getattr(icon, k, None)
            if field("selected") and field("kind") == "flat_ramp":
                if not runs or p - runs[-1][-1] > 2:
                    runs.append([])
                runs[-1].append(p)
                break
    return [run[-1] for run in runs if len(run) >= 5 and run[-1] > run[0]]


def panther_pair(plan, level, ready, goals, percent, *, requirements=None, stars=None):
    if level not in (7, 17) or not plan or not ready or ready.car != "Ares Panther" or ready.rating != 3183:
        return False
    track = (plan.get("city"), plan.get("track"), plan.get("event_id"))
    if level == 17:
        # Three stars leave four red timers. A missing star column must
        # keep the regular timed route, even with a matching percentage.
        return bool(
            track == ("雄鹰之城", "STADIUM LAP", 441) and type(stars) is int and stars == 3
            and len(goals) == 8 and sum(b for _, b in goals.values()) == 25
            and goals.get("赢得比赛") == [2, 2] and goals.get("完美氮气:2", [0, 0])[1] == 6
            and goals.get("打破比赛用时纪录:01:04.750") == [6, 6]
            and goals.get("打破比赛用时纪录:01:03.750") == [2, 2]
            and requirements == {"打破比赛用时纪录:" + t: n for t, n in (
                ("01:02.250", 4), ("01:01", 4), ("00:59.750", 5), ("00:59", 5))}
            and requirements.keys() <= goals.keys() and consistent_goals(level, goals, percent)
            and special_targets(goals, percent, requirements=requirements, stars=stars) == {"perfect"}
        )
    return bool(
        level == 7 and "完美氮气:3" in goals
        and special_targets(goals, percent) == {"perfect"}
        and track == ("花都疾驰", "ARC DE TRIOMPHE", 597)
    )


def timed_fork(plan, level, ready, goals, percent):
    """Align one existing turn with the observed fork, only on a timed N74 run."""
    from copy import deepcopy
    from .race_strategy_schema import validate_track_strategy_v2

    if level in (8, 15):
        if level == 15:
            # The Fenyr's three recorded p29 swipes preceded the same
            # three choices. Keep the opening wins on the stock route.
            if (len(goals) != 7 or sum(b for _, b in goals.values()) != 22
                    or goals.get("赢得比赛") != [2, 2] or "累计桶滚:2" not in goals
                    or sum(k.startswith("打破比赛用时纪录:") for k in goals) != 5):
                return plan, None
            car = ("W Motors Fenyr Supersport", 4479)
            # In the fastest run a p30 reservation displaced the full-bar
            # drift exit. All three runs still had the choices at p31.
            name, first, last = "n74_fenyr_left_31", 31, 31
        else:
            car = ("Rimac Concept S", 3928)
            name, first, last = "n74_icy_left_29", 29, 31
        track = ("冰火岛", "SLIPPERY WHEN ICY", 520)
        original, action, start, end = "mp_05_swipe_left_p29", "swipe_left", 29, 35
    elif level == 10:
        car, track = ("Bugatti Mistral", 4421), ("沙漠高速", "LONG RUN", 379)
        # The choices are already gone at the original 62% right swipe.
        original, action, start, end = "mp_16_swipe_right_p62", "swipe_right", 62, 68
        name, first, last = "n74_long_right_59", 59, 60
    elif level == 13:
        # Six identical runs displayed the two ramps at 30-32%. Preserve
        # the proven route until the other six cards have all been earned.
        if (len(goals) != 8 or sum(b for _, b in goals.values()) != 22
                or "跳跃:5" not in goals or "打破比赛用时纪录:01:24" not in goals
                or goals["跳跃:5"][1] != 6 or goals["跳跃:5"][0] >= 6
                or goals["打破比赛用时纪录:01:24"][1] != 2
                or any(a < b for k, (a, b) in goals.items()
                       if k not in ("跳跃:5", "打破比赛用时纪录:01:24"))):
            return plan, None
        car, track = ("Hyundai IONIQ 5 N", 2559), ("明珠港口", "漫步南京路", 41)
        original, action, start, end = "mp_08_swipe_left_p34", "swipe_left", 34, 40
        name, first, last = "n74_nanjing_left_30", 30, 31
    elif level == 19:
        # Both winning runs swiped before this fork appeared, then stayed
        # in the middle. Leave the simultaneous p26 yellow nitro in place.
        if (len(goals) != 8 or sum(b for _, b in goals.values()) != 25
                or goals.get("赢得比赛") != [2, 2] or "累计桶滚:3" not in goals
                or sum(k.startswith("打破比赛用时纪录:") for k in goals) != 6
                or goals.get("打破比赛用时纪录:01:26.250", [0, 0])[1] != 6):
            return plan, None
        car, track = ("Faraday Future FFZERO1", 3780), ("摩登城市", "LEAPS & BOUNDS", 335)
        original, action, start, end = "mp_06_swipe_right_p26", "swipe_right", 26, 32
        name, first, last = "n74_leaps_right_27", 27, 27
    else:
        return plan, None
    if (not plan or (ready.car, ready.rating) != car
            or (plan.get("city"), plan.get("track"), plan.get("event_id")) != track
            or percent is None or not consistent_goals(level, goals, percent)
            or (level != 13 and not any(k.startswith("打破比赛用时纪录:") and a < b for k, (a, b) in goals.items()))):
        return plan, None
    matches = [i for i, a in enumerate(plan["actions"]) if a.get("id") == original
               and a["action"] == action and a["progress_gte"] == start and a.get("not_after") == end
               and a.get("once", True)]
    if len(matches) != 1:
        return plan, None
    if level == 15:
        near = [a for a in plan["actions"] if 29 <= a["progress_gte"] <= 31]
        if (len(near) != 2 or near[0]["id"] != original or near[1].get("id") != "mp_06_drift_p29"
                or near[1]["action"] != "hold_drift" or near[1]["progress_gte"] != 29
                or near[1].get("until_progress_gte") != 31 or near[1].get("max_duration_ms") != 1500
                or near[1].get("exit_nitro") != "sw"):
            return plan, None
    if level == 19:
        near = [a for a in plan["actions"] if 26 <= a["progress_gte"] <= 27]
        if (len(near) != 2 or near[1].get("id") != original or near[0].get("id") != "mp_05_tap_nitro_p26"
                or near[0]["action"] != "nitro_yellow" or near[0]["progress_gte"] != 26
                or near[0].get("not_after") != 31):
            return plan, None
    variant = deepcopy(plan)
    variant["actions"][matches[0]].update(id=name, progress_gte=first, not_after=last)
    if level in (13, 15):
        variant["actions"].sort(key=lambda point: point["progress_gte"])
    validate_track_strategy_v2(variant)
    return variant, name


# A prior result is an ordering hint only. Each strategy below separately
# checks the live car, condition cards, course and authored action window.
_FINISH_ROUTES = {
    12: ("Mazda Furai", 3408, ["西部牧场", "旋风弯道", 38], None, "n74_furai_left_80"),
    13: ("Hyundai IONIQ 5 N", 2559, ["明珠港口", "漫步南京路", 41], None, "n74_nanjing_finish_97"),
    19: ("Faraday Future FFZERO1", 3780, ["摩登城市", "LEAPS & BOUNDS", 335],
         "n74_leaps_right_27", "n74_leaps_27_89"),
}


def finish_ready(level, previous, digest, *, trial_only=False):
    """Differentiate a new finish from a repeat using a completed result."""
    car, rating, course, baseline, variant = _FINISH_ROUTES[level]
    if (not digest or previous.get("library") != digest or previous.get("awaiting_scan")
            or previous.get("car") != car or previous.get("rating") != rating
            or previous.get("map") != course or "variant" not in previous
            or not isinstance(previous.get("gained"), list)):
        return False
    if previous["variant"] == baseline:
        return not previous["gained"]
    return not trial_only and previous["variant"] == variant and (level == 19 or bool(previous["gained"]))


def furai_finish(plan, ready, goals, percent, previous, digest):
    """The authored p79 move reached the middle of three lanes on all eight runs."""
    from copy import deepcopy
    from .race_strategy_schema import validate_track_strategy_v2

    timers = {"打破比赛用时纪录:01:33.250", "打破比赛用时纪录:01:32.750"}
    unfinished = {k for k, (a, b) in goals.items() if a < b}
    if (not plan or not finish_ready(12, previous, digest)
            or previous["car"] != ready.car or previous["rating"] != ready.rating
            or previous["map"] != [plan.get(k) for k in ("city", "track", "event_id")]
            or len(goals) != 7 or sum(b for _, b in goals.values()) != 21
            or goals.get("赢得比赛") != [2, 2] or goals.get("氮气加速时间:00:03.888") != [6, 6]
            or any(goals.get(k, [0, 0])[1] != 2 for k in timers)
            or not unfinished or not unfinished <= timers
            or not consistent_goals(12, goals, percent)):
        return plan
    near = [a for a in plan["actions"] if 76 <= a["progress_gte"] <= 84]
    if (len(near) != 2 or near[0].get("id") != "mp_20_drift_p76"
            or near[0]["action"] != "hold_drift" or near[0]["progress_gte"] != 76
            or near[0].get("until_progress_gte") != 79 or near[0].get("max_duration_ms") != 2000
            or near[0].get("exit_nitro") != "sw" or near[1].get("id") != "mp_21_swipe_left_p79"
            or near[1]["action"] != "swipe_left" or near[1]["progress_gte"] != 79
            or near[1].get("not_after") != 85 or not near[1].get("once", True)):
        return plan
    variant = deepcopy(plan)
    variant["actions"].append(dict(id="n74_furai_left_80", action="swipe_left", progress_gte=80, not_after=80))
    variant["actions"].sort(key=lambda a: a["progress_gte"])
    validate_track_strategy_v2(variant)
    return variant


def nanjing_finish(plan, ready, goals, percent, previous, digest):
    """Keep the last drift but save its charge for the p97 double tap."""
    from copy import deepcopy
    from .race_strategy_schema import validate_track_strategy_v2

    if (not plan or not finish_ready(13, previous, digest)
            or previous.get("car") != ready.car or previous.get("rating") != ready.rating
            or previous["map"] != [plan.get(k) for k in ("city", "track", "event_id")]
            or len(goals) != 8 or sum(b for _, b in goals.values()) != 22
            or goals.get("跳跃:5") != [6, 6] or goals.get("赢得比赛") != [2, 2]
            or goals.get("打破比赛用时纪录:01:24") != [1, 2]
            or percent != 96 or not consistent_goals(13, goals, percent)):
        return plan
    late = [a for a in plan["actions"] if a["progress_gte"] >= 92]
    policy = plan.get("nitro_policy", {})
    if (len(late) != 3 or late != plan["actions"][-3:] or late[0].get("id") != "mp_20_swipe_left_p92"
            or late[0]["action"] != "swipe_left" or late[0]["progress_gte"] != 92
            or late[1].get("id") != "mp_21_drift_p92" or late[1]["action"] != "hold_drift"
            or late[1]["progress_gte"] != 92 or late[1].get("until_progress_gte") != 94
            or late[1].get("max_duration_ms") != 1300 or late[1].get("exit_nitro") != "orange"
            or late[2].get("id") != "mp_22_double_nitro_p97" or late[2]["action"] != "nitro_orange"
            or late[2]["progress_gte"] != 97 or late[2].get("not_after") != 99
            or any(policy.get(k, [])[-1:] != [[92, 93]] for k in ("sw_suppress_ranges", "blue_suppress_ranges"))):
        return plan
    variant = deepcopy(plan)
    variant["actions"][-2]["exit_nitro"] = "none"
    # Without the exit, a fallback can deplete the charge at p94. Preserve
    # the p96 blue opportunity observed on the only finish under 84 seconds.
    variant["nitro_policy"]["sw_suppress_ranges"][-1] = [92, 96]
    variant["nitro_policy"]["blue_suppress_ranges"][-1] = [92, 95]
    validate_track_strategy_v2(variant)
    return variant


def leaps_finish(plan, previous, digest):
    """The first p89 highlight is already left. Wait for the second fork."""
    from copy import deepcopy
    from .race_strategy_schema import validate_track_strategy_v2

    if (not finish_ready(19, previous, digest)
            or previous["map"] != [plan.get(k) for k in ("city", "track", "event_id")]):
        return plan
    actions = plan["actions"]
    near = [i for i,a in enumerate(actions) if 87 <= a["progress_gte"] <= 89]
    if len(near) != 2 or near[1] != near[0] + 1:
        return plan
    drift, turn = (actions[i] for i in near)
    if (drift.get("id") != "mp_23_drift_p87" or drift["action"] != "hold_drift"
            or drift["progress_gte"] != 87 or drift.get("until_progress_gte") != 89
            or drift.get("max_duration_ms") != 1500 or drift.get("exit_nitro") != "orange"
            or drift.get("post_delay_ms") != 100 or drift.get("not_after") != 91
            or turn.get("id") != "mp_24_swipe_left_p89" or turn["action"] != "swipe_left"
            or turn["progress_gte"] != 89 or turn.get("not_after") != 95
            or turn.get("post_delay_ms") != 217 or not turn.get("once", True)):
        return plan
    variant = deepcopy(plan)
    drift, turn = (variant["actions"][i] for i in near)
    # In all three recordings the brake timed out 252–253 ms before p89.
    # Waiting for the new fork would expire the orange exit. Keep the
    # original 253 + 217 ms dwell on the brake release, independent of it.
    drift["post_delay_ms"] = 470
    turn.pop("post_delay_ms")
    turn.update(id="n74_leaps_left_89", not_after=89)
    validate_track_strategy_v2(variant)
    return variant


def local_plan(plan, targets, ramps, *, paired=False):
    from copy import deepcopy
    from .race_strategy_schema import validate_track_strategy_v2

    if not plan or not targets:
        return plan
    variant = deepcopy(plan)
    actions = variant["actions"]
    if "shockwave" in targets:
        # Preserve TD swipes. Reserve the bar for the existing full-bar
        # double tap instead of spending it on a partial drift exit.
        variant.setdefault("nitro_policy", {}).update(
            auto_sw=True,
            auto_perfect_blue=False,
            sw_suppress_ranges=[],
            fallback_nitro_interval_ms=30000,
            min_nitro_for_fallback=1.0,
        )
        actions[:] = [a for a in actions if a["action"] in ("swipe_left", "swipe_right")]
        for p in (3, 17, 31, 44, 58, 71, 85):
            while any(a["progress_gte"] == p for a in actions):
                p += 1
            actions.append(
                dict(
                    id=f"n74_charge_{p}",
                    action="hold_drift",
                    progress_gte=p,
                    not_after=p + 2,
                    until_progress_gte=p + 7,
                    max_duration_ms=5100,
                    exit_nitro="none",
                )
            )
        actions.sort(key=lambda a: a["progress_gte"])
    if "perfect" in targets and "shockwave" not in targets:
        # For Panther the cyan segment appears well before the fill reaches
        # it. The previous five visual second taps fired at 284..333 ms.
        # Keep the two taps on the existing non-blocking controller queue.
        variant.setdefault("nitro_policy", {}).update(
            auto_sw=False,
            auto_perfect_blue=not paired,
            blue_suppress_ranges=[],
            fallback_nitro_interval_ms=30000,
            min_nitro_for_fallback=1.0,
        )
        actions[:] = [a for a in actions if a["action"].startswith("swipe_")]
        starts = (4, 17, 26, 50, 58, 69, 82, 91) if paired else (4, 17, 30, 43, 56, 69, 82)
        if paired and plan.get("event_id") == 441:
            # Six windows between the Stadium Lap turns, clear of p72's
            # long post-swipe delay. No steering changes in the local copy.
            starts = (10, 23, 33, 56, 64, 90)
        for p in starts:
            if any(
                abs(a["progress_gte"] - p) <= 1 or abs(a["progress_gte"] - (p + 5)) <= 1 for a in actions
            ):
                continue
            actions.extend(
                [
                    dict(
                        id=f"n74_drift_{p}",
                        action="hold_drift",
                        progress_gte=p,
                        not_after=p + 1,
                        until_progress_gte=p + 4,
                        max_duration_ms=3100,
                        exit_nitro="none",
                    ),
                    dict(
                        id=f"n74_blue_{p}",
                        action="nitro_pair" if paired else "nitro_blue",
                        progress_gte=p + 5,
                        not_after=p + 7,
                        **({"pair_delay_ms": 785} if paired else {"blue_fallback_ms": 750}),
                    ),
                ]
            )
        actions.sort(key=lambda a: a["progress_gte"])
    elif "drift" in targets and "shockwave" not in targets:
        # Either the time or the distance threshold may release a drift.
        # Extend both, never hold through the next planned input.
        for i, act in enumerate(actions):
            if act["action"] != "hold_drift":
                continue
            p = act["progress_gte"]
            end = act.get("until_progress_gte", p + 1)
            next_input = next((a["progress_gte"] for a in actions[i + 1 :] if a["progress_gte"] > p), 99)
            act["until_progress_gte"] = min(100, max(end, min(next_input - 1, p + 6)))
            duration = act.get("max_duration_ms", 1400)
            act["max_duration_ms"] = max(duration, min(5500, duration + 1900))
        # Some time-trial plans contain no brake inputs at all.
        for p in (4, 18, 32, 46, 60, 74, 88):
            if any(
                p - 2 <= a["progress_gte"] <= p + 6
                or a.get("until_progress_gte", 0) >= p - 1
                and a["progress_gte"] < p
                for a in actions
            ):
                continue
            actions.append(
                dict(
                    id=f"n74_extra_drift_{p}",
                    action="hold_drift",
                    progress_gte=p,
                    not_after=p + 2,
                    until_progress_gte=p + 5,
                    max_duration_ms=3900,
                    exit_nitro="none",
                )
            )
        actions.sort(key=lambda a: a["progress_gte"])
    if "spin" in targets:
        for p in ramps:
            if any(
                abs(a["progress_gte"] - p) <= 1
                or a["action"] == "hold_drift"
                and a["progress_gte"] <= p <= a.get("until_progress_gte", 100)
                for a in actions
            ):
                continue
            actions.append(
                dict(id=f"n74_spin_{p}", action="double_tap_360", progress_gte=p, not_after=p + 1)
            )
        actions.sort(key=lambda a: a["progress_gte"])
    if variant == plan:
        return plan
    validate_track_strategy_v2(variant)
    return variant


def backfill_score(goals):
    remaining = [
        b - a for label, (a, b) in goals.items() if a < b and not re.search("桶滚|氮气瓶|收集.*氮气", label)
    ]
    return len(remaining), sum(min(n, 2) for n in remaining)


def backfill_target(done, history, skipped, current=None):
    if done >= 90:
        return 7
    choices = {
        i: backfill_score(recovery_goals(history.get(str(i), {})))
        for i in (2, 3, 4, 5)
        if i not in skipped
    }
    eligible = [i for i, v in choices.items() if v[0]]
    return max(eligible, key=lambda i: (choices[i], i == current, -i), default=None)


def recovery_target(limit, history, skipped, current=None, routes=None, *, digest=None):
    """Pick one eligible stage below a gate. History is only a search order."""
    candidates = []
    routes = routes or {}
    for level in range(2, limit):
        if not valid(level) or level in skipped:
            continue
        item = history.get(str(level), {})
        goals = recovery_goals(item)
        if not goals:
            if item.get("goals"):
                continue
            score = (1, 0)
        else:
            score = backfill_score(goals)
            if not score[0]:
                if not eligible_override(routes.get(level), goals):
                    continue
                score = (1, 1)
        # Four open cards can mean only one achievable time. Prefer stages
        # with several open goals that have actually advanced. A new stage
        # keeps its full score; never exclude an unproven goal on this basis.
        last = item.get("last_race", {})
        recent = last.get("gained", [])
        available = {k: v for k, v in goals.items() if v[0] < v[1]}
        proven = backfill_score({k: v for k, v in available.items() if v[0]})[0]
        useful = backfill_score({k: v for k, v in available.items() if k in recent})[0]
        priority = max(1, proven) if last and not last.get("awaiting_scan") else score[0]
        # At the end of the event, several untouched timers after a
        # confirmed miss should not outrank a goal that has already paid.
        if (limit == 21 and not last.get("awaiting_scan") and last.get("gained") == []
                and level not in routes):
            # A different, untried finish can compete with one stalled
            # timer, never outrank a recent gain or two proven goals.
            trial = (level in (12, 19) and score[0] > 1 and item.get("car_stars") == 5
                     and item.get("car") == last.get("car")
                     and finish_ready(level, last, digest, trial_only=True))
            if not trial and (not proven or (proven == 1 and item.get("reason") == "连续无进展")):
                priority = 0
        # Revisit an upgrade-blocked car last after the final chapter.
        # A previous visit cannot prove that it is still blocked.
        deferred = limit == 21 and item.get("reason") == "前置条件不足"
        candidates.append((not deferred, priority, useful, score[0], score[1], level == current, -level, level))
    return max(candidates)[-1] if candidates else None


def saved_gate(previous):
    gate = previous.get("gate")
    if (
        isinstance(gate, list)
        and len(gate) == 2
        and valid(gate[0])
        and type(gate[1]) is int
        and 0 < gate[1] <= 428
        and previous.get("total") == 428
    ):
        return gate[0]


def saved_final_sweep(previous):
    """The end-of-chapter marker is a search order, never a stage to enter."""
    if (previous.get("gate") != [21, None] or type(previous["gate"][0]) is not int
            or previous.get("total") != 428
            or type(previous.get("done")) is not int or not 0 < previous["done"] <= 428):
        return False
    history = previous.get("history")
    if not isinstance(history, dict):
        return False
    total = 0
    for level in range(2, 21):
        if not valid(level):
            continue
        item = history.get(str(level))
        goals = item.get("goals") if isinstance(item, dict) else None
        if not isinstance(goals, dict) or not goals:
            return False
        for pair in goals.values():
            if (not isinstance(pair, list) or len(pair) != 2 or any(type(n) is not int for n in pair)
                    or not 0 <= pair[0] <= pair[1] or not pair[1]):
                return False
            total += pair[1]
    return total == 428


def prior_miss(previous, level, goals, digest):
    """Carry one settled miss across a ticket pause, never an input permission."""
    if (not valid(level) or not digest or previous.get("status") != "tickets"
            or previous.get("stage") != level or previous.get("resume") != level
            or previous.get("goals") != goals):
        return False
    item = previous.get("history", {}).get(str(level), {})
    last = item.get("last_race", {})
    return (item.get("goals") == goals and not last.get("awaiting_scan")
            and last.get("library") == digest and last.get("gained") == [])


def defer_last_timer(level, goals, percent, history, *, missed=False):
    """Scout the next unvisited stage before repeating a lone, stalled timer."""
    if not valid(level) or not consistent_goals(level, goals, percent):
        return False
    target = next_level(level)
    if not target or history.get(str(target), {}).get("goals"):
        return False
    timers = [(name, a, b) for name, (a, b) in goals.items() if name.startswith("打破比赛用时纪录:")]
    if not any(a == b and b > 1 for _, a, b in timers):
        return False
    # No other card can progress here on the same run. Keep the stage in
    # the recovery pool in case the next chapter actually requires it.
    return (sum(a < b for a, b in goals.values()) == 1
            and any(a < b and (a == 0 or missed) for _, a, b in timers))


def waiting_levels(history, now):
    # Ignore implausible timestamps and never infer fuel from an expired hint.
    waiting = set()
    for level in range(2, 21):
        item = history.get(str(level), {})
        due = item.get("fuel_due")
        if (
            valid(level)
            and item.get("reason") in ("缺油", "已用完本次油量")
            and type(due) is int
            and 0 < due - now <= 43200
        ):
            waiting.add(level)
    return waiting


def clipped_trade_exit(frame, rows, stamps):
    """Only evidence to wait, never to tap. Compare with the preceding verified card."""
    from .currency_guard import is_forbidden_purchase_visual
    from .screen_risk import risk_words, store_grid

    if not stamps or is_forbidden_purchase_visual(frame) or store_grid(rows):
        return False
    suspects = [r for r in rows if "£" in r["text"]]
    if len(suspects) != 1:
        return False
    token = suspects[0]
    digits = screen.compact(token["text"])
    rest = [r for r in rows if r is not token]
    if (not re.fullmatch("£[1-9][0-9]{0,2}", digits) or not 0 < token["confidence"] < 0.55
            or risk_words(rest) or re.search(
                "确认|确定|取消|是否|售价|兑换|继续|重试|领取|账号|CONFIRM|CANCEL|PRICE",
                "".join(r["text"] for r in rows).upper()
            )):
        return False
    x, y, w, h = token["box"]
    for icon, amount, stamp in stamps:
        if (abs(x + 11 - icon) <= 4 and abs(y + h / 2 - 560) <= 5 and 12 <= w <= 90 and 10 <= h <= 35
                and amount.startswith(digits[1:]) and len(amount) > len(digits) - 1
                and screen.text_in(rest, (icon - 46, 526, icon + 46, 548), 0.90) == "交易价"
                and cv2.norm(frame[550:570, icon-10:icon+10], stamp, cv2.NORM_INF) == 0):
            return True
    return False


class Season(DailyEvents):
    reject_stale_hud = True
    # The reward animation briefly flashes the stage before opening a pack.
    receipt_frames = 85
    detail_reads = 50
    start_reads = 25

    def safe(self, cup=False):
        reason = guard_reason(self.frame, self.rows)
        ambiguous = [
            r
            for r in self.rows
            if screen.compact(r["text"]) == "¥"
            and r["confidence"] < 0.7
            and screen.region([r], self._bounds((1012, 161, 1051, 205), "right", "top"), 0)
        ]
        if (
            reason == "¥"
            and len(ambiguous) == 1
            and "性能分" in self.text
            and "TOUCHDRIVE" in self.text.upper()
        ):
            tickets = self.current_tickets(detail=True)
            balance = read_balances(self.frame, self.rows)
            require(tickets is not None and balance, "票券旁疑似价格，未操作")
            self.save()
            self.record("ticket_symbol_recheck")
            for _ in range(2):
                self.read(0.55)
                require(
                    not guard_reason(self.frame, self.rows)
                    and "性能分" in self.text
                    and "TOUCHDRIVE" in self.text.upper()
                    and self.current_tickets(detail=True) == tickets
                    and read_balances(self.frame, self.rows) == balance,
                    "票券旁疑似货币标记未排除",
                )
        return super().safe(cup)

    def read(self, delay=0, *, visual_only=False):
        import cv2

        text = super().read(delay, visual_only=visual_only)
        # A flashing badge can hide part or all of the club tab from the
        # full pass. A missing tab still needs an exact independent reading.
        if (not visual_only and "单人奖励" in text and "俱乐部奖励" not in text
                and self.title74() and ("乐部奖励" in text or (
                    "继续" in text and screen.text_in(self.rows, self._bounds((1042, 157, 1170, 211), "right", "top"), .9) == "单人奖励"))):
            from .screen_risk import risk_words
            extra = self.reader.read(self.ctx, self.frame, self._roi((765, 158, 151, 56), "right", "top"))
            if cues := risk_words(extra):
                raise RuntimeError(cues[0])
            if screen.text_in(extra, self._bounds((787, 164, 909, 204), "right", "top"), 0.9) == "俱乐部奖励":
                self.rows = self.rows + extra
                self.text = text = text + "".join(r["text"].replace(" ", "") for r in extra)
        if not visual_only and "补充票券" in text and ("票券已满" in text or "所有票券" in text):
            # Dim overlay often turns the plus into a dash. Retain every
            # original word, including conflicting amounts and risk flags.
            bright = cv2.convertScaleAbs(self.frame, alpha=3.75)
            extra = self.reader.read(self.ctx, bright, self._roi((632, 0, 375, 63), "right", "top"))
            self.rows = self.rows + extra
            self.record("notice_balance", balance=read_balances(bright, self.rows))
        if not visual_only and "TOUCHDRIVE" in text.upper() and "性能分" in text:
            if self.current_tickets(detail=True) is None:
                self.rows = self.rows + self.reader.read(self.ctx, self.frame, self._roi((1079, 151, 127, 60), "right", "top"))
        return text

    def title74(self):
        title = screen.text_in(self.rows, self._bounds((147, 75, 406, 155), "left", "top")).replace("0", "O")
        return title == "HYUNDAINVISION74"

    def stage(self):
        layout = self.layout()
        sx0, sy0 = layout.point_to_canvas((45, 220), "left", "center")
        sx1, sy1 = layout.point_to_canvas((135, 380), "left", "center")
        t = self._stage_label(sx0, sy0, sx1, sy1)
        if not t:
            # Expanded reward panels put the sidebar halfway from the safe left
            # anchor to the centred one. Never replace a conflicting reading.
            extra = layout.extra_width - layout.safe_inset_left - layout.safe_inset_right
            dx = round(max(0, extra) / 4)
            if dx:
                t = self._stage_label(sx0 + dx, sy0, sx1 + dx, sy1)
        self.record("stage_read", label=t)
        m = re.fullmatch(r"阶段(\d+)", t)
        return int(m[1]) if m else None

    def _stage_label(self, sx0, sy0, sx1, sy1):
        import cv2

        canvas = self.frame.copy()
        canvas[250:430, 250:570] = cv2.resize(
            cv2.rotate(self.frame[sy0:sy1, sx0:sx1], cv2.ROTATE_90_CLOCKWISE), (320, 180)
        )
        rows = self.reader.read(self.ctx, canvas, (250, 250, 320, 180))
        return screen.text_in(rows, (0, 0, canvas.shape[1], canvas.shape[0]), 0.6)

    def condition_page(self):
        return (self.title74() and "单人奖励" in self.text and "俱乐部奖励" in self.text
                and "继续" in self.text and "红币" not in self.text and "额外图纸" not in self.text)

    def return_label(self):
        """Recover one clipped label for post-race counting only, never for a tap."""
        from .screen_evidence import Evidence
        from .screen_risk import reminder_conflict, risk_words, store_grid
        if (not getattr(self, "race_time", None) or not self.title74()
                or screen.text_in(self.rows, self._bounds((1042, 157, 1170, 211), "right", "top"), .9) != "单人奖励"
                or re.search("红币|额外图纸|你获得了这些奖励|比赛结果|不再|广告", self.text)
                or condition_dialog(self.rows) or risk_words(self.rows) or store_grid(self.rows)
                or reminder_conflict(Evidence.for_frame(self.rows, self.frame)) or guard_reason(self.frame, self.rows)):
            return False
        tab = self._bounds((775, 164, 904, 206), "right", "top")
        button = self._bounds((1050, 629, 1176, 689), "right", "bottom")
        club, go = (screen.text_in(self.rows, rect, .9) for rect in (tab, button))
        if go == "继续" and club in ("俱乐部奖", "乐部奖励", "部奖励", "俱乐部"):
            rect, target = tab, "俱乐部奖励"
        elif club == "俱乐部奖励" and go in ("继", "续"):
            rect, target = button, "继续"
        else:
            return False
        # Reject washed-out glints and overlays even if the enlarged crop
        # could read through them. Keep full-frame words and guards intact.
        gx0, gy0, gx1, gy1 = self._bounds((981, 627, 1241, 700), "right", "bottom")
        dx0, dy0, dx1, dy1 = self._bounds((775, 165, 904, 205), "right", "top")
        green = cv2.inRange(self.frame[gy0:gy1, gx0:gx1], (0, 172, 125), (97, 255, 255))
        dark = cv2.inRange(self.frame[dy0:dy1, dx0:dx1], (22, 10, 0), (125, 90, 58))
        if (green.mean() < 255 * .45 or dark.mean() < 255 * .12
                or not read_balances(self.frame, self.rows)
                or self.current_tickets() is None):
            return False
        x, y, r, b = rect
        for scale in (2, 3):
            self.check()
            zoom = cv2.resize(self.frame[y:b, x:r], None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
            extra = self.reader.read(self.ctx, zoom, (0, 0, zoom.shape[1], zoom.shape[0]))
            evidence = Evidence.read(extra)
            require(not risk_words(extra) and not condition_dialog(extra)
                    and not reminder_conflict(evidence), "unsafe settlement")
            center = (45*scale, 12*scale, 85*scale, (30 if rect == tab else 46)*scale)
            if (len(extra) != 1 or len(evidence.words) != 1 or evidence.words[0].score < .93
                    or not evidence.words[0].inside(center) or evidence.words[0].text != target):
                return False
        self.record("return_label_recheck", frame=self.n, tab=rect == tab)
        return True

    def hub(self):
        ok = self.condition_page()
        if getattr(self, "settling", False):
            if not ok:
                ok = self.return_label()
            self.count = self.count + 1 if ok else 0
            return self.count >= 7
        return ok

    def tap(self, x, y, why):
        self.exit_stamps = None
        if why == "prize" and getattr(self, "settling", False):
            proof = self.trade_prize()
            if proof and proof[1] == (x, y):
                dy_c = int(round(self.layout().y_to_canvas(550, "center") - 550))
                self.exit_stamps = [
                    (icon, amount, self.frame[550+dy_c:570+dy_c, icon-10:icon+10].copy())
                    for icon, amount in proof[0]
                ]
        super().tap(x, y, why)
        if self.exit_stamps:
            # The red-token conversion notice covers the Continue button
            # for up to 6.43s in the recorded returns. Wait without input,
            # then resume the full receipt checks from a fresh capture.
            self.record("trade_notice_wait")
            self.passive_wait(7)

    def passive_wait(self, seconds):
        from .mp_control import wait_or_stop

        for _ in range(seconds * 4):
            self.check()
            wait_or_stop(self.ctx, .25)
        self.check()

    def recheck_receipt(self):
        if getattr(self, "settling", False) and getattr(self, "race_time", None):
            self.wait_return_animation()
        stamps = getattr(self, "exit_stamps", None)
        self.exit_stamps = None
        if stamps and clipped_trade_exit(self.frame, self.rows, stamps):
            self.save()
            self.record("moving_prize_recheck")
            # No second prize action. Only a clean return to this same stage
            # can resume the normal receipt checks, including tickets and funds.
            for _ in range(6):
                self.read(0.45)
                if self.title74() and "单人奖励" in self.text and "俱乐部奖励" in self.text:
                    self.settling = False
                    try:
                        self.stable()
                        require(self.stage() == self.level, "阶段与目标不符")
                    finally:
                        self.settling = True
                        self.count = 0
                    break
                require(not guard_reason(self.frame, self.rows), "unsafe settlement")
            else:
                raise RuntimeError("settlement not confirmed")
        # The moving card emblem can resemble a currency symbol. Do not tap
        # the animation. Require clean, stable final frames or keep the veto.
        if (
            "你获得了这些奖励" in self.text
            and "点击任意位置跳过" in self.text
            and re.search(r"[￥¥$€£]", self.text)
            and self.match("prize", self._bounds((470, 0, 820, 135), "center", "top"), 0.93)
        ):
            self.save()
            self.record("moving_prize_recheck")
            self.review_trade_prize()
        super().recheck_receipt()

    def read_settlement(self):
        # Once a persistent star column is verified, keep sampling its
        # highlight. Do not substitute cached images for the normal 7
        # hub reads or the extra reads required after a prize.
        star = getattr(self, "return_star", None)
        if not star:
            return super().read_settlement()
        require(self.return_samples < 14, "¥")
        self.return_samples += 1
        require(self.wait_for_card_shine(star[0]), "¥")
        self.read(0)

    def wait_return_animation(self):
        # The condition strip can flash between the ad decline and the
        # prize cards. Such a frame may neither confirm the hub nor get a tap.
        from .screen_evidence import compact
        held = [self.return_star] if getattr(self, "return_star", None) else []
        for _ in range(7):
            complete = self.condition_page()
            # A tab or Continue may vanish in the shimmer. A partial page
            # only permits waiting and cannot count as a hub confirmation.
            if not complete and not (self.title74() and "单人奖励" in self.text
                                     and "红币" not in self.text and "额外图纸" not in self.text
                                     and ("俱乐部奖励" in self.text or "继续" in self.text)):
                self.return_star = None
                return
            if not any(compact(r["text"]) == "¥" for r in self.rows):
                require(not condition_dialog(self.rows), "unsafe settlement")
                if held:
                    balance = read_balances(self.frame, self.rows)
                    require(not guard_reason(self.frame, self.rows)
                            and self.stage() == self.level
                            and all(requirement_stars(self.frame, x) == n and balance == b
                                    for x, n, b in held),
                            "unsafe settlement")
                return
            require(guard_reason(self.frame, self.rows) == "¥", "unsafe settlement")
            previous = bool(held)
            require(self.review_stars(self.rows, held, self.level), "¥")
            self.count = 0
            star = next((item for item in held if item[1] == 5), None)
            if previous and star:
                self.return_star = star
                self.read_settlement()
            else:
                self.read(.55)
        raise RuntimeError("unsafe settlement")

    def review_stars(self, rows, reviews, expected):
        columns = star_columns(self.frame, rows, verify_column=self.reread_star_column)
        balance = read_balances(self.frame, self.rows)
        if (not columns or not balance or not valid(expected) or expected <= 10 or condition_dialog(rows)
                or guard_reason(self.frame, [r for r in rows if screen.compact(r["text"]) != "¥"])
                or self.stage() != expected):
            return False
        require(all(balance == b for _, _, b in reviews), "余额变化")
        self.save()
        reviews.extend((*column, balance) for column in columns)
        self.record("star_recheck", frame=self.n, count=len(columns))
        return True

    def review_trade_prize(self):
        # The D+ pack cycles several cards before Continue appears. A price
        # glyph in motion never authorizes input. Require two stable final
        # screens, each independently passing the original guards.
        previous = None
        for _ in range(16):
            self.read(0.45)
            if "你获得了这些奖励" not in self.text or "继续" not in self.text:
                previous = None
                continue
            if "£" in self.text:
                return super().review_trade_prize()
            if "蓝币" in self.text:
                import cv2

                fh, fw = self.frame.shape[:2]
                layout = self.layout()
                dx_c = int(round(layout.x_to_canvas(660, "center") - 660))
                dy_c = int(round(layout.y_to_canvas(222, "center") - 222))
                thumb = cv2.resize(self.frame, (round(fw * 2 / 3), round(fh * 2 / 3)))
                rows = list(self.rows)
                for ref_x in (256, 660, 1064):
                    x = ref_x + dx_c
                    captions = [
                        r
                        for r in rows
                        if r["text"] == "蓝币" and screen.region([r], (x + 32, 222 + dy_c, x + 116, 262 + dy_c), 0.9)
                    ]
                    if (
                        len(captions) == 1
                        and screen.text_in(rows, (x - 65, 440 + dy_c, x + 65, 507 + dy_c), 0.9) == "18"
                        and screen.match(
                            thumb,
                            self.directory,
                            "token",
                            (x * 2 // 3 - 76, (254 + dy_c) * 2 // 3, x * 2 // 3 + 76, (458 + dy_c) * 2 // 3),
                            0.95,
                        )
                    ):
                        rows.remove(captions[0])
                require(not guard_reason(self.frame, rows), "未核实蓝币奖励卡")
            else:
                self.safe()
            pos = self.match("prize_next", self._bounds((1020, 610, 1270, 714), "right", "bottom"), 0.93)
            require(
                pos
                and self.match("prize", self._bounds((470, 0, 820, 135), "center", "top"), 0.93)
                and self.button("继续", self._bounds((1030, 615, 1260, 710), "right", "bottom")),
                "未确认奖励页",
            )
            key = (pos, screen.text_in(self.rows, self._bounds((498, 40, 806, 583), "center", "center")))
            if key == previous:
                return pos
            previous = key
        raise RuntimeError("奖励页未稳定")

    def settle(self, before):
        self.settling = True
        self.count = 0
        self.return_star = None
        self.return_samples = 0
        try:
            return super().settle(before)
        finally:
            self.settling = False
            self.return_star = None

    def reread_star_column(self, x, *, terminal=False):
        """Verify that the two suspect boxes cover a single vertical row of five icons."""
        from .screen_risk import risk_words
        if not getattr(self, "reader", None):
            return False
        dy_c = int(round(self.layout().y_to_canvas(258, "center") - 258))
        crop = self.frame[258+dy_c:388+dy_c, x-21:x+22]
        symbol = None
        for scale in ((3, 4, 5, 6) if terminal else (3, 4)):
            zoom = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
            rows = self.reader.read(self.ctx, zoom, (0, 0, zoom.shape[1], zoom.shape[0]))
            if len(rows) != 1 or risk_words(rows) or (terminal and rows[0].get("confidence", 0) < .55):
                return False
            text = screen.compact(rows[0]["text"])
            left, top, w, h = rows[0]["box"]
            if (len(text) != 5 or len(set(text)) != 1 or text[0] not in "👍⭐🌟★"
                    or not 100*scale <= h <= 122*scale or not 18*scale <= w <= 31*scale
                    or abs(left+w/2-21*scale) > 4*scale or abs(top+h/2-65*scale) > 5*scale
                    or (symbol and text != symbol)):
                return False
            symbol = text
        return True

    def check_page(self, reviews=None, expected=None):
        from .screen_risk import risk_words, store_grid

        require(self.hub(), "N74 conditions")
        require(not condition_dialog(self.rows), "N74 conditions")
        # Drop only a small printed token caption paired with its reward image.
        layout = self.layout()
        canvas_w = layout.canvas_width
        dy_c = int(round(layout.y_to_canvas(266, "center") - 266))
        rows = []
        earned = None
        for row in self.rows:
            x, y, w, h = row["box"]
            center = int(x + w / 2)
            caption = screen.compact(row["text"])
            if (
                caption in ("18蓝币", "38蓝币")
                and row["confidence"] >= 0.9
                and 266 + dy_c < y + h / 2 < 296 + dy_c
                and w <= 90
                and h <= 30
                and 180 < center < canvas_w - 80
                and screen.text_in(self.rows, (center - 48, 417 + dy_c, center + 48, 455 + dy_c), 0.85) == caption[:-2]
                and (token := screen.match(
                    self.frame, self.directory, "earned_token", (center - 70, 313 + dy_c, center + 70, 428 + dy_c), 0.94
                ))
                and (tick := screen.match(
                    self.frame, self.directory, "earned_tick", (center - 55, 456 + dy_c, center + 12, 513 + dy_c), 0.94
                ))
                and (self.frame[300+dy_c:476+dy_c, center - 89 : center - 69, 1] > 190).mean() > 0.9
            ):
                earned = (center, token, tick)
                continue
            if caption == "蓝币" and token_reward(self.frame, self.directory, row=row):
                continue
            rows.append(row)
        if len(rows) != len(self.rows):
            require(len(rows) + 1 == len(self.rows) and not store_grid(self.rows),
                    "蓝币")
            if earned and risk_words(self.rows) == ("蓝币","蓝币"):
                tabs = [r for r in rows if screen.compact(r["text"]) == "蓝币"]
                require(len(tabs) == 1, "蓝币")
                tab = earned_token_tab(self.frame, self.rows, tabs[0], *earned)
                require(tab is not False, "蓝币")
                rows = [r for r in rows if r is not tabs[0]]
                if tab is None:
                    require(not guard_reason(self.frame, rows), "蓝币")
                    self.record("reward_recheck", frame=self.n)
                    return None
        reason = guard_reason(self.frame, rows)
        if reason == "¥" and reviews is not None and self.review_stars(rows, reviews, expected):
            return None
        if reason == "蓝币":
            # Only an isolated, unresolved reward caption may wait for a
            # better frame. It must not hide a second cue or a transaction.
            captions = [r for r in rows if screen.compact(r["text"]) in ("蓝币", "18蓝币", "38蓝币")
                        and 140 < r["box"][0] + r["box"][2] / 2 < canvas_w - 40
                        and 265 + dy_c < r["box"][1] + r["box"][3] / 2 < 296 + dy_c
                        and r["box"][2] <= 90 and r["box"][3] <= 30]
            require(len(captions) == 1 and risk_words(rows) == ("蓝币",) and not store_grid(rows)
                    and not guard_reason(self.frame, [r for r in rows if r is not captions[0]]),
                    str(reason))
            self.record("reward_recheck", frame=self.n)
            return None
        require(not reason, str(reason))
        return read_balances(self.frame, self.rows) or ((None, None) if hasattr(self, "season_kind") else None)

    def wait_for_card_shine(self, x, *, count=5):
        """Time a new OCR capture only. These visual samples never count as clean reads."""
        from .mp_control import wait_or_stop

        # The stacks flash independently of the Continue button, about
        # once per 18 s. Sample the stack itself, never mask it for OCR.
        threshold = 50 if count == 4 else 56
        end = time.monotonic() + 19.5
        wait_or_stop(self.ctx, .55)
        for _ in range(300):
            self.check()
            if time.monotonic() >= end:
                break
            frame = self.reader.capture(self.ctx)
            canvas, layout = try_to_height_720p(frame)
            require(canvas is not None, "bad viewport")
            dy_c = int(round(layout.y_to_canvas(266, "center") - 266))
            blue = canvas[266+dy_c:386+dy_c, x-16:x+18, 0].mean()
            if threshold <= blue <= 79 and requirement_stars(canvas, x) == count:
                self.record("shine_recheck", frame=self.n)
                return True
            wait_or_stop(self.ctx, .066)
        return False

    def capture_card_pair(self):
        """Two new native captures inside one highlight, independent of the timing probe."""
        from .mp_control import wait_or_stop

        frames = []
        for _ in range(2):
            if frames:
                wait_or_stop(self.ctx, .065)
            self.check()
            frame = self.reader.capture(self.ctx)
            canvas, _ = try_to_height_720p(frame)
            require(canvas is not None, "bad viewport")
            frames.append(canvas.copy())  # Controllers may recycle the backing buffer.
        return frames

    def read_card_frame(self, frame):
        from .mp_observation import FULL

        self.check()
        self.frame = frame
        self.rows = self.reader.read(self.ctx, frame, FULL)
        self.n += 1
        self.text = "".join(r["text"].replace(" ", "") for r in self.rows)
        self.record("card_pair_read", frame=self.n)
        if getattr(getattr(self, "args", None), "evidence", False):
            self.save()
        self.check()

    def stable(self, expected=None):
        # The moving highlight can erase the entire Continue caption for
        # one frame. Wait without input and restart the consecutive pair.
        balance = None
        clean = 0
        seen = 0
        reviews = []
        frames = []
        bursts = 0
        if expected is None:
            expected = getattr(self, "level", None)
        for attempt in range(96):
            # Two independent columns can alternate false symbols for a
            # complete animation cycle. Only extend the passive observation
            # budget for distinct, geometrically verified neighbouring stacks.
            adjacent = any(n == 3 and m == 4 and 346 <= y-x <= 356
                           for x, n, _ in reviews for y, m, _ in reviews)
            if attempt >= 24 and not adjacent:
                break
            if attempt and not frames:
                # A fixed interval can keep sampling the same phase of
                # the star shimmer. Never shorten the two clean readings.
                delay = review_delay(.55, attempt) if reviews else .55
                column = next((x for x, n, _ in reviews if n == 5), None)
                sixth = next((x for x, n, _ in reviews if n == 6), None)
                if adjacent and not clean and not column:
                    delay = .12 + .059 * (attempt % 5)
                # Even a single tall stack can clear for less than one
                # OCR pass. Never count the probe or mix two bursts.
                target = None
                if (column and sixth and 346 <= sixth-column <= 356 and bursts < 8):
                    target = (column, 5) if bursts % 2 else (sixth, 6)
                elif sixth and not column and bursts < 3:
                    target = (sixth, 6)
                elif column and not sixth and bursts < 2:
                    target = (column, 5)
                elif (not clean and not column and not sixth and bursts < 3 and attempt >= 3
                      and getattr(self, "reader", None)):
                    four = [x for x, n, _ in reviews if n == 4]
                    if len(four) >= 3 and max(four) - min(four) <= 4:
                        target = (four[-1], 4)
                if target:
                    bursts += 1
                    if self.wait_for_card_shine(target[0], count=target[1]):
                        clean = 0
                        frames = self.capture_card_pair()
                        captured = time.monotonic()
                if not frames:
                    self.read(delay)
            paired = bool(frames)
            if paired:
                self.read_card_frame(frames.pop(0))
            if not self.hub():
                if paired:
                    require(not condition_dialog(self.rows) and not guard_reason(self.frame, self.rows),
                            "N74 conditions")
                clean = 0
                continue
            if expected is None and any(screen.compact(r["text"]) == "¥" for r in getattr(self, "rows", ())):
                # A resumed condition page has no previous level in memory.
                # Read its real sidebar before considering a passive retry.
                expected = self.stage()
            fresh = self.check_page(reviews, expected)
            seen += 1
            if fresh:
                if reviews:
                    require(all((hasattr(self, "season_kind") or fresh == b) and requirement_stars(self.frame, x) == count
                                for x, count, b in reviews) and self.stage() == expected, "¥")
                require(hasattr(self, "season_kind") or balance is None or fresh == balance, "余额变化")
                balance = fresh
                clean += 1
                if clean == 2:
                    if paired:
                        require(not frames and time.monotonic()-captured <= 2.5, "N74 conditions")
                        self.check()
                    return balance
            else:
                clean = 0
            if paired and not frames:
                clean = 0
            if seen >= 8 and not reviews:
                break
        require(not reviews, "¥")
        require(seen >= 2, "未连续确认 N74 条件页，未操作")
        raise RuntimeError("未排除蓝币消费提示，未操作")

    def bind_map(self, expected):
        plan = Loot.bind_map(self, expected)
        if plan and "spin" in self.targets and not self.ramps:
            saved = self.previous_run
            if (
                saved.get("map") == [plan.get(k) for k in ("city", "track", "event_id")]
                and saved.get("rating") == self.ready.rating
                and saved.get("car") == self.ready.car
                and saved.get("library") == self.track_digest
                and not saved.get("variant")
                and isinstance(saved.get("ramps"), list)
            ):
                self.ramps = [p for p in saved["ramps"] if type(p) is int and 5 <= p <= 92]
        if plan and self.map_source == "loading_ocr" and not self.map_conflict and self.override:
            custom = match_override(self.override, self.ready, self.current_goals, plan)
            if custom is not None:
                self.variant = f"n74_user_{self.level}"
                self.record("local_strategy", name=self.variant, condition=self.override["condition"])
                return custom
            self.record("variant_rejected", reason="车辆、分数、条件或地图与指定路线不符")
        paired = (
            "perfect" in self.targets and self.map_source == "loading_ocr" and not self.map_conflict
            and panther_pair(plan, self.level, self.ready, self.current_goals, self.percent,
                             requirements=getattr(self, "required_stars", None), stars=getattr(self, "car_stars", None))
        )
        try:
            timed = self.level in (8, 10, 13) or (self.level, getattr(self, "car_stars", None)) in (
                (12, 5), (15, 6), (19, 5)
            )
            if timed and self.map_source == "loading_ocr" and not self.map_conflict:
                turn, name = timed_fork(plan, self.level, self.ready, self.current_goals, self.percent)
                if not name and (self.level == 12 or (self.level == 13 and getattr(self, "car_stars", None) == 4)):
                    finish = furai_finish if self.level == 12 else nanjing_finish
                    turn = finish(plan, self.ready, self.current_goals, self.percent,
                                  getattr(self, "previous_run", {}), getattr(self, "track_digest", None))
                    if turn is not plan:
                        name = _FINISH_ROUTES[self.level][-1]
                if name:
                    if name == "n74_leaps_right_27":
                        finish = leaps_finish(turn, getattr(self, "previous_run", {}), getattr(self, "track_digest", None))
                        if finish is not turn:
                            turn, name = finish, "n74_leaps_27_89"
                    self.variant = name
                    self.record("local_strategy", name=self.variant)
                    return turn
            variant = local_plan(plan, self.targets, self.ramps, paired=paired)
        except (ValueError, KeyError, TypeError) as exc:
            self.record("variant_rejected", reason=str(exc))
            return plan
        if variant is not plan:
            self.variant = "n74_perfect_pair" if paired else "n74_" + "_".join(sorted(self.targets))
            self.record("local_strategy", name=self.variant, ramps=self.ramps)
        return variant

    def reread_hub_tickets(self):
        """An enlarged fraction can prove existing tickets, never a shortage or a refill."""
        from .screen_risk import risk_words

        if not screen.match(self.frame, self.directory, "tickets", self._bounds((1030, 68, 1153, 146), "right", "top")):
            return None
        if any(re.search(r"\d+/\d+", t)
               for _, _, t in screen.region(self.rows, self._bounds((1100, 82, 1245, 135), "right", "top"), .65)):
            # Do not arbitrate between contradictory native fractions.
            return None
        cx0, cy0, cx1, cy1 = self._bounds((1112, 77, 1239, 141), "right", "top")
        crop = self.frame[cy0:cy1, cx0:cx1]
        count = None
        for scale in (2, 3, 4):
            self.check()
            zoom = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
            words = self.reader.read(self.ctx, zoom, (0, 0, zoom.shape[1], zoom.shape[0]))
            if cues := risk_words(words):
                raise RuntimeError(cues[0])
            if len(words) != 1 or words[0].get("confidence", 0) < .95:
                return None
            m = re.fullmatch(r"([2-9])/10\+", screen.compact(words[0]["text"]))
            x, y, w, h = words[0]["box"]
            if (not m or not 86*scale <= w <= 105*scale or not 24*scale <= h <= 33*scale
                    or abs(x+w/2-69*scale) > 5*scale or abs(y+h/2-33*scale) > 4*scale
                    or count is not None and int(m[1]) != count):
                return None
            count = int(m[1])
        return count

    def snapshot(self):
        b = self.stable()
        require(self.stage() == self.level, "阶段与目标不符")
        prior = None
        for attempt in range(6):
            if attempt:
                self.read(0.6)
                require(self.stable() == b and self.stage() == self.level, "静止复读票数时页面变化")
            n = self.current_tickets()
            if n is not None:
                require(prior is None or prior == n, "静止复读票数时页面变化")
                break
            n = self.reread_hub_tickets()
            if n is not None and prior is not None:
                require(prior == n, "静止复读票数时页面变化")
                self.record("hub_ticket_recheck", frame=self.n, tickets=n)
                break
            prior = n
        else:
            raise RuntimeError("未核实活动票余量")
        return Hub("N74-" + str(self.level), 2, n, b, ())

    def stable_hub_balance(self, before=None):
        self.settling = False
        self.after = self.snapshot()
        return self.after.balance

    def observe_detail(self, car):
        # Only reconcile the zero in I0NIQ when the separate blueprint
        # spells the whole model correctly. Keep the original evidence.
        original = self.rows
        # Both FFZERO1 stages show the same O/0 ambiguity on the two plates.
        if (
            car == "Faraday Future FFZERO1"
            and self.level in (9, 19)
            and screen.text_in(original, (59, 165, 167, 201), 0.9) == "FFZER01"
            and screen.text_in(original, (165, 99, 452, 163), 0.9) == "FaradayFutureFFZER01"
            and screen.identify("Faraday Future FFZER01", self.vehicles) == car
        ):
            self.rows = [
                (
                    dict(r, text="FFZERO1")
                    if r["text"] == "FFZER01" and screen.region([r], (165, 130, 452, 163), 0.9)
                    else r
                )
                for r in original
            ]
        if (
            car == "W Motors Fenyr Supersport"
            and screen.text_in(original, (59, 165, 167, 201), 0.90) == "FENYRSUPERSPORT"
            and screen.text_in(original, (165, 99, 452, 163))
            in ("WMOTORSFENYRSUPERSPOR1", "WMOTORSFENYRSUPERSPOR")
            and "CNY" not in self.text.upper()
        ):
            self.rows = [
                (
                    dict(r, text=re.sub("SUPERSPOR1?$", "SUPERSPORT", r["text"]))
                    if screen.region([r], (165, 130, 452, 163))
                    else r
                )
                for r in original
            ]
        if (
            car == "Hyundai IONIQ 5 N"
            and screen.text_in(original, (59, 165, 167, 201), 0.68) == "IONIQ5N"
            and screen.text_in(original, (165, 99, 452, 163)) == "HYUNDAII0NIQ5N"
        ):
            self.rows = [
                (
                    dict(r, text=r["text"].replace("I0NIQ", "IONIQ"))
                    if screen.region([r], (165, 130, 452, 163))
                    else r
                )
                for r in original
            ]
        try:
            ready = super().observe_detail(car)
            # Bind the stars to the very same pair of ready readings as
            # the car, rating, fuel, ticket and wallet checks.
            if getattr(self, "_star_samples", None) is not None:
                self._star_samples.append(detail_stars(self.frame) if ready else None)
                self._star_samples = self._star_samples[-2:]
            return ready
        finally:
            self.rows = original

    def wait_for_ticket_rollover(self):
        """Avoid opening an expiring quote. The countdown never proves a ticket."""
        from dataclasses import replace

        before = self.base
        if (not self.racing or not self.remaining or not self.refill.enabled or self.refill.spent
                or not self.wanted(before.title) or before.price != 2 or before.tickets not in (0, 1)):
            return
        # In a live run the round trip to the car and back consumed 17 s.
        # The quote itself must still have at least 12 s on its own timer.
        timer = screen.text_in(self.rows, self._bounds((950, 80, 1081, 137), "right", "top"), .9)
        match = re.fullmatch(r"(\d{1,2})秒", timer)
        if (not match or int(match[1]) > 35
                or screen.text_in(self.rows, self._bounds((872, 80, 949, 137), "right", "top"), .8) != "补充:"):
            return
        self.refill.check()
        seconds = int(match[1])
        self.record("ticket_rollover_wait", stage=self.level, seconds=seconds)
        self.passive_wait(seconds + 2)
        expected = replace(before, tickets=before.tickets + 1)
        for _ in range(2):
            self.read(.35)
            observed = self.snapshot()
            require(observed == expected, "补票前赛事或票数变化")
        self.refill.check()
        self.base = observed
        self.record("natural_ticket_recheck", stage=self.level)

    def inspect_car(self):
        self.last_unit_due = None
        self.car_stars = None
        if self.level in getattr(self, "star_blocked", {}):
            self.assigned = self.star_blocked[self.level]
            self.skip_reason = "前置条件不足"
            return False
        self.base = self.snapshot()
        if getattr(self, "returned_ticket", None) is not None:
            require(self.base == self.returned_ticket, "补票前赛事或票数变化")
            self.returned_ticket = None
        require(valid(self.level), "非法条件阶段")
        self.wait_for_ticket_rollover()
        pos = self.button("继续", self._bounds((975, 620, 1240, 710), "right", "bottom"))
        require(pos, "继续按钮未确认")
        self.tap(*pos, "N74 condition details")
        self.read(1.25)
        self.save()
        if self.star_detail_hint():
            self.leave_star_detail(self.level, self.assigned, self.base)
            self.skip_reason = "前置条件不足"
            return False
        self.safe()
        car = candidate_car(self.rows, self.vehicles, frame=getattr(self, "frame", None))
        for _ in range(8):
            if car:
                break
            self.read(0.45)
            self.safe()
            car = candidate_car(self.rows, self.vehicles, frame=getattr(self, "frame", None))
        require(car, "指定车型未确认")
        require(self.assigned in (None, car), "同阶段的指定车辆变化")
        self.assigned = car
        self.record("assigned", car=car, stage=self.level)
        needed = required_count(self.rows, frame=getattr(self, "frame", None))
        if needed:
            self.read(0.6)
            self.safe()
            require(required_count(self.rows, frame=getattr(self, "frame", None)) == needed, "解锁条件复读不一致")
            self.save()
            self.required = needed
            self.back()
            self.stable()
            require(self.stage() == self.level, "锁定阶段不符")
            self.back()
            self.overview()
            self.skip_reason = "前置条件不足"
            return False
        if self.unavailable():
            self.back()
            return False
        initial_timer = fuel_seconds(self.rows, frame=getattr(self, "frame", None))
        self._star_samples = []
        if not self.verify_car(car):
            self.back()
            return False
        # At most one more stationary read on a glint. No stale ready
        # state may survive a change of vehicle, fuel, balance or tickets.
        if (getattr(self, "required_stars", None) and len(self._star_samples) == 2
                and (not self._star_samples[0] or self._star_samples[0] != self._star_samples[1])):
            self.read(.38)
            require(self.observe_detail(car) == self.ready, "车辆页变化")
        stars = self._star_samples[0] if len(self._star_samples) == 2 else None
        if stars and self._star_samples[1] == stars:
            self.car_stars = stars[0]
            self.record("detail_stars", stage=self.level, car=car, lit=stars[0], total=stars[1])
        current_timer = fuel_seconds(self.rows, frame=getattr(self, "frame", None))
        if (
            self.ready.fuel == 1
            and initial_timer
            and current_timer
            and 0 <= initial_timer - current_timer <= 3
        ):
            self.last_unit_due = int(time.time()) + current_timer
        return True

    def play_one(self):
        require(self.racing and self.remaining > 0 and valid(self.level), "未授权开赛")
        if not self.inspect_car():
            return False
        car = self.assigned
        if getattr(self, "required_stars", None):
            available = available_goals(self.current_goals, self.required_stars, self.car_stars,
                                        verified_only=True)
            # Recompute even if this second inspection (after a refill)
            # cannot read the stars. Never inherit an earlier exclusion.
            self.targets = special_targets(self.current_goals, getattr(self, "percent", None),
                                           requirements=self.required_stars, stars=self.car_stars)
            if self.override and (not eligible_override(self.override, available)
                                  or not eligible_override(self.override, self.current_goals)):
                self.override = None
            self.override_only = not (pending(available) or "shockwave" in self.targets)
            if self.override_only and not self.override:
                self.skip_reason = "仅余暂缓条件"
                self.back()
                return False
        if getattr(self, "override_only", False) and self.override and (car, self.ready.rating) != (
            self.override["car"],
            self.override["rating"],
        ):
            self.skip_reason = "指定路线车型或性能分不符"
            self.back()
            return False
        if self.base.tickets < 2:
            if not self.refill.enabled or self.refill.spent:
                self.back()
                self.snapshot()
                self.skip_reason = "余票不足，未授权或本次补票额度已用尽"
                self.no_tickets = True
                return False
            require(self.refill_tickets(), "refill")
            return self.play_one()
        self.event = self.base.title
        self.tape = self.race_time = self.after = None
        self.summary = {}
        self.variant = None
        started = time.monotonic()
        checked = None
        try:
            require(self.drive(None), "比赛结果未确认")
            self.settle(self.base.balance)
            balance = self.after.balance
            require(
                all(x >= y for x, y in zip(self.without_hall(balance), self.base.balance)), "赛后余额下降"
            )
            require(self.ready.tickets - 2 <= self.after.tickets <= self.ready.tickets - 1, "赛后票数异常")
            checked = balance
            self.hunt_resources.settled(self.ready, self.after)
            self.controls.settled(self.bound_map.get("track"))
            self.ramps = ramp_ends(self.tape.rows) if self.tape else []
            self.record(
                "receipt",
                stage=self.level,
                car=car,
                track=self.bound_map.get("track"),
                time=self.race_time,
                tickets=self.after.tickets,
                balance=checked,
            )
            self.note(
                f"阶段 {self.level} · {self.bound_map.get('track')} · {self.race_time or '成绩未识别'} · 剩 {self.after.tickets} 票"
            )
            require(not self.map_misses and not self.map_conflict, "加载页赛道未确认或与本阶段冲突")
            require(not self.controls.io.drive_blocked, "检测到操控异常，需先复核触摸设置")
            return True
        finally:
            if self.tape is not None:
                self.tape.settings.update(event=self.event, tickets_used=2, route_variant=self.variant)
                self.store_tape(
                    self.args.rounds - self.remaining, self.bound_map, self.base.balance, checked, started
                )

    def changed_refill_hub(self, before):
        # A long marquee can outlast the ticket countdown. Only restart
        # the complete inspection from a separately verified 0 -> 1.
        from dataclasses import replace

        require(self.wanted(before.title) and before.price == 2 and before.tickets == 0
                and self.base == replace(before, tickets=1)
                and self.ready and self.ready.car == self.assigned and self.ready.tickets == 1
                and self.ready.fuel > 0, "补票前赛事或票数变化")
        self.read(.6)
        require(self.snapshot() == self.base, "补票前赛事或票数变化")
        self.refill.check()
        self.returned_ticket = self.base
        self.record("natural_ticket_recheck", stage=self.level)
        # play_one must re-enter inspect_car. This path has no quote,
        # reservation, tap, or permission to skip the normal refill checks.
        return True

    def complete_refill(self, path, before, quote):
        # A fresh one-shot permit exists only after the prior purchase is
        # durably reconciled. Never recycle a pending or failed reservation.
        super().complete_refill(path, before, quote)
        self.refills_used += 1
        self.refill_tokens += quote.price
        self.record("ticket_budget", used=self.refills_used, limit=self.refill_limit)
        if self.refill.enabled and self.refills_used < self.refill_limit:
            from .daily_event_tickets import Refill

            require(
                self.refill.spent
                and path.with_suffix(".verified").is_file()
                and not any(self.refill.pending()),
                "补票核销凭证不全",
            )
            self.refill = Refill(self.root, True)

    def unavailable(self):
        # Empty tanks replace the ticketed start with a refuel timer and
        # a paid Skip button. No input near that button is permitted.
        def reason():
            fuel = screen.text_in(self.rows, self._bounds((470, 634, 641, 698), "center", "bottom"), 0.8)
            button = screen.text_in(self.rows, self._bounds((974, 598, 1245, 698), "right", "bottom"), 0.8)
            if re.fullmatch(r"0/(?:[1-9]|1[0-2])", fuel) and button == "跳过" and "后补充" in self.text:
                return "缺油"
            if button in ("解锁", "获得图纸", "获取图纸") and "性能分" in self.text:
                return "缺车"

        state = reason()
        if not state:
            return False
        first = fuel_seconds(self.rows, frame=getattr(self, "frame", None))
        self.read(0.5)
        self.safe()
        require(
            reason() == state and read_balances(self.frame, self.rows) == self.base.balance,
            "不可用状态需复核",
        )
        self.skip_reason = state
        second = fuel_seconds(self.rows, frame=getattr(self, "frame", None))
        if state == "缺油" and first and second and 0 <= first - second <= 3:
            self.fuel_due = int(time.time()) + second
            self.note(f"阶段 {self.level} · 油量 0 · 约 {max(1,(second+59)//60)} 分钟后可复查")
            self.record("fuel_wait", stage=self.level, seconds=second)
        self.save()
        return True

    def setup(self):
        from .drive_recovery import DriveSession

        self.state = self.log.parent / "resume.json"
        self.refill_limit = refill_budget(self.args)
        self.wait_remaining = wait_budget(self.args)
        self.ticket_wait_remaining = ticket_wait_budget(self.args)
        self.refills_used = 0
        self.refill_tokens = 0
        self.no_tickets = False
        self.overrides = load_overrides(self.root)
        self.auto = getattr(self.args, "auto", False)
        self.gate = None
        self.required = None
        self.unavailable_levels = set()
        self.star_blocked = {}
        self.rechecked = set()
        self.failed = {}
        self.label = "N74"
        self.tape_prefix = self.tape_mode = "season_n74"
        self.prepare_tracks()
        for item in self.overrides.values():
            plan = item["strategy"]
            actual = self.catalogue.get(
                plan["city"],
                plan["track"],
                allowed_statuses=("verified_live", "scouted"),
                allow_leaf_fallback=False,
            )
            require(
                actual and all(actual.get(k) == plan[k] for k in ("city", "track", "event_id")),
                "特赛指定路线与可用地图目录不符",
            )
            require(any(c["title"] == item["car"] for c in self.vehicles), "特赛指定车辆不在目录中")
        self.remaining = self.args.rounds
        self.controls = DriveSession(
            self.ctx, self.root, self.label, self.reader.capture, self.control_rows, time.sleep, self.check
        )
        self.read()
        self.note(
            f"仅核对 N74 条件阶段 · 最多 {self.remaining} 场 · 补票上限 {self.refill_limit} 次 · 不买油"
        )

    def scan(self, prior=None):
        untouched = None
        restarted = False
        attempt = 0
        while attempt < 2:
            self.zero_proof = None
            goals = self.scan_pages()
            if goals is None:
                # A fling skipped a whole overlap. Discard both the partial
                # strip and any earlier proof. Allow one fresh pair only.
                if restarted or prior is not None:
                    break
                restarted = True
                untouched = None
                attempt = 0
                continue
            if restarted and (self.percent is not None or not self.zero_proof):
                break
            if consistent_goals(self.level, goals, self.percent, prior):
                return goals
            if (valid(self.level) and self.level > 10 and self.percent is None and prior is None
                    and self.zero_proof and consistent_goals(self.level, goals, 0)):
                # A fresh pass must repeat the complete ordered strip. Leave
                # percent unset so this cannot opt into a stunt or override.
                if untouched == self.zero_proof:
                    self.record("zero_strip_verified", stage=self.level, cards=len(goals))
                    return goals
                untouched = self.zero_proof
            self.record("inconsistent_cards", stage=self.level, goals=goals, percent=self.percent)
            if not attempt:
                self.note("单人条件读数不一致，复核阶段后重新翻页")
            attempt += 1
        raise RuntimeError("条件读数与阶段进度不符，未继续")

    def read_timer_card(self, x, raw):
        from .screen_risk import risk_words

        layout = self.layout()
        canvas_w = layout.canvas_width
        dy_c = int(round(layout.y_to_canvas(516, "center") - 516))
        m = re.fullmatch(r"打破比赛时纪录:((?:\d{2}:[0-5]\d(?:\.\d{3})?|[1-5]\d)秒)", raw)
        require(m and 198 < x < canvas_w - 140, "条件读数与阶段进度不符，未继续")
        crop = self.frame[516+dy_c:567+dy_c, x-140:x+140]
        for scale in (3, 4):
            zoom = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
            rows = self.reader.read(self.ctx, zoom, (0, 0, zoom.shape[1], zoom.shape[0]))
            if cues := risk_words(rows):
                raise RuntimeError(cues[0])
            require(len(rows) == 1 and rows[0]["confidence"] >= .90
                    and screen.compact(rows[0]["text"]) == "打破比赛用时纪录:" + m[1],
                    "条件读数与阶段进度不符，未继续")
        self.record("timer_card_recheck", frame=self.n, x=x)
        return screen.compact(rows[0]["text"])

    def read_zero_badge(self, x, total):
        """Only confirm the exact literal fraction on an already located red badge."""
        from .screen_risk import risk_words

        layout = self.layout()
        canvas_w = layout.canvas_width
        dy_c = int(round(layout.y_to_canvas(457, "center") - 457))
        if not getattr(self, "reader", None) or not 198 < x < canvas_w - 125:
            return False
        crop = self.frame[457+dy_c:512+dy_c, x-62:x+62]
        for scale in (3, 4):
            zoom = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
            rows = self.reader.read(self.ctx, zoom, (0, 0, zoom.shape[1], zoom.shape[0]))
            if cues := risk_words(rows):
                raise RuntimeError(cues[0])
            if (len(rows) != 1 or rows[0].get("confidence", 0) < .95
                    or screen.compact(rows[0]["text"]) != f"0/{total}"):
                return False
            u, v, width, height = rows[0]["box"]
            if (abs(u + width/2 - 62*scale) > 7*scale or abs(v + height/2 - 28*scale) > 4*scale
                    or not 44*scale <= width <= 68*scale or not 18*scale <= height <= 31*scale):
                return False
        self.record("zero_badge_recheck", frame=self.n, x=x, total=total)
        return True

    def read_card_page(self, goals, step):
        """A blank read or a clipped repeat can never establish the last page."""
        balance = self.stable()
        for attempt in range(3):
            if attempt:
                self.record("card_recheck", frame=self.n, stage=self.level)
                self.read(.25 * attempt)
                require(self.stable(self.level) == balance, "余额变化")
                require(self.stage() == self.level, "stage mismatch")
            self.save()
            zeros = [] if self.level > 10 else None
            requirements = {}
            current = conditions(self.rows, self.frame, self.directory, zero_cards=zeros,
                                 required_stars=requirements, read_timer=self.read_timer_card,
                                 read_zero=self.read_zero_badge)
            if (not current or any(current[k] != goals[k] for k in current.keys() & goals.keys())
                    or any(n and self.required_stars.get(k) not in (None, n) for k, n in requirements.items())):
                continue
            # A shimmer can leave a readable fraction but an unverified zero.
            # Repeat this page before moving the only overlap out of view.
            if (zeros is not None and attempt < 2 and len(zeros) < len(current)
                    and not any(a for a, _ in goals.values()) and not any(a for a, _ in current.values())):
                continue
            repeated = step >= 2 and current.keys() <= goals.keys()
            layout = self.layout()
            dy_c = int(round(layout.y_to_canvas(467, "center") - 467))
            canvas_w = layout.canvas_width
            clipped = (repeated and self.level > 10
                       and "/" in screen.text_in(self.rows, (canvas_w - 125, 467 + dy_c, canvas_w, 506 + dy_c), 0))
            if not clipped or attempt == 2:
                for key, minimum in requirements.items():
                    if minimum or key not in self.required_stars:
                        self.required_stars[key] = minimum
                return current, zeros, repeated and not clipped
        raise RuntimeError("条件进度未识别")

    def scan_pages(self):
        initial_balance = self.stable()
        require(self.stage() == self.level, "stage mismatch")
        goals = {}
        self.required_stars = {}
        if "俱乐部成员" in self.text or "俱乐部奖励。" in self.text or "缺少了谁" in self.text:
            single = self.button("单人奖励", self._bounds((955, 145, 1250, 220), "right", "top"))
            require(single, "单人奖励标签未确认")
            self.tap(*single, "single")
            self.read(0.9)
            self.stable()
        # Align the first card even after returning from a race.
        self.swipe(self._pt((290, 518), "center", "center"), self._pt((1120, 518), "center", "center"))
        if self.level > 10:
            # Third-chapter strips can be longer than a single reset swipe.
            self.stable()
            self.swipe(self._pt((290, 518), "center", "center"), self._pt((1120, 518), "center", "center"))
        completed = 0
        pages = []
        pct_rect = self._bounds((40, 570, 137, 690), "left", "bottom")
        for step in range(6):
            current, zeros, repeated = self.read_card_page(goals, step)
            if (not step and zeros and len(zeros) == len(current) >= 2
                    and min(zeros)[0] < 287 and not screen.text_in(self.rows, pct_rect)):
                # On the longest strips the reset can stop just short of
                # the left edge. Re-anchor once before taking the first page.
                require(self.stable(self.level) == initial_balance, "余额变化")
                require(self.stage() == self.level, "stage mismatch")
                self.record("zero_strip_align", stage=self.level, left=min(zeros)[0])
                self.swipe(self._pt((290, 518), "center", "center"), self._pt((1120, 518), "center", "center"))
                require(self.stable(self.level) == initial_balance, "余额变化")
                require(self.stage() == self.level, "stage mismatch")
                self.required_stars = {}
                current, zeros, repeated = self.read_card_page(goals, step)
                require(zeros and abs(min(zeros)[0] - 296) <= 9,
                        "条件读数与阶段进度不符，未继续")
            completed = completed + 1 if completed_sidebar(self.frame) else 0
            if zeros is not None:
                pages.append(sorted(zeros))
            self.record("cards", stage=self.level, goals=current)
            if (step and pages and len(zeros) == len(current) >= 2
                    and len(pages[-2]) >= 2 and current.keys().isdisjoint(goals)
                    and not any(a for a, _ in goals.values())
                    and not screen.text_in(self.rows, pct_rect) and not completed):
                require(self.stable(self.level) == initial_balance, "余额变化")
                require(self.stage() == self.level, "stage mismatch")
                self.record("zero_strip_gap", stage=self.level, step=step)
                return None
            if repeated:
                if zeros and not any(a for a, _ in goals.values()) and not zero_strip(pages, goals) and step < 5:
                    self.swipe(self._pt((1050, 519), "center", "center"), self._pt((462, 519), "center", "center"), 850)
                    continue
                break
            goals.update(current)
            end = card_swipe_end(self.frame, step) if self.level > 10 else self._pt((462, 519), "center", "center")
            self.swipe(self._pt((1050, 519), "center", "center"), end, 850)
        else:
            raise RuntimeError("未确认末页")
        match = re.search(r"(\d{1,3})%", screen.text_in(self.rows, pct_rect))
        self.percent = int(match[1]) if match else (100 if completed >= 2 else None)
        if completed >= 2:
            require(self.percent == 100, "完成标记和阶段进度冲突")
        self.zero_proof = zero_strip(pages, goals)
        self.record("progress", stage=self.level, goals=goals, percent=self.percent,
                    required_stars=self.required_stars)
        return goals

    def back(self):
        from .mp_event_screen import _back_arrow

        require(_back_arrow(self.frame), "未确认返回键")
        # Returning from the car can leave the stage strip under a moving
        # overlay at 1.2 s. Let it settle before taking the first reading.
        detail = "性能分" in self.text and "TOUCHDRIVE" in self.text.upper()
        self.tap(*self._pt((40, 31), "left", "top"), "back")
        self.read(2.1 if detail else 1.2)

    def hub_button(self):
        return self.hub()

    def stable_hub(self):
        return self.snapshot()

    def observe_hub(self):
        return self.snapshot()

    def available(self, goals):
        return [self.ready.car] if self.ready else []

    def find_car(self, goals):
        return self.ready.car

    def home_to_gallery(self):
        # Called only by the shared fuel-before-refill check. The seasonal
        # detail opens directly from its hub, with no intermediate garage.
        self.safe()
        self.back()

    def wanted(self, title):
        return valid(getattr(self, "level", None)) and title == f"N74-{self.level}"

    def star_detail_hint(self):
        return screen.text_in(self.rows, self._bounds((3, 604, 635, 696), "left", "bottom"), .90) == "提升车辆星级来解锁更多升级阶段!"

    def leave_star_detail(self, level, expected_car, hub=None):
        """A full blueprint bar may replace the whole race footer. Back is the only action."""
        from .mp_event_screen import _back_arrow
        from .screen_evidence import merged
        from .screen_risk import risk_words, store_grid
        from .currency_guard import is_forbidden_purchase_visual

        require(valid(level), "非法条件阶段")
        previous = None
        visible = 0
        for attempt in range(7):
            if attempt:
                self.read(.3)
            self.check()
            require(not risk_words(self.rows) and not store_grid(self.rows)
                    and not is_forbidden_purchase_visual(self.frame) and not condition_dialog(self.rows)
                    and guard_reason(self.frame, self.rows) in (None,"car_star_up_or_unlock_guard"),
                    "不可用状态需复核")
            require(self.star_detail_hint() and _back_arrow(self.frame)
                    and not re.search("TOUCHDRIVE|开始|跳过|解锁车辆|补油|升星就绪|稍后查看|同意|协议|放弃|升级!", merged(self.rows))
                    and screen.text_in(self.rows, self._bounds((955, 94, 1051, 131), "right", "top"), .9) == "性能分", "车辆页变化")
            car = screen.identify(screen.text_in(self.rows, self._bounds((165, 99, 452, 163), "left", "top"), .90), self.vehicles)
            full = screen.text_in(self.rows, self._bounds((198, 158, 343, 195), "left", "top"), .95)
            stars = detail_stars(self.frame)
            tickets = self.current_tickets(detail=True)
            balance = read_balances(self.frame,self.rows)
            require(car and (expected_car is None or expected_car == car) and stars and stars[0] < stars[1]
                    and re.fullmatch(r"([1-9]\d{0,2})/\1",full) and tickets is not None and balance,
                    "不可用状态需复核")
            if hub:
                require(hub.balance == balance and hub.tickets <= tickets <= hub.tickets+1, "车辆页变化")
            identity = (car, full, stars, tickets, balance)
            require(previous is None or previous == identity, "车辆页变化")
            previous = identity
            rect = self._bounds((900, 593, 1257, 704), "right", "bottom")
            require(screen.text_in(self.rows,rect,0) in ("","升星!"), "不可用状态需复核")
            lx0, ly0, lx1, ly1 = self._bounds((907, 595, 1231, 681), "right", "bottom")
            lit = cv2.inRange(self.frame[ly0:ly1, lx0:lx1], (0,200,154), (92,255,249))
            if (screen.text_in(self.rows,rect,.9) == "升星!" and cv2.countNonZero(lit) > .80 * lit.size):
                visible += 1
                self.save()
                if visible == 2:
                    break
            else:
                visible = 0
        else:
            raise RuntimeError("不可用状态需复核")
        self.back()
        require(self.stable(level) == balance and self.stage() == level, "续跑阶段不符")
        self.assigned = car
        self.ready = None
        self.star_blocked[level] = car
        self.unavailable_levels.add(level)
        self.record("star_required", stage=level, car=car, lit=stars[0], total=stars[1])

    def recover(self):
        """Only back out of a detail. Never start or pay from saved state."""
        pending = list(self.refill.pending())
        if not pending and self.dismiss_huawei():
            # HMS can cover the splash screen following a lost race. Wait
            # without input. The home entry still requires fresh proof.
            from .season_entry import season_label
            from .screen_risk import risk_words

            for _ in range(28):
                self.check()
                if season_label(self.rows, frame=self.frame) and read_balances(self.frame, self.rows):
                    break
                require(not risk_words(self.rows), "未确认华为推广后的游戏主页")
                self.read(.5)
            else:
                raise RuntimeError("未确认华为推广后的游戏主页")
        if not pending and "补充票券" in self.text and "所有票券" in self.text:
            # Never resume at a buy button. Close a twice-verified quote and
            # re-establish stage, fuel, price, ticket count and balances.
            from .daily_event_tickets import parse_quote

            last = None
            for _ in range(2):
                self.read(0.5)
                prices = self.reader.read(self.ctx, self.frame, self._roi((250, 460, 100, 80), "center", "center"))
                quote = parse_quote(self.frame, self.rows, prices, self.directory)
                close = screen.match(
                    self.frame, self.directory, "refill_close", self._bounds((1106, 140, 1207, 223), "center", "center"), 0.98
                )
                require(quote and close and (last is None or last == (quote, close)), "未核实活动票报价页")
                last = quote, close
            self.tap(*close, "关闭旧票价页，重新核车")
            self.read(1.4)
            self.stable()
        if pending:
            require(len(pending) == 1 and "票券已满" in self.text, "有待核对的补票账本，暂停")
            info = json.loads(pending[0].read_bytes())
            m = re.fullmatch(r"N74-(\d+)", info["event"])
            require(m and valid(int(m[1])), "补票账本不属于 N74")
            self.level = int(m[1])
            self.resume_refill()
            require(not list(self.refill.pending()), "补票回执未确认")
        if self.star_detail_hint() and self.state.exists():
            prev = json.loads(self.state.read_bytes())
            require(valid(prev.get("resume")) and prev.get("stage") == prev["resume"] and prev.get("car"),
                    "缺少 N74 续跑记录")
            self.leave_star_detail(prev["resume"], prev["car"])
            return
        if "性能分" in self.text and "TOUCHDRIVE" in self.text.upper() and self.state.exists():
            prev = json.loads(self.state.read_bytes())
            require(valid(prev.get("resume")), "缺少 N74 续跑记录")
            needed = required_count(self.rows, frame=getattr(self, "frame", None))
            car = candidate_car(self.rows, self.vehicles, frame=getattr(self, "frame", None))
            self.safe()
            self.read(0.5)
            self.safe()
            require("性能分" in self.text and "TOUCHDRIVE" in self.text.upper(), "车辆页变化")
            if needed:
                require(
                    required_count(self.rows, frame=getattr(self, "frame", None)) == needed
                    and car
                    and candidate_car(self.rows, self.vehicles, frame=getattr(self, "frame", None)) == car,
                    "解锁条件或车辆复读不一致",
                )
                self.save()
            self.back()
            self.stable()
            require(self.stage() == prev["resume"], "续跑阶段不符")
            if needed:
                self.record("detail_lock", stage=prev["resume"], required=needed, car=car)
                self.back()
                self.overview()
                self.required = needed
                self.assigned = car
                self.level = prev["resume"]
                self.checkpoint("locked", self.level, prev.get("goals"))

    def checkpoint(self, status, resume, goals=None):
        # Retain per-stage evidence across process restarts. Never use it as
        # live proof of eligibility, fuel, balances or purchase authority.
        previous = json.loads(self.state.read_bytes()) if self.state.exists() else {}
        history = previous.get("history", {})
        if previous.get("stage") and previous.get("goals"):
            history.setdefault(str(previous["stage"]), {}).update(
                goals=previous["goals"], car=previous.get("car"), log=previous.get("log")
            )
        stage = resume if status in ("locked", "waiting") else getattr(self, "level", None)
        if goals:
            car = getattr(self, "assigned", None) or history.get(str(stage), {}).get("car")
            item = history.get(str(stage), {})
            result = item.get("last_race", {})
            if result.get("awaiting_scan") and status in ("scanned", "rescanned", "settled"):
                before = item.get("goals", {})
                # A restart can include manual races. Only attribute changes
                # that fit a single new result on exactly the same goal set.
                if before.keys() == goals.keys() and all(
                    b == before[k][1] and before[k][0] <= a <= before[k][0] + 1
                    for k, (a, b) in goals.items()
                ):
                    result["gained"] = [k for k, v in goals.items() if v[0] > before[k][0]]
                else:
                    # A resumed scan can include other races. An unknown
                    # delta must not look like a confirmed zero.
                    result.pop("gained", None)
                result.pop("awaiting_scan")
            requirements = getattr(self, "required_stars", {})
            stars = getattr(self, "car_stars", None)
            # A card-only rescan precedes the car inspection. Preserve the
            # previous ordering hint on an unchanged page, never copy it to
            # self.car_stars or use it to authorize a race or a route.
            if (status in ("scanned", "rescanned") and stars is None
                    and not getattr(self, "assigned", None) and car
                    and item.get("goals") == goals and item.get("required_stars") == requirements):
                stars = item.get("car_stars")
            history.setdefault(str(stage), {}).update(
                goals=goals, car=car, log=self.log.name,
                required_stars=requirements, car_stars=stars
            )
        for level, reason in getattr(self, "failed", {}).items():
            history.setdefault(str(level), {})["reason"] = reason
        if status == "receipt" and str(stage) in history:
            history[str(stage)].pop("reason", None)
            history[str(stage)].pop("fuel_due", None)
            if self.ready.fuel == 1 and getattr(self, "last_unit_due", None):
                history[str(stage)].update(fuel_due=self.last_unit_due, reason="已用完本次油量")
            history[str(stage)]["last_race"] = dict(
                car=self.ready.car,
                rating=self.ready.rating,
                starting_fuel=self.ready.fuel,
                tickets=self.after.tickets,
                time=self.race_time,
                map=[self.bound_map.get(k) for k in ("city", "track", "event_id")],
                variant=self.variant,
                library=self.track_digest,
                ramps=self.ramps,
                awaiting_scan=True,
            )
        if status == "skipped" and getattr(self, "fuel_due", None):
            history[str(stage)]["fuel_due"] = self.fuel_due
        known = history.get(str(stage), {})
        data = dict(
            status=status,
            resume=resume,
            done=getattr(self, "done", previous.get("done", 0)),
            total=getattr(self, "total", previous.get("total", 428)),
            stage=stage,
            required=getattr(self, "required", None),
            car=known.get("car"),
            goals=goals or known.get("goals"),
            log=self.log.name,
            gate=getattr(self, "gate", None),
            refills_used=getattr(self, "refills_used", 0),
            refill_tokens=getattr(self, "refill_tokens", 0),
            reason=getattr(self, "failed", {}).get(stage),
        )
        if status == "waiting":
            data["waiting_for"] = self.waiting_for
        self.record("checkpoint", **data)
        data["history"] = history
        temp = self.log / "checkpoint.tmp"
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
        # A preview can inspect a different stage without moving the race cursor.
        target = self.state if getattr(self, "racing", True) else self.log / "preview.json"
        temp.replace(target)
        self.write_report(data)

    def write_report(self, data, stop=None):
        # Readers can keep the optional report open without blocking a race.
        try:
            temp = self.log / "progress.tmp"
            temp.write_text(progress_text(data, stop=stop), encoding="utf8")
            name = "progress.txt" if getattr(self, "racing", True) else "preview.txt"
            temp.replace(self.state.with_name(name))
        except (OSError, ValueError, KeyError, TypeError, OverflowError, IndexError) as exc:
            self.record("report_unavailable", reason=str(exc))

    def overview_area(self, rect):
        from .season_entry import overview_area
        return overview_area(self.rows, self.layout(), rect)

    def overview(self):
        self.safe()
        t = screen.text_in(self.rows, self.overview_area((172, 69, 470, 150))).replace("0", "O")
        require(t == "HYUNDAINVISION74" and "章节" in self.text, "N74章节未确认")
        # Joining all OCR words can concatenate the final 74 of the model
        # title with the counter (e.g. "74155/428"). Read just the counter.
        # The icon before the count sometimes produces a second, overlapping
        # "1". Never infer a missing digit. Cross-check the full OCR box with
        # the independent percentage before ignoring any extra text.
        totals = self.overview_area((185, 147, 466, 188))
        parts = screen.region(self.rows, totals, 0.85)
        counter = r"[>》]?(\d{1,3})/(428)条件"
        pct = re.fullmatch(
            r"(\d{1,3}(?:\.\d{1,2})?)%", screen.text_in(self.rows, self.overview_area((50, 120, 184, 165)), 0.85)
        )
        m = re.fullmatch(counter, "".join(t for _, _, t in parts))
        if pct and len(parts) == 2 and abs(parts[0][1] - parts[1][1]) <= 12:
            # Half-pixel vertical differences can put either box first.
            if parts[0][2] == "1":
                m = re.fullmatch(counter, parts[1][2])
            elif parts[1][2] == "1":
                m = re.fullmatch(counter, parts[0][2])
        # The sliding total may be cropped to the last two digits in the
        # full-screen pass. Never derive the missing digit from the percent
        # or a previous session. Both local reads must contain the whole count.
        if (
            pct
            and getattr(self, "reader", None)
            and (not m or abs(float(pct[1]) - 100 * int(m[1]) / 428) > 0.011)
        ):
            candidates = []
            for image, roi in (
                (self.frame, (182, 138, 223, 51)),
                (cv2.convertScaleAbs(self.frame, alpha=1.5), (181, 139, 219, 54)),
            ):
                scale = screen.overview_scale(self.rows, self.layout())
                scaled = tuple(round(v * scale) for v in roi)
                words = self.reader.read(self.ctx, image, self._roi(scaled, "left", "top"))
                candidate = re.fullmatch(counter, screen.text_in(words, totals, 0.92))
                if not candidate or (m and not candidate[1].endswith(m[1])):
                    break
                candidates.append(candidate)
            if len(candidates) == 2 and candidates[0].groups() == candidates[1].groups():
                m = candidates[0]
        require(m, "总进度未确认")
        done, total = map(int, m.groups())
        if pct:
            require(abs(float(pct[1]) - 100 * done / total) <= 0.011, "总进度与百分比不符")
        self.done, self.total = done, total
        require(0 <= self.done <= self.total and self.total == 428, "N74 总进度异常")
        return [self.done, self.total]

    def enter(self, level):
        require(valid(level), "禁止进入排名赛")
        self.required = None
        self.assigned = None
        chapter = (level - 1) // 5 + 1
        for attempt in range(8):
            progress = self.overview()
            self.save()
            self.record("overview", target=level, progress=progress, text=self.text)
            cards = stage_cards(self.rows, frame=getattr(self, "frame", None))
            selected = chapter_selected(self.frame, cards, chapter)
            if selected is None:
                if attempt == 7:
                    require(cards, "未识别阶段卡")
                self.read(0.55)
                continue
            if not selected:
                if "章节" + str(chapter) not in self.text:
                    self.read(0.7)
                    continue
                require("章节" + str(chapter) in self.text, "章节标签")
                self.tap(*self._pt((151, 257 + 108 * (chapter - 1)), "left", "center"), "chapter")
                self.read(1.4)
                continue
            layout = self.layout()
            canvas_w = layout.canvas_width
            dy_c = int(round(layout.y_to_canvas(263, "center") - 263))
            target = cards.get(level)
            if target and stage_gate_visible(layout, target):
                # Condition cards are narrower than the leading ranking banner.
                area = (target - 15, 263 + dy_c, min(target + 313, canvas_w), 683 + dy_c)
                detail = screen.text_in(self.rows, area, 0.55)
                self.record("gate", stage=level, requirement=detail)
                needed = required_count(self.rows, target, frame=self.frame)
                padlocked = stage_card_padlocked(self.frame, target)
                self.read(0.55)
                require(self.overview() == progress, "章节进度变化")
                fresh_cards = stage_cards(self.rows, frame=getattr(self, "frame", None))
                if (
                    cards.keys() != fresh_cards.keys()
                    or any(abs(x - fresh_cards[k]) > 3 for k, x in cards.items())
                    or not stage_gate_visible(self.layout(), fresh_cards[level])
                    or required_count(self.rows, fresh_cards[level], frame=self.frame) != needed
                    or stage_card_padlocked(self.frame, fresh_cards[level]) != padlocked
                ):
                    self.record("gate_recheck", stage=level)
                    continue
                if needed:
                    self.required = needed
                    self.record(
                        "locked",
                        stage=level,
                        required=needed,
                        done=self.done,
                        short=max(0, needed - self.done),
                    )
                    return False
                if padlocked or re.search("条件|解锁", detail + screen.text_in(self.rows, area, 0.55)):
                    return False
                self.tap(min(canvas_w - 100, target + 175), 434 + dy_c, f"N74 阶段{level}")
                self.read(1.6)
                self.stable(expected=level)
                require(self.stage() == level, "阶段不符")
                self.level = level
                return True
            if min(cards) > level:
                self.swipe(self._pt((440, 519), "center", "center"), self._pt((1070, 519), "center", "center"), 840)
            else:
                self.swipe(self._pt((1090, 519), "center", "center"), self._pt((466, 519), "center", "center"), 840)
        raise RuntimeError("未找到阶段")

    def skip_level(self, reason):
        self.unavailable_levels.add(self.level)
        self.failed[self.level] = reason
        self.note(f"阶段 {self.level} · {reason}")
        self.record("skip", stage=self.level, reason=reason)

    def history(self):
        return json.loads(self.state.read_bytes()).get("history", {}) if self.state.exists() else {}

    def pick_recovery(self, done):
        limit, required = self.gate
        if required is not None and done >= required:
            return limit
        history = self.history()
        waiting = waiting_levels(history, time.time())
        skipped = self.unavailable_levels | waiting
        if self.gate == (21, None):
            # The late chapters use the same cars as the early ones. Do not
            # reopen the same empty tank or upgrade prompt under another stage.
            blocked = [history[str(i)].get("car") for i in waiting]
            blocked.extend(getattr(self, "star_blocked", {}).values())
            for level in range(2, limit):
                if valid(level):
                    car = history.get(str(level), {}).get("car")
                    if isinstance(car, str) and car and car in blocked:
                        skipped.add(level)
        return recovery_target(
            limit,
            history,
            skipped,
            getattr(self, "level", None),
            self.overrides,
            digest=getattr(self, "track_digest", None),
        )

    def refresh_empty(self):
        # If other races lasted past a verified refill timer, check that
        # car once more. Never use the paid Skip control.
        history = self.history()
        for level in sorted(self.unavailable_levels - self.rechecked):
            due = history.get(str(level), {}).get("fuel_due")
            if (
                self.failed.get(level) in ("缺油", "已用完本次油量")
                and type(due) is int
                and due <= time.time()
            ):
                self.rechecked.add(level)
                self.unavailable_levels.remove(level)
                self.failed.pop(level)
                self.note(f"阶段 {level} · 已到自然回油时间，将复查实际油量")

    def rearm_fuel_check(self, gained):
        # The one-check guard applies to a single timer. Only a settled race
        # with measured progress and a fresh timer earns another idle check.
        if (gained and self.level in self.rechecked and self.wait_remaining
                and self.ready.fuel == 1 and type(self.last_unit_due) is int
                and 0 < self.last_unit_due - time.time() <= 43200):
            self.rechecked.discard(self.level)

    def wait_for_fuel(self):
        """Optional, bounded idle at a confirmed gate. Never acquire a refill permit here."""
        if (
            not getattr(self, "wait_remaining", 0)
            or not self.gate
            or not self.gate[1]
            or self.done >= self.gate[1]
            or not self.remaining
            or self.no_tickets
        ):
            return None
        require(not self.refill.enabled and self.auto and self.racing, "回油等待模式配置冲突")
        history = self.history()
        now = time.time()
        choices = []
        for level in waiting_levels(history, now) - self.rechecked:
            item = history[str(level)]
            if level >= self.gate[0] or not backfill_score(recovery_goals(item))[0]:
                continue
            # UI timers sometimes omit seconds. Allow the displayed last
            # minute to finish, then read actual fuel before any race.
            delay = int(item["fuel_due"] - now) + 62
            if delay <= self.wait_remaining:
                choices.append((delay, level))
        if not choices:
            return None
        delay, level = min(choices)
        snapshot = self.overview()
        balance = read_balances(self.frame, self.rows)
        require(balance, "等待回油前余额未确认")
        self.note(f"暂时无可跑项目，约 {(delay+59)//60} 分钟后复查阶段 {level}。等待期间不操作，可随时停止")
        self.record("fuel_idle", stage=level, seconds=delay)
        self.waiting_for = dict(stage=level, until=int(now) + delay)
        self.checkpoint("waiting", self.gate[0])
        until = time.monotonic() + delay
        while (left := until - time.monotonic()) > 0:
            self.check()
            time.sleep(min(0.35, left))
        self.wait_remaining -= delay
        for delay in (0, 0.5):
            self.check()
            self.read(delay)
            require(
                self.overview() == snapshot and read_balances(self.frame, self.rows) == balance,
                "等待回油后页面、进度或余额变化，未操作",
            )
        self.rechecked.add(level)
        self.unavailable_levels.discard(level)
        self.failed.pop(level, None)
        self.record("fuel_resume", stage=level)
        return self.pick_recovery(self.done)

    def visit(self, target, *, blocked=False):
        """Always start from the N74 overview. No stored gate can authorize entry."""
        while True:
            if target is None:
                target = self.wait_for_fuel()
                if target is None:
                    break
            if not blocked and self.enter(target):
                if self.gate and self.gate[0] == target:
                    self.gate = None
                    self.unavailable_levels.discard(target)
                    self.failed.pop(target, None)
                # Keep the actual chapter count even if the first survey of
                # a new stage stops on an unreadable card.
                self.checkpoint("advance", target)
                return
            blocked = False
            self.unavailable_levels.add(target)
            reason = f"解锁需要 {self.required} 个条件" if self.required else "未核实解锁条件"
            self.failed[target] = reason
            self.note(f"阶段 {target} · {self.done}/{self.total} · {reason}")
            self.checkpoint("locked", target)
            if not self.auto or not self.required or self.done >= self.required:
                self.level = None
                return
            if not self.gate or target >= self.gate[0]:
                self.gate = (target, self.required)
            target = self.pick_recovery(self.done)
        if self.gate and self.gate[1]:
            level, self.required = self.gate
            self.checkpoint("locked", level)
            self.note(
                f"本轮已无可用回补项目 · {self.done}/{self.total} · 阶段 {level} 还差 {self.required-self.done}"
            )
        else:
            self.checkpoint("end", None)
            self.note(f"本轮可用阶段已检查 · {self.done}/{self.total}")
        self.level = None

    def advance(self):
        self.overview()
        self.refresh_empty()
        target = next_level(self.level)
        if self.backfill:
            target = self.pick_backfill()
            if target is None:
                self.checkpoint("backfill_exhausted", 7)
                self.level = None
                return
        elif self.auto and (self.gate or not target):
            if not self.gate:
                self.gate = (21, None)
            target = self.pick_recovery(self.done)
            self.record(
                "recovery",
                done=self.done,
                target=target,
                gate=self.gate,
                excluded=sorted(self.unavailable_levels),
            )
            if self.no_tickets and self.gate == (21, None) and target is not None:
                # Persist a resumable checkpoint before any optional idle.
                # Without an explicit budget, finish on the chapter screen.
                self.checkpoint("tickets", target)
                if (not getattr(self, "ticket_wait_remaining", 0)
                        or not wait_at_chapter(self, receipt=self.after)):
                    self.level = None
                    return
                self.no_tickets = False
                self.pause_checkpoint = json.loads(self.state.read_bytes())
                self.refresh_empty()
                target = self.pick_recovery(self.done)
                self.record("recovery", done=self.done, target=target, gate=self.gate,
                            excluded=sorted(self.unavailable_levels))
        self.visit(target)

    def pick_backfill(self):
        history = self.history()
        skipped = self.unavailable_levels | waiting_levels(history, time.time())
        target = backfill_target(self.done, history, skipped, getattr(self, "level", None))
        if target is None:
            target = recovery_target(6, history, skipped)
        self.record("backfill", done=self.done, target=target, excluded=sorted(self.unavailable_levels))
        if target == 7:
            self.backfill = False
        return target

    def play(self):
        from .daily_events import HuntResources

        self.setup()
        self.backfill = self.args.backfill
        self.recover()
        from .n74_entry import open_from_home

        open_from_home(self)
        previous = json.loads(self.state.read_bytes()) if self.state.exists() else {}
        resume_gate = saved_gate(previous) if self.auto and not self.args.stage else None
        sweep = (self.auto and self.racing and not self.args.stage and not self.backfill
                 and saved_final_sweep(previous))
        if self.racing and self.state.exists() and self.hall_reward():
            self.stable()
        if self.racing and "你获得了这些奖励" in self.text and self.state.exists():
            prior = json.loads(self.state.read_bytes())
            require(
                valid(prior.get("resume")) and prior["resume"] == self.args.stage,
                "请指定上次的阶段以恢复奖励页",
            )
            pos = self.review_trade_prize()
            self.tap(*pos, "N74 prize")
            self.read(2)
            self.stable()
        if self.title74() and "单人奖励" in self.text and not self.hub():
            self.stable()
        rescanned = None
        if (self.backfill or resume_gate or sweep) and self.hub():
            self.stable()
            self.level = self.stage()
            require(valid(self.level), "回补入口不符")
            rescanned = self.scan()
            self.back()
        if self.hub():
            require(rescanned is None, "N74章节未确认")
            self.level = self.stage()
            require(valid(self.level), "未读到有效的条件阶段")
            if self.args.stage and self.level != self.args.stage:
                require(valid(self.args.stage), "非法目标")
                self.stable()
                self.back()
                self.visit(self.args.stage)
        else:
            done, total = self.overview()
            if sweep:
                require(total == 428 and done >= previous["done"], "N74章节未确认")
                self.gate = (21, None)
            if rescanned is not None:
                # Keep the old cursor intact until the chapter is verified.
                # In particular an interrupted return cannot erase its gate.
                self.checkpoint("rescanned", self.level, rescanned)
            target = self.args.stage or 2
            if not self.args.stage and previous:
                candidate = resume_gate or previous.get("resume")
                if (
                    valid(candidate)
                    and done
                    and total == previous.get("total")
                    and done >= previous.get("done", 0)
                ):
                    target = candidate
            if self.backfill:
                target = self.pick_backfill()
                if target is None:
                    self.checkpoint("backfill_exhausted", 7)
                    return
            elif sweep:
                if getattr(self, "ticket_wait_remaining", 0) and not wait_at_chapter(self):
                    self.no_tickets = True
                    return
                target = self.pick_recovery(done)
                self.record("recovery", done=done, target=target, gate=self.gate, excluded=[])
            self.visit(target)
        # Switching stages or waiting for tickets must not reset a run of
        # misses. Also bound re-entry if two scans keep changing the order
        # without ever spending a ticket (e.g. a clipped star divider).
        misses, visits = {}, {}
        while valid(self.level):
            active_level = self.level
            self.hunt_resources = HuntResources()
            self.assigned = None
            self.skip_reason = "缺油"
            self.fuel_due = None
            self.ramps = []
            self.previous_run = self.history().get(str(self.level), {}).get("last_race", {})
            self.last_map = None
            self.ready = None
            self.required_stars = {}
            self.car_stars = None
            goals = self.scan()
            initial = sum(a for a, b in goals.values())
            self.checkpoint("scanned", self.level, goals)
            available = available_goals(goals, self.required_stars, self.car_stars)
            self.note(
                f"阶段 {self.level} · 已达成 {initial}/{sum(b for a,b in goals.values())} · 尚有 {backfill_score(available)[0]} 项常规条件"
            )
            if getattr(self, "pause_checkpoint", None):
                previous, self.pause_checkpoint = self.pause_checkpoint, None
            stale = max(misses.get(active_level, 0), int(
                self.auto and not self.args.stage and not self.overrides.get(self.level)
                and prior_miss(previous, self.level, goals, getattr(self, "track_digest", None))))
            stamp = (getattr(self, "done", None), self.remaining, getattr(self, "gate", None),
                     active_level in getattr(self, "rechecked", ()))
            repeated = self.racing and (self.auto or self.backfill) and visits.get(active_level) == stamp
            visits[active_level] = stamp
            if self.percent == 100:
                self.skip_level("阶段完成")
            elif repeated:
                self.skip_level("连续无进展")
            elif not self.racing and getattr(self.args, "preview_car", False):
                if self.inspect_car():
                    self.back()
                    self.snapshot()
                else:
                    self.skip_level(self.skip_reason)
                    self.checkpoint("locked" if self.required else "skipped", self.level, goals)
                    return
            while self.remaining and self.percent != 100 and not repeated:
                self.current_goals = goals
                available = available_goals(goals, self.required_stars, self.car_stars)
                item = self.overrides.get(self.level)
                self.override = (
                    item if self.percent is not None and eligible_override(item, available) else None
                )
                self.targets = special_targets(goals, self.percent)
                self.override_only = not (pending(available) or "shockwave" in self.targets)
                if self.override_only and not self.override:
                    self.skip_level("仅余暂缓条件" if any(a < b for a, b in goals.values()) else "阶段完成")
                    break
                estimated = getattr(self, "done", 0) + sum(a for a, b in goals.values()) - initial
                if self.backfill:
                    if (
                        backfill_target(
                            estimated,
                            self.history(),
                            self.unavailable_levels | waiting_levels(self.history(), time.time()),
                            self.level,
                        )
                        != self.level
                    ):
                        break
                if self.gate and self.pick_recovery(estimated) != self.level:
                    break
                if (self.auto and not self.gate and not self.backfill and not self.args.stage
                        and not self.override
                        and defer_last_timer(self.level, goals, self.percent, self.history(), missed=bool(stale))):
                    self.record("defer_timer", stage=self.level, target=next_level(self.level))
                    break
                self.hall = None
                if not self.play_one():
                    self.skip_level(self.skip_reason)
                    if self.no_tickets:
                        self.checkpoint("tickets", self.level, goals)
                        return
                    self.checkpoint("skipped", self.level, goals)
                    if getattr(self, "required", None):
                        self.visit(self.level, blocked=True)
                        break
                    break
                # The finish is known before any card swipe. Do not lose
                # this receipt if OCR stops while reading the next page.
                self.checkpoint("receipt", self.level, goals)
                newer = self.scan(goals)
                stale = 0 if any(k in goals and v[0] > goals[k][0] for k, v in newer.items()) else stale + 1
                misses[active_level] = stale
                goals = newer
                self.checkpoint("settled", self.level, goals)
                gained = [k for k, v in goals.items() if v[0] > self.current_goals[k][0]]
                self.rearm_fuel_check(gained)
                self.note(
                    f"阶段 {self.level} · 新增 {len(gained)} 个条件 · "
                    + ("、".join(gained) or "本场未增加进度")
                )
                if (self.gate == (21, None) and self.remaining and not self.refill.enabled
                        and (self.after.tickets == 0 or self.after.tickets == 1
                             and getattr(self, "ticket_wait_remaining", 0))):
                    self.no_tickets = True
                if "shockwave" in self.targets and stale:
                    self.skip_level("氮气爆发试跑未增加进度")
                    break
                if self.override_only and (stale or self.variant != f"n74_user_{self.level}"):
                    self.skip_level("指定路线未命中或试跑未增加进度")
                    break
                if stale >= 2 or self.ready.fuel <= 1:
                    self.skip_level("连续无进展" if stale >= 2 else "已用完本次油量")
                    break
                if self.no_tickets:
                    break
            if not self.level:
                return
            if active_level != self.level:
                continue
            if not self.remaining:
                self.checkpoint("limit" if self.racing else "preview", self.level, goals)
                return
            self.stable()
            self.checkpoint("advance", next_level(self.level), goals)
            self.back()
            self.save()
            self.advance()


def run(context, root, log, args):
    s = Season(context, root, log, args)
    try:
        s.play()
        from .player_workflow import current, gui_line
        if current.get() is not None:
            from .mp_runtime import _emit_mp_gui_log
            gate = s.gate
            if s.no_tickets:
                level, text = "正常停止", "活动票不足，进度已保存"
            elif gate and gate[1] and getattr(s, "done", None) is not None and s.done < gate[1]:
                level, text = "正常停止", f"阶段 {gate[0]} 还差 {gate[1] - s.done} 个条件"
            elif s.required and getattr(s, "done", None) is not None and s.done < s.required:
                level, text = "正常停止", f"解锁需要 {s.required} 个条件"
            else:
                level, text = "完成", "本轮可用阶段已检查" if s.racing else "预演完成，未开赛"
            detail = f"本次结算 {args.rounds - s.remaining} 场" if s.racing else ""
            _emit_mp_gui_log(context, gui_line("N74", text, detail, level=level))
        return True
    except Exception as exc:
        s.record("stopped", reason=str(exc), stage=getattr(s, "level", None))
        (log / "stop.txt").write_text(str(exc), encoding="utf8")
        if hasattr(s, "state") and s.state.is_file():
            try:
                last = json.loads(s.state.read_bytes())
            except (OSError, ValueError):
                last = None
            if isinstance(last, dict) and last.get("log") == log.name:
                s.write_report(last, stop=str(exc))
        raise
    finally:
        if s.n:
            s.save()
