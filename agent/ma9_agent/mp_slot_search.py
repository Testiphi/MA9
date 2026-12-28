"""Fast positioning on the current multiplayer owned grid. This module cannot start races."""
from __future__ import annotations

from .car_slots import classic_card, displacement, overlap_patches, stationary, stationary_with_wallet
from .common_popups import classify_common_popup, is_modal_top_bar_dimmed
from .currency_guard import is_forbidden_purchase_visual
from .gauntlet_guard import Halt, Sample, reject_risk
from .garage_reset import seek_origin
from .models import League
from .mp_card_screen import is_blueprint_modal_open, is_owned_filter_enabled_visual, scan_mp_viewport
from .mp_classic_screen import MP_OWNED_TOGGLE_TAP_720P, MP_SAFE_SWIPE_Y_720P, selected_league
from .mp_control import click, stopping, touch_swipe
from .mp_event_selection import card_warning
from .mp_slot_screen import (FIRST, GAP, PITCH, classic_origin, last_column, measured_columns,
                             position_rows, reverse_shorter, validated_view)
from .viewport import full_frame_roi
from .mp_stats import parse_top_bar_currencies
from .screen_evidence import Evidence, merged
from .screen_risk import PRICE_OR_CONFIRMATION, isolated_symbols, review_wallet
from .mp_classic_screen import league_tab_point
from .viewport import layout_of_frame


class SlotBlocked(Exception):
    pass


class SlotNavigator:
    """One uninterrupted list visit. A persistent layout may contain measured widths only."""

    def __init__(self, context, capture, ocr, sleep, layouts, page_limit, *, require_wallet=True):
        self.context = context
        self.capture = capture
        self.ocr = ocr
        self.sleep = sleep
        self.layouts = layouts
        self.page_limit = page_limit
        self.frame = self.rows = self.view = None
        self.trace = []
        self.landing = None
        self.require_wallet = require_wallet
        self.same_wallet = review_wallet(None, None)
        from .vision_nodes import recognition_storage
        st = recognition_storage(context)
        self._image_root = st.image_root if st is not None else None

    def check(self):
        if stopping(self.context):
            raise SlotBlocked("stopped")

    def sample(self, allowed=None, *, owned=True):
        self.check()
        frame = self.capture(self.context).copy()
        previous = old_rows = None
        review = None
        clean = 0
        # Never tap to clear an uncertain observation. A fresh, static read
        # must independently pass both the popup and spend guards.
        reads = 0
        for attempt in range(18):
            self.check()
            self.sleep(.057 if not reads else .14)
            self.check()
            fresh = self.capture(self.context)
            tab = selected_league(fresh)
            still = (stationary(frame, fresh) and selected_league(frame) == tab
                     and is_owned_filter_enabled_visual(frame) == owned)
            # OCR consumes the capture itself. Keep an independent reference
            # image for comparisons even if the next capture mutates its buffer.
            frame = fresh.copy()
            if review and (not still or tab != review[0] or not stationary(review[1], frame)):
                raise SlotBlocked("position_obstructed")
            if (not still or tab is None or (allowed is not None and tab not in allowed)
                    or is_owned_filter_enabled_visual(frame) != owned or is_modal_top_bar_dimmed(frame)
                    or is_blueprint_modal_open(frame, bgr=True)):
                clean = 0
                continue
            self.check()
            raw = self.ocr(self.context, fresh, full_frame_roi(fresh))
            self.check()
            reads += 1
            rows = position_rows(frame, raw, previous, old_rows, owned=owned, image_root=self._image_root)
            previous, old_rows = frame, raw
            if PRICE_OR_CONFIRMATION.search(merged(rows)):
                raise SlotBlocked("position_obstructed")
            amounts = parse_top_bar_currencies(rows, frame=frame)
            if not self.same_wallet(amounts["blue_tokens"], amounts["coins"]):
                raise SlotBlocked("position_obstructed")
            popup = classify_common_popup(rows, frame=frame, allow_settlement=False)
            try:
                reject_risk(Sample(frame, rows, None, None), popup=popup)
            except Halt as exc:
                if reads >= 4 or not isolated_symbols(frame, rows):
                    raise SlotBlocked("position_obstructed") from exc
                review = review or (tab, frame)
                clean = 0
                continue
            if (not popup and (not self.require_wallet or None not in amounts.values())
                    and Evidence.read(rows).unique((80, 62, 340, 122), {"车辆选择"}, .85)):
                clean += 1
                if review and clean < 2:
                    continue
                self.frame, self.rows = frame, rows
                self.view = scan_mp_viewport(frame, ocr_words=rows) if owned else None
                return tab
            clean = 0
            if reads >= 4:
                break
        raise SlotBlocked("position_obstructed")

    def _verify_control(self, owned):
        """An asynchronous filter refresh can finish during OCR, even without moving a car."""
        self.check()
        fresh = self.capture(self.context)
        self.check()
        if (selected_league(fresh) is None or selected_league(fresh) != selected_league(self.frame)
                or is_owned_filter_enabled_visual(fresh) != owned
                or is_modal_top_bar_dimmed(fresh) or is_blueprint_modal_open(fresh)
                or is_forbidden_purchase_visual(fresh) or not stationary_with_wallet(self.frame, fresh)):
            raise SlotBlocked("position_obstructed")

    def enable_owned(self, initial):
        """A toggle can reset the league asynchronously. Never toggle it a second time."""
        initial = initial.copy()
        tier = selected_league(initial)
        if tier is None:
            raise SlotBlocked("not_on_car_list")
        self.sample({tier}, owned=False)
        if not stationary(initial, self.frame):
            raise SlotBlocked("position_obstructed")
        first = self.frame
        self.sample({tier}, owned=False)
        if not stationary(first, self.frame):
            raise SlotBlocked("position_obstructed")
        self._verify_control(False)
        target = layout_of_frame(self.frame).point_to_canvas(MP_OWNED_TOGGLE_TAP_720P, "right", v_anchor="top")
        if not click(self.context, *target):
            self.check()
            raise SlotBlocked("card_click_failed")
        self.sleep(1.4)
        current = self.sample()
        first = self.frame
        self.sleep(.18)
        settled = self.sample()
        if settled != current:
            # The heart turns white before an asynchronous reset to Bronze.
            # Discard the old tier. A second, guarded Bronze read is mandatory.
            if current != tier or settled != League.BRONZE:
                raise SlotBlocked("position_obstructed")
            first = self.frame
            self.sleep(.18)
            self.sample({settled})
        if not stationary(first, self.frame):
            raise SlotBlocked("position_obstructed")
        return self.frame

    def anchor(self, tier):
        def read(allowed=None):
            tab = self.sample(allowed)
            first = classic_origin(self.frame, self.view, self.rows, tier) if tab == tier else None
            return first, self.frame

        def reselect(_, attempt):
            self._verify_control(True)
            target = league_tab_point(self.frame, tier)
            if not click(self.context, *target):
                self.check()
                raise SlotBlocked("card_click_failed")
            self.sleep(.38)
            for _ in range(3):
                sample = read({tier})
                if sample[0] is not None:
                    return sample
                self.sleep(.12)
            raise SlotBlocked("position_origin_unverified")

        result = seek_origin(read(), at_origin=lambda s: s[0] is not None,
                             observe=lambda: read({tier}), rewind=reselect, limit=1,
                             same=lambda a, b: a[0] == b[0] and stationary(a[1], b[1]))
        if not result:
            raise SlotBlocked("position_origin_unverified")
        return result[0][0]

    def drag(self, reverse, wide, tier):
        # An odd-sized league may end in an empty bottom cell. Before
        # moving left, choose a strip that still contains both car bodies.
        # A reverse measurement uses the post-drag frame as its source.
        if not reverse:
            if wide and not overlap_patches(self.frame, wide=True):
                wide = False
            if not wide and not overlap_patches(self.frame):
                raise SlotBlocked("position_shift_unverified")
        x1, x2 = (1130, 118) if wide else (945, 402)
        if reverse:
            x1, x2 = x2, x1
        old = self.frame
        self.check()
        layout = layout_of_frame(old)
        begin, end = (layout.point_to_canvas((x, 441 if layout.is_ultrawide else MP_SAFE_SWIPE_Y_720P), "center", v_anchor="center")
                      for x in (x1, x2))
        if not touch_swipe(self.context, begin, end, 130, end_hold_ms=0, sleep=self.sleep):
            self.check()
            raise SlotBlocked("ordered_swipe_failed")
        self.sleep(.055)
        tab = self.sample({tier, tier+1})
        a, b = (self.frame, old) if reverse else (old, self.frame)
        delta = displacement(a, b, wide=wide)
        if delta is None or delta < 35:
            if stationary(old, self.frame):
                return None, tab
            raise SlotBlocked("position_shift_unverified")
        return delta, tab

    def seek(self, tier, number, *, total=None, direct=False):
        measured_before = self.layouts.get(tier.label)
        columns = (total+1)//2 if total else measured_before
        if measured_before is not None and measured_before != columns:
            raise SlotBlocked("position_total_unverified")
        goal = FIRST + ((number-1)//2) * PITCH
        if self.landing:
            previous, offset, view, direction, origin = self.landing
            if previous == tier and 0 <= goal-offset <= self.frame.shape[1]-460:
                self.check()
                self.trace.append(dict(league=tier.label, ordinal=number, direction=direction,
                                       origin=origin, columns=columns, shifts=[], same_view=True))
                car = classic_card(view, number, offset, direct=direct)
                # This is only a candidate. The click path must still verify
                # this exact card and selected tab on a fresh frame.
                return car if car and not card_warning(self.frame, *car.box[:2]) else None
        self.landing = None
        reverse = reverse_shorter(tier, number, columns)
        anchor = League(tier+1) if reverse else tier
        origin = self.anchor(anchor)
        offset = FIRST - origin + (columns * PITCH + GAP if reverse else 0)
        trace = dict(league=tier.label, ordinal=number, direction="reverse" if reverse else "forward",
                     origin=origin, columns=columns, shifts=[])
        self.trace.append(trace)
        tab = anchor
        for step in range(self.page_limit*2+1):
            measured = measured_columns(self.frame, self.rows, tier, offset)
            if not reverse and measured:
                if columns is not None and columns != measured:
                    raise SlotBlocked("position_total_unverified")
                self.layouts[tier.label] = measured
                trace["measured_columns"] = measured
                if number > 2 * measured:
                    return None
            if reverse and step == 1:
                # Position zero at the next badge must land on the actual
                # last column. A missing lower cell is not a vehicle.
                count = last_column(self.frame, self.view, offset, columns)
                if not count or (total and count != total):
                    raise SlotBlocked("position_total_unverified")
                trace["tail_occupied"] = count % 2 or 2
                if number > count:
                    return None
            view = validated_view(self.frame, self.view, self.rows, tier, offset)
            x = goal - offset
            last_x = self.frame.shape[1] - 460
            if 0 <= x <= last_x:
                if tab != tier:
                    return None
                self.landing = tier, offset, view, trace["direction"], origin
                car = classic_card(view, number, offset, direct=direct)
                if car and not card_warning(self.frame, *car.box[:2]):
                    return car
                return None
            if (reverse and x > last_x) or (not reverse and (x < 0 or tab != tier)):
                return None
            if not reverse and any(max(85, FIRST-offset-18) <= d <= x+450 for d in view["dividers"]):
                return None
            if step == self.page_limit*2:
                break
            wide = (step == 0 or x < -465) if reverse else x >= last_x + 210
            delta, tab = self.drag(reverse, wide, tier)
            if delta is None:
                return None
            trace["shifts"].append(delta)
            offset += -delta if reverse else delta
        raise SlotBlocked("ordered_search_limit")
