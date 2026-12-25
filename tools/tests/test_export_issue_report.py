from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from tools.export_issue_report import build_issue_report, format_markdown, sanitize_text


class ExportIssueReportTests(unittest.TestCase):
    def test_scrubs_paths_urls_uids_serials_balances_and_journal_words(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dbg = root / "debug"
            eng = dbg / "engine"
            eng.mkdir(parents=True)
            (root / "baseline_manifest.json").write_text(
                json.dumps({"version": "v1.0.0-test", "package_kind": "portable"}),
                encoding="utf-8",
            )
            (dbg / "player-stop.json").write_text(
                json.dumps({
                    "task": "classic",
                    "stage": "detail",
                    "reason": r"停在 C:\Users\AliceSecret\Desktop\MA9 uid=99887766 serial HA29ERJX https://hooks.example.com/secret123",
                    "webhook_url": "https://hooks.example.com/secret123",
                    "blue_tokens": 41643,
                    "coins": 28202058,
                }),
                encoding="utf-8",
            )
            (eng / "board.json").write_text(
                json.dumps({"jobs": {"classic": {"rounds": 12, "faults": 1, "empties": 0, "reason": "", "parked_until": 0.0}}}),
                encoding="utf-8",
            )
            (eng / "starts.jsonl").write_text(
                json.dumps({"id": 1, "phase": "booked", "facts": {"before": [41643, 28202058], "drops": []}}) + "\n",
                encoding="utf-8",
            )
            (eng / "journal.jsonl").write_text(
                json.dumps({
                    "at": 100.0,
                    "event": "page",
                    "page": "lobby",
                    "risk": "CLEAR",
                    "words": ["玩家私密昵称", "41,643+"],
                    "address": "192.168.1.55:5555",
                }) + "\n",
                encoding="utf-8",
            )
            (dbg / "ma9-events.log").write_text(
                "[MA9][MPR-001] 'checkpoint' addr=127.0.0.1:16384 remote=10.0.0.8:5555 path=C:\\Users\\AliceSecret\\a.json\n",
                encoding="utf-8",
            )
            (dbg / "mp_unmatched_tracks.jsonl").write_text(
                json.dumps({"city": "冰火岛", "track": "新测试赛道"}) + "\n",
                encoding="utf-8",
            )
            v3 = dbg / "training_tapes/batches-v3"
            v3.mkdir(parents=True)
            with zipfile.ZipFile(v3 / "ma9-v3-sample.zip", "w") as zf:
                zf.writestr(
                    "race1.json",
                    json.dumps({
                        "meta": {
                            "complete": True,
                            "track": {"city": "神山垭口", "track": "山崩"},
                            "race": {"strategy_sha256_12": "b426b085642d", "fired_actions": 14, "fallback_takeover_triggered": False},
                            "result": {"finish_rank": 1, "race_time": "00:31:450"},
                            "before": [41643, 28202058],
                        }
                    }),
                )

            report = build_issue_report(root, include_track_telemetry=True)
            md = format_markdown(report)

            for leaked in ("AliceSecret", "99887766", "HA29ERJX", "hooks.example.com", "41643", "28202058", "玩家私密昵称", "192.168.1.55", "10.0.0.8"):
                self.assertNotIn(leaked, md)
            self.assertIn("<LOOPBACK_ADB>", md)
            self.assertIn("v1.0.0-test", md)
            self.assertIn("冰火岛 / 新测试赛道", md)
            self.assertIn("神山垭口/山崩@b426b085642d", md)
            self.assertEqual(report["engine"]["ledger"]["zero_balance_drops"], True)

    def test_preserves_safe_engine_tokens(self) -> None:
        text = sanitize_text("risk=CLEAR effect=START_RACE addr=127.0.0.1:16384")
        self.assertIn("CLEAR", text)
        self.assertIn("START_RACE", text)
        self.assertIn("<LOOPBACK_ADB>", text)


if __name__ == "__main__":
    unittest.main()
