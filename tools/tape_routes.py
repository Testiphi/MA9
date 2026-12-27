"""Offline MA9 v3 race selection. Never extract archive members, images or player metadata."""
from __future__ import annotations

import json
from pathlib import Path
import re
import zipfile
import zlib

from ma9_agent.engine import route_share as rs
from ma9_agent.engine.route_share_schema import no_duplicate_keys, reject_json_constant, scan_safe_tree
from ma9_agent.race_controller import _ROUTE_TARGETS
from ma9_agent.td_action_trace import compute_strategy_fingerprint

# Match the recorder's 64-race batches and 128 MiB local quota.
_MAX_ZIP = 128 * 1024**2
_MAX_RACE = 8 * 1024**2
_MAX_RACES = 64


class Rejected(ValueError):
    """Only fixed reasons are safe to print. Member names and arbitrary text stay local."""


def _json(raw):
    return json.loads(raw, object_pairs_hook=no_duplicate_keys, parse_constant=reject_json_constant)


def _members(archive):
    names = set()
    races = []
    for item in archive.infolist():
        if (item.filename in names or not re.fullmatch(r"[0-9a-f]{32}\.(?:json|bin)", item.filename)
                or item.flag_bits & 1):
            raise Rejected("invalid_batch_members")
        names.add(item.filename)
        if item.filename.endswith(".json"):
            if item.file_size > _MAX_RACE:
                raise Rejected("oversized_race")
            races.append(item)
    if not 1 <= len(races) <= _MAX_RACES or len(names) > 2 * len(races):
        raise Rejected("invalid_batch_size")
    return races


def _has_inputs(events):
    if not isinstance(events, list) or not 1 <= len(events) <= 20_000:
        return False
    previous = -1
    for event in events:
        if not isinstance(event, list) or len(event) != 5:
            return False
        tick, op, contact, micros, gap = event
        if (type(tick) is not int or tick < 0 or type(contact) is not int or not 0 <= contact <= 3
                or op not in ("click", "down", "move", "up", "swipe")
                or type(micros) is not int or micros < 0 or micros < previous
                or gap is not None and (type(gap) is not int or gap < 0)):
            return False
        previous = micros
    return True


def _checked_strategy(race):
    meta, plan = race["meta"], race.get("strategy")
    if meta.get("schema") != "ma9-local-training" or meta.get("version") != 3:
        raise Rejected("unsupported_tape")
    result = meta.get("race") or {}
    if (meta.get("complete") is not True or meta.get("confirmed") is not True
            or meta.get("cycle") != "completed" or result.get("status") != "finished_race"
            or meta.get("dropped") or meta.get("inputs_dropped") or meta.get("error")):
        raise Rejected("incomplete_race")
    ticks = race["ticks"]
    sequence = ticks["tick"]
    if (not isinstance(sequence, list) or not 1 <= len(sequence) <= 5000
            or len(sequence) != meta.get("rows") or any(type(v) is not int for v in sequence)
            or any(a >= b for a, b in zip(sequence, sequence[1:]))
            or not _has_inputs(race.get("inputs"))):
        raise Rejected("missing_trace")
    if (not isinstance(plan, dict) or not isinstance(plan.get("actions"), list) or not plan["actions"]):
        raise Rejected("missing_plan")
    takeover = ticks.get("takeover")
    if (result.get("fallback_takeover_triggered") is not False
            or not isinstance(takeover, list) or len(takeover) != len(sequence) or any(v is not False for v in takeover)
            or any(type(result.get(k)) is not int for k in ("planned_actions", "fired_actions", "missed_actions"))
            or result.get("planned_actions") != len(plan["actions"])
            or result.get("fired_actions") != len(plan["actions"]) or result.get("missed_actions") != 0):
        raise Rejected("partial_or_fallback")
    scan_safe_tree(plan)
    if compute_strategy_fingerprint(plan) != result.get("strategy_sha256_12"):
        raise Rejected("plan_mismatch")
    track = meta.get("track") or {}
    if (track.get("matched") is False or meta.get("strategy_matched") is False
            or (plan["city"], plan["track"]) != (track.get("city"), track.get("track"))):
        raise Rejected("track_mismatch")
    return plan


def _strategy(plan, catalog):
    track = catalog.get(plan["city"], {}).get(plan["track"])
    if not track or plan.get("event_id") != track.get("event_id"):
        raise Rejected("unknown_track")
    # Named forks can change the lane chosen at runtime. Keep known identifiers, but
    # map free-form local IDs consistently and strip every free-text annotation.
    known = {item.get("id") for item in track["actions"]}
    known.update(aid for event, aid in _ROUTE_TARGETS if event == track.get("event_id"))
    known.update(("target_left_fork", "industrial_second_ramp", "mp_13_drift_p59"))
    aliases, actions = {}, []
    for action in plan["actions"]:
        clean = {k: v for k, v in action.items() if k != "note"}
        if "id" in action and action["id"] not in known:
            if not isinstance(action["id"], str) or not action["id"]:
                raise Rejected("invalid_action")
            clean["id"] = aliases.setdefault(action["id"], f"recorded_{len(aliases)+1}")
            if clean["id"] in known:
                raise Rejected("ambiguous_action")
        actions.append(clean)
    return rs.build_strategy_share_payload(dict(
        schema_version=2, city=track["city"], track=track["track"], event_id=track.get("event_id"),
        status="scouted", nitro_policy=plan["nitro_policy"], actions=actions))


def _loot(plan, routes):
    route = routes.get(str(plan.get("event_id")))
    if (not route or plan.get("viewport") != [1280, 720]
            or (plan["city"], plan["track"], plan["status"])
            != (route["city"], route["track"], route["route_id"])):
        raise Rejected("unknown_loot_route")
    # LootReplay keeps the base status even on a vehicle-specific variant.
    # Preserve the constraints of exactly one matching route. Never guess a variant.
    variants = [(None, route), *route.get("variants", {}).items()]
    matches = [key for key, spec in variants if plan["actions"] == spec["actions"]]
    if len(matches) != 1:
        raise Rejected("unresolved_loot_variant")
    return rs.build_loot_share_payload(route, variant_key=matches[0])


def _extract(archive, member, tracks, routes):
    try:
        with archive.open(member) as stream:
            raw = stream.read(_MAX_RACE + 1)
        if len(raw) > _MAX_RACE:
            raise Rejected("oversized_race")
        plan = _checked_strategy(_json(raw))
        if plan.get("schema_version") == 2:
            payload = _strategy(plan, tracks)
        else:
            payload = _loot(plan, routes)
        code = rs.encode_share_code(payload)
        return {"ok": True, "code": code, **rs.decode_share_code(code).summary_dict()}
    except Rejected:
        raise
    except (ValueError, AttributeError, TypeError, KeyError, RecursionError, OverflowError,
            zipfile.BadZipFile, RuntimeError, OSError, zlib.error, EOFError) as exc:
        raise Rejected("invalid_record") from exc


def tape_routes(tape: Path, bundle_root: Path, number: int | None = None):
    """Read one race by 1-based archive order or return an anonymous, code-free index."""
    if tape.is_symlink() or not tape.is_file() or tape.stat().st_size > _MAX_ZIP:
        raise Rejected("invalid_batch")
    tracks = _json((bundle_root / rs.STRATEGY_BUNDLE_RELS["all"]).read_bytes())["tracks"]
    routes = _json((bundle_root / rs.LOOT_RULES_REL).read_bytes())["routes"]
    with zipfile.ZipFile(tape) as archive:
        members = _members(archive)
        if number is not None:
            if not 1 <= number <= len(members):
                raise Rejected("race_number_out_of_range")
            return _extract(archive, members[number - 1], tracks, routes)
        index = []
        for i, member in enumerate(members, 1):
            try:
                summary = _extract(archive, member, tracks, routes)
                del summary["code"]
            except Rejected as exc:
                summary = {"ok": False, "reason": str(exc)}
            index.append({"race": i, **summary})
    return {"ok": True, "eligible": sum(row["ok"] for row in index), "races": index}
