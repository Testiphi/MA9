"""Literal event rules. A match never authorizes a start, purchase or input."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import unicodedata

from .live_events import MANDATORY_EXCLUDED_TOKENS
from .resource_pack import MAX_RESOURCE_BYTES, ResourceResolver
from .route_share import decode_share_code, encode_share_code, validate_route_share_payload
from .route_share_schema import no_duplicate_keys, reject_json_constant, scan_safe_tree

PLAYBOOKS_REL = "data/sources/event_playbooks.json"
ALIASES_REL = "data/sources/vehicle_name_aliases.json"
MODES = ("hunt", "daily_conditional", "season_special", "weekend_rampage", "daily_loot")
_SELECT = ("city", "track", "event_id", "car", "min_rating", "max_rating")
# Superset of spending/confirmation vetoes, also usable by the offline CLI without OpenCV.
_VETO = re.compile("排名|排行|排位|暴动|擂台|巅峰|寻车竞赛|RANK|LEADERBOARD|购买|买票|补票|补充票券|补充燃油|充值|支付|消费|"
                   "消耗|花费|付款|蓝币|点券|代币|补油|补充油量|加油|广告|礼包|门票|票数不足|确认|确定|取消|"
                   "是否|价格|售价|兑换|[¥￥$€£]|[0-9][元円]|BUY|PURCHASE|PAYNOW|SPEND|VOUCHER|TOKEN|"
                   "REFILL|WATCHAD|TICKET|CONFIRM|CANCEL|PRICE|RMB|CNY|USD|SCRIPT|__|EXEC\\(|EVAL\\(")


def _require(condition, field):
    if not condition:
        raise ValueError(f"invalid event rule: {field}")


def _fold(text):
    return "".join(unicodedata.normalize("NFKC", text).upper().split())


def _unsafe(text, mode):
    compact = _fold(text)
    key = re.sub(r"[\W_]", "", compact).replace("M9", "")
    return (not key or _VETO.search(compact) or _VETO.search(key)
            or any(t in key and not (t == "寻车" and mode == "hunt") for t in MANDATORY_EXCLUDED_TOKENS))


def _literal(value, mode=""):
    _require(isinstance(value, str) and 0 < len(value) <= 120 and value.isprintable()
             and re.fullmatch(r"[\w .:：&+·'’()/™®-]+", value) and not _unsafe(value, mode), "literal")
    return _fold(value)


def _number(value, low=0, high=10000):
    _require(type(value) is int and low <= value <= high, "integer range")
    return value


def _names(values, mode=""):
    _require(isinstance(values, list) and len(values) <= 64, "names")
    _require(len({_literal(v, mode) for v in values}) == len(values), "duplicate name")


def validate_vehicle_aliases_payload(doc):
    """Keep the flat source -> catalog title format used by import_vehicle_data."""
    scan_safe_tree(doc)
    _require(isinstance(doc, dict) and 0 < len(doc) <= 2048, "aliases")
    keys = {}
    for name, target in doc.items():
        key = _literal(name)
        _require(key not in keys, "duplicate alias")
        keys[key] = _literal(target)
    _require(all(t not in keys or keys[t] == t for t in keys.values()), "nested alias")
    return doc


def _selector(route):
    return tuple(_fold(route[k]) if isinstance(route.get(k), str) else route.get(k) for k in _SELECT)


def _validate_route(route):
    _require(isinstance(route, dict) and set(route) <= {*_SELECT, "payload"}, "route")
    try:
        payload = route.get("payload")
        _require(isinstance(payload, dict), "payload")
        encode_share_code(payload)  # Enforce schema and both raw and compressed v1 bounds.
    except (TypeError, OverflowError) as exc:
        raise ValueError("invalid route payload") from exc
    for k in ("city", "track", "event_id"):
        if k in route:
            _require(route[k] is not None and type(route[k]) is type(payload.get(k)) and route[k] == payload[k], k)
    if "car" in route:
        _literal(route["car"])
    _require(_number(route.get("min_rating", 0)) <= _number(route.get("max_rating", 10000)), "rating")
    return _selector(route)


def _validate_book(book):
    _require(isinstance(book, dict) and set(book) == {"id", "mode", "enabled", "match", "car_policy", "routes"}, "book")
    mode, match, policy = book["mode"], book["match"], book["car_policy"]
    _require(isinstance(book["id"], str) and re.fullmatch("[a-z0-9][a-z0-9_-]{0,47}", book["id"]), "id")
    _require(mode in MODES and type(book["enabled"]) is bool, "mode/enabled")
    _require(isinstance(match, dict) and set(match) <= {"title_tokens", "prefix", "suffix", "stage",
                                                        "direct_prescribed_car"}, "match")
    tokens = match.get("title_tokens", [])
    _names(tokens, mode)
    _require(tokens or "prefix" in match or "suffix" in match, "empty match")
    for k in ("prefix", "suffix"):
        if k in match:
            _literal(match[k], mode)
    if "stage" in match:
        _number(match["stage"], 1, 999)
    if match.get("direct_prescribed_car") is not None:
        _literal(match["direct_prescribed_car"])
    _require(isinstance(policy, dict) and set(policy) == {"priority_cars", "min_score", "strict_priority",
                                                          "allow_fallback"}, "car_policy")
    _names(policy["priority_cars"])
    _number(policy["min_score"])
    _require(all(type(policy[k]) is bool for k in ("strict_priority", "allow_fallback")), "policy flags")
    routes = book["routes"]
    _require(isinstance(routes, list) and len(routes) <= 128, "routes")
    _require(len({_validate_route(r) for r in routes}) == len(routes), "duplicate route")


def validate_playbooks_payload(doc):
    scan_safe_tree(doc)
    _require(isinstance(doc, dict) and set(doc) == {"schema_version", "playbooks"}, "document")
    _number(doc["schema_version"], 1, 1)
    books = doc["playbooks"]
    _require(isinstance(books, list) and len(books) <= 256, "playbooks")
    for book in books:
        _validate_book(book)
    _require(len({b["id"] for b in books}) == len(books), "duplicate id")
    return doc


def parse_resource(rel, raw):
    _require(0 < len(raw) <= MAX_RESOURCE_BYTES, "resource size")
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=no_duplicate_keys, parse_constant=reject_json_constant)
    return {PLAYBOOKS_REL: validate_playbooks_payload, ALIASES_REL: validate_vehicle_aliases_payload}[rel](doc)


def _load(bundle_root, data_root, rel, empty):
    try:
        path = ResourceResolver(bundle_root, data_root).resolve_resource(rel)
        if not path.is_symlink() and path.is_file() and path.stat().st_size <= MAX_RESOURCE_BYTES:
            return parse_resource(rel, path.read_bytes())
    except (OSError, ValueError, RecursionError):
        pass
    return empty


def load_resolved_playbooks(bundle_root, data_root=None):
    return _load(bundle_root, data_root, PLAYBOOKS_REL, {"schema_version": 1, "playbooks": []})


def load_resolved_vehicle_aliases(bundle_root, data_root=None):
    return _load(bundle_root, data_root, ALIASES_REL, {})


def match_event_playbook(doc, mode, title, stage=None):
    from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND
    if mode not in MODES or not isinstance(title, str) or _unsafe(title, mode):
        return None
    text, hits = _fold(title), []
    if PRICE_OR_CONFIRMATION.search(text) or SPEND.search(text):
        return None
    for book in doc["playbooks"]:
        m = book["match"]
        if not book["enabled"] or mode != book["mode"]:
            continue
        if "stage" in m and (type(stage) is not int or stage != m["stage"]):
            continue
        if (text.startswith(_fold(m.get("prefix", ""))) and text.endswith(_fold(m.get("suffix", "")))
                and all(_fold(t) in text for t in m.get("title_tokens", []))):
            hits.append(book)
    hits = [b for b in hits if "stage" in b["match"]] or hits
    return hits[0] if len(hits) == 1 else None


def _car(name, aliases):
    key = _fold(name) if isinstance(name, str) else ""
    return next((_fold(t) for n, t in (aliases or {}).items() if _fold(n) == key), key)


def resolve_playbook_car_policy(book):
    policy = book["car_policy"]
    direct = book["match"].get("direct_prescribed_car")
    return dict(policy, priority_cars=[direct], strict_priority=True, allow_fallback=False) if direct else dict(policy)


def select_playbook_car(book, candidates, aliases=None):
    """Rank already eligible cars. Never bypass the host's garage, fuel or start checks."""
    if not book or not book["enabled"]:
        return None
    policy = resolve_playbook_car_policy(book)
    order = [_car(c, aliases) for c in policy["priority_cars"]]
    ranked = []
    for c in candidates:
        name = _car(c.get("title") or c.get("vehicle_title"), aliases)
        score = c.get("score", c.get("rating"))
        if not name or type(score) is not int or not 0 < score <= 10000 or score < policy["min_score"]:
            continue
        if name in order or policy["allow_fallback"]:
            rank = (order.index(name) if policy["strict_priority"] else 0) if name in order else len(order)
            ranked.append((rank, -score, c))
    return min(ranked, key=lambda r: (r[0], r[1]))[2] if ranked else None


def resolve_playbook_route(book, *, city=None, track=None, event_id=None, car=None, rating=None, aliases=None):
    """Return a validated route envelope. Equally specific conflicts do not select a route."""
    if not book or not book["enabled"]:
        return None
    hits = []
    for r in book["routes"]:
        if any(k in r and (type(v) is not type(r[k]) or r[k] != v)
               for k, v in (("city", city), ("track", track), ("event_id", event_id))):
            continue
        if "car" in r and _car(car, aliases) != _car(r["car"], aliases):
            continue
        if "min_rating" in r or "max_rating" in r:
            if type(rating) is not int or not r.get("min_rating", 1) <= rating <= r.get("max_rating", 10000):
                continue
        hits.append((len(r), r["payload"]))
    specificity = max((n for n, _ in hits), default=0)
    best = [p for n, p in hits if n == specificity]
    return validate_route_share_payload(best[0]) if len(best) == 1 else None


def bind_playbook_from_ma9r1(code, *, repo_root, playbook_id, mode, match, stage=None, cars=None,
                             min_score=None, route_car=None, min_rating=None, max_rating=None):
    """Replace only the same selector, preserving other cars, maps and disabled rules."""
    decoded = decode_share_code(code)
    root = Path(repo_root).resolve()
    path = root / PLAYBOOKS_REL
    _require(not path.is_symlink() and path.resolve().is_relative_to(root), "output path")
    old = path.read_bytes() if path.exists() else None
    doc = parse_resource(PLAYBOOKS_REL, old) if old is not None else {"schema_version": 1, "playbooks": []}
    book = next((b for b in doc["playbooks"] if b["id"] == playbook_id), None)
    if book is None:
        policy = dict(priority_cars=[], min_score=0, strict_priority=False, allow_fallback=True)
        book = dict(id=playbook_id, mode=mode, enabled=True, match={}, car_policy=policy, routes=[])
        doc["playbooks"].append(book)
    _require(mode == book["mode"], "mode change")
    book["match"]["title_tokens"] = [match] if isinstance(match, str) else match
    if stage is not None:
        book["match"]["stage"] = stage
    if cars is not None:
        book["car_policy"].update(priority_cars=cars, strict_priority=True, allow_fallback=False)
    if min_score is not None:
        book["car_policy"]["min_score"] = min_score
    filters = dict(city=decoded.city, track=decoded.track, event_id=decoded.event_id, car=route_car,
                   min_rating=min_rating, max_rating=max_rating)
    entry = dict(payload=decoded.payload, **{k: v for k, v in filters.items() if v is not None})
    key = _validate_route(entry)
    routes = book["routes"]
    pos = next((i for i, r in enumerate(routes) if _selector(r) == key), len(routes))
    routes[pos:pos+1] = [entry]
    raw = (json.dumps(validate_playbooks_payload(doc), ensure_ascii=False, indent=2) + "\n").encode()
    _require(len(raw) <= MAX_RESOURCE_BYTES, "size")
    if raw != old:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f".playbooks-{os.urandom(8).hex()}.tmp")
        try:
            temp.write_bytes(raw)
            _require((path.read_bytes() if path.exists() else None) == old, "concurrent edit")
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    return dict(ok=True, id=playbook_id, path=str(path), changed=raw != old, routes=len(routes))
