"""Ranked entry and action boundaries for Android Gauntlet."""
from __future__ import annotations

from dataclasses import replace
import re

from .gauntlet_controls import center, credible
from .gauntlet_guard import Halt, compact, require_clear
from .gauntlet_mobile_ledger import verify_visible_wallet
from .mp_hub import read_hub, selected_tab_fractions
from .screen_evidence import Evidence, only
from .selection_runtime import ocr_roi


def ranked_ocr(context, frame, roi):
    """Use label centrelines for the legacy full-box zone gate on a verified MP hub."""
    from .duel_home_zone import ZONE_LABELS, _LEFT_ANCHOR_BOUNDS, _RIGHT_ANCHOR_BOUNDS, _ZONE_LINE_BOUNDS
    from .viewport import action_layout, full_frame_roi

    rows = ocr_roi(context, frame, roi)
    if roi != full_frame_roi(frame) or not any(r.get("text") in {"对决", "擂台"} for r in rows):
        return rows
    layout = action_layout(frame)
    if not layout:
        return rows
    ev = Evidence.for_frame(rows, frame)
    hub = read_hub(ev, frame)
    if not hub or not hub.world:
        return rows
    white, neighbor = selected_tab_fractions(frame)
    if white < .80 or neighbor > .35:
        return rows
    x, y = hub.arena.point
    zone = only(w for w in ev.region((x-140, y, x+141, y+80), 0)
                if w.text.startswith("赛区") or w.text in {"V", "IV", "VI", "V1"})
    if (not zone or zone.text not in ZONE_LABELS or zone.score < .90
            or abs(zone.x - x) > 24 or not 21 <= zone.y - y <= 55):
        return rows
    # Preserve the physical centre, width, confidence and every non-anchor row, including prices.
    bounds = {"世界系列赛": _LEFT_ANCHOR_BOUNDS, hub.arena.text: _RIGHT_ANCHOR_BOUNDS, zone.text: _ZONE_LINE_BOUNDS}
    result = []
    for row in rows:
        if row.get("text") in bounds and Evidence.for_frame([row], frame).words:
            _, top, _, bottom = layout.bounds_ltrb_to_canvas(bounds[row["text"]], "center", v_anchor="center")
            x, y, w, h = row["box"]
            trim = max(0, top-y, y+h-bottom)
            if 2*trim >= h:
                return rows
            label = "对决" if row["text"] == "擂台" else row["text"]
            row = dict(row, text=label, box=[x, y+trim, w, h-2*trim])
        result.append(row)
    return result


def _home_rank(sample, target):
    from .duel_home_zone import duel_home_rank
    from .screen_risk import PRICE_OR_CONFIRMATION, risk_words

    ev = Evidence.for_frame(sample.words, sample.frame)
    hub = read_hub(ev, sample.frame)
    x, y = target
    if not hub or hub.arena.point != target or hub.arena.text != "对决":
        return None, y
    pitch = (hub.arena.x - hub.left.x) / len(hub.centers)
    if .60 * pitch <= 171 + 16:
        return duel_home_rank(sample.frame, sample.words, target), y-170
    # Expanded cards place the badge about 60% of one column pitch above the title.
    cy = y - round(.60 * pitch)
    badge = only(ev.region((x-119, cy-30, x+120, y-142), 0))
    if (not badge or badge.score < .90 or abs(badge.x-x) > 27 or abs(badge.y-cy) > 16
            or risk_words(sample.words) or PRICE_OR_CONFIRMATION.search(ev.all_text)):
        return None, cy
    cy = round(badge.y)
    if badge.text in ("未取得排名", "UNRANKED"):
        return "unranked", cy
    return (badge.text if re.fullmatch(r"第[1-9][0-9]{0,5}名", badge.text) else None), cy


def _same_unranked_badge(frames, box):
    """Compare stationary lettering under a brightness sweep, only for a no-input stop."""
    import cv2

    y, x, w, h = box
    if x < 0 or y < 0 or any(y+h > f.shape[0] or x+w > f.shape[1] for f in frames):
        return False
    patches = [cv2.cvtColor(f[y:y+h, x:x+w], cv2.COLOR_BGR2GRAY) for f in frames]
    # Normalized correlation is undefined for a flat template. Require visible contrast in both.
    return (all(p.std() >= 40 for p in patches)
            and cv2.matchTemplate(*patches, cv2.TM_CCOEFF_NORMED).item() >= .90)


def _ranked_home_pair(first, before, second, after, *, qualification=False):
    """Accept a stable arena rank, or explicit non-participation, without entering a qualifier."""
    from .gauntlet_daily_fsm import GauntletScreenState
    from .vision import stable_control

    target = before.home_duel_target
    if (not target or before.popup or after.popup
            or before.screen is not GauntletScreenState.HOME_DUEL_CARD or after.screen is not before.screen
            or before.selected_zone not in ("五区", "四区") or before.selected_zone != after.selected_zone
            or before.home_layout_mode not in ("2_card", "3_card", "4_card")
            or before.home_layout_mode != after.home_layout_mode or target != after.home_duel_target
            or not qualification and (None in (first.blue, first.coins)
                                      or (first.blue, first.coins) != (second.blue, second.coins))):
        raise Halt("擂台入口或赛区未连续确认")
    rank, cy = _home_rank(first, target)
    x, y = target
    other, other_y = _home_rank(second, target)
    frames = first.frame, second.frame
    if (not rank or other != rank or abs(other_y-cy) > 4
            or not stable_control(frames, (y-16, x-30, 60, 32))):
        raise Halt("未连续确认擂台排名，未进入或提交资格赛")
    badge = (cy-12, x-54, 108, 24)
    if not stable_control(frames, badge) and (
            qualification or rank != "unranked" or not _same_unranked_badge(frames, badge)):
        raise Halt("未连续确认擂台排名，未进入或提交资格赛")
    return rank


def ranked_attack_boundary(obs, decision, *, live, debit, owned_count, mobile=None):
    """Only permit inputs tied to this ranked run and its own ticket receipt."""
    from .gauntlet_daily_fsm import GauntletActionKind as kind, GauntletScreenState as page
    if not debit and obs.screen in (page.QUALIFICATION_INTRO, page.QUALIFICATION_SETUP,
                                     page.QUALIFICATION_RESULTS, page.QUALIFICATION_FAILED_ZERO):
        raise Halt("尚未取得擂台排名", "stop_unranked")
    action = decision.action
    if decision.terminal:
        return
    if action is kind.REREAD_BOUNDED:
        return
    if action is kind.ENTER_DUEL_FROM_HOME:
        if obs.screen is not page.HOME_DUEL_CARD or not obs.home_duel_target or debit:
            raise Halt("擂台入口未确认")
        return
    if action is kind.CLOSE_OPPONENT_INFO and obs.screen is page.OPPONENT_INFO_MODAL:
        return
    if action in (kind.OPEN_CHALLENGE_OPPONENTS, kind.INSPECT_OPPONENT_INFO, kind.CHALLENGE_OPPONENT):
        expected = page.RANKED_LOBBY if action is kind.OPEN_CHALLENGE_OPPONENTS else page.CHALLENGE_OPPONENTS
        if (obs.screen is not expected or type(obs.tickets_cur) is not int or not 1 <= obs.tickets_cur <= 5
                or obs.tickets_max != 5 or debit):
            raise Halt("未确认已进组和现有挑战券")
        if action is not kind.CHALLENGE_OPPONENT:
            return
        if (not live or type(owned_count) is not int or owned_count < 5
                or obs.gloves_max != 22 or type(obs.gloves_cur) is not int or not 0 <= obs.gloves_cur < 22
                or decision.metadata.get("chosen_opponent", {}).get("confirmed_sandbagger") is not True):
            raise Halt("未确认进攻条件，未扣券")
        return
    if mobile is not None and mobile.allow_series_action(obs, decision):
        return
    if (live and action in (kind.PLAN_AND_SELECT_ATTACK_LINEUP, kind.START_ATTACK_RACE)
            and obs.screen is page.ATTACK_SQUAD and debit and len(debit) == 2
            and type(obs.tickets_cur) is int and obs.tickets_max == 5
            and debit[0] == obs.tickets_cur + 1 and debit[1] == obs.tickets_cur
            and (action is kind.PLAN_AND_SELECT_ATTACK_LINEUP
                 or (decision.metadata.get("series_kind") == "attack"
                     and decision.metadata.get("race_slot") == 1
                     and len(decision.metadata.get("strategies") or []) == 5))):
        return
    raise Halt("仅限已进组进攻，未授权此操作")


def _final_attack_receipt(sample, obs, board, results, day):
    """Bind a direct fifth-race summary to the entire series already on record."""
    from .gauntlet_drive_resume import _ms, _track

    layout = obs.layout_result or {}
    slots = layout.get("slots", [])
    if layout.get("layout") != "attack_rows" or layout.get("status") != "complete" or len(slots) != 5:
        return None
    times, outcomes = [], []
    width, height = sample.frame.shape[1::-1]
    for index, row in enumerate(slots):
        bounds = row.get("row") or ()
        other = row.get("opponent_time")
        track = _track(row.get("big"), row.get("small"))
        if (len(bounds) != 2 or row.get("slot") != index+1 or not 0 < bounds[0] < bounds[1] < height
                or track != board["tracks"][index] or type(other) not in (int, float)
                or round(other*1000) != board["times"][index]):
            return None
        other = round(other*1000)
        hits = []
        for word in sample.words:
            point = center(word, frame=sample.frame)
            if point and bounds[0] < point[1] < bounds[1] and .60*width < point[0] < .82*width:
                value = _ms(compact(word["text"]))
                if value is not None and credible(word):
                    hits.append(value)
        if len(hits) != 1 or hits[0] == other:
            return None
        own = hits[0]
        outcome = "win" if own < other else "loss"
        if index < 4 and (results[index]["own"], results[index]["other"], results[index]["outcome"]) != (own, other, outcome):
            return None
        times.append(own)
        outcomes.append(outcome)
    if obs.attack_summary_won is not (outcomes.count("win") >= 3):
        return None
    return dict(day=day, index=5, track=board["tracks"][4], own=times[4], other=board["times"][4],
                outcome=outcomes[4], kind="attack", board=dict(board, states=outcomes))


class MobileRankedRun:
    def __init__(self, ledger):
        self.ledger = ledger
        self.board = None
        self.lineup_verified = False

    @property
    def at_limit(self):
        return len(self.ledger.settled) >= self.ledger.limit

    def accepts_screen(self, obs):
        return self.ledger.debit is not None and obs.screen.value in (
            "bo5_race_result", "attack_result_summary")

    def decision(self, decision):
        from .gauntlet_daily_fsm import GauntletActionKind as Action

        if decision.action is Action.START_ATTACK_RACE and not self.lineup_verified:
            return replace(decision, action=Action.PLAN_AND_SELECT_ATTACK_LINEUP, target=None, starts_race=False,
                           reason="verify_ranked_lineup")
        return decision

    def allow_series_action(self, obs, decision):
        from .gauntlet_daily_fsm import GauntletActionKind as Action

        if not self.accepts_screen(obs) or self.ledger.pending_race is not None:
            return False
        count = len(self.ledger.results)
        meta = decision.metadata
        if decision.action is Action.ADVANCE_BO5_NEXT_RACE:
            return (1 <= count < 5 and obs.bo5_race_kind == "attack" and obs.bo5_race_index == count
                    and meta.get("series_kind") == "attack" and meta.get("race_slot") == count+1)
        if decision.action is Action.FINISH_ATTACK_EARLY:
            return (count == 5 and obs.bo5_race_kind == "attack" and obs.bo5_race_index == 5
                    and decision.reason == "continue_final_race")
        if decision.action is Action.CONTINUE_ATTACK_SUMMARY:
            return count == 5 and obs.attack_summary_won is (sum(r["outcome"] == "win" for r in self.ledger.results) >= 3)
        return False

    def before_race(self, sample, obs, decision):
        from .gauntlet_drive_resume import board_identity

        if decision.action.value == "start_attack_race":
            self.board = board_identity(obs)
            if sample.blue is None or sample.coins is None:
                raise Halt("首场开赛前未确认双币余额")
        if not self.board or not self.lineup_verified:
            raise Halt("未确认本轮擂台的五车与赛道")
        verify_visible_wallet(sample, self.ledger.last_wallet)
        self.ledger.arm_race(decision.metadata["race_slot"], self.board["tracks"])

    def verify_race(self, io, sample, obs, day, classify):
        from .gauntlet_drive_resume import record_result

        def read(current, page):
            require_clear(current, allow_close_x=False)
            verify_visible_wallet(current, self.ledger.last_wallet)
            if page.screen.value == "attack_result_summary" and self.ledger.pending_race == 5:
                return _final_attack_receipt(current, page, self.board, self.ledger.results, day)
            return record_result(self.board, page, current.words, day, frame=current.frame)

        result = read(sample, obs)
        io.wait(.25)
        fresh = io.read("ranked_race_receipt_recheck")
        if not result or read(fresh, classify(fresh)) != result:
            raise Halt("未确认擂台单场成绩、赛道及胜负")
        self.board = result.pop("board")
        self.ledger.race_result(result["index"], result, obs.screen.value)

    def finish(self, io, sample, classify):
        if sample is None:
            return False
        obs = classify(sample)
        if obs.screen.value not in ("ranked_lobby", "challenge_opponents"):
            return False
        require_clear(sample, allow_close_x=False)
        io.wait(.35)
        fresh = io.read("ranked_settlement_recheck")
        require_clear(fresh, allow_close_x=False)
        confirmed = classify(fresh)
        expected = self.ledger.debit[1]
        if (obs.screen is not confirmed.screen or obs.tickets_max != confirmed.tickets_max
                or obs.tickets_max != 5 or obs.tickets_cur != expected or confirmed.tickets_cur != expected
                or self.ledger.check_wallet(sample) != self.ledger.check_wallet(fresh)):
            raise Halt("擂台结算后未能连续确认对决券和双币余额")
        self.ledger.close(fresh, confirmed.screen.value)
        self.board, self.lineup_verified = None, False
        io.challenge_debit = None
        return True



def enter_challenge(io, sample, obs, decision, classify, *, policy, budget_root, run_day,
                    ranked_only, mobile_ranked, step):
    """Confirm the price, reserve before the tap, then read the ticket debit."""
    from .gauntlet_daily_fsm import GauntletScreenState
    from .gauntlet_guard import reject_risk
    from .gauntlet_progress import completion
    context = io.context
    from .gauntlet_controls import challenge_ticket_target
    if (policy.confirmed_only and
            decision.metadata.get("chosen_opponent", {}).get("confirmed_sandbagger") is not True):
        raise Halt("weak_defense_unverified")
    if obs.gloves_cur is None or obs.gloves_cur >= min(22,policy.target_gloves):
        raise Halt("challenge_progress_unverified")
    point = challenge_ticket_target(sample, obs, decision.target)
    for attempt in range(3):
        io.wait(.25)
        fresh = io.read("challenge_recheck")
        page = classify(fresh)
        reject_risk(fresh, popup=page.popup)
        expected = (obs.tickets_cur, obs.tickets_max, obs.gloves_cur)
        actual = (page.tickets_cur, page.tickets_max, page.gloves_cur)
        if page.screen is not obs.screen or any(
                a is not None and a != e for a,e in zip(actual, expected)):
            raise Halt("challenge_page_changed")
        if actual == expected:
            break
    else:
        raise Halt("challenge_page_changed")
    challenge_ticket_target(fresh, page, point)
    if completion(budget_root, run_day) is not None:
        raise Halt("daily_already_complete")
    if ranked_only:
        if (io.decrease or None in (sample.blue, sample.coins)
                or (fresh.blue, fresh.coins) != (sample.blue, sample.coins)
                or (mobile_ranked is None and getattr(context, "event_start_attempted", False))):
            raise Halt("擂台余额未确认或本轮已挑战")
        # The orange challenge button spends the ticket before car selection.
        if mobile_ranked is not None:
            mobile_ranked.ledger.reserve(fresh, tickets=obs.tickets_cur)
        context.event_start_attempted = True
    io.tap(point, "challenge_entry_failed")
    for attempt in range(10):
        io.wait(.7)
        current = io.read("challenge_receipt")
        reject_risk(current)
        receipt = classify(current)
        if receipt.screen is GauntletScreenState.ATTACK_SQUAD:
            if (receipt.tickets_cur == obs.tickets_cur-1 and receipt.tickets_max == obs.tickets_max):
                if ranked_only and ((current.blue, current.coins) != (sample.blue, sample.coins) or io.decrease):
                    raise Halt("扣券后双币余额未确认")
                if mobile_ranked is not None:
                    mobile_ranked.ledger.confirm_debit(current, obs.tickets_cur, receipt.tickets_cur)
                io.challenge_debit = [obs.tickets_cur, receipt.tickets_cur]
                chosen = decision.metadata.get("chosen_opponent") or {}
                io.weak_opponent = chosen.get("confirmed_sandbagger") is True
                io.weak_losses = 0
                step["receipt"] = io.challenge_debit
                return current
        elif receipt.popup:
            break
    raise Halt("challenge_debit_unverified")
