"""One local rotating-series session. The shared MP loop owns the sole race-start input."""
from __future__ import annotations

from dataclasses import replace
import re
import time
import unicodedata

import cv2

from .car_slots import SlotOrder, series_positions, stationary_with_wallet
from .common_popups import CommonPopupKind, classify_common_popup
from .gauntlet_guard import DailyGuard, Halt, require_clear
from .mp_control import touch_swipe
from .viewport import layout_of_frame
from .mp_event_pool import Event, order_eligible
from .mp_event_rewards import SETTLEMENT_ANCHORS, promotion_card, receipt_ready, reward_layout, settlement_button
from .mp_event_screen import (
    LIMITS, TRIAL_TIERS, _back_arrow, _intro_button, _same_body, _same_entry, _same_view, _tail,
    locate_entry, read_event_lobby, words_in,
)
from .mp_result_screen import _verified_loss_result, rating_recheck
from .mp_event_selection import (
    ListObservation, _card_still_safe, catalog_for_events, detail_car, list_identity, survey_page,
)
from .screen_evidence import merged
from .screen_risk import PRICE_OR_CONFIRMATION, risk_words
from .vehicle_screen import detect_cards


def _split_loss_hint(words, before):
    """Only permits another read, never a settlement click."""
    if type(before) is not int:
        return False
    ratings = [int(m[1].replace(",", "")) for text, _, _ in words_in(words, (155, 550, 331, 603), .90)
               if (m := re.fullmatch(r"评级分[：:]([1-4],?\d{3})", text))]
    losses = [int(m[1]) for text, _, _ in words_in(words, (317, 550, 403, 603), .60)
              if (m := re.fullmatch(r"\d?[￥¥]([1-9]\d?)", text))]
    return len(ratings) == len(losses) == 1 and ratings[0] + losses[0] == before


def _panel(frame, box, horizontal, vertical):
    y, x, w, h = box
    x, y, w, h = layout_of_frame(frame).roi_xywh_to_canvas((x, y, w, h), horizontal, v_anchor=vertical)
    return y, x, w, h


def verify_anchors(fresh, frame, boxes, settlement=None):
    if frame.shape != fresh.shape:
        raise Halt("event_screen_changed")
    delta = cv2.absdiff(fresh, frame).mean(axis=2)
    anchors = SETTLEMENT_ANCHORS[settlement] if settlement else ((19, 494, 500, 26),)
    projected = []
    for box in anchors:
        y, x, _, _ = box
        horizontal = "right" if x >= 900 else "center" if x >= 470 else "left"
        projected.append(_panel(frame, box, horizontal, "bottom" if y >= 490 else "top"))
    # OCR / card boxes are already in canvas space, only fixed panels are projected.
    for y, x, w, h in (*boxes, *projected):
        if (min(x, y) < 0 or min(w, h) <= 0 or x+w > frame.shape[1] or y+h > frame.shape[0]
                or (delta[y:y+h, x:x+w] > 40).mean() > .05):
            raise Halt("event_screen_changed")


def stop_message(status, event):
    if status.startswith(("popup:", "unexpected_popup:")) or status == "spend_or_refill_prompt":
        return "发现弹窗或费用提示，请核对页面。未自动购买或补油"
    if status in {"event_match_interrupted", "match_rejected"}:
        return f"{event.value}匹配未成功，请先核对当前页面和燃油，本次没有补发"
    if status in {"event_no_recommended_car", "event_no_available_car"}:
        return ("没有高于满改分 90% 的候选，可在本赛事打开弱车兜底"
                if status == "event_no_recommended_car" else "本期没有能核实身份、准入和燃油的车辆，请检查列表")
    if status == "event_balance_unverified":
        return "未能核实蓝币或金币余额，已停止，请检查顶部余额栏"
    if status == "blue_tokens_conflicting":
        return "同一画面读到多个蓝币数值，已停止，请核对余额"
    if status == "event_balance_changed":
        return "蓝币或金币读数前后不一致，已停止，请核对余额"
    if status in {"balance_decreased", "blue_tokens_decreased"}:
        return "蓝币读数下降，已停止，请核对余额和消费记录"
    if status in {"event_intro_unverified", "event_entry_changed", "event_intro_changed", "event_cycle_changed"}:
        return f"请确认{event.value}仍开放，停在多人主页或该赛事介绍页再运行"
    if status == "event_score_regressed":
        return "系列赛分数回退，请检查账号或赛事周期"
    if status.startswith("event_") or status in {"wrong_event_list", "no_complete_cards"}:
        return f"{event.value}画面未能核实，请先检查车辆与本局状态（{status}）"
    return None


def read_digits(ctx, frame, roi):
    from .device_port import AndroidContextBridge, DevicePort

    if isinstance(ctx, (AndroidContextBridge, DevicePort)):
        port = ctx.port if isinstance(ctx, AndroidContextBridge) else ctx
        rows = port.ocr(frame, roi)
        values = [unicodedata.normalize("NFKC", r["text"]).strip() for r in rows
                  if r.get("confidence", 0) >= .85]
        return values[0] if len(values) == 1 else None
    from maa.pipeline import JOCR, JRecognitionType

    result = ctx.run_recognition_direct(JRecognitionType.OCR, JOCR(roi=roi, only_rec=True), frame)
    values = [unicodedata.normalize("NFKC", r.text).strip() for r in result.all_results
              if r.score >= .85] if result else []
    return values[0] if len(values) == 1 else None


def _merge_view(pool, excluded, seen):
    """A later sighting cannot overrule a safety veto on an overlapping page."""
    for info, card in seen:
        key = info.get("vehicle_id")
        if not key:
            continue
        if info["reason"] in {"locked_or_upgrade", "no_fuel_indicator", "higher_league",
                             "conflicting_score", "conflicting_fuel", "fuel_unverified", "league_unverified"}:
            excluded.add(key)
            pool.pop(key, None)
        if card and key not in excluded:
            prior = pool.get(key)
            if prior and not card.same(prior):
                raise Halt("event_listing_changed")
            pool[key] = card


class EventSession:
    def __init__(self, event: Event, root, *, stop_at_limit=True, allow_weak=False,
                 number_fn=read_digits):
        if not isinstance(event, Event) or type(stop_at_limit) is not bool or type(allow_weak) is not bool:
            raise ValueError("invalid event options")
        self.event = event
        self.limit = LIMITS[event] if stop_at_limit else None
        self.allow_weak = allow_weak
        self.idle_recovery = False
        self.catalog = catalog_for_events(root)
        self.slot_root, self.car_slots = root, {}
        self.number_fn = number_fn
        self.lobby = self.listing = self.car = None
        self.title = None
        self.last_score = None
        self.mode = "mp_" + event.name.lower()
        self.observations = []
        self.amounts = None

    def _note(self, stage, **facts):
        if len(self.observations) < 24:
            self.observations.append(dict(at=stage, **facts))

    def _read(self, stage, *, frame=None):
        s = self.guard.read(stage) if frame is None else self.guard.read(stage, frame=frame)
        return self._checked(s)

    def _checked(self, s):
        require_clear(s)
        self._balances(s)
        return s

    def _balances(self, s):
        if s.blue is None or s.coins is None:
            raise Halt("event_balance_unverified")
        pair = (s.blue, s.coins)
        if self.amounts and self.amounts != pair:
            raise Halt("event_balance_changed")
        self.amounts = pair

    def _list_sample(self, stage):
        def snapshot(sample):
            if PRICE_OR_CONFIRMATION.search(merged(sample.words)):
                raise Halt("spend_or_refill_prompt")
            return replace(sample, frame=sample.frame.copy())

        sample = snapshot(self.guard.read(stage))
        pending = ListObservation.unresolved(sample, self.event)
        if not pending:
            return self._checked(sample)
        # Ambiguous artwork can request observations only. Neither the original
        # words nor the frame may be used by a selector, swipe or tap.
        self._balances(sample)
        self._note(stage, uncertain_artwork=pending.emblem, confidence=pending.confidence)
        for _ in range(2):
            self.guard.wait(.25)
            current = snapshot(self._read(stage + "_verify"))
            list_identity(current, self.event, first=False)
            if not pending.same_artwork(sample.frame, current.frame):
                raise Halt("event_view_changed")
        return current

    def _region(self, sample, roi):
        self.guard.check()
        words = list(self.guard.ocr_fn(self.guard.context, sample.frame, roi))
        self.guard.check()
        if risk_words(words):
            raise Halt("event_region_risk")
        return words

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

    def promotion_reward(self, row, frame, words, det):
        """A promotion must follow a confirmed race and advance to the next trial league."""
        if (self.event is not Event.TRIAL or not row["result_confirmed"] or not row["race_finished"]
                or row.get("event_promotion") or not self.lobby):
            return False
        if not any(t == "晋级奖励" for t, _, _ in words_in(words, (210, 22, 408, 67), .92)):
            return False
        if det:
            if (det.kind != CommonPopupKind.FORBIDDEN_PURCHASE or det.target is not None
                    or det.reason != "forbidden_purchase_no_safe_dismiss" or not det.currency_verdict):
                return False
            proof = det.currency_verdict.evidence
            if (proof.get("matched_keywords") != ["蓝币"] or any(proof.get(key) for key in (
                    "visual_hit", "right_blue_token_hit", "has_currency_symbol", "left_is_cancel",
                    "right_looks_like_price"))):
                return False
        first = self.guard.observe(frame, words, "event_promotion")
        reward = promotion_card(first)
        if not reward:
            return False
        before = self.lobby.league
        prior = -1 if self.lobby.unranked else TRIAL_TIERS.index(before) if before in TRIAL_TIERS else None
        if prior is None or TRIAL_TIERS.index(reward.league) != prior + 1:
            raise Halt("event_reward_league_changed")
        second = self.guard.read("event_promotion_verify")
        if promotion_card(second) != reward:
            raise Halt("event_reward_changed")
        self._unchanged(second.frame, [(22, 60, 548, 172), (256, 568, 155, 208), (620, 1028, 206, 65)])
        self.guard.tap(reward.target, "event_promotion_reward")
        for delay in (2.3, .45, .45, .45):
            self.guard.wait(delay)
            receipt = self.guard.read("event_promotion_receipt")
            if receipt_ready(receipt, reward.amount):
                break
        else:
            raise Halt("event_reward_receipt_missing")
        row["event_promotion"] = dict(league=reward.league, blue_tokens=reward.amount)
        return True

    def ready_to_continue(self, row, frame, words, point):
        key = settlement_button(frame, words, point)
        if not key:
            return False
        layout = reward_layout(words)
        if key == row.get("event_last_continue"):
            previous = row.get("event_last_layout")
            if not previous or not layout or len(previous) == len(layout):
                return False
        sample = self.guard.read("event_settlement_verify")
        fresh = sample.frame
        det = classify_common_popup(sample.words, frame=fresh, allow_settlement=True)
        if key == "standings" and row.get("result_confirmed") and rating_recheck(row, fresh, sample.words, det):
            return False  # Discard both frames. A new pair must pass the full guard.
        if det and det.reason == "reward_spend_overlay" and key == "standings" and row.get("result_confirmed"):
            before = row["lobby"]["rating"]
            left = _verified_loss_result(frame, words, before, repeat=True)
            right = _verified_loss_result(fresh, sample.words, before, repeat=True)
            if left and right and left[1:] == right[1:]:
                det = right[0]
            elif (not row.get("event_standings_resampled") and _split_loss_hint(sample.words, before)
                  and settlement_button(fresh, sample.words, point) == "standings"):
                # A pulsing red loss arrow can split into a separate OCR price.
                # Discard the pair without tapping. The next pair must pass all checks.
                row["event_standings_resampled"] = True
                self.guard.wait(.25)
                return False
        if det and det.kind != CommonPopupKind.SETTLEMENT_CONTINUE:
            raise Halt("event_settlement_changed")
        if (not det or det.target != point or settlement_button(fresh, sample.words, point) != key
                or reward_layout(sample.words) != layout):
            return False
        x, y = point
        before, after = (f[y-20:y+20, x-80:x+80] for f in (frame, fresh))
        if (cv2.absdiff(before, after).mean(axis=2) > 40).mean() > .04:
            return False
        self._unchanged(fresh, [(y-20, x-80, 160, 40)], settlement=key)
        row.update(event_last_continue=key, event_last_layout=layout)
        return True

    def _entry_read(self, stage):
        # During the transition the top bar may appear later than the event title.
        for attempt in range(4):
            if attempt:
                self.guard.wait(.35)
            sample = self.guard.read(stage)
            require_clear(sample)
            if self.amounts and any(v is not None and v != old
                                    for v, old in zip((sample.blue, sample.coins), self.amounts)):
                raise Halt("event_balance_changed")
            if sample.blue is not None and sample.coins is not None:
                self._balances(sample)
                return sample
        raise Halt("event_balance_unverified")

    def inspect_intro(self, guard, wallet):
        """Read the selected series from its hub card. Never enter the car list."""
        self.guard, self.amounts = guard, wallet
        return self._intro(require_hub=True)[0]

    def _intro(self, *, allow_hub=True, require_hub=False):
        first = self._entry_read("event_entry")
        entry = locate_entry(first.words, self.event, frame=first.frame)
        if (entry and not allow_hub) or (require_hub and not entry):
            raise Halt("event_state_changed")
        if entry:
            other = self._entry_read("event_hub_verify")
            second = locate_entry(other.words, self.event, frame=other.frame)
            if not _same_entry(entry, second):
                raise Halt("event_entry_changed")
            self._unchanged(other.frame, second.panels)
            self.guard.tap(second.point, "event_hub")
            self.guard.wait(2.1)
            first = self._entry_read("event_intro")
        previous = None
        for attempt in range(10 if self.idle_recovery else 5):
            if attempt:
                self.guard.wait(.23 if attempt < 5 else 1.)
                first = self._entry_read("event_intro_verify")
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

    def _leave_car_list(self, *, rejected, expected_blue=None):
        """A return needs stable list identity and Back, never a position or a swipe."""
        delays = (0., 0., .3, .45, .6) if rejected else (0., .3, .3, .3, .3)
        failure = "event_match_interrupted" if rejected else "milestone_return_unverified"
        previous = None
        for delay in delays:
            if delay:
                self.guard.wait(delay)
            stage = "empty_list"
            if rejected:
                stage = "event_rejected" if previous is None else "event_rejected_verify"
            sample = self._list_sample(stage)
            if not rejected and sample.blue != expected_blue:
                raise Halt("event_balance_changed")
            list_identity(sample, self.event, first=rejected)
            if (previous is not None and _same_view(previous.frame, sample.frame)
                    and _back_arrow(previous.frame) and _back_arrow(sample.frame)):
                fresh = self._unchanged(sample.frame, [(0, 0, 58, 52), (70, 94, 188, 63)])
                if not _back_arrow(fresh) or not stationary_with_wallet(sample.frame, fresh):
                    raise Halt(failure)
                self.guard.tap(layout_of_frame(fresh).point_to_canvas((40, 30), "left"), "event_list_back" if rejected else "empty_list_back")
                self.guard.wait(2.1)
                return
            previous = sample
        raise Halt(failure)

    def back_from_empty_list(self, *, expected_blue):
        self._leave_car_list(rejected=False, expected_blue=expected_blue)

    def after_rejection(self):
        """Return only from the verified car list after an explicit server rejection."""
        self._leave_car_list(rejected=True)
        lobby, sample = self._intro()
        if (lobby.title, lobby.league, lobby.rating, lobby.milestone_score, lobby.unranked) != (
                self.lobby.title, self.lobby.league, self.lobby.rating, self.lobby.milestone_score,
                self.lobby.unranked):
            raise Halt("match_state_changed")
        return sample

    def _page(self, first=False, sample=None):
        sample = sample or self._list_sample("event_cards")
        list_identity(sample, self.event, first=first)
        rows = survey_page(sample, self.lobby, self.catalog, lambda r: self._digits(sample, r),
                           self.guard.check, reread=lambda r: self._region(sample, r))
        self.guard.check()
        return sample, rows

    def _slide(self, sample, direction, *, rewind=False):
        fresh = self.guard.capture("event_swipe_verify")
        if not _same_view(sample.frame, fresh) or not stationary_with_wallet(sample.frame, fresh) or cv2.absdiff(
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
        layout = layout_of_frame(fresh)
        begin = layout.point_to_canvas((start, 342), "center", v_anchor="center")
        finish = layout.point_to_canvas((end, 342), "center", v_anchor="center")
        if not touch_swipe(self.guard.context, begin, finish, 410,
                           end_hold_ms=180, sleep=self.sleep):
            raise Halt("event_swipe_failed")
        self.guard.wait(.55)

    def _head(self, row):
        """An unlabelled list is never an entry point or permission to select a car."""
        from .garage_reset import seek_origin
        from .mp_event_selection import series_origin
        numbered = isinstance(self.car_slots, SlotOrder)

        def origin(sample):
            return series_origin(sample, self.event, numbered=numbered,
                                 reread=lambda rect: self._region(sample, rect))

        def rewind(sample, attempt):
            self._slide(sample, -1, rewind=True)
            fresh = self._list_sample("event_rewind")
            if _same_view(sample.frame, fresh.frame) and not origin(fresh):
                raise Halt("event_head_unverified")
            return fresh

        result = seek_origin(self._list_sample("event_cards"), at_origin=origin,
                             observe=lambda: self._list_sample("event_head_verify"), rewind=rewind,
                             same=lambda a, b: (_same_view(a.frame, b.frame) and (
                                 not numbered or detect_cards(a.frame) == detect_cards(b.frame))),
                             limit=6 if self.event is Event.TRIAL else 20)
        if not result:
            raise Halt("event_head_unverified")
        sample, row["event_rewind"] = result
        return sample

    def _survey(self, row):
        layout = layout_of_frame(getattr(self.guard, "frame", None))
        self.guard.tap(layout.point_to_canvas((1110, 650), "right", v_anchor="bottom"), "intro_to_list")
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
            if isinstance(self.car_slots, SlotOrder):
                # No need to enumerate the rest of the pool when the first
                # explicit slot is already proven and passes the performance gate.
                positions = series_positions(pages, self.event is Event.TRIAL)
                if not positions:
                    raise Halt("event_positions_unverified")
                if (max(positions.values()) >= max(self.car_slots)
                        or any(positions.get(car.vehicle_id) == self.car_slots[0]
                               and car.score*10 > car.maximum*9 for car in pool.values())):
                    break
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
        if (not _same_view(again.frame, fresh) or not stationary_with_wallet(again.frame, fresh)
                or not _card_still_safe(again.frame, fresh, same[0])):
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
        from .button_frames import retry_delay
        for i in range(5):
            if i:
                self.guard.wait(retry_delay(i-1))
            sample = self._read(stage)
            proof = {}
            try:
                car = detail_car(sample, self.listing, lambda r: self._digits(sample, r),
                                 catalog=self.catalog, reread=lambda r: self._region(sample, r),
                                 evidence=proof)
            finally:
                self._note(stage, detail=proof)
            if car is not None:
                if self.car and self.car != car:
                    raise Halt("event_detail_changed")
                self.car = car
                # Diagnostic only. Never apply a star floor or substitute catalog stars.
                from .mp_detail_match import detail_star_check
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
            fresh = self._unchanged(frame, [
                _panel(frame, (107, 174, 189, 54), "left", "top"),
                _panel(frame, (111, 943, 139, 46), "right", "top"),
                _panel(frame, (644, 485, 110, 40), "center", "bottom"),
                _panel(frame, (610, 816, 144, 80), "right", "bottom")])
            if self._steady_start(frame, fresh):
                return
            self.guard.wait(.25)
        raise Halt("event_start_unstable")

    def _steady_start(self, frame, fresh):
        """A lime-to-white pulse can postpone input. It can never authorize a tap."""
        if fresh.shape != frame.shape:
            raise Halt("event_screen_changed")
        y, x, w, h = _panel(frame, (634, 1060, 102, 35), "right", "bottom")
        button = fresh[y:y+h, x:x+w]
        delta = cv2.absdiff(button, frame[y:y+h, x:x+w])
        if (delta.mean(axis=2) > 40).mean() <= .05:
            return True
        b, g, r = cv2.split(button)
        if ((g > 185) & (r > 145) & (b <= g)).mean() < .72:
            raise Halt("event_screen_changed")
        self._read("event_button_pulse", frame=fresh)
        return False

    def _unchanged(self, frame, boxes, *, settlement=None):
        """Last-moment pixel gate after OCR. Never issue a second tap on stale evidence."""
        fresh = self.guard.capture("event_pre_input")
        verify_anchors(fresh, frame, boxes, settlement)
        return fresh

    def _choose(self, row):
        sample, seen, pool = self._survey(row)
        from .car_slots import series_fallback
        direct = isinstance(self.car_slots, SlotOrder)
        trial = self.event is Event.TRIAL
        if direct:
            positions = series_positions(row["event_pages"], trial)
            if not positions:
                raise Halt("event_positions_unverified")
            pool = {k: car for k, car in pool.items() if positions.get(car.vehicle_id) in self.car_slots}
        options, row["weak_fallback"] = order_eligible(pool.values(), allow_weak=self.allow_weak)
        if not options:
            raise Halt("event_no_recommended_car" if pool else "event_no_available_car")
        best = options[0]
        if direct or row["weak_fallback"] and self.car_slots:
            selected = series_fallback(options, self.car_slots, row["event_pages"], trial)
            if direct and not selected:
                raise Halt("event_no_available_car")
            if selected:
                best, ordinal = selected
                row["car_slot"] = dict(ordinal=ordinal, model=best.title)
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
        from .car_slots import interface_slots, read_slots, LeagueOrders
        slots = interface_slots(context, scope=self.event.name.lower())
        self.guard = DailyGuard(context, capture_fn, ocr_fn, sleep, None)
        self.sleep = sleep
        self.amounts = None
        self.observations = row["event_observations"] = []
        self.lobby, sample = self._intro()
        if slots is None:
            key = "trial." + (self.lobby.league or "未排名") if self.event is Event.TRIAL else "weekend"
            slots = read_slots(self.slot_root, key)
        if isinstance(slots, LeagueOrders):
            slots = slots.get(self.lobby.league, {}) if self.event is Event.TRIAL else {}
        self.car_slots = slots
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
                fresh = self._unchanged(again.frame, [
                    _panel(again.frame, (630, 80, 670, 40), "left", "bottom"),
                    _panel(again.frame, (95, 181, 121, 21), "left", "top")])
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
