"""Exercise real season constructors, including the inherited driving path."""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from ma9_agent.android_host import AndroidHostSession, _ticket_settlement
from ma9_agent.android_season import _AndroidSpecial, _AndroidRampage
from ma9_agent.daily_loot import Loot
from ma9_agent.engine.ledger import StartLedger

ROOT = Path(__file__).resolve().parents[2]


class SeasonStageTests(TestCase):
    def test_inherited_diagnostics_never_mask_a_season_stage_reader(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            host = AndroidHostSession(ROOT, folder, capture_fn=Mock(), ocr_fn=Mock(), tap_fn=Mock())
            for cls, kind in ((_AndroidSpecial, "special"), (_AndroidRampage, "rampage")):
                with self.subTest(kind=kind):
                    args = NS(event="hunt", kind=kind, mode="race", rounds=1, refill=False)
                    session = cls(host.context, folder, folder, args,
                                  ledger=StartLedger(folder / "starts.jsonl", time.time),
                                  verify=_ticket_settlement)
                    session.level, session.stage_price = 1, 2
                    session.stable = Mock(return_value=(500, 10000))
                    session.current_tickets = Mock(return_value=0)
                    with patch.object(cls, "stage", return_value=1):
                        self.assertEqual(session.snapshot().title, session.event_code + "-1")
                        session.start_race = Mock()
                        session.bind_map = Mock(return_value=None)
                        session.bound_map, session.schedule_match = {}, None
                        session.read, session.check, session.record = Mock(), Mock(), Mock()
                        outcome = Mock(status="unconfirmed", stop_reason="no_result")
                        with patch("ma9_agent.td_race_adapter.run_td_strategy_race", return_value=outcome), \
                                patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                            self.assertFalse(session.drive(None))
                        self.assertEqual(session.snapshot().title, session.event_code + "-1")
                    self.assertTrue(callable(session.stage))
            self.assertEqual(Loot(host.context, folder, folder).stage, "navigation")
