"""Explicit, read-only cumulative-garage input for the existing single-slot test."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .garage_profile import owned_vehicle_ids
from .user_garage_processing import account_key, effective_catalog


def load_bound_inputs(root: Path, config: dict) -> tuple[dict, set[str], dict]:
    root = root.resolve()
    for relative in ("data/generated/vehicle_catalog.json", "data/generated/user_garage_catalog_overlay.json"):
        if not (root / relative).resolve().is_relative_to(root):
            raise ValueError("effective catalog path escapes the isolated root")
    binding = config["garage_source"]
    if not isinstance(binding, dict) or set(binding) != {
        "path", "sha256", "account_label", "account_key", "catalog_sha256"
    }:
        raise ValueError("invalid explicit cumulative garage binding")
    source = binding["path"]
    if not isinstance(source, str) or not Path(source).is_absolute():
        raise ValueError("cumulative garage path must be absolute")
    path = Path(source).resolve()
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != binding["sha256"]:
        raise ValueError("cumulative garage changed after request preparation")
    # Parse the exact bytes whose hash was checked, rather than rereading the file.
    profile = json.loads(raw)
    if (profile.get("schema_version") != 1 or not isinstance(profile.get("vehicles"), dict)
            or not isinstance(profile.get("coverage"), dict) or profile.get("scan_id")
            or not isinstance(profile.get("scan_sources"), dict) or not profile["scan_sources"]):
        raise ValueError("source must be a cumulative user garage")
    label = profile.get("account_label")
    if (not isinstance(label, str) or not label or label != binding["account_label"]
            or config.get("account_key") != label
            or profile.get("account_key") != binding["account_key"]
            or binding["account_key"] != account_key(label)):
        raise ValueError("cumulative garage and request account binding differ")
    catalog, _, catalog_sha, _, _, _, _ = effective_catalog(root)
    if catalog_sha != binding["catalog_sha256"]:
        raise ValueError("effective catalog changed after request preparation")
    owned = owned_vehicle_ids(profile)
    requested = config.get("confirmed_owned_ids")
    if (not isinstance(requested, list) or not all(isinstance(v, str) for v in requested)
            or len(requested) != len(set(requested)) or set(requested) != owned):
        raise ValueError("request ownership differs from pinned cumulative garage")
    indexed = {v["id"] for v in catalog["vehicles"]}
    if not owned <= indexed:
        raise ValueError("cumulative owned IDs are absent from the effective catalog")
    audit = {**binding, "path": str(path), "owned_count": len(owned),
             "scan_receipts": len(profile["scan_sources"]),
             "account_identity_basis": "user_declared_not_visual_authentication",
             "inventory_complete_certified": False}
    return catalog, owned, audit
