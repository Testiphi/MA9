"""Daily Car Loot consumes no event tickets. Never request a refill for this job."""
from __future__ import annotations

from dataclasses import replace

from .chart import Fail, Go, Press, Wait
from .gateway import Effect, Verdict
from .recovery import Fault

TICKETS_PER_RACE = 0


def gallery_entry(memo, label, state):
    """A timed pass claim can award cards and return to a separate Enter action."""
    claim = label == "领取" and state == "claim_ready"
    if label != "进入" and not claim and not (label == "领取" and state is None):
        return Go("gallery_seek")
    attempts = getattr(memo, "claim_attempts" if claim else "entry_attempts", 0)
    if attempts >= 2:
        return Fail(Fault.HOST, "loot_entry_unconfirmed")

    def dispatched(_facts, _sent):
        if claim:
            memo.claim_attempts += 1
        else:
            memo.entry_attempts += 1

    then = "entry_wait" if label == "进入" or claim else None
    return Press("战利品入口", Effect.OPEN, then=then, on_dispatch=dispatched)


def conflicting_cost(facts):
    """Check only this race's charge. The top meter and previous job's shortage are irrelevant."""
    for field in ("price", "ticket_cost"):
        amount = facts.get(field)
        if amount is not None and (type(amount) is not int or amount != TICKETS_PER_RACE):
            return True
    return False


def confirm_aligned_zero(seen, images, read_line):
    obs, facts = seen.obs, seen.facts
    controls = seen.read.controls
    if "发车" not in controls:
        # Only after both badge positions prove zero, recheck the lit face without the ticket digit.
        from .mp_pages import _start
        from .start_button_readiness import start_lit
        start, price, rows, _ = _start(obs, images, read_line)
        if not facts.get("pulse") or price is not None or not start or not start_lit(replace(obs, rows=rows), start):
            return seen
        controls = {**controls, "发车": start}
        facts = dict(facts, start_lit=True, pulse=False)
    return replace(seen, read=replace(seen.read, controls=controls, facts=dict(facts, zero_ticket_verified=True)))


def start_barrier(facts):
    """A zero-cost contract never substitutes for visual proof on the current Start button."""
    if conflicting_cost(facts):
        return Fail(Fault.SPENDING, "unexpected_ticket_cost")
    if facts.get("zero_ticket_verified") is not True or facts.get("cost_unconfirmed"):
        return Wait("zero_ticket_unconfirmed")
    return None


def ticket_prompt(seen):
    return seen.page == "purchase" and (
        seen.facts.get("reason") == "event_tickets_empty" or "补充票券" in seen.obs.text
        or seen.read.identity == ("ticket_prompt_unconfirmed",))


def close_ticket_prompt(seen):
    """Recheck the physical X on this capture, including overlays and token pixels."""
    from .overlay_pages import _ticket_prompt

    obs = seen.obs
    if obs.complete and not obs.ocr_reused and obs.reused_from is None and not seen.read.provisional:
        proof = _ticket_prompt(obs)
        if proof and seen.read.controls.get("X") == proof.controls["X"]:
            return Press("X", Effect.DISMISS)
    return Wait("ticket_close_unconfirmed")


def dismiss_loot_purchase(run, seen):
    from .mp_flow import dismiss_purchase

    if ticket_prompt(seen):
        return close_ticket_prompt(seen)
    return dismiss_purchase(run, seen)


def picker_popup(gateway, fuel_handler):
    """The picker owns its observation loop. Allow one dismissal per selection, then reread."""
    closed = False

    def handle(car, seen):
        nonlocal closed
        if not ticket_prompt(seen):
            return fuel_handler(car, seen)
        action = close_ticket_prompt(seen)
        if not closed and isinstance(action, Press):
            result = gateway.press(action.control, action.effect)
            if result.verdict not in (Verdict.SENT, Verdict.HOLD):
                return "blocked"
            closed = result.verdict is Verdict.SENT
        # CarPicker's retry signal forces another observation and grants no start permission.
        return "refueled"

    return handle
