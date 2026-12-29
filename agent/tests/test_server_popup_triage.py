"""P0-3.1 server popup triage, refusal transaction boundary, and true-conflict counterexamples."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest import mock

import cv2
import numpy as np

from engine_kit import Rig, Screen, VirtualClock, spec
from popup_fixtures import paint_close
from test_engine_pages import CATALOG, ROOT
from ma9_agent.account_conflict import account_conflict_from_ocr, handle_account_conflict_reconnect
from ma9_agent.engine import ledger as L
from ma9_agent.engine.campaign import Campaign, Plan
from ma9_agent.engine.evidence import Observation, PageCatalog
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mp_flow import Drive, Goal, MultiplayerJob, Selection, Choice
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.observer import Observer
from ma9_agent.engine.overlay_pages import server_error
from ma9_agent.engine.recovery import Fault, Recovery, Step, ladders
from ma9_agent.mp_interruptions import server_error_code
from ma9_agent.viewport import try_to_height_720p


def _modal_frame(height=720, width=1280, *, close_x=True, dimmed=True):
    frame = np.full((height, width, 3), 24 if dimmed else 180, dtype=np.uint8)
    dy = (height - 720) // 2
    dx = (width - 1280) // 2
    if close_x:
        paint_close(frame, 1082 + dx, 246 + dy, size=64)
    return frame


def _row(text, x=500, y=380, w=280, h=34, conf=0.98):
    return {"text": text, "confidence": conf, "box": [x, y, w, h]}


class ServerPopupTriageTests(unittest.TestCase):
    def test_server_error_code_covers_brackets_busy_generic_no_opponents_and_rejects_bare_title(self):
        cases = (
            (["服务器错误", "无法在服务器上执行操作(7]"], "server_7"),
            (["服务器错误", "无法在服务器上执行操作[3]"], "server_3"),
            (["服务器错误", "无法在服务器上执行操作（123）"], "server_123"),
            (["服务器错误", "无法在服务器上执行操作【7】"], "server_7"),
            (["服务器错误", "无法在服务器上执行操作{9}"], "server_9"),
            (["服务器错误", "无法在服务器上执行操作", "(7]"], "server_7"),
            (["服务器错误", "无法在服务器上执行操作"], "server_operation_failed"),
            (["服务器错误", "服务器繁忙，请稍后再试"], "server_busy"),
            (["服务器繁忙"], "server_busy"),
            (["SERVER BUSY"], "server_busy"),
            (["未能找到对手"], "no_opponents"),
            (["未找到对手。请稍后重试。"], "no_opponents"),
            (["NO OPPONENTS WERE FOUND"], "no_opponents"),
        )
        for lines, expected in cases:
            with self.subTest(lines=lines):
                self.assertEqual(server_error_code(lines), expected)
        for bare in (["服务器错误"], ["服务器错误", "请稍候"], ["检测到并行存取行为"]):
            with self.subTest(bare=bare):
                self.assertIsNone(server_error_code(bare))

    def test_real_close_x_vs_unverified_paid_and_conflict_modals(self):
        frame = _modal_frame()
        rows = (_row("服务器错误", 190, 225, 160, 40), _row("无法在服务器上执行操作(7]", 490, 380, 300, 35))
        seen = CATALOG.read(Observation(1, 0.0, frame, rows))
        self.assertEqual(seen.page, "server_error", seen.note)
        self.assertEqual(seen.facts.get("code"), "server_7")
        self.assertTrue(seen.facts.get("dismissible"))
        self.assertIn("X", seen.read.controls)

        # Bare title without explicit body -> not dismissible, zero controls
        bare = CATALOG.read(Observation(2, 0.2, frame, (_row("服务器错误", 190, 225, 160, 40),)))
        self.assertEqual(bare.page, "server_error")
        self.assertIsNone(bare.facts.get("code"))
        self.assertFalse(bare.facts.get("dismissible"))
        self.assertEqual(dict(bare.read.controls), {})

        # Missing real close X or undimmed frame -> not dismissible
        no_x = CATALOG.read(Observation(3, 0.4, _modal_frame(close_x=False), rows))
        self.assertEqual(no_x.page, "server_error")
        self.assertFalse(no_x.facts.get("dismissible"))
        self.assertEqual(dict(no_x.read.controls), {})

        bright = CATALOG.read(Observation(4, 0.6, _modal_frame(dimmed=False), rows))
        self.assertEqual(bright.page, "server_error")
        self.assertFalse(bright.facts.get("dismissible"))
        self.assertEqual(dict(bright.read.controls), {})

        # Paid / confirm / blue-token cues -> vetoed, never server_error
        for bad in ("购买", "50蓝币", "¥6", "确认", "取消", "补油", "支付"):
            bad_seen = CATALOG.read(Observation(5, 0.8, frame, (*rows, _row(bad, 600, 440, 90, 30))))
            self.assertNotEqual(bad_seen.page, "server_error", bad)
            self.assertIsNone(server_error(Observation(5, 0.8, frame, (*rows, _row(bad, 600, 440, 90, 30)))), bad)

        # Blue pixels on the close-X region -> vetoed
        blue_x = frame.copy()
        blue_x[225:270, 1060:1105] = (235, 110, 30)
        self.assertFalse(server_error(Observation(6, 1.0, blue_x, rows)).facts.get("dismissible"))

        # Concurrent login is ALWAYS conflict, never server_error
        conflict_rows = (
            _row("检测到并行存取行为", 192, 268, 276, 35),
            _row("该账号从另一台设备登录。", 497, 423, 273, 32),
        )
        c_seen = CATALOG.read(Observation(7, 1.2, _modal_frame(802, 1280), conflict_rows))
        self.assertEqual(c_seen.page, "conflict")
        self.assertIsNone(server_error(Observation(7, 1.2, _modal_frame(802, 1280), conflict_rows)))

    def _make_rig(self, screen_fn):
        specs = tuple(spec(name, modal=pg.modal, hazard=pg.hazard) for name, pg in CATALOG.pages.items())
        rig = Rig(specs, screen_fn)
        self.addCleanup(rig.close)
        return rig

    def test_own_matching_refusal_marks_rejected_and_uses_backoff_ladder(self):
        phase = {"stage": "lobby", "server_frames": 0}

        def current():
            st = phase["stage"]
            if st == "lobby":
                return Screen("lobby", dict(series="经典系列赛", league="白银", rating=1200, milestone=0,
                                            blue_tokens=100, coins=5000), buttons=("选车",))
            if st == "garage":
                return Screen("garage", dict(blue_tokens=100, coins=5000), buttons=("返回",))
            if st == "detail":
                return Screen("detail", dict(blue_tokens=100, coins=5000, fuel=4, tank=4, touchdrive=True,
                                             playable=True, score=2500, figures=(300, 70, 60, 50)),
                              buttons=("开始#发车",))
            if st == "matching":
                phase["server_frames"] += 1
                if phase["server_frames"] <= 2:
                    return Screen("matching", dict(matchmaking=True))
                return Screen("server_error", dict(code="server_7", dismissible=True), buttons=("X",))
            return Screen("home", dict(blue_tokens=100, coins=5000))

        rig = self._make_rig(current)
        orig_tap = rig.tap

        def tap(x, y):
            ok = orig_tap(x, y)
            last = rig.taps[-1]
            if last == "选车":
                phase["stage"] = "garage"
            elif last == "开始#发车":
                phase["stage"] = "matching"
            elif last == "X":
                phase["stage"] = "home"
            return ok

        rig.tap = tap
        from ma9_agent.engine.evidence import Car

        def do_choose(_lg):
            phase["stage"] = "detail"
            return Selection(Choice.READY, score=2500, car=Car((300, 70, 60, 50), 2500, 4, 4))

        port = NS(
            choose=do_choose,
            drive=lambda _entered, *, joining: (_ for _ in ()).throw(AssertionError("must not drive")),
        )
        job = MultiplayerJob(rig.gateway, rig.clock, port, Goal(milestone=100), journal=rig.journal)
        events = []
        campaign = Campaign([Plan(job)], rig.ledger, rig.clock, rig.folder / "board.json",
                            restart=None, recovery=Recovery(ladders(retry_refused=True)),
                            journal=lambda ev, **kw: events.append((ev, kw)), retry_navigation=True)
        halt = campaign._once(campaign.plans[0], {job.name: 0})
        self.assertIsNone(halt)
        entries = list(rig.ledger.entries.values())
        self.assertEqual(len(entries), 1)
        self.assertEqual((entries[0].phase, entries[0].facts.get("code")), (L.REJECTED, "server_7"))
        self.assertFalse(rig.ledger.in_flight)
        rec = [kw for ev, kw in events if ev == "recover"]
        self.assertEqual(len(rec), 1)
        self.assertEqual((rec[0]["fault"], rec[0]["step"], rec[0]["delay"]), ("refused", "retry", 15))

    def test_entered_race_and_inherited_start_dismiss_safely_without_marking_rejected(self):
        # 1) Already entered race (L.ENTERED): server_error closes X safely, start stays open -> settles without retry
        tapped_x = {"done": False}
        rig = self._make_rig(lambda: (
            Screen("home", dict(blue_tokens=100, coins=5000)) if tapped_x["done"]
            else Screen("server_error", dict(code="server_7", dismissible=True), buttons=("X",))
        ))
        permit = rig.ledger.reserve("classic", session=rig.gateway.purse.session, before=(100, 5000))
        rig.ledger.arm(permit)
        rig.ledger.advance(L.PRESSED)
        rig.ledger.advance(L.ENTERED)

        orig_tap = rig.tap
        def tap(x, y):
            ok = orig_tap(x, y)
            if rig.taps[-1] == "X":
                tapped_x["done"] = True
            return ok
        rig.tap = tap

        job = MultiplayerJob(rig.gateway, rig.clock, NS(), Goal(milestone=100), journal=rig.journal)
        outcome = job.run()
        self.assertIn("X", rig.taps)
        self.assertNotEqual(outcome.fault, Fault.REFUSED)
        entry = next(iter(rig.ledger.entries.values()))
        self.assertNotEqual(entry.phase, L.REJECTED)
        self.assertEqual(entry.phase, L.UNCREDITED)

        # 2) Inherited L.ACCEPTED start WITHOUT recent matching -> dismisses X safely, never REJECTED!
        stage = {"closed": False}
        rig2 = self._make_rig(lambda: (
            Screen("home", dict(blue_tokens=100, coins=5000)) if stage["closed"]
            else Screen("server_error", dict(code="server_busy", dismissible=True), buttons=("X",))
        ))
        p2 = rig2.ledger.reserve("classic", session=rig2.gateway.purse.session, before=(100, 5000))
        rig2.ledger.arm(p2)
        rig2.ledger.advance(L.PRESSED)
        rig2.ledger.advance(L.ACCEPTED)

        orig2 = rig2.tap
        def tap2(x, y):
            ok = orig2(x, y)
            if rig2.taps[-1] == "X":
                stage["closed"] = True
            return ok
        rig2.tap = tap2

        job2 = MultiplayerJob(rig2.gateway, rig2.clock, NS(), Goal(milestone=100), journal=rig2.journal)
        outcome2 = job2.run()
        self.assertIn("X", rig2.taps)
        self.assertNotEqual(outcome2.fault, Fault.REFUSED)
        self.assertNotEqual(next(iter(rig2.ledger.entries.values())).phase, L.REJECTED)

        # 3) Inherited L.ACCEPTED start WITH matching still cannot auto-retry on Android (retry_safe=False)!
        stage3 = {"n": 0, "closed": False}
        def inherited_matching():
            if stage3["closed"]:
                return Screen("home", dict(blue_tokens=100, coins=5000))
            stage3["n"] += 1
            if stage3["n"] <= 4:
                return Screen("matching", dict(matchmaking=True))
            return Screen("server_error", dict(code="server_busy", dismissible=True), buttons=("X",))

        rig3 = self._make_rig(inherited_matching)
        p3 = rig3.ledger.reserve("classic", session=rig3.gateway.purse.session, before=(100, 5000))
        rig3.ledger.arm(p3)
        rig3.ledger.advance(L.PRESSED)
        rig3.ledger.advance(L.ACCEPTED)
        orig3 = rig3.tap
        rig3.tap = lambda x, y: (orig3(x, y), stage3.__setitem__("closed", stage3["closed"] or rig3.taps[-1] == "X"))[0]
        job3 = MultiplayerJob(rig3.gateway, rig3.clock, NS(), Goal(milestone=100), journal=rig3.journal)
        camp3 = Campaign([Plan(job3)], rig3.ledger, rig3.clock, rig3.folder / "board.json",
                         restart=None, recovery=Recovery(ladders(retry_refused=True)), retry_navigation=True)
        halt3 = camp3._once(camp3.plans[0], {job3.name: 0})
        self.assertIsNotNone(halt3)  # Inherited start never auto-retries on navigation-only Android host!

    def test_stale_or_reused_ocr_frame_never_dismisses_or_marks_rejected(self):
        from ma9_agent.engine.evidence import Sighting, PageRead, Control
        from ma9_agent.engine.mp_flow import Wait, dismiss_server_error, refused

        run = NS(
            race=NS(id=1, phase=L.ACCEPTED),
            permit=NS(used=True, entry=None),
            start=1,
            memo=NS(driven=False),
            arrived=5.0,
            idle_until=1.0,
            streak=6,
            saw=mock.Mock(),
        )
        run.permit.entry = run.race
        read = PageRead(("server_7",), dict(code="server_7", dismissible=True), {"X": Control("X", (1082, 247))})
        for kwargs in (dict(complete=False), dict(ocr_reused=True), dict(reused_from=1)):
            obs = Observation(seq=10, at=5.0, frame=None, rows=(), **kwargs)
            now = Sighting(obs=obs, page="server_error", read=read)
            self.assertIsInstance(refused(run, now), Wait)
            self.assertIsInstance(dismiss_server_error(run, now), Wait)
            run.saw.assert_not_called()

    @unittest.skipUnless(os.environ.get("MA9_SERVER_ERROR_SAMPLE"), "private Q-2344/verify3.png capture")
    def test_real_verify3_replay_canvas_catalog_gateway_and_state_machine(self):
        from tools.replay_android_ocr import AndroidReplayOcr

        sample = Path(os.environ["MA9_SERVER_ERROR_SAMPLE"])
        raw = cv2.imdecode(np.fromfile(sample, dtype=np.uint8), cv2.IMREAD_COLOR)
        ocr = AndroidReplayOcr(ROOT / "android/app/src/main/assets/ma9_bundle/ocr")
        cat = PageCatalog(multiplayer_pages())

        for mode, canvas in (("try_to_720p", try_to_height_720p(raw)[0]), ("linear_720p", cv2.resize(raw, (1280, 720)))):
            rows = ocr(canvas)
            seen = cat.read(Observation(1, 0.0, canvas, tuple(rows), complete=True))
            self.assertEqual(seen.page, "server_error", mode)
            self.assertEqual(seen.facts.get("code"), "server_7", mode)
            # Background amounts make the full capture ambiguous under the system-dialog guard.
            self.assertRegex(seen.obs.text, r"\d+[.,]\d+")
            self.assertIs(seen.facts.get("dismissible"), False, mode)
            self.assertFalse(seen.read.controls, mode)
            guarded = Gateway(None, self.fail, None)
            guarded.tracker.push(seen)
            verdict = guarded.review("X", Effect.DISMISS)
            self.assertEqual((verdict.verdict, verdict.reason), (Verdict.HOLD, "no_control:X"))
            # Also exercise the same real X and text with only the unambiguous dialog visible.
            canvas = canvas.copy()
            canvas[:canvas.shape[0]//4] = 0
            canvas[:, :canvas.shape[1]//8] = canvas[:, -canvas.shape[1]//8:] = 0
            rows = ocr(canvas)
            seen = cat.read(Observation(2, 0.2, canvas, tuple(rows), complete=True))
            self.assertEqual((seen.page, seen.facts.get("code")), ("server_error", "server_7"))
            self.assertTrue(seen.facts.get("dismissible"), mode)
            self.assertIn("X", seen.read.controls, mode)

            # Gateway real dispatch check
            clock = VirtualClock()
            temp = Rig([])
            self.addCleanup(temp.close)
            ledger = StartLedger(temp.folder / "starts.jsonl", clock.wall)
            taps = []
            obs = Observer(lambda: (clock.sleep(0.2), canvas)[1], lambda _f: list(rows), cat, clock, lambda: False)
            gw = Gateway(obs, lambda x, y: (taps.append((x, y)), True)[1], ledger)
            gw.look(force_ocr=True)
            res = gw.press("X", Effect.DISMISS)
            self.assertEqual(res.verdict, Verdict.SENT, (mode, res))
            self.assertEqual(len(taps), 1)
            self.assertLessEqual(abs(taps[0][0] - 1082) + abs(taps[0][1] - 247), 6)

    @unittest.skipUnless(
        os.environ.get("MA9_CONFLICT_Y6") and os.environ.get("MA9_CONFLICT_REPLAY"),
        "private P0-2-Y6/s0001.png and SY08 captures",
    )
    def test_real_conflict_counterexamples_never_triage_as_server_error_and_zero_second_input(self):
        from tools.replay_android_ocr import AndroidReplayOcr

        ocr = AndroidReplayOcr(ROOT / "android/app/src/main/assets/ma9_bundle/ocr")
        cat = PageCatalog(multiplayer_pages())
        shots, row_map = [], {}
        for img_path in (Path(os.environ["MA9_CONFLICT_Y6"]), Path(os.environ["MA9_CONFLICT_REPLAY"]) / "s0002.png"):
            raw = cv2.imdecode(np.fromfile(img_path, dtype=np.uint8), cv2.IMREAD_COLOR)
            canvas, _ = try_to_height_720p(raw)
            rows = ocr(canvas)
            self.assertTrue(account_conflict_from_ocr(rows)["detected"], img_path)
            seen = cat.read(Observation(1, 0.0, canvas, tuple(rows), complete=True))
            self.assertEqual(seen.page, "conflict", img_path)
            self.assertIsNone(server_error(Observation(1, 0.0, canvas, tuple(rows), complete=True)), img_path)
            shots.append(canvas)
            row_map[id(canvas)] = rows

        taps = []
        seq = iter([shots[0], shots[0], shots[1]])
        port = NS(
            capture=lambda: next(seq),
            sleep=lambda _: None,
            stopping=lambda: False,
            ocr=lambda f, _area: row_map[id(f)],
            tap=lambda x, y: taps.append((x, y)) or True,
        )
        ok, code = handle_account_conflict_reconnect(port, NS(bundle_root=ROOT), "immediate")
        self.assertFalse(ok)
        self.assertEqual(code, "re_kicked_during_reconnect")
        self.assertEqual(len(taps), 1)


if __name__ == "__main__":
    unittest.main()
