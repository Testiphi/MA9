"""Daily loot human routes in 1280x720 controller coordinates."""
from copy import deepcopy
import json
from pathlib import Path
from typing import Any, Mapping

from .race_controller import TDControlCommand

ROUTE = "daily_ktm_rail_v1"
ACTIONS = [
    {"op": "swipe_right", "progress": 7, "ms": 2647.548, "xy": [687, 346], "duration_ms": 135.705, "end": [842, 324], "anchor_ms": 2655},
    {"op": "nitro", "progress": 10, "ms": 3611.687, "xy": [1004, 528]},
    {"op": "nitro", "progress": 13, "ms": 4563.812, "xy": [1013, 518]},
    {"op": "hold", "progress": 30, "ms": 8023.877, "xy": [276, 473], "duration_ms": 1539.645, "anchor_ms": 7889},
    {"op": "nitro", "progress": 38, "ms": 9803.27, "xy": [1074, 458]},
    {"op": "nitro", "progress": 39, "ms": 9955.243, "xy": [1078, 458]},
    {"op": "nitro", "progress": 40, "ms": 10079.264, "xy": [1078, 458]},
    {"op": "hold", "progress": 41, "ms": 10687.426, "xy": [265, 448], "duration_ms": 1936.296},
    {"op": "nitro", "progress": 51, "ms": 12855.307, "xy": [943, 442]},
    {"op": "nitro", "progress": 51, "ms": 12991.752, "xy": [942, 442]},
    {"op": "tap_cut", "progress": 70, "ms": 16875.38, "xy": [314, 438], "duration_ms": 120.077, "anchor_ms": 16767},
    {"op": "nitro", "progress": 74, "ms": 17528.0, "xy": [1054, 425]},
    {"op": "swipe_left", "progress": 77, "ms": 17979.542, "xy": [690, 325], "duration_ms": 95.951, "end": [329, 270]},
    {"op": "nitro", "progress": 80, "ms": 18583.378, "xy": [1021, 385]},
]


LEAP_ROUTE = "daily_ktm_leap_v1"
LEAP_1738_ROUTE = "daily_ktm_leap_1738_jump19shift"
LEAP_SHARED_ACTIONS = [
    {"op": "nitro", "progress": 9, "ms": 3401.161, "xy": [1090, 538], "anchor_ms": 3344},
    {"op": "nitro", "progress": 9, "ms": 3573.043, "xy": [1090, 538]},
    {"op": "swipe_right", "progress": 20, "ms": 5920.853, "xy": [701, 317], "duration_ms": 199.928, "end": [970, 246], "anchor_ms": 5903},
    {"op": "tap_cut", "progress": 31, "ms": 8412.945, "xy": [278, 476], "duration_ms": 160.13, "anchor_ms": 8300},
    {"op": "nitro", "progress": 33, "ms": 8800.832, "xy": [1131, 475]},
    {"op": "nitro", "progress": 37, "ms": 9632.734, "xy": [1131, 474]},
    {"op": "tap_cut", "progress": 45, "ms": 11346.323, "xy": [216, 510], "duration_ms": 74.795, "anchor_ms": 11196},
    {"op": "nitro", "progress": 47, "ms": 11601.433, "xy": [1066, 469]},
    {"op": "nitro", "progress": 47, "ms": 11732.774, "xy": [1068, 466]},
    {"op": "nitro", "progress": 48, "ms": 11860.637, "xy": [1069, 466]},
    {"op": "tap_cut", "progress": 55, "ms": 13464.645, "xy": [221, 529], "duration_ms": 100.037, "anchor_ms": 13309},
    {"op": "nitro", "progress": 57, "ms": 13832.669, "xy": [1075, 458]},
    {"op": "nitro", "progress": 62, "ms": 14725.076, "xy": [1213, 458]},
]


# Only the middle five actions differ from the shared D-class route.
LEAP_1738_ACTIONS = [
    *LEAP_SHARED_ACTIONS[:2],
    {**LEAP_SHARED_ACTIONS[2], "progress": 19},
    {**LEAP_SHARED_ACTIONS[3], "ms": 8812.945},
    {**LEAP_SHARED_ACTIONS[4], "ms": 9200.832},
    {**LEAP_SHARED_ACTIONS[5], "ms": 10032.734},
    {**LEAP_SHARED_ACTIONS[6], "duration_ms": 90},
    *LEAP_SHARED_ACTIONS[7:],
]


PARIS_ROUTE = "daily_ktm_paris_v1"


def paris_gestures():
    """Game clock and progress from the 33.574 s KTM run, coordinates for MA9.

    The video shows contact highlights, not touch coordinates. TD selection
    animations trail the input, so issue the swipe inside the visible fork.
    """
    gestures = []

    def add(op, p, ms, duration=None, anchor=None):
        xy = [1070, 539] if op == "nitro" else [219, 540]
        item = dict(op=op, progress=p, ms=ms, xy=xy)
        if op.startswith("swipe"):
            item.update(xy=[640, 334], end=[899 if op == "swipe_right" else 381, 315])
        if duration is not None:
            item["duration_ms"] = duration
        if anchor is not None:
            item["anchor_ms"] = anchor
        gestures.append(item)

    add("nitro", 2, 2191, anchor=1941)
    add("nitro", 2, 2391)
    add("hold", 15, 6891, 5217, 6741)
    add("swipe_right", 27, 11291, 105, 11091)
    add("nitro", 29, 12241)
    add("nitro", 30, 12391)
    add("nitro", 30, 12592)
    add("hold", 33, 13499, 117, 13399)
    add("nitro", 33, 13603)
    add("swipe_left", 35, 14249, 100, 14049)
    add("nitro", 36, 14399)
    add("hold", 39, 15349, 83, 15299)
    for p, ms in ((39, 15399), (39, 15549), (40, 15699), (40, 15799), (41, 15949)):
        add("nitro", p, ms)
    add("hold", 45, 16949, 167, 16949)
    add("nitro", 45, 17149)
    add("hold", 47, 17549, 100)
    add("nitro", 47, 17649)
    add("hold", 48, 17949, 83)
    add("nitro", 49, 18049)
    add("nitro", 51, 18799)
    add("hold", 56, 20549, 183, 20249)
    add("nitro", 57, 20699)
    add("nitro", 57, 20799)
    add("swipe_left", 58, 20949, 110)
    add("tap_cut", 60, 21650, 90, 21550)
    add("nitro", 63, 22350, anchor=22300)
    add("nitro", 64, 22800)
    add("hold", 72, 24999, 2400, 24849)
    add("nitro", 79, 27599)
    add("nitro", 80, 27799)
    add("hold", 85, 29449, 183, 29249)
    add("nitro", 86, 29599)
    add("nitro", 89, 30499)
    return gestures


# Monday first, local game day. The schedule corroborates OCR, never starts a route alone.
DEFAULT_LOOT_WEEK = (
    ("大桥海湾", "喧闹铁路", 2),
    ("神山垭口", "信仰之跃", 45),
    ("明珠港口", "东方巴黎", 50),
    ("古老斗技场", "跌宕之路", 58),
    ("沙漠迷雾", "国王的复兴", 61),
    ("高地穿梭", "高原峡谷", 23),
    ("西部牧场", "铁道迷", 8),
)
DEFAULT_ELIGIBLE_VEHICLES = (
    "KTM X BOW GTX",
    "NISSAN LEAF NISMO RC",
    "CHEVROLET CAMARO ZL1 50TH EDITION",
    "DS AUTOMOBILES DS E TENSE",
)


def default_loot_rules() -> dict[str, Any]:
    """Built-in 7-day schedule and verified human routes when no override rule pack is active."""
    return {
        "schema_version": 1,
        "week": [list(row) for row in DEFAULT_LOOT_WEEK],
        "eligible_vehicles": list(DEFAULT_ELIGIBLE_VEHICLES),
        "routes": {
            "2": {
                "event_id": 2, "city": "大桥海湾", "track": "喧闹铁路", "route_id": ROUTE,
                "reason_prefix": "rail", "independent_drift": False, "ktm_only": False,
                "allow_ds_unrated_verified": True, "requires_loading_ocr": False,
                "actions": deepcopy(ACTIONS),
            },
            "45": {
                "event_id": 45, "city": "神山垭口", "track": "信仰之跃", "route_id": LEAP_ROUTE,
                "reason_prefix": "leap", "independent_drift": False, "ktm_only": False,
                "allow_ds_unrated_verified": True, "requires_loading_ocr": True,
                "actions": deepcopy(LEAP_SHARED_ACTIONS),
                "variants": {
                    "ktm_1738": {
                        "route_id": LEAP_1738_ROUTE, "requires_loading_ocr": True,
                        "actions": deepcopy(LEAP_1738_ACTIONS),
                    }
                },
            },
            "50": {
                "event_id": 50, "city": "明珠港口", "track": "东方巴黎", "route_id": PARIS_ROUTE,
                "reason_prefix": "paris", "independent_drift": True, "ktm_only": False,
                "allow_ds_unrated_verified": True, "requires_loading_ocr": True,
                "actions": paris_gestures(),
            },
        },
    }


class _ResolvedRules(dict):
    """Carry bundle provenance outside the serializable rules and route schemas."""

    def __init__(self, rules, resolver):
        super().__init__(rules)
        self.resolver = resolver


def load_loot_rules(bundle_root: str | Path | None = None,
                    data_root: str | Path | None = None) -> dict[str, Any]:
    """Resolve ``data/sources/daily_loot_rules.json`` via ``ResourceResolver`` with builtin fallback."""
    if bundle_root is None:
        return default_loot_rules()
    from .engine.resource_pack import ResourceResolver, validate_resource_payload
    from .ma9_log import log

    rel = "data/sources/daily_loot_rules.json"
    resolver = ResourceResolver(bundle_root, data_root)
    resolved = resolver.resolve_resource(rel)
    if not resolved.is_file():
        return _ResolvedRules(default_loot_rules(), resolver)
    try:
        raw = resolved.read_bytes()
        validate_resource_payload(rel, raw)
        return _ResolvedRules(json.loads(raw), resolver)
    except (OSError, ValueError) as exc:
        log("PKG", 3, "override_fallback", path=rel, reason=type(exc).__name__)
        builtin = resolver.builtin_path(rel)
        if builtin != resolved and builtin.is_file():
            try:
                raw_b = builtin.read_bytes()
                validate_resource_payload(rel, raw_b)
                return _ResolvedRules(json.loads(raw_b), resolver)
            except (OSError, ValueError):
                pass
        return _ResolvedRules(default_loot_rules(), resolver)


def _strategy_field(strategy: Any, key: str) -> Any:
    return strategy.get(key) if isinstance(strategy, Mapping) else getattr(strategy, key, None)


def strategy_label(strategy):
    if not strategy:
        return "通用智能驾驶"
    status = _strategy_field(strategy, "status") or "unknown"
    detail = {"verified_live": "实机认证", "scouted": "当前为探索级路线，可在路线页微调覆盖",
              "draft_3d_prior": "几何草案"}.get(status, "未认证")
    return f"策略等级 {status} · {detail}"


def _saturday_calibration(resolver, current, *, stock=False):
    """Only replace an unchanged built-in track. Leave authored and hotfixed routes alone."""
    from hashlib import sha256
    from .engine.route_share import STRATEGY_BUNDLE_RELS
    from .race_strategy_schema import validate_track_strategy_v2

    city, track, event = DEFAULT_LOOT_WEEK[5]
    if not current or (current.get("city"), current.get("track"), current.get("event_id")) != (city, track, event):
        return None
    if not stock:
        base = resolver.builtin_path(STRATEGY_BUNDLE_RELS["all"])
        if not base.is_file() or json.loads(base.read_bytes())["tracks"].get(city, {}).get(track) != current:
            return None
    path = resolver.resolve_resource(STRATEGY_BUNDLE_RELS["gauntlet"])
    if not path.is_file():
        return None
    raw = path.read_bytes()
    candidate = json.loads(raw)["tracks"].get(city, {}).get(track)
    if candidate and (candidate.get("city"), candidate.get("track"), candidate.get("event_id")) == (city, track, event):
        validate_track_strategy_v2(candidate)
        if candidate.get("actions"):
            return candidate, sha256(raw).hexdigest()


def track_resources(bundle, data, *, calibrate=True):
    """Keep the full recognition catalogue, with the Saturday calibration for stock routes only."""
    from hashlib import sha256
    from .engine.route_share import ResourceResolver, STRATEGY_BUNDLE_RELS, route_key

    resolver = ResourceResolver(bundle, data)
    rel = STRATEGY_BUNDLE_RELS["all"]
    path = resolver.resolve_resource(rel)
    raw = path.read_bytes()
    doc = json.loads(raw)
    digests = {None: sha256(raw).hexdigest()}
    if not calibrate:
        return path, doc, digests
    city, track, event = DEFAULT_LOOT_WEEK[5]
    current = doc["tracks"].get(city, {}).get(track)
    local = route_key(city, track) in doc.get("local_route_keys", ())
    if not local and (match := _saturday_calibration(resolver, current, stock=path == resolver.builtin_path(rel))):
        doc["tracks"][city][track], digests[event] = match
    return path, doc, digests


def resolve_track(bundle, data, city, track):
    _, doc, _ = track_resources(bundle, data)
    strategy = doc["tracks"].get(city, {}).get(track)
    if not strategy or (strategy["city"], strategy["track"]) != (city, track):
        raise ValueError("no such route")
    return strategy


def matches(strategy, car, *, rules: Mapping[str, Any] | None = None):
    cfg = rules or default_loot_rules()
    ev_id = _strategy_field(strategy, "event_id")
    route_spec = (cfg.get("routes") or {}).get(str(ev_id))
    if not isinstance(route_spec, Mapping):
        return False
    if (_strategy_field(strategy, "city") != route_spec.get("city")
            or _strategy_field(strategy, "track") != route_spec.get("track")
            or _strategy_field(strategy, "status") not in ("verified_live", "scouted", "draft_3d_prior")
            or car.get("grade") != "D"):
        return False
    title = car.get("vehicle_title")
    eligible = set(cfg.get("eligible_vehicles") or DEFAULT_ELIGIBLE_VEHICLES)
    # A stale bundled flag must not narrow the shared fleet on these three routes.
    if (route_spec.get("ktm_only") and route_spec.get("route_id") not in (ROUTE, LEAP_ROUTE, PARIS_ROUTE)
            and title != "KTM X BOW GTX"):
        return False
    rated = type(car.get("rating")) is int and car["rating"] > 0
    ds_ok = (bool(route_spec.get("allow_ds_unrated_verified")) and car.get("rating") is None
             and title == "DS AUTOMOBILES DS E TENSE" and car.get("verified_ds_detail") is True)
    return title in eligible and (rated or ds_ok)


def daily_replay(strategy, car, map_source, *, rules: Mapping[str, Any] | None = None):
    from .ma9_log import log

    cfg = rules or default_loot_rules()
    # LootHost passes its private weekly copy to both route_for_car and the TD driver.
    # Bind before fingerprinting, without changing the recognition catalog or a local route.
    if (isinstance(cfg, _ResolvedRules) and type(strategy) is dict
            and str(_strategy_field(strategy, "event_id")) not in cfg.get("routes", {})):
        if match := _saturday_calibration(cfg.resolver, strategy):
            strategy.update(match[0])
    if strategy:
        log("RCR", 102, strategy_label(strategy), track=_strategy_field(strategy, "track"), source=map_source)
    if not strategy or not matches(strategy, car, rules=cfg):
        return None
    ev_id = _strategy_field(strategy, "event_id")
    replay = LootReplay(ev_id, rules=cfg)
    if replay.requires_loading_ocr and map_source not in ("loading_ocr", "loading_ocr_weekly"):
        return None
    return replay


class LootReplay:
    def __init__(self, event_id=2, *, ktm_1738=False, rules: Mapping[str, Any] | None = None):
        cfg = rules or default_loot_rules()
        route_spec = (cfg.get("routes") or {}).get(str(event_id))
        if not isinstance(route_spec, Mapping):
            raise ValueError("unknown loot route")
        variants = route_spec.get("variants") or {}
        if ktm_1738 and "ktm_1738" not in variants:
            raise ValueError("KTM 1738 route requires Leap of Faith")
        # Keep both historical tape IDs, but drive the 19% jump for every eligible car.
        shared_leap = route_spec["route_id"] == LEAP_ROUTE and "ktm_1738" in variants
        chosen = variants["ktm_1738"] if shared_leap or ktm_1738 else route_spec
        self.requires_loading_ocr = bool(chosen.get("requires_loading_ocr"))
        city = str(route_spec["city"])
        track = str(route_spec["track"])
        status = str(route_spec["route_id"])
        self.route = str(chosen.get("route_id") or status)
        self._independent_drift = bool(route_spec.get("independent_drift", self.route == PARIS_ROUTE))
        self._reason_prefix = str(route_spec.get("reason_prefix") or f"loot{event_id}")
        self.gestures = deepcopy(list(chosen["actions"]))
        self.index = 0
        self.fired = 0
        self.offset = None
        self.release = None
        self.log = []
        self.plan = dict(city=city, track=track, event_id=event_id, status=status,
                         actions=self.gestures, viewport=[1280, 720])

    def step(self, ms, p, valid, act):
        cmd = TDControlCommand(source=self.plan["status"])
        if self.release is not None:
            if act.drift_held and ms < self.release and valid:
                cmd.drift_cmd = "hold"
                if not self._independent_drift:
                    return cmd
            else:
                self.release = None
                if not self._independent_drift:
                    return cmd
        if not valid or self.index >= len(self.gestures):
            return cmd
        i = self.index
        g = self.gestures[i]
        # A late progress reading must never consume an action, even between anchors.
        if p < g["progress"]:
            return cmd
        if "anchor_ms" in g and self.offset is None:
            self.offset = ms - g["anchor_ms"]
        if ms < g["ms"] + self.offset:
            return cmd
        self.index += 1
        following = self.gestures[self.index] if self.index < len(self.gestures) else None
        if following and "anchor_ms" in following:
            self.offset = None
        if p > g["progress"] + 5:
            self.log.append([i, ms, p, "skipped"])
            return cmd
        # Preserve the recorded spacing of a burst even when its first tap ran late.
        if following and self.offset is not None and following["progress"] == g["progress"]:
            self.offset = ms - g["ms"]
        self.fired += 1
        cmd.reasons = [f"{self._reason_prefix}_{i + 1}"]
        self.log.append([i, ms, p, "fired"])
        # The actuator projects this canonical layer exactly once, immediately before dispatch.
        coords = getattr(act, "reference_coords", act.coords)
        a = tuple(g["xy"])
        if g["op"].startswith("swipe"):
            cmd.route_cmd = g["op"]
            b = tuple(g["end"])
            coords[cmd.route_cmd + "_from"] = a
            coords[cmd.route_cmd + "_to"] = b
            act.swipe_duration_ms = round(g["duration_ms"])
        elif g["op"] == "hold":
            coords["brake_drift"] = a
            cmd.drift_cmd = "hold"
            self.release = ms + g["duration_ms"]
        elif g["op"] == "tap_cut":
            coords["brake_drift"] = a
            act.nitro_cut_hold_s = g["duration_ms"] / 1000
            cmd.drift_cmd = "tap_cut"
        else:
            coords["nitro"] = a
            cmd.nitro_cmd = "tap_1"
        return cmd
