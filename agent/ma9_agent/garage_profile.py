"""Per-account garage ownership, separate from the global vehicle catalog."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


def empty_profile() -> dict[str, Any]:
    return {"schema_version": 1, "updated_at": None, "coverage": {}, "vehicles": {}}


def load_profile(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return empty_profile()
    profile = json.loads(path.read_text(encoding="utf-8"))
    if profile.get("schema_version") != 1 or not isinstance(profile.get("vehicles"), dict):
        raise ValueError(f"unsupported garage profile: {path}")
    if not isinstance(profile.get("coverage"), dict):
        raise ValueError(f"invalid garage coverage: {path}")
    return profile


def save_profile(path: Path, profile: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def owned_vehicle_ids(profile: dict[str, Any]) -> set[str]:
    return {vehicle_id for vehicle_id, item in profile["vehicles"].items() if item.get("owned") is True}


def load_user_garage_scan(path: Path) -> dict[str, Any]:
    """Read a personal scan with its bound catalog; preserve unknown metadata.

    Existing profile readers and writers remain unchanged. This view is for
    downstream display/vehicle-ID selection, not execution certification.
    """
    import hashlib
    path = Path(path)
    if not path.is_file():
        raise ValueError("personal garage file does not exist")
    profile = load_profile(path)
    session_path = path.parent / "scan-session.json"
    catalog_path = path.parent / "effective-catalog.json"
    session = json.loads(session_path.read_text(encoding="utf-8"))
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    if (session.get("export_written") is not True or not profile.get("scan_id")
            or profile.get("scan_id") != session.get("scan_id")
            or profile.get("account_label") != session.get("account_label")
            or hashlib.sha256(catalog_path.read_bytes()).hexdigest() != session.get("catalog_sha256")):
        raise ValueError("personal garage/session/catalog binding mismatch")
    rows = catalog.get("vehicles")
    if catalog.get("schema_version") != 1 or not isinstance(rows, list):
        raise ValueError("invalid bound personal garage catalog")
    indexed = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or row["id"] in indexed:
            raise ValueError("invalid or duplicate bound catalog ID")
        indexed[row["id"]] = row
    records = []
    for vehicle_id in sorted(owned_vehicle_ids(profile)):
        vehicle = profile["vehicles"][vehicle_id]
        row = indexed.get(vehicle_id)
        if (row is None or row.get("title") != vehicle.get("name")
                or vehicle.get("scan_id", profile["scan_id"]) != profile["scan_id"]):
            raise ValueError("owned vehicle missing or conflicting in bound catalog")
        sources = vehicle.get("observations", [])
        if (not isinstance(sources, list) or not sources
                or any(not isinstance(ref, dict) or not isinstance(ref.get("source"), dict)
                       or ref["source"].get("scan_id") != profile["scan_id"] for ref in sources)):
            raise ValueError("personal garage vehicle source mismatch")
        jobs = [ref["source"].get("native_job_id") for ref in sources]
        if any(type(job) is not int or job <= 0 for job in jobs) or len(set(jobs)) < 2:
            raise ValueError("personal garage requires two independent source jobs")
        records.append({"vehicle_id": vehicle_id, "name": vehicle["name"],
                        "owned": True, "catalog_class": row.get("class"),
                        "league": row.get("league"),
                        "observations": deepcopy(sources)})
    return {"profile": profile, "catalog": catalog, "owned_records": records,
            "unknown_league_ids": [row["vehicle_id"] for row in records if row["league"] is None],
            "catalog_path": str(catalog_path), "execution_certified": False}


def merge_owned_survey(profile: dict[str, Any], survey: dict[str, Any],
                       records: Iterable[dict[str, Any]], catalog: dict[str, dict[str, Any]],
                       scanned_at: str | None = None) -> dict[str, Any]:
    """Import positive ownership evidence; never infer absence from a partial scan."""
    if survey.get("owned_filter") != "on":
        raise ValueError("ownership import requires a survey captured with 仅拥有开启")
    timestamp = scanned_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    vehicles = profile["vehicles"]
    for record in records:
        vehicle = record["values"].get("vehicle")
        if not vehicle or vehicle["id"] not in catalog:
            continue
        vehicle_id = vehicle["id"]
        existing = vehicles.setdefault(vehicle_id, {})
        if existing.get("ownership_source") != "manual":
            existing["owned"] = True
            existing["ownership_source"] = "only_owned_scan"
        existing["last_seen_at"] = timestamp
        existing["name"] = catalog[vehicle_id]["title"]
    for league, result in survey.get("leagues", {}).items():
        profile["coverage"][league] = {
            "status": result["status"], "pages": result["pages"],
            "cards": result["cards"], "recognized": result["recognized"],
            "complete": result["status"] in {"edge_reached", "league_boundary"}
            and result["cards"] == result["recognized"],
            "scanned_at": timestamp,
        }
    profile["updated_at"] = timestamp
    return profile


def set_owned(profile: dict[str, Any], vehicle: dict[str, Any], owned: bool | None) -> None:
    vehicle_id = vehicle["id"]
    if owned is None:
        profile["vehicles"].pop(vehicle_id, None)
    else:
        entry = profile["vehicles"].setdefault(vehicle_id, {})
        entry.update({"name": vehicle["title"], "owned": owned, "ownership_source": "manual"})
    profile["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")


def merge_user_garage(profile: dict[str, Any], root: Path, scan_id: str,
                      account_label: str, *, stopping=lambda: False) -> dict[str, Any]:
    """Accumulate exported positives, keeping each scan's evidence independent.

    This does not reprocess pictures, alter the source scan, or activate config.
    The account label remains a user declaration, not visual authentication.
    """
    from . import user_garage_processing as p

    folder, session = p.select_session(root, account_label, scan_id)
    label = session["account_label"]
    if profile.get("account_label") not in (None, label):
        raise ValueError("cumulative garage belongs to another account label")
    if profile.get("account_label") is None and profile.get("vehicles"):
        raise ValueError("existing nonempty garage has no account binding")
    if profile.get("scan_id"):
        raise ValueError("cumulative destination must be separate from a single scan")
    if session.get("export_written") is not True:
        raise ValueError("scan has no completed garage export")
    manifest = p.load(folder / "source-manifest.json")
    verified = p.source_manifest(root, session, stopping=stopping)
    if any(manifest.get(key) != verified.get(key) for key in
           ("scan_id", "account_label", "prepare_verified_owned_filter", "source_summary", "sources", "frames")):
        raise ValueError("exported manifest differs from original scan sources")
    garage = load_profile(folder / "garage.json")
    if garage.get("scan_id") != scan_id or garage.get("account_label") != label:
        raise ValueError("exported garage account/scan mismatch")
    ledger = p.load(folder / "observation-ledger.json")
    frames = {frame["ordinal"]: frame for frame in manifest["frames"]}
    def signature(value):
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    accepted = {}
    for obs in ledger:
        if obs.get("resolution") == "two_independent_frame_name_support":
            accepted.setdefault(obs["vehicle_id"], []).append({"source": obs["source"], "basis": obs["basis"]})
    for vid, vehicle in garage["vehicles"].items():
        p.check_cancel(stopping)
        refs = vehicle.get("observations", [])
        if (vehicle.get("owned") is not True or vehicle.get("scan_id") != scan_id
                or sorted(map(signature, refs)) != sorted(map(signature, accepted.get(vid, [])))):
            raise ValueError("garage positives differ from accepted scan ledger")
        jobs = set()
        for ref in refs:
            source = ref["source"]
            frame = frames.get(source.get("frame_ordinal"), {})
            if (source.get("scan_id") != scan_id or not frame
                    or any(source.get(key) != frame.get(key) for key in
                           ("native_job_id", "session_id", "image", "png_sha256"))):
                raise ValueError("garage observation has foreign frame provenance")
            jobs.add(source["native_job_id"])
        if len(jobs) < 2:
            raise ValueError("garage positive lacks two independent current-scan jobs")
    if set(accepted) != set(garage["vehicles"]):
        raise ValueError("accepted ledger and exported garage differ")
    files = ("scan-session.json", "source-manifest.json", "garage.json", "observation-ledger.json")
    receipt = {"account_label": label, "account_binding": "user_declared", "scan_id": scan_id,
               "files": [{"path": str(folder / name), "sha256": p.sha(folder / name)} for name in files],
               "source_summary": session["source_summary"],
               "source_summary_sha256": session["source_summary_sha256"],
               "source_chain_id": session["source_chain_id"], "manifest": manifest,
               "coverage": garage["coverage"], "vehicle_count": len(garage["vehicles"])}
    previous = profile.get("scan_sources", {}).get(scan_id)
    if previous is not None:
        if previous != receipt:
            raise ValueError("this scan was already accumulated from different source files")
        return profile
    result = deepcopy(profile)
    result.update(account_label=label, account_key=p.account_key(label), account_binding="user_declared",
                  recognition_complete=False, whole_inventory_complete=False,
                  executable=False, allocation_ready=False)
    result.setdefault("scan_sources", {})[scan_id] = receipt
    for vid, vehicle in garage["vehicles"].items():
        entry = result["vehicles"].setdefault(vid, {})
        if entry.get("ownership_source") != "manual":
            entry.update(owned=True, ownership_source="only_owned_scan")
        entry.update(name=vehicle["name"], last_seen_at=max(
            entry.get("last_seen_at") or "", vehicle["last_seen_at"]))
        entry.setdefault("observations_by_scan", {})[scan_id] = deepcopy(vehicle["observations"])
    result["coverage"].setdefault("scans", {})[scan_id] = deepcopy(garage["coverage"])
    result["coverage"]["complete"] = False
    result["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    profile.clear()
    profile.update(result)
    return profile
