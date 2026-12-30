"""Challenge lineup only. No navigation to opponents, qualification or Play."""
from __future__ import annotations

import json
from pathlib import Path
import re
from uuid import uuid4

import cv2

from .gauntlet_guard import lineup_words
from .gauntlet_lineup_viewport import LineupViewport
from .viewport import action_layout, full_frame_roi
from .common_popups import classify_common_popup
from .duel_lineup_slot import LINEUP_TITLE_ROI, SELECTION_PAGE_TITLE, observe_lineup_slot
from .duel_slot_entry import SELECTION_PAGE_TITLE_ROI, _button_labels, _verified_rows
from .duel_slot_selection import (
    ATTACK_PAGE_TITLE, STABLE, SlotSelectionRequest, observe_stable_lineup_slot,
    select_vehicle_for_slot,
)
from .duel_vehicle_runtime import (
    GuardedDuelScan, SELECT_ACTIVE_ROI, SELECT_BUTTON_ROI, _lineup_identity,
)
from .gauntlet_daily_fsm import parse_ticket_fraction
from .mp_control import cancellable_sleep, click, stopping
from .track_recognizer import mp_navigation_blocked


FULL = full_frame_roi(None)  # Legacy callers use this sentinel.
LIST_BAND = (120, 620)
TICKET_ROI = (850, 62, 205, 86)
_VETO = re.compile(
    r"购买|支付|充值|点券|蓝币|消耗|补票|补油|加油|礼包|确认|取消|门票|"
    r"票数不足|观看广告|立即领取|异地登录|重新登录|花费|[¥￥$€£]\d|"
    r"PURCHASE|REFILL|VOUCHER|SPEND|CANCEL|CONFIRM|TICKETS?|BUY"
)


class LineupBlocked(Exception):
    """A terminal observation for this assignment. Never retry the input."""


class AttackSlotRunner:
    """One invocation owns its frames, stop gate and pending slot trace."""

    def __init__(self, context, *, catalog, owned, scan_fn, capture_fn, ocr_fn,
                 sleep, max_pages, evidence_dir, position_index=None):
        self.context = context
        self.projection = self.layout = None
        self.catalog = catalog
        self.owned = owned
        self.scan_fn = scan_fn
        self.capture_fn = capture_fn
        self.ocr_fn = ocr_fn
        self.wait = cancellable_sleep(context, sleep)
        self.max_pages = max_pages
        self.position_index = position_index
        self.evidence_dir = evidence_dir
        self.frame = None
        self.stage = "lineup"
        self.blocked = None
        self.trace = []
        self.visible_assignments = {}
        self.active_challenge = False
        self.full_rows = ()
        self.scan_counts = {}
        self.io = GuardedDuelScan(context, self.capture, self.ocr, self.list_rows)

    def block(self, reason):
        self.blocked = reason
        raise LineupBlocked(reason)

    def check(self):
        if stopping(self.context):
            self.block("stopped")
        if self.blocked:
            raise LineupBlocked(self.blocked)

    def pause(self, seconds):
        self.check()
        self.wait(seconds)
        self.check()

    def tap(self, x, y):
        self.check()
        ok = click(self.projection or self.context, x, y)
        self.check()
        if not ok:
            self.block("click_failed")

    def list_rows(self, frame):
        self.check()
        if frame is not self.frame or self.stage != "scan":
            return []
        self.scan_counts["list_samples"] = self.scan_counts.get("list_samples", 0) + 1
        return [r for r in self.full_rows if len(r.get("box", ())) == 4
                and LIST_BAND[0] <= r["box"][1] + r["box"][3]/2 < LIST_BAND[1]]

    def ocr(self, frame, roi):
        self.check()
        x, y, w, h = roi
        if frame is self.frame and roi == SELECTION_PAGE_TITLE_ROI:
            if any(_verified_rows(self.full_rows, t, roi) for t in ("挑战", "资格赛")):
                if _verified_rows(self.full_rows, SELECTION_PAGE_TITLE, roi):
                    self.block("conflicting_garage_title")
                return []
            if len(_verified_rows(self.full_rows, SELECTION_PAGE_TITLE, roi)) == 1:
                self.scan_counts["title_reused"] = self.scan_counts.get("title_reused", 0) + 1
                return [r for r in self.full_rows if _verified_rows([r], SELECTION_PAGE_TITLE, roi)]
        if x == 0 and w == frame.shape[1] and (y, y+h) == LIST_BAND:
            self.scan_counts["list_fallback"] = self.scan_counts.get("list_fallback", 0) + 1
        if frame is self.frame and roi == (160, 76, 300, 110):
            # Full-frame OCR separates the model from blueprint progress.
            # The smaller recognition window can turn 21C into 21G.
            rows = [r for r in self.full_rows if len(r.get("box", ())) == 4
                    and x <= r["box"][0] and sum(r["box"][::2]) <= x + w
                    and 105 <= r["box"][1] + r["box"][3]/2 <= 155]
            if len(rows) == 2 and all(r.get("confidence",0) >= .8 for r in rows):
                return rows
        if frame is self.frame and (y, w, h) == (200, 340, 70):
            rows = [r for r in self.full_rows if len(r.get("box", ())) == 4
                    and x <= r["box"][0] and sum(r["box"][::2]) <= x + w
                    and y <= r["box"][1] + r["box"][3] / 2 < y + h]
            if rows:
                return rows
        if self.projection:
            words = self.projection.read(frame, roi, lambda f, r: self.ocr_fn(self.context, f, r))
        else:
            words = self.ocr_fn(self.context, frame, roi)
        self.check()
        if roi == SELECTION_PAGE_TITLE_ROI:
            if not _verified_rows(words, SELECTION_PAGE_TITLE, roi):
                return []
            if any(_verified_rows(words, title, roi) for title in ("挑战", "资格赛")):
                self.block("conflicting_garage_title")
        if roi == SELECT_BUTTON_ROI and not _verified_rows(words, "选择", SELECT_ACTIVE_ROI):
            return []
        return words

    def capture(self):
        self.check()
        self.frame = None
        image = self.capture_fn(self.context)
        self.check()
        layout = action_layout(image)
        if not layout or self.layout and self.layout != layout:
            self.block("invalid_frame")
        self.layout, self.frame = layout, image
        words = lineup_words(self.ocr(image, full_frame_roi(image)), frame=image)
        self.full_rows = words
        if not any(str(w.get("text", "")).strip() and .55 <= w.get("confidence", 0) <= 1
                   for w in words):
            self.block("screen_unreadable")
        popup = classify_common_popup(words, frame=image, inspect_loading_overlay=True)
        if popup:
            self.block("popup:" + popup.kind.value)
        text = "".join("".join(str(w.get("text", "")).upper().split()) for w in words)
        if _VETO.search(text):
            self.block("spend_or_modal")
        # Recheck the ticket counter even if the planning snapshot had tickets.
        # Fuel indicators on individual vehicle cards are outside this header.
        ticket = layout.roi_xywh_to_canvas(TICKET_ROI, "right")
        if not self.active_challenge and any((count := parse_ticket_fraction([word], roi=ticket)) and count[0] == 0
               for word in words):
            self.block("no_tickets")
        if mp_navigation_blocked(image, words):
            self.block("match_or_race")
        # Only the legacy selector sees projected coordinates. Guard the whole canvas first.
        if not layout.is_standard_16_9:
            if self.projection is None:
                self.projection = LineupViewport(self.context)
                self.io = GuardedDuelScan(self.projection, self.capture, self.ocr, self.list_rows)
            self.frame = self.projection.bind(image)
            self.full_rows = self.projection.read(self.frame, FULL, lambda *_: words)
        return self.frame

    def sample(self):
        frame = self.capture()
        report = observe_lineup_slot(frame, ocr=self.ocr(frame, LINEUP_TITLE_ROI))
        if not report["slot_verified"] or report["page_title"] != ATTACK_PAGE_TITLE:
            return report
        evidence = report["evidence"]
        box = tuple(evidence["button"]["box"])
        labels = _button_labels(self.ocr(frame, box), box)
        if not labels or len(labels) != 1:
            self.block("ambiguous_lineup_button")
        evidence["button_label"] = labels.pop()
        if evidence["button_label"] == "更换车辆":
            identity = _lineup_identity(self.io, frame, self.catalog)
            car = identity.get("vehicle")
            if (identity.get("panel") != evidence["panel"] or not car
                    or car.get("confidence", 0) < .98):
                return dict(report, slot_verified=False, reason="identity_unreadable")
            evidence["vehicle_id"] = car["id"]
        return report

    def observe(self):
        return observe_stable_lineup_slot(
            self.context, page_title=ATTACK_PAGE_TITLE, sample_fn=self.sample, wait_fn=self.pause)

    def recheck(self, before):
        """Reacquire the exact panel immediately before either lineup tap."""
        fresh = self.sample()
        evidence = fresh["evidence"]
        if (not fresh["slot_verified"] or fresh["page_title"] != ATTACK_PAGE_TITLE
                or fresh["expanded_slot"] != before["expanded_slot"]
                or evidence["panel"] != before["panel"]
                or evidence["cells"] != before["cells"]
                or evidence["button"]["box"] != before["button"]["box"]
                or evidence["button_label"] != before["button_label"]
                or evidence.get("vehicle_id") != before.get("vehicle_id")):
            self.block(self.stage + "_changed")
        return evidence

    def enter(self, _context, before):
        self.stage = "entry"
        evidence = self.recheck(before)
        x, y, w, h = evidence["button"]["box"]
        self.tap(x + w // 2, y + h // 2)
        self.stage = "garage_arrival"
        streak = 0
        for _ in range(8):
            self.pause(.18)
            words = self.ocr(self.capture(), SELECTION_PAGE_TITLE_ROI)
            streak = streak + 1 if words else 0
            if streak == 2:
                return True
        self.block("garage_unconfirmed")

    def scan(self, _context, vehicle_class, catalog, **kwargs):
        self.stage = "scan"
        self.check()
        if self.position_index is not None:
            kwargs["position_index"] = self.position_index
        self.scan_counts = {"list_samples": 0, "list_fallback": 0, "title_reused": 0}
        self.trace[-1]["ocr_counts"] = self.scan_counts
        result = self.scan_fn(self.io, vehicle_class, catalog, **kwargs)
        self.check()
        if not isinstance(result, dict):
            self.block("invalid_scan_report")
        self.trace[-1]["scan_status"] = result.get("status")
        if result.get("fingerprint_diff"):
            self.trace[-1]["fingerprint_diff"] = result["fingerprint_diff"]
        self.trace[-1]["card_score"] = (result.get("selected_card") or {}).get("performance")
        self.trace[-1]["detail_score"] = result.get("performance")
        self.trace[-1]["stars_lit"] = result.get("stars_lit")
        self.trace[-1]["star_slots"] = result.get("star_slots")
        self.trace[-1]["stars_rechecked"] = result.get("stars_rechecked") is True
        self.trace[-1]["unresolved"] = result.get("unresolved_identities", [])[:6]
        self.trace[-1]["pages"] = result.get("pages")
        self.trace[-1]["positioning"] = result.get("positioning")
        if result.get("status") == "assigned":
            identities = (result.get("detail_vehicle"),
                          (result.get("selected_card") or {}).get("vehicle"),
                          (result.get("lineup_identity") or {}).get("vehicle"))
            if (result.get("assignment_complete") is not True or result.get("starts_race")
                    or result.get("vehicle_id", kwargs["target_id"]) != kwargs["target_id"]
                    or result.get("occupied_elsewhere")
                    or result.get("detail_rechecked") is not True
                    or any(not car or car.get("id") != kwargs["target_id"] for car in identities)):
                self.block("scan_identity_unverified")
        return result

    def assign(self, target):
        slot, vid = target["slot"], target["vehicle_id"]
        trace = {"slot": slot, "vehicle_id": vid,
                 "planning_stars": target.get("planning_stars"), "star_source": target.get("star_source")}
        self.trace.append(trace)
        self.stage = "expand"
        current = self.observe()
        if current["status"] != STABLE:
            self.block(current["reason"])
        shown = current["slot"]
        car = current["evidence"].get("vehicle_id")
        if len(self.trace) > 1:
            previous = self.trace[-2]
            if shown != previous["slot"] or car != previous["vehicle_id"]:
                self.block("previous_slot_changed")
        self.visible_assignments[shown] = car
        if any(n != slot and assigned == vid for n, assigned in self.visible_assignments.items()):
            self.block("occupied_elsewhere")
        if current["slot"] != slot:
            # The collapsed columns move when the expanded cell changes.
            cell = self.recheck(current["evidence"])["cells"][slot - 1]
            if cell["expanded"] or cell["slot"] != slot:
                self.block("invalid_cell")
            self.tap((cell["left"] + cell["right"]) // 2, 394)
            self.pause(.28)
            current = self.observe()
        if current["status"] != STABLE or current["slot"] != slot:
            self.block("slot_not_confirmed")
        trace["before"] = current["evidence"]
        self.visible_assignments[slot] = current["evidence"].get("vehicle_id")
        if current["evidence"].get("vehicle_id") == vid:
            trace["status"] = "already_verified"
            return

        def observe(after):
            if not after:
                return current
            self.stage = "return"
            observed = self.observe()
            trace["after"] = observed["evidence"]
            if observed["status"] == STABLE and observed["evidence"].get("vehicle_id") != vid:
                self.block("returned_vehicle_mismatch")
            return observed

        request = SlotSelectionRequest(slot, vid, target["vehicle_class"], "challenge",
                                       expected_stars=target.get("expected_stars"),
                                       choose=True, verify_list_detail_rating=True,
                                       max_pages=self.max_pages)
        report = select_vehicle_for_slot(
            self.context, request, self.enter, catalog=self.catalog, confirmed_owned_ids=self.owned,
            observe_fn=observe, scan_fn=self.scan)
        self.check()
        trace["status"] = report["status"]
        if not report["assignment_complete"]:
            if report["reason"] == "assignment_not_confirmed" and trace.get("scan_status"):
                self.block(trace["scan_status"])
            self.block(report["reason"])
        self.visible_assignments[slot] = vid

    def evidence(self, reason):
        """Write only the local decision frame, never capture after failure."""
        record = dict(stage=self.stage, reason=reason, starts_race=False)
        if self.evidence_dir is None or stopping(self.context):
            return record
        try:
            folder = Path(self.evidence_dir) / uuid4().hex
            folder.mkdir(parents=True, exist_ok=False)
            if self.frame is not None:
                ok, png = cv2.imencode(".png", self.frame)
                if ok:
                    (folder / "frame.png").write_bytes(png.tobytes())
                    record["frame"] = "frame.png"
            record["case"] = folder.name
            (folder / "report.json").write_text(
                json.dumps(dict(record, slots=self.trace), ensure_ascii=False, indent=2), "utf8")
        except Exception as exc:
            record["write_error"] = type(exc).__name__
        return record
