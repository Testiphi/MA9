"""Rebase installed MA9R1 tracks onto the active rule bundle before strategy loading."""
from __future__ import annotations

import json
from pathlib import Path

from .engine import route_share as routes
from .engine.resource_pack import ResourceResolver as BaseResolver, normalize_rel_path, validate_resource_payload
from .race_strategy_schema import validate_strategy_bundle_v2


class ResourceResolver(BaseResolver):
    """Load an up-to-date view even if the active rule pack changed since the last import."""

    def resolve_resource(self, rel_path: str | Path) -> Path:
        norm = normalize_rel_path(rel_path)
        if norm in routes.STRATEGY_BUNDLE_RELS.values():
            refresh_route_overrides(self.bundle_root, self.data_root)
        return super().resolve_resource(norm)


def _overlay(base, local, keys):
    """Replace only named tracks and their aliases, retaining the base bundle metadata."""
    tracks = base.setdefault("tracks", {})
    selected = {(city, name): track for city, group in local["tracks"].items()
                for name, track in group.items() if routes.route_key(city, name) in keys}
    if not selected or len(selected) != len(keys):
        raise ValueError("incomplete local route keys")
    for (city, name), track in selected.items():
        tracks.setdefault(city, {})[name] = track
    aliases = base.setdefault("aliases", {})
    for alias, pair in list(aliases.items()):
        if tuple(pair) in selected:
            del aliases[alias]
    for alias, pair in local.get("aliases", {}).items():
        if tuple(pair) in selected and alias not in aliases:
            aliases[alias] = pair
    base["local_route_keys"] = sorted(keys)
    validate_strategy_bundle_v2(base)
    return base


def refresh_route_overrides(bundle_root, data_root):
    """Refresh legacy full snapshots atomically. Keep the import index and unrelated files intact."""
    root = Path(data_root).resolve()
    layer = root / "route_overrides"
    if not layer.is_dir() or layer.is_symlink():
        return
    state = routes.route_override_status(root)
    if not state["override"]["active"]:
        return  # The ordinary resolver handles invalid layers without rewriting them.
    files = routes._load_existing_overrides(root)
    resolver = BaseResolver(bundle_root, root)
    changes = {}
    for rel in routes.STRATEGY_BUNDLE_RELS.values():
        if rel not in files:
            continue
        local = json.loads(files[rel])
        keys = set(local.get("local_route_keys", ()))
        if not keys:
            keys = {routes.route_key(r["city"], r["track"]) for r in state["imported_routes"]
                    if r["kind"] == routes.KIND_STRATEGY_V2 and rel in r["targets"]}
        if not keys:
            raise ValueError("missing local route index")
        path = resolver._layer(rel, root / "overrides", resolver.builtin_path(rel))
        if path.is_file():
            raw = path.read_bytes()
            validate_resource_payload(rel, raw)
            base = json.loads(raw)
        else:
            base = dict(schema_version=2, format=routes.STRATEGY_V2_BUNDLE_FORMAT)
        merged = _overlay(base, local, keys)
        payload = routes._serialize(merged, rel)
        if payload != files[rel]:
            changes[rel] = payload
    if changes:
        if routes.route_override_status(root) != state or routes._load_existing_overrides(root) != files:
            raise ValueError("route state changed while merging")
        routes._commit_override_files(root, {**files, **changes}, state["override"]["pack_version"])


def import_route_share(code, bundle_root, data_root, *, target_bundle="auto"):
    routes.decode_share_code(code)
    refresh_route_overrides(bundle_root, data_root)
    return routes.import_route_share(code, bundle_root, data_root, target_bundle=target_bundle)
