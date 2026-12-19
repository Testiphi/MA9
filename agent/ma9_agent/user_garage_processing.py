"""Current-scan saved-image processing; no device access or inventory activation.

The name projection is extracted from RAW561 process.py:reconcile. Dataset
visual labels, historical ownership and fixed-count verification are excluded.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import time
import uuid
import unicodedata
import os

from .garage_profile import empty_profile, save_profile, load_profile, owned_vehicle_ids


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verified_ocr_models(root):
    extra = Path(root) / 'resource/model/ocr/english_v4'
    model_pins = {'rec.onnx': 'af88197ae6ab9f391e59f3f26ad8a6851c1cbbebb91d37834fb7bc21f779a8d7',
                  'det.onnx': '8c3b7ee97913a7942b8565669dc9acbe8846fbbaf4b63e1d7fdb339005574a33',
                  'keys.txt': 'f27a6aa993c9cb67a588e7ea9aea90bb96b8e51dec6ce98bd7e76c104c1829fe'}
    if extra.is_dir():
        if any(not (extra/name).is_file() or sha(extra/name) != digest for name,digest in model_pins.items()):
            raise ValueError('named English OCR model provenance changed')
        return {'english_v4': model_pins}
    return {}


def effective_catalog(root):
    """Consume optional public local entries, never ownership or alias seeds."""
    from copy import deepcopy
    base_path = Path(root) / "data/generated/vehicle_catalog.json"
    base_sha = sha(base_path)
    catalog = load(base_path)
    overlay_path = Path(root) / "data/generated/user_garage_catalog_overlay.json"
    overlay = {"schema_version": 1, "added_vehicles": []}
    overlay_sha = None
    if overlay_path.is_file():
        overlay_sha = sha(overlay_path)
        overlay = load(overlay_path)
        if set(overlay) != {"schema_version", "added_vehicles"} or overlay["schema_version"] != 1 or not isinstance(overlay["added_vehicles"], list):
            raise ValueError("invalid public user-garage catalog overlay")
        catalog = deepcopy(catalog)
        by_id = {entry["id"]: entry for entry in catalog["vehicles"]}
        seen = set()
        for entry in overlay["added_vehicles"]:
            if (not isinstance(entry, dict) or set(entry) != {"id", "title", "class", "league", "local_extension", "external_game_id"}
                    or not isinstance(entry["title"], str) or not entry["title"].strip()
                    or entry["class"] not in ("D", "C", "B", "A", "S", "R")
                    or entry["league"] is not None or entry["external_game_id"] is not None or entry["local_extension"] is not True):
                raise ValueError("invalid local catalog entry")
            # Exact tools/import_vehicle_data.py key/vehicle_id formula; no
            # importer/Excel runtime dependency and no new ID namespace.
            key = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", unicodedata.normalize("NFKD", entry["title"].casefold()))
            expected = "car_" + hashlib.sha256(key.encode()).hexdigest()[:16]
            if entry["id"] != expected or expected in seen:
                raise ValueError("local entry stable ID is invalid or duplicate")
            seen.add(expected)
            if expected in by_id:
                if by_id[expected] != entry:
                    raise ValueError("local entry conflicts with base catalog")
            else:
                catalog["vehicles"].append(entry)
                by_id[expected] = entry
    effective_sha = (hashlib.sha256((json.dumps(catalog, ensure_ascii=False, indent=2) + "\n").replace("\n", os.linesep).encode()).hexdigest()
                     if overlay_sha is not None else base_sha)
    return catalog, overlay, effective_sha, base_path, base_sha, overlay_path, overlay_sha


def screen_source_sha(root, module, *, module_name="ma9_agent.global_garage_screen",
                      source_path="agent/ma9_agent/global_garage_screen.py"):
    """Same approved source version in Python and the verified PYZ package."""
    path = Path(module.__file__)
    if not getattr(sys, "frozen", False) and path.is_file():
        return sha(path)
    manifest = load(Path(root) / "global_garage_coverage_manifest.json")
    compiled = manifest.get("compiled_source_modules", {}).get(module_name)
    source = manifest.get("source_sha256", {}).get(source_path)
    if not isinstance(compiled, str) or not re.fullmatch(r"[0-9a-f]{64}", compiled) or source != compiled:
        raise ValueError("package has no consistent approved screen source version")
    return compiled


def write(path, value, *, verify=False):
    """Write independent run metadata atomically; a failed replace is not success."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    temp = path.with_name(path.name + (f".{uuid.uuid4().hex}" if verify else "") + ".tmp")
    with temp.open("x" if verify else "w", encoding="utf-8") as handle:
        handle.write(text)
    temp.replace(path)
    if verify:
        data = path.read_bytes()
        if data != text.replace("\n", os.linesep).encode("utf-8"):
            raise OSError("garage checkpoint readback mismatch")
        return hashlib.sha256(data).hexdigest()


def checked(path, parent):
    path, parent = Path(path).resolve(), Path(parent).resolve()
    if not path.is_relative_to(parent) or not path.is_file():
        raise ValueError("source path is outside this scan or missing")
    return path


def account_key(label):
    if not isinstance(label, str) or not label.strip():
        raise ValueError("account_label is required")
    return hashlib.sha256(label.strip().encode()).hexdigest()


def new_session(root, account_label):
    root = Path(root).resolve()
    key = account_key(account_label)
    scan_id = uuid.uuid4().hex
    folder = root / "output/user-garage" / scan_id
    folder.mkdir(parents=True, exist_ok=False)
    session = {"schema_version": 1, "scan_id": scan_id, "account_label": account_label.strip(),
               "account_binding": "user_declared", "created_at": datetime.now(timezone.utc).isoformat(),
               "scan_end": "running", "processing_status": "not_started", "export_written": False,
               "recognition_complete": False, "whole_inventory_complete": False}
    write(folder / "scan-session.json", session)
    write(root / "output/user-garage/latest" / (key + ".json"),
          {"scan_id": scan_id, "account_label": session["account_label"]})
    return folder, session


def record_capture(root, folder, session, summary_path):
    path = checked(summary_path, Path(root) / "debug/global_garage_raw_evidence")
    summary = load(path)
    if path.parent.name != summary.get("chain_id") or summary.get("raw_evidence_only") is not True:
        raise ValueError("not this RAW chain")
    if "deep_scan" in summary or session.get("scan_mode") == "deep":
        from .garage_detail_evidence import verify_scan
        verify_scan(session, summary)
    reason = summary.get("reason", "")
    end = ("automatic_tail" if reason == "user_garage_tail_proven" and summary.get("automatic_user_tail_stop") is True else
           "cancelled" if reason.startswith("cancelled;") else
           "quota_reached" if reason == "raw_sampling_quota_reached" else "failure")
    session.update(source_summary=str(path), source_summary_sha256=sha(path),
                   source_chain_id=summary["chain_id"], scan_end=end,
                   original_raw_status=summary.get("status"), original_raw_reason=reason)
    write(Path(folder) / "scan-session.json", session)
    return session


def select_session(root, account_label, scan_id=None):
    key = account_key(account_label)
    base = Path(root).resolve() / "output/user-garage"
    if not scan_id:
        latest = load(checked(base / "latest" / (key + ".json"), base / "latest"))
        if latest.get("account_label") != account_label.strip():
            raise ValueError("account registry mismatch")
        scan_id = latest["scan_id"]
    if not isinstance(scan_id, str) or not re.fullmatch(r"[0-9a-f]{32}", scan_id):
        raise ValueError("invalid scan_id")
    folder = base / scan_id
    session = load(checked(folder / "scan-session.json", folder))
    if session.get("scan_id") != scan_id or session.get("account_label") != account_label.strip():
        raise ValueError("scan/account binding mismatch")
    return folder, session


def check_cancel(stopping):
    if stopping():
        raise RuntimeError("processing_cancelled")


def import_session(source_root, target_root, account_label, scan_id, *, stopping=lambda: False):
    """Explicitly register a prior package's scan in a new output; never edit it."""
    if source_root is None or not str(source_root).strip():
        raise ValueError("explicit prior package root is required")
    source_root, target_root = Path(source_root).resolve(), Path(target_root).resolve()
    if source_root == target_root:
        raise ValueError("explicit prior package root is required")
    original_folder, original = select_session(source_root, account_label, scan_id)
    scan_id = original["scan_id"]
    if original.get("scan_end") == "running" or not original.get("source_summary"):
        raise ValueError("prior scan has not finalized its saved source")
    # Validate the actual prior scan before allocating a target registry entry.
    source_manifest(source_root, original, stopping=stopping)
    folder = target_root / "output/user-garage" / scan_id
    receipt = {"source_root": str(source_root), "session_path": str(original_folder / "scan-session.json"),
               "session_sha256": sha(original_folder / "scan-session.json"),
               "source_scan_id": scan_id, "account_label": original["account_label"]}
    if folder.exists():
        _, existing = select_session(target_root, account_label, scan_id)
        if existing.get("imported_source") != receipt:
            raise ValueError("existing output belongs to a different imported source")
        source_manifest(target_root, existing, stopping=stopping)
        return folder, existing
    folder.mkdir(parents=True, exist_ok=False)
    session = dict(original)
    session.update(processing_status="not_started", export_written=False, recognition_complete=False,
                   whole_inventory_complete=False, imported_source=receipt)
    for key in ("processing_metrics", "processing_error", "output_file", "vehicle_count", "coverage_audit", "detail_star_count",
                "unresolved_observation_count", "processing_mode", "end_confirmation"):
        session.pop(key, None)
    write(folder / "scan-session.json", session)
    write(target_root / "output/user-garage/latest" / (account_key(account_label) + ".json"),
          {"scan_id": scan_id, "account_label": original["account_label"]})
    return folder, session


def _capture_root(root, session, stopping):
    """Verify each import receipt back to the original RAW directory."""
    root = Path(root).resolve()
    seen, receipts = {root}, []
    current = session
    while (imported := current.get("imported_source")) is not None:
        check_cancel(stopping)
        if (not isinstance(imported, dict)
                or not all(isinstance(imported.get(k), str) and imported[k] for k in
                           ("source_root", "session_path", "session_sha256"))
                or not Path(imported["source_root"]).is_absolute()
                or imported.get("source_scan_id") != session["scan_id"]
                or imported.get("account_label") != session["account_label"]):
            raise ValueError("imported scan/account/source receipt changed")
        root = Path(imported["source_root"]).resolve()
        if root in seen:
            raise ValueError("imported scan/account/source receipt changed")
        seen.add(root)
        folder = root / "output/user-garage" / session["scan_id"]
        original_path = checked(imported["session_path"], folder)
        if original_path != (folder / "scan-session.json").resolve():
            raise ValueError("imported scan/account/source receipt changed")
        data = original_path.read_bytes()
        if hashlib.sha256(data).hexdigest() != imported["session_sha256"]:
            raise ValueError("imported scan/account/source receipt changed")
        original = json.loads(data)
        if (not isinstance(original, dict)
                or any(original.get(k) != session.get(k) for k in
                       ("account_label", "scan_id", "scan_mode", "source_summary", "source_summary_sha256", "source_chain_id"))):
            raise ValueError("imported scan/account/source receipt changed")
        receipts.append({"path": str(original_path), "sha256": imported["session_sha256"]})
        current = original
    return root, receipts


def verified_preparation(preparation, session_id):
    """The same two-frame D origin and owned-filter proof for live visits and replay."""
    terminal = preparation.get("planner_terminal", {})
    confirms = preparation.get("d_confirm_frames", [])
    frames = {f["frame_id"]: f for f in preparation.get("frames", [])}
    return bool(session_id and preparation.get("status") == "ready"
                and preparation.get("session_id") == session_id
                and terminal.get("phase") == "ready" and terminal.get("pending_action_id") is None
                and len(confirms) == 2 and len(set(confirms)) == 2
                and all(frames.get(n, {}).get("at_d_start") is True for n in confirms)
                and any(f.get("owned_filter") == "on" for f in frames.values()))


def source_manifest(root, session, *, stopping=lambda: False):
    """Read every saved artifact, including the final unpaired frame."""
    check_cancel(stopping)
    root, receipts = _capture_root(root, session, stopping)
    sp = checked(session["source_summary"], root / "debug/global_garage_raw_evidence")
    if sha(sp) != session["source_summary_sha256"]:
        raise ValueError("RAW summary changed after capture")
    summary = load(sp)
    if summary.get("chain_id") != session["source_chain_id"] or sp.parent.name != summary["chain_id"]:
        raise ValueError("different RAW chain")
    chain_root = sp.parent
    sources = [{"path": str(sp), "sha256": sha(sp)}, *receipts]
    prep = checked(summary.get("prepare_summary", ""), root / "debug/global_garage_prepare")
    preparation = load(prep)
    owned_verified = verified_preparation(preparation, summary.get("prepare_session_id"))
    if not owned_verified:
        raise ValueError("current scan has no verified only-owned preparation")
    sources.append({"path": str(prep), "sha256": sha(prep)})
    indexed, identities, jobs = [], set(), set()
    supplements = {}
    if "deep_scan" in summary or session.get("scan_mode") == "deep":
        from .garage_detail_evidence import verify_scan, segment_visit
        supplements = {"deep_scan": verify_scan(session, summary), "detail_visits": [], "detail_inputs": []}
    receipts = []
    for segment in summary.get("segments", []):
        check_cancel(stopping)
        part_path = checked(segment["summary"], chain_root)
        if sha(part_path) != segment["summary_sha256"]:
            raise ValueError("segment summary hash mismatch")
        part = load(part_path)
        if part.get("chain_id") != summary["chain_id"] or part.get("segment_number") != segment["segment_number"]:
            raise ValueError("segment chain mismatch")
        sources.append({"path": str(part_path), "sha256": sha(part_path)})
        receipts.extend(part.get("inputs", []))
        start = len(indexed)
        for frame in part.get("frame_artifacts", []):
            check_cancel(stopping)
            identity = (part["session_id"], frame["frame_id"])
            if (identity in identities or frame.get("native_job_id") in jobs
                    or frame.get("session_id") != part["session_id"]
                    or frame.get("chain_id") != summary["chain_id"]
                    or frame.get("segment_number") != part["segment_number"]
                    or type(frame.get("native_job_id")) is not int or frame["native_job_id"] <= 0 or not frame.get("request_id")
                    or frame.get("source") != "host_frozenpayload"):
                raise ValueError("frame provenance is duplicate or foreign")
            image = checked(part_path.parent / frame["png"], part_path.parent)
            provenance = frame.get("witness_provenance", {})
            pixel_sha = provenance.get("frame_sha256")
            if not isinstance(pixel_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", pixel_sha):
                raise ValueError("frame has no frozen pixel hash")
            identities.add(identity)
            jobs.add(frame["native_job_id"])
            indexed.append({"ordinal": len(indexed) + 1, "segment_number": part["segment_number"],
                            "session_id": identity[0], "frame_id": identity[1],
                            "native_job_id": frame["native_job_id"], "request_id": frame["request_id"],
                            "image": str(image), "png_sha256": sha(image), "pixel_sha256": pixel_sha,
                            "capture_started_at": frame.get("capture_started_at"), "captured_at": frame.get("captured_at")})
        if supplements:
            visit = segment_visit(part, part_path.parent, indexed[start:][-2:], jobs, sources, stopping)
            supplements["detail_inputs"].extend(part.get("detail_inputs", ()))
            if visit:
                supplements["detail_visits"].append(visit)
        elif any(part.get(k) for k in ("detail_frames", "detail_inputs", "detail_visit")):
            raise ValueError("unexpected detail evidence in list scan")
    if supplements:
        visits = supplements["detail_visits"]
        if (len(visits) != supplements["deep_scan"]["attempted"]
                or len({v["target"]["vehicle_id"] for v in visits}) != len(visits)
                or any(r.get("native_job_id") in jobs for r in receipts)
                or (summary.get("automatic_user_tail_stop") and any(v["result"] == "incomplete" for v in visits))):
            raise ValueError("inconsistent garage detail visits")
    if not indexed:
        raise ValueError("no saved scan frames")
    return {**supplements, "schema_version": 1, "scan_id": session["scan_id"], "account_label": session["account_label"],
            "prepare_verified_owned_filter": owned_verified, "source_summary": str(sp),
            "prepare_session_id": preparation["session_id"],
            "sources": sources, "frames": indexed, "inputs": receipts,
            "cleanup_complete": summary.get("source_cleanup_complete") is True,
            "automatic_user_tail_stop": summary.get("automatic_user_tail_stop") is True,
            "user_endpoint_observation": summary.get("user_endpoint_observation"),
            "original_raw_reason": summary.get("reason")}


def confirm_end(root, folder, session, confirmed_end, *, stopping=lambda: False):
    if confirmed_end is not True:
        raise ValueError("explicit visual-tail confirmation is required")
    if session.get("scan_end") not in ("cancelled", "quota_reached", "user_confirmed_end"):
        raise ValueError("failed/running scan cannot be confirmed")
    manifest = source_manifest(root, session, stopping=stopping)
    if (not manifest["cleanup_complete"] or any(r.get("result") != "succeeded"
            or type(r.get("native_job_id")) is not int or r["native_job_id"] <= 0 for r in manifest["inputs"])):
        raise ValueError("cleanup failed or input outcome unknown")
    session.update(scan_end="user_confirmed_end", end_confirmation={
        "basis": "user_declared_visual_tail", "scan_id": session["scan_id"],
        "source_summary_sha256": session["source_summary_sha256"],
        "account_label": session["account_label"], "automatic_tail_certified": False})
    write(Path(folder) / "scan-session.json", session)
    write(Path(folder) / "source-manifest.json", manifest)
    return manifest


def processing_manifest(root, session, *, stopping=lambda: False):
    manifest = source_manifest(root, session, stopping=stopping)
    if session.get("processing_mode") != "saved_prefix":
        return manifest
    if not manifest["cleanup_complete"]:
        raise ValueError("source cleanup failed")
    actions = [*manifest["inputs"], *manifest.get("detail_inputs", ())]
    uncertain = [r for r in actions if r.get("result") != "succeeded"
                 or type(r.get("native_job_id")) is not int or r["native_job_id"] <= 0]
    cutoff = None
    if uncertain:
        if any(type(r.get("submitted_at")) not in (int, float) for r in uncertain):
            raise ValueError("unknown input has no bounded submission time")
        cutoff = min(r["submitted_at"] for r in uncertain)
    prefix = []
    for frame in manifest["frames"]:
        if cutoff is not None:
            start, end = frame["capture_started_at"], frame["captured_at"]
            if type(start) not in (int, float) or type(end) not in (int, float) or end < start:
                raise ValueError("frame has no reliable capture interval")
            if end >= cutoff:
                break
        prefix.append(frame)
    if not prefix:
        raise ValueError("no reliable saved prefix before unknown input")
    manifest.update(frames=prefix, processing_scope="saved_prefix", source_frame_count=len(manifest["frames"]),
                    unknown_input_count=len(uncertain), prefix_before_submitted_at=cutoff,
                    collection_success=False, automatic_tail_certified=False)
    return manifest


def verify_automatic_tail(session, manifest):
    """Bind the final two converged swipes to immutable per-segment evidence."""
    endpoint = manifest.get("user_endpoint_observation") or {}
    actions = endpoint.get("successful_no_progress_actions", [])
    receipts = manifest["inputs"]
    frames = {f["native_job_id"]: f for f in manifest["frames"]}
    invalid = "automatic tail evidence is not bound to this scan"
    if (session.get("scan_end") != "automatic_tail" or not manifest["automatic_user_tail_stop"]
            or manifest.get("original_raw_reason") != "user_garage_tail_proven"
            or endpoint.get("confirmed") is not True or len(actions) != 2 or len(receipts) < 2
            or not manifest["cleanup_complete"] or len(frames) != len(manifest["frames"])
            or len({r.get("native_job_id") for r in receipts}) != len(receipts)
            or any(r.get("result") != "succeeded" or type(r.get("native_job_id")) is not int
                   or r["native_job_id"] <= 0 for r in receipts)):
        raise ValueError(invalid)
    if (actions[0]["after_frames"] != actions[1]["before_frames"]
            or actions[1]["after_frames"] != endpoint.get("source_frames")):
        raise ValueError(invalid)
    # A return verification or an interrupted click cannot stand in for a
    # terminal swipe, even when the artwork happened to be unchanged.
    for click in manifest.get("detail_inputs", ()):
        if (click.get("result") != "succeeded" or type(click.get("completed_at")) not in (int, float)
                or click["completed_at"] >= actions[0]["before_frames"][0]["capture_started_at"]):
            raise ValueError(invalid)
    for action, receipt in zip(actions, receipts[-2:]):
        if (action["motion"].get("passed") is not True or receipt.get("operation") != "post_swipe"
                or action["receipt"] != {key: receipt[key] for key in
                                         ("native_job_id", "result", "submitted_at", "completed_at")}
                or not receipt["submitted_at"] <= receipt["completed_at"]):
            raise ValueError(invalid)
        for side in ("before_frames", "after_frames"):
            pair = action[side]
            if len(pair) != 2 or len({f["native_job_id"] for f in pair}) != 2:
                raise ValueError(invalid)
            for ref in pair:
                frame = frames.get(ref["native_job_id"])
                if (not frame or any(ref[key] != frame[key] for key in
                        ("session_id", "request_id", "frame_id", "capture_started_at", "captured_at"))
                        or (side == "before_frames" and frame["captured_at"] > receipt["submitted_at"])
                        or (side == "after_frames" and frame["capture_started_at"] <= receipt["completed_at"])):
                    raise ValueError(invalid)
    return endpoint


def prepare_processing(root, folder, session, *, mode="confirmed_end", confirmed_end=False, stopping=lambda: False):
    if mode == "automatic_tail":
        manifest = source_manifest(root, session, stopping=stopping)
        endpoint = verify_automatic_tail(session, manifest)
        session["processing_mode"] = mode
        session["collection_success"] = True
        session["automatic_endpoint_evidence"] = endpoint
    elif mode == "confirmed_end":
        manifest = confirm_end(root, folder, session, confirmed_end, stopping=stopping)
        session["processing_mode"] = mode
    elif mode == "saved_prefix":
        if session.get("scan_end") == "running":
            raise ValueError("running source cannot be processed")
        session["processing_mode"] = mode
        manifest = processing_manifest(root, session, stopping=stopping)
        session["user_tail_declaration"] = {"declared": confirmed_end is True,
            "basis": "user_declaration_only", "does_not_change_original_scan_end": True}
        # Preserve cancelled/failure/unknown actions; only the saved data is authorized.
        session["collection_success"] = False
    else:
        raise ValueError("invalid processing mode")
    write(Path(folder) / "scan-session.json", session)
    write(Path(folder) / "source-manifest.json", manifest)
    return manifest


def project_card(card, catalog):
    """Existing RAW561 name-only projection, preserving family/sibling refusal."""
    from .global_garage_screen import _key, _exact_full_display_alias_context
    complete = not (card["geometry_uncertain"] or card["out_of_bounds"] or any(card["clipped"].values()))
    if not complete or card["conflicts"] or card["explicit_state"] == "placeholder":
        return None, None
    by_id = {c["id"]: c for c in catalog}
    if card["identity_status"] == "unique":
        candidate = card.get("candidate") or {}
        entry = by_id.get(candidate.get("id"))
        if entry is None or candidate.get("title") != entry["title"]:
            raise ValueError("parser candidate is outside this catalog")
        observed = _key(" ".join(card["name_text"]))
        title = _key(entry["title"])
        # A brand-only fuzzy reading (APOLLO -> Apollo N) supplies no model.
        # In this actual missing-model case, choosing the shortest catalogue
        # title can also poison an adjacent correctly named physical component.
        # Exact/full single-box names and established image/short-model bases
        # remain unchanged; no association is allowed to fill the missing name.
        if (card["identity_basis"] == "fuzzy_full_name" and len(card["name_text"]) == 1
                and observed and title.startswith(observed) and observed != title
                and not (card.get("name_completeness_evidence") or {}).get("complete")
                and sum(v.get("class") == entry.get("class")
                        and _key(v["title"]).startswith(observed) for v in catalog) > 1):
            return None, "brand_only_fuzzy_prefix_without_model"
        return entry["id"], "existing_parser:" + str(card["identity_basis"])
    key = _key(" ".join(card["name_text"]))
    alias_evidence = (card.get("name_completeness_evidence") or {}).get("exact_full_display_alias")
    comparison_catalog = catalog
    if alias_evidence is not None:
        context = _exact_full_display_alias_context(" ".join(card["name_text"]), catalog)
        if context is None or context['alias']['id'] != alias_evidence.get('id'):
            return None, None
        comparison_catalog = context['namespace']
    exact = [c for c in comparison_catalog if _key(c["title"]) == key]
    if card["identity_reasons"] == ["class_badge_unobserved"] and len(exact) == 1:
        family = [c for c in comparison_catalog if _key(c["title"]).startswith(key)]
        siblings = [c for c in comparison_catalog if c["id"] != exact[0]["id"] and len(_key(c["title"])) == len(key)
                    and sum(a != b for a, b in zip(key, _key(c["title"]))) == 1]
        if (len(family) == 1 or (alias_evidence is not None
                and {c['id'] for c in family} == {exact[0]['id']})) and not siblings:
            return exact[0]["id"], ("exact_complete_display_name_no_grade_needed" if alias_evidence is not None
                                     else "exact_complete_name_no_grade_needed")
    return None, None


def _single_model_n_target(card):
    from .global_garage_screen import _key
    candidate = card.get('candidate') or {}
    observed = _key(' '.join(card.get('name_text', [])))
    return (card.get('identity_status') == 'unique' and card.get('identity_basis') == 'fuzzy_full_name'
            and len(card.get('name_text', [])) == 1 and bool(observed)
            and _key(candidate.get('title', '')) == observed + _key('N')
            and not (card.get('name_completeness_evidence') or {}).get('complete'))


def processing_fields(card):
    """Same-frame name-box repair for complete unresolved prefix/sibling cards."""
    from .global_garage_screen import selective_roi_fields
    fields = selective_roi_fields(card)
    if (_single_model_n_target(card) and not card.get('out_of_bounds')
            and not card.get('geometry_uncertain') and not any(card.get('clipped', {}).values())
            and not card.get('conflicts')):
        fields.append('name')
    if (card.get("identity_status") != "unique" and not card.get("out_of_bounds")
            and not card.get("geometry_uncertain") and not any(card.get("clipped", {}).values())
            and not card.get("conflicts") and any(r in card.get("identity_reasons", []) for r in
                ("name_is_prefix_of_longer_title", "same_class_one_character_sibling"))):
        if "name" not in fields:
            fields.append("name")
    return fields


def _processing_display_alias_context(names, catalog):
    """Only the existing complete display spelling and original word gate."""
    from .global_garage_screen import _exact_full_display_alias_context, _trusted
    if not all(_trusted(word, .7) for word in names):
        return None
    ordered = sorted(names, key=lambda word: word['box'][1])
    context = _exact_full_display_alias_context(' '.join(str(word['text']) for word in ordered), catalog)
    return context if context is not None and len(names) == context['alias'].get('name_box_count', 2) else None


def _display_alias_conflicting_model(model, context, catalog):
    """Preserve another real model or its meaningful prefix, not same-ID synonyms."""
    from .global_garage_screen import _key
    observed = _key(str(model['text']))
    selected = context['canonical']['id']
    for entry in list(catalog) + context['namespace']:
        if entry['id'] == selected:
            continue
        words = str(entry['title']).split()
        for boundary in range(1, len(words)):
            suffix = _key(' '.join(words[boundary:]))
            if observed == suffix or (len(observed) >= 3 and suffix.startswith(observed)):
                return True
    return False


def adopt_processing_name(image, words, catalog, card, local_words, *, parser_flags):
    """Use existing completeness and reader contracts; never donate a name/grade."""
    from copy import deepcopy
    from .global_garage_screen import (_field_roi, _name_items, _complete_name_pixels,
                                       _inside, _trusted, _key, read_card)
    receipt = {"method_version": "05FF-same-frame-name-box-v1", "adopted": False, "reason": "ineligible_primary"}
    if "name" not in processing_fields(card):
        return card, receipt
    roi = _field_roi(card["card"], "name")
    if any(not (roi[0]<=w["box"][0] and roi[1]<=w["box"][1]
                and w["box"][0]+w["box"][2]<=roi[2] and w["box"][1]+w["box"][3]<=roi[3]) for w in local_words):
        receipt["reason"] = "roi_output_not_bound_to_field"
        return card, receipt
    single_n = _single_model_n_target(card)
    names = _name_items(local_words, card["card"], allow_single_model_n=single_n)
    if single_n and (len(names) != 2 or _key(sorted(names,key=lambda w:w['box'][1])[-1]['text']) != _key('N')):
        receipt['reason'] = 'single_model_N_not_observed'; return card, receipt
    alias_context = None
    alias_sources = None
    amg_photo_contract = None
    halloween_image_contract = None
    mkii_image_contract = None
    if parser_flags.get('enable_model_image_identity', False):
        alias_context = _processing_display_alias_context(names, catalog)
        if alias_context is not None:
            alias_sources = {'policy': 'complete_actual_local_name_ROI',
                             'local_raw_words': deepcopy(local_words)}
        elif len(names) == 1:
            primary = sorted(_name_items(words, card['card']), key=lambda word: word['box'][1])
            if (len(primary) == 2 and _trusted(primary[0], .7) and _inside(primary[0], roi)):
                combined = [primary[0], names[0]]
                alias_context = _processing_display_alias_context(combined, catalog)
                if alias_context is not None:
                    names = combined
                    alias_sources = {'policy': 'preserved_same_frame_primary_brand_and_local_full_model',
                                     'primary_brand': deepcopy(primary[0]),
                                     'local_raw_words': deepcopy(local_words)}
    if alias_context is not None:
        evidence = {'exact_full_display_alias': deepcopy(alias_context['alias']),
                    'contract': 'existing_exact_full_name_with_original_0.7_word_gate',
                    'original_name_ocr': deepcopy(names), 'same_frame_field_sources': alias_sources}
    else:
        evidence = _complete_name_pixels(image, names, card["card"], allow_model_two_lines=True,
                                        allow_single_model_n=single_n,
                                        allow_short_model=parser_flags.get('enable_short_model_identity', False))
        if (not evidence['complete'] and evidence.get('reason') == 'name_panel_or_ocr_box_clipped'
                and parser_flags.get('enable_model_image_identity', False)):
            from .global_garage_screen import _same_class_mkiv_glyph_identity, resolve_identity
            local_identity = resolve_identity(' '.join(str(w['text']) for w in sorted(names, key=lambda w:w['box'][1])),
                                              card['class_observation']['value'], catalog)
            roman_identity, roman_evidence = _same_class_mkiv_glyph_identity(
                image, names, card['card'], catalog, local_identity, card['class_observation'])
            if roman_identity is not None:
                evidence = roman_evidence['name_completeness']
    # 05IE: same original local words may be backed by a complete B RTR image.
    # This does not lower the generic OCR completeness gate or edit any word.
    if (alias_context is None and not evidence['complete']
            and parser_flags.get('enable_model_image_identity', False)
            and card['class_observation'].get('value') == 'B'):
        from .global_garage_screen import _rtr_complete_model_image_identity, resolve_identity
        original_identity = resolve_identity(' '.join(str(w['text']) for w in sorted(names, key=lambda w:w['box'][1])),
                                             'B', catalog)
        image_identity, image_evidence = _rtr_complete_model_image_identity(
            image, names, card['card'], catalog, original_identity, card['class_observation'])
        if image_identity is not None:
            evidence = image_evidence
            receipt.update(method_version='05IE-same-frame-RTR-complete-image-v1',
                           same_frame_field_sources={'policy':'original_complete_local_ROI_words_with_bound_full_version_image',
                                                     'local_raw_words':deepcopy(local_words)})
    if (alias_context is None and not evidence['complete']
            and parser_flags.get('enable_model_image_identity', False)
            and card['class_observation'].get('value') == 'C'
            and card['class_observation'].get('source') not in (None, 'none')
            and not card['class_observation'].get('source_conflict')):
        from .global_garage_screen import _amg_model_image_identity
        photo_identity, photo_evidence = _amg_model_image_identity(image, names, card['card'], 'C', catalog)
        if (photo_identity is not None and photo_identity.get('status') == 'unique'
                and photo_identity['candidate']['id'] == 'car_0cc8beed8f36ae89'
                and photo_evidence.get('identity_gate') == 'passed'):
            amg_photo_contract = deepcopy(photo_evidence)
            evidence = {**deepcopy(photo_evidence), 'complete': True,
                        'complete_basis': 'existing_AMG_name_geometry_text_and_photo_contract',
                        'original_generic_name_completeness': deepcopy(evidence)}
    if (alias_context is None and not evidence['complete']
            and parser_flags.get('enable_model_image_identity', False)
            and card['class_observation'].get('value') == 'A'
            and card['class_observation'].get('source') not in (None, 'none')
            and not card['class_observation'].get('source_conflict')):
        from .global_garage_screen import _halloween_complete_model_image_identity
        edition_identity, edition_evidence = _halloween_complete_model_image_identity(image,names,card['card'],'A',catalog)
        if edition_identity is not None:
            halloween_image_contract = deepcopy(edition_evidence)
            evidence = {**deepcopy(edition_evidence), 'original_generic_name_completeness':deepcopy(evidence)}
    # A new natural same-frame OCR result may resolve an ambiguous, non-catalog
    # Roman spelling only through the existing full-label image contract.
    # Exact IV (a real sibling) and the generic model-conflict gate stay intact.
    if (alias_context is None and parser_flags.get('enable_model_image_identity', False)
            and card.get('identity_status') == 'ambiguous'
            and card.get('identity_reasons') == ['same_class_one_character_sibling']
            and set(card.get('candidate_ids', [])) == {'car_114f5f6bcdbf2ae1', 'car_cb9081d6524bec97'}):
        from .global_garage_screen import _mkii_complete_label_image_identity, resolve_identity
        primary = sorted(_name_items(words, card['card']), key=lambda w: (w['box'][1], w['box'][0]))
        prior = resolve_identity(' '.join(str(w['text']) for w in primary), 'B', catalog)
        local_identity = resolve_identity(' '.join(str(w['text']) for w in names), 'B', catalog)
        if (len(primary) == 2 and _key(primary[-1]['text']) != 'gtmkiv'
                and prior.get('candidates', [])[:1] == ['car_114f5f6bcdbf2ae1']
                and prior.get('reasons') == ['same_class_one_character_sibling']):
            image_identity, image_evidence = _mkii_complete_label_image_identity(
                image, names, card['card'], catalog, local_identity, card['class_observation'])
            if image_identity is not None:
                mkii_image_contract = deepcopy(image_evidence)
                evidence = {**deepcopy(image_evidence), 'complete': True,
                            'original_generic_name_completeness': deepcopy(evidence)}
    receipt["name_completeness"] = evidence
    if alias_context is None and not evidence["complete"]:
        receipt["reason"] = "local_name_not_complete"
        return card, receipt
    old_order = sorted(_name_items(words, card["card"]), key=lambda w:(w["box"][1],w["box"][0]))
    new_order = sorted(names, key=lambda w:(w["box"][1],w["box"][0]))
    if old_order and new_order and _trusted(old_order[0]) and any(
            _key(e["title"]).startswith(_key(old_order[0]["text"])) for e in catalog
            ) and _key(old_order[0]["text"]) != _key(new_order[0]["text"]):
        receipt["reason"] = "existing_valid_brand_field_conflict"
        return card, receipt
    if alias_context is None and len(old_order)>=2 and len(new_order)>=2 and _trusted(old_order[-1]) and _key(old_order[-1]["text"])!=_key(new_order[-1]["text"]):
        if mkii_image_contract is None:
            receipt["reason"] = "existing_valid_model_field_conflict"
            return card, receipt
    if alias_context is not None and len(old_order) >= 2 and len(new_order) >= 2:
        old_model, new_model = old_order[-1], new_order[-1]
        if alias_context['alias'].get('name_box_count', 2) == 3:
            # Silver's observed year is part of the full model, never a donated prefix.
            if len(old_order) >= 3 and len(new_order) >= 3 and _trusted(old_order[1], .7):
                old_year = re.search(r'(?<![0-9])([0-9]{4})(?![0-9])', str(old_order[1]['text']))
                new_year = re.search(r'(?<![0-9])([0-9]{4})(?![0-9])', str(new_order[1]['text']))
                if old_year is not None and new_year is not None and old_year[1] != new_year[1]:
                    receipt['reason'] = 'existing_trusted_year_field_conflict'
                    return card, receipt
            old_model = {'text': ' '.join(str(w['text']) for w in old_order[1:]),
                         'confidence': min(float(w['confidence']) for w in old_order[1:])}
            new_model = {'text': ' '.join(str(w['text']) for w in new_order[1:])}
        if (_trusted(old_model, .7) and _key(old_model['text']) != _key(new_model['text'])
                and _display_alias_conflicting_model(old_model, alias_context, catalog)):
            receipt['reason'] = 'existing_valid_model_field_conflict'
            return card, receipt
    candidate_words = [w for w in words if not _inside(w, roi)] + names
    flags = dict(parser_flags)
    if single_n:
        flags['enable_single_model_n'] = True
    alternative = read_card(image, candidate_words, catalog, card["card"], row=card["row"], **flags)
    vid, basis = project_card(alternative, catalog)
    receipt.update(candidate_id=vid, candidate_basis=basis)
    if alias_context is not None and vid != alias_context['canonical']['id']:
        receipt['reason'] = 'local_display_alias_not_supported_original_identity_contract'
        return card, receipt
    if vid is None or alternative.get("conflicts"):
        receipt["reason"] = "local_candidate_not_supported_original_identity_contract"
        return card, receipt
    if single_n and (alternative['identity_basis'] != 'exact_full_name'
            or alternative['class_observation'].get('value') is None
            or alternative['class_observation'].get('source') in (None,'none')):
        receipt['reason'] = 'single_model_N_not_exact_with_independent_grade'; return card, receipt
    if card.get("candidate_ids") and vid not in card["candidate_ids"]:
        receipt["reason"] = "existing_name_candidate_conflict"
        return card, receipt
    if alternative["class_observation"] != card["class_observation"]:
        receipt["reason"] = "existing_grade_observation_changed"
        return card, receipt
    result = deepcopy(card)
    for key in ("candidate","candidate_ids","identity_status","identity_reasons","identity_basis",
                "name_text","name_boxes","name_completeness_evidence"):
        result[key] = deepcopy(alternative[key])
    if mkii_image_contract is not None:
        result['name_completeness_evidence'] = deepcopy(evidence)
        receipt.update(method_version='05KO-same-frame-MKII-existing-complete-label-v1',
            existing_MKII_contract_preserved=True,
            same_frame_field_sources={'policy': 'actual_same_frame_English_ROI_with_existing_full_label_and_roman_contract',
                'primary_raw_words': deepcopy(old_order), 'local_raw_words': deepcopy(local_words)})
    if single_n:
        result['name_completeness_evidence'] = deepcopy(evidence)
        receipt['method_version'] = '05FS-same-frame-single-model-N-v1'
    if alias_context is not None:
        receipt.update(method_version='05HL-same-frame-full-display-alias-v1',
                       same_frame_field_sources=alias_sources,
                       original_full_display_contract_preserved=True)
    if amg_photo_contract is not None:
        result['name_completeness_evidence'] = deepcopy(evidence)
        receipt.update(method_version='05JH-same-frame-existing-AMG-photo-contract-v1',
                       existing_AMG_contract_preserved=True,
                       same_frame_field_sources={'policy': 'actual_same_frame_name_ROI_with_existing_AMG_contract',
                                                  'local_raw_words': deepcopy(local_words)})
    if halloween_image_contract is not None:
        result['name_completeness_evidence'] = deepcopy(evidence)
        receipt.update(method_version='05JM-same-frame-Halloween-complete-image-v1',
                       same_frame_field_sources={'policy':'actual_same_frame_name_words_and_complete_edition_image',
                                                 'local_raw_words':deepcopy(local_words)})
    receipt.update(adopted=True, reason="same_frame_name_box_supported_original_contract")
    result.setdefault("processing_name_adoption_receipts", []).append(deepcopy(receipt))
    return result, receipt


def processing_model_row_atlas(image, words, catalog, card, *, parser_flags):
    """One bounded same-frame Nio model row under the existing atlas policy."""
    from .global_garage_screen import _name_items, _trusted, _key, _field_roi, _exact_full_display_alias_context
    if (not parser_flags.get('enable_model_image_identity', False)
            or 'name' not in processing_fields(card)
            or card.get('identity_status') != 'unknown'
            or card.get('identity_reasons') != ['no_confident_catalog_match']
            or card.get('explicit_state') == 'placeholder'):
        return None
    grade = card['class_observation']
    if (grade.get('value') != 'A' or grade.get('source') in (None, 'none')
            or grade.get('source_conflict')):
        return None
    names = sorted(_name_items(words, card['card']), key=lambda word: word['box'][1])
    if len(names) != 2 or not all(_trusted(word, .7) for word in names):
        return None
    brand, model = names
    if (_key(brand['text']) != 'nio' or not _key(model['text']).startswith('ep9')
            or len(_key(model['text'])) < 12
            or not re.fullmatch(r'[A-Za-z0-9 ]+', str(model['text']))):
        return None
    context = _exact_full_display_alias_context('NIO EP9 ANNIVERSARY EDITION', catalog)
    if context is None or context['canonical']['id'] != 'car_64411e6f1d500fba':
        return None
    x, y, width, height = model['box']
    roi = [x-2, y-2, x+width+2, y+height+2]
    l, t, r, b = _field_roi(card['card'], 'name')
    if not (0 <= l <= roi[0] < roi[2] <= r <= image.shape[1]
            and 0 <= t <= roi[1] < roi[3] <= b <= image.shape[0]):
        return None
    import cv2
    import numpy as np
    crop = cv2.resize(image[roi[1]:roi[3], roi[0]:roi[2]], None, fx=3, fy=3,
                      interpolation=cv2.INTER_CUBIC)
    atlas = np.full((crop.shape[0]+32, crop.shape[1]+32, 3), 255, np.uint8)
    atlas[16:-16, 16:-16] = crop
    return atlas, {'model_crop': roi, 'scale': 3, 'padding': 16,
                   'interpolation': 'INTER_CUBIC', 'original_model_word': dict(model)}


def processing_silver_name_atlas(image, words, catalog, card, *, parser_flags):
    """Bound the existing Silver three-line display crop without correcting OCR."""
    from .global_garage_screen import _name_items, _trusted, _key, _field_roi, _exact_full_display_alias_context
    if (not parser_flags.get('enable_model_image_identity', False)
            or 'name' not in processing_fields(card)
            or card.get('identity_status') != 'unknown'
            or card.get('identity_reasons') != ['no_confident_catalog_match']
            or card.get('explicit_state') == 'placeholder'):
        return None
    grade = card['class_observation']
    if (grade.get('value') != 'R' or grade.get('source') in (None, 'none')
            or grade.get('source_conflict')):
        return None
    names = sorted(_name_items(words, card['card']), key=lambda word: word['box'][1])
    if len(names) != 3 or not all(_trusted(word, .7) for word in names):
        return None
    brand, year, model = names
    brand_key = _key(brand['text'])
    observed_year = re.search(r'(?<![0-9])([0-9]{4})(?![0-9])', str(year['text']))
    if (len(brand_key) != len('mercedesbenz')
            or sum(a != b for a, b in zip(brand_key, 'mercedesbenz')) > 1
            or observed_year is None or observed_year[1] != '2011'
            or not _key(model['text']).endswith('lightning')):
        return None
    context = _exact_full_display_alias_context('MERCEDES-BENZ 2011 CONCEPT SILVER LIGHTNING', catalog)
    if context is None or context['canonical']['id'] != 'car_a6acdd201446a26e':
        return None
    roi = [min(word['box'][0] for word in names)-2,
           min(word['box'][1] for word in names)-2,
           max(word['box'][0]+word['box'][2] for word in names)+2,
           max(word['box'][1]+word['box'][3] for word in names)+2]
    l, t, r, b = _field_roi(card['card'], 'name')
    if not (0 <= l <= roi[0] < roi[2] <= r <= image.shape[1]
            and 0 <= t <= roi[1] < roi[3] <= b <= image.shape[0]):
        return None
    import cv2
    import numpy as np
    crop = cv2.resize(image[roi[1]:roi[3], roi[0]:roi[2]], None, fx=3, fy=3,
                      interpolation=cv2.INTER_CUBIC)
    atlas = np.full((crop.shape[0]+32, crop.shape[1]+32, 3), 255, np.uint8)
    atlas[16:-16, 16:-16] = crop
    return atlas, {'model_crop': roi, 'scale': 3, 'padding': 16,
                   'interpolation': 'INTER_CUBIC', 'crop_scope': 'complete_three_line_name',
                   'original_name_words': [dict(word) for word in names]}


def processing_amg_english_name_atlas(image, words, catalog, card, *, parser_flags):
    """One existing named English recognizer request on the original field."""
    from .global_garage_screen import _name_items, _trusted, _key, _field_roi
    if (not parser_flags.get('enable_model_image_identity', False)
            or 'name' not in processing_fields(card)
            or card.get('identity_status') != 'unknown'
            or card.get('identity_reasons') != ['no_confident_catalog_match']
            or card.get('explicit_state') == 'placeholder'):
        return None
    grade = card['class_observation']
    if (grade.get('value') != 'C' or grade.get('source') in (None, 'none')
            or grade.get('source_conflict')):
        return None
    names = sorted(_name_items(words, card['card']), key=lambda word: word['box'][1])
    if not names or not _trusted(names[0], .9):
        return None
    key = _key(names[0]['text'])
    if len(key) != len('mercedesbenz') or sum(a != b for a,b in zip(key, 'mercedesbenz')) > 1:
        return None
    if not any(row['id'] == 'car_0cc8beed8f36ae89' and row.get('class') == 'C' for row in catalog):
        return None
    roi = list(_field_roi(card['card'], 'name'))
    l,t,r,b = roi
    if not (0 <= l < r <= image.shape[1] and 0 <= t < b <= image.shape[0]):
        return None
    import cv2
    import numpy as np
    crop = cv2.resize(image[t:b,l:r], None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    atlas = np.full((crop.shape[0]+32, crop.shape[1]+32, 3), 255, np.uint8)
    atlas[16:-16,16:-16] = crop
    return atlas, {'model_crop': roi, 'scale': 3, 'padding': 16,
                   'interpolation': 'INTER_CUBIC', 'crop_scope': 'AMG_named_English_name_field',
                   'recognizer_model': 'english_v4'}


def processing_halloween_english_name_atlas(image, words, catalog, card, *, parser_flags):
    """Same named-model field path, limited to unresolved exact Chevrolet brand."""
    from .global_garage_screen import _name_items, _trusted, _key, _field_roi
    if (not parser_flags.get('enable_model_image_identity',False)
            or 'name' not in processing_fields(card)
            or card.get('identity_status')!='unknown'
            or card.get('identity_reasons')!=['no_confident_catalog_match']
            or card.get('explicit_state')=='placeholder'):
        return None
    grade=card['class_observation']
    if grade.get('value')!='A' or grade.get('source')in(None,'none')or grade.get('source_conflict'):
        return None
    names=sorted(_name_items(words,card['card']),key=lambda word:word['box'][1])
    if not names or not _trusted(names[0],.9) or _key(names[0]['text'])!='chevroletcorvette':
        return None
    if not any(row['id']=='car_555fe6f70f0fb8c4'and row.get('class')=='A'for row in catalog):
        return None
    roi=list(_field_roi(card['card'],'name'));l,t,r,b=roi
    if not(0<=l<r<=image.shape[1]and 0<=t<b<=image.shape[0]):
        return None
    import cv2
    import numpy as np
    crop=cv2.resize(image[t:b,l:r],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC)
    atlas=np.full((crop.shape[0]+32,crop.shape[1]+32,3),255,np.uint8);atlas[16:-16,16:-16]=crop
    return atlas,{'model_crop':roi,'scale':3,'padding':16,'interpolation':'INTER_CUBIC',
                  'crop_scope':'Halloween_named_English_name_field','recognizer_model':'english_v4'}



def processing_faraday_english_name_atlas(image, words, catalog, card, *, parser_flags):
    """Acquire actual name words; original adopt/project gates decide identity."""
    from .global_garage_screen import _name_items, _trusted, _key, _field_roi
    if (not parser_flags.get('enable_model_image_identity', False)
            or 'name' not in processing_fields(card)
            or card.get('identity_status') != 'unknown'
            or card.get('identity_reasons') != ['no_confident_catalog_match']
            or card.get('explicit_state') == 'placeholder'):
        return None
    grade = card['class_observation']
    if (grade.get('value') != 'S' or grade.get('source') in (None, 'none')
            or grade.get('source_conflict')):
        return None
    names = sorted(_name_items(words, card['card']), key=lambda w: (w['box'][1], w['box'][0]))
    if (len(names) != 2 or not _trusted(names[0], .9) or not _trusted(names[1], .9)
            or not _key(names[0]['text']).endswith('future')
            or _key(names[1]['text']) != 'ffzer01'):
        return None
    if not any(row['id'] == 'car_20b01075d7b8c75b' and row.get('class') == 'S' for row in catalog):
        return None
    roi = list(_field_roi(card['card'], 'name')); l,t,r,b = roi
    if not (0 <= l < r <= image.shape[1] and 0 <= t < b <= image.shape[0]):
        return None
    import cv2
    import numpy as np
    crop = cv2.resize(image[t:b,l:r], None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    atlas = np.full((crop.shape[0]+32, crop.shape[1]+32, 3), 255, np.uint8)
    atlas[16:-16,16:-16] = crop
    return atlas, {'model_crop':roi, 'scale':3, 'padding':16, 'interpolation':'INTER_CUBIC',
                   'crop_scope':'Faraday_named_English_name_field', 'recognizer_model':'english_v4'}



def processing_viper_english_name_atlas(image, words, catalog, card, *, parser_flags):
    """Acquire actual name words; original adopt/project gates decide identity."""
    from .global_garage_screen import _name_items, _trusted, _key, _field_roi
    if (not parser_flags.get('enable_model_image_identity', False)
            or 'name' not in processing_fields(card)
            or card.get('identity_status') != 'unknown'
            or card.get('identity_reasons') != ['no_confident_catalog_match']
            or card.get('explicit_state') == 'placeholder'):
        return None
    grade = card['class_observation']
    if (grade.get('value') != 'B' or grade.get('source') in (None, 'none')
            or grade.get('source_conflict')):
        return None
    names = sorted(_name_items(words, card['card']), key=lambda w: (w['box'][1], w['box'][0]))
    if (len(names) != 2 or not _trusted(names[0], .7) or not _trusted(names[1], .9)
            or len(_key(names[0]['text'])) != 5
            or _key(names[1]['text']) != 'viperacr'):
        return None
    if not any(row['id'] == 'car_8cafd9cbd7cf839d' and row.get('class') == 'B' for row in catalog):
        return None
    roi = list(_field_roi(card['card'], 'name')); l,t,r,b = roi
    if not (0 <= l < r <= image.shape[1] and 0 <= t < b <= image.shape[0]):
        return None
    import cv2
    import numpy as np
    crop = cv2.resize(image[t:b,l:r], None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    atlas = np.full((crop.shape[0]+32, crop.shape[1]+32, 3), 255, np.uint8)
    atlas[16:-16,16:-16] = crop
    return atlas, {'model_crop':roi, 'scale':3, 'padding':16, 'interpolation':'INTER_CUBIC',
                   'crop_scope':'Viper_named_English_name_field', 'recognizer_model':'english_v4'}


def processing_mkii_english_name_atlas(image, words, catalog, card, *, parser_flags):
    """One existing English field request for the guarded MKII/MKIV family."""
    from .global_garage_screen import _name_items, _trusted, _key, _field_roi, resolve_identity
    if (not parser_flags.get('enable_model_image_identity', False)
            or 'name' not in processing_fields(card)
            or card.get('identity_status') != 'ambiguous'
            or card.get('identity_reasons') != ['same_class_one_character_sibling']
            or set(card.get('candidate_ids', [])) != {'car_114f5f6bcdbf2ae1', 'car_cb9081d6524bec97'}
            or card.get('explicit_state') == 'placeholder'):
        return None
    grade = card['class_observation']
    if (grade.get('value') != 'B' or grade.get('source') in (None, 'none')
            or grade.get('source_conflict')):
        return None
    names = sorted(_name_items(words, card['card']), key=lambda w: (w['box'][1], w['box'][0]))
    if (len(names) != 2 or not _trusted(names[0], .9) or not _trusted(names[1], .7)
            or _key(names[-1]['text']) == 'gtmkiv'):
        return None
    identity = resolve_identity(' '.join(str(w['text']) for w in names), 'B', catalog)
    if (identity.get('candidates', [])[:1] != ['car_114f5f6bcdbf2ae1']
            or identity.get('reasons') != ['same_class_one_character_sibling']):
        return None
    roi = list(_field_roi(card['card'], 'name')); l, t, r, b = roi
    if not (0 <= l < r <= image.shape[1] and 0 <= t < b <= image.shape[0]):
        return None
    import cv2
    import numpy as np
    # An exact primary MK II reading can still lack a complete glyph box.
    # Enlarge the same field once. Keep the existing Roman-numeral checks.
    scale = 6 if identity.get("basis") == "exact_full_name" and _key(names[1]["text"]) == "gtmkii" else 3
    crop = cv2.resize(image[t:b,l:r], None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    atlas = np.full((crop.shape[0]+32, crop.shape[1]+32, 3), 255, np.uint8)
    atlas[16:-16,16:-16] = crop
    return atlas, {'model_crop':roi, 'scale':scale, 'padding':16, 'interpolation':'INTER_CUBIC',
                   'crop_scope':'MKII_named_English_name_field', 'recognizer_model':'english_v4'}


def map_processing_model_row_words(raw_words, mapping):
    """Same outward rounding as merge_name_ocr, retaining native text/score."""
    l, t, r, b = mapping['model_crop']
    scale = mapping.get("scale", 3)
    sy = mapping.get("scale_y", scale)
    pad = 0 if mapping.get("only_rec") else 16
    mapped = []
    for word in raw_words:
        x, y, width, height = word['box']
        if (width <= 0 or height <= 0 or not (pad <= x and pad <= y
                and x+width <= pad+scale*(r-l) and y+height <= pad+sy*(b-t))):
            continue
        x0, y0 = l+(x-pad)//scale, t+(y-pad)//sy
        x1, y1 = l+(x-pad+width+scale-1)//scale, t+(y-pad+height+sy-1)//sy
        mapped.append({**word, 'box': [x0, y0, x1-x0, y1-y0]})
    return mapped


def review_list_names(image, words, cards, catalog, flags, records, recognize, stopping, *,
                      selected=None, limit=12):
    """Finish the ordinary pass before spending any remaining field requests on a version."""
    from . import garage_label_review as review

    for ink in (False, True):
        for index, card in enumerate(cards):
            if len(records) >= limit:
                return
            if selected is not None and index not in selected:
                continue
            if ink:
                attempts = [r for r in records if r["card_index"] == index and r["field"] == "name"]
                prepared = review.prepare_rtr(image, words, card, attempts)
            else:
                prepared = review.prepare(image, words, card)
            if prepared is None:
                continue
            patch, mapping = prepared
            check_cancel(stopping)
            brand = ()
            if mapping.get("brand_box"):
                if len(records) + 2 > limit:
                    continue
                x, y, w, h = mapping["brand_box"]
                if w <= 0 or h <= 0 or x < 0 or y < 0 or x+w > image.shape[1] or y+h > image.shape[0]:
                    continue
                raw = recognize(image[y:y+h, x:x+w].copy(), (0, 0, w, h), model="english_v4", only_rec=True)
                check_cancel(stopping)
                brand = map_processing_model_row_words(raw, dict(
                    model_crop=[x, y, x+w, y+h], scale=1, only_rec=True))
                records.append(dict(card_index=index, field="name", words_source="saved_brand_english",
                                    roi=[x, y, w, h], atlas_raw_words=raw, raw_words=brand))
                if not review.exact_rtr_brand(brand, mapping["brand_box"]):
                    continue
            raw = recognize(patch, (0, 0, patch.shape[1], patch.shape[0]), model="english_v4",
                            only_rec=mapping["only_rec"])
            check_cancel(stopping)
            local = map_processing_model_row_words(raw, mapping)
            badge = next((r["raw_words"] for r in records if r["card_index"] == index
                          and r.get("words_source") == "measured_badge_only_rec"), ())
            cards[index], receipt = review.adopt(image, words, catalog, card, local, mapping,
                                                  badge_words=badge, parser_flags=flags, brand_words=brand)
            records.append(dict(card_index=index, field="name",
                                words_source="saved_rtr_blue_caption" if ink else "saved_long_label_english",
                                mapping=mapping, atlas_raw_words=raw, raw_words=local, adoption=receipt))


# Historical offline probes use the original private entry.
_review_saved_names = review_list_names


def compare_mp_observations(root, folder, vehicles):
    """Unbound screen sightings are diagnostic only, never ownership evidence."""
    path = Path(root) / "debug/mp_garage_observations.json"
    if not path.is_file():
        return
    from .mp_card_screen import _norm_car_key
    try:
        sample = load(path)
        if sample.get("scope") != "unbound_partial":
            return
        seen = set(sample["vehicles"])
        scanned = {_norm_car_key(item["name"]) for item in vehicles.values()}
        write(Path(folder) / "mp-crosscheck.json", dict(
            scope="unbound_partial", session_id=sample["session_id"],
            also_seen=sorted(seen & scanned), review_only=sorted(seen - scanned)))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return  # Diagnostic failure cannot invalidate the independent export.


def saved_card_area(boxes):
    """Keep all pixels of every projectable card, including non-ownership text."""
    complete = [slot for slot in boxes if not (slot["clipped_left"] or slot["clipped_right"]
                                              or slot["geometry_uncertain"])]
    if not complete:
        return (0, 0, 1280, 720)
    x0 = max(0, min(c["box"][0] for c in complete) - 12)
    y0 = max(0, min(c["box"][1] for c in complete) - 12)
    x1 = min(1280, max(c["box"][0] + c["box"][2] for c in complete) + 12)
    y1 = min(720, max(c["box"][1] + c["box"][3] for c in complete) + 12)
    return (x0, y0, x1 - x0, y1 - y0)


def read_saved_rows(image, boxes, recognize):
    """Read compact card rows. Return every word to its own 720p coordinates."""
    import cv2
    x, y, w, h = saved_card_area(boxes)
    # At native scale the badge next to a score can absorb its thousands
    # digit. A fixed scale also avoids changing the text scale with scroll X.
    scale = .66
    patch = cv2.resize(image[y:y+h, x:x+w], None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
    raw = recognize(patch, (0, 0, patch.shape[1], patch.shape[0]))
    mapped = []
    for word in raw:
        left, top, width, height = word["box"]
        if (min(left, top) < 0 or min(width, height) <= 0
                or left+width > patch.shape[1] or top+height > patch.shape[0]):
            continue
        dx, dy = round(left / scale), round(top / scale)
        mapped.append({**word, "box": [x+dx, y+dy, min(w-dx, round(width/scale)), min(h-dy, round(height/scale))]})
    return mapped, {"card_roi": [x, y, w, h], "scale": scale, "raw": raw}


def owned_parser_flags(prepare_session_id):
    return dict(declared_owned_filter={
        "state": "on", "source": "this_scan_verified_prepare", "prepare_session_id": prepare_session_id},
        enable_pixel_badge_c=True, enable_pixel_badge_bas=True, enable_badge_r_refutation=True,
        enable_short_model_identity=True, enable_image_brand_identity=True, enable_model_image_identity=True)


def initial_list_read(image, boxes, catalog, flags, recognize, stopping):
    """Same full-card scale and atlas layout for a live check and the later independent export."""
    from .global_garage_mfa_two_page import name_atlas, merge_name_ocr
    from .global_garage_screen import read_page
    full, row_evidence = read_saved_rows(image, boxes, recognize)
    check_cancel(stopping)
    # Packing fewer cells changes the OCR scale, even for an individual target.
    atlas, mapping = name_atlas(image, card_boxes=boxes)
    enhanced = recognize(atlas, (0, 0, atlas.shape[1], atlas.shape[0])) if atlas is not None else []
    check_cancel(stopping)
    words = merge_name_ocr(full, enhanced, mapping, preserve_short_model_image=image, card_boxes=boxes)
    page = read_page(image, words, catalog, card_boxes=boxes, **flags)
    return page, words, full, {"words": enhanced, "mapping": mapping, "card_rows": row_evidence}


def badge_text_roi(image, card):
    """The detector often skips a single letter. Bind it to the measured badge."""
    from .global_garage_screen import _measure_c_badge, _field_roi
    from .garage_label_review import provisional_c
    if ("badge" not in processing_fields(card) or card["class_observation"].get("source_conflict")
            or (card.get("identity_reasons") != ["class_badge_unobserved"] and not provisional_c(card))):
        return None
    square = _measure_c_badge(image, card["card"]).get("square")
    if not square:
        return None
    x, y, w, h = square
    left, top, right, bottom = _field_roi(card["card"], "badge")
    if w > 4 and h > 4 and left <= x+2 and top <= y+2 and x+w-2 <= right and y+h-2 <= bottom:
        return (x+2, y+2, w-4, h-4)


def process_saved(root, folder, session, manifest, recognize, stopping=lambda: False, progress=None, *,
                  star_previews=None):
    """Recognize saved PNGs only. Callback supplies OCR; this never captures."""
    import cv2
    from .garage_stars import observe_stars
    from .global_garage_screen import selective_roi_fields, adopt_selective_roi, _field_roi
    from . import global_garage_screen, global_garage_mfa_two_page, garage_stars, garage_label_review
    from . import garage_frame_cache, garage_sweep, user_garage_tail
    root, folder = Path(root).resolve(), Path(folder).resolve()
    if ((session.get("scan_end") not in ("user_confirmed_end", "automatic_tail") and session.get("processing_mode") != "saved_prefix")
            or manifest["scan_id"] != session["scan_id"]
            or manifest.get("account_label") != session["account_label"]
            or processing_manifest(root, session, stopping=stopping) != manifest):
        raise ValueError("processing must be bound to the confirmed scan")
    # Revalidate all source pins before consuming the saved pixels.
    for source in manifest["sources"]:
        check_cancel(stopping)
        if sha(source["path"]) != source["sha256"]:
            raise ValueError("source changed after confirmation")
    catalog, catalog_overlay, catalog_sha, catalog_path, base_catalog_sha, overlay_path, overlay_sha = effective_catalog(root)
    if "deep_scan" in manifest and manifest["deep_scan"]["catalog_sha256"] != catalog_sha:
        raise ValueError("garage detail catalog changed")
    entries = {v["id"]: v for v in catalog["vehicles"]}
    observations, unresolved, vehicles, coverage_issues = [], [], {}, []
    links, parents = [], []
    def find(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def merge_links(matches):
        for a, b, photo_score, name_score, margin in matches:
            parents[find(b)] = find(a)
            links.append({"left": observations[a]["observation_id"], "right": observations[b]["observation_id"],
                          "photo_ncc": photo_score, "name_strip_ncc": name_score,
                          "mutual_margin": margin, "relation": "offline_adjacent_patch_only"})

    started = time.monotonic()
    metrics = {"cache_hits": 0, "cache_misses": 0, "ocr_calls": 0, "ocr_seconds": 0.0}
    session["processing_metrics"] = metrics
    session.pop("processing_error", None)
    session.pop("coverage_audit", None)
    session.pop("detail_star_count", None)
    run_ocr = recognize

    def timed_ocr(*args, **kwargs):
        check_cancel(stopping)
        before = time.monotonic()
        metrics["ocr_calls"] += 1
        try:
            return run_ocr(*args, **kwargs)
        finally:
            metrics["ocr_seconds"] += time.monotonic() - before

    session.update(processing_status="processing", export_written=False, recognition_complete=False)
    write(folder / "scan-session.json", session)
    completed = 0
    total = len(manifest["frames"])
    def notify(phase, **extra):
        if progress is None:
            return
        try:
            progress({"phase": phase, "current": completed, "total": total, **extra})
        except Exception as error:
            # Presentation failure does not change the recognition outcome.
            print(f"车库阶段提示未能显示：{error}", flush=True)
    notify("recognition")

    def code_pins():
        def pin(module):
            return screen_source_sha(root, module, module_name=module.__name__,
                                     source_path="agent/" + module.__name__.replace(".", "/") + ".py")
        extra = {}
        if "deep_scan" in manifest:
            from . import garage_detail_evidence, garage_detail_screen, vehicle_detail_stars
            extra.update(detail_sha256=pin(garage_detail_evidence), detail_screen_sha256=pin(garage_detail_screen),
                         detail_stars_sha256=pin(vehicle_detail_stars))
        return dict(**extra, screen_sha256=pin(global_garage_screen), atlas_sha256=pin(global_garage_mfa_two_page),
                    star_reader_sha256=pin(garage_stars), label_review_sha256=pin(garage_label_review),
                    cache_io_sha256=pin(garage_frame_cache), sweep_sha256=pin(garage_sweep),
                    terminal_controls_sha256=pin(user_garage_tail),
                    processing_sha256=pin(sys.modules[__name__]))

    stream = None
    try:
        pins = code_pins()
        common = {"scan_id": session["scan_id"], "catalog_sha256": catalog_sha, **pins,
                  "method": "saved-complete-cards-atlas-v2",
                  "direct_text_roi": getattr(recognize, "supports_only_rec", False)}
        if overlay_sha is not None:
            common["catalog_overlay_sha256"] = overlay_sha
        if getattr(recognize, "named_model_pins", None):
            common["named_ocr_model_sha256"] = recognize.named_model_pins
        stream = garage_frame_cache.FrameCache(folder, Path(session["source_summary"]).parent,
                                               common, write=write, stopping=stopping)
        sweep = garage_sweep.SweepAudit()
        for frame, stem, image, binding, page in stream.read_ordered(manifest["frames"]):
            flags = owned_parser_flags(manifest["prepare_session_id"])
            metrics["cache_hits" if page is not None else "cache_misses"] += 1
            if page is None:
                # Retain full-frame page/coverage checks and every clipped
                # observation. Only saved-image OCR omits unusable edges.
                boxes = global_garage_screen.detect_card_boxes(image)
                page, words, full, atlas_record = initial_list_read(
                    image, boxes, catalog["vehicles"], flags, timed_ocr, stopping)
                roi_records = []
                # An already reliable name-only projection needs no extra grade.
                eligible = [(i,c) for i,c in enumerate(page["cards"])
                            if processing_fields(c) and project_card(c, catalog["vehicles"])[0] is None]
                for index, _ in eligible[:6]:
                    for field in ("badge", "name"):
                        card = page["cards"][index]
                        if field not in processing_fields(card):
                            continue
                        if stopping():
                            raise RuntimeError("processing_cancelled")
                        l,t,r,b = _field_roi(card["card"], field)
                        if field == "badge" and binding["direct_text_roi"]:
                            badge_roi = badge_text_roi(image, card)
                            if badge_roi:
                                local = timed_ocr(image, badge_roi, only_rec=True)
                                check_cancel(stopping)
                                if len(local) == 1 and global_garage_screen._trusted(local[0], .9):
                                    alternative, receipt = adopt_selective_roi(
                                        image, words, catalog["vehicles"], card, field, local, parser_flags=flags)
                                else:
                                    alternative, receipt = card, {"adopted": False, "reason": "no_bound_independent_grade"}
                                page["cards"][index] = alternative
                                roi_records.append({"card_index": index, "field": field, "roi": list(badge_roi),
                                                    "raw_words": local, "words_source": "measured_badge_only_rec",
                                                    "adoption": receipt})
                                continue
                        if field == 'name' and _single_model_n_target(card):
                            from .global_garage_screen import _inside
                            primary_local = [w for w in words if _inside(w, (l,t,r,b))]
                            alternative, receipt = adopt_processing_name(image, words, catalog['vehicles'], card,
                                primary_local, parser_flags=flags)
                            if receipt['adopted']:
                                page['cards'][index] = alternative
                                roi_records.append({'card_index':index,'field':field,'roi':[l,t,r-l,b-t],
                                    'raw_words':primary_local,'words_source':'bound_primary_merged_name_field',
                                    'adoption':receipt})
                                continue
                        local = timed_ocr(image, (l,t,r-l,b-t))
                        if stopping():
                            raise RuntimeError("processing_cancelled")
                        if field == "name":
                            alternative, receipt = adopt_processing_name(image, words, catalog["vehicles"], card,
                                local, parser_flags=flags)
                        else:
                            alternative, receipt = adopt_selective_roi(image, words, catalog["vehicles"], card,
                                field, local, parser_flags=flags)
                        page["cards"][index] = alternative
                        roi_records.append({"card_index": index, "field": field, "roi": [l,t,r-l,b-t],
                                            "raw_words": local, "adoption": receipt})
                # Keep the original 14-request/page envelope: two page requests,
                # at most twelve field requests, including this one fallback.
                if len(roi_records) < 12:
                    for index, card in enumerate(page['cards']):
                        prepared = processing_model_row_atlas(image, words, catalog['vehicles'], card,
                                                             parser_flags=flags)
                        if prepared is None:
                            prepared = processing_silver_name_atlas(image, words, catalog['vehicles'], card,
                                                                   parser_flags=flags)
                        if prepared is None and 'english_v4' in getattr(recognize, 'named_model_pins', {}):
                            prepared = processing_amg_english_name_atlas(image, words, catalog['vehicles'], card,
                                                                        parser_flags=flags)
                        if prepared is None and 'english_v4' in getattr(recognize, 'named_model_pins', {}):
                            prepared = processing_halloween_english_name_atlas(image,words,catalog['vehicles'],card,
                                                                              parser_flags=flags)
                        if prepared is None and 'english_v4' in getattr(recognize, 'named_model_pins', {}):
                            prepared = processing_faraday_english_name_atlas(image, words, catalog['vehicles'], card,
                                                                           parser_flags=flags)
                        if prepared is None and 'english_v4' in getattr(recognize, 'named_model_pins', {}):
                            prepared = processing_viper_english_name_atlas(image, words, catalog['vehicles'], card,
                                                                           parser_flags=flags)
                        if prepared is None and 'english_v4' in getattr(recognize, 'named_model_pins', {}):
                            prepared = processing_mkii_english_name_atlas(image, words, catalog['vehicles'], card,
                                                                          parser_flags=flags)
                        if prepared is None:
                            continue
                        if stopping():
                            raise RuntimeError('processing_cancelled')
                        model_atlas, mapping = prepared
                        model = mapping.get('recognizer_model')
                        atlas_raw = (timed_ocr(model_atlas, (0, 0, model_atlas.shape[1], model_atlas.shape[0]), model=model)
                                     if model else timed_ocr(model_atlas, (0, 0, model_atlas.shape[1], model_atlas.shape[0])))
                        if stopping():
                            raise RuntimeError('processing_cancelled')
                        local = map_processing_model_row_words(atlas_raw, mapping)
                        alternative, receipt = adopt_processing_name(image, words, catalog['vehicles'], card,
                            local, parser_flags=flags)
                        page['cards'][index] = alternative
                        roi_records.append({'card_index': index, 'field': 'name',
                            'words_source': ('05KO-same-frame-MKII-English-name-field-v1'
                                if mapping.get('crop_scope')=='MKII_named_English_name_field'
                                else '05JW-same-frame-Viper-English-name-field-v1'
                                if mapping.get('crop_scope')=='Viper_named_English_name_field'
                                else '05JS-same-frame-Faraday-English-name-field-v1'
                                if mapping.get('crop_scope')=='Faraday_named_English_name_field'
                                else '05JM-same-frame-Halloween-English-name-field-v1'
                                if mapping.get('crop_scope')=='Halloween_named_English_name_field'
                                else '05JH-same-frame-AMG-English-name-field-v1'
                                if model else '05JB-same-frame-three-line-name-atlas-v1'
                                if mapping.get('crop_scope') == 'complete_three_line_name'
                                else '05IU-same-frame-model-row-atlas-v1'),
                            'mapping': mapping, 'atlas_raw_words': atlas_raw, 'raw_words': local,
                            'adoption': receipt})
                        break
                if binding["direct_text_roi"] and "english_v4" in binding.get("named_ocr_model_sha256", {}):
                    review_list_names(image, words, page["cards"], catalog["vehicles"], flags,
                                      roi_records, timed_ocr, stopping)
                stream.save(stem, binding, full=full,
                            atlas=atlas_record,
                            merged=words, page=page, roi=roi_records)
            if page.get("page") != "garage_list" or not page.get("supported"):
                raise ValueError("saved frame is not a supported garage page")
            if not page["cards"] or (page.get("coverage") or {}).get("unresolved_count", 0):
                coverage_issues.append({"frame_ordinal": frame["ordinal"],
                    "image": frame["image"], "coverage": page.get("coverage"),
                    "reason": "no_card_observations" if not page["cards"] else "unresolved_geometry_regions"})
            current_patches = {}
            first_observation = len(observations)
            for index, card in enumerate(page["cards"]):
                vid, basis = project_card(card, catalog["vehicles"])
                reference = {"scan_id": session["scan_id"], "frame_ordinal": frame["ordinal"],
                             "image": frame["image"], "png_sha256": frame["png_sha256"], "card_index": index,
                             "native_job_id": frame["native_job_id"], "session_id": frame["session_id"],
                             "card": card["card"], "page_cache": "cache/" + stem + ".page.json"}
                observation = {"observation_id": stem + ":c" + str(index), "source": reference,
                               "vehicle_id": vid, "basis": basis, "raw": card}
                if vid:
                    pair, cover = observe_stars(image, card)
                    if pair:
                        observation["star_band"] = list(pair)
                        if star_previews is not None:
                            star_previews.record(image, observation)
                    elif cover:
                        observation["star_occlusion"] = cover
                oi = len(observations)
                parents.append(oi)
                observations.append(observation)
                # Extracted conservative adjacent photo+name-patch relation from
                # RAW561 reconcile, never a model label or accepted live bridge.
                x, y, w, h = card["card"]
                if not card["clipped"]["right"] and w >= 126 and x+w <= 1280 and y+h <= 720:
                    photo = image[y+38:y+82, x+w-115:x+w-35]
                    name = image[y+110:y+149, x+w-122:x+w-10]
                    if photo.shape == (44,80,3) and name.shape == (39,112,3) and float(photo.std()) >= 8:
                        current_patches[oi] = (card["row"], x+w, photo.copy(), name.copy())
            sweep.add(frame["ordinal"], image, observations[first_observation:])
            merge_links(stream.compare(current_patches))
            completed += 1
            if frame["ordinal"] % 10 == 0 or frame["ordinal"] == len(manifest["frames"]):
                print(f"保存图识别进度 {frame['ordinal']}/{len(manifest['frames'])}，累计 {len(observations)} 卡观察。", flush=True)
                notify("recognition")
        if stopping():
            raise RuntimeError("processing_cancelled")
        merge_links(stream.finish_comparisons())
        notify("merging")
        check_cancel(stopping)
        if pins != code_pins():
            raise ValueError("recognition code changed during processing")
        if sha(catalog_path) != base_catalog_sha or (sha(overlay_path) if overlay_path.is_file() else None) != overlay_sha:
            raise ValueError("catalog changed during processing")
        for source in manifest["sources"]:
            check_cancel(stopping)
            if sha(source["path"]) != source["sha256"]:
                raise ValueError("scan source changed during processing")
        for frame in manifest["frames"]:
            if stopping():
                raise RuntimeError("processing_cancelled")
            if sha(frame["image"]) != frame["png_sha256"]:
                raise ValueError("saved PNG changed during processing")
        entities = defaultdict(list)
        for i in range(len(observations)):
            entities[find(i)].append(i)
        blocked = set()
        for members in entities.values():
            ids = {observations[i]["vehicle_id"] for i in members if observations[i]["vehicle_id"]}
            if len(ids) > 1:
                blocked.update(ids)
        supports = defaultdict(list)
        for i, obs in enumerate(observations):
            if obs["vehicle_id"] and obs["raw"]["owned"] == "owned":
                supports[obs["vehicle_id"]].append(i)
        accepted = {vid for vid, members in supports.items() if vid not in blocked
                    and len({observations[i]["source"]["native_job_id"] for i in members}) >= 2}
        # Association and name identity remain separate: unresolved fragments
        # are retained even beside a named physical component.
        for obs in observations:
            vid = obs["vehicle_id"]
            if vid not in accepted or obs["raw"]["owned"] != "owned":
                obs["resolution"] = "physical_identity_conflict" if vid in blocked else "unresolved_or_single_observation"
                unresolved.append(obs)
                continue
            vehicle = vehicles.setdefault(vid, {"name": entries[vid]["title"], "owned": True,
                "ownership_source": "only_owned_scan", "scan_id": session["scan_id"],
                "last_seen_at": session["created_at"], "observations": []})
            vehicle["observations"].append({"source": obs["source"], "basis": obs["basis"]})
            obs["resolution"] = "two_independent_frame_name_support"
        if "deep_scan" in manifest:
            from .garage_detail_evidence import apply_visits
            accepted_details = apply_visits(root, session, manifest, observations, vehicles,
                                            catalog["vehicles"], timed_ocr, stopping, star_previews)
            if pins != code_pins():
                raise ValueError("recognition code changed during processing")
        profile = empty_profile()
        recognition_complete = (bool(observations) and not unresolved and not coverage_issues
                                and session.get("processing_mode") != "saved_prefix")
        profile.update(updated_at=session["created_at"], account_label=session["account_label"],
            scan_id=session["scan_id"], vehicles=vehicles, recognition_complete=recognition_complete,
            whole_inventory_complete=False, executable=False, allocation_ready=False,
            coverage={"scan_end": session["scan_end"], "complete": False,
                      "basis": "saved_prefix" if session.get("processing_mode") == "saved_prefix" else "terminal_controls_and_successful_convergence" if session.get("processing_mode") == "automatic_tail" else "user_declared_visual_tail",
                      "automatic_tail_certified": session.get("processing_mode") == "automatic_tail",
                      "frame_count": len(manifest["frames"]), "unresolved_observation_count": len(unresolved),
                      "geometry_issue_count": len(coverage_issues)})
        check_cancel(stopping)
        notify("exporting")
        check_cancel(stopping)
        write(folder / "observation-ledger.json", observations)
        profile["observation_ledger_sha256"] = sha(folder / "observation-ledger.json")
        if "deep_scan" in manifest:
            from .garage_detail_evidence import verified_detail_count
            profile["coverage"]["scan_mode"] = "deep"
            session["detail_star_count"] = verified_detail_count(profile, accepted_details, observations, stopping)
            profile["coverage"]["detail_star_count"] = session["detail_star_count"]
        check_cancel(stopping)
        write(folder / "physical-links.json", links)
        write(folder / "physical-entity-ledger.json", [{"observations": [observations[i]["observation_id"] for i in members],
            "vehicle_ids": sorted({observations[i]["vehicle_id"] for i in members if observations[i]["vehicle_id"]}),
            "live_bridge_certified": False} for members in entities.values()])
        check_cancel(stopping)
        write(folder / "unresolved.json", unresolved)
        write(folder / "coverage-issues.json", coverage_issues)
        # Diagnostic only. No evidence flows from nearby slots back into a vehicle.
        audit = sweep.report(session["scan_id"], vehicles, mode=profile["coverage"]["basis"])
        audit["observation_ledger_sha256"] = profile["observation_ledger_sha256"]
        audit_path = folder / "coverage-audit.json"
        check_cancel(stopping)
        write(audit_path, audit)
        audit_sha = sha(audit_path)
        write(folder / "effective-catalog.json", catalog)
        write(folder / "catalog-overlay.json", catalog_overlay if overlay_sha is not None else {"schema_version": 1, "vehicles": []})
        check_cancel(stopping)
        save_profile(folder / "garage.json", profile)
        actual = load_profile(folder / "garage.json")
        if owned_vehicle_ids(actual) != set(vehicles):
            raise ValueError("garage reader does not match exported vehicles")
        metrics["elapsed_seconds"] = time.monotonic() - started
        session["coverage_audit"] = {"file": audit_path.name, "sha256": audit_sha}
        session.update(processing_status="exported_with_unresolved" if not recognition_complete else "exported",
                       export_written=True, recognition_complete=recognition_complete,
                       vehicle_count=len(vehicles), unresolved_observation_count=len(unresolved),
                       catalog_sha256=catalog_sha, output_file=str(folder / "garage.json"))
        if overlay_sha is not None:
            session.update(base_catalog_sha256=base_catalog_sha, catalog_overlay_sha256=overlay_sha)
        write(folder / "scan-session.json", session)
        compare_mp_observations(root, folder, vehicles)
        notify("complete", file=str(folder / "garage.json"), vehicles=len(vehicles), unresolved=len(unresolved))
        return profile
    except Exception as error:
        metrics["elapsed_seconds"] = time.monotonic() - started
        session.update(processing_status="cancelled" if str(error) == "processing_cancelled" else "failed",
                       export_written=False, recognition_complete=False, processing_error=str(error))
        write(folder / "scan-session.json", session)
        notify("cancelled" if str(error) == "processing_cancelled" else "failed")
        raise
    finally:
        if stream is not None:
            stream.close()
