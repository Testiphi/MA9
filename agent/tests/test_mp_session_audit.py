import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from mp_session_audit import audit, review_progress, summarize


class SessionAuditTest(unittest.TestCase):
    def setUp(self):
        row = dict(round=1, status="completed", start_sent=True, entered=True, race_finished=True,
                   result_confirmed=True, settled=True, returned=True, result_evidence=["settlement_ocr"])
        self.session = dict(rounds=[row], status="completed", allow_start_race=True, completed_rounds=1,
                            max_rounds=1, stats=dict(session_id="sample", matches_completed=1))

    def test_missing_evidence_or_return_blocks_success(self):
        self.assertTrue(summarize(self.session)["reached_target"])
        for key in ("start_sent", "entered", "race_finished", "result_confirmed", "settled", "returned", "result_evidence"):
            out = summarize(dict(self.session, rounds=[dict(self.session["rounds"][0], **{key: []})]))
            self.assertFalse(out["reached_target"])
            self.assertFalse(out["consistent_counts"])

    def test_target_stop_has_to_follow_the_final_completed_start(self):
        target = dict(self.session, status="stopped_target_reached", stop_reason="里程碑已满")
        self.assertFalse(summarize(target)["reached_target"])
        target["rounds"][0]["stop_reason"] = target["stop_reason"]
        self.assertTrue(summarize(target)["reached_target"])
        for change in (dict(max_rounds=2), dict(stop_reason="其他"), dict(allow_start_race=False),
                       dict(rounds=[dict(target["rounds"][0], settled=False)]),
                       dict(rounds=[], completed_rounds=0)):
            self.assertFalse(summarize(dict(target, **change))["reached_target"])

    def test_visual_commands_and_missing_metrics(self):
        self.session["rounds"][0]["race_summary"] = dict(control_events=[
            [0,0,"RL",0,"F"], [900,0,"RR",0,"F"], [1800,0,"RL",0,"S"], [2900,0,"RL",0,"F"]])
        result = summarize(self.session)
        self.assertEqual(result["attempts"][0]["visual_route"],
                         dict(swipes=3, opposite_under_1600ms=1, opposite_under_3000ms=2))
        self.assertIsNone(result["averages_s"])
        self.assertIsNone(result["blue_tokens"]["spent"])

    def test_refuse_mixed_records(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp) / "sample"
            folder.mkdir()
            (folder / "summary.json").write_text(json.dumps(self.session))
            (folder / "rounds.jsonl").write_text("{}")
            with self.assertRaises(ValueError):
                audit(folder)

    def test_restart_review_requires_matching_committed_rounds_and_events(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp) / "sample"
            folder.mkdir()
            state = dict(version=1, session_id="sample", phase="preparing", target=10,
                         completed=1, starts=1, remaining=9, attempt=2, attempt_limit=16,
                         error_limit=3, consecutive_errors=0, start_attempted=False)
            events = [dict(event="begin", live=True, target=10),
                      dict(event="start_attempt", attempt=1), dict(event="start_sent", attempt=1)]
            (folder / "rounds.jsonl").write_text(json.dumps(self.session["rounds"][0]))

            def decide(**changes):
                (folder / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
                (folder / "progress.json").write_text(json.dumps(dict(state, **changes)))
                report = review_progress(folder)
                self.assertFalse(report["automatic_resume"])
                return report["decision"]

            self.assertEqual(decide(), "verify_identity")
            self.assertEqual(decide(phase="start_pending"), "check_race")
            self.assertEqual(decide(phase="blocked", reason="stopped"), "blocked")
            pending = dict(phase="blocked", starts=2, result_confirmed=True, returned=False)
            self.assertEqual(decide(**pending, reason="stopped_popup_guard"), "blocked")
            self.assertEqual(decide(**pending, reason="balance_decreased"), "blocked")
            self.assertEqual(decide(**pending, reason="settlement_timeout"), "check_return")
            self.assertEqual(decide(phase="recovering"), "review_recovery")
            self.assertEqual(decide(phase="settled", attempt=1, stop_reason="target"), "finished")
            for change in (dict(session_id="other"), dict(remaining=10), dict(starts=True)):
                with self.assertRaises(ValueError):
                    decide(**change)
            events.append(dict(event="start_attempt", attempt=2))
            self.assertEqual(decide(), "conflict")
            events.pop()
            (folder / "rounds.jsonl").write_text("")
            self.assertEqual(decide(), "conflict")
