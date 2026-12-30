"""Rejoin a verified BO5 without matchmaking, restart, or submission."""
from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime, timezone
import json
import re

from .currency_guard import has_blue_token_pixels
from .gauntlet_bo5 import attack_receipt, qualification_receipt
from .gauntlet_budget import game_day, season_buffer
from .gauntlet_controls import center, credible, inside, nearby, race_button_lit, wait_attack_return
from .gauntlet_drive_settings import check_page, reach_hub, request_review, review_controls
from .gauntlet_guard import Halt, compact, merged
from .navigation import _home_icon, navigation_template


def _ms(clock):
    m = re.fullmatch(r"(\d{2}):([0-5]\d)\.(\d{3})", str(clock))
    if m:
        value = (int(m[1])*60 + int(m[2]))*1000 + int(m[3])
        if 5000 <= value <= 180000:
            return value


def _track(city, leaf):
    if all(isinstance(s, str) and s for s in (city, leaf)):
        return (city + "/" + leaf).replace("櫻", "樱")


def board_identity(page):
    snap = page.attack_snapshot or {}
    tracks, times = snap.get("tracks") or [], snap.get("opponent_times") or []
    states = snap.get("slot_outcomes") or []
    if (page.screen.value != "attack_squad" or not page.ready_to_start or page.popup
            or not snap.get("complete") or page.tickets_max != 5
            or type(page.tickets_cur) is not int or not 0 <= page.tickets_cur <= 5
            or not len(tracks) == len(times) == len(states) == 5
            or not all(isinstance(p, (tuple, list)) and len(p) == 2 and _track(*p) for p in tracks)
            or not all(type(t) in (float, int) and 5 <= t <= 180 for t in times)):
        return None
    return dict(tickets=page.tickets_cur, tracks=[_track(*p) for p in tracks],
                times=[round(t * 1000) for t in times], states=list(states))


def qualifier_board(page, words, *, frame=None):
    """Only exact completed clocks in their own columns can identify a played prefix."""
    layout = page.layout_result or {}
    slots = layout.get("slots", [])
    if (page.screen.value != "qualification_setup" or not page.ready_to_start or page.popup
            or layout.get("layout") != "qualifier" or layout.get("status") != "complete"
            or len(slots) != 5 or re.search("重新开始|重开|失利|未完成|00:00[.]000|RESTART", merged(words))):
        return None
    tracks = [_track(s.get("big"), s.get("small")) for s in slots]
    if not all(tracks) or [s.get("slot") for s in slots] != [1,2,3,4,5]:
        return None
    times = []
    for row in sorted(words, key=lambda r: (center(r, frame=frame) or (0,0))[0]):
        point, text = center(row, frame=frame), compact(row["text"])
        if not point or not 165 <= point[1] < 600 or not re.search(r"\d[:.]\d", text):
            continue
        t = _ms(text)
        if not t or not credible(row) or len(times) >= 5:
            return None
        cell = slots[len(times)].get("cell", [])
        if len(cell) != 2 or not cell[0] + 5 < point[0] < cell[1] - 5:
            return None
        times.append(t)
    if times and layout.get("diagnostics", {}).get("expanded_slot") != len(times)+1:
        return None
    return dict(tracks=tracks, times=times, states=["completed"]*len(times)+["pending"]*(5-len(times)))


_AUTO = object()
_mobile_receipt = ContextVar("verified_mobile_receipt", default=None)


def _collect(store, storage, result, car_words):
    """Resolve only the local result name, never the opponent or a proposed lineup."""
    from .engine.gauntlet_telemetry import GauntletTelemetryStore
    from .vehicle_screen import match_vehicle

    if storage is None:
        import os
        import sys
        from .vision_nodes import _desktop_storage
        storage = _desktop_storage(os.getenv("MA9_PROJECT_ROOT"), sys.executable)
    if store is _AUTO:
        store = GauntletTelemetryStore(storage.data_root / "debug/gauntlet/telemetry.jsonl")
    try:
        catalog = json.loads((storage.bundle_root / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
        # A separate, grouped four-digit score can share the name region.
        scores = [r for r in car_words if re.fullmatch(r"\d[,，]\d{3}", compact(r["text"]))]
        names = [r for r in car_words if r not in scores]
        car = match_vehicle(names, catalog) if names else None
        if car and car["confidence"] >= .98:
            result["vehicle_id"] = car["id"]
            if len(scores) == 1 and credible(scores[0]):
                result["performance_score"] = int(re.sub(r"\D", "", scores[0]["text"]))
            else:
                from .duel_position import load_position_index
                garage = storage.data_root / "config/garage.json"
                if garage.is_file():
                    index = load_position_index(storage.bundle_root, catalog, garage_path=garage)
                    result["performance_score"] = index.cars[car["id"]].current
    except Exception:
        pass  # Keep the verified clock even when garage data is absent.
    store.append(result)


def collect_result(proof, car_words, *, store=_AUTO, storage=None, race_id=None, status="finished"):
    """Queue a small snapshot, never a frame, controller, permission or mutable ledger."""
    try:
        from .engine.gauntlet_telemetry import enqueue
        outcome = proof.get("outcome")
        if not race_id:
            fields = ("day", "kind", "index", "track", "own", "other")
            race_id = "|".join(str(proof.get(k)) for k in fields) + "|" + str((proof.get("board") or {}).get("tickets"))
        row = dict(race_id=race_id, track_id=proof["track"], kind=proof["kind"], status=status,
                   race_time_ms=proof["own"], won=None if outcome is None else outcome == "win")
        enqueue(_collect, store, storage, row, [dict(w) for w in car_words])
    except Exception:
        pass


def _failed_receipt(board, page, words, day, receipt):
    """Only explicit non-finishes on the expected next map, never an unreadable clock."""
    try:
        slot, kind = page.bo5_race_index, page.bo5_race_kind
        track = _track(receipt["city"], receipt["track"])
        if _ms(receipt.get("race_time")) or (kind == "attack" and (
                page.bo5_race_won is not False or _ms(receipt.get("opponent_time")) != board["times"][slot-1])):
            return
        if (not board or not track or board["tracks"][slot-1] != track or board["states"][slot-1] != "pending"
                or "pending" in board["states"][:slot-1] or getattr(page, "popup", None)):
            return
        failures = {"超时": "timeout", "TIMEOUT": "timeout", "撞毁": "wreck", "退赛": "retired",
                    "未完赛": "dnf", "DNF": "dnf", "中途退出": "retired"}
        status = next((failures.get(compact(w["text"])) for w in words
                       if credible(w) and compact(w["text"]) in failures), None)
        if status:
            proof = dict(day=day, index=slot, track=track, kind=kind, own=None, board=board)
            return proof, status
    except Exception:
        pass


def record_result(board, page, words, day, *, frame=None, telemetry_store=_AUTO):
    """Only publish a newly played slot. Resume probes and ranked rechecks are read-only."""
    receipt = {}
    proof = _read_result(board, page, words, day, frame=frame, evidence=receipt)
    if board and telemetry_store is not None and _mobile_receipt.get() is not page:
        try:
            if page.screen.value == "bo5_race_result" and not getattr(page, "popup", None):
                if proof:
                    collect_result(proof, receipt.get("car_words", ()), store=telemetry_store)
                elif page.bo5_race_kind in ("qualification", "attack") and page.bo5_race_index in range(1, 6):
                    failure = _failed_receipt(board, page, words, day, receipt)
                    if failure:
                        collect_result(failure[0], receipt.get("car_words", ()), store=telemetry_store, status=failure[1])
        except Exception:
            pass
    return proof


def _read_result(board, page, words, day, *, frame=None, evidence=None):
    """Bind a numbered receipt to the pre-race map, opponent and played prefix."""
    index = page.bo5_race_index
    if (page.screen.value == "bo5_race_result" and page.bo5_race_kind == "qualification"
            and type(index) is int and 1 <= index <= 5 and page.bo5_race_won is None):
        receipt = qualification_receipt(words, frame=frame)
        if evidence is not None:
            evidence.update(receipt)
        track, own = _track(receipt["city"], receipt["track"]), _ms(receipt["race_time"])
        if not track or not own:
            return None
        if board:
            if board["tracks"][index-1] != track or len(board["times"]) != index-1:
                return None
            board = dict(board, times=board["times"]+[own], states=["completed"]*index+["pending"]*(5-index))
        return dict(day=day, index=index, track=track, own=own, kind="qualification", board=board)
    if (page.screen.value != "bo5_race_result" or page.bo5_race_kind != "attack"
            or type(index) is not int or not 1 <= index <= 5 or type(page.bo5_race_won) is not bool):
        return None
    receipt = attack_receipt(words, frame=frame)
    if evidence is not None:
        evidence.update(receipt)
    track = _track(receipt["city"], receipt["track"])
    own, other = _ms(receipt["race_time"]), _ms(receipt["opponent_time"])
    if (not track or not own or not other or own == other or (own < other) != page.bo5_race_won):
        return None
    outcome = "win" if page.bo5_race_won else "loss"
    if board:
        if (board["tracks"][index-1] != track or board["times"][index-1] != other
                or any(v not in ("win", "loss") for v in board["states"][:index-1])
                or board["states"][index-1:] != ["pending"] * (6-index)):
            return None
        board = dict(board, states=board["states"][:index-1] + [outcome] + ["pending"] * (5-index))
    return dict(day=day, index=index, track=track, own=own, other=other, outcome=outcome, kind="attack", board=board)


def legacy_first_result(root, reason, page, words, day):
    """R3 stored its start snapshot and stop in the run log, outside the review marker."""
    from .gauntlet_daily_fsm import GauntletObservation, GauntletScreenState
    if page.bo5_race_kind != "attack" or page.bo5_race_index != 1:
        return None
    path = root / "debug/gauntlet_daily_run.json"
    try:
        # The game day resets at 09:00 JST (00:00 UTC).
        if datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).strftime("%Y%m%d") != day:
            return None
        report = json.loads(path.read_bytes())
        start, stop = report["history"][-2:]
        result = stop["observation"]
        if (report["event"] != "ma9_gauntlet_daily_run" or report["status"] != "stop_safety_blocked"
                or start["action"] != "start_attack_race" or start["controls_blocked"] != reason
                or start["receipt"] != "bo5_race_result" or start["metadata"]["race_slot"] != 1
                or stop["action"] != "stop_safety_blocked" or result["bo5_race_kind"] != "attack"
                or result["bo5_race_index"] != 1 or result["bo5_race_won"] is not page.bo5_race_won):
            return None
        obs = start["observation"]
        tickets, total = obs["tickets"]
        board = board_identity(GauntletObservation(
            GauntletScreenState.ATTACK_SQUAD, "previous_start", tickets_cur=tickets, tickets_max=total,
            ready_to_start=obs["ready_to_start"], attack_snapshot=obs["attack_snapshot"]))
        if board:
            return _read_result(board, page, words, day)
    except (OSError, TypeError, KeyError, ValueError, AttributeError):
        return None


def _match_board(sample, page, proof):
    if proof.get("kind") == "qualification":
        board = qualifier_board(page, sample.words)
        if not board or board != proof.get("board") or len(board["times"]) != proof["index"]:
            raise Halt("操控复核未确认资格赛原五图和已跑用时，未重开或提交")
        return board
    board, index = board_identity(page), proof["index"]
    expected = proof["board"]
    if not board:
        raise Halt("操控复核未确认已选车的完整五图及余票，未重新选车")
    if board["tickets"] != expected.get("tickets"):
        raise Halt("操控复核原轮余票变化，已暂停续赛和用票")
    for key, label in (("tracks","地图"), ("times","对手用时"), ("states","胜负进度")):
        if len(expected.get(key) or []) != 5:
            raise Halt("操控复核缺少原轮" + label)
        for slot, (before, after) in enumerate(zip(expected[key],board[key]),1):
            if before != after:
                raise Halt(f"操控复核第 {slot} 槽{label}变化，已暂停续赛和用票")
    if (board["tracks"][index-1] != proof["track"]
            or board["times"][index-1] != proof["other"] or board["states"][index-1] != proof["outcome"]
            or any(v not in ("win", "loss") for v in board["states"][:index])
            or board["states"][index:] != ["pending"] * (5-index)
            or board["states"].count("win") >= 3):
        raise Halt("操控复核原轮场次与回执冲突，已暂停续赛和用票")
    return board


def _label(sample, roi, allowed):
    rows = [row for row in sample.words if inside(center(row), roi) and compact(row["text"])]
    if (len(rows) != 1 or not credible(rows[0]) or compact(rows[0]["text"]) not in allowed
            or has_blue_token_pixels(sample.frame, roi)[0]):
        raise Halt("操控复核未确认免费返回按钮")
    return center(rows[0])


def _active_day(proof):
    if (proof.get("day") != game_day() or season_buffer() or type(proof.get("index")) is not int
            or not 1 <= proof["index"] <= 4 or proof.get("kind") not in ("attack","qualification")):
        raise Halt("操控复核日期、赛季或场次已变化")


def verify_ready(sample, page, proof):
    _active_day(proof)
    check_page(sample, (proof["blue"], proof["coins"]))
    _match_board(sample, page, proof)


def _wait_for_board(io, classify, board_screen, allow_lobby, lobby_button, reread, send):
    entered = False
    for fresh, page in wait_attack_return(io, classify, "drive_resume_return"):
        check_page(fresh)
        if page.screen.value == board_screen:
            return fresh
        if allow_lobby and page.screen.value == "ranked_lobby":
            if entered:
                lobby_button(fresh)
                continue
            point = lobby_button(fresh)
            again = lobby_button(reread("lobby"))
            if not nearby(point, again):
                raise Halt("操控复核大厅入口变化")
            send(again, "lobby")
            entered = True
            continue
        if page.screen.value not in ("unknown", "bo5_race_result", "home_duel_card"):
            raise Halt("操控复核未返回原阵容，已暂停续赛和用票")
    raise Halt("操控复核等待原阵容超时")


def resume_series(io, sample, classify, root, reason, proof):
    """Only return, Home, Settings and the free Duel entry are reachable here."""
    from .mp_runtime import _emit_mp_gui_log
    _active_day(proof)
    home = navigation_template(root)
    if home is None:
        raise Halt("操控复核缺少主页图标")
    index = proof["index"]
    attack = proof.get("kind") == "attack"
    board_screen = "attack_squad" if attack else "qualification_setup"

    def reread(stage, delay=.4):
        io.wait(delay)
        current = io.read("drive_resume_" + stage)
        check_page(current)
        return current

    def send(point, stage):
        _active_day(proof)
        io.tap(point, "drive_resume_" + stage)
        io.wait(.8)

    def back(current):
        check_page(current)
        receipt = record_result(None, classify(current), current.words, proof["day"])
        if not receipt or any(receipt[k] != proof.get(k) for k in receipt if k != "board"):
            raise Halt("操控复核单场结算已变化")
        return _label(current, (55,618,300,91), {"返回大厅"})

    def lobby_button(current):
        check_page(current, balance)
        page = classify(current)
        if (page.screen.value != "ranked_lobby" or page.popup or page.tickets_max != 5
                or page.tickets_cur != proof["board"]["tickets"]):
            raise Halt("操控复核大厅页面或余票变化")
        point = _label(current, (963,644,310,74), {"挑战", "继续挑战"})
        if not race_button_lit(current.frame, point, start=True):
            raise Halt("操控复核大厅入口未点亮")
        return point

    check_page(sample)
    first = classify(sample)
    _emit_mp_gui_log(io.context, f"擂台 · 第 {index} 场已结算，保留本轮阵容复核操控。")
    if first.screen.value == "bo5_race_result":
        point = back(sample)
        again = back(reread("result"))
        if not nearby(point, again):
            raise Halt("操控复核返回大厅按钮变化")
        send(again, "back")
        sample = _wait_for_board(io, classify, board_screen, False, lobby_button, reread, send)
        first = classify(sample)
    if first.screen.value == board_screen:
        board = _match_board(sample, first, proof)
        proof = dict(proof, board=board, blue=proof.get("blue", sample.blue), coins=proof.get("coins", sample.coins))
        verify_ready(sample, first, proof)
        fresh = reread("squad")
        verify_ready(fresh, classify(fresh), proof)
        if not all(_home_icon(s.frame, home) for s in (sample, fresh)):
            raise Halt("操控复核未确认阵容页主页图标")
        request_review(root, reason, resume=proof)
        send((1250,30), "home")
        sample = None
    elif ("blue" not in proof or "coins" not in proof or first.screen.value not in
          (("home_duel_card", "ranked_lobby") if attack else ("home_duel_card",))):
        raise Halt("操控复核需要原单场结算或阵容页")
    balance = proof["blue"], proof["coins"]
    if sample is not None and first.screen.value == "ranked_lobby":
        lobby_button(sample)
        hub = sample
    else:
        hub = reach_hub(io, root, classify, balance, initial=sample)
    hub, changed = review_controls(io, hub, classify(hub), classify, root, commit=False)
    duel = classify(hub)
    fresh = reread("duel")
    check_page(fresh, balance)
    again = classify(fresh)
    if (duel.screen.value != "home_duel_card" or again.screen.value != "home_duel_card"
            or duel.popup or again.popup or not nearby(duel.home_duel_target, again.home_duel_target)):
        raise Halt("操控复核未确认多人对决入口")
    send(again.home_duel_target, "duel")
    restored = _wait_for_board(io, classify, board_screen, attack, lobby_button, reread, send)
    verify_ready(restored, classify(restored), proof)
    # The normal race gate rechecks the complete snapshot and the Start button
    # on an independent frame. No line-up, challenge, ticket or refresh fallback.
    return restored, proof, changed
