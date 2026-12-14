"""Opt-in A9RL trial. Modify one action of an already admitted V2 copy."""
from copy import deepcopy
from datetime import date
import hashlib
import json

from .race_strategy_schema import validate_track_strategy_v2

WINDOWS = {
    "yellow_bottle_right": (25, '9712a4b53fd49af4fe26169b9ddc96251f3080f82a3c501218473aeb6d515dce', 2, 4),
    "coast_curve_right": (16, '838b6a17e671d986b4a176bd7620c86641bc620f5518fc9775a7fc3002fe8f31', 34, 36),
    "open_right_alley": (29, '9179e7d1d3625ed7207ec71f5e0a969165ee63142c7eb520fc386b11ec7ff115', 6, 9),
    "subway_right_turn": (29, '9179e7d1d3625ed7207ec71f5e0a969165ee63142c7eb520fc386b11ec7ff115', 53, 57),
}


def fingerprint(doc):
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


TIMINGS = {
    "mp_02_swipe_left_p11": (517, '98d64f3236e52dfa4572ada01987fb8eaf3305abb29a3dfaaedf366e2ea4f84b', 14),
    "mp_03_swipe_left_p63": (1850, 'ae7cd12e6c0d4d2170766bab444ce2ec22a4d882116a0f0ae0e503ef0d97fc68', 65),
    "mp_08_double_nitro_p43": (520, 'ff72c9378eb8d3494396c56f026ad4bbbdd75dff92357e132d13581fec054ea3', None),
    "mp_10_swipe_right_p35": (789, 'c509e8a24ccb87897ca195d6c653c8594b997e217d90e51c058e4de33f58044f', 37),
    "mp_11_swipe_right_p44": (10, '2e43f4c18518f17d3fb32a057913ca5372ad867bf7bb74648c47977800e8d9a0', 45),
    "mp_14_swipe_left_p49": (517, '98d64f3236e52dfa4572ada01987fb8eaf3305abb29a3dfaaedf366e2ea4f84b', 50),
    "mp_16_swipe_right_p60": (780, 'd59c0707aead39b78a2fad233c6c405b9999c375bc6fe710fb27bb168d77d60f', 62),
    "mp_19_swipe_right_p63": (37, 'f7bb149304e680b28556c022ffbc99f2385c58c5e223a909bfe04755f7f6168a', 65),
    "mp_26_tap_nitro_p59": (2052, '94adfb36125b1373e161ef6bea00dcf6ab1b1e390ef72c3b1d572b8caf3c9e97', None),
    "mp_31_swipe_right_p71": (2052, '94adfb36125b1373e161ef6bea00dcf6ab1b1e390ef72c3b1d572b8caf3c9e97', 74),
    "x2b_left": (33, 'b919aa6cb433cc639af9b42db6190039842b36390ecaa38769bf9bd8c40f1466', 60),
}

NITRO = {
    "final_straight_blue": (388, "5991a6cfdff53ca97fec5a1d493257a738b580a581f422614759fba814764ad9", 91, 96, "PEUGEOT 9X8"),
    "final_blue": (8, "e8a3cbc6c6502c6e019c9fbb0b40936107cdeca84c428b47c79698cf8acc6373", 91, 95, "MCLAREN SPEEDTAIL"),
}
PROFILE = "strategy-trial-1214.json"


def trial_profile():
    alternatives = {"2052": "mp_31_swipe_right_p71", "517": "mp_02_swipe_left_p11",
                    "29": "subway_right_turn"}
    arena = {"25": "yellow_bottle_right", "16": "coast_curve_right", "29": "open_right_alley",
             "388": "final_straight_blue", "8": "final_blue", "33": "x2b_left"}
    mp = {str(event): key for key, (event, _, _) in TIMINGS.items()
          if key.startswith("mp_") and key not in alternatives.values()}
    return {"enabled": True, "day": "2026-12-14", "arena": arena,
            "multiplayer": mp, "alternatives": alternatives}


def trial_strategy(root, doc, evidence, *, multiplayer_model=None, arena_model=None):
    """Called after catalog admission. A combined profile supersedes legacy files."""
    if not root or not doc:
        return doc
    mp = multiplayer_model is not None
    try:
        path = root / "config" / PROFILE
        combined = path.is_file()
        if not combined:
            path = path.with_name("mp-trial-1214.json" if mp else "arena-trial-1214.json")
        cfg = json.loads(path.read_bytes())
        if cfg["day"] != date.today().isoformat() or cfg["enabled"] is not True:
            return doc
        mode = "multiplayer" if mp else "arena"
        key = cfg[mode if combined else "windows"][str(doc["event_id"])]
        if key in TIMINGS:
            if not combined or mp != key.startswith("mp_"):
                return doc
            event, base, start = TIMINGS[key]
            end = None
        elif key in NITRO:
            event, base, start, end, model = NITRO[key]
            if (multiplayer_model if mp else arena_model) != model:
                return doc
        else:
            event, base, start, end = WINDOWS[key]
        if not (mp and key in TIMINGS) and doc.get("status") != "verified_live":
            return doc
        if event != doc["event_id"] or base != fingerprint(doc):
            return doc
        trial = deepcopy(doc)
        item, = [a for a in trial["actions"] if a["id"] == key]
        if start is None:
            trial["actions"].remove(item)
        else:
            item["progress_gte"] = start
            if end is not None:
                item["not_after"] = end
            end = item.get("not_after")
        trial["actions"].sort(key=lambda a: a["progress_gte"])
        trial.update(status="scouted", benchmarks=[])
        validate_track_strategy_v2(trial)
        evidence.update(trial=key, baseline=base[:12], trial_hash=fingerprint(trial)[:12],
                        window=[start, end] if start is not None else [], removed=start is None)
        return trial
    except (OSError, ValueError, TypeError, KeyError):
        return doc
