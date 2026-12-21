"""Replay tools may read pinned pixels but cannot use a missing field as proof."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import cv2
import numpy as np

from ma9_agent.vision_nodes import VisionNodes
from tools import replay_vision_ocr as ocr
from tools import replay_vision_safety as safety


def word(text, x, y=200, score=.05):
    return dict(text=text, confidence=score, box=[x,y,30,20])


class ReplayChecks(TestCase):
    def setUp(self):
        self.frame = np.full((802,1280,3),30,np.uint8)

    def test_season_replay_excludes_only_the_bound_capsule(self):
        from tools.replay_season_vision import _with_capsule
        labels = [word("MA9", 330, 72), word("车型", 310, 101), word("￥20", 78, 77)]
        reader = lambda *args, **kw: labels
        for box in ((-1, 65, 560, 99), (5, 60, 780, 88), (100, 270, 360, 306)):
            with self.assertRaises(ValueError):
                _with_capsule(self.frame, reader, box)
        roi = (0, 0, 1280, 802)
        read = _with_capsule(self.frame, reader, (308, 63, 590, 98))
        self.assertEqual(read(self.frame, roi), labels[1:])
        self.assertEqual(read(self.frame.copy(), roi), labels)
        self.assertEqual(read(self.frame, (310, 68, 60, 27), only_rec=True), [])

    def test_a_weak_or_split_price_survives_and_a_different_amount_fails(self):
        rows = [word("购",90),word("买",124),word("￥98.00",163)]
        missing, risk, conflict = safety.observation(self.frame,rows,["购买","¥98.00","¥9.80"])
        self.assertEqual(missing,[2])
        self.assertTrue({"购买","¥"} <= risk)
        self.assertFalse(conflict)

    def test_no_empty_or_duplicate_fixtures_and_report_contains_no_player_text(self):
        case = dict(expected=["购买"],sha256="test")
        a = lambda *_: [word("购买",100),word("private",600)]
        b = lambda *_: []
        for cases in ([],[case,case]):
            with self.assertRaises(ValueError):
                safety.replay(cases,[a,b])
        with patch.object(safety,"load_pinned_frame",return_value=(self.frame,None)):
            result = safety.replay([case],[a,b])
        self.assertEqual(result["missing"],[dict(index=0,host="android",labels=[0])])
        self.assertNotIn("private",str(result))

    def test_pinned_file_never_uses_a_different_capture(self):
        with TemporaryDirectory() as d:
            frame = cv2.imencode(".png",self.frame)[1].tobytes()
            root = Path(d).resolve()
            (root/"view.png").write_bytes(frame)
            with patch.object(ocr,"ROOT",root):
                case = dict(path="view.png",sha256=sha256(frame).hexdigest())
                self.assertEqual(ocr.load_pinned_frame(case)[0].shape,self.frame.shape)
                for path in ("../view.png",str(root/"view.png"),"view.txt"):
                    with self.assertRaises(ValueError):
                        ocr.load_pinned_frame(dict(case,path=path))
                (root/"view.png").write_bytes(frame+b"x")
                with self.assertRaises(ValueError):
                    ocr.load_pinned_frame(case)

    def test_expected_text_is_a_decision_and_not_every_box_is_one(self):
        engine = VisionNodes(Path(__file__).resolve().parents[2]/"assets/resource")
        calls = []
        def desktop(f,roi,**kw):
            calls.append((roi,kw["only_rec"]))
            return [word("每日赛事",100,score=.98)]
        with patch.object(ocr,"load_pinned_frame",return_value=(self.frame,None)):
            result = ocr.compare_nodes([dict(sha256="test")],
                (desktop,lambda *a,**kw:[]),(engine,engine))
        self.assertEqual(result["counts"]["different_decisions"],1)
        self.assertEqual(result["counts"]["different_row_presence"],6)
        self.assertEqual(result["counts"]["different_requests"],0)
        self.assertEqual(calls.count(((0,0,1280,802),False)),1)
        self.assertIn(((686,12,106,36),True),calls)

    def test_gauntlet_proof_counts_wrong_unread_and_empty_separately(self):
        from tools import replay_gauntlet_vision as duel
        self.assertEqual(duel.label_status(None, (2, 5)), "unread")
        self.assertEqual(duel.label_status((None, None), (2, 5)), "unread")
        self.assertEqual(duel.label_status((0, 5), (0, 5)), "correct")
        self.assertEqual(duel.label_status(("S", ""), ("D", "C")), "wrong")
        self.assertEqual(list(duel.difference({"tickets": (1, 5)}, {"tickets": (2, 5)})),
                         ["tickets_conflict"])
        self.assertEqual(list(duel.difference({"rank": (2300,)}, {"rank": None})), ["rank_unread"])
        self.assertEqual(list(duel.difference({"blue": 59000}, {"blue": 58999})), ["blue_conflict"])

    def test_gauntlet_full_guard_on_one_frame_no_device_or_private_text(self):
        from tools import replay_gauntlet_vision as duel
        case = dict(sha256="test", expected=dict(gloves=[11, 22]))
        for cases in ([], [case, case]):
            with self.assertRaises(ValueError):
                duel.compare(cases, [None, None])
        def read(frame, roi, **kw):
            return [word("private", 500)]
        with patch.object(duel, "load_pinned_frame", return_value=(self.frame, None)):
            result = duel.compare([case], [read, read])
        self.assertNotIn("private", str(result))
        self.assertEqual(result["labels"]["desktop"]["gloves"], {"unread": 1})
        self.assertEqual(result["labels"]["android"]["gloves"], {"unread": 1})
        self.assertEqual(result["counts"]["different"], 0)
        with self.assertRaises(AssertionError):
            duel._deny()
