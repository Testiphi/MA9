"""Bounded Duel garage scan and optional safe assignment of one car."""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Callable

import cv2
import numpy as np

from .duel_lineup_slot import observe_lineup_slot
from .duel_position import DuelPositionIndex, ReverseProbe
from .duel_vehicle_screen import (_current_rating, is_duel_card_assigned_purple, read_clipped_candidate,
                                  read_visible_cards, rolling_identity)
from .mp_control import stopping, touch_swipe, wait_or_stop
from .selection_runtime import _click, frame_of, ocr_roi
from .vehicle_screen import match_vehicle
from .vehicle_detail_stars import detail_stars as _detail_stars, confirmed_star_row as _confirmed_star_row


CLASS_ORDER = ("R", "S", "A", "B", "C", "D")
CLASS_X = {"R": 808, "S": 874, "A": 940, "B": 1006, "C": 1071, "D": 1137}
RETRYABLE_TARGET_STATUSES = {"detail_not_verified", "wrong_detail",
                             "list_detail_rating_mismatch"}
DETAIL_ATTEMPTS = 8
DETAIL_INTERVAL = .5
SELECT_BUTTON_ROI = (1020, 610, 240, 100)
SELECT_ACTIVE_ROI = (1045, 625, 190, 65)
SELECT_BUTTON_TEMPLATE = "navigation/duel/detail_select_text.png"

#: Bounded right-edge completion (MA9-05N).  The card the 16:9 right edge clips
#: is not readable on the page where it appears, and the next fling can carry
#: the list past it: the recorded slot-3 A scan had the target's card clipped at
#: x 1069 and one swipe later only its left tail was left on screen.  When such
#: a card's visible name resolves uniquely it is worth a small, controlled
#: re-position -- at most :data:`EDGE_REPOSITION_LIMIT` swipes of
#: :data:`EDGE_REPOSITION_SWIPE` per page, each about 45% of the page swipe --
#: because only a *full* observation is ever clicked, and because the swipe
#: distance is never assumed: every attempt is followed by a fresh settled read.
EDGE_REPOSITION_LIMIT = 3
EDGE_REPOSITION_SWIPE = (1010, 470, 710, 470, 650)
EDGE_REPOSITION_INTERVAL = .4
PAGE_SWIPE = (1090, 480, 400, 480, 300)
REVERSE_SWIPE = (400, 480, 1090, 480, 300)

#: Vertical band ``(top, bottom)`` of the expanded lineup cell's vehicle name
#: block, in 1280x720 pixels.  Calibrated on the fixed frames listed in the 05L
#: evidence report: the two name lines sit at y 214-263 on every measured slot,
#: while the performance score + class letter row (``4,837S``) starts at y 259
#: and the track names live left of the block.  The band is slot-independent
#: because the five cells only move horizontally.
LINEUP_IDENTITY_BAND = (200, 258)
#: Width of the identity read, measured back from the expanded panel's right
#: edge.  The name block is right-anchored ~76 px inside the panel, so it moves
#: with the panel on slots 2..5; the nearest non-identity text (the expanded
#: track name) ends at least 461 px left of the panel edge on every measured
#: slot, and the neighbouring collapsed cells start 19-30 px right of it.
LINEUP_IDENTITY_SPAN = 340


@dataclass(frozen=True)
class GuardedDuelScan:
    """Route every attack scan sample through the same popup and Stop gates."""

    enable_section_identity = True
    source: Any
    capture: Callable[[], np.ndarray]
    recognize: Callable[[np.ndarray, tuple[int, int, int, int]], list[dict]]
    list_rows: Callable[[np.ndarray], list[dict]] | None = None
    ranked_panel: Callable[[np.ndarray], dict | None] | None = None

    @property
    def tasker(self):
        return self.source.tasker

    def run_recognition_direct(self, *args):
        if stopping(self):
            raise RuntimeError("stopped")
        return self.source.run_recognition_direct(*args)


def _frame(context):
    return context.capture() if isinstance(context, GuardedDuelScan) else frame_of(context)


def _ocr(context, frame, roi):
    if isinstance(context, GuardedDuelScan):
        return context.recognize(frame, roi)
    return ocr_roi(context, frame, roi)


def _swipe_page(context, gesture):
    if stopping(context):
        return False
    if isinstance(context, GuardedDuelScan):
        return touch_swipe(context, gesture[:2], gesture[2:4], gesture[4], pace_after_stall=True)
    return bool(context.tasker.controller.post_swipe(*gesture).wait().succeeded)


def _unrelated_fragment(note, catalog, target_id):
    # Exclusion only: a long unique rolling fragment is never a click target.
    import re
    import unicodedata
    def key(text):
        return re.sub("[^A-Z0-9]", "", unicodedata.normalize("NFKD", text.upper())).replace("0","O")
    pieces = [key(t) for t in note.get("visible_name", ())]
    strong = [p for p in pieces if len(p) >= 9]
    if not strong or note.get("reason") != "identity_declined" or note.get("candidate_ids"):
        return False
    matches = {row["id"] for row in catalog if any(p in key(row["title"]) for p in strong)}
    return len(matches) == 1 and target_id not in matches


def _search_cards(context, cards, target_id, catalog=()):
    """A named attack search need not identify unrelated prefix families.

    Omit those cards entirely, including from inventory and click targets.
    Unknown families and every possible match still require full proof.
    """
    if not isinstance(context, GuardedDuelScan) or not target_id:
        return cards
    debts = getattr(cards, "identity_observations", ())
    if debts and catalog:
        occupied = {tuple(c["card"]) for c in cards}
        debts = [note for note in debts if tuple(note["card"]) in occupied
                 or not _unrelated_fragment(note, catalog, target_id)]
        cards = _CardReadings(cards, debts)
    excluded = {tuple(note["card"]) for note in debts
                if note.get("reason") == "shared_title_prefix" and note.get("candidate_ids")
                and target_id not in note["candidate_ids"]}
    blocked = [note for note in debts if tuple(note["card"]) not in excluded
               or note.get("reason") != "shared_title_prefix"
               or not note.get("candidate_ids") or target_id in note["candidate_ids"]]
    return _CardReadings([c for c in cards if tuple(c["card"]) not in excluded
                          or c["vehicle"]["id"] == target_id], blocked) if excluded else cards


def _static_card_rows(before, after, cards):
    """Permit a read-only retry, never a swipe. Exclude the moving name strips."""
    if not cards or not isinstance(before, np.ndarray) or before.shape != (720,1280,3):
        return False
    if not isinstance(after, np.ndarray) or after.shape != before.shape:
        return False
    for card in cards:
        x,y,w,h = card["card"]
        if x < 0 or y < 0 or x+w > 1280 or y+h > 720 or h < 180:
            return False
        a,b = (im[y+6:y+159,x+6:x+w-6] for im in (before,after))
        if a.std() < 15 or cv2.absdiff(a,b).mean() > 1.5:
            return False
    return True


def _unchanged_page(context, catalog, cards, target_id, *, edge_ids=None, rolling_retries=0,
                    reference=None, differences=None):
    """Confirm a settled garage immediately before a guided movement."""
    frame = _frame(context)
    if not _selection_title(context, frame):
        return False
    current, clipped = _visible(context, frame, catalog)
    current = _search_cards(context, current, target_id, catalog)
    clipped_ids = set(_fingerprint(clipped))
    edge_ok = (target_id not in clipped_ids if edge_ids is None
               else bool(clipped_ids.intersection(edge_ids)))
    notes = getattr(current, "identity_observations", ())
    def same_rating(a, b):
        if a.get("performance") == b.get("performance"):
            return True
        # A clipped leading digit on another car cannot authorise a card tap.
        # Only a forward search swipe can use this weaker comparison.
        if not rolling_retries or not target_id or a["vehicle"]["id"] == target_id:
            return False
        left, right = a.get("performance"), b.get("performance")
        # Swipe-only comparison. An unrelated car's scrolling banner can
        # suppress OCR on an unchanged plaque during either kind of swipe.
        if ((edge_ids is None or target_id in edge_ids) and (not left or not right)
                and isinstance(reference, np.ndarray) and reference.shape == frame.shape
                and a["card"] == b["card"]):
            x,y = a["card"][:2]
            old, new = (im[y+31:y+70,x+10:x+115] for im in (reference,frame))
            if old.size and old.std() > 20 and cv2.absdiff(old,new).mean() < 2:
                return True
        if not left or not right or not left[0] or not right[0]:
            return False
        # A non-target may show only its cap on one frame. Only the
        # forward swipe uses this equivalence. Never infer its actual rating.
        for partial, pair in ((left, right), (right, left)):
            if (not partial[1] and pair[1] and 1000 <= pair[0] <= pair[1] <= 6000
                    and partial[0] in pair):
                return True
        short, full = sorted((int(left[0]), int(right[0])))
        return 100 <= short < 1000 <= full and full % 1000 == short and (
            not left[1] or not right[1] or left[1] == right[1])

    exact = (not notes and edge_ok
             and len(set(_fingerprint(current))) == len(current)
             and _fingerprint(current) == _fingerprint(cards)
             and all(_same_target_card(a,b) and same_rating(a,b) for a,b in zip(cards,current)))
    if exact:
        return True
    if differences is not None:
        def summary(items):
            return [(c["vehicle"]["id"], c.get("performance"), c.get("card")) for c in items]
        differences.append(dict(expected=summary(cards), seen=summary(current),
                                notes=[n.get("reason") for n in notes], edge_ok=edge_ok))
    if (rolling_retries and target_id and edge_ok and target_id not in _fingerprint(cards)
            and target_id not in _fingerprint(current)
            and not any(target_id in (n.get("candidate_ids") or []) for n in notes)
            and _static_card_rows(reference,frame,cards)
            and all(any(a["vehicle"]["id"]==b["vehicle"]["id"] and _same_target_card(a,b)
                        for a in cards) for b in current)):
        wait_or_stop(context,.32)
        return _unchanged_page(context,catalog,cards,target_id,edge_ids=edge_ids,
                               rolling_retries=rolling_retries-1,reference=reference,differences=differences)
    # Scroll labels on occupied cars can obscure their score. A changed
    # identity or position still blocks immediately. Retry read-only against
    # the original fingerprint, never replace it with a new page.
    if (rolling_retries and target_id and edge_ok and not notes and current
            and _fingerprint(current) == _fingerprint(cards)
            and all(_same_target_card(a,b) for a,b in zip(cards,current))
            and any(not same_rating(a,b) for a,b in zip(cards,current))
            and all(same_rating(a,b) or (b["vehicle"]["id"] != target_id
                    and len(b.get("card") or ()) == 4 and is_duel_card_assigned_purple(frame, *b["card"][:2]))
                    for a,b in zip(cards,current))):
        wait_or_stop(context,.35)
        return _unchanged_page(context,catalog,cards,target_id,edge_ids=edge_ids,
                               rolling_retries=rolling_retries-1, reference=reference, differences=differences)
    if (rolling_retries and notes and edge_ok and len(current) + len(notes) == len(cards)
            and all(n.get("reason") == "identity_declined"
                    and any(all(abs(x-y) <= 6 for x, y in zip(n["card"], c["card"])) for c in cards)
                    for n in notes)
            and all(any(a["vehicle"]["id"] == b["vehicle"]["id"] and _same_target_card(a,b)
                        and same_rating(a, b) for a in cards) for b in current)):
        wait_or_stop(context, .35)
        return _unchanged_page(context, catalog, cards, target_id, edge_ids=edge_ids,
                               rolling_retries=rolling_retries-1, reference=reference, differences=differences)
    return False


def _selection_title(context: Any, frame: np.ndarray) -> bool:
    return any("车辆选择" in row["text"] for row in _ocr(context, frame, (40, 60, 220, 60)))


def _wait_selection_frame(context: Any, timeout: float = 5.0) -> np.ndarray | None:
    """Wait for the garage title after the slot-navigation transition."""
    deadline = time.monotonic() + timeout
    while True:
        frame = _frame(context)
        if _selection_title(context, frame):
            return frame
        if time.monotonic() >= deadline:
            return None
        wait_or_stop(context, .35)


class _CardReadings(list):
    """List-compatible frame result with non-executable identity diagnostics."""

    def __init__(self, cards, observations):
        super().__init__(cards)
        self.identity_observations = observations


def _context_flag(context: Any, name: str, default: Any = None) -> Any:
    """Read an optional feature flag/hook without failing strict proxy contexts."""
    try:
        return getattr(context, name, default)
    except PermissionError:
        return default


def _complete_columns(cards):
    """Two aligned columns with no space for a third complete car on either side."""
    if len(cards) != 4 or len(set(_fingerprint(cards))) != 4:
        return False
    if any(not c.get("performance") or not c["performance"][0]
           or c["performance"][0] < 1000 or c.get("prefix_of_longer_title") for c in cards):
        return False
    (a,b,c,d) = [card["card"] for card in cards]
    return ([a[1],b[1],c[1],d[1]] == [168,395,168,395]
            and abs(a[0]-b[0]) <= 12 and abs(c[0]-d[0]) <= 12
            and 420 <= c[0]-a[0] <= 455 and 0 <= a[0] <= 435
            and c[0] + c[2] > 860)


def _visible(context: Any, frame: np.ndarray, catalog: list[dict[str, Any]]
             ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read one frame: the fully visible cards and the clipped right-edge card.

    Both come from the same capture. The clipped card is returned separately
    because its geometry is not safe to click: it only tells the scan that a
    full observation of that card is still owed.
    """
    # A fresh full-screen pass was already required by the attack safety gate.
    # Never carry a card, score, or identity observation across captures.
    if isinstance(context, GuardedDuelScan) and context.list_rows is not None:
        full = context.list_rows(frame)
        if full:
            notes = []
            complete = read_visible_cards(frame, full, catalog, identity_observations=notes,
                                          section_identity=True)
            if (len(complete) == 4 and not notes and not _complete_columns(complete)
                    and sum(bool(c["performance"] and c["performance"][0] >= 1000)
                            for c in complete) >= 3):
                # Probe the one incomplete score field before re-reading a whole list.
                complete = read_visible_cards(frame, full, catalog, identity_observations=notes,
                                              section_identity=True,
                                              retry_ocr=lambda roi: _ocr(context, frame, roi))
            if not notes and _complete_columns(complete):
                clipped = read_clipped_candidate(full, catalog)
                right = min(c["card"][0]+c["card"][2] for c in complete[2:])
                if right < 1260:
                    # Keep independent edge detection on partially exposed columns.
                    edge = _ocr(context, frame, (right, 120, 1280-right, 500))
                    other = read_clipped_candidate(edge, catalog)
                    if other and clipped and _fingerprint([other]) != _fingerprint([clipped]):
                        raise ValueError("conflicting_edge_identity")
                    clipped = clipped or other
                return _CardReadings(complete, []), ([clipped] if clipped else [])
    words = _ocr(context, frame, (0, 120, 1280, 500))
    observations: list[dict[str, Any]] = []
    options = {}
    if _context_flag(context, 'enable_section_identity', False) is True:
        options['section_identity'] = True
    cards = read_visible_cards(frame, words, catalog,
                               retry_ocr=lambda roi: _ocr(context, frame, roi),
                               identity_observations=observations, **options)
    clipped = read_clipped_candidate(words, catalog)
    recorder = _context_flag(context, 'record_list_evidence', None)
    if callable(recorder):
        recorder(frame, words, cards, observations)
    return _CardReadings(cards, observations), ([clipped] if clipped is not None else [])


def _identity_gate(cards: list[dict[str, Any]], state: dict[str, Any],
                   capture: int | None) -> list[dict[str, Any]]:
    """Keep ambiguous readings as observations, never as confirmed identities.

    An unresolved visible card is a debt for this bounded sampling call. Only
    two consecutive unique readings at its original geometry can discharge it.
    Missing text, a page shift or repeated ambiguous text cannot discharge it.
    No diagnostic row carries a click target or a claimed vehicle identity.
    """
    observations = list(getattr(cards, "identity_observations", []))
    ambiguous = [card for card in cards if card.get("prefix_of_longer_title")]
    for card in ambiguous:
        if not any(note["card"] == card["card"] for note in observations):
            observations.append({"reason": "shared_title_prefix",
                                 "card": list(card["card"]),
                                 "visible_name": list(card.get("visible_name", [])),
                                 "candidate_ids": [card["vehicle"]["id"]]})
    readings = [card for card in cards if not card.get("prefix_of_longer_title")]
    pending = state.setdefault("identity_pending", [])
    history = state.setdefault("identity_observations", [])
    def same_box(first, second):
        return all(abs(a - b) <= TARGET_GEOMETRY_TOLERANCE
                   for a, b in zip(first, second))
    for note in observations:
        history.append({**note, "capture": capture})
        if not any(same_box(note["card"], debt["card"]) for debt in pending):
            pending.append({**note, "previous": None})
    # A new section-assisted identity still owes two consecutive unique reads.
    for card in readings:
        if card.get('section_identity') and not any(same_box(card['card'], debt['card']) for debt in pending):
            prior = [row for row in state.get('section_previous', ())
                     if row['vehicle']['id'] == card['vehicle']['id']
                     and _same_target_card(row, card)]
            pending.append(dict(reason='section_identity_requires_two_frames',card=list(card['card']),
                                candidate_ids=[card['vehicle']['id']],
                                previous=prior[0] if len(prior) == 1 else None))
    # Retain only adjacent, unambiguous observations, even after discharge.
    state['section_previous'] = [row for row in readings if row.get('section_identity')
                                 and not any(same_box(row['card'], note['card']) for note in observations)
                                 and sum(same_box(row['card'], other['card']) for other in readings) == 1]
    remaining = []
    for debt in pending:
        candidates = [card for card in readings
                      if same_box(card["card"], debt["card"])
                      and (not debt["candidate_ids"]
                           or card["vehicle"]["id"] in debt["candidate_ids"])]
        # A second unresolved block at this location vetoes any apparent read.
        candidate = (candidates[0] if len(candidates) == 1 and not any(
            same_box(note["card"], debt["card"]) for note in observations) else None)
        previous = debt["previous"]
        if (candidate is not None and previous is not None
                and candidate["vehicle"]["id"] == previous["vehicle"]["id"]
                and _same_target_card(previous, candidate)):
            continue
        debt["previous"] = candidate
        remaining.append(debt)
    state["identity_pending"] = remaining
    return readings


def _fingerprint(cards: list[dict[str, Any]]) -> tuple[str, ...]:
    return tuple(row["vehicle"]["id"] for row in cards)


#: Largest movement, per coordinate and in 1280x720 pixels, tolerated between
#: two consecutive independent readings of the *same* target card (MA9-05N2).
#: The FE3 pair the scan must confirm moved its card by 2 px only while its name
#: was readable in both frames (card left 708 -> 706, click target 893 -> 891),
#: so 12 px is six times the observed OCR jitter.  This is a chosen tolerance,
#: not a claim about real movement: the 690 px of a page swipe is the *command*
#: coordinate difference of that large gesture, not a floor every real
#: displacement clears -- the live list can also shift by a few pixels.  It is
#: enough that the bound still cannot accept the clear cases: the neighbouring
#: column sits at least 320 px away and the second card row is 227 px below the
#: first, while the class and the row are checked independently of the margin.
TARGET_GEOMETRY_TOLERANCE = 12


def _target_read(cards: list[dict[str, Any]], target_id: str | None
                 ) -> tuple[dict[str, Any] | None, bool]:
    """One complete target card of ``cards``, and whether the id was claimed.

    ``cards`` only ever holds fully visible cards, so a target the right edge
    clips never reaches this helper.  A page that shows the id on two cards
    cannot say which one is the target: the card is then ``None`` while the id
    still counts as claimed, which keeps that ambiguous page from confirming
    anything.
    """
    if target_id is None:
        return None, False
    matches = [row for row in cards if row["vehicle"]["id"] == target_id]
    return (matches[0] if len(matches) == 1 else None), bool(matches)


class _TargetOnlyCards(list):
    """A current target receipt, explicitly NOT a stable page or swipe permission."""
    def __init__(self, cards, confirmation):
        super().__init__(cards)
        self.target_confirmation = confirmation


def _target_debts_disjoint(target, debts, target_id):
    """Unknown candidates, target candidates or overlapping regions still veto."""
    if target.get('prefix_of_longer_title') or target.get('inventory_only') or target.get('clipped'):
        return False
    box=target.get('card', [])
    if len(box)!=4 or len(target.get('target', []))!=2:
        return False
    x,y,w,h=box
    for debt in debts:
        ids=debt.get('candidate_ids')
        other=debt.get('card', [])
        if not ids or target_id in ids or len(other)!=4:
            return False
        a,b,c,d=other
        margin=TARGET_GEOMETRY_TOLERANCE
        if not (a+c+margin<x or x+w+margin<a or b+d+margin<y or y+h+margin<b):
            return False
    return True


def _same_target_card(first: dict[str, Any], second: dict[str, Any],
                      tolerance: int = TARGET_GEOMETRY_TOLERANCE) -> bool:
    """Whether two readings describe the same, unmoved target card.

    The class and both the card box and the click target have to agree within
    :data:`TARGET_GEOMETRY_TOLERANCE`; a name that merely repeats may not stand
    in for the target's geometry.
    """
    if first["class"] != second["class"]:
        return False
    a,b=first.get('section_identity'),second.get('section_identity')
    if a is not None or b is not None:
        if a is None or b is None or a['value']!=b['value']:
            return False
        if any(abs(x-y)>tolerance for x,y in zip(a['marker_box'],b['marker_box'])):
            return False
    return all(abs(before - after) <= tolerance
               for before, after in zip([*first["card"], *first["target"]],
                                        [*second["card"], *second["target"]]))


def _inventory_note(card: dict[str, Any], capture: int | None,
                    reason: str) -> dict[str, Any]:
    return {"id": card["vehicle"]["id"], "title": card["vehicle"]["title"],
            "class": card["class"], "card": list(card["card"]),
            "target": list(card["target"]), "capture": capture,
            "reason": reason}


def _inventory_sample(context: Any, catalog: list[dict[str, Any]], *,
                      attempts: int, interval: float, state: dict[str, Any]
                      ) -> tuple[np.ndarray | None, list[dict[str, Any]], bool,
                                 list[dict[str, Any]]]:
    """One inventory window in a page epoch shared across the two windows."""
    state.setdefault("confirmed", {})
    last: tuple[np.ndarray | None, list[dict[str, Any]], bool,
                list[dict[str, Any]]] = (None, [], False, [])
    for attempt in range(attempts):
        frame = _frame(context)
        if not _selection_title(context, frame):
            for card, capture in state["seen"].values():
                state["notes"].append(_inventory_note(card, capture, "selection_lost"))
            state.update(baseline={}, previous={}, seen={}, confirmed={})
            return None, [], False, []
        cards, clipped = _visible(context, frame, catalog)
        state["captures"] += 1
        capture = getattr(context, "current_frame", None)
        cards = _identity_gate(cards, state, capture)
        if not cards and state["identity_pending"]:
            state.update(baseline={}, previous={}, seen={}, confirmed={})
            last = (frame, cards, False, clipped)
            if attempt + 1 < attempts:
                wait_or_stop(context, interval)
            continue
        ids = _fingerprint(cards)
        current = dict(zip(ids, cards))
        previous = state["previous"]
        baseline = state["baseline"]
        shared = set(previous) & set(current)
        conflict = any(
            prior_id != vehicle_id
            and all(abs(a - b) <= TARGET_GEOMETRY_TOLERANCE
                    for a, b in zip([*prior["card"], *prior["target"]],
                                    [*card["card"], *card["target"]]))
            for prior_id, (prior, _capture) in state["seen"].items()
            for vehicle_id, card in current.items())
        contiguous = (not previous or bool(shared) and not conflict
                      and all(_same_target_card(previous[key], current[key])
                              and _same_target_card(baseline.get(key, previous[key]), current[key])
                              for key in shared))
        if not cards or len(current) != len(cards) or not contiguous:
            reason = ("empty_page" if not cards else "duplicate_identity"
                      if len(current) != len(cards) else "page_epoch_changed")
            for card, first_capture in state["seen"].values():
                state["notes"].append(_inventory_note(card, first_capture, reason))
            if len(current) != len(cards):
                for card in cards:
                    if ids.count(card["vehicle"]["id"]) > 1:
                        state["notes"].append(_inventory_note(
                            card, capture, "duplicate_identity"))
            state.update(baseline={}, previous={}, seen={}, confirmed={})
            if not cards or len(current) != len(cards):
                return frame, cards, False, clipped
        if not state["baseline"]:
            state["baseline"] = current.copy()
        for vehicle_id, card in current.items():
            state["baseline"].setdefault(vehicle_id, card)
        for vehicle_id, card in current.items():
            prior = state["seen"].get(vehicle_id)
            if prior is not None and not _same_target_card(prior[0], card):
                for old_card, first_capture in state["seen"].values():
                    state["notes"].append(_inventory_note(
                        old_card, first_capture, "identity_geometry_changed"))
                state.update(baseline=current.copy(), previous={}, seen={},
                             confirmed={})
                break
        for vehicle_id, card in current.items():
            prior = state["seen"].get(vehicle_id)
            if prior is None:
                state["seen"][vehicle_id] = (card, capture)
            elif vehicle_id not in state["confirmed"]:
                state["confirmed"][vehicle_id] = {
                    **card, "inventory_only": True,
                    "source_capture": capture,
                    "identity_capture_pair": [prior[1], capture]}
        state["previous"] = current
        last = (frame, cards, False, clipped)
        # Short pages get the full first-window budget: independently rolling
        # names can alternate even while the fixed cards remain in place.
        if (not state["identity_pending"] and state["confirmed"] and set(current) & set(state["confirmed"])
                and ((set(state["seen"]) <= set(state["confirmed"])
                      and (len(cards) >= 4 or state["captures"] >= attempts))
                     or state["captures"] >= 2 * attempts)):
            return frame, cards, True, clipped
        if attempt + 1 < attempts:
            wait_or_stop(context, interval)
    return last


def _sample_visible(context: Any, catalog: list[dict[str, Any]], *,
                    attempts: int = 4, interval: float = .18,
                    target_id: str | None = None,
                    target_state: list[dict[str, Any] | None] | None = None,
                    inventory_state: dict[str, Any] | None = None,
                    identity_state: dict[str, Any] | None = None,
                    ) -> tuple[np.ndarray | None, list[dict[str, Any]], bool,
                               list[dict[str, Any]]]:
    """Read a settled list page without trusting one animated OCR frame.

    Long vehicle names scroll inside their cards.  A name can therefore be
    absent or split in one OCR pass even though the garage itself did not
    move.  Prefer the most complete repeated fingerprint and only call the
    page stable when the same card set was observed at least twice.

    A target scan additionally accepts the target itself: two consecutive
    independent reads that name that one complete card and put its card box and
    click target within :data:`TARGET_GEOMETRY_TOLERANCE` are enough even when
    an unrelated neighbour's own rolling name changed between them, because the
    target is what this scan is about.  The returned frame is always the newest
    one, so the coordinates can never be stale.  A missing or ambiguous read and
    any larger movement break the run, and a window that read the target without
    confirming it is never reported as stable: a rolling name the OCR lost must
    not be mistaken for a car that is not on the page.  That is enforced on the
    early exit too -- once *this window* has claimed the id, a later whole-page
    repeat is no longer accepted as the settled page, because the seen target is
    exactly what such a page would otherwise silently erase.

    ``target_state`` is the small local continuity cell shared by the two
    windows of one :func:`_stable_sample_visible` call.  On entry it holds the
    target reading of the capture immediately before this window (``None`` at
    the first window), and on every return this window writes back the reading
    of its own *last actual capture*.  That is what keeps a real target run
    continuous across the artificial window boundary without ever promoting an
    older sighting to immediate predecessor.

    The last element is the clipped right-edge card of the chosen sample, kept
    apart from the fully visible cards so it can neither steady nor unsteady
    the page fingerprint.
    """
    if target_id is None:
        state = inventory_state if inventory_state is not None else {
            "baseline": {}, "previous": {}, "seen": {}, "confirmed": {},
            "notes": [], "captures": 0}
        return _inventory_sample(context, catalog, attempts=attempts,
                                 interval=interval, state=state)
    samples: list[tuple[np.ndarray, list[dict[str, Any]], tuple[str, ...],
                        list[dict[str, Any]]]] = []
    previous: tuple[str, ...] | None = None
    # The reading just before this window: a fresh call starts from nothing,
    # while the second window of one bounded call starts from the first
    # window's own last actual capture.
    previous_target = target_state[0] if target_state is not None else None
    identity_state = identity_state if identity_state is not None else {}
    claimed = False
    seen: tuple[np.ndarray, list[dict[str, Any]], list[dict[str, Any]]] | None = None
    for attempt in range(attempts):
        frame = _frame(context)
        if not _selection_title(context, frame):
            if target_state is not None:
                target_state[0] = None
            return None, [], False, []
        cards, clipped = _visible(context, frame, catalog)
        cards = _search_cards(context, cards, target_id, catalog)
        cards = _identity_gate(cards, identity_state, getattr(context, "current_frame", None))
        fingerprint = _fingerprint(cards)
        target_card, target_claimed = _target_read(cards, target_id)
        if target_claimed:
            claimed = True
            seen = (frame, cards, clipped)
        samples.append((frame, cards, fingerprint, clipped))
        # Most settled pages expose four complete cards. Two equal reads are
        # sufficient there; animated/partial pages retain the full retry budget.
        # A page whose id is ambiguous is not settled evidence, so it may not
        # steady the page either.  Neither may a whole-page repeat once this
        # window has already claimed the target: the id was seen and not yet
        # confirmed, so a page without it is not the settled page -- reading it
        # that way is how a seen target gets forgotten and the caller gets
        # authorised to swipe past it.
        target_stable = (target_card is not None and previous_target is not None
                         and _same_target_card(previous_target, target_card))
        capture = _context_flag(context, 'current_frame', None)
        previous_capture = identity_state.get('target_previous_capture')
        identity_state['target_previous_capture'] = capture
        if (_context_flag(context, 'enable_target_only_confirmation', False) is True
                and identity_state['identity_pending'] and target_stable
                and type(previous_capture) is int and type(capture) is int and capture!=previous_capture
                and _target_debts_disjoint(previous_target,[],target_id)
                and _target_debts_disjoint(target_card,identity_state['identity_pending'],target_id)):
            from copy import deepcopy
            confirmation=dict(kind='target_only',page_stable=False,allows_swipe=False,
                              target_id=target_id,previous_capture=previous_capture,capture=capture,
                              target=deepcopy(target_card),unresolved_identities=[
                                  {k:deepcopy(v) for k,v in debt.items() if k!='previous'}
                                  for debt in identity_state['identity_pending']])
            if target_state is not None:
                target_state[0]=target_card
            return frame,_TargetOnlyCards(cards,confirmation),False,clipped
        if not identity_state["identity_pending"] and (target_stable or (
                fingerprint == previous and len(cards) >= 4
                and not target_claimed and not claimed)):
            if target_state is not None:
                target_state[0] = target_card
            return frame, cards, True, clipped
        previous = fingerprint
        previous_target = target_card
        if attempt + 1 < attempts:
            wait_or_stop(context, interval)
    counts: dict[tuple[str, ...], int] = {}
    for _frame_value, _cards, fingerprint, _clipped in samples:
        if fingerprint:
            counts[fingerprint] = counts.get(fingerprint, 0) + 1
    repeated = {key for key, count in counts.items() if count >= 2}
    # Inventory has no target id to protect a newly read car.  A shorter
    # repeated OCR fingerprint must not hide a more complete singleton at the
    # end of the window; return that page as unstable so the second window can
    # confirm it before any swipe or assignment.
    candidates = (samples if target_id is None else
                  [sample for sample in samples if sample[2] in repeated] or samples)
    # Prefer a complete OCR pass; for ties use the newest coordinates.
    frame, cards, fingerprint, clipped = max(
        enumerate(candidates), key=lambda item: (len(item[1][1]), item[0]))[1]
    # Every route out of the loop hands the next window the target reading of
    # this window's last actual capture -- never the earlier capture that the
    # ``seen`` branch below returns, which would let the next window bridge a
    # gap the target was absent from.
    if target_state is not None:
        target_state[0] = previous_target
    if claimed:
        # The target was read in this window but never confirmed by two
        # consecutive consistent target reads, so the window may not report a
        # settled page that simply lacks it.  Return the pair of the newest
        # capture that named the target -- one capture, so frame and cards stay
        # consistent -- with ``stable`` false: nothing is ever opened or swiped
        # from an unverified window, and the caller keeps the sighting when it
        # weighs its second window.
        assert seen is not None
        return seen[0], seen[1], False, seen[2]
    return frame, cards, bool(fingerprint and fingerprint in repeated
                             and not identity_state["identity_pending"]), clipped


def _stable_sample_visible(context: Any, catalog: list[dict[str, Any]], *,
                           attempts: int = 4, interval: float = .18,
                           target_id: str | None = None,
                           sampling_notes: list[dict[str, Any]] | None = None,
                           inventory_evidence: dict[str, Any] | None = None,
                           ) -> tuple[np.ndarray | None, list[dict[str, Any]], bool,
                                      list[dict[str, Any]]]:
    """Give an animated page one extra complete sampling window before use.

    The two windows are one bounded budget of ``2 * attempts`` captures, not two
    independent votes.  A window that read the target without confirming it
    returns the capture that named it, and that sighting is carried into the
    second window: when the second window settles on the page without the
    target, the page is reported as unverified instead of as a settled page the
    target is simply not on.  A target the first window never named keeps the
    original whole-page rule unchanged, for inventory and target scans alike.

    The artificial window split does not break a real target run.  The first
    window hands the second one the target reading of its own *last actual
    capture*, so two consecutive readings that happen to straddle the boundary
    (the recorded capture 4 and capture 5) are still one run and confirm on the
    newest one.  A first window whose last capture did *not* name the target
    hands on ``None``, so a sighting from earlier in that window never stands in
    as the immediate predecessor: one reading after a gap stays one reading.
    Nothing survives the call -- the continuity cell is local, so every fresh
    call starts from ``None``.
    """
    if target_id is None:
        inventory = {"baseline": {}, "previous": {}, "seen": {},
                     "confirmed": {}, "notes": [], "captures": 0}
        frame, cards, stable, clipped = _sample_visible(
            context, catalog, attempts=attempts, interval=interval,
            target_id=None, inventory_state=inventory)
        if frame is not None and not stable:
            wait_or_stop(context, interval)
            frame, cards, stable, clipped = _sample_visible(
                context, catalog, attempts=attempts, interval=interval,
                target_id=None, inventory_state=inventory)
        if not stable and frame is not None:
            for vehicle_id, (card, capture) in inventory["seen"].items():
                if vehicle_id in inventory["confirmed"]:
                    continue
                inventory["notes"].append(_inventory_note(
                    card, capture, "page_unverified"))
        elif stable:
            for vehicle_id, (card, capture) in inventory["seen"].items():
                if vehicle_id not in inventory["confirmed"]:
                    inventory["notes"].append(_inventory_note(
                        card, capture, "identity_unconfirmed"))
        if sampling_notes is not None:
            sampling_notes.extend(inventory["notes"])
        if inventory_evidence is not None:
            inventory_evidence.update(
                confirmed_records=[inventory["confirmed"][key]
                                   for key in sorted(inventory["confirmed"])],
                identity_observations=inventory.get("identity_observations", []),
                unresolved_identities=[{key: value for key, value in debt.items()
                                        if key != "previous"}
                                       for debt in inventory.get("identity_pending", [])],
                current_epoch_seen_classes={card["class"]
                                            for card, _ in inventory["seen"].values()})
        return frame, cards, stable, clipped
    state: list[dict[str, Any] | None] = [None]
    identity: dict[str, Any] = {}
    def identity_evidence():
        if inventory_evidence is not None:
            inventory_evidence.update(
                identity_observations=identity.get("identity_observations", []),
                unresolved_identities=[{key: value for key, value in debt.items()
                                        if key != "previous"}
                                       for debt in identity.get("identity_pending", [])])
    frame, cards, stable, clipped = _sample_visible(
        context, catalog, attempts=attempts, interval=interval,
        target_id=target_id, target_state=state, identity_state=identity)
    identity_evidence()
    if frame is None or stable or isinstance(cards, _TargetOnlyCards):
        return frame, cards, stable, clipped
    seen = any(row["vehicle"]["id"] == target_id for row in cards)
    # Several simultaneous marquees can expose their full names at different
    # phases. Extend only the second stationary window of a guarded search.
    if (isinstance(context, GuardedDuelScan) and not seen and attempts == 4
            and identity.get("identity_pending")):
        attempts = 10
    wait_or_stop(context, interval)
    frame, cards, stable, clipped = _sample_visible(
        context, catalog, attempts=attempts, interval=interval,
        target_id=target_id, target_state=state, identity_state=identity)
    identity_evidence()
    if seen and stable and not any(row["vehicle"]["id"] == target_id
                                   for row in cards):
        return frame, cards, False, clipped
    return frame, cards, stable, clipped


def _gray_list(frame: np.ndarray) -> np.ndarray:
    return cv2.resize(cv2.cvtColor(frame[170:610], cv2.COLOR_BGR2GRAY), (160, 55))


def _result(status: str, pages: int, vehicles: list[dict[str, Any]],
            **extra: Any) -> dict[str, Any]:
    """Keep garage traversal and assignment completion as separate facts."""
    return {
        "status": status,
        "pages": pages,
        "vehicles": vehicles,
        "scan_complete": status in {"edge_reached", "class_boundary", "target_not_found"},
        "assignment_complete": status == "assigned",
        **extra,
    }


def _active_select_button(frame: np.ndarray) -> bool:
    """Reject a dimmed detail page even if its old button text still matches."""
    x, y, w, h = SELECT_ACTIVE_ROI
    button = frame[y:y+h, x:x+w]
    blue, green, red = (float(button[:, :, index].mean()) for index in range(3))
    bright_green = float((button[:, :, 1] > 180).mean())
    return bright_green >= .8 and green >= 180 and green - max(red, blue) >= 30


def _select_button_ready(context: Any, frame: np.ndarray) -> bool:
    """Require the detail button's template in its fixed ROI and active colour."""
    from .device_port import AndroidContextBridge

    if isinstance(context, AndroidContextBridge):
        hit, _score, _box = context.match_template(
            frame, SELECT_BUTTON_TEMPLATE, roi=SELECT_BUTTON_ROI, threshold=.9
        )
        return bool(hit and _active_select_button(frame))
    try:
        from maa.pipeline import JRecognitionType, JTemplateMatch

        detail = context.run_recognition_direct(
            JRecognitionType.TemplateMatch,
            JTemplateMatch(template=[SELECT_BUTTON_TEMPLATE], roi=SELECT_BUTTON_ROI,
                           threshold=[.9]),
            frame)
    except Exception:
        return False
    if not (detail and detail.hit and _active_select_button(frame)):
        return False
    if isinstance(context, GuardedDuelScan):
        labels = {row["text"].strip() for row in _ocr(context, frame, SELECT_BUTTON_ROI)
                  if row.get("confidence", 0) >= .90}
        return labels == {"选择"}
    return True


def _identity_evidence(evidence: list[dict[str, Any]], words: list[dict[str, Any]]) -> bool:
    """Add one frame's identity words to the bounded page evidence.

    Returns whether the frame contributed anything new, which is how the
    caller counts the distinct readable frames of one page.
    """
    fresh = False
    known = {(item["text"], tuple(item["box"])) for item in evidence}
    for item in words:
        signature = (item["text"], tuple(item["box"]))
        if signature in known:
            continue
        known.add(signature)
        evidence.append(item)
        fresh = True
    return fresh


def _detail_fragment(context, frame, words, catalog, expected_id):
    """Require a unique catalog match and a second read of the exact same title strip."""
    import re
    if len(words) != 2 or frame.shape != (720,1280,3):
        return None
    brand, model = sorted(words,key=lambda r:r["box"][1])
    if not (brand.get("confidence",0)>=.95 and 105<=brand["box"][1]<=120
            and 130<=model["box"][1]<=149 and model.get("confidence",0)>=.85):
        return None
    def key(s):
        return "".join(s.upper().split())
    text = key(model["text"])
    if len(text)<12 or not re.fullmatch("[A-Z0-9]+",text):
        return None
    zoom = cv2.resize(frame[132:163,169:412],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC)
    parts = sorted(_ocr(context,zoom,(0,0,zoom.shape[1],zoom.shape[0])),key=lambda r:r["box"][0])
    if (not parts or any(not .95<=r.get("confidence",0)<=1 for r in parts)
            or "".join(key(r["text"]) for r in parts)!=text):
        return None
    result = rolling_identity([brand,dict(model,confidence=min(r["confidence"] for r in parts))],catalog)
    if result and result["id"]==expected_id and result["confidence"]>=.95:
        return result
    return None


def _detail(context: Any, expected_id: str, catalog: list[dict[str, Any]], *, evidence_sink=None) -> dict[str, Any]:
    """Verify one detail page, with a bounded multi-frame name read.

    The detail title scrolls horizontally as well: the recorded frames read
    ``FORMULA E`` + ``GEN 3 EV0 CI`` and then ``3 EVO CHAMPIONSH`` for one car.
    The identity block is therefore accumulated over the bounded attempts of
    this one visit, and the rolling fallback only runs once at least two frames
    of the same page contributed words.  A frame that shows the garage list
    title instead clears the accumulation: fragments of two different pages must
    never be combined into one identity.
    """
    last_verified: dict[str, Any] | None = None
    evidence: list[dict[str, Any]] = []
    name_frames = 0
    for _ in range(DETAIL_ATTEMPTS):
        wait_or_stop(context, DETAIL_INTERVAL)
        frame = _frame(context)
        words = _ocr(context, frame, (160, 76, 300, 110))
        def emit(result=None, **extra):
            if evidence_sink is not None:
                from copy import deepcopy
                evidence_sink(frame.copy(), deepcopy({"attempt": _, "title_words": words,
                    "identity_words": evidence, "result": result, **extra}))
        if _selection_title(context, frame):
            evidence.clear()
            name_frames = 0
            emit(selection_page=True)
            continue
        if _identity_evidence(evidence, words):
            name_frames += 1
        observed = match_vehicle(words, catalog)
        if (isinstance(context, GuardedDuelScan) and observed and observed["id"]==expected_id
                and observed.get("confidence",0)<.95):
            observed = _detail_fragment(context,frame,words,catalog,expected_id) or observed
        if observed is None and name_frames >= 2:
            observed = rolling_identity(evidence, catalog)
        if (isinstance(context, GuardedDuelScan) and observed and observed["id"] == expected_id
                and observed.get("confidence", 0) < .95):
            # The final independent detail check requires .95 on both frames.
            # Keep collecting a scrolling title instead of prematurely accepting it.
            emit(weak_title=True)
            continue
        if observed and observed["id"] == expected_id:
            lower = _ocr(context, frame, (200, 560, 800, 150))
            occupied = any("已被放置" in row["text"] or "所在的赛道" in row["text"]
                           for row in lower)
            ratings = [(score, row.get("confidence", 0))
                       for row in _ocr(context, frame, (790, 90, 320, 90)
                                       if isinstance(context, GuardedDuelScan) else (900, 90, 210, 90))
                       if (score := _current_rating(row["text"].split("/", 1)[0]
                                                    if isinstance(context, GuardedDuelScan) else row["text"])) is not None]
            if ((not ratings or 100 <= ratings[0][0] < 1000)
                    and not isinstance(context, GuardedDuelScan) and not stopping(context)
                    and frame.shape == (720, 1280, 3)):
                # The narrow leading 1 may sit outside the OCR detector box.
                # Never synthesize digits. Require two reads of the full number.
                from .duel_vehicle_screen import _trusted_current_rating
                patch = frame[127:160, 900:1036]
                reads = []
                for factor in (2, 3):
                    if stopping(context):
                        break
                    zoom = cv2.resize(patch, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
                    reads.append(_trusted_current_rating(_ocr(context, zoom, (0, 0, zoom.shape[1], zoom.shape[0]))))
                if (len(reads) == 2 and reads[0] and reads[0] == reads[1]
                        and (not ratings or reads[0] % 1000 == ratings[0][0])):
                    ratings = [(reads[0], 1.)]
            rating = ratings[0][0] if ratings else None
            if isinstance(context, GuardedDuelScan) and (
                    len({score for score, _confidence in ratings}) != 1
                    or not any(.90 <= confidence <= 1 for _score, confidence in ratings)):
                return {"status": "detail_rating_unverified", "detail_vehicle": observed}
            stars_lit, star_slots = _detail_stars(frame)
            verified = {"status": "detail_verified", "occupied_elsewhere": occupied,
                        "select_available": False, "detail_vehicle": observed,
                        "detail_name_frames": name_frames,
                        "detail_identity_basis": observed.get("identity_basis", "title"),
                        "performance": rating, "stars_lit": stars_lit,
                        "star_slots": star_slots,
                        "star_row_confirmed": _confirmed_star_row(frame, stars_lit, star_slots)}
            if occupied:
                emit(verified, lower_words=lower, button_check="not_run_occupied")
                return verified
            if rating is None and not isinstance(context, GuardedDuelScan):
                last_verified = verified
                continue
            if _select_button_ready(context, frame):
                verified["select_available"] = True
                emit(verified, lower_words=lower, button_check="template_and_colour_passed")
                return verified
            emit(verified, lower_words=lower, button_check="template_or_colour_not_ready")
            last_verified = verified
        elif observed and (observed["confidence"] >= .95
                           or observed.get("identity_basis") == "rolling_fragment"):
            # A unique rolling reading of another car is evidence of the wrong
            # page, not an unclear one: it keeps the bounded retry.
            wrong = {"status": "wrong_detail", "detail_vehicle": observed}
            emit(wrong)
            return wrong
        else:
            emit()
    if last_verified is not None:
        return {**last_verified, "select_wait_timed_out": True}
    return {"status": "detail_not_verified"}


def _lineup_identity(context: Any, frame: np.ndarray,
                     catalog: list[dict[str, Any]]) -> dict[str, Any]:
    """Read only the expanded lineup cell's vehicle-name block of one frame.

    The page-wide ``(0, 170, 1280, 190)`` band used before this helper mixed
    the performance score and class letter (``4,837S``), the track names and
    the neighbouring collapsed cells into a single ``match_vehicle`` call, so
    the target's own name was never matched on its own.

    The block is right-anchored inside the expanded panel, so its position is
    taken from the read-only lineup observer's panel geometry instead of from a
    fixed page-wide band; that also moves it correctly on slots 2..5.  Nothing
    is filtered by text here, so a digit name (``004C``, ``370Z``) or a
    single-letter suffix (``Nevera R``) survives intact.  Returns the panel,
    the region that was read and the vehicle read there (``None`` when the
    block names no vehicle, or when no single expanded panel was found).
    """
    if isinstance(context, GuardedDuelScan) and context.ranked_panel is not None:
        # Already-ranked defense has dark car art across the usual bright
        # strip. Require the dedicated map and button proof for that session.
        panel = context.ranked_panel(frame)
    else:
        observed = observe_lineup_slot(frame)
        panel = observed["evidence"].get("panel") if observed and observed["expanded_slot"] else None
    if panel is None:
        return {"panel": None, "region": None, "vehicle": None}
    top, bottom = LINEUP_IDENTITY_BAND
    if isinstance(context, GuardedDuelScan):
        # Attack names extend below y=258. Use the same capture's full text
        # boxes to avoid clipping the second line or admitting the score.
        bottom = 270
    left = panel["right"] - LINEUP_IDENTITY_SPAN
    region = (left, top, panel["right"] - left, bottom - top)
    words = _ocr(context, frame, region)
    return {"panel": panel, "region": list(region),
            "vehicle": match_vehicle(words, catalog)}


def _finish_target(context: Any, card: dict[str, Any], page: int,
                   vehicles: list[dict[str, Any]], target_id: str,
                   catalog: list[dict[str, Any]], *, choose: bool,
                   expected_performance: int | None,
                   expected_stars: int | None,
                   verify_list_detail_rating: bool = True) -> dict[str, Any]:
    if card.get("prefix_of_longer_title") or card.get("inventory_only"):
        return _result("target_temporarily_unreadable", page, vehicles)
    guarded = isinstance(context, GuardedDuelScan)
    if guarded:
        # OCR can take longer than the animation. Never use its old click
        # coordinate without finding the same complete card on a fresh frame.
        fresh = _frame(context)
        if not _selection_title(context, fresh):
            return _result("selection_lost", page, vehicles)
        for retry in range(3):
            if retry:
                wait_or_stop(context, .18)
                fresh = _frame(context)
                if not _selection_title(context, fresh):
                    return _result("selection_lost", page, vehicles)
            cards, _ = _visible(context, fresh, catalog)
            cards = _search_cards(context, cards, target_id, catalog)
            current, _ = _target_read(cards, target_id)
            if current is None or not _same_target_card(card, current):
                return _result("card_changed", page, vehicles)
            before, now = card.get("performance"), current.get("performance")
            if ((not before or not before[1]) and (not now or not now[1])
                    and any(not score or (score[0] or 0) < 1000 for score in (before, now))
                    and (before or now or verify_list_detail_rating)
                    and current.get("class") in ("R", "S", "A", "B")):
                # A moving gold sheen drops interior digits too. Require the
                # full original score twice on this same unmoved plaque.
                from .duel_vehicle_screen import _trusted_current_rating
                left, top = current["card"][:2]
                patch = fresh[top+28:top+70, left+24:left+112]
                verified = []
                for scale in (2, 3):
                    if stopping(context):
                        return _result("stopped", page, vehicles)
                    zoom = cv2.resize(patch, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
                    verified.append(_trusted_current_rating(_ocr(context, zoom, (0,0,zoom.shape[1],zoom.shape[0]))))
                def compatible(score):
                    # Every digit of a truncated reading must still be visible
                    # in order. Never replace a contradictory full rating.
                    digits = iter(str(verified[0]))
                    return all(d in digits for d in str(score))
                if (verified[0] and verified[0] == verified[1]
                        and all(not s or not s[0] or compatible(s[0]) for s in (before, now))):
                    before = now = [verified[0], None]
                    current = dict(current, performance=now, rating_source="reconfirmed_full_score")
                else:
                    continue
            if now and now != before:
                # A dropped leading digit can only request a new frame. The
                # original full score still has to return before any click.
                if (before and before[0] and now[0] and 100 <= now[0] < 1000 <= before[0]
                        and before[0] % 1000 == now[0] and (not now[1] or now[1] == before[1])):
                    continue
                return _result("card_changed", page, vehicles)
            if (current and current.get("performance") and _target_debts_disjoint(
                    current, getattr(cards, "identity_observations", []), target_id)):
                break
        else:
            return _result("card_changed", page, vehicles)
        if is_duel_card_assigned_purple(fresh, *current["card"][:2]):
            return _result("occupied_elsewhere", page, vehicles)
        card = current
        if (len(current["performance"]) == 2 and current["performance"][1] is None
                and current["performance"][0] >= 1000 and current.get("class") in ("R","S","A","B")):
            # The isolated four digits may be the cap. Correct only when both
            # independent zooms recover the full fraction and explain the old read.
            left, top = current["card"][:2]
            patch = fresh[top+24:top+79, left+8:left+208]
            pairs = []
            for scale in (2, 3):
                if stopping(context):
                    return _result("stopped", page, vehicles)
                zoom = cv2.resize(patch, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
                pairs.append(_trusted_card_pair(_ocr(context, zoom, (0,0,zoom.shape[1],zoom.shape[0]))))
            if any(pairs):
                if pairs[0] != pairs[1] or current["performance"][0] not in pairs[0]:
                    return _result("card_changed", page, vehicles)
                card = dict(current, performance=list(pairs[0]), rating_source="two_scale_fraction")
        if (100 <= current["performance"][0] < 1000 and current.get("class") in ("R","S","A","B")):
            # A clipped score on a high-class card must be read independently
            # at two scales before the ordinary detail comparison.
            from .duel_vehicle_screen import _trusted_current_rating
            left, top = current["card"][:2]
            patch = fresh[top+24:top+79, left+8:left+208]
            reads = []
            for scale in (2, 3):
                if stopping(context):
                    return _result("stopped", page, vehicles)
                zoom = cv2.resize(patch, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
                reads.append(_trusted_current_rating(_ocr(context, zoom, (0,0,zoom.shape[1],zoom.shape[0]))))
            if reads[0] and reads[0] == reads[1]:
                card = dict(current, performance=[reads[0], None])
    if stopping(context) or not _click(context, *card["target"]):
        return _result("card_click_failed", page, vehicles)
    if choose:
        wait_or_stop(context, 1.2)
    detail = _detail(context, target_id, catalog)
    result = _result(detail["status"], page, vehicles,
                     **{key: value for key, value in detail.items() if key != "status"},
                     selected_card=card)
    if detail["status"] == "detail_verified":
        if verify_list_detail_rating:
            card_rating = card["performance"][0] if card["performance"] else None
            detail_rating = detail["performance"]
            clipped_thousands = (not guarded and card_rating is not None and detail_rating is not None
                                 and card_rating < 1000 <= detail_rating
                                 and detail_rating % 1000 == card_rating)
            if (card_rating is not None and detail_rating is not None
                    and card_rating != detail_rating and not clipped_thousands):
                result["status"] = "list_detail_rating_mismatch"
                return result
            if clipped_thousands:
                result["list_rating_clipped"] = True
        else:
            # Name-first single-slot route: the detail already names the exact
            # target, so only the *implicit* "list score == detail score"
            # equality is suspended.  The raw OCR reading is reported unchanged
            # and the disabled comparison is stated explicitly.
            result["list_detail_rating_compare"] = "disabled"
        if expected_performance is not None and detail["performance"] != expected_performance:
            result["status"] = "performance_mismatch"
            return result
        if expected_stars is not None and detail["stars_lit"] != expected_stars:
            result["status"] = "stars_mismatch"
            return result
        if choose and verify_list_detail_rating and (expected_performance is not None or guarded):
            for field in ("stars_lit", "star_slots"):
                if card.get(field) is not None and card[field] != detail.get(field):
                    result["status"] = "stars_mismatch"
                    return result
    if not choose or detail["status"] != "detail_verified":
        return result
    if detail["occupied_elsewhere"]:
        result["status"] = "occupied_elsewhere"
        return result
    if not detail["select_available"]:
        result["status"] = "select_unavailable"
        return result
    if guarded:
        # Require independent live detail and button observations before input.
        fresh = _detail(context, target_id, catalog)
        if (not detail.get("performance") or fresh["status"] != "detail_verified"
                or fresh.get("occupied_elsewhere") is not False
                or fresh.get("select_available") is not True
                or any(fresh.get(k) != detail.get(k) for k in ("performance", "stars_lit", "star_slots"))
                or any(d["detail_vehicle"].get("confidence", 0) < .95 for d in (fresh, detail))):
            result["status"] = "detail_changed"
            return result
        result["detail_rechecked"] = True
        result["stars_rechecked"] = (detail.get("star_row_confirmed") is True
                                     and fresh.get("star_row_confirmed") is True)
    if stopping(context) or not _click(context, 1139, 658):
        result["status"] = "select_click_failed"
        return result
    result["status"] = "assignment_unverified"
    identity: dict[str, Any] = {"panel": None, "region": None, "vehicle": None}
    for _ in range(10):
        wait_or_stop(context, .5)
        frame = _frame(context)
        changed = any("更换车辆" in row["text"]
                      for row in _ocr(context, frame, (470, 470, 720, 90)))
        identity = _lineup_identity(context, frame, catalog)
        displayed = identity["vehicle"]
        if changed and displayed and displayed["id"] == target_id:
            result["status"] = "assigned"
            result["assignment_complete"] = True
            break
    # Post-selection evidence: the same frame carries both the "back on the
    # lineup" cue above and this identity read, so a later failure can be told
    # apart from an unreadable or wrong-lineup cell.  Existing keys keep their
    # meaning.
    result["lineup_identity"] = identity
    return result


def _trusted_card_pair(rows):
    """Reject cropped fractions, rival numeric readings and low-confidence OCR."""
    import re
    from .duel_vehicle_screen import _fraction
    numbers = [r for r in rows if re.search(r"\d", r["text"])]
    if len(numbers) != 1 or numbers[0].get("confidence",0) < .90:
        return None
    text = numbers[0]["text"].translate(str.maketrans("，／．", ",/.")).strip()
    if re.fullmatch(r"[1-9][,.]?\d{3}\s*/\s*[1-9][,.]?\d{3}", text):
        return _fraction(text)
    return None


def _try_target(context: Any, card: dict[str, Any], page: int,
                vehicles: list[dict[str, Any]], target_id: str,
                catalog: list[dict[str, Any]], *, choose: bool,
                expected_performance: int | None,
                expected_stars: int | None,
                verify_list_detail_rating: bool = True,
                attempts: int = 2, terminal_on_failure: bool = False) -> dict[str, Any]:
    """Reacquire a card after a moving list opens a neighbouring detail."""
    if card.get("inventory_only") or card.get("prefix_of_longer_title"):
        return _result("target_temporarily_unreadable", page, vehicles)
    current = card
    last: dict[str, Any] | None = None
    for attempt in range(attempts):
        last = _finish_target(
            context, current, page, vehicles, target_id, catalog, choose=choose,
            expected_performance=expected_performance,
            expected_stars=expected_stars,
            verify_list_detail_rating=verify_list_detail_rating)
        last["target_attempts"] = attempt + 1
        if terminal_on_failure or isinstance(context, GuardedDuelScan):
            return last
        if last["status"] not in RETRYABLE_TARGET_STATUSES:
            return last
        if stopping(context) or not _click(context, 32, 25):
            return last
        wait_or_stop(context, 1.25)
        frame, cards, stable, _clipped = _stable_sample_visible(
            context, catalog, attempts=3, target_id=target_id)
        if frame is None:
            return _result("selection_lost", page, vehicles,
                           target_attempts=attempt + 1)
        if not stable:
            return _result("target_temporarily_unreadable", page, vehicles,
                           target_attempts=attempt + 1)
        replacement = next(
            (row for row in cards if row["vehicle"]["id"] == target_id), None)
        if replacement is None:
            return _result("target_temporarily_unreadable", page, vehicles,
                           target_attempts=attempt + 1)
        current = replacement
    assert last is not None
    return last


def assign_visible(context: Any, target_id: str, catalog: list[dict[str, Any]], *,
                   expected_performance: int | None = None,
                   expected_stars: int | None = None) -> dict[str, Any]:
    """Assign a target already visible on the current Duel garage page.

    This formal defence path keeps the strict default: the implicit list/detail
    rating equality stays verified (``_try_target``'s default ``True``).
    """
    frame = _wait_selection_frame(context)
    if frame is None:
        return _result("not_duel_selection", 0, [])
    evidence: dict[str, Any] = {}
    sampled_frame, cards, stable, clipped = _stable_sample_visible(
        context, catalog, attempts=3, target_id=target_id, inventory_evidence=evidence)
    if sampled_frame is None:
        return _result("not_duel_selection", 0, [], **evidence)
    if not stable:
        return _result("page_ocr_unverified", 0, [], **evidence)
    card = next((row for row in cards if row["vehicle"]["id"] == target_id), None)
    if card is None:
        # A target that is only there as the clipped right-edge card is not
        # visible: this path never re-positions, so its geometry stays unused.
        extra = {"clipped_target": clipped[0]} if clipped else {}
        return _result("target_not_visible", 0, cards, **extra, **evidence)
    result = _try_target(context, card, 0, cards, target_id, catalog, choose=True,
                         expected_performance=expected_performance,
                         expected_stars=expected_stars)
    result.update(evidence)
    return result


def scan(context: Any, vehicle_class: str, catalog: list[dict[str, Any]], *,
         target_id: str | None = None, choose: bool = False,
         max_pages: int = 25, expected_performance: int | None = None,
         expected_stars: int | None = None,
         page_hint: int | None = None,
         position_index: DuelPositionIndex | None = None,
         verify_list_detail_rating: bool = True) -> dict[str, Any]:
    """Scan from a class tab, dedupe overlapping pages, and stop at an edge.

    ``choose`` only assigns a verified, unoccupied car; it never starts a race.

    ``verify_list_detail_rating`` keeps the strict default.  Only when it is
    explicitly ``False`` does the scan skip the *implicit* "list current score
    must equal detail current score" comparison (and the resulting
    ``list_detail_rating_mismatch`` retry); an explicit ``expected_performance``
    or ``expected_stars`` is still enforced and the raw detail reading is
    reported unchanged with ``list_detail_rating_compare == "disabled"``.

    Coverage is bounded and observable: a clipped right-edge card whose visible
    name resolves uniquely is followed up with at most
    :data:`EDGE_REPOSITION_LIMIT` small re-positions per page (counted in
    ``edge_repositions``), and if that budget runs out before the card can be
    observed whole the scan returns ``edge_candidate_unresolved`` with
    ``scan_complete`` False instead of reporting a complete traversal or a
    missing target.  The page limit and the swipe budget stay in force.

    A GuardedDuelScan with a bound position_index may start at the next
    class boundary and work backwards. No hint supplies click coordinates.
    One fallback to the class head shares the original max_pages budget.
    """
    if type(choose) is not bool or type(max_pages) is not int:
        raise ValueError("choose must be boolean and max_pages must be an integer")
    if type(verify_list_detail_rating) is not bool:
        raise ValueError("verify_list_detail_rating must be boolean")
    if vehicle_class not in CLASS_X or not 1 <= max_pages <= 50:
        raise ValueError("unsupported Duel class or page limit")
    by_id = {row["id"]: row for row in catalog}
    if target_id is not None and (target_id not in by_id or by_id[target_id]["class"] != vehicle_class):
        raise ValueError("target vehicle is absent from this class")
    if choose and target_id is None:
        raise ValueError("choose requires a target vehicle")
    if ((expected_performance is not None and (type(expected_performance) is not int or expected_performance < 100))
            or (expected_stars is not None and (type(expected_stars) is not int or not 1 <= expected_stars <= 6))):
        raise ValueError("invalid expected performance or stars")
    if page_hint is not None and (type(page_hint) is not int or not 1 <= page_hint <= max_pages):
        raise ValueError("page_hint must be within the scan page limit")
    positioning = dict(anchor=vehicle_class, direction="forward", reason="regular",
                       page_hint=page_hint, reverse_swipes=0)
    reverse = None
    if target_id and position_index and isinstance(context, GuardedDuelScan):
        if stopping(context):
            return _result("stopped", 0, [])
        positioning.update(position_index.estimate(target_id, vehicle_class, max_pages))
        if positioning["direction"] == "reverse":
            reverse = ReverseProbe(position_index, vehicle_class, target_id, positioning)
    sampling_notes: list[dict[str, Any]] = []
    identity_observations: list[dict[str, Any]] = []
    unresolved_identities: list[dict[str, Any]] = []

    def finish(status: str, pages: int, vehicles: list[dict[str, Any]],
               **extra: Any) -> dict[str, Any]:
        return _result(status, pages, vehicles,
                       positioning=positioning,
                       sampling_notes=list(sampling_notes),
                       identity_observations=list(identity_observations),
                       unresolved_identities=list(unresolved_identities), **extra)

    def collect_identity(evidence, page):
        identity_observations.extend({**note, "page": page}
                                     for note in evidence.get("identity_observations", []))
        unresolved_identities[:] = [{**note, "page": page}
                                   for note in evidence.get("unresolved_identities", [])]

    frame = _wait_selection_frame(context)
    if frame is None:
        return finish("not_duel_selection", 0, [])
    if stopping(context) or not _click(context, CLASS_X[positioning["anchor"]], 103):
        return finish("class_click_failed", 0, [])
    wait_or_stop(context, 1.35 if isinstance(context, GuardedDuelScan) else .45)
    # Retain page_hint in the trace. No recorded page number can authorize
    # skipping a live observation or a batch of blind gestures.
    found: dict[str, dict[str, Any]] = {}
    previous: tuple[str, ...] | None = None
    previous_image: np.ndarray | None = None
    unchanged_swipes = 0
    class_index = CLASS_ORDER.index(vehicle_class)
    lower_classes = set(CLASS_ORDER[class_index + 1:])
    edge_repositions = 0
    for page in range(1, max_pages + 1):
        if stopping(context):
            return finish("stopped", page - 1, list(found.values()))
        page_notes: list[dict[str, Any]] = []
        inventory_evidence: dict[str, Any] = {}
        frame, cards, stable, clipped = _stable_sample_visible(
            context, catalog, target_id=target_id,
            sampling_notes=page_notes if target_id is None else None,
            inventory_evidence=inventory_evidence)
        # The left mail overlay can hide the first D car's brand at the class anchor.
        debts = inventory_evidence.get("unresolved_identities", [])
        if (page == 1 and not stable and frame is not None and debts
                and positioning["anchor"] == "D"
                and all(0 <= item["card"][0] <= 42 for item in debts)):
            if not _swipe_page(context, (560, 456, 632, 456, 650)):
                return finish("alignment_failed", page, [])
            wait_or_stop(context, .85)
            inventory_evidence = {}
            frame, cards, stable, clipped = _stable_sample_visible(
                context, catalog, target_id=target_id, inventory_evidence=inventory_evidence)
            positioning["aligned_left"] = True
        collect_identity(inventory_evidence, page)
        sampling_notes.extend({**note, "page": page} for note in page_notes)
        page_notes.clear()
        if frame is None:
            return finish("selection_lost", page - 1, list(found.values()))
        if isinstance(cards, _TargetOnlyCards):
            # Terminal target-only branch: never enters inventory, edge or swipe code.
            confirmation=cards.target_confirmation
            target,_claimed=_target_read(cards,target_id)
            unexpected={row['class'] for row in cards}-{vehicle_class}-lower_classes
            if (choose or target is None or target['class']!=vehicle_class or unexpected
                    or not _target_debts_disjoint(target,unresolved_identities,target_id)):
                return finish('target_only_refused',page,list(found.values()),target_confirmation=confirmation)
            outcome=_try_target(context,target,page,list(found.values()),target_id,catalog,
                                choose=False,expected_performance=expected_performance,
                                expected_stars=expected_stars,verify_list_detail_rating=verify_list_detail_rating,
                                attempts=1,terminal_on_failure=True)
            outcome.update(target_confirmation=confirmation,identity_observations=list(identity_observations),
                           unresolved_identities=list(unresolved_identities),page_stable=False,
                           target_only=True,fast_forward_swipes=0,edge_repositions=edge_repositions,
                           positioning=positioning)
            return outcome
        if not stable:
            # A target scan that read its car but never confirmed it lands here
            # too: nothing is opened and no page swipe is authorised on an
            # unconfirmed target.  The target id is reported so the two cases
            # stay diagnosable apart.
            extra = {"target_id": target_id} if target_id is not None else {}
            return finish("page_ocr_unverified", page, list(found.values()),
                           unstable_samples=2, **extra)
        if reverse is not None:
            decision = reverse.inspect(cards, clipped)
            if decision == "reverse":
                if page >= positioning["reverse_budget"]:
                    decision = "reverse_budget"
                elif not _unchanged_page(context, catalog, cards, target_id):
                    decision = "fingerprint_changed"
                else:
                    if not _swipe_page(context, REVERSE_SWIPE):
                        return finish("swipe_failed", page, [])
                    positioning["reverse_swipes"] += 1
                    wait_or_stop(context, .4)
                    continue
            if decision != "target_visible":
                # Drop the estimate once. Return only via a confirmed class
                # tab, spending the remainder of the original page budget.
                positioning["fallback"] = decision
                reverse = None
                if page >= max_pages:
                    return finish("page_limit", page, [])
                if not _selection_title(context, _frame(context)):
                    return finish("selection_lost", page, [])
                if stopping(context) or not _click(context, CLASS_X[vehicle_class], 103):
                    return finish("class_click_failed", page, [])
                wait_or_stop(context, .45)
                continue
            positioning["hit_page"] = page
        # The sampled page is handled as it is read -- page/class guards, the
        # inventory record and the current complete target -- and only then is
        # the bounded right-edge completion attempted.  A card the screen edge
        # clips is not readable here and the next fling can carry the list past
        # it, so a card whose visible name resolves uniquely over the whole
        # catalog gets a small, controlled re-position until it has had a full
        # observation.  Because the full target of this page is served first, a
        # car that is already visible whole is never slid away for an unrelated
        # edge card, and every complete observation is booked before the list
        # can move.  Nothing is clicked before a full observation: the clipped
        # row carries no usable geometry, and the swipe distance is never
        # assumed either.
        #
        # Every candidate that still owes a full observation is kept as a debt
        # until *that exact car* is seen whole.  It is never dropped because the
        # next frame's OCR lost it, because the fling overshot it, or because a
        # different candidate appeared: those all leave the page incompletely
        # covered, which is reported as such instead of as a complete traversal.
        owed: dict[str, dict[str, Any]] = {}
        edge_attempts = 0
        while True:
            if not cards:
                return finish("page_ocr_unverified", page, list(found.values()),
                               edge_repositions=edge_repositions)
            target_cards = [row for row in cards if row["class"] == vehicle_class]
            confirmed = (inventory_evidence.get("confirmed_records", [])
                         if target_id is None else [])
            epoch_classes = (inventory_evidence.get("current_epoch_seen_classes", set())
                             if target_id is None else {row["class"] for row in cards})
            foreign_classes = {row_class for row_class in epoch_classes
                               if row_class != vehicle_class}
            unexpected = foreign_classes - lower_classes
            if unexpected:
                return finish("class_or_ocr_unverified", page, list(found.values()),
                               visible=cards, unexpected_classes=sorted(unexpected),
                               edge_repositions=edge_repositions)
            # A transition page can contain the tail of the requested class and
            # the head of the next one.  Keep its requested-class cards and stop
            # only on a stable page containing lower classes alone.
            next_class_card = next((row for row in cards
                                    if row["class"] in lower_classes), None)
            at_boundary = (vehicle_class not in epoch_classes
                           and bool(foreign_classes) and stable)
            inventory_targets = ([row for row in confirmed
                                  if row["class"] == vehicle_class]
                                 if target_id is None else target_cards)
            fingerprint = (tuple(sorted(_fingerprint(inventory_targets)))
                           if target_id is None else _fingerprint(target_cards))
            for row in inventory_targets:
                found.setdefault(row["vehicle"]["id"], {**row, "page": page})
            if not at_boundary and target_id in fingerprint:
                card = next(row for row in target_cards
                            if row["vehicle"]["id"] == target_id)
                result = _try_target(
                    context, card, page, list(found.values()), target_id, catalog,
                    choose=choose, expected_performance=expected_performance,
                    expected_stars=expected_stars,
                    verify_list_detail_rating=verify_list_detail_rating)
                result["fast_forward_swipes"] = 0
                result["positioning"] = positioning
                result["edge_repositions"] = edge_repositions
                result["sampling_notes"] = list(sampling_notes)
                result["identity_observations"] = list(identity_observations)
                result["unresolved_identities"] = list(unresolved_identities)
                if reverse is not None or result["status"] != "target_temporarily_unreadable":
                    return result
            for row in clipped:
                vehicle_id = row["vehicle"]["id"]
                if isinstance(context, GuardedDuelScan) and target_id and vehicle_id != target_id:
                    continue
                if (row["class"] == vehicle_class and vehicle_id not in found
                        and vehicle_id not in owed):
                    owed[vehicle_id] = row
            for vehicle_id in [key for key in owed if key in fingerprint]:
                del owed[vehicle_id]
            if at_boundary:
                # A lower-class page is only a real boundary when nothing on the
                # previous page still owes a full observation.  Otherwise the
                # owed car was carried out of view and the traversal is
                # incomplete, not a finished one.
                if owed:
                    return finish("edge_candidate_unresolved", page,
                                   list(found.values()),
                                   edge_candidate=next(iter(owed.values())),
                                   edge_repositions=edge_repositions,
                                   boundary_reason="edge_candidate_overshot")
                status = "target_not_found" if target_id else "class_boundary"
                return finish(status, page - 1, list(found.values()),
                               boundary_reason="next_class",
                               edge_repositions=edge_repositions,
                               next_class=(next_class_card["class"]
                                           if next_class_card is not None else None))
            if not owed:
                break
            if edge_attempts >= EDGE_REPOSITION_LIMIT:
                return finish("edge_candidate_unresolved", page,
                               list(found.values()),
                               edge_candidate=next(iter(owed.values())),
                               edge_repositions=edge_repositions,
                               boundary_reason="edge_reposition_budget")
            differences = []
            if isinstance(context, GuardedDuelScan) and not _unchanged_page(
                    context, catalog, cards, target_id, edge_ids=owed,
                    rolling_retries=3, reference=frame, differences=differences):
                return finish("edge_changed", page, list(found.values()),
                              edge_repositions=edge_repositions, fingerprint_diff=differences)
            edge_attempts += 1
            edge_repositions += 1
            if not _swipe_page(context, EDGE_REPOSITION_SWIPE):
                return finish("swipe_failed", page - 1, list(found.values()),
                               edge_candidate=next(iter(owed.values())),
                               edge_repositions=edge_repositions)
            wait_or_stop(context, EDGE_REPOSITION_INTERVAL)
            frame, cards, stable, clipped = _stable_sample_visible(
                context, catalog, target_id=target_id,
                sampling_notes=page_notes if target_id is None else None,
                inventory_evidence=inventory_evidence)
            collect_identity(inventory_evidence, page)
            sampling_notes.extend({**note, "page": page} for note in page_notes)
            page_notes.clear()
            if frame is None:
                return finish("selection_lost", page - 1, list(found.values()),
                               edge_candidate=next(iter(owed.values())),
                               edge_repositions=edge_repositions)
            if not stable:
                return finish("page_ocr_unverified", page, list(found.values()),
                               unstable_samples=2,
                               edge_candidate=next(iter(owed.values())),
                               edge_repositions=edge_repositions)
        if previous is not None and fingerprint == previous:
            if float(np.mean(cv2.absdiff(_gray_list(previous_image), _gray_list(frame)))) < 3:
                unchanged_swipes += 1
            else:
                unchanged_swipes = 0
        else:
            unchanged_swipes = 0
        if unchanged_swipes >= 2:
            status = "target_not_found" if target_id else "edge_reached"
            return finish(status, page, list(found.values()),
                           boundary_reason="list_edge", edge_repositions=edge_repositions)
        if page == max_pages:
            break
        if isinstance(context, GuardedDuelScan):
            # Long names scroll even on stationary cards. Re-read only, never
            # move until a fresh frame agrees with the original fingerprint.
            differences = []
            if not _unchanged_page(context, catalog, cards, target_id, rolling_retries=6,
                                   reference=frame, differences=differences):
                return finish("fingerprint_changed", page, list(found.values()), fingerprint_diff=differences,
                              edge_repositions=edge_repositions)
        previous, previous_image = fingerprint, frame
        gesture = (1090, 480, 525, 480, 540) if isinstance(context, GuardedDuelScan) else PAGE_SWIPE
        if not _swipe_page(context, gesture):
            return finish("swipe_failed", page, list(found.values()),
                           edge_repositions=edge_repositions)
        wait_or_stop(context, 1.1 if isinstance(context, GuardedDuelScan) else .4)
    return finish("page_limit", max_pages, list(found.values()),
                   edge_repositions=edge_repositions)
