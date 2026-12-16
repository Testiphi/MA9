"""N Vision 74 chapter races. Only condition stages can enter the race path."""

import re
import json
import time
import cv2

from .daily_events import DailyEvents, Hub, read_balances, screen, require, guard_reason
from .daily_loot import Loot
from .n74_options import eligible_override, load_overrides, match_override, refill_budget, wait_budget
from .n74_report import progress_text


def conditions(rows, frame=None, directory=None):
    out = {}
    for row in rows:
        x, y, w, h = row["box"]
        mid = x + w / 2
        if not (198 < mid < 1155 and 467 < y + h / 2 < 506):
            continue
        m = re.fullmatch(r"[^\d]*(\d{1,2})/(\d{1,2})", screen.compact(row["text"]))
        if (
            not m
            and frame is not None
            and re.fullmatch(r"[1-9]1[1-9]", row["text"])
            and row["text"][0] == row["text"][2]
        ):
            if screen.match(frame, directory, "earned_tick", (int(mid) - 56, 456, int(mid), 513), 0.94):
                m = re.fullmatch(r"(\d)1(\d)", row["text"])
        if not m:
            continue
        a, b = map(int, m.groups())
        # The circular repeat symbol can be OCR'd as a leading 3 or 5.
        # Only accept a correction when the raw count is impossible.
        if a > b and m[1].startswith(("3", "5")) and len(m[1]) == 2 and b < 10:
            a = int(m[1][1])
        if not 0 <= a <= b or not b:
            continue
        words = screen.region(rows, (max(140, mid - 145), 507, mid + 145, 580), 0.53)
        label = "".join(t for y, x, t in sorted(words, key=lambda v: v[1]))
        if label and not label.endswith(":"):
            label = label.removesuffix("秒")
            if "用时" in label:
                # Do not turn a clipped millisecond target into a second goal.
                if not re.search(r"\d{1,2}:\d{2}(?:\.\d{3})?$", label):
                    continue
            out[label] = [a, b]
    return out


def candidate_car(rows, vehicles):
    # A partial marquee can nominate a unique candidate only. verify_car
    # independently requires the complete name or two overlapping slices.
    direct = screen.identify(screen.text_in(rows, (165, 99, 452, 163)), vehicles)
    if direct:
        return direct
    brand = screen.key(screen.text_in(rows, (150, 103, 480, 132), 0.83))
    part = screen.key(screen.text_in(rows, (150, 132, 480, 163), 0.83))
    if (
        brand == "wmotors"
        and part.startswith("fenyrsuperspor")
        and screen.text_in(rows, (59, 165, 167, 201), 0.90) == "FENYRSUPERSPORT"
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


def stage_cards(rows):
    result = {}
    for _, x, text in screen.region(rows, (297, 209, 1280, 266)):
        match = re.fullmatch(r"阶段(\d{1,2})", text)
        if match:
            result[int(match[1])] = int(x)
    return result


def required_count(rows, left=None):
    if left is None:
        label = screen.text_in(rows, (815, 415, 1245, 566), 0.85)
        m = re.fullmatch(r"你需要达成(\d{1,3})个条件来解锁该赛事[。.!]?", label)
    else:
        # The amount beside the padlock is centered 128 px from the
        # stage tag. Exclude the dates and the neighbouring stage.
        label = screen.text_in(rows, (left + 72, 359, left + 169, 425), 0.9)
        m = re.fullmatch(r"(\d{1,3})", label)
    return int(m[1]) if m and 0 < int(m[1]) <= 428 else None


def special_targets(goals, percent):
    # Missing/ambiguous cards must never turn a timed race into a stunt attempt.
    if percent is None or progress_percent(goals) != percent:
        return set()
    targets = set()
    for label, (a, b) in goals.items():
        if a == b:
            continue
        if re.search("用时|时间|纪录|秒|赢得|名次", label):
            return set()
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
    if frame is None or frame.shape != (720, 1280, 3):
        return False
    badge = cv2.inRange(frame[625:660, 67:105], (0, 213, 163), (75, 255, 255))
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


def fuel_seconds(rows):
    """For a next-check hint only. A timestamp can never assert positive fuel."""
    text = screen.text_in(rows, (452, 593, 690, 639), 0.85)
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


def local_plan(plan, targets, ramps):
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
        variant.setdefault("nitro_policy", {}).update(
            auto_sw=False,
            auto_perfect_blue=True,
            blue_suppress_ranges=[],
            fallback_nitro_interval_ms=30000,
            min_nitro_for_fallback=1.0,
        )
        actions[:] = [a for a in actions if a["action"].startswith("swipe_")]
        for p in (4, 17, 30, 43, 56, 69, 82):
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
                        action="nitro_blue",
                        progress_gte=p + 5,
                        not_after=p + 7,
                        blue_fallback_ms=750,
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
        i: backfill_score(history.get(str(i), {}).get("goals", {}))
        for i in (2, 3, 4, 5)
        if i not in skipped
    }
    eligible = [i for i, v in choices.items() if v[0]]
    return max(eligible, key=lambda i: (choices[i], i == current, -i), default=None)


def recovery_target(limit, history, skipped, current=None, routes=None):
    """Pick one eligible stage below a gate. History is only a search order."""
    candidates = []
    routes = routes or {}
    for level in range(2, limit):
        if not valid(level) or level in skipped:
            continue
        item = history.get(str(level), {})
        goals = item.get("goals", {})
        if not goals:
            score = (1, 0)
        else:
            score = backfill_score(goals)
            if not score[0]:
                if not eligible_override(routes.get(level), goals):
                    continue
                score = (1, 1)
        # A missed time or stunt on the last run is still worth trying.
        # Prefer conditions that actually advanced if headline counts tie.
        recent = item.get("last_race", {}).get("gained", [])
        useful = sum(k in recent and a < b for k, (a, b) in goals.items())
        candidates.append((score[0], useful, score[1], level == current, -level, level))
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


class Season(DailyEvents):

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
            and screen.region([r], (1012, 161, 1051, 205), 0)
        ]
        if (
            reason == "¥"
            and len(ambiguous) == 1
            and "性能分" in self.text
            and "TOUCHDRIVE" in self.text.upper()
        ):
            tickets = screen.tickets(self.frame, self.rows, self.directory, True)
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
                    and screen.tickets(self.frame, self.rows, self.directory, True) == tickets
                    and read_balances(self.frame, self.rows) == balance,
                    "票券旁疑似货币标记未排除",
                )
        return super().safe(cup)

    def read(self, delay=0, *, visual_only=False):
        import cv2

        text = super().read(delay, visual_only=visual_only)
        if not visual_only and "补充票券" in text and ("票券已满" in text or "所有票券" in text):
            # Dim overlay often turns the plus into a dash. Retain every
            # original word, including conflicting amounts and risk flags.
            bright = cv2.convertScaleAbs(self.frame, alpha=3.75)
            extra = self.reader.read(self.ctx, bright, (632, 0, 375, 63))
            self.rows = self.rows + extra
            self.record("notice_balance", balance=read_balances(bright, self.rows))
        if not visual_only and "TOUCHDRIVE" in text.upper() and "性能分" in text:
            if screen.tickets(self.frame, self.rows, self.directory, True) is None:
                self.rows = self.rows + self.reader.read(self.ctx, self.frame, (1079, 151, 127, 60))
        return text

    def title74(self):
        title = screen.text_in(self.rows, (147, 75, 406, 155)).replace("0", "O")
        return title == "HYUNDAINVISION74"

    def stage(self):
        import cv2

        canvas = self.frame.copy()
        canvas[250:430, 250:570] = cv2.resize(
            cv2.rotate(self.frame[220:380, 45:135], cv2.ROTATE_90_CLOCKWISE), (320, 180)
        )
        rows = self.reader.read(self.ctx, canvas, (250, 250, 320, 180))
        t = screen.text_in(rows, (0, 0, 1280, 720), 0.6)
        self.record("stage_read", label=t)
        m = re.fullmatch(r"阶段(\d+)", t)
        return int(m[1]) if m else None

    def hub(self):
        ok = (
            self.title74() and "单人奖励" in self.text and "俱乐部奖励" in self.text and "继续" in self.text
        )

        if getattr(self, "settling", False):
            self.count = self.count + 1 if ok else 0
            return self.count >= 7
        return ok

    def recheck_receipt(self):
        # The moving card emblem can resemble a currency symbol. Do not tap
        # the animation. Require clean, stable final frames or keep the veto.
        if (
            "你获得了这些奖励" in self.text
            and "点击任意位置跳过" in self.text
            and re.search(r"[￥¥$€£]", self.text)
            and self.match("prize", (470, 0, 820, 135), 0.93)
        ):
            self.save()
            self.record("moving_prize_recheck")
            self.review_trade_prize()
        super().recheck_receipt()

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

                thumb = cv2.resize(self.frame, (853, 480))
                rows = list(self.rows)
                for x in (256, 660, 1064):
                    captions = [
                        r
                        for r in rows
                        if r["text"] == "蓝币" and screen.region([r], (x + 32, 222, x + 116, 262), 0.9)
                    ]
                    if (
                        len(captions) == 1
                        and screen.text_in(rows, (x - 65, 440, x + 65, 507), 0.9) == "18"
                        and screen.match(
                            thumb,
                            self.directory,
                            "token",
                            (x * 2 // 3 - 76, 169, x * 2 // 3 + 76, 305),
                            0.95,
                        )
                    ):
                        rows.remove(captions[0])
                require(not guard_reason(self.frame, rows), "未核实蓝币奖励卡")
            else:
                self.safe()
            pos = self.match("prize_next", (1020, 610, 1270, 714), 0.93)
            require(
                pos
                and self.match("prize", (470, 0, 820, 135), 0.93)
                and self.button("继续", (1030, 615, 1260, 710)),
                "未确认奖励页",
            )
            key = (pos, screen.text_in(self.rows, (498, 40, 806, 583)))
            if key == previous:
                return pos
            previous = key
        raise RuntimeError("奖励页未稳定")

    def settle(self, before):
        self.settling = True
        self.count = 0
        try:
            return super().settle(before)
        finally:
            self.settling = False

    def check_page(self):
        require(self.hub(), "N74 conditions")
        # Drop only a small printed token caption paired with its reward image.
        rows = []
        for row in self.rows:
            x, y, w, h = row["box"]
            c = int(x + w / 2 - 52)
            center = int(x + w / 2)
            if (
                screen.compact(row["text"]) == "18蓝币"
                and row["confidence"] >= 0.9
                and 266 < y + h / 2 < 296
                and w <= 90
                and h <= 30
                and 180 < center < 1200
                and screen.text_in(self.rows, (center - 48, 417, center + 48, 455), 0.85) == "18"
                and screen.match(
                    self.frame, self.directory, "earned_token", (center - 70, 313, center + 70, 428), 0.94
                )
                and screen.match(
                    self.frame, self.directory, "earned_tick", (center - 55, 456, center + 12, 513), 0.94
                )
                and (self.frame[300:476, center - 89 : center - 69, 1] > 190).mean() > 0.9
            ):
                continue
            if (
                row["text"] == "蓝币"
                and w <= 55
                and h < 25
                and 265 < y + h / 2 < 295
                and c > 145
                and screen.match(self.frame, self.directory, "token", (c - 78, 277, c + 78, 430), 0.94)
            ):
                continue
            rows.append(row)
        reason = guard_reason(self.frame, rows)
        if reason == "蓝币":
            self.record("reward_recheck", frame=self.n)
            return None
        require(not reason, str(reason))
        return read_balances(self.frame, self.rows)

    def stable(self):
        # The moving highlight can erase the entire Continue caption for
        # one frame. Wait without input and restart the consecutive pair.
        balance = None
        clean = 0
        seen = 0
        for attempt in range(24):
            if attempt:
                self.read(0.55)
            if not self.hub():
                clean = 0
                continue
            fresh = self.check_page()
            seen += 1
            if fresh:
                require(balance is None or fresh == balance, "余额变化")
                balance = fresh
                clean += 1
                if clean == 2:
                    return balance
            else:
                clean = 0
            if seen >= 8:
                break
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
        try:
            variant = local_plan(plan, self.targets, self.ramps)
        except (ValueError, KeyError, TypeError) as exc:
            self.record("variant_rejected", reason=str(exc))
            return plan
        if variant is not plan:
            self.variant = "n74_" + "_".join(sorted(self.targets))
            self.record("local_strategy", name=self.variant, ramps=self.ramps)
        return variant

    def snapshot(self):
        b = self.stable()
        require(self.stage() == self.level, "阶段与目标不符")
        n = screen.tickets(self.frame, self.rows, self.directory)
        for _ in range(5):
            if n is not None:
                break
            self.read(0.6)
            require(self.stable() == b and self.stage() == self.level, "静止复读票数时页面变化")
            n = screen.tickets(self.frame, self.rows, self.directory)
        require(n is not None, "未核实活动票余量")
        return Hub("N74-" + str(self.level), 2, n, b, ())

    def stable_hub_balance(self, before=None):
        self.settling = False
        self.after = self.snapshot()
        return self.after.balance

    def observe_detail(self, car):
        # Only reconcile the zero in I0NIQ when the separate blueprint
        # spells the whole model correctly. Keep the original evidence.
        original = self.rows
        # Both plates print a zero in place of the O in the catalog name.
        if (
            car == "Faraday Future FFZERO1"
            and self.level == 9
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
            return super().observe_detail(car)
        finally:
            self.rows = original

    def inspect_car(self):
        self.last_unit_due = None
        self.base = self.snapshot()
        require(valid(self.level), "非法条件阶段")
        pos = self.button("继续", (975, 620, 1240, 710))
        require(pos, "继续按钮未确认")
        self.tap(*pos, "N74 condition details")
        self.read(1.25)
        self.save()
        self.safe()
        car = candidate_car(self.rows, self.vehicles)
        for _ in range(8):
            if car:
                break
            self.read(0.45)
            self.safe()
            car = candidate_car(self.rows, self.vehicles)
        require(car, "指定车型未确认")
        require(self.assigned in (None, car), "同阶段的指定车辆变化")
        self.assigned = car
        self.record("assigned", car=car, stage=self.level)
        needed = required_count(self.rows)
        if needed:
            self.read(0.6)
            self.safe()
            require(required_count(self.rows) == needed, "解锁条件复读不一致")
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
        initial_timer = fuel_seconds(self.rows)
        if not self.verify_car(car):
            self.back()
            return False
        current_timer = fuel_seconds(self.rows)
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
        if getattr(self, "override_only", False) and (car, self.ready.rating) != (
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
            fuel = screen.text_in(self.rows, (470, 634, 641, 698), 0.8)
            button = screen.text_in(self.rows, (974, 598, 1245, 698), 0.8)
            if re.fullmatch(r"0/(?:[1-9]|1[0-2])", fuel) and button == "跳过" and "后补充" in self.text:
                return "缺油"
            if button in ("解锁", "获得图纸", "获取图纸") and "性能分" in self.text:
                return "缺车"

        state = reason()
        if not state:
            return False
        first = fuel_seconds(self.rows)
        self.read(0.5)
        self.safe()
        require(
            reason() == state and read_balances(self.frame, self.rows) == self.base.balance,
            "不可用状态需复核",
        )
        self.skip_reason = state
        second = fuel_seconds(self.rows)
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
        self.refills_used = 0
        self.refill_tokens = 0
        self.no_tickets = False
        self.overrides = load_overrides(self.root)
        self.auto = getattr(self.args, "auto", False)
        self.gate = None
        self.required = None
        self.unavailable_levels = set()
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
        for attempt in range(2):
            goals = self.scan_pages()
            if consistent_goals(self.level, goals, self.percent, prior):
                return goals
            self.record("inconsistent_cards", stage=self.level, goals=goals, percent=self.percent)
            if not attempt:
                self.note("单人条件读数不一致，复核阶段后重新翻页")
        raise RuntimeError("条件读数与阶段进度不符，未继续")

    def scan_pages(self):
        self.stable()
        require(self.stage() == self.level, "stage mismatch")
        goals = {}
        if "俱乐部成员" in self.text or "俱乐部奖励。" in self.text or "缺少了谁" in self.text:
            single = self.button("单人奖励", (955, 145, 1250, 220))
            require(single, "单人奖励标签未确认")
            self.tap(*single, "single")
            self.read(0.9)
            self.stable()
        # Align the first card even after returning from a race.
        self.swipe((290, 518), (1120, 518))
        completed = 0
        for step in range(6):
            self.stable()
            self.save()
            completed = completed + 1 if completed_sidebar(self.frame) else 0
            current = conditions(self.rows, self.frame, self.directory)
            self.record("cards", stage=self.level, goals=current)
            require(current, "条件进度未识别")
            if step >= 2 and all(k in goals for k in current):
                break
            goals.update(current)
            self.swipe((1050, 519), (462, 519), 850)
        else:
            raise RuntimeError("未确认末页")
        match = re.search(r"(\d{1,3})%", screen.text_in(self.rows, (40, 570, 137, 690)))
        self.percent = int(match[1]) if match else (100 if completed >= 2 else None)
        if completed >= 2:
            require(self.percent == 100, "完成标记和阶段进度冲突")
        self.record("progress", stage=self.level, goals=goals, percent=self.percent)
        return goals

    def back(self):
        from .mp_event_screen import _back_arrow

        require(_back_arrow(self.frame), "未确认返回键")
        self.tap(40, 31, "back")
        self.read(1.2)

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

    def recover(self):
        """Only back out of a detail. Never start or pay from saved state."""
        pending = list(self.refill.pending())
        if not pending and "补充票券" in self.text and "所有票券" in self.text:
            # Never resume at a buy button. Close a twice-verified quote and
            # re-establish stage, fuel, price, ticket count and balances.
            from .daily_event_tickets import parse_quote

            last = None
            for _ in range(2):
                self.read(0.5)
                prices = self.reader.read(self.ctx, self.frame, (250, 460, 100, 80))
                quote = parse_quote(self.frame, self.rows, prices, self.directory)
                close = screen.match(
                    self.frame, self.directory, "refill_close", (1106, 140, 1207, 223), 0.98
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
        if "性能分" in self.text and "TOUCHDRIVE" in self.text.upper() and self.state.exists():
            prev = json.loads(self.state.read_bytes())
            require(valid(prev.get("resume")), "缺少 N74 续跑记录")
            needed = required_count(self.rows)
            car = candidate_car(self.rows, self.vehicles)
            self.safe()
            self.read(0.5)
            self.safe()
            require("性能分" in self.text and "TOUCHDRIVE" in self.text.upper(), "车辆页变化")
            if needed:
                require(
                    required_count(self.rows) == needed
                    and car
                    and candidate_car(self.rows, self.vehicles) == car,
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
                result.pop("awaiting_scan")
            history.setdefault(str(stage), {}).update(goals=goals, car=car, log=self.log.name)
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
                gained=[],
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

    def overview(self):
        self.safe()
        t = screen.text_in(self.rows, (172, 69, 470, 150)).replace("0", "O")
        require(t == "HYUNDAINVISION74" and "章节" in self.text, "N74章节未确认")
        # Joining all OCR words can concatenate the final 74 of the model
        # title with the counter (e.g. "74155/428"). Read just the counter.
        # The icon before the count sometimes produces a second, overlapping
        # "1". Never infer a missing digit. Cross-check the full OCR box with
        # the independent percentage before ignoring any extra text.
        parts = screen.region(self.rows, (185, 147, 466, 188), 0.85)
        counter = r"[>》]?(\d{1,3})/(428)条件"
        pct = re.fullmatch(
            r"(\d{1,3}(?:\.\d{1,2})?)%", screen.text_in(self.rows, (50, 120, 184, 165), 0.85)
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
                words = self.reader.read(self.ctx, image, roi)
                candidate = re.fullmatch(counter, screen.text_in(words, (185, 147, 466, 188), 0.92))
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
            if self.frame[223 + 108 * (chapter - 1), 90].min() < 210:
                if "章节" + str(chapter) not in self.text:
                    self.read(0.7)
                    continue
                require("章节" + str(chapter) in self.text, "章节标签")
                self.tap(151, 257 + 108 * (chapter - 1), "chapter")
                self.read(1.4)
                continue
            cards = stage_cards(self.rows)
            target = cards.get(level)
            if target and target < 1090:
                # Condition cards are narrower than the leading ranking banner.
                area = (target - 15, 263, min(target + 313, 1280), 683)
                detail = screen.text_in(self.rows, area, 0.55)
                self.record("gate", stage=level, requirement=detail)
                needed = required_count(self.rows, target)
                self.read(0.55)
                require(self.overview() == progress, "章节进度变化")
                fresh_cards = stage_cards(self.rows)
                if (
                    cards.keys() != fresh_cards.keys()
                    or any(abs(x - fresh_cards[k]) > 3 for k, x in cards.items())
                    or required_count(self.rows, fresh_cards[level]) != needed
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
                if re.search("条件|解锁", detail + screen.text_in(self.rows, area, 0.55)):
                    return False
                self.tap(min(1180, target + 175), 434, f"N74 阶段{level}")
                self.read(1.6)
                self.stable()
                require(self.stage() == level, "阶段不符")
                self.level = level
                return True
            require(cards, "未识别阶段卡")
            if min(cards) > level:
                self.swipe((440, 519), (1070, 519), 840)
            else:
                self.swipe((1090, 519), (466, 519), 840)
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
        return recovery_target(
            limit,
            history,
            self.unavailable_levels | waiting_levels(history, time.time()),
            getattr(self, "level", None),
            self.overrides,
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
            if level >= self.gate[0] or not backfill_score(item.get("goals", {}))[0]:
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
        if self.title74() and "单人奖励" in self.text and "俱乐部奖励" in self.text and not self.hub():
            self.stable()
        if (self.backfill or resume_gate) and self.hub():
            self.stable()
            self.level = self.stage()
            require(valid(self.level), "回补入口不符")
            self.checkpoint("rescanned", self.level, self.scan())
            self.back()
        if self.hub():
            self.level = self.stage()
            require(valid(self.level), "未读到有效的条件阶段")
            if self.args.stage and self.level != self.args.stage:
                require(valid(self.args.stage), "非法目标")
                self.stable()
                self.back()
                self.visit(self.args.stage)
        else:
            done, total = self.overview()
            target = self.args.stage or 2
            if not self.args.stage and self.state.exists():
                previous = json.loads(self.state.read_bytes())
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
            self.visit(target)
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
            goals = self.scan()
            initial = sum(a for a, b in goals.values())
            self.checkpoint("scanned", self.level, goals)
            self.note(
                f"阶段 {self.level} · 已达成 {initial}/{sum(b for a,b in goals.values())} · 尚有 {backfill_score(goals)[0]} 项常规条件"
            )
            stale = 0
            if self.percent == 100:
                self.skip_level("阶段完成")
            elif not self.racing and getattr(self.args, "preview_car", False):
                if self.inspect_car():
                    self.back()
                    self.snapshot()
                else:
                    self.skip_level(self.skip_reason)
                    self.checkpoint("locked" if self.required else "skipped", self.level, goals)
                    return
            while self.remaining and self.percent != 100:
                self.current_goals = goals
                item = self.overrides.get(self.level)
                self.override = (
                    item if self.percent is not None and eligible_override(item, goals) else None
                )
                self.targets = special_targets(goals, self.percent)
                self.override_only = not (pending(goals) or "shockwave" in self.targets)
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
                goals = newer
                self.checkpoint("settled", self.level, goals)
                gained = [k for k, v in goals.items() if v[0] > self.current_goals[k][0]]
                self.note(
                    f"阶段 {self.level} · 新增 {len(gained)} 个条件 · "
                    + ("、".join(gained) or "本场未增加进度")
                )
                if "shockwave" in self.targets and stale:
                    self.skip_level("氮气爆发试跑未增加进度")
                    break
                if self.override_only and (stale or self.variant != f"n74_user_{self.level}"):
                    self.skip_level("指定路线未命中或试跑未增加进度")
                    break
                if stale >= 2 or self.ready.fuel <= 1:
                    self.skip_level("连续无进展" if stale >= 2 else "已用完本次油量")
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
