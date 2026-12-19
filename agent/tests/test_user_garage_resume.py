import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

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

    def test_detail_visit_cannot_bridge_end_confirmation(self):
        self.data["detail_inputs"] = [dict(result="succeeded", completed_at=2.5)]
        with self.assertRaises(ValueError):
            garage.verify_automatic_tail(self.session, self.data)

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

    def test_reimport_verifies_every_receipt_back_to_original_capture(self):
        with TemporaryDirectory() as tmp:
            origin, prior, current = (Path(tmp).resolve() / k for k in ("origin", "prior", "current"))
            original = dict(account_label="local", scan_id="a" * 32, source_chain_id="b" * 32,
                            source_summary="summary.json", source_summary_sha256="c" * 64)

            def register(root, source):
                path = root / "output/user-garage" / original["scan_id"] / "scan-session.json"
                garage.write(path, source)
                receipt = dict(source_root=str(root), session_path=str(path), session_sha256=garage.sha(path),
                               source_scan_id=original["scan_id"], account_label=original["account_label"])
                return dict(original, imported_source=receipt)

            previous = register(origin, original)
            newest = register(prior, previous)
            self.assertEqual(garage._capture_root(current, newest, lambda: False),
                             (origin, [dict(path=r["session_path"], sha256=r["session_sha256"])
                                       for r in (newest["imported_source"], previous["imported_source"])]))
            stops = iter((False, True))
            with self.assertRaisesRegex(RuntimeError, "processing_cancelled"):
                garage._capture_root(current, newest, lambda: next(stops))

            wrong = Path(previous["imported_source"]["session_path"]).with_name("unrelated.json")
            garage.write(wrong, original)
            for change in (dict(source_root=str(current)), dict(source_root="."), dict(session_path=str(wrong)),
                           dict(account_label="other"), dict(source_scan_id="d" * 32), dict(session_sha256="")):
                receipt = dict(previous["imported_source"], **change)
                imported = register(prior, dict(previous, imported_source=receipt))
                with self.subTest(change=change), self.assertRaises(ValueError):
                    garage._capture_root(current, imported, lambda: False)

            newest = register(prior, previous)
            register(origin, dict(original, changed=True))
            with self.assertRaisesRegex(ValueError, "receipt changed"):
                garage._capture_root(current, newest, lambda: False)
            for changed in (dict(original, source_chain_id="different"), dict(original, account_label="other"), []):
                newest = register(prior, register(origin, changed))
                with self.assertRaisesRegex(ValueError, "receipt changed"):
                    garage._capture_root(current, newest, lambda: False)

    def test_stop_before_manifest_io(self):
        with self.assertRaisesRegex(RuntimeError, "processing_cancelled"):
            garage.source_manifest(".", {}, stopping=lambda: True)
