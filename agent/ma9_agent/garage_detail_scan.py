"""Bounded inline excursions during an opt-in user garage scan. No standalone input path."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from . import garage_detail_screen as screen
from .screen_risk import review_delay
from .user_garage_processing import account_key, effective_catalog, verified_preparation

VISIT_LIMIT = 72
RECHECK_LIMIT = 24
PHASE_FRAMES = 5
# On archived sweeps the first frame was usually still moving and the next
# capture began about 0.29 s after swipe completion. Time never proves rest.
SETTLE_SECONDS = .32
EXTRA_SEGMENTS = VISIT_LIMIT + RECHECK_LIMIT
OUTER_SECONDS = 1800
DETAIL = "garage_detail_unverified"
RETURN = "garage_return_unverified"
GUARD = "garage_detail_guard"
LIMIT = "garage_detail_limit"


@dataclass(frozen=True)
class VisitPort:
    """Closures scoped to one verified witness request. No controller is retained."""
    guard: Callable
    ready: Callable
    wait: Callable
    capture: Callable
    tap: Callable


def _jobs(samples):
    return [s["frame"]["native_job_id"] for s in samples]


class DeepScan:
    """One scan, one account, one way through the list. Never reload old click plans."""

    def __init__(self, root, session, recognize, message):
        catalog, _, digest, *_ = effective_catalog(root)
        self.catalog = catalog["vehicles"]
        self.bounds = screen.vehicle_bounds(root, self.catalog)
        self.binding = dict(scan_id=session["scan_id"], account_key=account_key(session["account_label"]),
                            catalog_sha256=digest)
        self.recognize, self.message = recognize, message
        self.visited = {}
        self.attempts = self.rechecks = 0
        self.retry_at = self.returned = self.wallet = None
        self.limited = self.announced = False

    def summary(self):
        return dict(**self.binding, attempted=self.attempts, rechecks=self.rechecks, limited=self.limited)

    @property
    def swipe_delay(self):
        return .02 if self.limited else SETTLE_SECONDS

    def _limit(self, port):
        if not self.limited:
            self.limited = True
            port.guard()
            self.message(LIMIT)
            port.guard()

    def _recheck(self, position, port, report, cause):
        # Start a fresh scope at the same position; never count a resample as a swipe.
        if self.retry_at == position or self.rechecks >= RECHECK_LIMIT:
            if cause == "guard":
                raise RuntimeError(GUARD)
            if cause == "stale":
                raise RuntimeError(DETAIL)
            self.retry_at = None
            return False
        self.retry_at = position
        self.rechecks += 1
        report["detail_recheck"] = cause
        port.wait(SETTLE_SECONDS)
        return True

    def inspect(self, samples, position, preparation, report, port):
        """True ends this segment without a swipe. Continue only on a brand-new list pair."""
        port.guard()
        previous, current = [s["image"] for s in samples]
        new = screen.slots(current)
        old = screen.slots(previous)
        returning = self.returned is not None
        if returning:
            anchor, box, other = self.returned
            for image, boxes in ((previous, old), (current, new)):
                if not all(screen.matched_slot(anchor, image, b, boxes) for b in (box, other)):
                    raise RuntimeError(RETURN)
        fresh = [] if self.limited else list(screen.candidates(current, new, self.visited.values()))
        retry = self.retry_at == position
        if not fresh and not retry and not returning:
            return False
        if not verified_preparation(preparation, preparation.get("session_id")):
            raise RuntimeError(DETAIL)
        prepare_id = preparation["session_id"]

        def ocr(image, roi, **kwargs):
            port.guard()
            words = self.recognize(image, roi, **kwargs)
            port.guard()
            return words
        ocr.named_model_pins = getattr(self.recognize, "named_model_pins", {})

        confirmed = []
        for box in fresh:
            other = screen.matched_slot(current, previous, box, old)
            if other and (near := screen.neighbor(current, previous, box, new, old)):
                confirmed.append((other, box, near))
        if not confirmed and not retry and not returning and self.rechecks < RECHECK_LIMIT:
            return self._recheck(position, port, report, "motion")

        # No input (including a forward swipe) through a suspect screen. Recovery
        # requires another pair of clean independent jobs at the same position.
        readings = []
        for image in (previous, current):
            words = ocr(image, screen.FULL)
            cards = (screen.read_list(image, self.catalog, prepare_id, ocr)
                     if confirmed or screen.has_upgrade_label(words) else [])
            wallet = screen.guard_wallet(image, words, cards)
            if not wallet or not screen.list_layout(image, words) or (self.wallet and wallet != self.wallet):
                return self._recheck(position, port, report, "guard")
            if self.wallet is None:
                self.wallet = wallet
            readings.append(cards)
        self.returned = None
        for first, box, near in confirmed:
            target = screen.list_target(current, readings[1], box, self.catalog, self.bounds)
            if not target or target["vehicle_id"] in self.visited:
                continue
            if target != screen.list_target(previous, readings[0], first, self.catalog, self.bounds):
                continue
            if not self.announced:
                self.announced = True
                port.guard()
                self.message("checking")
                port.guard()
            if not port.ready(samples, 15.):
                return self._recheck(position, port, report, "stale")
            self.retry_at = None
            self.attempts += 1
            visit = report["detail_visit"] = dict(target=target, before=_jobs(samples), boxes=[first, box],
                                                   neighbor=near, result="incomplete")
            port.tap("open", samples, (box[0]+screen.PHOTO[0], box[1]+screen.PHOTO[1]))
            detail, stars = self._read_detail(port, visit, ocr, current, new, box, target)
            port.tap("back", detail, screen.BACK)
            self._verify_return(port, visit, ocr, current, box, near, target, prepare_id)
            visit["result"] = "confirmed" if stars else "stars_unverified"
            self.visited[target["vehicle_id"]] = screen.artwork(current, box)
            self.returned = current, box, near
            if self.attempts >= VISIT_LIMIT:
                self._limit(port)
            return True
        if not port.ready(samples, 0.):
            return self._recheck(position, port, report, "stale")
        self.retry_at = None
        return False

    def _observe(self, port, phase, ocr, probe, accept):
        """Only consecutive clean jobs can jointly authorize a decision."""
        streak = []
        risk = False
        clean = 0
        for index in range(PHASE_FRAMES):
            port.wait(.46 if not index else review_delay(.16, index-1))
            sample = port.capture(phase)
            frame = sample["image"]
            words = ocr(frame, screen.FULL)
            wallet, value = probe(frame, words)
            if not wallet or wallet != self.wallet:
                streak.clear()
                risk, clean = True, 0
                continue
            clean += 1
            if clean >= 2:
                risk = False
            if value is None:
                streak.clear()
                continue
            streak.append((sample, value))
            if len(streak) < 2:
                continue
            length = accept(streak, index == PHASE_FRAMES-1)
            if length and port.ready([s for s, _ in streak[-2:]], 0.):
                chosen = streak[-length:]
                if len(set(_jobs([s for s, _ in chosen]))) != length:
                    break
                return chosen
        raise RuntimeError(GUARD if risk else DETAIL if phase == "detail" else RETURN)

    def _read_detail(self, port, visit, ocr, before, boxes, box, target):
        seen = set()

        def probe(frame, words):
            wallet = screen.guard_wallet(frame, words)
            if wallet != self.wallet:
                return wallet, None
            result = screen.read_detail(frame, words, target, before, box, boxes, ocr)
            if result and result["stars"]:
                seen.add(tuple(result["stars"]))
            return wallet, result

        def identified(streak, final):
            readings = [v for _, v in streak]
            stars = readings[-1]["stars"]
            if not final and not (stars and stars == readings[-2]["stars"] and stars[1] == target["cap"]):
                return 0
            length = screen.title_frames(readings, target, self.catalog)
            if length:
                pixels = {s["frame"]["witness_provenance"]["frame_sha256"] for s, _ in streak[-length:]}
                if len(pixels) == length:
                    return length
            return 0

        chosen = self._observe(port, "detail", ocr, probe, identified)
        samples, readings = zip(*chosen)
        stars = readings[-1]["stars"]
        verified = len(seen) == 1 and stars and stars == readings[-2]["stars"] and stars[1] == target["cap"]
        visit.update(detail=_jobs(samples[-2:]), title_jobs=_jobs(samples), readings=list(readings))
        return samples[-2:], stars if verified else None

    def _verify_return(self, port, visit, ocr, before, box, near, target, preparation):
        def probe(frame, words):
            if not screen.list_layout(frame, words):
                return screen.guard_wallet(frame, words), None
            boxes = screen.slots(frame)
            current = screen.matched_slot(before, frame, box, boxes)
            if not current or not screen.matched_slot(before, frame, near, boxes):
                return screen.guard_wallet(frame, words), None
            cards = screen.read_list(frame, self.catalog, preparation, ocr)
            wallet = screen.guard_wallet(frame, words, cards)
            if screen.list_target(frame, cards, current, self.catalog, self.bounds) != target:
                return wallet, None
            return wallet, current

        def stable(streak, final):
            (first, left), (second, right) = streak[-2:]
            return 2 if screen.same_slot(first["image"], second["image"], left, right) else 0

        chosen = self._observe(port, "return", ocr, probe, stable)
        samples, boxes = zip(*chosen)
        visit.update(returned=_jobs(samples), return_boxes=list(boxes))
