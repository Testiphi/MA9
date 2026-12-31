"""Android race observations and shared per-track route management."""
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from ma9_agent.engine import route_share as routes


class Hud:
    def __init__(self, bundle):
        from ma9_agent.td_hud_reader import MonotonicProgressTracker, TDProgressReader, resolve_progress_template_path
        self.tracker = MonotonicProgressTracker(TDProgressReader(resolve_progress_template_path(bundle)))

    @staticmethod
    def frame(raw, meta):
        from ma9_agent.frame_decode import rgba_bytes_to_bgr
        from ma9_agent.viewport import ViewportLayout, bind_capture
        w, h, stride, left, right, *overlay = map(int, meta)
        frame = rgba_bytes_to_bgr(bytes(raw), w, h, stride)
        layout = ViewportLayout.from_frame(frame, safe_inset_left=left, safe_inset_right=right)
        return bind_capture(frame, layout=layout, overlay=tuple(overlay) or None)

    def progress(self, raw, meta, uptime):
        value, _, fresh = self.tracker.update(self.frame(raw, meta), uptime / 1000)
        return value if fresh else -1


def maintenance_probe(bundle, callbacks):
    """One fresh, read-only observation. A connection dialog wins over the home tabs behind it."""
    from ma9_agent.nav_index import identify_screen
    from ma9_agent.ocr_pipeline import BridgeOcr
    from ma9_agent.screen_evidence import merged
    from ma9_agent.viewport import capture_canvas, capture_overlay

    meta = callbacks.capturePageFrameMeta()
    raw = Hud.frame(callbacks.takeLastRgbaBytes(), meta)
    canvas, _ = capture_canvas(raw, safe_inset_left=int(meta[3]), safe_inset_right=int(meta[4]))
    ocr = BridgeOcr(callbacks, Path(bundle) / "ocr")
    rows = ocr(canvas, exclude=capture_overlay(canvas))
    text = merged(rows)
    # The bundled engine owns the notice vocabulary and time extraction.
    try:
        from ma9_agent.engine.maintenance_notice import detect_maintenance_state
    except ModuleNotFoundError as exc:
        if exc.name != "ma9_agent.engine.maintenance_notice":
            raise
    else:
        match = detect_maintenance_state(rows)
        if match.active:
            return "maintenance:" + (match.estimated_open_hhmm or "")
    if any(word in text for word in ("维护公告", "维护中", "停服维护", "服务器维护", "连接失败", "连接超时",
                                      "无法连接", "网络异常", "网络错误", "断开连接", "重新连接", "异地登录")):
        return "blocked"
    observation = identify_screen(canvas, rows, root=Path(bundle))
    if observation.node_id.startswith("modal."):
        return "blocked"
    return "home" if observation.is_home else "waiting"


class Companion(Hud):
    def __init__(self, bundle, data, callbacks):
        from ma9_agent.ocr_pipeline import BridgeOcr
        from ma9_agent.race_strategy_schema import RaceStrategyCatalog
        from ma9_agent.track_recognizer import TrackRecognizer
        super().__init__(bundle)
        resolver = routes.ResourceResolver(bundle, data)
        catalog = RaceStrategyCatalog.load(resolver.resolve_resource(routes.STRATEGY_BUNDLE_RELS["all"]))
        self.maps = TrackRecognizer(catalog)
        self.ocr = BridgeOcr(callbacks, Path(bundle) / "ocr")
        self.track = None
        self.last_title = -1000

    def observe(self, raw, meta, uptime):
        from ma9_agent.engine.race_loading import loading_text_roi, _loading_observation
        from ma9_agent.td_hud_reader import is_race_hud_alive
        from ma9_agent.viewport import capture_overlay
        frame = self.frame(raw, meta)
        hud = is_race_hud_alive(frame)
        if not self.track and not hud.entry_signal and uptime - self.last_title >= 300:
            self.last_title = uptime
            rows = self.ocr(frame, loading_text_roi(frame), exclude=capture_overlay(frame))
            pair, conflict = _loading_observation(frame, rows, self.maps, None, None)
            if pair and not conflict and _loading_observation(frame, rows, self.maps, None, None, minimum=.86) == (pair, False):
                self.track = pair
        value, _, fresh = self.tracker.update(frame, uptime / 1000) if self.track and hud.alive else (0, None, False)
        city, track = self.track or ("", "")
        return json.dumps(dict(city=city, track=track, alive=hud.alive, progress=value if fresh else -1))


def _key(row):
    return routes.route_key(row["city"], row["track"])


def _snapshot(data):
    """The engine only indexes active layers. Retain the index even with every track off."""
    root = Path(data).resolve()
    path = root / routes.ROUTE_SHARE_STATE_REL
    files = routes._load_existing_overrides(root)
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ValueError("invalid route index path")
    if not path.exists() and not files:
        return root, [], files, None
    raw = path.read_bytes()
    state = json.loads(raw)
    version = routes.override_status(root, routes=True)["pack_version"] if files else "disabled"
    if state.get("schema_version") != 1 or state.get("pack_version") != version:
        raise ValueError("route state changed")
    entries = state["routes"]
    used = set()
    docs = {rel: json.loads(data) for rel, data in files.items()}
    for row in entries:
        active = row.setdefault("enabled", True)
        targets = row["targets"]
        allowed = ({routes.LOOT_RULES_REL} if row["kind"] == routes.KIND_DAILY_LOOT
                   else set(routes.STRATEGY_BUNDLE_RELS.values()))
        if type(active) is not bool or not isinstance(targets, list) or not targets or not set(targets) <= allowed:
            raise ValueError("invalid route targets or enabled flag")
        if active:
            if not set(targets) <= docs.keys():
                raise ValueError("missing active route bundle")
            used.update(targets)
            if "code" not in row:
                row["code"] = routes.encode_share_code(routes._payload(docs[targets[0]], row))
        if not isinstance(row.get("code"), str):
            raise ValueError("missing saved route code")
        decoded = routes.decode_share_code(row["code"])
        if (decoded.sha256 != row["sha256"] or decoded.kind != row["kind"]
                or (decoded.city, decoded.track) != (row["city"], row["track"])
                or decoded.event_id != row.get("event_id") or decoded.variant_key != row.get("variant_key")):
            raise ValueError("route identity changed")
    if used != set(files):
        raise ValueError("incomplete route index")
    return root, entries, files, raw


def _check_current(root, files, raw):
    path = root / routes.ROUTE_SHARE_STATE_REL
    if (path.read_bytes() if path.exists() else None) != raw or routes._load_existing_overrides(root) != files:
        raise ValueError("route changed")


def _commit(root, rows, files, raw, updated):
    if not rows:
        _check_current(root, files, raw)
        return routes.reset_route_overrides(root)
    version = "route-" + uuid4().hex[:16] if updated else "disabled"
    layer, index = root / "route_overrides", root / routes.ROUTE_SHARE_STATE_REL
    # Validate and stage both files before detaching the previous generation.
    with TemporaryDirectory(dir=root, prefix=".routes-") as tmp:
        stage = Path(tmp)
        if updated:
            routes._commit_override_files(stage, updated, version)
        routes._save_state(stage, [dict(r, pack_version=version) for r in rows], version)
        _check_current(root, files, raw)
        index.parent.mkdir(parents=True, exist_ok=True)
        if files:
            layer.rename(stage / "previous")
        try:
            if updated:
                (stage / "route_overrides").rename(layer)
            (stage / routes.ROUTE_SHARE_STATE_REL).replace(index)
        except Exception:
            if updated and not (stage / "route_overrides").exists():
                layer.rename(stage / "route_overrides")
            if files:
                (stage / "previous").rename(layer)
            raise
    return dict(ok=True, override=routes.override_status(root, routes=True))


def import_route_share(code, bundle_root, data_root, *, target_bundle="auto"):
    from ma9_agent.resource_pack import import_route_share as install
    decoded = routes.decode_share_code(code)
    root, rows, files, _ = _snapshot(data_root)
    result = install(code, bundle_root, root, target_bundle=target_bundle)
    state = routes.route_override_status(root)
    current = state["imported_routes"]
    if not current or current[-1]["sha256"] != decoded.sha256:
        raise ValueError("route changed")
    current[-1].update(code=code, enabled=True)
    if not files:
        # A new layer was created. The engine could not see the disabled-only index.
        for old in reversed(rows):
            if old["kind"] != decoded.kind or _key(old) != _key(current[-1]) or old.get("variant_key") != decoded.variant_key:
                current.insert(0, old)
    routes._save_state(root, current, state["override"]["pack_version"])
    return result


def list_route_overrides(data_root):
    root, rows, files, raw = _snapshot(data_root)
    if raw and rows != json.loads(raw)["routes"]:
        _check_current(root, files, raw)
        routes._save_state(root, rows, json.loads(raw)["pack_version"])
    listing = []
    for row in rows:
        meta = row.get("meta", {})
        listing.append(dict(row, track_key=_key(row), share_code=row["code"],
                            display_name=meta.get("display_name") or meta.get("title") or row["track"],
                            car_tag=meta.get("car_tag", ""), lap_time_ms=meta.get("lap_time_ms", 0)))
    return listing


def _selected(rows, key):
    if type(key) is int and 0 <= key < len(rows):
        return rows[key]
    if isinstance(key, str):
        for row in reversed(rows):
            if _key(row) == key:
                return row
    raise ValueError("no such route")


def _edit(bundle, data, key, *, enabled=None, remove=False, delta=None, changes=None):
    from ma9_agent.resource_pack import refresh_route_overrides
    refresh_route_overrides(bundle, data)
    root, rows, files, raw = _snapshot(data)
    if changes is not None and not any(_key(r) == key for r in rows):
        decoded = _builtin(bundle, root, key)
        targets = routes._select_strategy_targets(routes.ResourceResolver(bundle, root), files, decoded, "auto")
        rows.append(dict(decoded.summary_dict(), code=routes.encode_share_code(decoded.payload),
                         enabled=False, targets=targets, fields=list(decoded.payload["strategy"])))
        new = True
    else:
        new = False
    current = _selected(rows, key)
    track_key = _key(current)
    selected = [r for r in rows if _key(r) == track_key]
    previously_active = [r for r in selected if r["enabled"]]
    if changes is not None:
        saved = _replace_actions(current, changes)
        if new:
            current.update(enabled=True, imported_at=current["edited_at"])
        rows.remove(current)
        rows.append(current)
        root.mkdir(parents=True, exist_ok=True)
    elif delta is not None:
        if type(delta) is not int or delta not in (-1, 1):
            raise ValueError("invalid progress shift")
        for row in selected:
            payload = routes.decode_share_code(row["code"]).payload
            for action in (payload.get("strategy") or payload["loot"])["actions"]:
                for field in ("progress_gte", "until_progress_gte", "not_after", "progress"):
                    if field in action:
                        action[field] = min(100, max(0, action[field] + delta))
            row["code"] = routes.encode_share_code(payload)
            row.update(routes.decode_share_code(row["code"]).summary_dict())
    elif remove:
        rows = [r for r in rows if _key(r) != track_key]
    else:
        for row in selected:
            row["enabled"] = enabled
    resolver = routes.ResourceResolver(bundle, root)
    updated = files.copy()
    for rel in {p for r in selected for p in r["targets"]}:
        if not any(r["enabled"] and rel in r["targets"] for r in rows):
            updated.pop(rel, None)
            continue
        if rel in files:
            doc = json.loads(files[rel])
            for row in previously_active:
                if rel in row["targets"]:
                    routes._restore_track(resolver, rel, doc, row)
        else:
            path = resolver.resolve_resource(rel)
            doc = routes._read_json_file(path) if path.is_file() else {}
        # Reapply the base route before any daily-loot variants on this track.
        for row in sorted(selected, key=lambda r: bool(r.get("variant_key"))):
            if remove or not row["enabled"] or rel not in row["targets"]:
                continue
            decoded = routes.decode_share_code(row["code"])
            merged = (routes._merge_loot_rules(doc, decoded) if rel == routes.LOOT_RULES_REL
                      else routes._merge_strategy_bundle(doc, decoded, rel))
            doc = json.loads(merged)
        updated[rel] = routes._serialize(doc, rel)
    result = _commit(root, rows, files, raw, updated)
    if changes is not None:
        return saved
    return dict(result, track_key=track_key, enabled=selected[-1]["enabled"] and not remove)


def toggle_route_override(data_root, key_or_index, enabled: bool, *, bundle_root=None):
    if type(enabled) is not bool:
        raise ValueError("enabled must be bool")
    if bundle_root is None:
        from ma9_agent.engine.semantic_catalog import _DEFAULT
        bundle_root = _DEFAULT.bundle_root
    return _edit(bundle_root, data_root, key_or_index, enabled=enabled)


def remove_route_override(bundle_root, data_root, track_key):
    return _edit(bundle_root, data_root, track_key, remove=True)


def _builtin(bundle, data, key):
    from ma9_agent.loot_replay import resolve_track
    city, sep, track = key.partition("/")
    if not sep or not city or not track:
        raise ValueError("expected city/track")
    doc = resolve_track(bundle, data, city, track)
    return routes.decode_share_code(routes.encode_share_code(routes.build_strategy_share_payload(doc)))


_LOOT_NAMES = dict(nitro="nitro_yellow", tap_cut="nitro_cut", hold="hold_drift",
                   swipe_left="swipe_left", swipe_right="swipe_right")
_LANES = {"swipe_left": -1, "swipe_right": 1}


def _duration(point):
    if "op" in point:
        return round(point.get("duration_ms", 100))
    if point["action"] == "nitro_pair":
        return point.get("pair_delay_ms", 750)
    return point.get("max_duration_ms", 1400 if point["action"] == "hold_drift" else 100)


def inspect_actions(bundle, data, selection):
    key = selection.get("track_key")
    if "code" in selection:
        decoded = routes.decode_share_code(selection["code"])
    elif isinstance(key, str):
        rows = _snapshot(data)[1]
        decoded = (routes.decode_share_code(_selected(rows, key)["code"])
                   if any(_key(r) == key for r in rows) else _builtin(bundle, data, key))
    else:
        raise ValueError("expected track_key or code")
    actual = routes.route_key(decoded.city, decoded.track)
    if key is not None and key != actual:
        raise ValueError("route identity changed")
    loot = decoded.kind == routes.KIND_DAILY_LOOT
    points = decoded.payload["loot" if loot else "strategy"]["actions"]
    steps = []
    for i, point in enumerate(points):
        name = _LOOT_NAMES[point["op"]] if loot else point["action"]
        progress = point["progress" if loot else "progress_gte"]
        step = dict(index=i, progress=float(progress), action=name, duration_ms=_duration(point),
                    lane=_LANES.get(name))
        if "target" in point:
            step["target"] = point["target"]
        steps.append(step)
    return dict(ok=True, track_key=actual, track=decoded.track, actions=steps, sha256=decoded.sha256,
                valid_actions=sorted(_LOOT_NAMES.values() if loot else routes.VALID_STRATEGY_V2_ACTIONS))


def _clean_step(step, original, loot):
    if not isinstance(step, dict):
        raise ValueError("invalid step")
    name, p = step.get("action"), step.get("progress")
    if not isinstance(name, str) or name not in routes.VALID_STRATEGY_V2_ACTIONS:
        raise ValueError("invalid action")
    if type(p) not in (float, int) or not 0 <= p <= 100:
        raise ValueError("invalid progress")
    i = step.get("index")
    old = original[i] if type(i) is int and 0 <= i < len(original) else {}
    same = (_LOOT_NAMES.get(old.get("op")) if loot else old.get("action")) == name
    default = _duration(old) if same else _duration({"action": name})
    ms = step.get("duration_ms", default)
    if type(ms) not in (float, int) or not math.isfinite(ms):
        raise ValueError("invalid duration")
    if loot:
        return _loot_step(name, round(p), old, same, ms)
    from ma9_agent.engine.route_share_schema import _validate_strategy_action
    point = old.copy() if same else {}
    # Moving a trigger moves its expiry and drift exit by the same amount.
    for field in ("not_after", "until_progress_gte"):
        if field in point:
            point[field] = min(100, round(p) + point[field] - point["progress_gte"])
    point.update(action=name, progress_gte=round(p))
    if name == "tap" and "target" in step:
        point["target"] = step["target"]
    if not same or ms != default:
        if name == "nitro_pair":
            point["pair_delay_ms"] = max(30, min(5000, round(ms)))
        else:
            point["max_duration_ms"] = max(100, min(8000, round(ms)))
    return _validate_strategy_action(point, 0)


def _loot_step(name, progress, old, same, ms):
    from ma9_agent.race_controller import TD_TOUCH_COORDS_720P as coords
    op = next((k for k, v in _LOOT_NAMES.items() if name == v), None)
    if not op:
        raise ValueError("unsupported loot action")
    point = dict(old, progress=progress) if same else dict(op=op, progress=progress)
    if not same:
        for field in ("ms", "anchor_ms"):
            if field in old:
                point[field] = old[field]
        if name in _LANES:
            point.update(xy=list(coords[name + "_from"]), end=list(coords[name + "_to"]))
        else:
            point["xy"] = list(coords["nitro" if op == "nitro" else "brake_drift"])
    if op != "nitro" and (not same or ms != _duration(old)):
        point["duration_ms"] = max(30, min(8000, round(ms)))
    return point


def _replace_actions(row, changes):
    decoded = routes.decode_share_code(row["code"])
    if changes.get("sha256", decoded.sha256) != decoded.sha256:
        raise ValueError("route changed")
    items = changes.get("actions")
    if not isinstance(items, list) or len(items) > routes.MAX_ACTIONS:
        raise ValueError("invalid action list")
    loot = decoded.kind == routes.KIND_DAILY_LOOT
    body = decoded.payload["loot" if loot else "strategy"]
    original = body["actions"]
    cleaned = []
    for step in items:
        try:
            cleaned.append(_clean_step(step, original, loot))
        except (ValueError, OverflowError):
            continue
    if not cleaned:
        raise ValueError("no valid actions")
    cleaned.sort(key=lambda pt: pt["progress" if loot else "progress_gte"])
    if loot:
        # Keep surviving timestamps on deletion. Reordered actions take chronological slots.
        times = sorted(((pt["ms"], pt.get("anchor_ms")) for pt in cleaned if "ms" in pt),
                       key=lambda slot: slot[0])
        slots = iter(times)
        previous = 0
        for pt in cleaned:
            if "ms" in pt:
                previous, anchor = next(slots)
                pt["ms"] = previous
                pt.pop("anchor_ms", None)
                if anchor is not None:
                    pt["anchor_ms"] = anchor
            else:
                pt.update(ms=previous, anchor_ms=previous)
        cleaned[0].setdefault("anchor_ms", cleaned[0]["ms"])
    elif cleaned != original:
        body["status"] = "scouted"
    body["actions"] = cleaned
    code = routes.encode_share_code(decoded.payload)
    row.update(routes.decode_share_code(code).summary_dict(), code=code, fields=list(body),
               edited_at=datetime.now(timezone.utc).isoformat())
    return dict(ok=True, code=code, step_count=len(cleaned), cleaned_dropped=len(items)-len(cleaned))


def save_actions(bundle, data, selection):
    key = selection.get("track_key")
    if not isinstance(key, str) or not key:
        raise ValueError("expected track_key")
    return _edit(bundle, data, key, changes=selection)


def manage(bundle, data, operation, selection, delta=0):
    row = json.loads(selection, object_pairs_hook=routes.no_duplicate_keys)
    if operation == "list_route_overrides":
        items = list_route_overrides(data)
        result = dict(ok=True, routes=items, count=len(items))
    elif operation == "import":
        result = import_route_share(row["code"], bundle, data)
    elif operation == "inspect_actions":
        result = inspect_actions(bundle, data, row)
    elif operation == "save_actions":
        result = save_actions(bundle, data, row)
    else:
        key = row.get("track_key", row.get("key_or_index", row.get("key", row.get("index"))))
        if operation in ("toggle", "toggle_route_override"):
            if "enabled" not in row and delta not in (0, 1):
                raise ValueError("expected enabled or 0/1")
            enabled = row.get("enabled", delta == 1)
            result = toggle_route_override(data, key, enabled, bundle_root=bundle)
        elif operation == "export_route_override":
            item = _selected(list_route_overrides(data), key)
            result = dict(ok=True, code=item["code"], share_code=item["code"], title=item["track"])
        elif operation == "nudge_route_override_progress":
            result = _edit(bundle, data, key, delta=delta)
        elif operation == "remove_route_override":
            result = remove_route_override(bundle, data, key)
        else:
            raise ValueError("unsupported operation")
    return json.dumps(result, ensure_ascii=False)
