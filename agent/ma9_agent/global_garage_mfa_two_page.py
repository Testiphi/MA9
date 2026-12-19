"""One bounded adjacent-page collection, using the frozen host capture protocol."""
from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
import sys
import time
import uuid
import traceback
import copy
import re

import cv2
import numpy as np

from .global_garage_mfa_prepare import (
    PLUGIN_SHA256, _agent_server_identity, _qpc, _write_json,
    _native_job_error, run_prepare_owned,
)
from .mfa_host_witness_reader import WitnessReader, make_capture_request
from .mfa_coordinate_seam_gate import validate_seam_snapshot
from .global_garage_screen import (read_page, classify_page, PAGE_GARAGE_LIST,
                                   detect_card_boxes, FIELD_ROIS, _complete_name_pixels,
                                   selective_roi_fields, adopt_selective_roi, _field_roi)
from .global_garage_prepare_observation import observe
from .global_garage_section_evidence import observe_c_section, compare_c_sections
from .global_garage_coverage_evidence import (
    derive_unresolved_links, measure_right_boundary, endpoint_measurements,
)

ACTION = "ma9_global_garage_two_page_collect"
ENTRY = "全局车库_相邻两页采集"
MARKER = ".ma9-global-garage-two-page-root"
FOUR_PAGE_ACTION = "ma9_global_garage_four_page_collect"
FOUR_PAGE_ENTRY = "全局车库_最多四页采样"
FOUR_PAGE_MARKER = ".ma9-global-garage-four-page-root"
FOUR_PAGE_MANIFEST = "global_garage_four_page_manifest.json"
SEGMENTED_ACTION = "ma9_global_garage_segmented_collect"
SEGMENTED_ENTRY = "全局车库_两段有界采样"
SEGMENTED_MARKER = ".ma9-global-garage-segmented-root"
SEGMENTED_MANIFEST = "global_garage_segmented_manifest.json"
COVERAGE_ACTION = "ma9_global_garage_coverage_collect"
BOUNDED32_COVERAGE_ACTION = "ma9_global_garage_coverage_collect_32"
BOUNDED96_COVERAGE_ACTION = "ma9_global_garage_coverage_collect_96"
COVERAGE_ENTRY = "全局车库_最多八段连续覆盖探索"
EXTENDED_COVERAGE_ENTRY = "全局车库_最多十六段连续覆盖探索"
BOUNDED32_COVERAGE_ENTRY = "全局车库_最多三十二段连续覆盖探索"
BOUNDED96_COVERAGE_ENTRY = "全局车库_最多九十六段连续覆盖探索"
RAW_EVIDENCE_ACTION = "ma9_global_garage_raw_evidence"
RAW_EVIDENCE_ENTRY = "全局车库_原图连续取证_最多三百滑"
COVERAGE_MARKER = ".ma9-global-garage-coverage-root"
CATALOG = "data/generated/vehicle_catalog.json"
FORWARD_SWIPE = (1000, 360, 580, 360, 350)
_FOUR_PAGE_FORWARD_SWIPE = (1000, 360, 700, 360, 600)
OCR_ROI = (0, 0, 1280, 720)
MAX_CAPTURES = 16
TASK_SECONDS = 30.0


def name_atlas(image, *, card_boxes=None):
    """One fixed batch of name pixels, independent of OCR success or identities."""
    regions = []
    for card in detect_card_boxes(image) if card_boxes is None else card_boxes:
        x, y, width, height = card["box"]
        a, b, c, d = FIELD_ROIS["name"]
        left, top = max(0, x + width + a), max(0, y + b)
        right, bottom = min(1280, x + width + c), min(720, y + d)
        if right > left and bottom > top:
            regions.append((left, top, right, bottom))
    if not regions:
        return None, []
    # Three columns keep the batch below the original image's longest side.
    cell_width, cell_height, padding = 398, 188, 16
    atlas = np.full(((len(regions) + 2) // 3 * cell_height, 3 * cell_width, 3), 255, np.uint8)
    mapping = []
    for index, (left, top, right, bottom) in enumerate(regions):
        ax, ay = index % 3 * cell_width + padding, index // 3 * cell_height + padding
        crop = cv2.resize(image[top:bottom, left:right], None, fx=3, fy=3,
                          interpolation=cv2.INTER_CUBIC)
        h, w = crop.shape[:2]
        atlas[ay:ay+h, ax:ax+w] = crop
        mapping.append((left, top, right, bottom, ax, ay, w, h))
    return atlas, mapping


def merge_name_ocr(words, atlas_words, mapping, *, preserve_short_model_image=None, card_boxes=None):
    """Replace name-region observations and reject padding/cross-cell results."""
    def inside(box, region):
        x, y, w, h = box
        left, top, right, bottom = region
        return x >= left and y >= top and x+w <= right and y+h <= bottom
    def center_inside(box, region):
        x, y, w, h = box
        left, top, right, bottom = region
        return left <= x + w / 2 <= right and top <= y + h / 2 <= bottom
    result = [word for word in words
              if not any(center_inside(word["box"], region[:4]) for region in mapping)]
    for word in atlas_words:
        for left, top, right, bottom, ax, ay, w, h in mapping:
            if inside(word["box"], (ax, ay, ax+w, ay+h)):
                x, y, bw, bh = word["box"]
                # Outward rounding preserves the complete observed pixel box.
                x0, y0 = left + (x-ax)//3, top + (y-ay)//3
                x1, y1 = left + (x-ax+bw+2)//3, top + (y-ay+bh+2)//3
                result.append({**word, "box": [x0, y0, x1-x0, y1-y0]})
                break
    if preserve_short_model_image is not None:
        for card in detect_card_boxes(preserve_short_model_image) if card_boxes is None else card_boxes:
            if (card.get("geometry_uncertain") or card.get("clipped_left")
                    or card.get("clipped_right")):
                continue
            box = card["box"]
            x, y, width, height = box
            a, b, c, d = FIELD_ROIS["name"]
            roi = (max(0, x+width+a), max(0, y+b), min(1280, x+width+c), min(720, y+d))
            if not any(tuple(region[:4]) == roi for region in mapping):
                continue
            enhanced = [word for word in result if inside(word["box"], roi)]
            # This supplement only fills an absent model row. Atlas observations,
            # including weak/conflicting model text, retain their original priority.
            if len(enhanced) != 1:
                continue
            brand = enhanced[0]
            if (float(brand.get("confidence", 0)) < .7
                    or not re.fullmatch(r"[A-Za-z][A-Za-z -]{2,}", str(brand["text"]))):
                continue
            model_row = [word for word in words if inside(word["box"], roi)
                         and str(word.get("text", "")).strip()
                         and word["box"][1]+word["box"][3]/2 >= brand["box"][1]+brand["box"][3]-2]
            if len(model_row) != 1:
                continue
            model = model_row[0]
            if (float(model.get("confidence", 0)) < .9
                    or not re.fullmatch(r"[A-Za-z0-9]{2}", str(model["text"]))):
                continue
            evidence = _complete_name_pixels(preserve_short_model_image, [brand, model], box,
                                             brand_min_confidence=.7, allow_short_model=True)
            if evidence["complete"]:
                result.append({**model, "name_token_preservation": {
                    "source": "same_frame_full_ocr", "method_version": "05CQ-missing-short-model-v1",
                    "pixel_completeness": evidence}})
    return result


def package_root():
    root = Path(sys.executable).resolve().parents[2]
    if (not (root / MARKER).is_file() or not (root / "interface.json").is_file()
            or Path(sys.executable).resolve().parent != root / "agent/ma9-agent"):
        raise ValueError("isolated_two_page_package_not_found")
    return root


def load_catalog(root):
    """Read only the repository's small generated identity index."""
    value = json.loads((Path(root) / CATALOG).read_text(encoding="utf-8"))
    rows = value["vehicles"]
    if value.get("schema_version") != 1 or not rows:
        raise ValueError("invalid_vehicle_catalog")
    ids = set()
    for row in rows:
        if (not all(isinstance(row.get(key), str) and row[key] for key in ("id", "title", "class"))
                or row["id"] in ids or row["class"] not in ("D", "C", "B", "A", "S", "R")):
            raise ValueError("invalid_vehicle_catalog_identity")
        ids.add(row["id"])
    return rows


def four_page_package_root():
    root = Path(sys.executable).resolve().parents[2]
    if (not (root / FOUR_PAGE_MARKER).is_file() or not (root / "interface.json").is_file()
            or Path(sys.executable).resolve().parent != root / "agent/ma9-agent"):
        raise ValueError("isolated_four_page_package_not_found")
    return root


def segmented_package_root():
    root = Path(sys.executable).resolve().parents[2]
    if (not (root / SEGMENTED_MARKER).is_file() or not (root / "interface.json").is_file()
            or Path(sys.executable).resolve().parent != root / "agent/ma9-agent"):
        raise ValueError("isolated_segmented_package_not_found")
    return root


def coverage_package_root():
    root = Path(sys.executable).resolve().parents[2]
    if (not (root / COVERAGE_MARKER).is_file() or not (root / "interface.json").is_file()
            or Path(sys.executable).resolve().parent != root / "agent/ma9-agent"):
        raise ValueError("isolated_coverage_package_not_found")
    return root


def complete_cards(page):
    result = {}
    for card in page["cards"]:
        candidate = card.get("candidate")
        if (card.get("identity_status") == "unique" and candidate
                and not card.get("out_of_bounds") and not card.get("geometry_uncertain")
                and not any(card.get("clipped", {}).values())):
            key = candidate["id"]
            if key in result:
                # Duplicate IDs in a single frame cannot supply a unique anchor.
                result[key] = None
            else:
                result[key] = card
    return {key: card for key, card in result.items() if card is not None}


def stable_pages(first, second):
    a, b = complete_cards(first), complete_cards(second)
    return bool(a) and a.keys() == b.keys() and all(
        max(abs(x - y) for x, y in zip(a[key]["card"], b[key]["card"])) <= 6
        for key in a)


def run_two_page(context, root, *, monotonic=time.monotonic, sleep=time.sleep,
                 identity=_agent_server_identity, qpc=_qpc, reader_factory=WitnessReader,
                 prepare=run_prepare_owned):
    return _run_collection(context, root, 2, monotonic=monotonic, sleep=sleep,
                           identity=identity, qpc=qpc, reader_factory=reader_factory, prepare=prepare)


def run_four_pages(context, root, *, monotonic=time.monotonic, sleep=time.sleep,
                   identity=_agent_server_identity, qpc=_qpc, reader_factory=WitnessReader,
                   prepare=run_prepare_owned):
    return _run_collection(context, root, 4, monotonic=monotonic, sleep=sleep,
                           identity=identity, qpc=qpc, reader_factory=reader_factory, prepare=prepare)


def _run_collection(context, root, mode, *, monotonic, sleep, identity, qpc,
                    reader_factory, prepare, _segment=None, _raw_evidence=False, _raw_observer=None,
                    _deep=None, _remaining_swipes=3):
    """The outer budget includes preparation; frozen preparation keeps its own limits."""
    entry, action, report_dir, forward_limit = {
        2: (ENTRY, ACTION, "global_garage_two_page", 1),
        4: (FOUR_PAGE_ENTRY, FOUR_PAGE_ACTION, "global_garage_four_page", 3),
    }[mode]
    forward_swipe = {2: FORWARD_SWIPE, 4: _FOUR_PAGE_FORWARD_SWIPE}[mode]
    started = monotonic()
    deadline = started + TASK_SECONDS
    if _segment is not None:
        deadline = min(deadline, _segment.owner.deadline)
        entry, action = _segment.owner.entry, _segment.owner.action
    root = Path(root).resolve()
    session = uuid.uuid4().hex
    folder = root / "debug" / report_dir / session
    if _segment is not None:
        folder = _segment.owner.folder / f"segment-{_segment.number}" / session
    folder.mkdir(parents=True, exist_ok=False)
    summary_path = folder / "summary.json"
    plugin_dir = root / "runtimes/win-x64/native/plugins"
    witness = plugin_dir / "witness"
    tasker = context.tasker
    state, frames, pages, inputs, diagnostics = {}, [], [], [], []
    report = {"session_id": session, "entry": entry, "status": "stopped",
              "end_status": "not_proven", "whole_inventory_complete": False,
              "inventory_written": False, "starts_race": False,
              "limits": {"outer_seconds_including_prepare": 30, "captures": 16,
                         "forward_attempts": forward_limit}, "forward_swipe": list(forward_swipe),
              "forward_calibration": {2: "420px_one_column_unverified_on_device",
                                      4: "300px_600ms_actual_displacement_unverified_on_device"}[mode],
              "pages": pages, "frame_artifacts": frames, "inputs": inputs,
              "diagnostics": diagnostics, "merged_candidates": [], "unresolved": [],
              "native_calls_hard_cancellable": False, "output_dir": str(folder)}
    if _raw_evidence:
        report.update(raw_evidence_only=True, physical_relation="not_proven",
                      bridge_confirmation="not_proven", samples_are_stable_pages=False)
        if _deep is not None:
            forward_limit = min(forward_limit, _remaining_swipes)
            report["limits"]["forward_attempts"] = forward_limit
            report.update(detail_frames=[], detail_inputs=[])
    if mode == 4:
        report.update(transitions=[], candidate_pages=[], page_quota=4,
                      coverage_status="coverage_not_proven")
    if _segment is not None:
        report.update(chain_id=_segment.owner.chain, segment_number=_segment.number,
                      started_at=started, deadline_at=deadline,
                      start_policy=("raw_resample_current" if _raw_evidence else "bridge_current")
                          if _segment.number > 1 else "prepare_d_start",
                      on_evidence_source="same_task_verified_session")
        _segment.owner.reports.append((report, summary_path))

    def progress(stage, *, job_id=None, submitted_at=None, pending_swipe=False):
        if _segment is not None:
            _segment.owner.progress(stage, segment_number=_segment.number,
                session_id=session, capture_attempts=state.get("capture_attempts", 0),
                forward_attempts=len(inputs) + int(pending_swipe), native_job_id=job_id, submitted_at=submitted_at)

    def guard():
        state["stage"] = "guard.tasker_stopping"
        if tasker.stopping:
            raise RuntimeError("cancelled;in_flight_calls_cannot_be_hard_cancelled")
        if monotonic() >= deadline:
            raise RuntimeError("outer_time_budget_exhausted")
        if _segment is not None:
            state["stage"] = "guard.coordinator"
            # RemoteTasker::controller() replaces the native proxy on each get.
            # Only the wrapper just UUID-verified by this guard remains live.
            state["controller"] = _segment.owner.guard()
            if state.get("request") and state.get("activated"):
                _segment.owner.require_active(state["request"])

    def claim_job(job_id):
        if _deep is None:
            return
        jobs = _segment.owner.observed_jobs
        if job_id in jobs:
            raise RuntimeError("confirmation_jobs_not_independent")
        jobs.add(job_id)

    def poll(job, submitted, operation):
        job_id = job.job_id
        if type(job_id) is not int or job_id <= 0:
            raise RuntimeError(operation + "_invalid_job_id")
        until = min(deadline, submitted + 3.0)
        for _ in range(152):
            guard()
            if monotonic() >= until:
                raise RuntimeError(operation + "_job_timeout;in_flight_call_not_cancelled")
            state["stage"] = operation + ".job_status"
            # SDK Job binds _status to its submitting Controller. The guard
            # above has replaced that proxy; wrap the same local job ID using
            # the latest verified controller, never submit the action again.
            if _ == 0:
                progress(state["stage"], job_id=job_id, submitted_at=submitted)
            status = (state["controller"]._gen_ctrl_job(job_id).status
                      if _segment is not None else job.status)
            guard()
            if monotonic() >= until:
                raise RuntimeError(operation + "_job_timeout;in_flight_call_not_cancelled")
            if status.failed or (status.done and not status.succeeded):
                raise RuntimeError(operation + "_job_failed")
            if status.succeeded:
                return job_id, until
            sleep(.02)
        raise RuntimeError(operation + "_job_poll_budget_exhausted")

    def capture_page(phase=None):
        if phase is not None and (_deep is None or not _raw_evidence or phase not in ("detail", "return")):
            raise RuntimeError("invalid_supplement_scope")
        guard()
        if state["capture_attempts"] >= MAX_CAPTURES:
            raise RuntimeError("capture_budget_exhausted")
        state["capture_attempts"] += 1
        capture_started = monotonic()
        state["stage"] = "capture.post_screencap"
        progress(state["stage"], submitted_at=capture_started)
        if _deep is not None:
            guard()
            capture_started = monotonic()
            state["stage"] = "capture.post_screencap"
        post_started = monotonic()
        capture_job = state["controller"].post_screencap()
        post_returned = monotonic()
        job_id, until = poll(capture_job, capture_started, "capture")
        claim_job(job_id)
        captured = monotonic()
        request = state["request"]
        expected = {key: request[key] for key in (
            "session_id", "request_id", "agent_pid", "controller_uuid",
            "after_qpc", "before_qpc", "qpc_frequency")}
        expected.update(ctrl_id=job_id, plugin_sha256=PLUGIN_SHA256,
                        capture_started_at=capture_started, captured_at=captured)
        consume_deadline = min(until, capture_started + 1.0)
        consume_started = monotonic()
        evidence = state["reader"].consume(expected=expected,
            agent_server_evidence=state["identity"], deadline=consume_deadline)
        consume_returned = monotonic()
        guard()
        if evidence["kind"] != "collected":
            diagnostics.append({"native_job_id": job_id, "native_error":
                _native_job_error(plugin_dir, request, job_id),
                "frozen_frame_blocked": {"reason": evidence["reason"],
                                         "provenance": evidence.get("provenance")},
                "capture_timing": {"capture_started_at": capture_started,
                    "post_started_at": post_started, "post_returned_at": post_returned,
                    "captured_at": captured, "consume_started_at": consume_started,
                    "consume_returned_at": consume_returned, "consume_deadline": consume_deadline}})
            raise RuntimeError("frozen_frame:" + evidence["reason"])
        snapshot = evidence["snapshot"]
        gate = validate_seam_snapshot(snapshot)
        if gate["kind"] != "matched" or snapshot["frame_id"] != job_id:
            raise RuntimeError("source_gate_or_job_mismatch:" + gate["reason"])
        if "binding" not in state:
            guard()
            if monotonic() >= capture_started + 1.0:
                raise RuntimeError("source_binding_bootstrap_timeout")
            binding = {"session_id": session, "request_id": request["request_id"],
                       "bootstrap_ctrl_id": job_id}
            temporary = witness / (request["request_id"] + ".binding.tmp")
            _write_json(temporary, binding)
            os.replace(temporary, witness / f"source_binding.{request['request_id']}.json")
            state["binding"] = binding
            if monotonic() >= capture_started + 1.0:
                raise RuntimeError("source_binding_bootstrap_timeout")
        image = snapshot["image"]
        if phase is None and classify_page(image)["page"] != PAGE_GARAGE_LIST:
            raise RuntimeError("non_garage_page")
        logical_id = state["capture_attempts"]
        frame = {"frame_id": logical_id, "native_job_id": job_id, "session_id": session,
                 "request_id": request["request_id"], "capture_started_at": capture_started,
                 "captured_at": captured, "png": f"frame-{logical_id:03d}.png",
                 "source": "host_frozenpayload", "gate": gate,
                 "witness_provenance": evidence.get("provenance")}
        if _segment is not None:
            frame.update(segment_number=_segment.number, chain_id=_segment.owner.chain)
        if _deep is not None:
            state["latest"] = state.get("latest", [])[-1:] + [frame]
        if phase is None:
            frames.append(frame)
        else:
            frame.update(phase=phase, png=f"{phase}-{logical_id:03d}.png")
            report["detail_frames"].append(frame)
        print(json.dumps({"event": "Stage.Source", "Data": {
            key: frame[key] for key in ("frame_id", "native_job_id", "session_id", "request_id", "source")}},
            ensure_ascii=False), flush=True)
        if not cv2.imwrite(str(folder / frame["png"]), image):
            raise RuntimeError("frame_png_write_failed")
        if phase is not None:
            frame["png_sha256"] = hashlib.sha256((folder / frame["png"]).read_bytes()).hexdigest()
        guard()
        if _raw_evidence:
            # Original validated BGR reference, persisted before any OCR/parser.
            return {"frame": frame, "image": image}
        # Read the same validated host pixels; never controller cached_image.
        from maa.pipeline import JOCR, JRecognitionType
        state["stage"] = "capture.context_ocr"
        detail = context.run_recognition_direct(JRecognitionType.OCR, JOCR(roi=OCR_ROI), image)
        guard()
        if detail is None:
            raise RuntimeError("context_ocr_not_started")
        words = [{"text": item.text, "confidence": float(item.score), "box": list(item.box)}
                 for item in detail.all_results]
        if _segment is not None and _segment.owner.segment_limit in (8, 16, 32, 96):
            # Keep the original full-frame readings apart from name-atlas OCR.
            full_frame_words = copy.deepcopy(words)
            frame["full_frame_ocr"] = f"frame-{logical_id:03d}.full-ocr.json"
            _write_json(folder / frame["full_frame_ocr"], full_frame_words)
            frame["terminal_candidate_hints"] = [
                {**word, "kind": "terminal_candidate_hint", "end_proof": False}
                for word in words
                if any(token in str(word["text"]).replace(" ", "")
                       for token in ("新车型", "即将推出"))]
        atlas, mapping = name_atlas(image)
        if atlas is not None:
            guard()
            state["stage"] = "capture.context_name_ocr"
            detail = context.run_recognition_direct(JRecognitionType.OCR,
                JOCR(roi=(0, 0, atlas.shape[1], atlas.shape[0])), atlas)
            guard()
            if detail is None:
                raise RuntimeError("context_name_ocr_not_started")
            enhanced = [{"text": item.text, "confidence": float(item.score), "box": list(item.box)}
                        for item in detail.all_results]
            if _segment is not None and _segment.owner.segment_limit in (8, 16, 32, 96):
                frame["name_atlas_ocr"] = f"frame-{logical_id:03d}.atlas-ocr.json"
                _write_json(folder / frame["name_atlas_ocr"], {"words": enhanced, "mapping": mapping})
            words = merge_name_ocr(words, enhanced, mapping,
                preserve_short_model_image=(image if _segment is not None
                    and _segment.owner.segment_limit in (8, 16, 32, 96) else None))
        frame["ocr"] = f"frame-{logical_id:03d}.ocr.json"
        _write_json(folder / frame["ocr"], words)
        page = read_page(image, words, state["catalog"], declared_owned_filter={
            "state": "on", "source": ("same_task_verified_session" if _segment is not None
                                       else "this_task_prepare_session"),
            "prepare_session_id": report["prepare_session_id"]},
            enable_pixel_badge_c=bool(_segment is not None and _segment.owner.segment_limit in (8, 16, 32, 96)),
            enable_pixel_badge_bas=bool(_segment is not None and _segment.owner.segment_limit in (8, 16, 32, 96)),
            enable_badge_r_refutation=bool(_segment is not None and _segment.owner.segment_limit in (8, 16, 32, 96)),
            enable_short_model_identity=bool(_segment is not None and _segment.owner.segment_limit in (8, 16, 32, 96)),
            enable_image_brand_identity=bool(_segment is not None and _segment.owner.segment_limit in (8, 16, 32, 96)),
            enable_model_image_identity=bool(_segment is not None and _segment.owner.segment_limit in (8, 16, 32, 96)))
        guard()
        if _segment is not None and _segment.owner.segment_limit in (8, 16, 32, 96):
            roi_records = []
            flags = dict(declared_owned_filter={"state": "on", "source": "same_task_verified_session",
                "prepare_session_id": report["prepare_session_id"]}, enable_pixel_badge_c=True,
                enable_pixel_badge_bas=True, enable_badge_r_refutation=True,
                enable_short_model_identity=True, enable_image_brand_identity=True,
                enable_model_image_identity=True)
            eligible = [(index, card) for index, card in enumerate(page["cards"])
                        if selective_roi_fields(card)]
            # Two fields per at most six complete slots; never retry a field.
            for index, original_card in eligible[:6]:
                for field in ("badge", "name"):
                    card = page["cards"][index]
                    if field not in selective_roi_fields(card):
                        continue
                    left, top, right, bottom = _field_roi(card["card"], field)
                    guard()
                    started = monotonic()
                    state["stage"] = "capture.context_field_roi_ocr"
                    detail = context.run_recognition_direct(JRecognitionType.OCR,
                        JOCR(roi=(left, top, right-left, bottom-top)), image)
                    guard()
                    if detail is None:
                        raise RuntimeError("context_field_roi_ocr_not_started")
                    local = [{"text": item.text, "confidence": float(item.score), "box": list(item.box)}
                             for item in detail.all_results]
                    updated, adoption = adopt_selective_roi(image, words, state["catalog"],
                        card, field, local, parser_flags=flags)
                    guard()
                    page["cards"][index] = updated
                    roi_records.append({"frame_id": logical_id, "session_id": session,
                        "request_id": frame["request_id"], "native_job_id": frame["native_job_id"],
                        "png": frame["png"], "png_sha256": hashlib.sha256((folder / frame["png"]).read_bytes()).hexdigest(),
                        "card_index": index, "card": card["card"], "field": field,
                        "roi": [left, top, right-left, bottom-top], "raw_words": local,
                        "coordinate_basis": "original_frame_global", "scale": 1,
                        "started_at": started, "completed_at": monotonic(), "adoption": adoption})
            frame["selective_roi_ocr"] = f"frame-{logical_id:03d}.roi-ocr.json"
            _write_json(folder / frame["selective_roi_ocr"] , roi_records)
        frame["observation"] = f"frame-{logical_id:03d}.page.json"
        _write_json(folder / frame["observation"], page)
        if _segment is not None and _segment.owner.segment_limit in (16, 32, 96):
            frame["right_boundary_measurement"] = measure_right_boundary(image, page)
            guard()
        if page["page"] != PAGE_GARAGE_LIST:
            raise RuntimeError("non_garage_page:" + page["page"])
        if not page["cards"] or not page.get("coverage"):
            raise RuntimeError("missing_card_roi")
        if _segment is not None and _segment.owner.segment_limit in (8, 16, 32, 96):
            state["stage"] = "capture.section_position_evidence"
            section = observe_c_section(image, full_frame_words, page, enable_exact_group_c=True)
            guard()  # Pure pixel work consumes the same deadline; never renew it.
            _segment.owner.record_section(frame, page, section, expected={
                "chain_id": _segment.owner.chain, "segment_number": _segment.number,
                "session_id": session, "request_id": request["request_id"],
                "frame_id": logical_id, "native_job_id": job_id})
            frame["section_evidence"] = f"frame-{logical_id:03d}.section.json"
            _write_json(folder / frame["section_evidence"], frame["section_position_evidence"])
            guard()
        frame["d_start_evidence"] = observe(image, words, session_id=session,
                                            frame_id=logical_id).diagnostics["at_d_start"]
        return {"frame": frame, "observation": page}

    def loaded_page(number):
        loading_started = monotonic()
        previous = capture_page()
        while True:
            sleep(.1)
            current = capture_page()
            if stable_pages(previous["observation"], current["observation"]):
                if _segment is not None and previous["frame"]["native_job_id"] == current["frame"]["native_job_id"]:
                    raise RuntimeError("confirmation_jobs_not_independent")
                if _segment is not None and _segment.owner.segment_limit in (8,16,32,96):
                    checked_at=monotonic()
                    ages=[checked_at-sample['frame']['capture_started_at'] for sample in (previous,current)]
                    if any(age>=3.0 for age in ages):
                        report['diagnostics'].append({'reason':'stable_pair_expired_before_acceptance',
                            'page_number':number,'checked_at':checked_at,'frame_ages_seconds':ages,
                            'frame_ids':[sample['frame']['frame_id'] for sample in (previous,current)]})
                        previous=current
                        continue
                if number == 1 and not (_segment is not None and _segment.number > 1) and not all(sample["frame"]["d_start_evidence"]["value"] is True
                                          for sample in (previous, current)):
                    raise RuntimeError("new_phase_d_start_not_confirmed")
                result = {"page_number": number, "confirmation_frames": [previous["frame"], current["frame"]],
                          "loading_seconds": monotonic() - loading_started,
                          "observation": current["observation"]}
                if _segment is not None:
                    result.update(segment_number=_segment.number, chain_id=_segment.owner.chain,
                                  global_page_number=number + _segment.offset,
                                  bridge_observation=_segment.number > 1 and number == 1)
                    result["confirmation_observations"] = [previous["observation"], current["observation"]]
                    if number == 1 and _segment.number > 1:
                        _segment.confirm_bridge(result)
                if mode == 2:
                    pages.append(result)
                return result
            previous = current

    def merge_accepted():
        merged = {}
        unresolved = []
        for accepted_page in pages:
            cards = complete_cards(accepted_page["observation"])
            for vehicle_id, card in cards.items():
                merged.setdefault(vehicle_id, []).append({
                    "page_number": accepted_page["page_number"], "card": card})
            unresolved.extend({"page_number": accepted_page["page_number"],
                               "confirmation_frames": accepted_page["confirmation_frames"], "card": card}
                for card in accepted_page["observation"]["cards"]
                if (card.get("candidate") or {}).get("id") not in cards)
        report["merged_candidates"] = [{"vehicle_id": key, "observations": merged[key],
                                        "inventory_truth": False} for key in sorted(merged)]
        report["unresolved"] = unresolved

    def raw_pair(number, receipt=None):
        first = capture_page()
        sleep(.1)
        second = capture_page()
        guard()
        if _deep is not None:
            state["list_pair"] = [first, second]
        pair = [first["frame"], second["frame"]]
        if pair[0]["native_job_id"] == pair[1]["native_job_id"]:
            raise RuntimeError("confirmation_jobs_not_independent")
        if any(monotonic() - item["capture_started_at"] >= 3.0 for item in pair):
            raise RuntimeError("raw_pair_expired")
        result = {"page_number": number, "global_page_number": number + _segment.offset,
                "segment_number": _segment.number, "chain_id": _segment.owner.chain,
                "confirmation_frames": pair, "raw_evidence_only": True,
                "physical_relation": "not_proven", "stable_identity": "not_evaluated"}
        if _raw_observer is not None:
            result["user_endpoint_observation"] = _raw_observer({"images": [first["image"], second["image"]],
                "pair": result, "receipt": receipt})
            guard()
        return result

    def detail_port():
        from .garage_detail_scan import VisitPort, DETAIL, RETURN, PHASE_FRAMES
        from .garage_detail_screen import BACK, PHOTO, complete

        def wait(seconds):
            guard()
            while seconds > 0:
                sleep(min(.05, seconds))
                seconds -= .05
                if tasker.stopping:
                    raise RuntimeError("cancelled;in_flight_calls_cannot_be_hard_cancelled")
            guard()

        def ready(samples, reserve):
            guard()
            now = monotonic()
            return (len(samples) == 2 and len(state["latest"]) == 2 and now + reserve < deadline
                    and all(s["frame"] is ref and 0 <= now-ref["capture_started_at"] < 3.
                            for s, ref in zip(samples, state["latest"])))

        def tap(operation, samples, point):
            visit = report["detail_visit"]
            clicks = report["detail_inputs"]
            ids = [s["frame"]["native_job_id"] for s in samples]
            if operation == "open" and not clicks:
                box = visit["boxes"][1]
                if (not complete(box) or point != (box[0]+PHOTO[0], box[1]+PHOTO[1])
                        or ids != visit["before"] or any("phase" in s["frame"] for s in samples)
                        or MAX_CAPTURES - state["capture_attempts"] < 2*PHASE_FRAMES):
                    raise RuntimeError(DETAIL)
            elif operation == "back" and len(clicks) == 1 and clicks[0]["result"] == "succeeded":
                if (point != BACK or ids != visit["detail"]
                        or any(s["frame"].get("phase") != "detail" for s in samples)
                        or MAX_CAPTURES - state["capture_attempts"] < PHASE_FRAMES):
                    raise RuntimeError(DETAIL)
            else:
                raise RuntimeError(DETAIL)
            state["stage"] = "garage_detail." + operation
            progress(state["stage"])
            if not ready(samples, 10. if not clicks else 4.):
                raise RuntimeError(DETAIL if not clicks else RETURN)
            receipt = dict(operation=operation, parameters=list(point), session_id=session,
                           authorized_by=ids, result="attempted", submitted_at=monotonic())
            clicks.append(receipt)
            job = state["controller"].post_click(*point)
            job_id, _ = poll(job, receipt["submitted_at"], "detail_" + operation)
            claim_job(job_id)
            receipt.update(result="succeeded", native_job_id=job_id, completed_at=monotonic())

        def capture(phase):
            click = report["detail_inputs"][-1]
            expected = {"open": "detail", "back": "return"}[click["operation"]]
            if (phase != expected or click["result"] != "succeeded"
                    or sum(f["phase"] == phase for f in report["detail_frames"]) >= PHASE_FRAMES
                    or monotonic() <= click["completed_at"]):
                raise RuntimeError(DETAIL if expected == "detail" else RETURN)
            return capture_page(phase)

        return VisitPort(guard, ready, wait, capture, tap)

    def swipe_after(accepted_page):
        for confirmation in accepted_page["confirmation_frames"]:
            guard()
            if monotonic() - confirmation["capture_started_at"] >= 3.0:
                raise RuntimeError("pre_swipe_frame_stale")
        guard()
        if (_segment is not None and not _raw_evidence
                and _segment.owner.segment_limit in (8, 16, 32, 96)
                and MAX_CAPTURES - state["capture_attempts"] < 2):
            raise RuntimeError("capture_budget_exhausted")
        if len(inputs) >= forward_limit:
            raise RuntimeError("forward_attempt_budget_exhausted")
        receipt = {"attempt": len(inputs) + 1, "session_id": session, "operation": "post_swipe",
                   "parameters": list(forward_swipe), "submitted_at": monotonic(), "result": "attempted"}
        state["stage"] = "swipe.post_swipe"
        progress(state["stage"], submitted_at=receipt["submitted_at"], pending_swipe=True)
        if _deep is not None:
            # Atomic progress writes can block. A stopped task or expired list
            # pair must not gain an input receipt or authorize another motion.
            if not detail_port().ready(state["list_pair"], 0.):
                raise RuntimeError("pre_swipe_frame_stale")
            receipt["submitted_at"] = monotonic()
            state["stage"] = "swipe.post_swipe"
        inputs.append(receipt)
        job = state["controller"].post_swipe(*forward_swipe)
        receipt["native_job_id"], _ = poll(job, receipt["submitted_at"], "swipe")
        claim_job(receipt["native_job_id"])
        receipt["completed_at"] = monotonic()
        receipt["result"] = "succeeded"
        if _deep is None:
            sleep(.02)
        else:
            detail_port().wait(_deep.swipe_delay)
        guard()
        return receipt

    def collect_four(first):
        pages.append(first)
        merge_accepted()
        seen = set(complete_cards(first["observation"]))
        if _segment is not None:
            seen.update(_segment.owner.seen)
            _segment.owner.seen.update(seen)
        previous = first
        for number in (2, 3, 4):
            receipt = swipe_after(previous)
            candidate = loaded_page(number)
            report["candidate_pages"].append(candidate)
            a, b = complete_cards(previous["observation"]), complete_cards(candidate["observation"])
            overlap, new = sorted(a.keys() & b.keys()), sorted(b.keys() - seen)
            anchors = [{"vehicle_id": key, "previous_card": a[key]["card"],
                        "current_card": b[key]["card"],
                        "leftward_pixels": a[key]["card"][0] - b[key]["card"][0],
                        "row_delta_pixels": abs(a[key]["card"][1] - b[key]["card"][1])}
                       for key in overlap]
            transition = {"previous_page": previous["page_number"], "current_page": number,
                          "previous_confirmation_frames": previous["confirmation_frames"],
                          "current_confirmation_frames": candidate["confirmation_frames"],
                          "swipe_receipt": receipt, "overlap_ids": overlap,
                          "shared_anchors": anchors, "new_global_ids": new, "accepted": False,
                          "motion_progress": False, "identity_gain_count": len(new)}
            report["transitions"].append(transition)
            frames_after = all(frame["capture_started_at"] > receipt["completed_at"]
                               for frame in candidate["confirmation_frames"])
            independent = len({frame["native_job_id"] for frame in
                              previous["confirmation_frames"] + candidate["confirmation_frames"]}) == 4
            if not frames_after or not independent:
                reason = "candidate_frames_not_after_swipe_receipt"
            elif not overlap or any(anchor["row_delta_pixels"] > 6 for anchor in anchors):
                reason = "overlap_not_proven"
            elif any(anchor["leftward_pixels"] < -6 for anchor in anchors):
                reason = "overlap_not_proven"
            elif all(abs(anchor["leftward_pixels"]) <= 6 for anchor in anchors):
                reason = "no_visible_progress"
            elif (any(anchor["leftward_pixels"] <= 6 for anchor in anchors)
                  or max(anchor["leftward_pixels"] for anchor in anchors)
                     - min(anchor["leftward_pixels"] for anchor in anchors) > 6):
                reason = "overlap_not_proven"
            else:
                reason = "adjacent_overlap_proven"
            transition["reason"] = reason
            if reason != "adjacent_overlap_proven":
                raise RuntimeError(reason)
            guard()
            transition["accepted"] = True
            transition["motion_progress"] = True
            report["candidate_pages"].pop()
            pages.append(candidate)
            seen.update(b)
            if _segment is not None:
                _segment.owner.seen.update(b)
            merge_accepted()
            previous = candidate
        report.update(status="collected", reason="page_quota_reached",
                      coverage_status="adjacent_overlap_proven")

    try:
        guard()
        if _segment is not None and _segment.number > 1:
            prep, prep_path = _segment.owner.preparation
        else:
            state["stage"] = "prepare"
            progress("prepare.started")
            prep, prep_path = prepare(context, root)
            progress("prepare.returned")
            if _segment is not None:
                _segment.owner.preparation = (prep, prep_path)
        report.update(prepare_summary=str(prep_path), prepare_session_id=prep.get("session_id"),
                      prepare_status=prep.get("status"), prepare_verified_owned_filter=prep.get("status") == "ready")
        if prep.get("status") != "ready":
            raise RuntimeError("prepare_not_ready")
        guard()  # Expired preparation cannot authorize any new capture or forward input.
        state["stage"] = "agent_server_identity"
        state["identity"] = identity()
        state["stage"] = "collection.controller_get"
        if _segment is None:
            state["controller"] = tasker.controller
        state["capture_attempts"] = 0
        guard()
        state["stage"] = "catalog_load"
        if not _raw_evidence:
            state["catalog"] = load_catalog(root)
        state["stage"] = "qpc"
        ticks, frequency = qpc()
        guard()
        state["stage"] = "request.controller_uuid_get"
        controller_uuid = state["controller"].uuid
        state["stage"] = "request.create"
        state["request"] = make_capture_request(session_id=session, agent_pid=os.getpid(),
            controller_uuid=controller_uuid, request_id=uuid.uuid4().hex,
            after_qpc=ticks, before_qpc=ticks + int((deadline - monotonic()) * frequency),
            qpc_frequency=frequency)
        if _segment is not None:
            _segment.owner.scopes.append(state)
        witness.mkdir(parents=True, exist_ok=True)
        temporary = witness / (state["request"]["request_id"] + ".tmp")
        _write_json(temporary, state["request"])
        guard()
        if _segment is not None:
            _segment.owner.activate(state, temporary, deadline=deadline, guard=guard, sleep=sleep, qpc=qpc)
        else:
            os.replace(temporary, witness / "active_request.json")
        state["reader"] = reader_factory(str(plugin_dir), monotonic=monotonic, sleep=sleep)
        if _raw_evidence:
            first = raw_pair(1)
            pages.append(first)
            for number in range(2, forward_limit + 2):
                if _deep is not None and _deep.inspect(state["list_pair"], pages[-1]["global_page_number"],
                                                       prep, report, detail_port()):
                    # Close the witness scope here. The next input always requires
                    # a fresh list pair, even when the return itself was verified.
                    report["detail_resample"] = True
                    if hasattr(_raw_observer, "reset_motion"):
                        _raw_observer.reset_motion()
                    break
                receipt = swipe_after(pages[-1])
                current = raw_pair(number, receipt)
                if not all(frame["capture_started_at"] > receipt["completed_at"]
                           for frame in current["confirmation_frames"]):
                    raise RuntimeError("raw_pair_frames_not_after_swipe_receipt")
                current["preceding_swipe_receipt"] = receipt
                pages.append(current)
                if current.get("user_endpoint_observation", {}).get("confirmed"):
                    break
            terminal = pages[-1].get("user_endpoint_observation", {})
            report.update(status="collected", reason="user_garage_tail_proven" if terminal.get("confirmed") else "raw_position_quota_reached",
                          coverage_status="not_proven")
            if terminal.get("confirmed"):
                report.update(end_status="endpoint_proven", user_endpoint_observation=terminal)
        elif mode == 4:
            first = loaded_page(1)
            collect_four(first)
        else:
            first = loaded_page(1)
            receipt = swipe_after(first)
            second = loaded_page(2)
            if not all(frame["capture_started_at"] > receipt["completed_at"]
                       for frame in second["confirmation_frames"]):
                raise RuntimeError("page2_frames_not_after_swipe_receipt")
            a, b = complete_cards(first["observation"]), complete_cards(second["observation"])
            overlap, new = sorted(a.keys() & b.keys()), sorted(b.keys() - a.keys())
            report.update(overlap_ids=overlap, new_unique_ids=new,
                          coverage_status="adjacent_overlap_proven" if overlap and new else "coverage_not_proven")
            report["reason"] = "two_pages_collected" if overlap and new else "no_progress" if not new else "no_overlap"
            report["status"] = "collected" if overlap and new else "candidate"
            for vehicle_id in sorted(a.keys() | b.keys()):
                observations = [{"page_number": number, "card": cards[vehicle_id]}
                                for number, cards in ((1, a), (2, b)) if vehicle_id in cards]
                report["merged_candidates"].append({"vehicle_id": vehicle_id, "observations": observations,
                                                     "inventory_truth": False})
            for page in pages:
                accepted = complete_cards(page["observation"])
                report["unresolved"].extend({"page_number": page["page_number"], "card": card}
                    for card in page["observation"]["cards"]
                    if (card.get("candidate") or {}).get("id") not in accepted)
            guard()
    except Exception as error:
        report.update(status="partial" if mode == 4 and pages else "stopped",
                      reason=str(error), error_type=type(error).__name__)
        if _deep is not None and not str(error).startswith("cancelled;"):
            # Keep the native failure in the diagnostic, use the approved stage
            # message if an excursion could have changed the current screen.
            from .garage_detail_scan import DETAIL, RETURN, GUARD
            if str(error) not in (DETAIL, RETURN, GUARD):
                if _deep.returned is not None or len(report["detail_inputs"]) == 2:
                    report["reason"] = RETURN
                elif report.get("detail_visit"):
                    report["reason"] = DETAIL
        report["exception"] = {"type": type(error).__name__, "message": str(error),
            "stage": state.get("stage"), "traceback": traceback.format_exc()}
        if _segment is not None and state.get("stage") == "guard.coordinator":
            report["exception"]["native_stage"] = _segment.owner.native_stage
        if inputs and inputs[-1]["result"] == "attempted":
            inputs[-1]["result"] = "failed_or_indeterminate"
        for receipt in report.get("detail_inputs", ()):
            if receipt["result"] == "attempted":
                receipt["result"] = "failed_or_indeterminate"
    finally:
        # Coordinator scopes outlive each request. Retain metadata only, never
        # the 720p pair from every previous segment in a long scan.
        state.pop("list_pair", None)
        request = state.get("request")
        if request and _segment is None:
            # Deactivate our request before binding; preserve replacement sessions.
            for name in ("active_request.json", f"source_binding.{request['request_id']}.json"):
                path = witness / name
                try:
                    if path.is_file():
                        current = json.loads(path.read_text(encoding="utf-8"))
                        if (current.get("session_id"), current.get("request_id")) == (session, request["request_id"]):
                            path.unlink()
                except Exception as error:
                    diagnostics.append({"stage": "cleanup", "file": name, "reason": str(error)})
        if _segment is not None:
            report["source_cleanup"] = "pending_parent_coordinator"
    report.update(elapsed_seconds=monotonic() - started, capture_attempts=state.get("capture_attempts", 0),
                  source_binding=state.get("binding"), agent_server_evidence=state.get("identity"))
    if state.get("activation_replace"):
        report["activation_replace"] = state["activation_replace"]
    _write_json(summary_path, report)
    print(json.dumps({"event": action, "status": report["status"], "reason": report["reason"],
                      "report_file": str(summary_path)}, ensure_ascii=False), flush=True)
    if mode == 4 and report["status"] == "partial":
        print(f"已保留{len(pages)}页，原因{report['reason']}", flush=True)
    return report, summary_path


class _Segment:
    """Fixed internal stage policy; never constructed from argv or checkpoints."""

    def __init__(self, owner, number):
        self.owner, self.number = owner, number
        self.reference = owner.reports[-1][0]["pages"][-1] if number > 1 else None
        self.offset = self.reference["global_page_number"] - 1 if self.reference else 0

    def confirm_bridge(self, current):
        reference = self.reference
        old = complete_cards(reference["observation"])
        matches = []
        source_reasons = []
        for frame_page in current["confirmation_frames"]:
            # Each observation was stable against the other fresh own-job frame.
            # Historical confidence/basis dictionaries are deliberately irrelevant.
            if frame_page["request_id"] == reference["confirmation_frames"][-1]["request_id"]:
                source_reasons.append("bridge_request_reused")
        fresh_pair = [complete_cards(value) for value in current["confirmation_observations"]]
        fresh = fresh_pair[-1]
        for key in sorted(old.keys() & fresh.keys()):
            if all(key in sample and max(abs(x-y) for x, y in zip(old[key]["card"], sample[key]["card"])) <= 6
                   for sample in fresh_pair):
                matches.append({"vehicle_id": key, "reference_card": old[key]["card"],
                                "current_card": fresh[key]["card"]})
        # Distinct columns must be separated geometrically; two rows of one
        # column, including <=6px detection jitter, cannot authorize a bridge.
        confirmed = any(abs(a["reference_card"][0]-b["reference_card"][0]) >=
                        min(a["reference_card"][2], b["reference_card"][2]) / 2
                        for a in matches for b in matches)
        confirmed = confirmed and not source_reasons
        mode = "two_columns" if confirmed else None
        supplemental = {"accepted": False, "reasons": ["not_attempted"]}
        if not confirmed and not source_reasons and self.owner.segment_limit in (8, 16, 32, 96):
            frames = reference["confirmation_frames"] + current["confirmation_frames"]
            observations = reference["confirmation_observations"] + current["confirmation_observations"]
            source_reasons = self.owner.section_binding_reasons(frames, observations)
            for pair, number in ((frames[:2], self.number-1), (frames[2:], self.number)):
                if (any(f["chain_id"] != self.owner.chain or f["segment_number"] != number for f in pair)
                        or len({f["session_id"] for f in pair}) != 1
                        or len({f["request_id"] for f in pair}) != 1):
                    source_reasons.append("section_reference_fresh_role_mismatch")
            active_report = self.owner.reports[-1][0]
            if any(f["session_id"] != active_report["session_id"] for f in frames[2:]):
                source_reasons.append("section_current_session_mismatch")
            if any(f["request_id"] != self.owner.scopes[-1]["request"]["request_id"] for f in frames[2:]):
                source_reasons.append("section_current_request_mismatch")
            if source_reasons:
                supplemental = {"accepted": False, "reasons": source_reasons}
            else:
                supplemental = compare_c_sections(
                    [frame["section_position_evidence"]["visual"] for frame in frames], observations)
                confirmed = supplemental["accepted"]
                if confirmed:
                    mode = "c_section_single_column"
        self.owner.bridge = {"confirmed": confirmed, "anchors": matches,
                            "mode": mode, "supplemental": supplemental,
                            "reasons": source_reasons or ([] if confirmed else ["insufficient_distinct_columns"]),
                            "column_pairs": [{"horizontal_distance": abs(a["reference_card"][0]-b["reference_card"][0]),
                                              "minimum_distance": min(a["reference_card"][2],b["reference_card"][2])/2}
                                             for index,a in enumerate(matches) for b in matches[index+1:]],
                            "reference_global_page": reference["global_page_number"],
                            "segment_number": self.number,
                            "reference_frames": reference["confirmation_frames"],
                            "fresh_confirmation_frames": current["confirmation_frames"]}
        self.owner.bridges.append(self.owner.bridge)
        if not confirmed:
            raise RuntimeError("bridge_not_confirmed")


class _SegmentCoordinator:
    """Own both request lifetimes until one same-task final cleanup."""

    def __init__(self, context, root, monotonic, *, segments=2, raw_evidence=False):
        self.context, self.monotonic = context, monotonic
        self.started = monotonic()
        self.segment_limit = segments
        self.entry = (BOUNDED96_COVERAGE_ENTRY if segments == 96 else
                      BOUNDED32_COVERAGE_ENTRY if segments == 32 else
                      EXTENDED_COVERAGE_ENTRY if segments == 16 else
                      COVERAGE_ENTRY if segments == 8 else SEGMENTED_ENTRY)
        self.action = (BOUNDED96_COVERAGE_ACTION if segments == 96 else
                       BOUNDED32_COVERAGE_ACTION if segments == 32 else
                       COVERAGE_ACTION if segments in (8, 16) else SEGMENTED_ACTION)
        self.deadline = self.started + 30.0 * segments
        if raw_evidence:
            self.entry, self.action = RAW_EVIDENCE_ENTRY, RAW_EVIDENCE_ACTION
            self.deadline = self.started + 900.0
        self.controller_uuid = None
        self.native_stage = "not_started"
        self.exception = None
        self.chain = uuid.uuid4().hex
        self.folder = Path(root).resolve() / "debug/global_garage_segmented" / self.chain
        if raw_evidence:
            self.folder = Path(root).resolve() / "debug/global_garage_raw_evidence" / self.chain
        self.folder.mkdir(parents=True, exist_ok=False)
        self.witness = Path(root).resolve() / "runtimes/win-x64/native/plugins/witness"
        self.scopes, self.reports, self.handoffs, self.cleanup = [], [], [], []
        self.preparation, self.bridge, self.seen = None, None, set()
        self.bridges = []
        # Ephemeral strong references only: no checkpoint/JSON restore path.
        self.section_samples = {}
        self.progress_path = self.folder / "progress.json"
        self.progress_record = {}
        self.progress_writes = 0
        self.progress_error = None

    @staticmethod
    def section_binding(frame):
        return {key: copy.deepcopy(frame[key]) for key in (
            "chain_id", "segment_number", "session_id", "request_id", "frame_id",
            "native_job_id", "png", "ocr", "full_frame_ocr", "observation",
            "capture_started_at", "captured_at", "gate", "witness_provenance")}

    def record_section(self, frame, page, visual, *, expected):
        """Bind visual output to this validated capture, not caller trust flags."""
        gate, provenance = frame["gate"], frame["witness_provenance"]
        if (any(frame.get(k) != value for k,value in expected.items())
                or not isinstance(provenance, dict) or gate.get("kind") != "matched"
                or gate.get("session_id") != expected["session_id"]
                or gate.get("frame_id") != expected["native_job_id"]
                or provenance.get("session_id") != expected["session_id"]
                or provenance.get("request_id") != expected["request_id"]
                or provenance.get("ctrl_id") != expected["native_job_id"]):
            raise RuntimeError("section_source_binding_mismatch")
        binding = self.section_binding(frame)
        evidence = {"visual": visual, "binding": copy.deepcopy(binding)}
        frame["section_position_evidence"] = evidence
        self.section_samples[id(frame)] = (frame, page, evidence, binding,
                                           copy.deepcopy(evidence), copy.deepcopy(page))

    def section_binding_reasons(self, frames, observations):
        if len(frames) != 4 or len(observations) != 4:
            return ["section_requires_four_bound_samples"]
        if len({frame["native_job_id"] for frame in frames}) != 4:
            return ["section_jobs_not_independent"]
        for frame, page in zip(frames, observations):
            saved = self.section_samples.get(id(frame))
            if saved is None or saved[0] is not frame or saved[1] is not page:
                return ["section_sample_not_from_current_capture_memory"]
            if (frame.get("section_position_evidence") is not saved[2]
                    or self.section_binding(frame) != saved[3]
                    or frame["section_position_evidence"] != saved[4] or page != saved[5]):
                return ["section_capture_binding_changed"]
        return []

    def progress(self, stage, **fields):
        """Last entered operation only; never proof that a native call returned.

        Fixed atomic replacement, at most two writes per capture/forward job,
        plus preparation and terminal markers. No poll/guard IO or resume reader.
        """
        record = {**self.progress_record, **fields, "chain_id": self.chain,
                  "diagnostic_only": True, "runnable_resume": False,
                  "native_calls_hard_cancellable": False,
                  "operation_return_not_proven": True, "stage": stage,
                  "terminal": stage == "terminal", "updated_at": self.monotonic(),
                  "write_number": self.progress_writes + 1}
        temporary = self.folder / "progress.tmp"
        try:
            _write_json(temporary, record)
            os.replace(temporary, self.progress_path)
        except Exception as error:
            self.progress_error = {"type": type(error).__name__, "message": str(error), "stage": stage}
            raise RuntimeError("progress_write_failed:" + stage) from error
        self.progress_record = record
        self.progress_writes += 1

    def read_controller_uuid(self):
        # Retain only the most recently retrieved remote proxy. Any next
        # Tasker.controller getter destroys this native object in v5.13.0.
        self.native_stage = "coordinator.tasker_get"
        tasker = self.context.tasker
        self.native_stage = "coordinator.controller_get"
        controller = tasker.controller
        self.controller = controller
        self.native_stage = "coordinator.controller_uuid_get"
        return controller.uuid

    def guard(self):
        self.native_stage = "coordinator.tasker_stopping"
        if self.context.tasker.stopping:
            raise RuntimeError("cancelled;in_flight_calls_cannot_be_hard_cancelled")
        if self.monotonic() >= self.deadline:
            raise RuntimeError("global_time_budget_exhausted")
        if self.read_controller_uuid() != self.controller_uuid:
            raise RuntimeError("controller_uuid_changed")
        return self.controller

    def require_active(self, request):
        active = self.witness / "active_request.json"
        if not active.is_file():
            raise RuntimeError("active_source_not_owned")
        current = json.loads(active.read_text(encoding="utf-8"))
        if (current.get("session_id"), current.get("request_id")) != (request["session_id"], request["request_id"]):
            raise RuntimeError("active_source_not_owned")

    def _remove_owned(self, request, name):
        path = self.witness / name
        outcome = {"request_id": request["request_id"], "file": name}
        try:
            if path.is_file():
                current = json.loads(path.read_text(encoding="utf-8"))
                if (current.get("session_id"), current.get("request_id")) == (request["session_id"], request["request_id"]):
                    path.unlink()
                    outcome["result"] = "removed_owned"
                else:
                    outcome["result"] = "preserved_foreign"
            else:
                outcome["result"] = "absent"
        except Exception as error:
            outcome.update(result="cleanup_failed", reason=str(error))
        self.cleanup.append(outcome)
        return outcome

    def activate(self, state, temporary, *, deadline=None, guard=None, sleep=time.sleep, qpc=None):
        self.guard()
        old = next((scope for scope in reversed(self.scopes[:-1]) if scope.get("activated")), None)
        if old is not None:
            self.require_active(old["request"])
        elif (self.witness / "active_request.json").exists():
            raise RuntimeError("active_source_not_owned")
        request = state["request"]
        # Never unlink active here: native callback observes old OR new request.
        active = self.witness / "active_request.json"
        retry = None
        replacement_done = False
        try:
            for attempt in range(1, 15):
                try:
                    os.replace(temporary, active)
                    replacement_done = True
                    if retry is not None:
                        retry["attempts"] = attempt
                    break
                except OSError as error:
                    if getattr(error, "winerror", None) not in (5, 32):
                        raise
                    if retry is None:
                        retry_started = self.monotonic()
                        retry_deadline = min(self.deadline, self.deadline if deadline is None else deadline,
                                             retry_started + .25)
                        original_bytes = temporary.read_bytes()
                        if json.loads(original_bytes) != request:
                            raise RuntimeError("activation_temporary_changed") from error
                        retry = {"request_id": request["request_id"], "started_at": retry_started,
                                 "deadline_at": retry_deadline, "attempts": attempt, "errors": []}
                        state["activation_replace"] = retry
                    retry["attempts"] = attempt
                    retry["errors"].append({"attempt": attempt, "winerror": error.winerror})
                    if attempt == 14 or self.monotonic() >= retry_deadline:
                        raise
                    # Retry only the same metadata rename. No capture/input,
                    # unlink, temporary rewrite or deadline renewal is permitted.
                    sleep(min(.02, max(0., retry_deadline - self.monotonic())))
                    (guard or self.guard)()
                    if old is not None:
                        self.require_active(old["request"])
                    elif active.exists():
                        raise RuntimeError("active_source_not_owned") from error
                    if temporary.read_bytes() != original_bytes:
                        raise RuntimeError("activation_temporary_changed") from error
                    if qpc is not None:
                        ticks, frequency = qpc()
                        if (frequency != request["qpc_frequency"]
                                or not request["after_qpc"] <= ticks <= request["before_qpc"]):
                            raise RuntimeError("activation_request_window_expired") from error
                    if self.monotonic() >= retry_deadline:
                        raise
        finally:
            if retry is not None:
                retry.update(status="replaced" if replacement_done else "stopped",
                             finished_at=self.monotonic())
        state["activated"] = True
        self.handoffs.append({"old_request_id": old["request"]["request_id"] if old else None,
                              "new_request_id": request["request_id"],
                              "activated_at": self.monotonic(), "method": "atomic_replace"})
        if old is not None:
            old["activated"] = False
            cleanup = self._remove_owned(old["request"], f"source_binding.{old['request']['request_id']}.json")
            if cleanup["result"] == "cleanup_failed":
                raise RuntimeError("handoff_binding_cleanup_failed")
        self.guard()

    def finish(self):
        # All owned active sources are withdrawn before any remaining binding.
        for state in self.scopes:
            self._remove_owned(state["request"], "active_request.json")
        for state in self.scopes:
            request = state["request"]
            self._remove_owned(request, f"source_binding.{request['request_id']}.json")
            temporary = self.witness / (request["request_id"] + ".tmp")
            self._remove_owned(request, temporary.name)
            self._remove_owned(request, request["request_id"] + ".binding.tmp")


def _coverage_evidence(report, parts):
    """Summarize existing independent readings; never infer inventory or end."""
    def frame_ref(frame):
        keys = ("segment_number", "session_id", "request_id", "native_job_id", "frame_id",
                "png", "ocr", "observation", "capture_started_at", "captured_at")
        return {key: frame[key] for key in keys if key in frame}

    def pair_status(card, other):
        identity = (card.get("candidate") or {}).get("id")
        matches = [value for value in other["cards"] if
            (identity and (value.get("candidate") or {}).get("id") == identity) or
            (not identity and len(value.get("card", [])) == 4 and
             max(abs(a-b) for a, b in zip(card["card"], value["card"])) <= 6)]
        if len(matches) != 1:
            return "unresolved_pair"
        badges = [value.get("class_observation") or {} for value in (card, matches[0])]
        if any(value.get("conflicts") for value in (card, matches[0])) or any(
                badge.get("reason") == "conflicting_badge_letters" for badge in badges):
            return "pair_conflict"
        a, b = [badge.get("value") for badge in badges]
        if a is not None and b is not None and a != b:
            return "pair_conflict"
        if a is None or b is None or any(badge.get("source") in (None, "none") for badge in badges):
            return "pair_unobserved"
        return "pair_consistent"

    readings, placeholders, hints, candidate_pages = [], [], [], []
    by_class = {letter: {"observations": 0, "single_frame_observations": 0, "global_pages": set(), "vehicle_ids": set()}
                for letter in ("D", "C", "B", "A", "S", "R")}
    pending = {"badge_unobserved": 0, "badge_conflicted": 0, "identity_unresolved": 0,
               "clipped_or_geometry_uncertain": 0, "badge_pair_conflict": 0, "badge_pair_unresolved": 0}
    for part, summary in parts:
        for frame in part["frame_artifacts"]:
            for hint in frame.get("terminal_candidate_hints", []):
                hints.append({**hint, "segment_number": part["segment_number"],
                              "summary": str(summary), "source_frame": frame_ref(frame)})
        for accepted, values in ((True, part["pages"]), (False, part["candidate_pages"])):
            for page in values:
                reference = {"segment_number": part["segment_number"],
                             "global_page_number": page["global_page_number"],
                             "local_page_number": page["page_number"],
                             "accepted": accepted, "bridge_observation": page["bridge_observation"],
                             "summary": str(summary), "confirmation_frames": [frame_ref(f) for f in page["confirmation_frames"]]}
                if not accepted:
                    candidate_pages.append(reference)
                observations = page.get("confirmation_observations", [page["observation"]])
                for index, observation in enumerate(observations):
                    frame = page["confirmation_frames"][index]
                    for placeholder in observation.get("placeholders", []):
                        placeholders.append({**reference, "source_frame": frame_ref(frame),
                                             "raw": placeholder, "kind": "terminal_candidate_hint",
                                             "end_proof": False})
                    for card in observation["cards"]:
                        badge = card.get("class_observation") or {}
                        candidate = card.get("candidate") or {}
                        geometry_pending = (any(card.get("clipped", {}).values()) or
                            bool(card.get("out_of_bounds") or card.get("geometry_uncertain")))
                        conflicted = bool(card.get("conflicts") or
                            badge.get("reason") == "conflicting_badge_letters")
                        unique = card.get("identity_status") == "unique" and bool(candidate) and not geometry_pending
                        paired = pair_status(card, observations[1-index]) if len(observations) == 2 else "single_frame_only"
                        readings.append({**reference, "source_frame": frame_ref(frame), "card": card.get("card"),
                            "badge_pair_status": paired,
                            "class_observation": badge, "candidate": candidate or None,
                            "identity_status": card.get("identity_status"), "conflicts": card.get("conflicts", []),
                            "clipped": card.get("clipped"), "geometry_pending": geometry_pending,
                            "stars": card.get("stars"), "stars_unknown_reason": card.get("stars_unknown_reason")})
                        if accepted:
                            value = badge.get("value")
                            if value in by_class:
                                by_class[value]["single_frame_observations"] += 1
                            if value in by_class and not conflicted and paired == "pair_consistent" and not geometry_pending:
                                group = by_class[value]
                                group["observations"] += 1
                                group["global_pages"].add(page["global_page_number"])
                                if unique:
                                    group["vehicle_ids"].add(candidate["id"])
                            if conflicted:
                                pending["badge_conflicted"] += 1
                            elif value not in by_class or badge.get("source") in (None, "none"):
                                pending["badge_unobserved"] += 1
                            pending["badge_pair_conflict"] += int(paired == "pair_conflict")
                            pending["badge_pair_unresolved"] += int(paired in ("unresolved_pair", "pair_unobserved", "single_frame_only"))
                            pending["identity_unresolved"] += int(not unique)
                            pending["clipped_or_geometry_uncertain"] += int(geometry_pending)
    coverage = []
    for letter, group in by_class.items():
        pages = sorted(group["global_pages"])
        coverage.append({"class": letter, "status": "pair_consistent_observed" if pages else "not_confirmed",
                         "first_global_page": pages[0] if pages else None,
                         "last_global_page": pages[-1] if pages else None,
                         "independent_badge_observations": group["observations"],
                         "single_frame_badge_observations": group["single_frame_observations"],
                         "complete_unique_vehicle_ids": sorted(group["vehicle_ids"])})
    last = report["pages"][-1] if report["pages"] else None
    stop_type = ("bounded_scope_complete" if report["status"] == "collected" else
                 "no_visible_progress" if report["reason"] == "no_visible_progress" else
                 "budget_stop" if "budget" in report["reason"] else
                 "cancelled" if "cancelled" in report["reason"] else "failure_stop")
    return {"coverage_summary": {"scope": "accepted_observed_range_only",
                "counts_are_frame_observations_including_bridges": True,
                "classes": coverage, "pending_observation_counts": pending,
                "independent_badge_readings": readings, "end_status": "not_proven"},
            "endpoint_candidates": {"placeholders": placeholders, "ocr_hints": hints,
                "status": "candidate_hint_observed" if placeholders or hints else "not_observed",
                "end_proof": False, "right_blank_area_not_measured": True},
            "stop_evidence": {"reason": report["reason"], "stop_type": stop_type,
                "end_status": "not_proven", "last_accepted_global_page": last["global_page_number"] if last else None,
                "last_accepted_confirmation_frames": [frame_ref(f) for f in last["confirmation_frames"]] if last else [],
                "candidate_pages": candidate_pages,
                "last_segment_frame_artifacts": [frame_ref(f) for f in parts[-1][0]["frame_artifacts"]] if parts else [],
                "last_transition": ({key: report["transitions"][-1][key] for key in
                    ("segment_number", "previous_global_page", "current_global_page", "accepted",
                     "motion_progress", "identity_gain_count", "reason", "shared_anchors")}
                    if report["transitions"] else None),
                "last_input": report["inputs"][-1] if report["inputs"] else None,
                "remaining_sampling_captures": report["limits"]["captures"] - report["capture_attempts"],
                "remaining_forward_attempts": report["limits"]["forward_attempts"] - len(report["inputs"]),
                "endpoint_certified": False}}


def run_raw_evidence(context, root, *, monotonic=time.monotonic, sleep=time.sleep,
                     identity=_agent_server_identity, qpc=_qpc,
                     reader_factory=WitnessReader, prepare=run_prepare_owned, raw_observer=None, deep_scan=None):
    """Witnessed list sampling. Optional side trips have separate receipts and never add swipes."""
    segments = 100
    if deep_scan is not None:
        from .garage_detail_scan import EXTRA_SEGMENTS, OUTER_SECONDS, PHASE_FRAMES, VISIT_LIMIT
        segments += EXTRA_SEGMENTS
    owner = _SegmentCoordinator(context, root, monotonic, segments=segments, raw_evidence=True)
    if deep_scan is not None:
        owner.deadline = owner.started + OUTER_SECONDS
        owner.observed_jobs = set()
    remaining = 300
    status, reason = "stopped", "not_started"
    try:
        owner.progress("chain.started")
        owner.controller_uuid = owner.read_controller_uuid()
        for number in range(1, segments+1):
            owner.progress("segment.started", segment_number=number, session_id=None,
                           capture_attempts=0, forward_attempts=0, native_job_id=None, submitted_at=None)
            owner.guard()
            part, _ = _run_collection(context, root, 4, monotonic=monotonic, sleep=sleep,
                identity=identity, qpc=qpc, reader_factory=reader_factory, prepare=prepare,
                _segment=_Segment(owner, number), _raw_evidence=True, _raw_observer=raw_observer,
                _deep=deep_scan, _remaining_swipes=remaining)
            if part.get("reason") == "user_garage_tail_proven":
                status, reason = "collected", part["reason"]
                break
            if deep_scan is not None and part["status"] == "collected":
                remaining -= len(part["inputs"])
                if remaining == 0:
                    status, reason = "collected", "raw_sampling_quota_reached"
                    break
                if part.get("detail_resample"):
                    continue
            if part["status"] != "collected" or len(part["pages"]) != 4:
                owner.exception = part.get("exception")
                status, reason = part["status"], part["reason"]
                break
        else:
            status, reason = "collected", "raw_sampling_quota_reached"
    except Exception as error:
        reason = str(error)
        owner.exception = {"type": type(error).__name__, "message": str(error),
                           "stage": owner.native_stage, "traceback": traceback.format_exc()}
    finally:
        owner.finish()
    if any(item["result"] == "cleanup_failed" for item in owner.cleanup):
        status, reason = "stopped", "source_cleanup_failed"
    positions, inputs, parts = [], [], []
    for part, path in owner.reports:
        positions.extend({"position_number": sample["global_page_number"],
            "local_position_number": sample["page_number"],
            "segment_number": sample["segment_number"],
            "frames": sample["confirmation_frames"], "raw_evidence_only": True,
            "physical_relation": "not_proven",
            "preceding_swipe_receipt": sample.get("preceding_swipe_receipt")}
            for sample in part["pages"])
        inputs.extend({**item, "segment_number": part["segment_number"]} for item in part["inputs"])
        parts.append({"segment_number": part["segment_number"], "status": part["status"],
            "reason": part["reason"], "summary": str(path),
            "summary_sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    if status != "collected" and positions:
        status = "partial"
    path = owner.folder / "summary.json"
    report = {"chain_id": owner.chain, "entry": owner.entry, "status": status, "reason": reason,
        "exception": owner.exception, "raw_evidence_only": True, "positions": positions,
        "position_sample_count": len(positions), "physical_relation": "not_proven",
        "bridge_confirmation": "not_proven", "end_status": "not_proven",
        "whole_inventory_complete": False, "inventory_written": False, "starts_race": False,
        "merged_candidates": [], "unresolved": [], "segments": parts, "inputs": inputs,
        "prepare_summary": str(owner.preparation[1]) if owner.preparation else None,
        "prepare_session_id": owner.preparation[0].get("session_id") if owner.preparation else None,
        "limits": {"outer_seconds_including_prepare": 900, "segment_seconds": 30,
            "segments": 100, "captures": 800, "captures_per_segment": 8,
            "capture_hard_limit_per_segment": 16, "forward_attempts": 300,
            "native_events_per_request_including_bootstrap": 64},
        "capture_attempts": sum(scope.get("capture_attempts", 0) for scope in owner.scopes),
        "handoffs": owner.handoffs, "source_cleanup": owner.cleanup,
        "source_cleanup_complete": not any(item["result"] == "cleanup_failed" for item in owner.cleanup),
        "output_dir": str(owner.folder), "elapsed_seconds": monotonic() - owner.started,
        "native_calls_hard_cancellable": False, "automatic_no_motion_stop": False}
    if deep_scan is not None:
        report["deep_scan"] = deep_scan.summary()
        report["limits"].update(outer_seconds_including_prepare=OUTER_SECONDS, segments=segments,
            detail_visits=VISIT_LIMIT, detail_captures_per_phase=PHASE_FRAMES,
            captures=2*(segments+300)+2*VISIT_LIMIT*PHASE_FRAMES)
    if reason == "user_garage_tail_proven":
        report.update(end_status="endpoint_proven", automatic_user_tail_stop=True,
                      user_endpoint_observation=owner.reports[-1][0]["user_endpoint_observation"])
    try:
        owner.progress("terminal", status=status, reason=reason, summary=str(path),
                       capture_attempts=report["capture_attempts"], forward_attempts=len(inputs))
    except Exception as error:
        report.update(status="partial" if positions else "stopped", reason="terminal_progress_write_failed")
        if report["exception"] is None:
            report["exception"] = {"type": type(error).__name__, "message": str(error),
                                   "stage": "terminal_progress"}
    report.update(progress_file=str(owner.progress_path), progress_write_error=owner.progress_error,
                  progress_terminal=owner.progress_record.get("terminal", False),
                  progress_writes=owner.progress_writes)
    _write_json(path, report)
    print(json.dumps({"event": owner.action, "status": report["status"], "reason": report["reason"],
                      "report_file": str(path)}, ensure_ascii=False), flush=True)
    return report, path


def run_segmented(context, root, *, monotonic=time.monotonic, sleep=time.sleep,
                  identity=_agent_server_identity, qpc=_qpc, reader_factory=WitnessReader,
                  prepare=run_prepare_owned):
    """Preserved public two-segment contract."""
    return _run_segment_chain(context, root, segments=2, monotonic=monotonic, sleep=sleep,
        identity=identity, qpc=qpc, reader_factory=reader_factory, prepare=prepare)


def run_coverage(context, root, *, monotonic=time.monotonic, sleep=time.sleep,
                 identity=_agent_server_identity, qpc=_qpc, reader_factory=WitnessReader,
                 prepare=run_prepare_owned, segments=8):
    """Default eight; fixed sixteen/thirty-two/ninety-six scopes. None certifies inventory."""
    if type(segments) is not int or segments not in (8, 16, 32, 96):
        raise ValueError("unsupported_coverage_scope")
    return _run_segment_chain(context, root, segments=segments, monotonic=monotonic, sleep=sleep,
        identity=identity, qpc=qpc, reader_factory=reader_factory, prepare=prepare)


def _run_segment_chain(context, root, *, segments, monotonic, sleep, identity, qpc,
                       reader_factory, prepare):
    owner = _SegmentCoordinator(context, root, monotonic, segments=segments)
    status, reason = "stopped", "not_started"
    try:
        owner.progress("chain.started")
        owner.controller_uuid = owner.read_controller_uuid()
        for number in range(1, segments + 1):
            owner.progress("segment.started", segment_number=number, session_id=None,
                           capture_attempts=0, forward_attempts=0, native_job_id=None, submitted_at=None)
            owner.guard()
            segment, _ = _run_collection(context, root, 4, monotonic=monotonic, sleep=sleep,
                identity=identity, qpc=qpc, reader_factory=reader_factory, prepare=prepare,
                _segment=_Segment(owner, number))
            if segment["status"] != "collected" or len(segment["pages"]) != 4:
                owner.exception = segment.get("exception")
                status, reason = segment["status"], segment["reason"]
                break
        else:
            status, reason = "collected", "segment_quota_reached"
    except Exception as error:
        reason = str(error)
        owner.exception = {"type": type(error).__name__, "message": str(error),
                           "stage": owner.native_stage, "traceback": traceback.format_exc()}
    finally:
        owner.finish()
    if any(item["result"] == "cleanup_failed" for item in owner.cleanup):
        status, reason = "stopped", "source_cleanup_failed"
    pages, merged, unresolved, inputs, transitions = [], {}, [], [], []
    for segment, _ in owner.reports:
        inputs.extend({**item, "segment_number": segment["segment_number"]} for item in segment["inputs"])
        for transition in segment["transitions"]:
            offset = segment["pages"][0]["global_page_number"] - 1 if segment["pages"] else 0
            transitions.append({**transition, "segment_number": segment["segment_number"],
                                "previous_global_page": transition["previous_page"] + offset,
                                "current_global_page": transition["current_page"] + offset})
        for accepted in segment["pages"]:
            pages.append(accepted)
            cards = complete_cards(accepted["observation"])
            provenance = {"global_page_number": accepted["global_page_number"],
                          "local_page_number": accepted["page_number"],
                          "segment_number": segment["segment_number"],
                          "session_id": segment["session_id"],
                          "confirmation_frames": accepted["confirmation_frames"]}
            for key, card in cards.items():
                merged.setdefault(key, []).append({**provenance, "card": card})
            unresolved.extend({**provenance, "card": card} for card in accepted["observation"]["cards"]
                              if (card.get("candidate") or {}).get("id") not in cards)
    distinct = len({page["global_page_number"] for page in pages})
    if status != "collected" and pages:
        status = "partial"
    report = {"chain_id": owner.chain, "entry": owner.entry, "status": status, "reason": reason,
              "exception": owner.exception,
              "end_status": "not_proven", "whole_inventory_complete": False,
              "inventory_written": False, "starts_race": False,
              "controller_uuid": owner.controller_uuid,
              "prepare_verified_owned_filter": bool(owner.preparation and owner.preparation[0].get("status") == "ready"),
              "on_evidence_source": "same_task_verified_session" if owner.preparation and
                  owner.preparation[0].get("status") == "ready" else None,
              "limits": {"outer_seconds_including_prepare": 30 * segments, "segment_seconds": 30,
                         "segments": segments, "captures": 16 * segments, "captures_per_segment": 16,
                         "native_events_per_request_including_bootstrap": 64,
                         "forward_attempts": 3 * segments, "distinct_views": 1 + 3 * segments},
              "segments": [{"segment_number": part["segment_number"], "session_id": part["session_id"],
                            "status": part["status"], "reason": part["reason"],
                            "summary": str(path), "summary_sha256": hashlib.sha256(path.read_bytes()).hexdigest()
                            if path.is_file() else None} for part, path in owner.reports],
              "pages": pages, "distinct_view_count": distinct, "bridge": owner.bridge, "bridges": owner.bridges,
              "inputs": inputs, "transitions": transitions,
              "capture_attempts": sum(scope.get("capture_attempts", 0) for scope in owner.scopes),
              "merged_candidates": [{"vehicle_id": key, "observations": merged[key], "inventory_truth": False}
                                     for key in sorted(merged)], "unresolved": unresolved,
              "handoffs": owner.handoffs, "source_cleanup": owner.cleanup,
              "source_cleanup_complete": not any(item["result"] == "cleanup_failed" for item in owner.cleanup),
              "elapsed_seconds": monotonic() - owner.started, "output_dir": str(owner.folder),
              "native_calls_hard_cancellable": False}
    # Diagnostic only: no reader of this file exists in the entry path.
    last = pages[-1] if pages else None
    live = bool(last) and status == "collected"
    if last:
        last_frames = last["confirmation_frames"]
        live = live and not any(item["submitted_at"] >= last_frames[-1]["captured_at"] for item in inputs)
    checkpoint = {"chain_id": owner.chain, "diagnostic_only": True, "runnable_resume": False,
                  "represents_current_live_position": live, "controller_uuid": owner.controller_uuid,
                  "segment_number": last["segment_number"] if last else None,
                  "global_page_number": last["global_page_number"] if last else None,
                  "last_accepted_anchors": [{"vehicle_id": key, "card": card["card"]} for key, card in
                                            complete_cards(last["observation"]).items()] if last else [],
                  "source_frames": last["confirmation_frames"] if last else [],
                  "segment_summaries": report["segments"],
                  "on_evidence_reference": str(owner.preparation[1]) if owner.preparation else None}
    _write_json(owner.folder / "checkpoint.json", checkpoint)
    path = owner.folder / "summary.json"
    try:
        owner.progress("terminal", status=status, reason=reason, summary=str(path),
                       capture_attempts=report["capture_attempts"], forward_attempts=len(inputs))
    except Exception as error:
        # Preserve the collection exception; a diagnostic failure is separately visible.
        report["status"] = "partial" if pages else "stopped"
        if report["exception"] is None:
            report["exception"] = {"type": type(error).__name__, "message": str(error),
                                   "stage": "terminal_progress", "traceback": traceback.format_exc()}
        report["reason"] = "terminal_progress_write_failed"
        status, reason = report["status"], report["reason"]
    if segments in (8, 16, 32, 96):
        report.update(_coverage_evidence(report, owner.reports))
    if segments in (16, 32, 96):
        report["cross_page_unresolved"] = derive_unresolved_links(owner.reports)
        report["cross_page_unresolved"]["counts"]["complete_unique_ids"] = len(report["merged_candidates"])
        report["endpoint_measurements"] = endpoint_measurements(report, owner.reports)
        report["endpoint_candidates"]["right_blank_area_not_measured"] = not any(
            row["measurement"]["rows"] for row in report["endpoint_measurements"]["right_boundary_measurements"])
    report.update(progress_file=str(owner.progress_path), progress_write_error=owner.progress_error,
                  progress_terminal=owner.progress_record.get("terminal", False),
                  progress_writes=owner.progress_writes)
    _write_json(path, report)
    print(json.dumps({"event": owner.action, "status": status, "reason": reason,
                      "report_file": str(path)}, ensure_ascii=False), flush=True)
    return report, path
