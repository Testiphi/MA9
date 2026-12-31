"""Credits carousel, hub, start and same-event return evidence."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
import re

from .. import daily_credit_screen as credit
from ..screen_probe import fresh_read
from ..mp_stats import _scan_top_bar_for_anchor
from ..viewport import action_layout
from ..vision import AmbiguousTemplate
from .chart import Fail, Finish, Press, Wait
from .common_pages import _back, _home, _result, _tabs, _wallet
from .evidence import Car, Control, PageRead, Risk, assess_risk
from .gallery_semantics import (carousel_slots, entry_control, footer_faces, loot_clock,
                                poster_rows, template_peak, _covered)
from .gateway import Effect
from .ledger import BOOKED, FINISHED
from .loot_wallet import page_wallet
from .menu_evidence import button_risk, hub_ticket_conflict, navigation_modal
from .purse import balance_of
from .daily_screen_recognizers import positive_fuel
from .recovery import Fault
from .solo_finish import clock_mark
from .solo_memo_and_priority import record_event_memo
from .standard_solo_plugin import StandardSoloEventPlugin

_CREDITS = StandardSoloEventPlugin.for_event("daily.credits")
JOB = _CREDITS.profile.mode_key
_TITLE = _CREDITS.profile.positive_anchors[0]
HUB = "daily_credits_hub"


@dataclass(frozen=True, kw_only=True)
class CreditEntry(Control):
    title: str

    def same(self, other):
        return isinstance(other, CreditEntry) and self.title == other.title and super().same(other)


def _side_poster(obs, layout):
    """Only a passive, isolated poster caption outside the active heading and carousel."""
    from .menu_evidence import _button_face

    left, top, right, bottom = layout.bounds_ltrb_to_canvas((880, 100, 1278, 420), "right")
    parts = []
    for row in obs.rows:
        if row.get("text") != "限时充值奖励" or row.get("confidence", 0) < .9:
            continue
        if len(row.get("box", ())) != 4:
            continue
        x, y, w, h = row["box"]
        if (left <= x < x+w <= right and top <= y < y+h <= bottom
                and not _button_face(obs.frame, x+w//2, y+h//2)):
            parts.append(row)
    return tuple(parts) if len(parts) == 1 else ()


def credit_entry(obs, read_line=None):
    if (obs.frame is None or _TITLE not in obs.text or not obs.complete
            or obs.ocr_reused or obs.reused_from is not None or not (layout := action_layout(obs.frame))
            or obs.once(navigation_modal) or re.search("已结束|已截止|过期|购买通行证|车辆选择|TOUCHDRIVE", obs.text)):
        return None
    title = credit.credit_title(obs.frame, obs.rows, gallery=True)
    if not _CREDITS.matches_gallery(title, featured="精选奖励" in obs.text) or not loot_clock(obs):
        return None
    faces = footer_faces(obs.frame)
    if len(faces) != 1:
        return None
    face = faces[0]
    button, state = entry_control(obs, face, "进入", read_line)
    if not button or state != "enter_ready":
        return None
    x, y, w, h = face
    left, right = layout.safe_content_bounds()
    if (x < left or x+w > right
            or _covered(obs.frame, *button.point, w/2, h/2)
            or any(abs(cx-button.point[0]) < w*.42 for cx, _ in obs.once(carousel_slots))
            or button_risk(obs, button.point, label="进入", button_rect=face)):
        return None
    explained = _side_poster(obs, layout)
    if assess_risk(tuple(r for r in obs.rows if r not in explained), obs.frame).level > Risk.GLYPH:
        return None
    return CreditEntry("进入", button.point, button.size, navigates=True, title=title)


def preview_credits(port, seen, artwork):
    """A timed tile may open a preview. Only the resulting selected heading grants entry."""
    from .gallery_navigation import gallery_blocked
    from .gallery_semantics import safe_card_body

    def candidate(view):
        obs = view.obs
        if (view.page != "daily_gallery" or not fresh_read(view) or not view.read
                or view.risk.level > Risk.GLYPH or gallery_blocked(view) or view.facts.get("guide")
                or "赛事入口" in view.read.controls or not (layout := action_layout(obs.frame))):
            return None
        slots = obs.once(carousel_slots)
        width = round(layout.canvas_height*.08)
        top, bottom = (round(layout.y_to_canvas(y, "bottom")) for y in (542, 616))
        titles = [w for w in obs.evidence.words if w.score >= .90 and w.text == _TITLE
                  and top <= w.y < bottom]
        if titles:
            points = [(x, y) for x, y in slots if abs(x-titles[0].x) < width and loot_clock(obs, x)]
            if len(titles) != 1 or len(points) != 1:
                return None
            x, y = points[0]
            if port._sweep.can_preview(x) and safe_card_body(obs, (x, y)):
                return x, "title", obs.frame[top:bottom, x-width:x+width]
            return None
        tiles = artwork(obs.frame, port._ev_dir, "credits", port._inspected_tiles, rows=obs.rows)
        for x, _, tile in tiles:
            point = x, round(layout.y_to_canvas(575, "bottom"))
            # A multi-day promotion or trial may also have gold artwork.
            if any(abs(w.x-x) < width*1.5 and point[1]-width*2 <= w.y < bottom
                   and re.search(r"试驾|尝试|充值|礼包|\d+天", w.text) for w in obs.evidence.words):
                continue
            if port._sweep.can_preview(x) and safe_card_body(obs, point):
                return x, "art", tile

    first = candidate(seen)
    if not first:
        return False
    fresh = port.host.gateway.look(force_full=True, force_ocr=True)
    second = candidate(fresh)
    if (not second or fresh.obs.seq <= seen.obs.seq or first[1] != second[1]
            or abs(first[0]-second[0]) > first[2].shape[1]*.08 or fresh.read.identity != seen.read.identity):
        port.last_error_facts = dict(phase="gallery_uncertain")
        return False
    return port._sweep.preview(port, fresh, second)


def credit_wallet(obs, read_line):
    """Compare whole readings from the same frame, never complete a partial pair across anchors."""
    layout = action_layout(obs.frame)
    primary = obs.once(_wallet)
    if not layout or not layout.is_ultrawide:
        return page_wallet(obs, primary, read_line)
    stretch = _scan_top_bar_for_anchor(obs.rows, obs.frame, "stretch", layout=layout)
    if any(primary.get(key) is not None and stretch.get(key) is not None and primary[key] != stretch[key]
           for key in ("blue_tokens", "coins")):
        return dict(blue_tokens=None, coins=None)
    return page_wallet(obs, stretch if balance_of(stretch) else primary, read_line)


def displaced_meter(obs, images, *, detail=False):
    """Only a unique, shifted icon paired with a single complete counter may fill a missing wide meter."""
    from .daily_screen_recognizers import _numerator_conflict

    layout = action_layout(obs.frame)
    if not images or not layout or not layout.is_ultrawide or not obs.complete or obs.ocr_reused:
        return None
    box = (988, 146, 1110, 218) if detail else (1005, 68, 1153, 166)
    x0, top, x1, bottom = layout.bounds_ltrb_to_canvas(box, "right", v_anchor="top")
    left = layout.x_to_canvas(box[0], "center")
    name = "detail_tickets" if detail else "tickets"
    try:
        icon = template_peak(obs.frame, images / "daily_events", name, (left, top, x1, bottom), unique_above=.90)
    except (AmbiguousTemplate, OSError, ValueError):
        return None
    if not icon or icon.score < .95 or icon.center[0] >= x0:
        return None  # Never repair an in-range reading rejected by the normal verifier.
    x, y = icon.center
    guard = x, top, round(layout.x_to_canvas(1245, "right")), bottom
    numbers = [w for w in obs.evidence.region(guard, 0) if re.search(r"[0-9/]", w.text)]
    if len(numbers) != 1:
        return None
    word = numbers[0]
    match = re.fullmatch(r"(10|[0-9])/10[+十]?", word.text)
    if (not match or word.score < .95 or not .06 < (word.x-x)/layout.canvas_height < .19
            or abs(word.y-y) > .035*layout.canvas_height):
        return None
    count = int(match[1])
    return None if _numerator_conflict(obs.frame, icon.center, count) else count


def credit_detail(obs, read, read_line, images):
    if not read or not obs.rows or not (layout := action_layout(obs.frame)) or not layout.is_ultrawide:
        return read
    wallet = credit_wallet(obs, read_line)
    facts = dict(read.facts, **wallet)
    if facts.get("price") == 1 and facts.get("tickets") is None:
        facts["tickets"] = displaced_meter(obs, images, detail=True)
    return replace(read, facts=facts)


def poster_guard(purchase, selected):
    """Keep the purchase reader authoritative everywhere except verified passive copy."""
    def read_purchase(obs):
        from .overlay_pages import _modal_white_close_x
        from .evidence import purchase_visual

        overlay = purchase.read(obs)
        if (not overlay or overlay.controls or overlay.facts.get("reason") not in (
                "unresolved_spend_overlay", "forbidden_purchase_no_safe_dismiss")
                or "限时充值奖励" not in obs.text or not (found := obs.once(selected))
                or not found.explained or purchase_visual(obs.frame) or _modal_white_close_x(obs)):
            return overlay
        # Only passive poster rows may explain this text-only alert. Keep the raw observation for Gateway.
        remaining = tuple(r for r in obs.rows if r not in found.explained)
        if assess_risk(remaining, obs.frame).level > Risk.GLYPH:
            return overlay
        return purchase.read(replace(obs, rows=remaining))

    return replace(purchase, read=read_purchase)


def passive_gallery(obs, images):
    from .gallery_semantics import gallery_evidence

    if ("限时充值奖励" not in obs.text or not (layout := action_layout(obs.frame))
            or obs.once(_tabs) >= 3 or obs.once(_result).confirmed or obs.once(navigation_modal)
            or re.search("车辆选择|TOUCHDRIVE|单人奖励|俱乐部奖励|补充票券", obs.text)):
        return None
    slots = obs.once(carousel_slots)
    side = _side_poster(obs, layout)
    parts = side or poster_rows(obs, slots, credits=True)
    if not parts or not obs.complete or obs.ocr_reused or obs.reused_from is not None:
        return None
    clean = replace(obs, rows=tuple(r for r in obs.rows if r not in parts))
    if assess_risk(clean.rows, obs.frame).level > Risk.GLYPH or not gallery_evidence(clean, images):
        return None
    return PageRead(("poster",), dict(nav_node="daily.gallery"), _back(obs), parts)


@contextmanager
def credits_controls(port, pages):
    """Install the same readers for initial observations and independent input rechecks."""
    gallery, detail = pages["daily_gallery"], pages["detail"]
    read_line = port.host.read_line

    purchase = pages["purchase"]
    images = port._ev_dir.parent if getattr(port, "_ev_dir", None) else None

    def selected(obs):
        if _TITLE in obs.text or "限时充值奖励" in obs.text:
            return credit_gallery(obs, None, read_line)

    def read_gallery(obs):
        return obs.once(selected) or gallery.read(obs)

    from .daily_screen_recognizers import ticket_prompt_reader
    try:
        pages["purchase"] = ticket_prompt_reader(poster_guard(purchase, selected), images)
        pages["daily_gallery"] = replace(gallery, read=read_gallery)
        pages["detail"] = replace(detail, read=lambda obs: credit_detail(obs, detail.read(obs), read_line, images))
        yield
    finally:
        pages.update(daily_gallery=gallery, detail=detail, purchase=purchase)


def credit_gallery(obs, base, read_line):
    """Scope the entry to this task. A poster never confers authority to enter."""
    if (obs.frame is None or not obs.rows or not action_layout(obs.frame) or obs.once(_tabs) >= 3 or obs.once(_result).confirmed
            or "单人奖励" in obs.text or "俱乐部奖励" in obs.text or obs.once(navigation_modal)
            or base and base.facts.get("guide")):
        return base
    ctrl = credit_entry(obs, read_line)
    if ctrl:
        facts = dict(page_wallet(obs, obs.once(_wallet), read_line), nav_node="daily.gallery", title=ctrl.title)
        return PageRead(("credits", ctrl.title), facts, {**_back(obs), "赛事入口": ctrl},
                        _side_poster(obs, action_layout(obs.frame)))
    if "限时充值奖励" in obs.text and obs.reused_from is None and (parts := poster_rows(obs, obs.once(carousel_slots), credits=True)):
        return PageRead(("poster",), dict(nav_node="daily.gallery"), _back(obs), parts)
    return base


def credit_cost(obs, directory, price):
    """Require a distinct fare badge. Neither a missing meter nor an absent one proves free."""
    if not directory:
        return None
    layout = action_layout(obs.frame)
    area = layout.bounds_ltrb_to_canvas((120, 148, 470, 257), "left")
    try:
        badge = template_peak(obs.frame, directory / "daily_loot", "hub_zero", area, unique_above=.94)
    except (AmbiguousTemplate, OSError, ValueError):
        return None
    zero = badge and badge.score >= .94
    if zero:
        if price is not None or hub_ticket_conflict(obs, directory):
            return None
        return 0 if _CREDITS.accepts_ticket_cost(0) else None
    if not _CREDITS.accepts_ticket_cost(price) or price == 0:
        return None
    for word in obs.evidence.region(area, 0):
        match = re.fullmatch(r"[今令又A票]?(\d{1,3})票?", word.text)
        if match and match[1] != str(price):
            return None
    return price


def _split_plus_meter(obs, images, read_line):
    """Full meter with its green + split by OCR into a dash and 十. Never repair a digit."""
    from .. import daily_event_screen as screen
    from ..screen_evidence import compact, confidence

    layout = action_layout(obs.frame)
    if not images or not read_line or not obs.complete or obs.ocr_reused or layout.is_ultrawide:
        return None
    directory = images / "daily_events"
    icon = screen.match(obs.frame, directory, "tickets", screen.ticket_icon_roi(layout, 1030, 1153), .94)
    if not icon or not (fields := screen.meter_fields(obs.frame, icon)):
        return None
    # Anchor the guard and both reads on the measured icon and unique green cross.
    left, top, width, height = fields[0]
    rect = left-12, top-12, left+width+16, top+height+16
    local = [r for r in obs.rows if screen.region([r], rect, 0)]
    meter = [r for r in local if compact(r.get("text")) == "10/10-" and confidence(r) >= .9]
    cross = [r for r in local if compact(r.get("text")) == "十"]
    if len(meter) != 1 or len(cross) > 1 or len(local) != 1 + len(cross):
        return None
    cx, cy = left + width - 14, top + height/2
    x, y, w, h = meter[0]["box"]
    if abs(x+w-cx) > 8 or abs(y+h/2-cy) > 5:
        return None
    if cross:
        x, y, w, h = cross[0]["box"]
        if abs(x+w/2-cx) > 7 or abs(y+h/2-cy) > 5:
            return None
    lines = screen.verified_lines(lambda roi: read_line(obs.frame, roi), fields)
    if lines == ("10/10+", "10/10") and not screen._numerator_conflict(obs.frame, icon, 10):
        return 10
    return None


def daily_credits_hub(obs, *, root=None, data_root=None, read_line=None, read_part=None, vehicles=()):
    from .daily_event_pages import _event_images, _parse_tickets_and_cost, _play_button, _removed_rows
    from ..screen_risk import auto_claim_footnote_rows
    from .gallery_background import hub_status

    if (obs.frame is None or _TITLE not in obs.text or not action_layout(obs.frame)
            or obs.once(_tabs) >= 3 or obs.once(_result).confirmed or obs.once(navigation_modal)
            or re.search("精选奖励|车辆选择|TOUCHDRIVE|补充票券|已结束", obs.text)):
        return None
    title = credit.credit_title(obs.frame, obs.rows)
    if not title:
        return None
    goals = credit.credit_goals(obs.frame, obs.rows, reread=(lambda roi: read_line(obs.frame, roi)) if read_line else None)
    if not goals:
        return None
    images = _event_images(root, data_root)
    left, price = _parse_tickets_and_cost(obs, images, read_line, read_part)
    if left is None:
        left = displaced_meter(obs, images)
    if left is None:
        left = _split_plus_meter(obs, images, read_line)
    cost = credit_cost(obs, images, price)
    best = credit.best_time(obs.frame, obs.rows)
    empty = credit.no_best_time(obs.frame, obs.rows)
    play = _play_button(obs)
    controls = {**_back(obs), **_home(obs, root)}
    if cost is not None and play and not button_risk(obs, play.point, label=play.label, size=play.size):
        controls["选车"] = play
    wallet = credit_wallet(obs, read_line)
    facts = dict(wallet, **_CREDITS.ticket_contract(), title=title, event_kind="credits", goals=goals,
                 best_time=best, empty_record=empty, tickets=left, ticket_cost=cost,
                 zero_ticket_verified=type(cost) is int and cost == 0)
    status = hub_status(obs)
    body = [r for r in obs.rows if r not in status]
    explained = _removed_rows(body, auto_claim_footnote_rows(body, obs.frame))
    return PageRead((title, goals, best, empty, cost, left, balance_of(facts)), facts, controls,
                    explained=(*explained, *status),
                    prefer_full_ocr=not (best or empty) or cost is None or left is None)


def at_credits_hub(run, now):
    memo, f = run.memo, now.facts
    goals, title = f.get("goals") or (), f.get("title")
    if (not fresh_read(now) or now.risk.level > Risk.GLYPH or run.streak < 2 or len(goals) != 4
            or not title or f.get("event_kind") != "credits"):
        return Wait("credits_hub_unconfirmed")
    if memo.event_identity and memo.event_identity != title:
        return Fail(Fault.LOST, "credits_event_changed")
    if memo.preview and getattr(memo.port, "options", {}).get("mode") == "find":
        return Finish("preview", dict(title=title))
    if all(g.done for g in goals):
        if not memo.preview:
            record_event_memo("credits", JOB, "reward_exhausted", port=memo.port)
        return Finish("goal", dict(reason="reward_exhausted"))
    if f.get("best_time") or any(g.done for g in goals):
        return Finish("goal", dict(reason="already_attempted"))
    cost, left = f.get("ticket_cost"), f.get("tickets")
    if (not _CREDITS.accepts_ticket_cost(cost) or f.get("empty_record") is not True
            or f.get("cost_unconfirmed") or f.get("zero_ticket_verified", False) is not (cost == 0)):
        return Wait("credits_record_or_cost_unconfirmed")
    if type(left) is not int or not 0 <= left <= 10:
        return Wait("credits_meter_unconfirmed")
    if left < cost:
        return Finish("empty", dict(reason="tickets_exhausted", tickets=left, ticket_cost=cost))
    before = run.purse.read(f)
    if not before or "选车" not in now.read.controls or memo.hub_seen:
        return Wait("credits_garage_unready")
    def selected(_facts, sent):
        if sent:
            memo.hub_seen, memo.event_identity, memo.ticket_cost, memo.tickets_before = True, title, cost, left
            memo.zero_ticket_verified = f.get("zero_ticket_verified") is True
            memo.before_goals, memo.before = goals, before

    return Press("选车", Effect.OPEN, on_dispatch=selected)


def credits_start(run, now):
    memo, facts = run.memo, now.facts
    if not memo.hub_seen or not memo.event_identity or not memo.selection or not memo.selection.car:
        return Fail(Fault.LOST, "credits_choice_missing")
    if not fresh_read(now) or now.raw.level != Risk.CLEAR or now.risk.level != Risk.CLEAR or facts.get("pulse"):
        return Wait("credits_start_unconfirmed")
    price, left = facts.get("price"), facts.get("tickets")
    if facts.get("zero_ticket_verified") is True and price is None:
        price = 0
    if price is None or facts.get("cost_unconfirmed"):
        return Wait("credits_cost_unconfirmed")
    if (not _CREDITS.accepts_ticket_cost(price) or price != memo.ticket_cost
            or getattr(memo, "zero_ticket_verified", False) is not (price == 0)
            or facts.get("zero_ticket_verified", False) is not (price == 0)):
        return Fail(Fault.SPENDING, "unexpected_ticket_cost")
    if price == 0 and left is None:
        # The shared free-detail reader does not parse the meter. Retain the last hub reading for reconciliation.
        left = memo.tickets_before
    if type(left) is not int or not 0 <= left <= 10:
        return Wait("credits_meter_unconfirmed")
    if left < price:
        return Finish("empty", dict(reason="tickets_exhausted"))
    car = Car.of(facts)
    button = "票券发车" if price else "发车"
    if (facts.get("blocked") or not facts.get("playable") or facts.get("touchdrive") is not True
            or button not in now.read.controls or not positive_fuel(car.fuel, car.tank)
            or car.doubt(memo.selection.car)
            or type(car.score) is not int
            or car.score < _CREDITS.picker_parameters(memo.before_goals[-1].rating)["min_rating"]
            or not memo.tickets_before <= left <= memo.tickets_before+1
            or run.purse.read(facts) != memo.before):
        return Wait("credits_detail_unconfirmed")
    memo.detail = dict(facts)
    if memo.preview:
        return Finish("preview", dict(facts, selection=memo.selection.facts))
    return Press(button, Effect.START_RACE, then="drive", facts=dict(
        **_CREDITS.ticket_contract(), before=memo.before, car=car, score=car.score,
        price=price, tickets=left, day=run.day,
        event_identity=memo.event_identity, zero_ticket_verified=memo.zero_ticket_verified,
        vehicle_title=memo.selection.facts.get("vehicle_title")))


def credits_entered(run):
    from .ledger import ACCEPTED, ARMED, ENTERED, PRESSED

    if run.race and run.race.phase in (ARMED, PRESSED, ACCEPTED):
        run.saw(ENTERED, solo_start_sent=run.race.phase == PRESSED and run.memo.driven is True)


def credits_return(run, now):
    """Book only after a timed finish, matching progress, unchanged tokens and reconciled tickets."""
    memo, entry = run.memo, run.race
    if (not entry or entry.phase != FINISHED or now.page != HUB or run.streak < 2
            or not fresh_read(now) or now.risk.level > Risk.GLYPH):
        return Wait("credits_return_unconfirmed")
    f, start = now.facts, entry.facts
    timer = clock_mark(memo.result.get("race_time"))
    if (not timer or timer != clock_mark(f.get("best_time")) or f.get("title") != start["event_identity"]
            or f.get("ticket_cost") != start["price"] or not getattr(memo, "before_goals", ())):
        return Wait("credits_result_unconfirmed")
    if hasattr(memo.port, "credits_track"):
        pair = memo.port.credits_track
        if not pair or _TITLE + ":" + pair[0] != start["event_identity"]:
            return Fail(Fault.LOST, "credits_loading_track_unconfirmed")
    goals, left, price = f.get("goals") or (), f.get("tickets"), start["price"]
    if tuple(replace(g, done=0) for g in goals) != memo.before_goals:
        return Fail(Fault.LOST, "credits_goals_changed")
    seconds = int(timer[:2])*60 + int(timer[2:])/1000
    if any(bool(g.done) != (start["score"] >= g.rating and seconds < g.seconds) for g in goals):
        return Wait("credits_progress_unconfirmed")
    after, before = run.purse.read(f), start["before"]
    if not after or type(left) is not int or not 0 <= left <= 10:
        return Wait("credits_wallet_unconfirmed")
    coins = after[1]-before[1]
    if (after[0] != before[0] or not price-1 <= start["tickets"]-left <= price
            or coins <= 0 or coins < sum(g.coins for g in goals if g.done)):
        return Fail(Fault.WALLET, "credits_wallet_changed")
    booked = run.settle(coins=coins, after=after, marks=(run.day, timer), source="balance")
    if booked.phase != BOOKED:
        return Fail(Fault.WALLET, "credits_receipt_unconfirmed")
    facts = dict(before=before, after=after, coins=coins, coins_known=True, solo_finish=True,
                 tickets_before=start["tickets"], tickets_after=left, ticket_cost=price,
                 selection=dict(memo.selection.facts), detail=memo.detail, race_time=timer)
    if memo.on_settled:
        memo.on_settled(facts)
    if all(g.done for g in goals):
        record_event_memo("credits", JOB, "reward_exhausted", port=memo.port)
    return Finish("round", facts)


def prior_attempt(job):
    from .chart import Outcome
    from .recovery import game_day
    from .solo_memo_and_priority import should_skip_solo_event

    ledger = job.engine.ledger
    day = game_day(job.engine.clock.wall())
    if ledger.in_flight:
        return Outcome("failed", "start_pending", "approach", Fault.START_UNKNOWN)
    if not job.preview and (any(e.job == JOB and e.facts.get("day") == day and e.phase != "cancelled"
                                for e in ledger.entries.values())
            or should_skip_solo_event("credits", JOB, port=job.port, journal=job.engine.journal)):
        return Outcome("finished", "goal", "done", facts=dict(reason="already_attempted"))
