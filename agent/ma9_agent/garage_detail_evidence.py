"""Offline proof of same-scan list → detail → same list. Never creates an owned observation."""
from __future__ import annotations

from pathlib import Path
import re

from . import garage_detail_screen as screen
from .garage_detail_scan import PHASE_FRAMES, VISIT_LIMIT
from .garage_frame_cache import frozen_bgr
from .garage_stars import confirmed_cover, valid_pair
from .user_garage_processing import account_key, check_cancel, checked, sha


def _require(condition):
    if not condition:
        raise ValueError("unbound garage detail evidence")


def verify_scan(session, summary):
    binding = summary.get("deep_scan")
    _require(isinstance(binding, dict) and session.get("scan_mode") == "deep"
             and binding.get("scan_id") == session["scan_id"]
             and binding.get("account_key") == account_key(session["account_label"])
             and re.fullmatch("[a-f0-9]{64}", binding.get("catalog_sha256", ""))
             and type(binding.get("attempted")) is int and 0 <= binding["attempted"] <= VISIT_LIMIT)
    return binding


def _interval(a, b):
    return type(a) in (int, float) and type(b) in (int, float) and 0 <= a <= b < float("inf")


def _click(receipt, operation, point, before, after):
    _require(receipt["operation"] == operation and receipt["parameters"] == list(point)
             and receipt["result"] == "succeeded"
             and receipt["authorized_by"] == [f["native_job_id"] for f in before]
             and _interval(receipt["submitted_at"], receipt["completed_at"])
             and before[-1]["captured_at"] <= receipt["submitted_at"]
             and receipt["submitted_at"] - before[0]["capture_started_at"] < 3.
             and receipt["completed_at"] < after[0]["capture_started_at"])


def segment_visit(part, directory, before, jobs, sources, stopping):
    """A failed trip leaves its evidence intact but cannot earn a visual reading."""
    extra, clicks = part.get("detail_frames", []), part.get("detail_inputs", [])
    visit = part.get("detail_visit")
    if not visit:
        _require(not extra and not clicks)
        return
    _require(isinstance(visit, dict) and len(before) == 2 and len(clicks) <= 2
             and visit.get("before") == [f["native_job_id"] for f in before]
             and all(f["session_id"] == part["session_id"] and f["request_id"] == before[0]["request_id"]
                     for f in before))
    for receipt in clicks:
        job = receipt.get("native_job_id")
        _require(receipt["session_id"] == part["session_id"])
        if receipt.get("result") == "succeeded":
            _require(type(job) is int and job > 0 and job not in jobs)
            jobs.add(job)

    phases = {"detail": [], "return": []}
    previous = before[-1]
    for frame in extra:
        check_cancel(stopping)
        phase, job = frame["phase"], frame["native_job_id"]
        _require(phase in phases and len(phases[phase]) < PHASE_FRAMES
                 and not (phase == "detail" and phases["return"])
                 and type(job) is int and job > 0 and job not in jobs
                 and frame.get("source") == "host_frozenpayload"
                 and frame.get("session_id") == part["session_id"]
                 and frame.get("chain_id") == part["chain_id"]
                 and frame.get("segment_number") == part["segment_number"]
                 and frame.get("request_id") == before[0]["request_id"]
                 and frame["frame_id"] == previous["frame_id"] + 1
                 and frame["png"] == f"{phase}-{frame['frame_id']:03d}.png"
                 and _interval(previous["captured_at"], frame["capture_started_at"])
                 and _interval(frame["capture_started_at"], frame["captured_at"]))
        jobs.add(job)
        image = checked(directory / frame["png"], directory)
        pixels = frame["witness_provenance"]["frame_sha256"]
        _require(re.fullmatch("[0-9a-f]{64}", pixels) and sha(image) == frame["png_sha256"])
        sources.append({"path": str(image), "sha256": frame["png_sha256"]})
        ref = {key: frame[key] for key in ("session_id", "request_id", "frame_id", "native_job_id",
                                         "capture_started_at", "captured_at", "png_sha256")}
        phases[phase].append(dict(ref, image=str(image), pixel_sha256=pixels))
        previous = frame

    result = visit["result"]
    data = dict(visit, session_id=part["session_id"], request_id=before[0]["request_id"])
    if result == "incomplete" or part.get("status") != "collected":
        _require(part["status"] != "collected")
        return dict(data, result="incomplete")
    detail, returned = phases["detail"], phases["return"]
    length = len(visit["readings"])
    _require(part.get("detail_resample") is True and result in ("confirmed", "stars_unverified")
             and len(clicks) == 2 and len(detail) >= 2 and len(returned) >= 2
             and visit["detail"] == [f["native_job_id"] for f in detail[-2:]]
             and 2 <= length <= len(detail)
             and visit["title_jobs"] == [f["native_job_id"] for f in detail[-length:]]
             and visit["returned"] == [f["native_job_id"] for f in returned[-2:]]
             and len(visit["boxes"]) == len(visit["return_boxes"]) == 2
             and all(screen.complete(b) for b in [*visit["boxes"], *visit["return_boxes"], visit["neighbor"]])
             and len({f["pixel_sha256"] for f in detail[-length:]}) == length
             and _interval(before[0]["captured_at"], before[1]["capture_started_at"]))
    x, y = visit["boxes"][1][:2]
    _click(clicks[0], "open", (x+screen.PHOTO[0], y+screen.PHOTO[1]), before, detail)
    _click(clicks[1], "back", screen.BACK, detail[-2:], returned)
    return dict(data, detail_sources=detail[-length:], return_sources=returned[-2:])


def apply_visits(root, session, manifest, observations, vehicles, catalog, recognize, stopping, previews):
    """Rebind the two list jobs after ownership resolution; replay both detail crops from frozen pixels."""
    bounds = screen.vehicle_bounds(root, catalog)
    directory = Path(session["source_summary"]).parent
    indexed = {f["native_job_id"]: f for f in manifest["frames"]}
    lookup = {(o["source"]["native_job_id"], tuple(o["source"]["card"])): o for o in observations}
    accepted = {}
    for visit in manifest["detail_visits"]:
        check_cancel(stopping)
        target = visit["target"]
        vid = target["vehicle_id"]
        if vid not in vehicles or not all(job in indexed for job in visit["before"]):
            continue
        rows = [lookup.get((job, tuple(box))) for job, box in zip(visit["before"], visit["boxes"])]
        # An unreadable or contradictory exposed detail row must not fall back to a rating estimate.
        bound = [o for o in rows if o and o["vehicle_id"] == vid
                 and o["resolution"] == "two_independent_frame_name_support" and confirmed_cover(o)]
        for obs in bound:
            obs["detail_status"] = "unverified"
        if (len(bound) != 2 or visit["result"] != "confirmed"
                or any(confirmed_cover(o) != target["cover"] or o["raw"].get("performance") != target["score"]
                       for o in rows)):
            continue
        before = [frozen_bgr(indexed[j], directory) for j in visit["before"]]
        left, right = visit["boxes"]
        anchor, adjacent = before[1], visit["neighbor"]
        boxes = screen.slots(anchor)
        _require(vid not in accepted and right in boxes and adjacent in boxes and left in screen.slots(before[0])
                 and screen.same_slot(before[0], anchor, left, right)
                 and adjacent == screen.neighbor(anchor, before[0], right, boxes, screen.slots(before[0])))
        if any(screen.list_target(f, [o["raw"]], b, catalog, bounds) != target
               for f, o, b in zip(before, rows, visit["boxes"])):
            continue
        images = []
        for source, reading in zip(visit["detail_sources"], visit["readings"]):
            check_cancel(stopping)
            image = frozen_bgr(source, directory)
            _require(screen.garage_controls(image)
                     and screen.read_fields(image, target, anchor, right, boxes, recognize) == reading)
            images.append(image)
        a, b = visit["readings"][-2:]
        _require(valid_pair(a["stars"]) and a["stars"] == b["stars"] and a["stars"][1] == target["cap"]
                 and all(not r["stars"] or r["stars"] == a["stars"] for r in visit["readings"])
                 and screen.title_frames(visit["readings"], target, catalog) == len(images))
        for source, box in zip(visit["return_sources"], visit["return_boxes"]):
            check_cancel(stopping)
            image = frozen_bgr(source, directory)
            current = screen.slots(image)
            _require(screen.matched_slot(anchor, image, right, current) == box
                     and screen.matched_slot(anchor, image, adjacent, current))
        for obs, source, image in zip(rows, visit["detail_sources"][-2:], images[-2:]):
            obs["detail_status"] = "verified"
            obs["detail_star"] = dict(scan_id=session["scan_id"], vehicle_id=vid, stars=a["stars"],
                list_jobs=visit["before"], return_jobs=visit["returned"], source=source)
            if previews is not None:
                previews.record_detail(image, obs)
        accepted[vid] = bounds[vid]
    return accepted


def verified_detail_count(profile, candidates, observations, stopping):
    """Count only newly usable visual pairs. Reuse the consumers' score and conflict rules."""
    from .mp_garage_index import summarize
    rows = [dict(id=vid, confirmed=True, **bound) for vid, bound in candidates.items()]
    verified = dict(profile=profile, owned_records=[
        dict(vehicle_id=vid, observations=profile["vehicles"][vid]["observations"]) for vid in candidates])
    return len(summarize(rows, verified, observations, stopping=stopping))
