"""One local rotating-series session. The shared MP loop owns the sole race-start input."""
from __future__ import annotations

from dataclasses import replace
import re
import time
import unicodedata

import cv2
import numpy as np

from .car_slots import (LeagueOrders, SlotOrder, interface_slots, read_slots, series_fallback,
                        series_positions, stationary_with_wallet)
from .common_popups import CommonPopupKind, classify_common_popup, navigation_wait, recheck_hub
from .gauntlet_guard import DailyGuard, Halt, require_clear
from .mp_control import touch_swipe
from .mp_classic_screen import MP_DETAIL_PLAY_BTN_ROI_720P, _lime_pixel_fraction, read_mp_lobby_status
from .viewport import action_layout, capture_overlay, layout_of_frame, snapshot_canvas
from .vision import changed_fraction, control_pixels
from .mp_event_pool import Event, order_eligible
from .mp_event_rewards import (SETTLEMENT_ANCHORS, promotion_card, ranked_trial_receipt, receipt_ready,
                               reward_layout, settlement_button, token_receipt,
                               trial_coin_target, _classic_receipt_page, _promotion_proof, stable_trade_strips)
from .mp_event_screen import (LIMITS, TRIAL_TIERS, _back_arrow, _intro_button, _same_body, _same_entry,
                              _same_view, _tail, locate_entry, read_event_lobby, words_in)
from .mp_result_screen import _verified_loss_result, rating_recheck
from .mp_event_selection import (ListObservation, _card_still_safe, catalog_for_events, detail_car,
                                 list_identity, survey_page, series_origin)
from .screen_evidence import merged, Evidence
from .screen_risk import PRICE_OR_CONFIRMATION, risk_words, spend_text, store_grid
from .vehicle_screen import detect_cards


def _split_loss_hint(words, before, *, frame=None):
    """Only permits another read, never a settlement click."""
    if type(before) is not int:
        return False
    bounds = layout_of_frame(frame).bounds_ltrb_to_canvas
    rating = bounds((155, 550, 331, 603), "left", v_anchor="bottom")
    loss = bounds((317, 550, 403, 603), "left", v_anchor="bottom")
    ratings = [int(m[1].replace(",", "")) for text, _, _ in words_in(words, rating, .90, frame=frame)
               if (m := re.fullmatch(r"评级分[：:]([1-4],?\d{3})", text))]
    losses = [int(m[1]) for text, _, _ in words_in(words, loss, .60, frame=frame)
              if (m := re.fullmatch(r"\d?[￥¥]([1-9]\d?)", text))]
    return len(ratings) == len(losses) == 1 and ratings[0] + losses[0] == before


def reread_classic_league(capture, read, sleep, stopping, root):
    previous = None
    for _ in range(8):
        sleep(.25)
        if stopping():
            break
        frame = capture()
        rows = read(frame)
        lobby = read_mp_lobby_status(rows, frame=frame, bundle_root=root)
        if lobby.on_intro_screen and lobby.league is not None and not classify_common_popup(rows, frame=frame):
            if previous == (lobby.league, lobby.rating):
                return lobby.league
            previous = (lobby.league, lobby.rating)
        else:
            previous = None
    return None


def _panel(frame, box, horizontal, vertical):
    y, x, w, h = box
    x, y, w, h = layout_of_frame(frame).roi_xywh_to_canvas((x, y, w, h), horizontal, v_anchor=vertical)
    return y, x, w, h


def _snapshot(frame):
    """Keep pixels, insets and overlay from this observation across controller captures."""
    saved = snapshot_canvas(frame)
    if saved is None:
        raise Halt("event_screen_changed")
    return saved


def _anchor_samples(frame, boxes, settlement):
    layout = action_layout(frame)
    if layout is None:
        raise Halt("event_screen_changed")
    samples = []
    anchors = SETTLEMENT_ANCHORS[settlement] if settlement else ((19, 494, 500, 26),)
    projected = []
    for box in anchors:
        y, x, _, _ = box
        horizontal = "right" if x >= 900 else "center" if x >= 470 else "left"
        projected.append(_panel(frame, box, horizontal, "bottom" if y >= 490 else "top"))
    # OCR / card boxes are already in canvas space, only fixed panels are projected.
    for y, x, w, h in (*boxes, *projected):
        if min(x, y) < 0 or min(w, h) <= 0 or x+w > frame.shape[1] or y+h > frame.shape[0]:
            raise Halt("event_screen_changed")
        samples.append((x, y, frame[y:y+h, x:x+w].copy()))
    return layout, samples


def _compare_anchors(fresh, evidence):
    layout, samples = evidence
    if action_layout(fresh) != layout:
        raise Halt("event_screen_changed")
    for x, y, previous in samples:
        h, w = previous.shape[:2]
        if changed_fraction(fresh[y:y+h, x:x+w], previous) > .05:
            raise Halt("event_screen_changed")


def verify_anchors(fresh, frame, boxes, settlement=None):
    _compare_anchors(fresh, _anchor_samples(frame, boxes, settlement))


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
    from .selection_runtime import read_ocr_region
    rows = read_ocr_region(ctx, frame, roi, only_rec=True)
    if len(rows) != 1 or rows[0]["confidence"] < .85:
        return None
    return unicodedata.normalize("NFKC", rows[0]["text"]).strip() or None


def _merge_view(pool, excluded, seen, pending=None):
    """A later sighting cannot overrule a safety veto on an overlapping page."""
    for info, card in seen:
        key = info.get("vehicle_id")
        if not key:
            continue
        missing = info["reason"] == "league_unverified" and info.get("shield_missing") is True
        if pending is not None and (missing or card):
            state = (info["score"], tuple(info["fuel"]), info["fixed"])
            if pending.setdefault(key, state) != state:
                raise Halt("event_listing_changed")
        if pending is not None and missing:
            # An overlapping page must prove the car again.
            pool.pop(key, None)
            continue
        if info.get("shield_missing") or info["reason"] in {
                "locked_or_upgrade", "no_fuel_indicator", "higher_league",
                "conflicting_score", "conflicting_fuel", "fuel_unverified", "league_unverified"}:
            excluded.add(key)
            pool.pop(key, None)
        if card and key not in excluded:
            prior = pool.get(key)
            if prior and not card.same(prior):
                raise Halt("event_listing_changed")
            pool[key] = card


class EventSession:
    def __init__(self, event: Event, root, *, stop_at_limit=True, allow_weak=False, number_fn=read_digits):
        if not isinstance(event, Event) or type(stop_at_limit) is not bool or type(allow_weak) is not bool:
            raise ValueError("invalid event options")
        self.event, self.allow_weak, self.number_fn = event, allow_weak, number_fn
        self.limit = LIMITS[event] if stop_at_limit else None
        self.idle_recovery = False
        self.catalog = catalog_for_events(root)
        self.slot_root, self.car_slots = root, {}
        self.lobby = self.listing = self.car = self._detail = None
        self.title = self.last_score = None
        self.mode = "mp_" + event.name.lower()
        self.observations, self.amounts = [], None

    def _note(self, stage, **facts):
        if len(self.observations) < 24:
            self.observations.append(dict(at=stage, **facts))

    @staticmethod
    def _identical(saved, fresh):
        layout = action_layout(saved)
        return (layout is not None and layout == action_layout(fresh)
                and capture_overlay(saved) == capture_overlay(fresh) and np.array_equal(saved, fresh))

    def _read(self, stage, *, frame=None, prior=None):
        frame = self.guard.capture(stage) if prior is not None else frame
        if prior is not None and self._identical(prior.frame, frame):
            s = self.guard.observe(frame, prior.words, stage)
        else:
            s = self.guard.read(stage) if frame is None else self.guard.read(stage, frame=frame)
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

    def _list_sample(self, stage, frame=None):
        def snapshot(sample):
            if PRICE_OR_CONFIRMATION.search(merged(sample.words)):
                raise Halt("spend_or_refill_prompt")
            return replace(sample, frame=_snapshot(sample.frame))

        sample = snapshot(self.guard.read(stage) if frame is None else self.guard.read(stage, frame=frame))
        pending = ListObservation.unresolved(sample, self.event)
        if not pending:
            require_clear(sample)
            self._balances(sample)
            return sample
        # Ambiguous artwork only permits fresh observations.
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

    def _shield_line(self, sample, roi):
        from .selection_runtime import read_ocr_region
        self.guard.check()
        lines = read_ocr_region(self.guard.context, sample.frame, roi, only_rec=True)
        self.guard.check()
        return lines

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

    def _promotion_pair(self, first, layout, prior, *, after_preview=False):
        """Discard incomplete observations without losing the tier or amount."""
        pending = identity = None
        storage = getattr(self.guard.context, "storage", None)
        for index in range(6):
            sample = first if not index else self.guard.read("event_promotion_verify")
            if action_layout(sample.frame) != layout:
                raise Halt("event_reward_changed")
            weak = []
            reward = promotion_card(sample, crest_noise=weak, images=getattr(storage, "image_root", None),
                                    revealing=weak if after_preview else None)
            current = (reward.league, reward.amount) if reward else weak[0] if weak else None
            if identity is not None and current != identity:
                raise Halt("event_reward_changed")
            if current and (prior is None or TRIAL_TIERS.index(current[0]) != prior + 1):
                raise Halt("event_reward_league_changed")
            identity = current
            if weak:
                pending = None
                self.guard.wait(.31)
                continue
            if reward is None:
                if not index:
                    return None
                raise Halt("event_reward_changed")
            if pending:
                if reward != pending:
                    raise Halt("event_reward_changed")
                return reward, sample
            pending = reward
        raise Halt("event_reward_changed")

    def promotion_reward(self, row, frame, words, det, *, allow_skip=True):
        """A promotion must follow a confirmed race and advance to the next trial league."""
        if (self.event is not Event.TRIAL or not row["result_confirmed"] or not row["race_finished"]
                or row.get("event_promotion") or not self.lobby):
            return False
        layout = action_layout(frame)
        if layout is None:
            return False
        title = layout.bounds_ltrb_to_canvas((210, 22, 408, 67), "left", v_anchor="top")
        if not any(t == "晋级奖励" for t, _, _ in words_in(words, title, .92, frame=frame)):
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
        before = self.lobby.league
        prior = -1 if self.lobby.unranked else TRIAL_TIERS.index(before) if before in TRIAL_TIERS else None
        after_preview = ranked_trial_receipt(row)
        if after_preview and (self.lobby.unranked or before != row["player_league"]
                              or self.lobby.rating != row["lobby"]["rating"]):
            raise Halt("event_reward_league_changed")
        verified = self._promotion_pair(first, layout, prior, after_preview=after_preview)
        if not verified:
            return False
        reward, second = verified
        self._unchanged(second.frame, [_panel(second.frame, (22, 60, 548, 172), "left", "top"),
                                      _panel(second.frame, (256, 568, 155, 208), "center", "center"),
                                      _panel(second.frame, (620, 1028, 206, 65), "right", "bottom")])
        self.guard.tap(reward.target, "event_promotion_reward")
        self._await_promotion_receipt(row, reward.amount, layout, allow_skip=allow_skip)
        row["event_promotion"] = dict(league=reward.league, blue_tokens=reward.amount)
        return True

    def _await_promotion_receipt(self, row, amount, layout, *, allow_skip=True):
        """The lobby can be visible for several seconds before the actual receipt."""
        from .currency_guard import is_forbidden_purchase_visual
        from .reward_controls import EarnedReveal

        reveal, deadline, delay = EarnedReveal(), time.monotonic() + 10, .65
        for index in range(36):
            self.guard.wait(delay)
            sample = self.guard.read("event_promotion_receipt")
            frame, words = sample.frame, sample.words
            if (time.monotonic() >= deadline or action_layout(frame) != layout
                    or risk_words(words) not in ((), ("蓝币",))
                    or PRICE_OR_CONFIRMATION.search(spend_text(words, frame=frame))
                    or is_forbidden_purchase_visual(frame) or store_grid(words, frame=frame)):
                raise Halt("event_reward_receipt_missing")
            text = merged(words)
            opening = "点击任意位置跳过" in text
            delay = .065 if opening else .24
            if not opening and "继续" not in text:
                continue
            ready, other = token_receipt(sample, amount, wait_for_art=opening)
            if ready:
                return
            if other and allow_skip:
                point = reveal.observe(index, frame, other,
                                       capture=lambda: self.guard.capture("event_promotion_skip_check"))
                if point:
                    self.guard.tap(point, "event_promotion_skip")
                    row["animation_skips"] = row.get("animation_skips", 0) + 1
        raise Halt("event_reward_receipt_missing")

    def advance_promotion_receipt(self, row, frame, words, det):
        """Only the exact token receipt, then an optional separate coin card."""

        award = row.get("event_promotion")
        if (not award or self.event is not Event.TRIAL or not det
                or det.kind != CommonPopupKind.SETTLEMENT_CONTINUE
                or det.reason != "settlement_congrats_free_rewards" or not det.target):
            return None
        if row.get("trial_coins"):
            raise Halt("event_reward_changed")
        if row.get("trial_token_closed"):
            proof = trial_coin_target(self.guard.context, row, frame, words, det,
                                      capture_fn=lambda _: self.guard.capture("event_coins_verify"),
                                      ocr_fn=self.guard.ocr_fn, sleep=self.guard.wait)
            if not proof:
                raise Halt("event_reward_changed")
            target, amount = proof
            self.guard.tap(target, "event_promotion_coins")
            row["trial_coins"] = amount
            return "coins"
        sample = self.guard.observe(frame, words, "event_promotion_receipt")
        if not receipt_ready(sample, award["blue_tokens"]):
            return "waiting"
        if not self.ready_to_continue(row, frame, words, det.target):
            return "waiting"
        self.guard.tap(det.target, "event_reward_onward")
        row["trial_token_closed"] = True
        self.guard.wait(1.2)
        return "tokens"

    def _part_showcase_key(self, row, image, labels, point):
        """Allow passive '升级' or verified red-trade-coin pills ONLY on earned free reward showcases."""
        if not row.get("result_confirmed"):
            return None, None
        rows = Evidence.for_frame(labels, image)
        if "你获得了这些奖励" not in rows.all_text:
            return None, None
        if "升级" in rows.all_text or "交易价格" in rows.all_text:
            if not _promotion_proof(row) or row.get("purchase_guard"):
                return None, None
            det = classify_common_popup(labels, frame=image, allow_settlement=True)
            storage = getattr(self.guard.context, "storage", None)
            if storage is None:
                from .device_port import StoragePaths
                storage = StoragePaths.desktop(self.slot_root)
            checked = _classic_receipt_page(image, labels, det, storage=storage, carousel=True)
            if checked and checked[0] == point:
                proof = checked[1]
                if "升级" in rows.all_text:
                    if isinstance(proof, str) and proof.startswith("parts:"):
                        return "showcase", proof
                elif isinstance(proof, tuple) and proof:
                    return "showcase", proof
        return None, None

    def ready_to_continue(self, row, frame, words, point):
        # The generic price guard must reject even a passive trade caption.
        # Prove the entire earned receipt first. Any unproved price still halts.
        key, part_proof = self._part_showcase_key(row, frame, words, point)
        if not key:
            key = settlement_button(frame, words, point)
        if not key:
            return False
        layout = (part_proof,) if part_proof else reward_layout(words, frame=frame)
        if key == row.get("event_last_continue"):
            previous = row.get("event_last_layout")
            if not previous or not layout or len(previous) == len(layout):
                return False
        frame = _snapshot(frame)
        sample = self.guard.read("event_settlement_verify")
        fresh = sample.frame
        if action_layout(fresh) != action_layout(frame):
            raise Halt("event_settlement_changed")
        det = classify_common_popup(sample.words, frame=fresh, allow_settlement=True)
        if key == "standings" and row.get("result_confirmed") and rating_recheck(row, fresh, sample.words, det):
            return False  # Discard both frames. A new pair must pass the full guard.
        if det and det.reason == "reward_spend_overlay" and key == "standings" and row.get("result_confirmed"):
            before = row["lobby"]["rating"]
            left = _verified_loss_result(frame, words, before, repeat=True)
            right = _verified_loss_result(fresh, sample.words, before, repeat=True)
            if left and right and left[1:] == right[1:]:
                det = right[0]
            elif (not row.get("event_standings_resampled") and _split_loss_hint(sample.words, before, frame=fresh)
                  and settlement_button(fresh, sample.words, point) == "standings"):
                # A pulsing red loss arrow can split into a separate OCR price.
                # Discard the pair without tapping. The next pair must pass all checks.
                row["event_standings_resampled"] = True
                self.guard.wait(.25)
                return False
        if det and det.kind != CommonPopupKind.SETTLEMENT_CONTINUE:
            raise Halt("event_settlement_changed")
        if part_proof:
            fresh_key, fresh_parts = self._part_showcase_key(row, fresh, sample.words, point)
            fresh_layout = (fresh_parts,) if fresh_parts else ()
        else:
            fresh_key = settlement_button(fresh, sample.words, point)
            fresh_layout = reward_layout(sample.words, frame=fresh)
        if not det or det.target != point or fresh_key != key or fresh_layout != layout:
            return False
        x, y = point
        before, after = (f[y-20:y+20, x-80:x+80] for f in (frame, fresh))
        if changed_fraction(before, after) > .04:
            return False
        if part_proof:
            fresh = _snapshot(fresh)
        last = self._unchanged(fresh, [(y-20, x-80, 160, 40)], settlement=key)
        if isinstance(part_proof, tuple):
            if not stable_trade_strips((frame, fresh, last), part_proof):
                raise Halt("event_settlement_changed")
        elif part_proof:
            # A new card or a purchase panel can leave the header and footer
            # intact. Verify the entire earned page again on the final frame.
            proof = self.guard.read("event_part_verify", frame=last)
            if self._part_showcase_key(row, last, proof.words, point) != (key, part_proof):
                raise Halt("event_settlement_changed")
        row.update(event_last_continue=key, event_last_layout=layout)
        return True

    def _transition(self, ready):
        # Motion probes never authorize input. The next read runs the full guard.
        for _ in range(12):
            self.guard.wait(.17)
            frame = self.guard.capture("event_transition")
            if layout := action_layout(frame):
                if ready is None:
                    x,y,w,h = layout.roi_xywh_to_canvas(MP_DETAIL_PLAY_BTN_ROI_720P, "right", v_anchor="bottom")
                    if _lime_pixel_fraction(frame[y:y+h,x:x+w]) >= .45 and not _intro_button(frame):
                        break
                elif ready(frame):
                    break

    def _entry_read(self, stage):
        for attempt in range(4):
            if attempt:
                self.guard.wait(.35)
            sample = self.guard.read(stage)
            if stage in ("event_entry", "event_hub_verify") and risk_words(sample.words):
                popup = classify_common_popup(sample.words, frame=sample.frame, allow_settlement=True)
                if navigation_wait(sample.frame, sample.words, popup) == "recheck_price":
                    reviewed = recheck_hub(
                        self.guard.context, sample.frame, sample.words,
                        capture_fn=lambda _: self.guard.capture(stage),
                        ocr_fn=self.guard.ocr_fn, sleep=self.guard.wait)
                    if not reviewed:
                        raise Halt("event_entry_changed")
                    sample = self.guard.observe(*reviewed, stage)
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
        from .button_frames import retry_delay
        from .mp_hub import (COUNTDOWN_RECHECK_SECONDS, adjacent_countdown, reward_neighbor_pending,
                             selected_tab_fractions, stable_neighbor_entry)
        opened, advanced = time.monotonic(), False
        first = self._entry_read("event_entry")
        entry = locate_entry(first.words, self.event, frame=first.frame)
        pending = self.event == Event.TRIAL and reward_neighbor_pending(first.words, first.frame)
        if ((entry or pending) and not allow_hub) or (require_hub and not (entry or pending)):
            raise Halt("event_state_changed")
        if entry or pending:
            if pending:
                other = first
                samples = [selected_tab_fractions(first.frame)]

                def read_neighbor():
                    nonlocal other
                    # The white tab sweep can otherwise alias the OCR cadence.
                    self.guard.wait(retry_delay(len(samples)-1))
                    other = self._entry_read("event_hub_verify")
                    samples.append(selected_tab_fractions(other.frame))
                    return other.frame, other.words
                second = stable_neighbor_entry(
                    first.frame, first.words, read_neighbor,
                    lambda words, frame: locate_entry(words, self.event, frame=frame), _same_entry)
                if not second:
                    self._note("event_hub_verify", tab_samples=samples)
            else:
                other = self._entry_read("event_hub_verify")
                second = locate_entry(other.words, self.event, frame=other.frame)
                if not _same_entry(entry, second):
                    if (not second or self.event is not Event.TRIAL or not self.limit
                            or not _same_entry(replace(entry, remaining=second.remaining), second)
                            or not adjacent_countdown(entry.remaining, second.remaining, time.monotonic() - opened)):
                        raise Halt("event_entry_changed")
                    # The straddling frames cannot count as the required stable pair.
                    other = self._entry_read("event_hub_verify")
                    third = locate_entry(other.words, self.event, frame=other.frame)
                    if (not _same_entry(second, third)
                            or not _same_entry(replace(entry, remaining=second.remaining), third)
                            or time.monotonic() - opened > COUNTDOWN_RECHECK_SECONDS):
                        raise Halt("event_entry_changed")
                    advanced = True
                    second = third
                    self._note("event_hub_verify", countdown_rechecked=True)
            if not second:
                raise Halt("event_entry_changed")
            entry = second
            self._unchanged(other.frame, second.panels)
            self.guard.tap(second.point, "event_hub")
            self._transition(_intro_button)
            first = self._entry_read("event_intro")
        previous, anchor, consecutive = None, None, 0
        for attempt in range(10 if self.idle_recovery else 8):
            if attempt:
                self.guard.wait(retry_delay(attempt - 1) if attempt < 8 else 1.)
                first = self._entry_read("event_intro_verify")
            lobby = read_event_lobby(first.words, first.frame, self.event)
            if lobby and (entry and entry.title != lobby.title or self.title and self.title != lobby.title):
                raise Halt("event_cycle_changed")
            if entry and lobby and entry.remaining != lobby.remaining:
                if (advanced or pending or self.event is not Event.TRIAL or not self.limit
                        or not adjacent_countdown(entry.remaining, lobby.remaining, time.monotonic() - opened)):
                    raise Halt("event_cycle_changed")
                advanced = True
                entry = replace(entry, remaining=lobby.remaining)
                self._note("event_intro_verify", countdown_rechecked=True)
            if lobby and lobby.milestone_score is not None and _intro_button(first.frame):
                if self.last_score is not None and lobby.milestone_score < self.last_score:
                    raise Halt("event_score_regressed")
                if anchor is None:
                    anchor = lobby
                if advanced and (time.monotonic() - opened > COUNTDOWN_RECHECK_SECONDS or lobby.unranked
                                 or replace(anchor, remaining=lobby.remaining) != lobby):
                    raise Halt("event_cycle_changed")
                consecutive = consecutive + 1 if previous == lobby else 1
                if consecutive >= (3 if advanced else 2):
                    self.title = lobby.title
                    return lobby, first
                previous = lobby
            else:
                previous = None
                consecutive = 0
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
                fresh = self._unchanged(sample.frame, [_panel(sample.frame, (0, 0, 58, 52), "left", "top"),
                                                        _panel(sample.frame, (70, 94, 188, 63), "left", "top")])
                if not _back_arrow(fresh) or not stationary_with_wallet(sample.frame, fresh):
                    raise Halt(failure)
                self.guard.tap(layout_of_frame(fresh).point_to_canvas((40, 30), "left"), "event_list_back" if rejected else "empty_list_back")
                self._transition(_intro_button)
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
                           self.guard.check, reread=lambda r: self._region(sample, r),
                           read_line=lambda r: self._shield_line(sample, r))
        self.guard.check()
        return sample, rows

    def _slide(self, sample, direction, *, rewind=False):
        layout = action_layout(sample.frame)
        fresh = self.guard.capture("event_swipe_verify")
        if (layout is None or action_layout(fresh) != layout or not _same_view(sample.frame, fresh)
                or not stationary_with_wallet(sample.frame, fresh)):
            raise Halt("event_view_changed")
        x, y, r, b = layout.bounds_ltrb_to_canvas((45, 80, 1220, 146), "stretch", v_anchor="top")
        if cv2.absdiff(fresh[y:b, x:r], sample.frame[y:b, x:r]).mean() > 3:
            raise Halt("event_view_changed")
        start, end = (933, 470) if direction > 0 else (470, 933)
        if self.event is Event.TRIAL and layout.canvas_height > 730:
            # Recenter the clipped second nameplate while preserving one overlap witness.
            boxes = detect_cards(sample.frame)
            if not boxes:
                raise Halt("no_complete_cards")
            left = min(b[0] for b in boxes)
            pitch = 591 + 2 * (boxes[0][3] - 227)
            target = min(round(layout.x_to_canvas(142, "center")),
                         layout.active_right - max(box[2] for box in boxes) - pitch - 6)
            if target < layout.active_left + 117:
                raise Halt("event_list_gap")
            if direction > 0:
                xs = sorted({b[0] for b in boxes})
                following = next((x for x in xs if abs(x-left-pitch) <= 9), None)
                distance = (following if following is not None else left) - target
                if distance <= 18:
                    raise Halt("event_list_gap")
                end = start - min(825, distance + 16)
            else:
                start, end = 268, 268 + pitch + 16
        if self.event is Event.WEEKEND:
            boxes = detect_cards(sample.frame)
            if not boxes:
                raise Halt("no_complete_cards")
            left = round(layout.x_from_canvas(min(x for x, _, _, _ in boxes), "center"))
            if rewind:
                # Rewind up to two columns to find the named divider.
                start = 155
                end = start + max(513, min(980, 188 + 2 * 463 + 19 - left))
            else:
                adjustment = max(-68, min(68, 188 - left))
                end += adjustment - direction * 19
        begin = layout.point_to_canvas((start, 342), "center", v_anchor="center")
        finish = layout.point_to_canvas((end, 342), "center", v_anchor="center")
        if not touch_swipe(self.guard.context, begin, finish, 410,
                           end_hold_ms=180, sleep=self.sleep):
            raise Halt("event_swipe_failed")
        self.guard.wait(.55)

    def _head(self, row):
        """An unlabelled list is never an entry point or permission to select a car."""
        from .garage_reset import seek_origin
        numbered = isinstance(self.car_slots, SlotOrder)

        def origin(sample):
            proof = {}
            row.setdefault("origin_checks", []).append(proof)
            return series_origin(sample, self.event, numbered=numbered, proof=proof,
                                 reread=lambda rect: self._region(sample, rect),
                                 read_line=lambda rect: self._shield_line(sample, rect))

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
        self._transition(detect_cards)
        pool, excluded, observations, previous = {}, set(), {}, None
        pages = row["event_pages"] = []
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
                    _merge_view(pool, excluded, seen, observations)
                    break
                if not any(_same_body(before, frame, old, new) for old in old_boxes for new in boxes
                           if old[0] > new[0] + 18 and old[1] == new[1]):
                    raise Halt("event_list_gap")
            pages.append([info for info, _ in seen])
            _merge_view(pool, excluded, seen, observations)
            if isinstance(self.car_slots, SlotOrder):
                # Stop at the first proven preferred slot above the performance floor.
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

    def _inspect(self, listing, sample, seen=None):
        """Only the car body is reachable. Never touch the blueprint, unlock or upgrade areas."""
        probe = self.guard.capture("event_card_recheck") if seen is not None else None
        if self._identical(sample.frame, probe):
            again = self.guard.observe(probe, sample.words, "event_card_recheck")
            require_clear(again)
            self._balances(again)
            again = sample  # Retain the immutable snapshot across the pre-tap capture.
        else:
            checked = self._list_sample("event_cards", probe) if probe is not None else None
            again, seen = self._page(sample=checked)
        same = [c for _, c in seen if c and c.same(listing) and
                abs(c.box[0] - listing.box[0]) <= 3 and c.box[1] == listing.box[1]]
        if len(same) != 1 or not _same_view(sample.frame, again.frame):
            raise Halt("event_card_changed")
        fresh = self.guard.capture("event_card_verify")
        if (not _same_view(again.frame, fresh) or not stationary_with_wallet(again.frame, fresh)
                or not _card_still_safe(again.frame, fresh, same[0])):
            raise Halt("event_view_changed")
        self.guard.tap(same[0].point, "event_car_body")
        self._transition(None)
        self.listing, self.car, self.detail_stars = same[0], None, []
        self.verify()
        return self.car

    def _stable_detail_sample(self, stage):
        """Sample the marquee cheaply, then run the entire guard on the chosen frame."""
        from .mp_detail_match import moving_nameplate, nameplate_area
        # Include an entire title scroll for the final trial check.
        final_trial = self.event is Event.TRIAL and stage == "event_start_verify"
        limit = 52 if final_trial else 26
        end = time.monotonic() + (6.2 if final_trial else 3.6)
        prior = None
        for i in range(limit):
            current = self.guard.capture(stage)
            layout = action_layout(current)
            if layout is None:
                raise Halt("event_screen_changed")
            state = moving_nameplate(current)
            if state is None or time.monotonic() >= end:
                break
            px, py, pw, ph = layout.roi_xywh_to_canvas(
                MP_DETAIL_PLAY_BTN_ROI_720P, "right", v_anchor="bottom")
            if not state and _lime_pixel_fraction(current[py:py+ph,px:px+pw]) >= .45:
                x,y,r,b = nameplate_area(layout)
                patch = current[y:b, x:r]
                if (prior is not None and prior.shape == patch.shape
                        and changed_fraction(prior, patch) <= (.01 if final_trial else .02)):
                    break
                prior = patch.copy()
            else:
                prior = None
            if i + 1 < limit:
                self.guard.wait(.12)
        # Never use a motion measurement as authority for an input or skip OCR.
        sample = self._read(stage, frame=current)
        return sample, i+1

    def _detail_evidence(self, sample, stage, proof):
        try:
            return detail_car(sample, self.listing, lambda r: self._digits(sample, r),
                              catalog=self.catalog, reread=lambda r: self._region(sample, r),
                              evidence=proof)
        finally:
            self._note(stage, detail=proof)

    def verify(self, stage="event_detail"):
        """Recheck without side effects, including after the shared balance checkpoint."""
        from .button_frames import retry_delay
        from .mp_detail_match import moving_nameplate
        prior, self._detail = self._detail, None
        moving, probes, sample = False, 0, None
        for i in range(12):
            if i >= 5 and not moving:
                break
            proof = {}
            if ((i == 0 and stage == "event_start_verify" and self.event is Event.TRIAL)
                    or (moving and probes < 2 and sample is not None and moving_nameplate(sample.frame) is not None)):
                probes += 1
                sample, proof["motion_frames"] = self._stable_detail_sample(stage)
            else:
                if i:
                    self.guard.wait(.57 if i in (5, 9) else retry_delay(i-1))
                sample = self._read(stage, prior=prior if not i and stage == "event_start_verify" else None)
            car = self._detail_evidence(sample, stage, proof)
            moving |= (proof.get("title_shift") is True or proof.get("plate") == "scroll" or
                       (proof.get("plate") == "full" and not proof.get("lit")))
            if car is not None:
                if self.car and self.car != car:
                    raise Halt("event_detail_changed")
                self.car = car
                if stage == "event_detail" and self.event is Event.WEEKEND:
                    self._detail = replace(sample, frame=_snapshot(sample.frame))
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
            _, frame, words = self.verify("event_start_verify")
            frame = _snapshot(frame)
            fresh = self._unchanged(frame, [
                _panel(frame, (107, 174, 189, 54), "left", "top"),
                _panel(frame, (111, 943, 139, 46), "right", "top"),
                _panel(frame, (644, 485, 110, 40), "center", "bottom"),
                _panel(frame, (600, 728, 156, 80) if layout_of_frame(frame).is_ultrawide else (610, 816, 144, 80), "right", "bottom")],
                trial_title=self.event is Event.TRIAL)
            if fresh is not None and self._steady_start(frame, fresh):
                return (frame, words) if self._identical(frame, fresh) else None
            self.guard.wait(.25)
        raise Halt("event_start_unstable")

    def _steady_start(self, frame, fresh):
        """A lime-to-white pulse can postpone input. It can never authorize a tap."""
        layout = action_layout(frame)
        if layout is None or action_layout(fresh) != layout:
            raise Halt("event_screen_changed")
        if not self._button_in_motion(frame, fresh):
            return True
        self._read("event_button_pulse", frame=fresh)
        return False

    @staticmethod
    def _button_in_motion(frame, fresh):
        y, x, w, h = _panel(frame, (634, 1060, 102, 35), "right", "bottom")
        button = fresh[y:y+h, x:x+w]
        if changed_fraction(button, frame[y:y+h, x:x+w]) <= .05:
            return False
        b, g, r = cv2.split(button)
        if ((g > 185) & (r > 145) & (b <= g)).mean() < .72:
            raise Halt("event_screen_changed")
        return True

    def _unchanged(self, frame, boxes, *, settlement=None, trial_title=False):
        """Last-moment pixel gate after OCR. Never issue a second tap on stale evidence."""
        # Copy only the protected patches before a capture can overwrite them.
        anchors = _anchor_samples(frame, boxes, settlement)
        fresh = self.guard.capture("event_pre_input")
        if trial_title and action_layout(fresh) == anchors[0]:
            layout, samples = anchors
            x, y, previous = samples[0]
            h, w = previous.shape[:2]
            if changed_fraction(fresh[y:y+h,x:x+w], previous) > .05:
                # Check all other anchors and risks before retrying a moving title.
                _compare_anchors(fresh, (layout, samples[1:]))
                stage = "event_start_motion"
                proof = {}
                car = self._detail_evidence(self._read(stage, frame=fresh), stage, proof)
                # Discard both frames on concurrent marquee and button motion.
                if (car is None and proof.get("stage") == "controls" and proof.get("lit") is False
                        and proof.get("td") is True and proof.get("plate") in ("scroll", "full")
                        and self._button_in_motion(frame, fresh)):
                    return None
                if ((proof.get("plate") == "scroll" and proof.get("stage") == "identity" and car is None)
                        or (proof.get("plate") == "full" and car is not None and car == self.car)):
                    return None
                raise Halt("event_screen_changed")
        _compare_anchors(fresh, anchors)
        return fresh

    def _choose(self, row):
        sample, seen, pool = self._survey(row)
        direct = isinstance(self.car_slots, SlotOrder)
        trial = self.event is Event.TRIAL
        if direct:
            row["event_slot_order"] = list(self.car_slots)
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
                return self._inspect(current, sample, seen)
            self._slide(sample, -1)
            sample, seen = self._page()
        raise Halt("event_relocation_failed")

    def prepare(self, context, row, stats, balance, log, *, capture_fn, ocr_fn, sleep=time.sleep):
        slots = interface_slots(context, scope=self.event.name.lower())
        self.guard = DailyGuard(context, capture_fn, ocr_fn, sleep, None)
        self.sleep, self.amounts, self._detail = sleep, None, None
        self.observations = row["event_observations"] = []
        self.lobby, sample = self._intro()
        sample = replace(sample, frame=_snapshot(sample.frame))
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
        pilot = getattr(context, "mp_single_trial", None)
        if pilot is not None:
            if (self.event is not Event.TRIAL or pilot.event != "trial" or not row.get("stop_reason")
                    or self.last_score != self.limit or self.last_score != pilot.limit):
                raise Halt("event_score_unverified")
            row.pop("stop_reason")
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
            again = self._read("event_before_list", prior=None if attempt else sample)
            probe = read_event_lobby(again.words, again.frame, self.event)
            layout = layout_of_frame(again.frame)
            button = layout.bounds_ltrb_to_canvas((1010, 625, 1220, 684), "right", v_anchor="bottom")
            if not probe and not list(words_in(again.words, button, .6, frame=again.frame)):
                # A button sweep can erase text. Retry the whole guarded read.
                continue
            if probe == self.lobby and _intro_button(again.frame):
                # Verify title glyphs independently of showroom motion.
                again = replace(again, frame=_snapshot(again.frame))
                fresh = self._unchanged(again.frame, [
                    _panel(again.frame, (630, 106, 670, 40) if layout.is_ultrawide else (630, 80, 670, 40), "left", "bottom"),
                    _panel(again.frame, (115, 232, 121, 21) if layout.is_ultrawide else (95, 181, 121, 21), "left", "top")])
                x, y, r, b = layout.bounds_ltrb_to_canvas((68, 169, 235, 206), "left", v_anchor="top")
                old, new = (control_pixels(f, f[y:b, x:r]).min(axis=2) > 210 for f in (again.frame, fresh))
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
