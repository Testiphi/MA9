"""Android-only read-only race observations and compatibility for older route packs."""
import inspect
import json
from pathlib import Path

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


def manage(bundle, data, operation, selection, delta):
    from ma9_agent import android_host_ext as ext
    row = json.loads(selection)
    fn = getattr(ext, operation + "_json", None) or getattr(ext, operation, None)
    if callable(fn):
        args = dict(row, bundle_root=bundle, data_root=data, delta=delta, delta_pct=delta)
        params = inspect.signature(fn).parameters
        if all(k in args or v.default is not inspect.Parameter.empty for k, v in params.items()):
            result = fn(**{k: args[k] for k in params if k in args})
            if isinstance(result, str):
                result = json.loads(result)
            return json.dumps(dict(ok=True, routes=result) if isinstance(result, list) else result)
    root = Path(data)
    state = routes.route_override_status(root)
    entries = state["imported_routes"]
    if operation == "list_route_overrides":
        return json.dumps(dict(ok=state["override"]["valid"], routes=entries))
    if row not in entries:
        raise ValueError("stale route")
    source = next((k for k, v in routes.STRATEGY_BUNDLE_RELS.items() if v == row["targets"][0]), "all")
    item = routes.export_route_share(bundle, data_root=data, strategy_source=source, **{k: row.get(k) for k in
                                     ("kind", "event_id", "city", "track", "variant_key")})
    if (Path(item["source_path"]) != root / "route_overrides" / row["targets"][0] or
            any(item.get(k) != row.get(k) for k in ("city", "track", "kind", "route_id", "variant_key", "action_count"))
            or row.get("event_id") is not None and item.get("event_id") != row["event_id"]
            or routes.route_override_status(root) != state):
        raise ValueError("route changed")
    if operation == "export_route_override":
        return json.dumps(dict(ok=True, code=item["code"], title=row["track"]))
    if operation == "nudge_route_override_progress" and delta in (-1, 1):
        payload = routes.decode_share_code(item["code"]).payload
        # Imported recordings can inherit a built-in event ID. Keep the original history key.
        if row.get("event_id") is None:
            payload.pop("event_id", None)
        for action in (payload.get("strategy") or payload["loot"])["actions"]:
            for key in ("progress_gte", "until_progress_gte", "not_after", "progress"):
                if key in action:
                    action[key] = min(100, max(0, action[key] + delta))
        code = routes.encode_share_code(payload)
        return ext.import_route_share_code_json(bundle, data, code)
    if operation != "remove_route_override":
        raise ValueError("unsupported operation")
    _restore(bundle, root, row, state)
    return json.dumps(dict(ok=True, message_zh="已恢复该图默认路线"))


def _restore(bundle, root, row, state):
    # Restore only this leaf. Never reset the layer or rebuild other maps from the bounded history.
    from collections import Counter
    from uuid import uuid4
    files = routes._load_existing_overrides(root)
    for rel in row["targets"]:
        doc = json.loads(files[rel])
        base = json.loads((Path(bundle) / rel).read_bytes())
        if rel == routes.LOOT_RULES_REL:
            key = str(row["event_id"])
            current, original = doc["routes"], base["routes"]
            if variant := row.get("variant_key"):
                current = current[key]["variants"]
                original = original[key].get("variants", {})
                key = variant
            elif key in original and "variants" in current[key]:
                original[key]["variants"] = current[key]["variants"]
        else:
            city, key = row["city"], row["track"]
            current, original = doc["tracks"][city], base["tracks"].get(city, {})
            for name in list(doc["aliases"]):
                if doc["aliases"][name] == [city, key]:
                    del doc["aliases"][name]
            doc["aliases"].update({k: v for k, v in base.get("aliases", {}).items() if v == [city, key]})
        if key in original:
            current[key] = original[key]
        else:
            del current[key]
        if rel != routes.LOOT_RULES_REL:
            counts = Counter(t["status"] for group in doc["tracks"].values() for t in group.values())
            doc.update(status_counts=counts, total_tracks=sum(counts.values()))
        files[rel] = json.dumps(doc, ensure_ascii=False).encode()
    version = "route-" + uuid4().hex[:12]
    remaining = [dict(r) for r in state["imported_routes"] if r != row]
    if remaining:
        remaining[-1]["pack_version"] = version
    path = root / routes.ROUTE_SHARE_STATE_REL
    tmp = path.with_suffix("." + version)
    try:
        tmp.write_text(json.dumps(dict(schema_version=1, pack_version=version, routes=remaining)), encoding="utf8")
        if routes.route_override_status(root) != state:
            raise ValueError("route changed")
        routes._commit_override_files(root, files, version)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
