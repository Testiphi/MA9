"""P0-3.4 continue-playing, exit-confirm ('再玩一会'), no-more-rewards routing, and UTC+8 midnight silence."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
import unittest

import numpy as np

from engine_kit import Rig, Screen, VirtualClock, spec
from test_engine_pages import CATALOG
from ma9_agent.engine import ledger as L
from ma9_agent.engine.campaign import Campaign, Plan
from ma9_agent.engine.chart import Budget, Chart, Engine, Go, Interrupt, Press, State
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.gateway import Effect, Gateway, Verdict, _HAZARD_LABEL
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mp_flow import Goal, MultiplayerJob, Round
from ma9_agent.engine.observer import Observer
from ma9_agent.engine.overlay_pages import handle_notice
from ma9_agent.engine.recovery import CHINA, game_day, midnight_wait_seconds

F = frozenset
JST = timezone(timedelta(hours=9))


def _row(text, x, y, w=140, h=38, conf=0.99):
    return {"text": text, "confidence": conf, "box": [x, y, w, h]}


class SessionPopupsAndMidnightTests(unittest.TestCase):
    def _press_gateway(self, frame, rows, control="关闭", effect=Effect.DISMISS):
        clock = VirtualClock()
        temp = Rig([])
        self.addCleanup(temp.close)
        ledger = StartLedger(temp.folder / "starts.jsonl", clock.wall)
        taps = []
        obs = Observer(lambda: (clock.sleep(0.2), frame)[1], lambda _f: list(rows), CATALOG, clock, lambda: False)
        gw = Gateway(obs, lambda x, y: (taps.append((x, y)), True)[1], ledger)
        gw.look(force_ocr=True)
        return gw.press(control, effect), taps

    def test_exit_confirmation_picks_stay_in_game_only_and_never_quits(self):
        frame = np.full((720, 1280, 3), 24, dtype=np.uint8)
        for stay in ("再玩一会", "再玩一会儿"):
            rows = (
                _row("确定退出游戏吗？", 500, 290, 260, 38),
                _row("退出游戏", 400, 490, 140, 44),
                _row(stay, 740, 490, 140, 44),
            )
            seen = CATALOG.read(Observation(1, 0.0, frame, rows))
            self.assertEqual(seen.page, "notice", (stay, seen.note))
            self.assertEqual(seen.facts.get("kind"), "exit_confirm_stay")
            self.assertEqual(seen.read.controls["关闭"].label, stay)
            res, taps = self._press_gateway(frame, rows, "关闭", Effect.DISMISS)
            self.assertEqual((res.verdict, len(taps)), (Verdict.SENT, 1))
            self.assertGreater(taps[0][0], 700)  # Hit '再玩一会', never '退出游戏' at x~470

        # Without '再玩一会', MUST NOT click '退出游戏' or '确定'
        quit_only = (_row("确定退出游戏吗？", 500, 290, 260, 38), _row("退出游戏", 400, 490, 140, 44))
        self.assertNotEqual(CATALOG.read(Observation(2, 0.2, frame, quit_only)).page, "notice")

        # Spend words veto exit_confirm_stay; hazard pages forbid '再玩一会'
        self.assertIsNone(_HAZARD_LABEL.fullmatch("再玩一会"))
        self.assertIsNone(_HAZARD_LABEL.fullmatch("仍然挑战"))
        bad_rows = (_row("确定退出游戏吗？", 500, 290, 260, 38), _row("50蓝币", 550, 350, 100, 32), _row("再玩一会", 740, 490, 140, 44))
        self.assertNotEqual(CATALOG.read(Observation(3, 0.4, frame, bad_rows)).page, "notice")

    def test_no_more_rewards_branches_by_remaining_task_goal(self):
        frame = np.full((720, 1280, 3), 24, dtype=np.uint8)
        rows = (
            _row("目前没有更多可获得奖励", 450, 300, 360, 38),
            _row("取消", 410, 495, 110, 44),
            _row("仍然挑战", 740, 495, 140, 44),
        )
        seen = CATALOG.read(Observation(1, 0.0, frame, rows))
        self.assertEqual(seen.note, "conflict:notice,purchase")
        res, taps = self._press_gateway(frame, rows, "仍然挑战", Effect.DISMISS)
        self.assertNotEqual(res.verdict, Verdict.SENT)
        self.assertFalse(taps)
        # Isolate the notice contract before testing the goal branches.
        notice = CATALOG.pages["notice"]
        from ma9_agent.engine.evidence import PageCatalog
        seen = PageCatalog((notice,)).read(Observation(2, .2, frame, rows))
        self.assertEqual(seen.facts.get("kind"), "no_more_rewards")
        self.assertEqual(set(seen.read.controls), {"仍然挑战", "关闭"})

        # The full catalog must veto every additional spend cue.
        for bad in ("购买", "50蓝币", "¥6"):
            self.assertNotEqual(CATALOG.read(Observation(2, 0.2, frame, (*rows, _row(bad, 600, 380, 90, 30)))).page,
                                "notice", bad)

        specs = tuple(spec(name, modal=pg.modal, hazard=pg.hazard) for name, pg in CATALOG.pages.items())

        # Case A: Task STILL has an unreached goal -> clicks '仍然挑战' and continues!
        stage_a = {"dismissed": False}
        taps_a = []
        rig_a = Rig(specs, lambda: (
            Screen("home", dict(blue_tokens=100, coins=5000)) if stage_a["dismissed"]
            else Screen("notice", dict(kind="no_more_rewards"), buttons=("仍然挑战", "取消#关闭"))
        ))
        self.addCleanup(rig_a.close)

        def tap_a(_x, _y):
            taps_a.append(rig_a.taps[-1])
            stage_a["dismissed"] = True
            return True

        rig_a.tap = tap_a
        chart = Chart(
            "test_nmr", "menu",
            {"menu": State("menu", on={"home": lambda r, n: Go("done")}, exits=F({"done"}), budget=Budget(30)),
             "done": State("done", run=lambda r: __import__("ma9_agent.engine.chart_spec", fromlist=["Finish"]).Finish("ok"))},
            {"notice": Interrupt(handle_notice, limit=4)},
        )
        memo_remaining = Round(NS(), Goal(milestone=100), lobby={"milestone": 40})
        out_a = Engine(chart, rig_a.gateway, rig_a.clock, preview=True).run("classic", memo_remaining)
        self.assertEqual((out_a.kind, out_a.result), ("finished", "ok"))
        self.assertEqual(taps_a, ["仍然挑战"])

        # Case B: Task has NO remaining goal -> closes popup cleanly via '关闭' and finishes with 'goal'!
        stage_b = {"dismissed": False}
        taps_b = []
        rig_b = Rig(specs, lambda: (
            Screen("home", dict(blue_tokens=100, coins=5000)) if stage_b["dismissed"]
            else Screen("notice", dict(kind="no_more_rewards"), buttons=("仍然挑战", "取消#关闭"))
        ))
        self.addCleanup(rig_b.close)

        def tap_b(_x, _y):
            taps_b.append(rig_b.taps[-1])
            stage_b["dismissed"] = True
            return True

        rig_b.tap = tap_b
        memo_done = Round(NS(), Goal(milestone=100), lobby={"milestone": 100})
        out_b = Engine(chart, rig_b.gateway, rig_b.clock, preview=True).run("classic", memo_done)
        self.assertEqual((out_b.kind, out_b.result, out_b.facts.get("reason")), ("finished", "goal", "no_more_rewards"))
        self.assertEqual(taps_b, ["取消#关闭"])

    def test_midnight_wait_seconds_uses_beijing_utc8_independent_of_pc_utc9(self):
        # 2026-12-28 00:58:00 JST (UTC+9) == 2026-12-27 23:58:00 Beijing (UTC+8) -> 240s remaining
        t_before = datetime(2026, 12, 28, 0, 57, 59, tzinfo=JST).timestamp()
        t_start = datetime(2026, 12, 28, 0, 58, 0, tzinfo=JST).timestamp()
        t_mid = datetime(2026, 12, 28, 1, 0, 0, tzinfo=JST).timestamp()
        t_almost = datetime(2026, 12, 28, 1, 1, 59, tzinfo=JST).timestamp()
        t_end = datetime(2026, 12, 28, 1, 2, 0, tzinfo=JST).timestamp()
        self.assertEqual(midnight_wait_seconds(t_before), 0.0)
        self.assertAlmostEqual(midnight_wait_seconds(t_start), 240.0, places=3)
        self.assertAlmostEqual(midnight_wait_seconds(t_mid), 120.0, places=3)
        self.assertAlmostEqual(midnight_wait_seconds(t_almost), 1.0, places=3)
        self.assertEqual(midnight_wait_seconds(t_end), 0.0)

    def test_midnight_silence_waits_in_menu_and_relocates_fresh_but_never_blocks_entered_race(self):
        from ma9_agent.engine.chart_spec import Finish

        specs = tuple(spec(name, modal=pg.modal, hazard=pg.hazard) for name, pg in CATALOG.pages.items())
        # 1) Menu state entering UTC+8 23:58:30 -> waits silently until 00:02:00, clears cache, relocates to start!
        t_235830 = datetime(2026, 12, 27, 23, 58, 30, tzinfo=CHINA).timestamp()
        events = []
        relocated_at = []
        rig = Rig(specs, lambda: Screen("home", dict(blue_tokens=100, coins=5000)))
        self.addCleanup(rig.close)
        rig.clock.offset = t_235830

        def on_start(run, now):
            if midnight_wait_seconds(run.clock.wall()) > 0:
                return Go("sub")  # First pass shouldn't happen inside window; if called after wait, finish!
            relocated_at.append((run.clock.wall(), run.day, now.obs.ocr_reused))
            return Finish("fresh_after_midnight")

        chart = Chart(
            "mid_menu", "approach",
            {
                "approach": State("approach", on={"home": on_start}, exits=F({"sub"}), budget=Budget(30)),
                "sub": State("sub", on={"home": lambda r, n: Finish("should_relocate")}, exits=F({"approach"}), budget=Budget(30)),
            },
            {},
        )
        eng = Engine(chart, rig.gateway, rig.clock, preview=False, midnight_silence=True,
                     journal=lambda ev, **kw: events.append((ev, kw)))
        out = eng.run("daily.loot")
        self.assertEqual((out.kind, out.result), ("finished", "fresh_after_midnight"))
        self.assertEqual(rig.taps, [])
        self.assertEqual(len(relocated_at), 1)
        self.assertEqual(relocated_at[0][1], "2026-12-28")
        self.assertFalse(relocated_at[0][2])
        self.assertGreaterEqual(relocated_at[0][0], datetime(2026, 12, 28, 0, 2, 0, tzinfo=CHINA).timestamp())
        self.assertTrue(any(ev == "midnight_wait" for ev, _ in events))

        # 2) Already entered race (ledger.in_flight) at 23:58:30 UTC+8 -> MUST NOT pause; settles immediately!
        rig2 = Rig(specs, lambda: Screen("home", dict(blue_tokens=100, coins=5000)))
        self.addCleanup(rig2.close)
        rig2.clock.offset = t_235830
        p = rig2.ledger.reserve("classic", session=rig2.gateway.purse.session, before=(100, 5000))
        rig2.ledger.arm(p)
        rig2.ledger.advance(L.PRESSED)
        rig2.ledger.advance(L.ENTERED)
        events2 = []
        job2 = MultiplayerJob(rig2.gateway, rig2.clock, NS(), Goal(milestone=100),
                              journal=lambda ev, **kw: events2.append((ev, kw)))
        job2.engine.midnight_silence = True
        camp = Campaign([Plan(job2)], rig2.ledger, rig2.clock, rig2.folder / "board.json",
                        restart=None, midnight_silence=True)
        camp._once(camp.plans[0], {job2.name: 0})
        self.assertFalse(rig2.ledger.in_flight)
        self.assertFalse(any(ev == "midnight_wait" for ev, _ in events2))
        # Settled quickly (< 30s), NOT delayed 210s to 00:02!
        self.assertLess(rig2.clock.wall() - t_235830, 30.0)


if __name__ == "__main__":
    unittest.main()
