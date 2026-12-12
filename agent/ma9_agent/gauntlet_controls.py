"""Verified UI transactions used only by the Gauntlet daily loop."""
from __future__ import annotations

import math
import re

from .common_popups import (CommonPopupKind, PopupActionKind, PopupCategory,
                            find_modal_pink_close_x)
from .currency_guard import (
    GAUNTLET_REFRESH_ROIS_720P as REFRESH, SpendDecisionStatus,
    has_blue_token_pixels, inspect_gauntlet_refresh_button, inspect_gauntlet_refresh_confirm_modal,
)
from .gauntlet_guard import Halt, compact, merged, reject_risk, require_clear


def center(row):
    box = row.get("box")
    if not isinstance(box, (list, tuple)) or len(box) != 4 or not all(
            type(n) in (int, float) and math.isfinite(n) for n in box):
        return None
    x, y, w, h = box
    if not (0 <= x < x + w <= 1280 and 0 <= y < y + h <= 720):
        return None
    return int(x + w / 2), int(y + h / 2)


def inside(point, roi):
    x, y, w, h = roi
    return bool(point and x <= point[0] < x + w and y <= point[1] < y + h)


def nearby(a, b, margin=6):
    return bool(a and b and abs(a[0] - b[0]) <= margin and abs(a[1] - b[1]) <= margin)


def credible(row):
    score = row.get("confidence")
    return type(score) in (float, int) and .90 <= score <= 1


def _rows(sample, roi):
    return [r for r in sample.words if compact(r.get("text", "")) and inside(center(r), roi)]


def _pending_prompt(words):
    return re.search(r"确认|确定|是否|取消|CONFIRM|CANCEL|AREYOUSURE", merged(words))


def race_button_lit(frame, point, *, start):
    """Local BGR samples on the observed label. Grey disabled controls retain their text."""
    x, y = point
    patch = frame[y - 15:y + 15, x - 54:x + 54]
    if patch.shape != (30, 108, 3):
        return False
    blue, green, red = patch.astype("int16").transpose(2, 0, 1)
    lime = (red >= 150) & (red <= 240) & (green >= 211) & (green - red >= 19) & (blue <= 125)
    if lime.mean() >= .45:
        return True
    orange = (red >= 220) & (green >= 90) & (green <= 175) & (blue <= 80)
    return bool(start and orange.mean() >= .45)


def verified_race_target(io, sample, obs, classify, *, labels):
    """Two observations must agree on the page, the race and the actual button."""
    roi = (910, 590, 355, 126)

    def target(current):
        require_clear(current)
        hits = [r for r in _rows(current, roi) if compact(r["text"]) in labels]
        if (len(hits) != 1 or not credible(hits[0]) or _pending_prompt(current.words)
                or has_blue_token_pixels(current.frame, roi)[0]):
            raise Halt("race_button_unverified")
        point = center(hits[0])
        text = compact(hits[0]["text"])
        if not race_button_lit(current.frame, point, start=text in ("开始", "PLAY")):
            raise Halt("race_button_inactive")
        # A number or second label beside the expected button may denote a cost.
        x, y = point
        if any(r is not hits[0] for r in _rows(current, (x - 130, y - 40, 260, 80))):
            raise Halt("race_button_extra_label")
        return point, text

    def identity(page):
        return (page.screen, page.ready_to_start, page.bo5_race_kind, page.bo5_race_index,
                page.bo5_race_won, page.attack_summary_won, page.attack_snapshot,
                page.tickets_cur, page.selected_zone)

    first, label = target(sample)
    io.wait(.2)
    fresh = io.read("race_button_recheck")
    second, current = target(fresh)
    if label != current or not nearby(first, second) or identity(classify(fresh)) != identity(obs):
        raise Halt("race_button_or_page_changed")
    return second


def _refresh_options(policy, memory):
    return dict(allow_coin_refresh=policy.allow_coin_refresh,
                max_coin_cost=policy.max_coin_refresh_cost,
                daily_coin_refresh_limit=policy.daily_coin_refresh_limit,
                used_coin_refreshes_today=memory.coin_refreshes_used_today)


def _same_price(memory, expected, actual):
    if actual.status is SpendDecisionStatus.BLOCKED_BLUE_TOKEN:
        memory.blue_token_refresh_blocked = True
    if not actual.allowed:
        raise Halt(actual.reason)
    if actual.status is not expected.status or actual.detected_cost != expected.detected_cost:
        raise Halt("refresh_price_changed")


def _button(sample, policy, memory, expected):
    rows = _rows(sample, REFRESH["refresh_btn"])
    text = " ".join(r["text"] for r in rows)
    verdict = inspect_gauntlet_refresh_button(text, frame=sample.frame, **_refresh_options(policy, memory))
    _same_price(memory, expected, verdict)
    require_clear(sample)
    labels = [r for r in rows if re.search("刷新|REFRESH", compact(r["text"]))]
    if (len(labels) != 1 or not all(map(credible, rows)) or _pending_prompt(sample.words)
            or not nearby(center(labels[0]), (1078, 142), margin=135)):
        raise Halt("refresh_button_unverified")
    if expected.status is SpendDecisionStatus.SAFE_COINS:
        # A large number alone is advisory. Do not even open a paid dialog
        # unless the currency is positive, the balance sufficient and the cost exact.
        if not re.search("金币|COINS|CREDITS", compact(text)):
            raise Halt("refresh_currency_unverified")
        if sample.coins is None or sample.coins < expected.detected_cost:
            raise Halt("refresh_coin_balance_unverified")
    return center(labels[0])


def _confirmation(sample, policy, memory, expected):
    rows = _rows(sample, REFRESH["confirm_modal"])
    controls = [r for r in rows if (compact(r["text"]) in {"确定", "确认", "OK", "CONFIRM"}
                                   and inside(center(r), REFRESH["confirm_ok"]))]
    body = " ".join(r["text"] for r in rows if r not in controls)
    verdict = inspect_gauntlet_refresh_confirm_modal(
        body, frame=sample.frame, **_refresh_options(policy, memory))
    _same_price(memory, expected, verdict)
    if (len(controls) != 1 or not all(map(credible, rows))
            or not all(r in controls or center(r)[1] < REFRESH["confirm_ok"][1] for r in rows)):
        raise Halt("refresh_confirmation_unverified")
    # Only the already validated, exact coin-refresh sentence is special.
    # A purchase modal, interruption or second offer elsewhere still vetoes input.
    other = [r for r in sample.words if r not in rows]
    require_clear(sample, words=other, allow_close_x=False)
    if _pending_prompt(other):
        raise Halt("refresh_confirmation_conflict")
    label = controls[0]
    point = center(label)
    x, y = point
    patch = sample.frame[y - 15:y + 15, x - 45:x + 45]
    if (patch[:, :, 1] >= 170).mean() < .45:
        raise Halt("refresh_confirmation_inactive")
    return point, compact(body), compact(label["text"])


def refresh_opponents(io, sample, obs, decision, policy, memory, classify):
    """One attempt. Never dismiss a failed, unknown or changed price dialog."""
    expected = decision.currency_verdict
    if not expected or not expected.allowed or expected.status not in (
            SpendDecisionStatus.SAFE_COINS, SpendDecisionStatus.SAFE_FREE):
        raise Halt("refresh_decision_unverified")
    io.stage = "refresh_button"
    if sample.blue is None:
        raise Halt("refresh_blue_baseline_missing")
    first = _button(sample, policy, memory, expected)
    io.wait(.2)
    again = io.read("refresh_button_recheck")
    point = _button(again, policy, memory, expected)
    current_page = classify(again)
    if (current_page.screen is not obs.screen or not nearby(first, point)
            or current_page.tickets_cur != obs.tickets_cur or current_page.gloves_cur != obs.gloves_cur
            or again.blue != sample.blue or again.coins != sample.coins):
        raise Halt("refresh_button_changed")
    io.tap(point, "refresh_click_failed")
    io.wait(.9)
    paid = expected.status is SpendDecisionStatus.SAFE_COINS
    if paid:
        previous = None
        for index in range(2):
            modal = io.read(f"refresh_confirmation_{index + 1}")
            current = _confirmation(modal, policy, memory, expected)
            if modal.blue != sample.blue or modal.coins != sample.coins:
                raise Halt("refresh_confirmation_balance_unverified")
            if previous and (not nearby(previous[0], current[0]) or previous[1:] != current[1:]):
                raise Halt("refresh_confirmation_changed")
            previous = current
            if index == 0:
                io.wait(.2)
        io.tap(current[0], "refresh_confirm_click_failed")
        io.wait(.8)
    # Only record a transaction on return to the opponents page. A free
    # refresh never needs a secondary click, including on an unexpected prompt.
    after = io.read("refresh_return")
    require_clear(after)
    returned = classify(after)
    if (returned.screen is not obs.screen or _pending_prompt(after.words)
            or returned.tickets_cur != obs.tickets_cur or returned.gloves_cur != obs.gloves_cur
            or not returned.refresh_button_text or after.blue != sample.blue):
        raise Halt("refresh_return_unverified")
    if paid:
        if after.coins != sample.coins - expected.detected_cost:
            raise Halt("refresh_debit_unverified")
        memory.coin_refreshes_used_today += 1
    elif returned.refresh_button_text == obs.refresh_button_text or after.coins != sample.coins:
        raise Halt("free_refresh_unverified")
    memory.reset_opponent_scan()


_CHEST_LABELS = {"领取": False, "可领取": False, "CLAIM": False,
                 "已领取": True, "已领": True, "CLAIMED": True}


def _chest_control(sample, target):
    x, y = target
    roi = (x - 39, y - 34, 78, 68)
    rows = _rows(sample, roi)
    labels = [r for r in rows if compact(r["text"]) in _CHEST_LABELS]
    if (len(labels) != 1 or not credible(labels[0]) or _pending_prompt(sample.words)
            or has_blue_token_pixels(sample.frame, roi)[0]):
        raise Halt("chest_control_unverified")
    return center(labels[0]), _CHEST_LABELS[compact(labels[0]["text"])]


def claim_chest(io, sample, obs, decision, memory, classify):
    """Stable target tier, at most one tap, then two same-tier collected labels."""
    tier = decision.metadata["tier"]
    io.stage = "chest_button"
    if not decision.target or not obs.gloves_cur or obs.gloves_cur < tier:
        raise Halt("chest_tier_unverified")
    require_clear(sample)
    first, collected = _chest_control(sample, decision.target)
    io.wait(.2)
    second = io.read("chest_recheck")
    require_clear(second)
    fresh = classify(second)
    point, already = _chest_control(second, decision.target)
    if (fresh.screen is not obs.screen or fresh.gloves_cur != obs.gloves_cur
            or collected != already or not nearby(first, point)):
        raise Halt("chest_control_changed")
    if not already:
        io.tap(point, "chest_click_failed")
        io.wait(.9)
        for index in range(2):
            current = io.read(f"chest_return_{index + 1}")
            require_clear(current)
            receipt = classify(current)
            _, claimed = _chest_control(current, decision.target)
            if (not claimed or receipt.screen is not obs.screen
                    or receipt.gloves_cur != obs.gloves_cur):
                raise Halt("chest_claim_unverified")
            if not index:
                io.wait(.2)
    io.check()
    memory.claimed_chest_tiers.add(tier)
    return "already_claimed" if already else "claim_verified"


def close_verified_modal(io, sample, obs, classify):
    """Only a known non-spending close-X or the inspected opponent's profile."""
    popup = obs.popup
    if popup and (popup.category is not PopupCategory.PROMO_GUIDE
                  or popup.action is not PopupActionKind.CLICK_CLOSE_X
                  or popup.kind is CommonPopupKind.GENERIC_MODAL_CLOSE_X):
        raise Halt("unsupported_popup:" + popup.kind.value)
    first = find_modal_pink_close_x(sample.frame)
    if (not first or (popup and not nearby(first, popup.target))
            or not popup and not inside(first, (1050, 75, 190, 200))):
        raise Halt("modal_close_unverified")
    io.wait(.2)
    fresh = io.read("close_recheck")
    current = classify(fresh)
    reject_risk(fresh, popup=current.popup)
    point = find_modal_pink_close_x(fresh.frame)
    if (current.screen is not obs.screen or not nearby(first, point)
            or _pending_prompt(fresh.words)
            or popup and (not current.popup or current.popup.kind is not popup.kind
                          or current.popup.action is not popup.action or not nearby(point, current.popup.target))
            or not popup and current.opponent_profile != obs.opponent_profile):
        raise Halt("modal_close_changed")
    io.tap(point, "modal_close_click_failed")
    io.wait(.6)
    after = io.read("close_return")
    require_clear(after)
    returned = classify(after)
    if (returned.screen is obs.screen or returned.screen.value == "unknown"
            or not popup and returned.screen.value != "challenge_opponents"):
        raise Halt("modal_close_return_unverified")
    return after
