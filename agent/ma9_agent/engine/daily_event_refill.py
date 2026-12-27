"""Boundary between daily race selection and an explicitly authorized ticket service.

The ordinary race permit is never valid here. A service can only run on the
detail page reached from a specific unfinished event with a usable car. The
normal launch path starts over with fresh observations after the service exits.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..daily_event_screen import image_folder
from .car_picker import PickerStatus, candidate_keys, canonical_car_key
from .chart import Fail, Finish, Go, Run, Wait
from .evidence import Car, Observation, Risk, Sighting
from .gateway import Stopped
from .purse import balance_of
from .recovery import Fault, FaultError, game_day

if TYPE_CHECKING:
    from ..event_refill import EventRefiller, TicketHome
    from .host import Host


@dataclass(frozen=True)
class RefillRequest:
    event: str
    identity: str
    cost: int
    tickets: int
    balance: tuple[int, int]
    session: str
    service: EventRefiller


def prepare_if_allowed(run: Run, now: Sighting, event: str, identity: str | None) -> bool:
    """A low meter permits checking the car, never a purchase or a race start."""
    memo = run.memo
    ref = getattr(memo.port, "ticket_refiller", None)
    if (memo.preview or memo.refill_attempted or not callable(getattr(ref, "refill", None))
            or run.launched or run.race is not None or run.permit is not None
            or not isinstance(identity, str) or not identity.strip()
            or event not in (*"DCBAS", "hunt", "hunt_rank", "condition") or event != getattr(memo.port, "event_arg", None)
            or not now.complete or now.obs.ocr_reused or now.obs.reused_from is not None
            or now.read.provisional or now.risk.level > Risk.GLYPH):
        return False
    cost, left = now.facts.get("ticket_cost"), now.facts.get("tickets")
    allowed = (2,) if event == "hunt_rank" else (1, 2) if event in ("hunt", "condition") else (1,)
    if event == "hunt_rank" and (now.facts.get("event_kind") != event or now.facts.get("rank_status") != "new"):
        return False
    wallet = balance_of(now.facts)
    if (type(cost) is not int or cost not in allowed or type(left) is not int or not 0 <= left < cost
            or not wallet or wallet != run.purse.known or "选车" not in now.read.controls):
        return False
    memo.refill_request = RefillRequest(event, identity, cost, left, wallet, run.purse.session, ref)
    return True


def _eligible_car(memo, req: RefillRequest) -> bool:
    picked = memo.selection
    if (picked is None or picked.status is not PickerStatus.READY or picked.car is None
            or type(picked.car.fuel) is not int or picked.car.fuel <= 0
            or picked.candidate is None or picked.candidate.uncertain or not picked.candidate.playable):
        return False
    keys = candidate_keys(picked.candidate)
    if req.event == "hunt_rank":
        return (memo.car_title == req.identity and canonical_car_key(req.identity) in keys
                and not memo.port.hunt_session.entered and not memo.port.hunt_session.stopped)
    if req.event == "hunt":
        hunt = getattr(memo.port, "hunt_session", None)
        if hunt and (hunt.stopped or not hunt.plan or not hunt.plan.accepts(
                picked.facts.get("vehicle_title"), picked.car.score)):
            return False
        return bool(memo.car_title and memo.car_title == req.identity)
    if req.event == "condition":
        return any(
            c.actionable and (not c.car or canonical_car_key(c.car) in keys and not memo.stop_loss.is_blocked(c.car))
            for c in memo.before_cards
        )
    return bool(keys & {canonical_car_key(name) for name in memo.pending_cars})


def _detail(memo, req: RefillRequest, seen: Sighting) -> TicketHome | None:
    """Read the selected car and ticket meter without requiring a lit Start button."""
    from ..event_refill import TicketHome

    if (seen.page != "detail" or not seen.complete or seen.obs.ocr_reused or seen.obs.reused_from is not None
            or seen.read.provisional or seen.raw.level is not Risk.CLEAR or not _eligible_car(memo, req)):
        return None
    facts = seen.facts
    price, left = facts.get("price"), facts.get("tickets")
    car, wallet = Car.of(facts), balance_of(facts)
    if (not wallet or facts.get("blocked") or type(price) is not int or price != req.cost
            or type(left) is not int or not 0 <= left <= 10 or facts.get("touchdrive") is not True
            or type(car.fuel) is not int or type(car.tank) is not int or not 0 < car.fuel <= car.tank
            or car.doubt(memo.selection.car) or type(car.score) is not int or car.score <= 0):
        return None
    identity = (req.event, req.identity, car.figures, car.score, car.tank)
    return TicketHome(identity=identity, cost=price, tickets=left, balance=wallet)


def check_detail(run: Run, now: Sighting) -> Fail | Wait | Go:
    """Do not enter the service until the detail corroborates the hub and the selected car."""
    memo, req = run.memo, run.memo.refill_request
    if (req is None or memo.preview or not memo.hub_seen or memo.event_identity != req.identity
            or memo.refill_attempted or run.race is not None or run.permit is not None or run.launched
            or req.session != run.purse.session or memo.port.ticket_refiller is not req.service):
        return Fail(Fault.HOST, "refill_context_changed")
    balance = run.purse.read(now.facts)
    detail = _detail(memo, req, now)
    if detail is None or balance is None:
        return Wait("refill_detail_unconfirmed")
    if detail.tickets < req.tickets or balance != req.balance:
        return Fail(Fault.WALLET, "refill_resources_changed")
    if detail.tickets >= req.cost:
        memo.refill_request = None
        memo.tickets_before = detail.tickets
        run.purse.interrupt()
        return Go("launch")
    memo.refill_home = detail
    return Go("refill")


def post_refill_guard(run: Run, now: Sighting) -> Fail | Wait | None:
    """A changed confirmed car or ticket meter is not a retryable picker failure."""
    memo = run.memo
    req, receipt = memo.refill_request, memo.refill_home
    if req is None or receipt is None:
        return Fail(Fault.HOST, "refill_receipt_missing")
    if now.facts.get("pulse") is True or any(now.facts.get(k) is None for k in (
            "price", "tickets", "figures", "score", "tank", "fuel", "blue_tokens", "coins")):
        if run.elapsed < 12 and now.raw.level is Risk.CLEAR and not now.facts.get("blocked"):
            return Wait("refill_detail_settling")
        return Fail(Fault.HOST, "refill_unconfirmed")
    current = _detail(memo, req, now)
    if current is None or current.identity != receipt.identity or current.tickets < receipt.tickets:
        return Fail(Fault.WALLET, "refill_resources_changed")
    if run.streak < 3:
        return Wait("refill_detail_settling")
    return None


def _invoke(host: Host, run: Run, req: RefillRequest, before: TicketHome) -> TicketHome | None:
    """Give the service only current-frame readers and the host's guarded input channel."""
    from ..event_refill import TicketRefillError

    def check():
        host.observer.check()
        if (host.ledger.current is not None or host.ledger.veto() or not host.input_guard.is_ready()
                or run.permit is not None or run.launched or run.purse.session != req.session
                or run.day != game_day(run.clock.wall()) or run.elapsed >= 120
                or run.memo.preview or run.memo.port.ticket_refiller is not req.service
                or run.memo.event_identity != req.identity or run.memo.port.event_arg != req.event):
            raise TicketRefillError("补票授权失效，已停止")

    def capture():
        check()
        frame = host.observer.glance().frame
        rows = host.read(frame)
        check()
        return frame, rows

    def identify(frame, rows):
        seen = host.catalog.read(Observation(0, run.clock.monotonic(), frame, tuple(rows)))
        detail = _detail(run.memo, req, seen)
        return detail if detail is not None and detail.identity == before.identity else None

    check()
    after = req.service.refill(before, capture=capture, read_line=host.read_line, tap=host.tap,
                               identify=identify, check=check, images=image_folder(host.root), sleep=host.clock.sleep)
    check()
    return after


def perform_refill(run: Run) -> Fail | Finish | Go:
    """An interrupted or unverified transaction must not be retried by the campaign."""
    from ..event_refill import TicketHome, TicketRefillError

    memo, req, before = run.memo, run.memo.refill_request, run.memo.refill_home
    if req is None or before is None or memo.refill_attempted or before.tickets >= req.cost:
        return Fail(Fault.HOST, "refill_not_requested")
    memo.refill_attempted = True
    try:
        after = _invoke(memo.port.host, run, req, before)
        if after is None:
            return Finish("empty", dict(reason="insufficient_tickets", tickets=before.tickets, ticket_cost=req.cost))
        if (not isinstance(after, TicketHome) or after.identity != before.identity
                or type(after.cost) is not int or after.cost != req.cost or type(after.tickets) is not int
                or not req.cost <= after.tickets <= 10 or run.race is not None or run.permit is not None
                or run.launched or req.session != run.purse.session or run.purse.known != before.balance
                or type(after.balance) is not tuple or len(after.balance) != 2
                or any(type(n) is not int or n < 0 for n in after.balance)):
            return Fail(Fault.WALLET, "refill_unconfirmed")
        if after.balance[0] < before.balance[0]:
            run.purse.accept_refill(before, after, req.service)
        else:
            run.purse.check(after.balance)
            run.purse.interrupt()
        memo.tickets_before = after.tickets
        memo.refill_home = after
        run.log("event_refill", verified=True)
        return Go("launch")
    except Stopped:
        raise
    except TicketRefillError:
        return Fail(Fault.WALLET, "refill_unconfirmed")
    except FaultError as exc:
        return Fail(Fault.WALLET, exc.reason)
    except Exception as exc:
        run.log("event_refill", verified=False, error=type(exc).__name__)
        return Fail(Fault.HOST, "refill_service_failed")
