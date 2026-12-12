import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from mp_session_audit import audit, summarize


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
