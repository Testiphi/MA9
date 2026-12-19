"""Local replay harness. No Maa controller, callback traffic or existing scan writes."""
from __future__ import annotations

from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

from ma9_agent import global_garage_mfa_two_page as capture
from ma9_agent import user_garage_processing as saved
from ma9_agent.user_garage_tail import TailObserver
from test_mfa_coordinate_seam_gate import _snapshot


def prepared():
    return dict(status="ready", session_id="prepared", planner_terminal=dict(phase="ready"),
                d_confirm_frames=[1, 2], frames=[dict(frame_id=i, at_d_start=True, owned_filter="on")
                                               for i in (1, 2)])


class Replay:
    """Every fetched proxy supersedes its predecessor, as it does on the remote tasker."""
    def __init__(self, images):
        self.images = iter(images)
        self.stopping = False
        self.time = 1.
        self.serial = self.generation = 0
        self.history = []
        self.uuid = "offline-controller"
        self.fail = None
        self.stop_at = None
        self.observer = TailObserver()

    @property
    def controller(self):
        self.generation += 1
        generation = self.generation

        def check():
            if generation != self.generation:
                raise AssertionError("expired controller")

        def post(op, *args):
            check()
            if self.stopping:
                raise AssertionError("input after Stop")
            self.serial += 1
            self.history.append((op, args))
            if self.stop_at == self.serial:
                self.stopping = True
            return SimpleNamespace(job_id=self.serial)

        def job(n):
            check()
            return SimpleNamespace(status=SimpleNamespace(failed=n == self.fail, done=True,
                                                         succeeded=n != self.fail))

        return SimpleNamespace(uuid=self.uuid, post_click=lambda *p: post("click", *p),
                               post_screencap=lambda: post("capture"), post_swipe=lambda *p: post("swipe", *p),
                               _gen_ctrl_job=job)

    def clock(self):
        self.time += .0001
        return self.time

    def wait(self, seconds):
        self.time += seconds

    def consume(self, *, expected, **kwargs):
        frame = next(self.images)
        snapshot = _snapshot()
        snapshot.update(session_id=expected["session_id"], image=frame, frame_id=expected["ctrl_id"],
                        capture_started_at=expected["capture_started_at"], captured_at=expected["captured_at"])
        return dict(kind="collected", snapshot=snapshot, provenance=dict(frame_sha256=sha256(frame).hexdigest()))

    def collect(self, root, deep=None):
        def prepare(context, directory):
            path = Path(directory) / "debug/global_garage_prepare/test/summary.json"
            saved.write(path, prepared())
            return prepared(), path
        with redirect_stdout(StringIO()):
            return capture.run_raw_evidence(SimpleNamespace(tasker=self), root, monotonic=self.clock,
                sleep=self.wait, identity=lambda: {}, qpc=lambda: (100, 1000000),
                reader_factory=lambda *a, **kw: self, prepare=prepare, raw_observer=self.observer,
                deep_scan=deep)
