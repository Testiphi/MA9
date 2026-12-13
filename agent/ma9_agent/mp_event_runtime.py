"""One local rotating-series session. The shared MP loop owns the sole race-start input."""
from __future__ import annotations

import time
import unicodedata

import cv2
from maa.pipeline import JOCR, JRecognitionType

from .common_popups import CommonPopupKind, classify_common_popup
from .gauntlet_guard import DailyGuard, Halt, reject_risk, require_clear
from .mp_control import touch_swipe
from .mp_event_pool import Event, order_eligible
from .mp_event_rewards import first_league_reward, settlement_button, verify_receipt
from .mp_event_screen import LIMITS, locate_entry, read_event_lobby, slipstream_start, words_in
from .mp_event_selection import card_warning, catalog_for_events, detail_car, list_identity, survey_page
from .vehicle_screen import detect_cards


def stop_message(status, event):
    if status.startswith(("popup:", "unexpected_popup:")) or status == "spend_or_refill_prompt":
        return "发现弹窗或费用提示，请核对页面。未自动购买或补油"
    if status in {"event_match_interrupted", "match_rejected"}:
        return f"匹配未成功，已回到{event.value}，请稍后再试"
    if status in {"event_no_recommended_car", "event_no_available_car"}:
        return ("没有高于满改分 90% 的候选，可在本赛事打开弱车兜底"
                if status == "event_no_recommended_car" else "本期没有能核实身份、准入和燃油的车辆，请检查列表")
    if status in {"event_balance_changed", "event_balance_unverified", "balance_decreased",
                  "blue_tokens_conflicting", "blue_tokens_decreased"}:
        return "无法核对余额或余额发生变化，请先检查账号和消费记录"
    if status in {"event_intro_unverified", "event_entry_changed", "event_intro_changed", "event_cycle_changed"}:
        return f"请确认{event.value}仍开放，停在多人主页或该赛事介绍页再运行"
    if status == "event_score_regressed":
        return "系列赛分数回退，请检查账号或赛事周期"
    if status.startswith("event_") or status in {"wrong_event_list", "no_complete_cards"}:
        return f"{event.value}画面未能核实，请先检查车辆与本局状态（{status}）"
    return None


def read_digits(ctx, frame, roi):
    result = ctx.run_recognition_direct(JRecognitionType.OCR, JOCR(roi=roi, only_rec=True), frame)
    values = [unicodedata.normalize("NFKC", r.text).strip() for r in result.all_results
              if r.score >= .85] if result else []
    return values[0] if len(values) == 1 else None


def _same_entry(left, right):
    return bool(left and right and left.title == right.title and left.remaining == right.remaining
                and all(abs(a-b) <= 10 for a, b in zip(left.point, right.point)))


def _intro_button(frame):
    """Three flat navigation buttons, no detail controls and a bright intro start."""
    for x in (80, 312, 547):
        if (frame[632:669, x:x+193].min(axis=2) > 194).mean() < .72:
            return False
    b, g, r = cv2.split(frame[634:667, 1010:1210])
    return ((b < 115) & (g > 180) & (r > 140)).mean() > .50


def _tail(frame, boxes):
    right = max(x+w for x, _, w, _ in boxes)
    return right < 1210 and (frame[199:652, right+6:].max(axis=2) < 90).mean() > .985


def _same_view(left, right):
    return (cv2.absdiff(left[195:658], right[195:658]).mean(axis=2) > 42).mean() < .045


def _back_arrow(frame):
    corner = frame[:48, :58]
    return ((corner.min(axis=2) > 215).mean() > .90 and all(
        (corner[y:y+4, x:x+4].max(axis=2) < 100).mean() > .20
        for x, y in ((32, 28), (42, 16), (42, 40))))


def _same_body(left, right, old, new):
    x, y, _, _ = old
    u, v, _, _ = new
    a = left[y+80:y+169, x+24:x+262]
    b = right[v+80:v+169, u+24:u+262]
    return y == v and float(cv2.absdiff(a, b).mean()) < 16


def _merge_view(pool, excluded, seen):
    """A later sighting cannot overrule a safety veto on an overlapping page."""
    for info, card in seen:
        key = info.get("vehicle_id")
        if not key:
            continue
        if info["reason"] in {"locked_or_upgrade", "no_fuel_indicator", "higher_league",
                             "conflicting_score", "conflicting_fuel", "fuel_unverified"}:
            excluded.add(key)
            pool.pop(key, None)
        if card and key not in excluded:
            prior = pool.get(key)
            if prior and not card.same(prior):
                raise Halt("event_listing_changed")
            pool[key] = card


def _card_still_safe(frame, fresh, card):
    """Protect the small status ribbon and fuel tile that a whole-page diff may miss."""
    x, y, _, _ = card.box
    if card_warning(fresh, x, y) or card.box not in detect_cards(fresh):
        return False
    for left, top, w, h in ((6, 2, 199, 69), (10, 185, 76, 31), (86, 94, 116, 62)):
        roi = slice(y+top, y+top+h), slice(x+left, x+left+w)
        if (cv2.absdiff(frame[roi], fresh[roi]).mean(axis=2) > 40).mean() > .05:
            return False
    return True


class EventSession:
    def __init__(self, event: Event, root, *, stop_at_limit=True, allow_weak=False,
                 number_fn=read_digits):
        if not isinstance(event, Event) or type(stop_at_limit) is not bool or type(allow_weak) is not bool:
            raise ValueError("invalid event options")
        self.event = event
        self.limit = LIMITS[event] if stop_at_limit else None
        self.allow_weak = allow_weak
        self.catalog = catalog_for_events(root)
        self.number_fn = number_fn
        self.lobby = self.listing = self.car = None
        self.title = None
        self.last_score = None
        self.mode = "mp_" + event.name.lower()

    def _read(self, stage, *, frame=None):
        s = self.guard.read(stage) if frame is None else self.guard.read(stage, frame=frame)
        require_clear(s)
        if s.blue is None or s.coins is None:
            raise Halt("event_balance_unverified")
        pair = (s.blue, s.coins)
        if self.amounts and self.amounts != pair:
            raise Halt("event_balance_changed")
        self.amounts = pair
        return s

    def _digits(self, sample, roi):
        self.guard.check()
        text = self.number_fn(self.guard.context, sample.frame, roi)
        self.guard.check()
        return text

    def confirmed_loading_score(self, frame):
        """Read just the driver's framed score without the adjacent class badge."""
        self.guard.check()
        text = self.number_fn(self.guard.context, frame, (1105, 240, 80, 29))
        self.guard.check()
        return self.car.score if self.car and text in (str(self.car.score), f"{self.car.score:,}") else None

    def continue_slipstream(self, row, frame):
        """Only after a confirmed submission, never touch 'do not show again'."""
        if not row.get("start_sent") or row.get("entered") or row.get("slipstream_tip"):
            raise Halt("event_tip_unexpected")
        point = None
        for i in range(2):
            s = self.guard.read("event_tip_verify") if i else self.guard.read("event_tip", frame=frame)
            det = classify_common_popup(s.words, frame=s.frame, inspect_loading_overlay=True)
            reject_risk(s, popup=det)
            target = slipstream_start(s.frame, s.words)
            if (not det or det.kind != CommonPopupKind.GAMEPLAY_MECHANIC_TIP or not target
                    or target != det.target or (i and target != point)):
                raise Halt("event_tip_unverified")
            point = target
        self._unchanged(s.frame, [(209, 114, 273, 107), (606, 1067, 177, 77), (613, 77, 177, 68)])
        row["slipstream_tip"] = True
        self.guard.tap(point, "slipstream_tip")
        self.guard.wait(1.25)

    def promotion_reward(self, row, frame, words, det):
        """Handle only the witnessed first trial badge, award and receipt."""
        if (self.event is not Event.TRIAL or not self.lobby.unranked or not row["result_confirmed"]
                or not row["race_finished"] or row.get("event_promotion")):
            return False
        if not any(t == "晋级奖励" for t, _, _ in words_in(words, (210, 22, 408, 67), .92)):
            return False
        if det and (det.kind != CommonPopupKind.FORBIDDEN_PURCHASE
                    or det.reason != "forbidden_purchase_no_safe_dismiss"):
            return False
        first = self.guard.observe(frame, words, "event_first_league")
        target = first_league_reward(first)
        if not target:
            return False
        second = self.guard.read("event_first_league_verify")
        if first_league_reward(second) != target:
            raise Halt("event_reward_changed")
        self._unchanged(second.frame, [(22, 210, 195, 98), (256, 568, 155, 208), (620, 1028, 206, 65)])
        self.guard.tap(target, "event_first_league_reward")
        self.guard.wait(2.3)
        receipt = self.guard.read("event_first_league_receipt")
        verify_receipt(receipt)
        row["event_promotion"] = True
        return True

    def ready_to_continue(self, row, frame, words, point):
        key = settlement_button(frame, words, point)
        if not key or key == row.get("event_last_continue"):
            return False
        fresh = self.guard.capture("event_settlement_verify")
        if settlement_button(fresh, words, point) != key:
            return False
        x, y = point
        before, after = (f[y-20:y+20, x-80:x+80] for f in (frame, fresh))
        if (cv2.absdiff(before, after).mean(axis=2) > 40).mean() > .04:
            return False
        row["event_last_continue"] = key
        return True

    def _intro(self):
        first = self._read("event_entry")
        entry = locate_entry(first.words, self.event)
        if entry:
            other = self._read("event_hub_verify")
            second = locate_entry(other.words, self.event)
            if not _same_entry(entry, second):
                raise Halt("event_entry_changed")
            x, y = second.point
            self._unchanged(other.frame, [(y-17, x-68, 136, 35), (445, x-44, 88, 20)])
            self.guard.tap(second.point, "event_hub")
            self.guard.wait(2.1)
            first = self._read("event_intro")
        previous = None
        for attempt in range(5):
            if attempt:
                self.guard.wait(.23)
                first = self._read("event_intro_verify")
            lobby = read_event_lobby(first.words, first.frame, self.event)
            if lobby and (entry and (entry.title, entry.remaining) != (lobby.title, lobby.remaining)
                          or self.title and self.title != lobby.title):
                raise Halt("event_cycle_changed")
            if lobby and lobby.milestone_score is not None and _intro_button(first.frame):
                if self.last_score is not None and lobby.milestone_score < self.last_score:
                    raise Halt("event_score_regressed")
                if previous == lobby:
                    self.title = lobby.title
                    return lobby, first
                previous = lobby
            else:
                previous = None
        raise Halt("event_intro_unverified")

    def after_rejection(self):
        """Return only from the verified car list after an explicit server rejection."""
        a = self._head({}) or self._read("event_rejected")
        list_identity(a, self.event, first=True)
        b = self._read("event_rejected_verify")
        list_identity(b, self.event, first=True)
        if not (_same_view(a.frame, b.frame) and _back_arrow(a.frame) and _back_arrow(b.frame)):
            raise Halt("event_match_interrupted")
        self._unchanged(b.frame, [(0, 0, 58, 48), (70, 94, 188, 63)])
        self.guard.tap((40, 30), "event_list_back")
        self.guard.wait(2.1)
        lobby, sample = self._intro()
        if (lobby.title, lobby.league, lobby.rating, lobby.milestone_score, lobby.unranked) != (
                self.lobby.title, self.lobby.league, self.lobby.rating, self.lobby.milestone_score,
                self.lobby.unranked):
            raise Halt("match_state_changed")
        return sample

    def _page(self, first=False, sample=None):
        sample = sample or self._read("event_cards")
        list_identity(sample, self.event, first=first)
        rows = survey_page(sample, self.lobby, self.catalog, lambda r: self._digits(sample, r), self.guard.check)
        self.guard.check()
        return sample, rows

    def _slide(self, sample, direction, *, rewind=False):
        fresh = self.guard.capture("event_swipe_verify")
        if not _same_view(sample.frame, fresh) or cv2.absdiff(
                fresh[80:146, 45:1220], sample.frame[80:146, 45:1220]).mean() > 3:
            raise Halt("event_view_changed")
        start, end = (933, 470) if direction > 0 else (470, 933)
        if self.event is Event.WEEKEND:
            # Correct measured drift, keeping two full cards and a readable
            # timer at the right edge. Partial price text must still veto input.
            boxes = detect_cards(sample.frame)
            if not boxes:
                raise Halt("no_complete_cards")
            left = min(x for x, _, _, _ in boxes)
            if rewind:
                # Re-entry often centres the last used car. Move at most two
                # columns at a time until the named leading divider is visible.
                start = 155
                end = start + max(513, min(980, 188 + 2 * 463 + 19 - left))
            else:
                adjustment = max(-68, min(68, 188 - left))
                end += adjustment - direction * 19
        if not touch_swipe(self.guard.context, (start, 342), (end, 342), 410,
                           end_hold_ms=180, sleep=self.sleep):
            raise Halt("event_swipe_failed")
        self.guard.wait(.55)

    def _head(self, row):
        """An unlabelled list is never an entry point or permission to select a car."""
        if self.event is Event.TRIAL:
            return None
        sample = self._read("event_cards")
        for index in range(21):
            if list_identity(sample, self.event, first=False):
                row["event_rewind"] = index
                return sample
            if index == 20:
                break
            self._slide(sample, -1, rewind=True)
            fresh = self._read("event_rewind")
            if _same_view(sample.frame, fresh.frame):
                break
            sample = fresh
        raise Halt("event_head_unverified")

    def _survey(self, row):
        self.guard.tap((1110, 650), "intro_to_list")
        self.guard.wait(2.15)
        pool, pages, excluded = {}, [], set()
        row["event_pages"] = pages
        previous = None
        initial = self._head(row)
        for index in range(40):
            sample, seen = self._page(first=index == 0, sample=initial if index == 0 else None)
            frame = sample.frame
            boxes = [info["box"] for info, _ in seen]
            if previous is not None:
                before, old_boxes = previous
                if _same_view(before, frame):
                    if not _tail(frame, boxes):
                        raise Halt("event_list_stalled")
                    _merge_view(pool, excluded, seen)
                    break
                if not any(_same_body(before, frame, old, new) for old in old_boxes for new in boxes
                           if old[0] > new[0] + 18 and old[1] == new[1]):
                    raise Halt("event_list_gap")
            pages.append([info for info, _ in seen])
            _merge_view(pool, excluded, seen)
            if _tail(frame, boxes):
                break
            previous = (frame, boxes)
            self._slide(sample, 1)
        else:
            raise Halt("event_list_limit")
        row["event_candidates"] = len(pool)
        return sample, seen, pool

    def _inspect(self, listing, sample):
        """Only the car body is reachable. Never touch the blueprint, unlock or upgrade areas."""
        again, seen = self._page()
        same = [c for _, c in seen if c and c.same(listing) and
                abs(c.box[0] - listing.box[0]) <= 3 and c.box[1] == listing.box[1]]
        if len(same) != 1 or not _same_view(sample.frame, again.frame):
            raise Halt("event_card_changed")
        fresh = self.guard.capture("event_card_verify")
        if not _same_view(again.frame, fresh) or not _card_still_safe(again.frame, fresh, same[0]):
            raise Halt("event_view_changed")
        self.guard.tap(same[0].point, "event_car_body")
        self.guard.wait(2.05)
        self.listing = same[0]
        self.car = None
        self.detail_stars = []
        self.verify()
        return self.car

    def verify(self, stage="event_detail"):
        """Recheck without side effects, including after the shared balance checkpoint."""
        for i in range(5):
            if i:
                self.guard.wait(.25)
            sample = self._read(stage)
            car = detail_car(sample, self.listing, lambda r: self._digits(sample, r))
            if car is not None:
                if self.car and self.car != car:
                    raise Halt("event_detail_changed")
                self.car = car
                # Diagnostic only. Never apply a star floor or substitute catalog stars.
                from .mp_runtime import detail_star_check
                stars = detail_star_check(sample.frame, {})
                self.detail_stars.append((stars["lit"], stars["total"])
                                         if stars["reason"] != "stars_unverified" else None)
                return dict(title_match=True, rating=car.score, vehicle_id=car.vehicle_id, access=car.access.value,
                            fuel_cur=car.fuel, fuel_max=self.listing.capacity, touchdrive_on=True,
                            play_button_text="开始", playable=True), sample.frame, sample.words
        raise Halt("event_detail_unverified")

    def observed_stars(self):
        pair = self.detail_stars[-2:]
        valid = len(pair) == 2 and pair[0] and pair[0] == pair[1]
        lit, total = pair[0] if valid else (None, None)
        return dict(lit=lit, total=total)

    def before_start(self):
        """Never substitute list evidence for an independent final detail confirmation."""
        if not self.car or not self.listing:
            raise Halt("event_no_selection")
        for _ in range(4):
            _, frame, _ = self.verify("event_start_verify")
            fresh = self._unchanged(frame, [(107, 174, 189, 54), (111, 943, 139, 46),
                                            (644, 485, 110, 40), (610, 816, 144, 80)])
            if self._steady_start(frame, fresh):
                return
            self.guard.wait(.25)
        raise Halt("event_start_unstable")

    def _steady_start(self, frame, fresh):
        """A lime-to-white pulse can postpone input. It can never authorize a tap."""
        button = fresh[634:669, 1060:1162]
        delta = cv2.absdiff(button, frame[634:669, 1060:1162])
        if (delta.mean(axis=2) > 40).mean() <= .05:
            return True
        b, g, r = cv2.split(button)
        if ((g > 185) & (r > 145) & (b <= g)).mean() < .72:
            raise Halt("event_screen_changed")
        self._read("event_button_pulse", frame=fresh)
        return False

    def _unchanged(self, frame, boxes):
        """Last-moment pixel gate after OCR. Never issue a second tap on stale evidence."""
        fresh = self.guard.capture("event_pre_input")
        delta = cv2.absdiff(fresh, frame).mean(axis=2)
        for y, x, w, h in boxes + [(19, 494, 500, 26)]:
            if (delta[y:y+h, x:x+w] > 40).mean() > .05:
                raise Halt("event_screen_changed")
        return fresh

    def _choose(self, row):
        sample, seen, pool = self._survey(row)
        options, row["weak_fallback"] = order_eligible(pool.values(), allow_weak=self.allow_weak)
        if not options:
            raise Halt("event_no_recommended_car" if pool else "event_no_available_car")
        best = options[0]
        for attempt in range(len(row["event_pages"])+2):
            if any(info.get("vehicle_id") == best.vehicle_id and not best.same(card)
                   for info, card in seen):
                raise Halt("event_card_changed")
            current = next((c for _, c in seen if c and c.same(best)), None)
            if current:
                return self._inspect(current, sample)
            self._slide(sample, -1)
            sample, seen = self._page()
        raise Halt("event_relocation_failed")

    def prepare(self, context, row, stats, balance, log, *, capture_fn, ocr_fn, sleep=time.sleep):
        self.guard = DailyGuard(context, capture_fn, ocr_fn, sleep, None)
        self.sleep = sleep
        self.amounts = None
        self.lobby, sample = self._intro()
        row.update(mode=self.mode, lobby=self.lobby.to_dict(), player_league=self.lobby.label,
                   league=self.lobby.label, series_limit=self.limit)
        self.observe(self.lobby, stats, row)
        if balance("intro", sample.frame, sample.words):
            raise Halt("balance_decreased")
        if row.get("stop_reason"):
            return None
        if stats.balance_snapshots[-1]["blue_tokens"] != sample.blue:
            raise Halt("event_balance_unverified")
        progress = f"{self.last_score}/{self.limit}" if self.limit else str(self.last_score)
        player = ("首局未排名" if self.lobby.unranked
                  else f"{self.lobby.league or ''} 评级 {self.lobby.rating}".strip())
        log(f"{self.event.value} · {player} · 系列赛 {progress} 分，正在核对本期车池")
        for attempt in range(4):
            if attempt:
                self.guard.wait(.22)
            again = self._read("event_before_list")
            probe = read_event_lobby(again.words, again.frame, self.event)
            if not probe and not list(words_in(again.words, (1010, 625, 1220, 684), .6)):
                # The button sweep may erase its text. No action until every
                # anchor, currency and the original lobby are read together.
                continue
            if probe == self.lobby and _intro_button(again.frame):
                # The showroom moves behind the translucent event title. Match
                # the white series glyphs and the opaque countdown independently.
                fresh = self._unchanged(again.frame, [(630, 80, 670, 40), (95, 181, 121, 21)])
                old, new = (f[169:206, 68:235].min(axis=2) > 210 for f in (again.frame, fresh))
                if (old != new).mean() > .05:
                    raise Halt("event_screen_changed")
                if self._steady_start(again.frame, fresh) and _intro_button(fresh):
                    break
            if not probe or (probe.milestone_score is not None and probe != self.lobby):
                raise Halt("event_intro_changed")
        else:
            raise Halt("event_intro_changed")
        car = self._choose(row)
        log(f"本期候选 {row['event_candidates']} 辆，选择 {car.title}，剩余燃油 {car.fuel}/{self.listing.capacity}")
        return dict(status="selected_ready", league=self.lobby.label,
                    card=dict(vehicle_title=car.title, vehicle_id=car.vehicle_id, grade=car.grade, rating=car.score,
                              access=car.access.value), strength=dict(lit=None, total=None),
                    performance=dict(model=car.title, rating=car.score, max_rank=car.maximum,
                                     min_rank=1 if row["weak_fallback"] else car.maximum*9//10+1))

    def returned(self, frame, words):
        lobby = read_event_lobby(words, frame, self.event)
        return lobby if (lobby and not lobby.unranked and lobby.title == self.title
                         and lobby.milestone_score is not None) else None

    def observe(self, lobby, stats, row):
        if self.last_score is not None and lobby.milestone_score < self.last_score:
            raise Halt("event_score_regressed")
        self.last_score = lobby.milestone_score
        stats.observe_lobby(league=lobby.label, rating=lobby.rating, milestone_score=lobby.milestone_score,
                            rank_position=lobby.rank_position)
        if self.limit and self.last_score >= self.limit:
            row["stop_reason"] = f"{self.event.value}系列赛分数已达 {self.limit}"
