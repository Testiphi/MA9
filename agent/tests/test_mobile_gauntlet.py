"""Offline guards for the Android qualification and existing-ticket entry points."""
from dataclasses import replace
import json
import os
from pathlib import Path
import site
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from gauntlet_replay import DailyReplay, Scene, word
from test_gauntlet_bo5 import ready, result
from test_gauntlet_hold import retained
from ma9_agent.android_gauntlet import _ranked_outcome, options
from ma9_agent.gauntlet_daily_fsm import (
    GauntletActionKind as Action, GauntletDailyPolicy, GauntletDailyStateMachine, GauntletObservation,
    GauntletScreenState as Screen, GauntletStepDecision, observe_gauntlet_screen,
)
from ma9_agent.gauntlet_drive import drive_control, drive_label
from ma9_agent.gauntlet_guard import Halt, Sample
from ma9_agent.gauntlet_lineup_viewport import LineupViewport
from ma9_agent.gauntlet_mobile_garage import read_current_garage
from ma9_agent.gauntlet_mobile_ledger import MobileGauntletLedger, PriorGauntletStart
from ma9_agent.gauntlet_mobile_qualifier import qualification_scoreboard, run_qualification
from ma9_agent.gauntlet_mobile_ranked import MobileRankedRun, ranked_ocr
from ma9_agent.viewport import ViewportLayout, bind_capture


class MobileGauntlet(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "config"
        self.run_dir = self.root / "android-test"
        self.run_dir.mkdir()
        self.frame = np.full((720, 1280, 3), 30, np.uint8)
        self.balance = Sample(self.frame, [], 1000, 2000)

    def _hub_fixtures(self):
        from tools.replay_android_ocr import AndroidReplayOcr

        root = Path(__file__).resolve().parents[2]
        with patch.object(sys, "path", [*sys.path, site.getusersitepackages()]):
            ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS") or root.parents[2] / "assets/resource/model/ocr"))
        return root.parents[1] / "v026_dual_qa_20261229", ocr

    def _preview(self, *observations):
        from ma9_agent.gauntlet_daily_fsm import run_gauntlet_daily_loop

        class Controller(DailyReplay):
            def capture(self, context):
                self.captures += 1
                frame, self.rows = next(sequence)
                return frame.copy()

            def observe_ocr(self, image, roi):
                return list(self.rows)

        sequence = iter(observations)
        controller = Controller([])
        policy = GauntletDailyPolicy(mode="sandbag_daily", confirmed_only=True, ranked_attack_only=True,
                                     inspect_only=True, allow_start_race=False, max_steps=1, claim_daily_chests=False)
        summary = run_gauntlet_daily_loop(controller, policy, capture_fn=controller.capture, ocr_fn=ranked_ocr,
                                          sleep=controller.sleep, evidence_dir=None, budget_root=self.config)
        return summary, controller.clicks

    def _assert_unranked(self, summary, clicks):
        self.assertEqual((summary.last_screen, summary.status, clicks), ("home_duel_card", "stop_unranked", []))
        self.assertIsNotNone(summary.blue_tokens_baseline)
        self.assertEqual(summary.blue_tokens_baseline, summary.blue_tokens_latest)
        record = dict(mode="preview", completed_challenges=0, pending_challenge=False)
        self.assertEqual(_ranked_outcome(record, summary), (True, "skipped", "尚未取得擂台排名，未扣券。"))

    def test_unranked_badge_light_sweep_android_onnx(self):
        from ma9_agent.gauntlet_mobile_ranked import _ranked_home_pair
        from ma9_agent.viewport import capture_canvas, full_frame_roi

        qa, ocr = self._hub_fixtures()
        frames = []
        for name in ("g_launch", "g_hub", "g_end", "gauntlet_result"):
            frame, _ = capture_canvas(cv2.imread(str(qa / "v3_mumu_5e2ee592" / (name + ".png"))))
            frames.append((frame, ocr(frame)))
        for first, second in zip(frames, frames[1:]):
            self._assert_unranked(*self._preview(first, second))

        def ranked(item):
            return item[0], [dict(r, text="第63名") if r["text"] == "未取得排名" else r for r in item[1]]

        a, b = frames[1:3]
        obscured = b[0].copy()
        x, y, w, h = next(r["box"] for r in b[1] if r["text"] == "未取得排名")
        obscured[y:y+h, x:x+w] = 0
        for pair in ((ranked(a), ranked(b)), (a, ranked(b)), (ranked(a), b),
                     (a, (obscured, b[1])),
                     (a, (b[0], [r for r in b[1] if r["text"] != "未取得排名"])),
                     (a, (b[0], b[1] + [word("购买蓝币")]))):
            summary, clicks = self._preview(*pair)
            self.assertEqual((summary.status, clicks), ("stop_safety_blocked", []))

        # Qualification would click an unranked card, so it must still require stable pixels.
        def observed(frame, rows):
            with patch("ma9_agent.gauntlet_mobile_ranked.ocr_roi", return_value=rows):
                words = ranked_ocr(None, frame, full_frame_roi(frame))
            return replace(self.balance, frame=frame, words=words), observe_gauntlet_screen(words, frame=frame)

        pair = (*observed(*a), *observed(*b))
        self.assertEqual(_ranked_home_pair(*pair), "unranked")
        with self.assertRaises(Halt):
            _ranked_home_pair(*pair, qualification=True)

    def test_ranked_hub_android_onnx(self):
        from ma9_agent.mp_hub import read_hub
        from ma9_agent.viewport import capture_canvas

        qa, ocr = self._hub_fixtures()
        folder = qa / "v2_proactive_matrix_mumu/repro_samples/gauntlet"

        for path in (folder / "step6.png", folder / "boundary.png", qa / "w6_y700/hrun.png"):
            frame, _ = capture_canvas(cv2.imread(str(path)))
            rows = ocr(frame)
            target = read_hub(rows, frame).arena.point
            for title in ("擂台", "对决"):
                with self.subTest(frame=path.name, title=title):
                    words = [dict(r, text=title) if r["text"] == "对决" else r for r in rows]
                    self._assert_unranked(*self._preview((frame, words), (frame, words)))
                    ranked = [dict(r, text="第63名") if r["text"] == "未取得排名" else r for r in words]
                    self.assertEqual(self._preview((frame, ranked), (frame, ranked), (frame, ranked))[1], [target])
            zone = next(r for r in rows if r["text"] == "赛区V")
            for unsafe in (ranked + [dict(zone, text="赛区IV")], ranked + [word("购买蓝币")],
                           [r for r in ranked if r["text"] != "第63名"],
                           [r for r in ranked if r["text"] != "赛区V"]):
                summary, clicks = self._preview((frame, unsafe), (frame, unsafe))
                self.assertEqual(clicks, [])
                self.assertNotEqual(summary.status, "stop_unranked")

    def test_options_only_authorize_explicit_ticket_count_or_qualification_race(self):
        for rounds in range(1, 6):
            self.assertEqual(options({"mode": "race", "rounds": rounds, "run_limit": str(rounds)}),
                             ("ranked", "race", rounds))
        self.assertEqual(options({"mode": "race", "run_limit": "available"}), ("ranked", "race", 5))
        self.assertEqual(options({"event": "qualifier", "mode": "race"}), ("qualifier", "race", 1))
        for key in ("refill", "refresh", "allow_coin_refresh", "allow_submit_qualification",
                    "allow_ticket_fill", "daily_blue_tickets", "snipe_submit_now", "hold_for_sunday"):
            with self.subTest(option=key), self.assertRaises(ValueError):
                options({"mode": "race", key: True})
        for params in ({"rounds": True}, {"rounds": 6}, {"run_limit": "0"}, {"run_limit": "4", "rounds": 3},
                       {"event": "qualifier", "mode": "preview"}, {"event": "qualifier", "mode": "race", "rounds": 2}):
            with self.subTest(option=params), self.assertRaises(ValueError):
                options(params)

    def test_five_ticket_debits_need_five_verified_races_each(self):
        ledger = MobileGauntletLedger(self.config, self.run_dir, 5)
        run = MobileRankedRun(ledger)
        wallet = self.balance
        expected = []
        for count in range(5, 0, -1):
            ledger.reserve(wallet, tickets=count)
            expected.append([count, count-1])
            ledger.confirm_debit(wallet, count, count-1)
            with self.assertRaises(Halt):
                ledger.reserve(wallet, tickets=count-1)
            tracks = ["城/赛道"]*5
            for slot in range(1, 6):
                ledger.arm_race(slot, tracks)
                ledger.race_result(slot, {"own": 20000, "other": 26000, "outcome": "win"}, "bo5_race_result")
            wallet = replace(wallet, coins=wallet.coins+12)
            io = Mock()
            io.read.return_value = wallet
            lobby = SimpleNamespace(screen=SimpleNamespace(value="ranked_lobby"),
                                    tickets_max=5, tickets_cur=count-1)
            self.assertTrue(run.finish(io, wallet, lambda _: lobby))
        self.assertTrue(run.at_limit)
        self.assertEqual(ledger.debits, expected)
        self.assertIsNone(ledger.starts.current)
        with self.assertRaises(Halt):
            ledger.reserve(wallet, tickets=1)
        logged = [json.loads(line) for line in ledger.path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(sum(row["event"] == "ticket_debit" for row in logged), 5)
        self.assertEqual(sum(row["event"] == "race_verified" for row in logged), 25)
        self.assertEqual([row["challenge"] for row in logged if row["event"] == "challenge_settled"],
                         [1, 2, 3, 4, 5])

    def test_wrong_debit_and_wallet_changes_stay_locked_across_restarts(self):
        ledger = MobileGauntletLedger(self.config, self.run_dir, 2)
        ledger.reserve(self.balance, tickets=5)
        for sample, after in ((self.balance, 3), (replace(self.balance, coins=1999), 4),
                              (replace(self.balance, blue=None), 4)):
            with self.subTest(sample=after), self.assertRaises(Halt):
                ledger.confirm_debit(sample, 5, after)
        with self.assertRaises(PriorGauntletStart):
            MobileGauntletLedger(self.config, self.run_dir, 5)
        self.assertEqual(ledger.debits, [])

    def test_ranked_runtime_uses_two_tickets_through_the_existing_race_loop(self):
        def paint_challenge(frame):
            for x in (252, 655, 1058):
                frame[510:562, x-105:x+105] = (0, 130, 251)

        scenes, pages = [], {}
        finish_menu = None
        for current_tickets in (2, 1):
            opp_key, squad_key = f"对手页{current_tickets}", f"阵容页{current_tickets}"
            opponents = Scene([word(opp_key), word(f"{current_tickets}/5", (495, 138, 50, 24)),
                               *[word("挑战1", (x-28, 521, 56, 26)) for x in (252, 655, 1058)]],
                              paint=paint_challenge)
            pages[opp_key] = GauntletObservation(Screen.CHALLENGE_OPPONENTS, "fixture",
                                                 tickets_cur=current_tickets, tickets_max=5, gloves_cur=0, gloves_max=22)
            squad = ready(extra=[word(squad_key, (375, 144, 125, 30))])
            tracks = [("沙漠高速", "桥间争霸")]*5
            snap = dict(complete=True, tracks=tracks, opponent_times=[27.0]*5, slot_outcomes=["pending"]*5,
                        attack_session_slots=[dict(slot=i, status="unplayed") for i in range(1, 6)])
            pages[squad_key] = GauntletObservation(Screen.ATTACK_SQUAD, "fixture", ready_to_start=True,
                                                    tickets_cur=current_tickets-1, tickets_max=5,
                                                    attack_snapshot=snap)
            if current_tickets == 2:
                scenes.append(opponents)
            else:
                scenes.extend([opponents, opponents])
            scenes.extend([opponents, squad, squad, squad])
            for slot in range(1, 6):
                key = f"第{current_tickets}券第{slot}场"
                label = "继续" if slot == 5 else "下一场比赛"
                race = result(slot, button=label, extra=[
                    word(key, (75, 305, 120, 28)), word("沙漠高速", (62, 103, 104, 25)),
                    word("桥间争霸", (240, 103, 104, 25)), word("00:22.123", (725, 215, 140, 30)),
                    word("00:27.000", (380, 215, 140, 30)),
                ])
                pages[key] = GauntletObservation(Screen.BO5_RACE_RESULT, "fixture", bo5_race_kind="attack",
                                                 bo5_race_index=slot, bo5_race_won=True, observed_text=(label,))
                scenes.extend([race, race, race])
            if current_tickets == 1:
                finish_menu = Scene([word("擂台菜单")])
                pages["擂台菜单"] = GauntletObservation(Screen.RANKED_LOBBY, "fixture", tickets_cur=0, tickets_max=5)
        scenes.extend([finish_menu, finish_menu])
        ui = DailyReplay(scenes)
        ledger = MobileGauntletLedger(self.config, self.run_dir, 2)
        original_decide = GauntletDailyStateMachine.decide

        def classify(_io, sample, _strategy):
            return next(pages[row["text"]] for row in sample.words if row["text"] in pages)

        def decide(machine, obs, **kwargs):
            if obs.screen is Screen.CHALLENGE_OPPONENTS:
                return GauntletStepDecision(Action.CHALLENGE_OPPONENT, "fixture", obs.screen,
                                           target=(252, 536),
                                           metadata={"chosen_opponent": {"confirmed_sandbagger": True}})
            return original_decide(machine, obs, **kwargs)

        with (patch("ma9_agent.gauntlet_daily_fsm.observe_daily_sample", side_effect=classify),
              patch("ma9_agent.gauntlet_daily_fsm.GauntletDailyStateMachine.decide", new=decide),
              patch("ma9_agent.gauntlet_budget.season_buffer", return_value=False)):
            report = ui.run(policy=GauntletDailyPolicy(mode="sandbag_daily", allow_start_race=True,
                                                      ranked_attack_only=True, confirmed_only=True, max_steps=30,
                                                      claim_daily_chests=False),
                            budget_root=self.config, mobile_ranked=MobileRankedRun(ledger), owned_count=5,
                            attack_lineup_hook=lambda *_: True, race_runner_hook=lambda *_: True)
        self.assertEqual((report.status, report.stop_reason), ("stop_daily_done", "ranked_limit_reached"), report.history)
        self.assertEqual(ledger.debits, [[2, 1], [1, 0]])
        self.assertEqual([len(row["results"]) for row in ledger.settled], [5, 5])
        self.assertEqual(ui.clicks.count((252, 536)), 2)
        self.assertEqual(len(ui.clicks), 14)

    def test_qualification_runs_to_scoreboard_without_selecting_finish(self):
        first = ready("资格赛")
        scenes = [first, first]
        for index in range(1, 5):
            race = result(index, "已完成", extra=[
                word("沙漠高速", (62, 103, 104, 25)), word("桥间争霸", (240, 103, 104, 25)),
                word(f"00:2{index-1}.123", (434, 215, 140, 30)),
            ])
            scenes.extend([race, race])
        scenes.extend([retained(), retained()])
        ui = DailyReplay(scenes)
        tracks = ["沙漠高速/桥间争霸"]*5
        board = dict(tracks=tracks, times=[], states=["pending"]*5)

        def classify(*args, **kwargs):
            obs = observe_gauntlet_screen(*args, **kwargs)
            if obs.screen.value == "qualification_setup":
                return replace(obs, layout_result=dict(diagnostics=dict(expanded_slot=1)))
            return obs

        hook = Mock(return_value=True)
        ledger = MobileGauntletLedger(self.config, self.run_dir, 1, kind="qualification")
        with (patch("ma9_agent.gauntlet_mobile_qualifier.observe_gauntlet_screen", side_effect=classify),
              patch("ma9_agent.gauntlet_mobile_qualifier.qualifier_board", return_value=board),
              patch("ma9_agent.gauntlet_mobile_qualifier.qualification_td", return_value=True)):
            times = run_qualification(ui, None, hook, ledger, None,
                                      capture=ui.capture, ocr=ui.ocr, sleep=ui.sleep)
        self.assertEqual(times, (20123, 21123, 22123, 23123, 24123))
        self.assertEqual([call.args[1].metadata["race_slot"] for call in hook.call_args_list], list(range(1, 6)))
        self.assertEqual(len(ui.clicks), 5)
        self.assertEqual(ledger.debits, [])
        self.assertIsNone(ledger.starts.current)

    def test_existing_qualification_result_is_read_only_and_vetoes_a_payment_prompt(self):
        for payment in ("", "购买"):
            scene = retained()
            if payment:
                scene.rows.append(word(payment, (570, 398, 90, 36)))
            ui = DailyReplay([scene, scene])
            ledger = MobileGauntletLedger(self.config, self.run_dir, 1, kind="qualification")
            hook = Mock()
            if payment:
                with self.assertRaises(Halt):
                    run_qualification(ui, None, hook, ledger, None,
                                      capture=ui.capture, ocr=ui.ocr, sleep=ui.sleep)
            else:
                scores = run_qualification(ui, None, hook, ledger, None,
                                           capture=ui.capture, ocr=ui.ocr, sleep=ui.sleep)
                self.assertEqual(len(scores), 5)
            hook.assert_not_called()
            self.assertEqual(ui.clicks, [])

    def test_20_by_9_safe_edges_project_selection_and_qualification_receipt(self):
        base = np.full((720, 1600, 3), 30, np.uint8)
        layout = ViewportLayout.from_frame(base, safe_inset_left=48, safe_inset_right=20)
        frame = bind_capture(base, layout=layout, overlay=(770, 400, 830, 475))
        controller = Mock()
        context = SimpleNamespace(tasker=SimpleNamespace(controller=controller, stopping=False))
        projected = LineupViewport(context)
        image = projected.bind(frame)
        self.assertEqual(image.shape, (720, 1280, 3))
        reader = Mock(return_value=[word("挑战", (48, 79, 153, 35))])
        self.assertEqual(projected.read(image, (0, 0, 1280, 720), reader)[0]["box"], [0, 79, 128, 35])
        self.assertIs(reader.call_args.args[0], frame)
        projected.tasker.controller.post_click(100, 103)
        controller.post_click.assert_called_once_with(168, 103)
        with self.assertRaises(Halt):
            projected.tasker.controller.post_click(640, 425)
        rows = [word("资格赛结果", (128, 72, 140, 30)),
                *[word(f"00:2{i}.123", (304+234*i, 235, 140, 30)) for i in range(5)],
                word("完成资格赛", (1360, 636, 172, 40))]
        self.assertEqual(qualification_scoreboard(Sample(frame, rows, 1000, 2000)),
                         (20123, 21123, 22123, 23123, 24123))

    def test_20_by_9_garage_uses_only_live_owned_and_fueled_cars(self):
        from test_global_garage_screen import badge_item, field_item, name_item, status_item

        frame = np.full((720, 1600, 3), 18, np.uint8)
        frame[86:142, 90:1565] = (147, 155, 161)
        frame = bind_capture(frame, layout=ViewportLayout.from_frame(frame, safe_inset_left=48, safe_inset_right=20))
        rows = [word("车库", (132, 100, 83, 26))]
        catalog = []
        models = ("Ferrari F40", "Porsche Mission R", "Nissan Leaf", "Lotus Emira", "Bentley Bentayga",
                  "Renault Trezor")
        for index, title in enumerate(models):
            x, top = (83, 515, 947)[index % 3], (225, 441)[index//3]
            height = 198 if top == 225 else 199
            box = [x, top, 420, height]
            frame[top:top+height, x:x+420] = (150, 150, 150)
            frame[top:top+height, x+10:x+410:20] = 55
            grade = "DCBASR"[index]
            catalog.append(dict(id=str(index), title=title, **{"class": grade}))
            rows.extend([name_item(box, title.upper()), badge_item(box, grade),
                         field_item(box, "2,000/3,000", "performance"), field_item(box, "3/4", "fuel")])
            if index == 5:
                rows.append(status_item(box, "你需要钥匙"))
        sample = Sample(frame, rows, 1000, 2000)
        io = Mock()
        io.read.return_value = sample
        with patch("ma9_agent.gauntlet_mobile_garage.touch_swipe") as gesture:
            position = read_current_garage(io, catalog)
        self.assertEqual(set(position.cars), {"0", "1", "2", "3", "4"})
        gesture.assert_not_called()

    @patch("ma9_agent.gauntlet_drive.is_race_hud_alive")
    def test_20_by_9_touchdrive_state_anchors_to_detected_title(self, hud):
        frame = np.zeros((720, 1600, 3), np.uint8)
        layout = ViewportLayout.from_frame(frame, safe_inset_left=48)
        frame = bind_capture(frame, layout=layout)
        label = drive_label(Path(__file__).resolve().parents[2])
        scale = 1.20
        enlarged = cv2.resize(label, None, fx=scale, fy=scale)
        frame[119:119+enlarged.shape[0], 91:91+enlarged.shape[1]] = enlarged
        patch_image = np.zeros((27, 28, 3), np.uint8)
        patch_image[5:7, 7:24] = patch_image[12:15, 5:23] = patch_image[16:24, 15:19] = (0, 240, 190)
        patch_image = cv2.resize(patch_image, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
        frame[121:121+patch_image.shape[0], 290:290+patch_image.shape[1]] = patch_image
        hud.return_value = SimpleNamespace(pause_hit=True, pink_hits=3, minimap_rim_hits=4)
        self.assertEqual(drive_control(frame, label), ("on", (304, 137)))
