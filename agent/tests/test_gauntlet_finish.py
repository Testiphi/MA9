import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import cv2
import numpy as np

from gauntlet_replay import word
from ma9_agent.gauntlet_controls import (
    _clean_win_pair, _win_badge_reference, finish_three, resume_winning_finish,
    reward_continue, winning_dialog, winning_finish_quote,
)
from ma9_agent.gauntlet_guard import Halt, Sample


class WinningDialog(unittest.TestCase):
    def test_interrupted_board_is_bound_to_all_receipts_and_today(self):
        from types import SimpleNamespace
        from ma9_agent.gauntlet_budget import game_day
        from ma9_agent.gauntlet_controls import interrupted_win
        with tempfile.TemporaryDirectory() as name:
            debug = Path(name)
            guard = dict(stage="early_finish_return", reason="early_finish_wrong_page", case="a"*32)
            case = debug/"gauntlet-guards"/guard["case"]
            case.mkdir(parents=True)
            (case/"frame.png").write_bytes(cv2.imencode(".png", self.frame)[1].tobytes())
            (case/"report.json").write_text(json.dumps(guard))
            board = dict(complete=True, slot_outcomes=["pending"]*5, tracks=[["city",str(i)] for i in range(5)],
                         opponent_times=[43.1,42.2,36.0,55.6,59.4])
            history = [dict(action="start_attack_race", observation=dict(attack_snapshot=board,tickets=[3,5]))]
            races = []
            for i in range(1,4):
                history.append(dict(observation=dict(bo5_race_index=i,bo5_race_kind="attack",bo5_race_won=True)))
                races.append(dict(verified=True,race_slot=i,status="finished_race",lifecycle=dict(result_confirmed=True)))
            history[-1].update(action="finish_attack_early",reason="verified_three_wins",metadata=dict(result_slot=3))
            q = dict(guard=guard,mode="sandbag_daily",status="stop_safety_blocked",history=history,
                     blue_tokens_latest=1,blue_tokens_baseline=1,race_summaries=races)
            path = debug/"gauntlet_daily_run.json"
            path.write_text(json.dumps(q))
            snap = dict(board,slot_outcomes=self.states)
            def attempt(day=game_day(), tickets=3, blue=1, **changes):
                page = SimpleNamespace(attack_snapshot=dict(snap,**changes),tickets_cur=tickets,tickets_max=5)
                return interrupted_win(debug,day,SimpleNamespace(blue=blue),page)
            self.assertEqual(attempt()[0],3)
            for change in (dict(day="19000101"),dict(tickets=2),dict(blue=0),dict(complete=False),
                           dict(tracks=board["tracks"][::-1]),dict(opponent_times=[30.0]*5),
                           dict(slot_outcomes=["win","win","loss","win","pending"])):
                with self.assertRaises(Halt):
                    attempt(**change)
            races[0]["verified"] = False
            path.write_text(json.dumps(q))
            with self.assertRaises(Halt):
                attempt()

    def setUp(self):
        self.frame = np.zeros((720, 1280, 3), np.uint8)
        self.frame[551:610, 845:1145] = (0, 245, 190)
        self.states = ["win"] * 3 + ["pending"] * 2
        self.words = [
            word("完成", (608, 90, 62, 35)),
            word("如果你现在离开挑战，", (528, 177, 174, 26)),
            word("将被视作获胜。", (554, 195, 122, 27)),
            word("GP", (694, 570, 23, 18)), word("完成", (962, 561, 66, 41)),
        ]
        for i in range(5):
            self.words.append(word(f"00:4{i}.321", (410, 272+i*53, 99, 23)))
            right = f"00:3{i}.456" if i < 3 else "未完成"
            self.words.append(word(right, (730, 273+i*53, 96, 19)))
        self.score = [word("总评分：", (518, 563, 90, 33), .885), word("+6", (633, 565, 41, 27))]
        self.zoom = [word("总评分：", (20, 25, 275, 105)), word("+6", (401, 27, 118, 106))]
        self.io = Mock()

    def page(self, items=None):
        return Sample(self.frame, self.words + (self.score if items is None else items), None, None)

    def test_shield_reference_is_not_click_permission(self):
        patch = self.frame[172:207,332:359]
        patch[4,4:22] = patch[8:13,5:21] = patch[20:23,6:20] = patch[28:33,9:17] = 255
        score = word("总评分：+18", (518,564,156,32))
        glyph = word("￥", (336,180,14,14), .207)
        blocked = self.page([score,glyph])
        clean = self.page([score])
        with self.assertRaisesRegex(Halt, "forbidden_purchase"):
            winning_finish_quote(blocked, self.states, self.io)
        times = _win_badge_reference(blocked, self.states, self.io)
        self.assertEqual(times, winning_finish_quote(clean,self.states)[1])
        for bad in ([dict(glyph,confidence=.35)], [dict(glyph,box=(334,348,14,14))],
                    [glyph,word("购买")], [glyph,word("￥", (520,590,10,10),.1)]):
            with self.assertRaises(Halt):
                _win_badge_reference(self.page([score,*bad]),self.states,self.io)
        for pages in ([blocked,clean], [clean,blocked]):
            self.io.read.side_effect = pages
            with self.assertRaises(Halt):
                _clean_win_pair(self.io,self.states,times)
        self.io.read.side_effect = [clean,clean]
        self.assertEqual(_clean_win_pair(self.io,self.states,times),(995,581))
        self.io.tap.assert_not_called()
        patch[:] = 0
        with self.assertRaises(Halt):
            _win_badge_reference(blocked,self.states,self.io)

    def test_final_merged_blueprint_and_arena_reward(self):
        self.frame[629:687,1067:1240] = 255
        rows = [word(t,(x-9,y-5,18,10)) for t,x,y in [
            ("恭喜!",628,50), ("你获得了这些奖励",640,90), ("史诗卡牌",202,192),
            ("图纸",283,224), ("×1",277,250), ("BRAND",185,438), ("MODEL",185,467),
            ("交易价格：",197,504), ("40",203,527), ("擂台币",732,243),
            ("1,100",660,475), ("继续",1153,658)]]
        def read(extra):
            return reward_continue(Sample(self.frame,rows+extra,None,None))
        self.assertEqual(read([]), ("继续",(1153,658)))
        self.assertEqual(read([word("纸",(4,218,13,10))]), ("继续",(1153,658)))
        for text,x,y in (("纸",40,219), ("购买",800,420), ("￥",150,280),
                         ("40",305,490), ("确认",990,680), ("1,100",700,440)):
            self.assertIsNone(read([word(text,(x,y,18,10))]))
        rows[10]["text"]="600"
        self.assertIsNone(read([]))

    def test_missing_finish_during_wipe_needs_two_new_frames(self):
        from types import SimpleNamespace as NS
        def sample(*rows):
            return Sample(self.frame, list(rows), None, None)
        first = sample(word("返回大厅",(130,637,160,36)))
        wiped = sample()
        board = sample(word("完成",(1110,87,66,36)))
        dialog = self.page([word("总评分：+6", (518,564,156,32))])
        def classify(s):
            if s is first:
                return NS(screen=NS(value="bo5_race_result"), popup=None, bo5_race_kind="attack",
                          bo5_race_index=3, bo5_race_won=True)
            return NS(screen=NS(value="attack_squad"), popup=None,
                      attack_snapshot={"slot_outcomes": self.states})
        self.io.read.side_effect = [first, wiped, board, board, dialog, dialog]
        finish_three(self.io, first, classify, 3)
        self.assertEqual([call.args[0] for call in self.io.tap.call_args_list],
                         [(210,655),(1143,105),(995,581)])
        for changed in (sample(word("购买", confidence=.1)), sample(word("取消")),
                        sample(word("确认", (1110,87,66,36))), wiped):
            io = Mock()
            io.read.side_effect = [first, wiped, changed, changed, changed, changed]
            with self.assertRaises(Halt):
                finish_three(io, first, classify, 3)
            io.tap.assert_called_once_with((210,655), "early_finish_back_tap_failed")

    def test_swallowed_finish_may_reopen_preview_once_only_on_the_same_clean_board(self):
        from types import SimpleNamespace as NS
        f = np.zeros_like(self.frame)
        f[78:130,1048:1241] = 254
        words = [word("自动选车",(131,640,120,34)),word("开始",(1080,638,66,42)),
                 word("完成",(1110,87,66,36))]
        board = Sample(f, words, 11, 30)
        snap = dict(slot_outcomes=self.states, complete=True, tracks=[["city",str(i)] for i in range(5)],
                    opponent_times=[41.321,42.321,43.321,44.321,45.321])
        key = (tuple(map(tuple,snap["tracks"])),tuple(snap["opponent_times"]),tuple(self.states),3)
        def classify(_):
            return NS(screen=NS(value="attack_squad"),popup=None,attack_snapshot=snap,tickets_cur=3,tickets_max=5)
        dialog = self.page([word("总评分：+6", (518,564,156,32))])
        for changed in (Sample(f,words,10,30),Sample(f,words,11,29),
                        Sample(f,words+[word("支付",confidence=.09)],11,30),
                        Sample(f,words+[word("是否")],11,30)):
            io = Mock()
            io.read.side_effect = [board,board,changed]
            with self.assertRaises(Halt):
                finish_three(io,board,classify,3,interrupted_board=key)
            self.assertEqual(io.tap.call_count,1)
        self.io.read.side_effect = [board]*4+[dialog,dialog]
        finish_three(self.io,board,classify,3,interrupted_board=key)
        self.assertEqual([call.args[0] for call in self.io.tap.call_args_list],
                         [(1143,105),(1143,105),(995,581)])

    def test_rating_split_needs_both_readings_and_all_clocks(self):
        self.assertTrue(winning_dialog(self.page().words))
        self.io.ocr_fn.side_effect = [self.zoom, self.zoom[::-1]]
        expected = winning_finish_quote(self.page([word("总评分：+6", (518, 564, 156, 32))]), self.states)
        self.assertEqual(winning_finish_quote(self.page(), self.states, self.io), expected)
        for mismatch in ([], self.zoom[:1], [self.zoom[0], dict(self.zoom[1], text="-6")],
                         [self.zoom[0], dict(self.zoom[1], confidence=.4)]):
            self.io.ocr_fn.side_effect = [self.zoom, mismatch]
            with self.assertRaises(Halt):
                winning_finish_quote(self.page(), self.states, self.io)
        for extra in (word("取消"), word("购买"), word("失败"), word("00:42.555", (410, 272, 99, 23))):
            self.io.ocr_fn.side_effect = [self.zoom, self.zoom]
            with self.assertRaises(Halt):
                winning_finish_quote(self.page(self.score + [extra]), self.states, self.io)
        self.io.tap.assert_not_called()

    def test_resume_needs_previous_pre_click_failure_and_same_dialog_twice(self):
        case_id = "a" * 32
        history = [dict(observation=dict(bo5_race_kind="attack", bo5_race_index=i, bo5_race_won=True))
                   for i in (1, 2, 3)]
        history[-1].update(action="finish_attack_early", reason="verified_three_wins",
                           metadata=dict(result_slot=3))
        guard = dict(case=case_id, stage="early_finish_dialog", reason="early_finish_label_unverified")
        report = dict(status="stop_safety_blocked", guard=guard, history=history)
        page = self.page([word("总评分：+6", (518, 564, 156, 32))])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            case = root / "gauntlet-guards" / case_id
            case.mkdir(parents=True)
            (case / "frame.png").write_bytes(cv2.imencode(".png", self.frame)[1].tobytes())
            log = root / "gauntlet_daily_run.json"
            self.io.ocr_fn.return_value = page.words
            for bad in (dict(report, status="stopped"),
                        dict(report, guard=dict(guard, stage="early_finish_win")),
                        dict(report, guard=dict(guard, case="../bad")),
                        dict(report, history=history[1:])):
                log.write_text(json.dumps(bad))
                with self.assertRaises(Halt):
                    resume_winning_finish(self.io, page, root)
            log.write_text(json.dumps(report))
            changed = [dict(r, text="00:31.457") if r["text"] == "00:31.456" else r for r in page.words]
            self.io.read.return_value = Sample(self.frame, changed, None, None)
            with self.assertRaisesRegex(Halt, "early_finish_changed"):
                resume_winning_finish(self.io, page, root)
            self.io.tap.assert_not_called()
            self.io.read.return_value = page
            resume_winning_finish(self.io, page, root)
            self.io.tap.assert_called_once_with((995, 581), "early_finish_win_tap_failed")
