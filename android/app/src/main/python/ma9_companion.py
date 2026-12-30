"""Android race observations and shared per-track route management."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from ma9_agent.engine import route_share as routes


class Hud:
    def __init__(self, bundle):
        from ma9_agent.td_hud_reader import MonotonicProgressTracker, TDProgressReader, resolve_progress_template_path
        self.tracker = MonotonicProgressTracker(TDProgressReader(resolve_progress_template_path(bundle)))

    def frame(self, raw, meta):
        from ma9_agent.frame_decode import rgba_bytes_to_bgr
        from ma9_agent.viewport import ViewportLayout, bind_capture
        w, h, stride, left, right, *overlay = map(int, meta)
        frame = rgba_bytes_to_bgr(bytes(raw), w, h, stride)
        layout = ViewportLayout.from_frame(frame, safe_inset_left=left, safe_inset_right=right)
        return bind_capture(frame, layout=layout, overlay=tuple(overlay) or None)

    def progress(self, raw, meta, uptime):
        value, _, fresh = self.tracker.update(self.frame(raw, meta), uptime / 1000)
        return value if fresh else -1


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


def _edit(bundle, data, key, *, enabled=None, remove=False, delta=None):
    from ma9_agent.resource_pack import refresh_route_overrides
    refresh_route_overrides(bundle, data)
    root, rows, files, raw = _snapshot(data)
    track_key = _key(_selected(rows, key))
    selected = [r for r in rows if _key(r) == track_key]
    previously_active = [r for r in selected if r["enabled"]]
    if delta is not None:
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


def manage(bundle, data, operation, selection, delta=0):
    row = json.loads(selection)
    if operation == "list_route_overrides":
        items = list_route_overrides(data)
        result = dict(ok=True, routes=items, count=len(items))
    elif operation == "import":
        result = import_route_share(row["code"], bundle, data)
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
