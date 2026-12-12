import sys
import unittest
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ma9_agent import user_garage_processing as garage


class ResumeTest(unittest.TestCase):
    def setUp(self):
        self.session = {"scan_end": "automatic_tail"}
        frames = [dict(session_id=str(i // 4), request_id="request", frame_id=i, native_job_id=10+i,
                       capture_started_at=i, captured_at=i+.1) for i in range(6)]
        receipts = [dict(native_job_id=20+i, submitted_at=i+1.2, completed_at=i+1.8,
                         result="succeeded") for i in (0, 2)]
        actions = [dict(receipt=r, before_frames=frames[i:i+2], after_frames=frames[i+2:i+4],
                        motion={"passed": True}) for i, r in zip((0, 2), receipts)]
        self.data = dict(frames=deepcopy(frames), inputs=[dict(r, operation="post_swipe") for r in receipts],
                         cleanup_complete=True, automatic_user_tail_stop=True,
                         original_raw_reason="user_garage_tail_proven",
                         user_endpoint_observation=dict(confirmed=True, source_frames=frames[-2:],
                                                        successful_no_progress_actions=actions))

    def test_cross_segment_tail(self):
        self.assertTrue(garage.verify_automatic_tail(self.session, self.data)["confirmed"])

    def test_reject_prefix_even_with_endpoint(self):
        for end in ("failure", "cancelled", "running", "quota_reached", "user_confirmed_end"):
            with self.subTest(end=end), self.assertRaises(ValueError):
                garage.verify_automatic_tail({"scan_end": end}, self.data)

    def test_reject_unbound_tail(self):
        for change in (lambda m: m["inputs"].reverse(),
                       lambda m: m["inputs"][0].update(result="timeout"),
                       lambda m: m["frames"][3].update(session_id="foreign"),
                       lambda m: m["frames"][3].update(capture_started_at=1),
                       lambda m: m.update(cleanup_complete=False),
                       lambda m: m["user_endpoint_observation"]["successful_no_progress_actions"][1].update(before_frames=[]),
                       lambda m: m["user_endpoint_observation"].update(source_frames=[])):
            data = deepcopy(self.data)
            change(data)
            with self.assertRaises(ValueError):
                garage.verify_automatic_tail(self.session, data)

    def test_stop_before_manifest_io(self):
        with self.assertRaisesRegex(RuntimeError, "processing_cancelled"):
            garage.source_manifest(".", {}, stopping=lambda: True)
