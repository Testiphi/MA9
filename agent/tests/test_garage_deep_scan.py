"""Opt-in scope, witness receipts and action safety for in-route star checks."""
from __future__ import annotations

from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from garage_scan_fixture import Replay, prepared
from ma9_agent import garage_detail_scan as scan, garage_detail_screen as screen
from ma9_agent import user_garage_mfa as mfa, user_garage_processing as saved
from ma9_agent import garage_detail_evidence as evidence
from ma9_agent import global_garage_mfa_two_page as capture
from ma9_agent import player_workflow
from ma9_agent.vehicle_screen import normalize
from test_garage_recorded_labels import ROOT, saved_frame


class ModeTest(unittest.TestCase):
    def test_old_options_cannot_grant_access(self):
        self.assertFalse(mfa.deep_enabled(object()))
        for value, expected in ((None, False), ({}, False), ({"attach": {}}, False),
                                ({"attach": {"deep_scan": False}}, False),
                                ({"attach": {"deep_scan": True}}, True)):
            ctx = SimpleNamespace(get_node_data=lambda key: value if key == "用户车库_扫描方式" else None)
            self.assertIs(mfa.deep_enabled(ctx), expected)
        for bad in (0, 1, "true", None, [], {}):
            with self.assertRaises(ValueError):
                mfa.deep_enabled(SimpleNamespace(get_node_data=lambda _: {"attach": {"deep_scan": bad}}))
        with self.assertRaises(ValueError):
            mfa.deep_enabled(SimpleNamespace(get_node_data=lambda _: {"attach": {"deep_scan": True, "bad": 1}}))
        for export in (False, True):
            with self.assertRaises(ValueError):
                mfa.parameters(SimpleNamespace(custom_action_param='{"account_label":"a","deep_scan":true}'), export)

    def test_approved_messages(self):
        self.assertEqual(mfa.DETAIL_MESSAGES, {"checking": "正在核对被遮挡车辆的星级",
                                               scan.LIMIT: "已达到详情补读上限，继续扫描车辆列表"})
        for reason, text in ((scan.DETAIL, "未能确认车辆详情，已停止扫描"),
                             (scan.RETURN, "未能确认已返回原车库位置，已停止扫描"),
                             (scan.GUARD, "发现弹窗、消费风险或余额异常，已停止扫描")):
            self.assertEqual(player_workflow.stop_message(reason), ("出现异常", text))
        self.assertNotIn(scan.LIMIT, player_workflow.STOP_MESSAGES)

    def test_fast_never_constructs_visits_and_stop_reasons_are_translated(self):
        for enabled in (False, True):
            with TemporaryDirectory() as temp, ExitStack() as stack:
                ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False),
                                      get_node_data=lambda _: {"attach": {"deep_scan": enabled}})
                stack.enter_context(patch.object(mfa, "coverage_package_root", return_value=Path(temp)))
                stack.enter_context(patch("ma9_agent.navigation.recover_navigation", return_value=True))
                deep = stack.enter_context(patch.object(scan, "DeepScan"))
                run = stack.enter_context(patch.object(mfa, "run_raw_evidence", return_value=({}, "path")))
                gui = stack.enter_context(patch.object(mfa, "gui_message"))
                def record(root, folder, session, path):
                    session.update(scan_end="failure", original_raw_reason=scan.GUARD)
                stack.enter_context(patch.object(saved, "record_capture", side_effect=record))
                self.assertFalse(mfa.UserGarageScan().run(ctx, SimpleNamespace(custom_action_param='{"account_label":"A"}')))
                self.assertEqual(deep.call_count, int(enabled))
                self.assertEqual("deep_scan" in run.call_args.kwargs, enabled)
                if enabled:
                    gui.assert_called_once_with(ctx, "[出现异常] 发现弹窗、消费风险或余额异常，已停止扫描")


def frame(code):
    image = np.zeros((720, 1280, 3), np.uint8)
    image[0, 0, 0] = code
    return image


def code(f):
    return int(f[0, 0, 0])


class DriverTest(unittest.TestCase):
    """Controller actions and receipts are genuine driver decisions on synthetic observations."""
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(TemporaryDirectory()))
        self.folder, self.session = saved.new_session(self.tmp, "fixture")
        self.session["scan_mode"] = "deep"
        self.signals = []
        self.driver = scan.DeepScan(ROOT, self.session, lambda im, roi: [code(im)], self.signals.append)
        self.box, self.other = [103, 225, 399, 198], [103, 441, 399, 199]
        self.target = dict(vehicle_id="car", grade="D", score=[1300, 1516], title="Praga R1",
                           cap=4, cover="countdown")
        self.driver.catalog = [dict(id="car", title="Praga R1", **{"class": "D"})]
        self.stack.enter_context(patch.object(capture, "classify_page",
            side_effect=lambda im: {"page": "garage_list" if code(im) in (1, 4, 5, 8, 9) else "unknown"}))
        # 1 list, 2/3 detail, 4 new list, 5 wrong slot, 6 danger, 7 other mode,
        # 8 balance changed, 9 list danger, 10/11 conflicting stars.
        def read_detail(f, *args):
            if code(f) not in (2, 3, 10, 11):
                return None
            return dict(name=["praga", "r1"], stars=[2 if code(f) == 10 else 3, 4],
                        score=self.target["score"], grade="D")
        self.stack.enter_context(patch.multiple(screen,
            slots=lambda f: [self.box, self.other],
            candidates=lambda f, boxes, seen: [self.box] if code(f) != 4 and not seen else [],
            artwork=lambda f, b: 1, neighbor=lambda *a: self.other,
            matched_slot=lambda a, b, box, boxes: None if code(b) == 5 else box,
            same_slot=lambda *a: True, read_list=lambda *a: [1],
            list_target=lambda *a: self.target, read_detail=read_detail,
            list_layout=lambda f, rows: code(f) in (1, 4, 5, 8, 9),
            guard_wallet=lambda f, *a: None if code(f) in (6, 9) else (3, 4 if code(f) == 8 else 5)))
        self.stack.enter_context(patch.object(scan, "VISIT_LIMIT", 1))

    def run_case(self, codes, *, stop_at=None, fail=None, deep=True):
        self.io = Replay(map(frame, codes))
        self.io.stop_at, self.io.fail = stop_at, fail
        result, path = self.io.collect(self.tmp, self.driver if deep else None)
        self.clicks = [x for kind, x in self.io.history if kind == "click"]
        self.swipes = [x for kind, x in self.io.history if kind == "swipe"]
        self.parts = [saved.load(s["summary"]) for s in result["segments"]]
        self.assertTrue(result["source_cleanup_complete"])
        if deep:
            saved.record_capture(self.tmp, self.folder, self.session, path)
        return result

    def test_opt_in_fresh_return_and_cap_with_no_phantom_swipe(self):
        result = self.run_case([1, 1, 2, 3, 5, 1, 1, 1, 1, 4, 4], stop_at=15)
        self.assertTrue(result["reason"].startswith("cancelled;"))
        self.assertEqual(self.signals, ["checking", scan.LIMIT])
        self.assertEqual(self.clicks, [(241, 338), screen.BACK])
        self.assertEqual(len(self.swipes), 2)
        self.assertEqual(self.io.history[9:12], [("capture", ()), ("capture", ()), ("swipe", self.swipes[0])])
        self.assertEqual([len(p["frame_artifacts"]) for p in self.parts], [2, 4])
        self.assertEqual(len(self.parts[0]["detail_frames"]), 5)
        self.assertEqual(self.parts[0]["detail_visit"]["result"], "confirmed")
        manifest = saved.prepare_processing(self.tmp, self.folder, self.session, mode="saved_prefix")
        self.assertEqual(len(manifest["detail_visits"]), 1)
        self.assertEqual(manifest["detail_visits"][0]["detail"], [4, 5])
        self.assertEqual([f["native_job_id"] for f in manifest["frames"]], [1, 2, 10, 11, 13, 14])

    def test_fast_never_attempts_open(self):
        result = self.run_case([1, 1, 1, 1], stop_at=6, deep=False)
        self.assertNotIn("deep_scan", result)
        self.assertEqual(result["limits"]["captures"], 800)
        self.assertEqual(self.clicks, [])
        self.assertEqual(self.signals, [])

    def test_guard_before_open_never_swipes(self):
        result = self.run_case([9, 9, 9, 9])
        self.assertEqual(result["reason"], scan.GUARD)
        self.assertEqual(self.clicks + self.swipes, [])

    def test_list_risk_rest_recheck_and_two_fresh_clean_detail_frames(self):
        result = self.run_case([9, 9, 1, 1, 2, 6, 2, 3, 1, 1, 1, 1], stop_at=15)
        self.assertTrue(result["reason"].startswith("cancelled;"))
        self.assertEqual(self.parts[0]["detail_recheck"], "guard")
        self.assertEqual(self.parts[1]["detail_visit"]["detail"], [8, 9])
        self.assertEqual(self.clicks, [(241, 338), screen.BACK])

    def test_persistent_risk_on_detail_never_grants_back(self):
        result = self.run_case([1, 1]+[6]*5)
        self.assertEqual(result["reason"], scan.GUARD)
        self.assertEqual(self.clicks, [(241, 338)])
        self.assertFalse(self.swipes)

    def test_new_amount_must_not_become_baseline_after_recheck(self):
        result = self.run_case([1, 8, 8, 8])
        self.assertEqual(result["reason"], scan.GUARD)
        self.assertEqual(self.clicks + self.swipes, [])

    def test_title_can_span_four_jobs_but_cannot_bridge_a_guard(self):
        model = "chargersrthellcatredeyewidebody"
        title = "Dodge Charger SRT Hellcat Redeye Widebody"
        target = dict(vehicle_id="id", title=title)
        catalog = [dict(id="id", title=title)]
        def trace(*starts):
            return [dict(name=["dodge", model[i:i+13]]) for i in starts]
        self.assertEqual(screen.title_frames(trace(0, 6, 12, 18), target, catalog), 4)
        self.assertEqual(screen.title_frames(trace(0, 6, 18), target, catalog), 0)
        self.assertEqual(screen.title_frames(trace(6, 12, 18), target, catalog), 0)
        self.assertEqual(screen.title_frames(trace(0, 12, 6, 18), target, catalog), 0)
        wrong = trace(0, 6, 12, 18)
        wrong[1]["name"][1] += "x"
        self.assertEqual(screen.title_frames(wrong, target, catalog), 0)
        self.assertEqual(screen.title_frames(trace(0, 6, 12, 18), target,
                         [*catalog, dict(id="other", title=title)]), 0)

    def test_single_visit_per_segment_then_fresh_pair_for_another_car(self):
        self.stack.enter_context(patch.object(scan, "VISIT_LIMIT", 2))
        self.stack.enter_context(patch.object(screen, "candidates",
            side_effect=lambda image, boxes, seen: boxes[len(seen):len(seen)+1]))
        self.stack.enter_context(patch.object(screen, "neighbor",
            side_effect=lambda a, b, box, *args: self.other if box == self.box else self.box))
        self.stack.enter_context(patch.object(screen, "list_target",
            side_effect=lambda a, cards, box, *rest: self.target if box == self.box else
                                      dict(self.target, vehicle_id="next", title="Other")))
        self.stack.enter_context(patch.object(screen, "title_frames", return_value=2))
        result = self.run_case([1, 1, 2, 3, 1, 1]*2+[1, 1], stop_at=19)
        self.assertEqual(self.clicks, [(241, 338), screen.BACK, (241, 554), screen.BACK])
        self.assertEqual(result["deep_scan"]["attempted"], 2)
        self.assertEqual(self.signals, ["checking", scan.LIMIT])
        self.assertEqual(len(self.swipes), 1)
        manifest = saved.prepare_processing(self.tmp, self.folder, self.session, mode="saved_prefix")
        self.assertEqual([v["before"] for v in manifest["detail_visits"]], [[1, 2], [9, 10]])

    def test_wrong_mode_never_grants_back(self):
        result = self.run_case([1, 1]+[7]*5)
        self.assertEqual(result["reason"], scan.DETAIL)
        self.assertEqual(self.clicks, [(241, 338)])
        self.assertFalse(self.swipes)

    def test_same_detail_image_is_not_two_observations(self):
        self.assertEqual(self.run_case([1, 1]+[2]*5)["reason"], scan.DETAIL)
        self.assertEqual(self.clicks, [(241, 338)])

    def test_conflicting_readings_once_do_not_promote_or_estimate(self):
        self.run_case([1, 1, 10, 2, 3, 1, 1, 1, 1], stop_at=12)
        self.assertEqual(self.parts[0]["detail_visit"]["result"], "stars_unverified")
        self.assertEqual(self.clicks, [(241, 338), screen.BACK])

    def test_moved_on_return(self):
        self.assertEqual(self.run_case([1, 1, 2, 3]+[5]*5)["reason"], scan.RETURN)
        self.assertEqual(self.clicks, [(241, 338), screen.BACK])
        self.assertFalse(self.swipes)

    def test_moved_between_return_and_next_request(self):
        self.assertEqual(self.run_case([1, 1, 2, 3, 1, 1, 5, 5])["reason"], scan.RETURN)
        self.assertFalse(self.swipes)

    def test_changed_balance_cannot_resume(self):
        self.assertEqual(self.run_case([1, 1, 2, 3]+[8]*5)["reason"], scan.GUARD)
        self.assertFalse(self.swipes)

    def test_new_segment_checks_balance_even_if_limit_just_reached(self):
        self.assertEqual(self.run_case([1, 1, 2, 3, 1, 1]+[8]*4)["reason"], scan.GUARD)
        self.assertFalse(self.swipes)

    def test_no_drift_during_stationary_recheck_after_return(self):
        result = self.run_case([1, 1, 2, 3, 1, 1, 9, 9, 5, 5])
        self.assertEqual(result["reason"], scan.RETURN)
        self.assertFalse(self.swipes)

    def test_stop_in_detail_no_back_no_swipe(self):
        result = self.run_case([1, 1, 2, 3], stop_at=5)
        self.assertEqual(len(self.io.history), 5)
        self.assertEqual(self.clicks, [(241, 338)])
        self.assertTrue(result["reason"].startswith("cancelled;"))
        prefix = saved.prepare_processing(self.tmp, self.folder, self.session, mode="saved_prefix")
        self.assertEqual(len(prefix["frames"]), 2)
        self.assertEqual(prefix["detail_visits"][0]["result"], "incomplete")

    def test_stop_during_ocr(self):
        def stop(*args):
            self.io.stopping = True
            return []
        self.driver.recognize = stop
        result = self.run_case([1, 1])
        self.assertTrue(result["reason"].startswith("cancelled;"))
        self.assertFalse(self.clicks or self.swipes)

    def during_write(self, stage, action):
        original = capture._SegmentCoordinator.progress
        def record(owner, current, **kwargs):
            original(owner, current, **kwargs)
            if current == stage:
                action(self.io)
        self.stack.enter_context(patch.object(capture._SegmentCoordinator, "progress", record))

    def test_stop_during_capture_progress_cannot_submit_a_new_job(self):
        self.during_write("capture.post_screencap", lambda io: setattr(io, "stopping", True))
        result = self.run_case([4, 4])
        self.assertTrue(result["reason"].startswith("cancelled;"))
        self.assertEqual(self.io.history, [])

    def test_stop_during_swipe_progress_cannot_submit_or_record_a_swipe(self):
        self.during_write("swipe.post_swipe", lambda io: setattr(io, "stopping", True))
        result = self.run_case([4, 4])
        self.assertTrue(result["reason"].startswith("cancelled;"))
        self.assertEqual(self.io.history, [("capture", ()), ("capture", ())])
        self.assertFalse(self.parts[0]["inputs"])

    def test_slow_progress_write_invalidates_list_pair_before_swipe(self):
        self.during_write("swipe.post_swipe", lambda io: io.wait(3.1))
        self.assertEqual(self.run_case([4, 4])["reason"], "pre_swipe_frame_stale")
        self.assertFalse(self.swipes or self.parts[0]["inputs"])

    def test_expired_list_never_taps_or_swipes(self):
        def delay(*args):
            self.io.time += 3.1
            return []
        self.driver.recognize = delay
        self.assertEqual(self.run_case([1]*4)["reason"], scan.DETAIL)
        self.assertFalse(self.clicks or self.swipes)

    def test_click_receipt_failure_never_repeats(self):
        self.assertEqual(self.run_case([1, 1], fail=3)["reason"], scan.DETAIL)
        self.assertEqual(self.clicks, [(241, 338)])
        self.assertEqual(self.parts[0]["detail_inputs"][0]["result"], "failed_or_indeterminate")
        self.assertFalse(self.swipes)
        prefix = saved.prepare_processing(self.tmp, self.folder, self.session, mode="saved_prefix")
        self.assertEqual(prefix["unknown_input_count"], 1)
        self.assertEqual(len(prefix["frames"]), 2)

    def test_failed_return_receipt_cannot_authorize_new_capture_or_retry(self):
        self.assertEqual(self.run_case([1, 1, 2, 3], fail=6)["reason"], scan.RETURN)
        self.assertEqual(len(self.io.history), 6)
        self.assertEqual(self.clicks, [(241, 338), screen.BACK])
        self.assertFalse(self.swipes)

    def test_cannot_rebind_account_request_job_receipt_or_png(self):
        result = self.run_case([1, 1, 2, 3, 1, 1, 1, 1], stop_at=11)
        with self.assertRaises(ValueError):
            saved.source_manifest(self.tmp, dict(self.session, account_label="other"))
        with self.assertRaises(ValueError):
            saved.source_manifest(self.tmp, dict(self.session, scan_id="0"*32))
        directory = Path(result["segments"][0]["summary"]).parent
        manifest = saved.source_manifest(self.tmp, self.session)
        before = manifest["frames"][:2]
        for change in (lambda p: p["detail_frames"][0].update(request_id="foreign"),
                       lambda p: p["detail_frames"][0].update(native_job_id=1),
                       lambda p: p["detail_inputs"][1].update(parameters=[900, 355]),
                       lambda p: p["detail_inputs"][0].update(submitted_at=0),
                       lambda p: p["detail_visit"].update(detail=[5, 4]),
                       lambda p: p["detail_frames"][0].update(png="../summary.json")):
            part = deepcopy(self.parts[0])
            change(part)
            with self.assertRaises(ValueError):
                evidence.segment_visit(part, directory, before, {1, 2}, [], lambda: False)
        Path(manifest["detail_visits"][0]["detail_sources"][0]["image"]).write_bytes(b"invalid")
        with self.assertRaises(ValueError):
            saved.source_manifest(self.tmp, self.session)
