"""One own-job frozen frame; activation, images on disk and OCR stay with callers."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from .mfa_coordinate_seam_gate import validate_seam_snapshot

PLUGIN_SHA256 = "8f114c29585d4966ead4e3f74cb155779dc77007d0f52c64bf8e76c00e103b90"


@dataclass(frozen=True)
class FrozenCaptureResult:
    """Frozen field container; the validated image is the original BGR reference."""

    image: Any
    native_job_id: int
    capture_started_at: float
    captured_at: float
    gate: Any
    witness_provenance: Any


def capture_frozen_frame(*, state, plugin_dir, monotonic, sleep, guard,
                         diagnostics, native_error_reader, write_json):
    """Internal dependency seams do not grant source bypass or input permission.

    guard is called with no arguments; native_error_reader(plugin_dir, request,
    job_id) and write_json(path, value) retain their legacy failure propagation.
    """
    guard()
    started = monotonic()
    job = state["controller"].post_screencap()
    job_id = job.job_id
    if type(job_id) is not int or job_id <= 0:
        raise RuntimeError("invalid_capture_job_id")
    deadline = min(state["deadline"], started + 3.0)
    for _poll in range(152):
        guard()
        if monotonic() >= deadline:
            raise RuntimeError("capture_job_timeout;in_flight_call_not_cancelled")
        status = job.status
        if status.failed or (status.done and not status.succeeded):
            raise RuntimeError("capture_job_failed")
        if status.succeeded:
            break
        sleep(0.02)
    else:
        raise RuntimeError("capture_job_poll_budget_exhausted;in_flight_call_not_cancelled")
    captured = monotonic()
    guard()
    request = state["request"]
    expected = {key: request[key] for key in (
        "session_id", "request_id", "agent_pid", "controller_uuid",
        "after_qpc", "before_qpc", "qpc_frequency")}
    expected.update(ctrl_id=job_id, plugin_sha256=PLUGIN_SHA256,
                    capture_started_at=started, captured_at=captured)
    evidence = state["reader"].consume(expected=expected,
        agent_server_evidence=state["identity"], deadline=min(deadline, started + 1.0))
    guard()
    diagnostics.append({"native_job_id": job_id, "reader_kind": evidence["kind"],
                        "reader_reason": evidence["reason"]})
    if evidence["kind"] != "collected":
        native_error = native_error_reader(plugin_dir, request, job_id)
        if native_error is not None:
            diagnostics[-1]["native_error"] = native_error
        raise RuntimeError("frozen_frame:" + evidence["reason"]
                           + (";native_error:" + native_error["reason"] if native_error else ""))
    snapshot = evidence["snapshot"]
    gate = validate_seam_snapshot(snapshot)
    diagnostics[-1]["gate"] = gate
    if gate["kind"] != "matched":
        raise RuntimeError("seam_gate:" + gate["reason"])
    if snapshot["frame_id"] != job_id:
        raise RuntimeError("frozen_frame_job_mismatch")
    if "binding" not in state:
        guard()
        if monotonic() >= started + 1.0:
            raise RuntimeError("source_binding_bootstrap_timeout")
        request = state["request"]
        binding = {"session_id": request["session_id"],
                   "request_id": request["request_id"], "bootstrap_ctrl_id": job_id}
        witness = plugin_dir / "witness"
        temporary = witness / (request["request_id"] + ".binding.tmp")
        write_json(temporary, binding)
        os.replace(temporary, witness / f"source_binding.{request['request_id']}.json")
        state["binding"] = binding
        if monotonic() >= started + 1.0:
            raise RuntimeError("source_binding_bootstrap_timeout")
    return FrozenCaptureResult(
        image=snapshot["image"], native_job_id=job_id,
        capture_started_at=started, captured_at=captured,
        gate=gate, witness_provenance=evidence["provenance"])
