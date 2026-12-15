"""Pure offline regression for reward, daily counter and garage evidence."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ma9_agent import duel_vehicle_runtime as garage
from ma9_agent.gauntlet_controls import duel_welcome_close
from ma9_agent.gauntlet_guard import Halt, Sample, garage_edge_words, require_clear
from ma9_agent.gauntlet_progress import completion, live_progress, recover_counter
from ma9_agent.gauntlet_tickets import ticket_progress
from ma9_agent.popup_recognition import classify_common_popup
from ma9_agent.passive_screen import passive_screen


def word(text, x=160, y=647, conf=.99):
    return dict(text=text, confidence=conf, box=[x,y,70,24])


class Progress(unittest.TestCase):
    def test_win_receipt_is_bound_to_executed_route(self):
        from ma9_agent.gauntlet_certification import apply_wins, record_win
        from ma9_agent.gauntlet_trial import fingerprint
        from ma9_agent.runtime_config import RuntimeConfig
        from ma9_agent.td_race_adapter import compute_strategy_fingerprint
        config = RuntimeConfig.load(Path(__file__).resolve().parents[2])
        catalog = config.load_race_strategies()
        doc = next(d for group in catalog.bundle["tracks"].values()
                   for d in group.values() if d["status"]=="scouted" and d["actions"])
        pair = doc["city"],doc["track"]
        pre = dict(binding="matched",track="/".join(pair),slot=2,event_id=doc["event_id"],
                   strategy_hash=fingerprint(doc)[:12],status="scouted")
        ev = dict(pre_race=pre, won=True,series="attack",slot=2)
        run = dict(fired_actions=1,fallback_takeover_triggered=False,
                   strategy_sha256_12=compute_strategy_fingerprint(doc))
        with TemporaryDirectory() as root:
            for bad in (dict(won=False),dict(slot=1),dict(track="其他地图"),dict(series="qualification")):
                self.assertFalse(record_win(root,doc,dict(ev,**bad),run))
            for bad in (dict(fired_actions=0),dict(fallback_takeover_triggered=True),dict(strategy_sha256_12="")):
                self.assertFalse(record_win(root,doc,ev,dict(run,**bad)))
            self.assertTrue(record_win(root,doc,ev,run))
            self.assertFalse(record_win(root,doc,ev,run))
            self.assertEqual(apply_wins(root,catalog).get(*pair)["status"],"verified_live")
            changed = config.load_race_strategies()
            changed.bundle["tracks"][pair[0]][pair[1]]["actions"].pop()
            self.assertIsNone(apply_wins(root,changed).get(*pair))

    def test_live_locations_and_rival_readings(self):
        self.assertEqual(live_progress([word("23/22",220,370)], reward=True), (23,22))
        self.assertEqual(live_progress([word("０/２２")]), (0,22))
        for rows in ([word("5/22",550,300)], [word("5/22",220,370)], [word("I/22")],
                     [word("3/22"), word("22/22",conf=.1)], [word("5/22",conf=.85)],
                     [word("昵称5/22")], [word("+5")], [word("27/22")]):
            self.assertIsNone(live_progress(rows))
            with self.assertRaises(Halt):
                ticket_progress(Sample(None,rows,None,None))

    def test_two_scales_and_split_numerator(self):
        frame = np.ones((720,1280,3),np.uint8)
        for left, right, expected in (("5","5/22",(5,22)), ("5","6/22",None), ("3","5/22",None)):
            io = Mock()
            io.ocr_fn.side_effect = [[word("5/22")],[word(right)]]
            rows = recover_counter(io, frame, [word(left),word("/22")],reward=False)
            self.assertEqual(live_progress(rows),expected)
            self.assertEqual(io.ocr_fn.call_count,2)

    @patch("ma9_agent.gauntlet_budget.game_day",return_value="20261214")
    def test_done_is_stop_only_and_expires(self, day):
        with TemporaryDirectory() as root:
            self.assertIsNone(completion(root,day(),21))
            self.assertEqual(completion(root,day(),23),23)
            self.assertEqual(completion(root,day()),23)
            day.return_value="20261215"
            self.assertIsNone(completion(root,day()))
            with self.assertRaises(Halt):
                completion(root,"20261214",23)
            self.assertFalse((Path(root)/"gauntlet-tickets").exists())


class Garage(unittest.TestCase):
    def setUp(self):
        self.cards = [dict(vehicle={"id":str(i)}, performance=[4108,4300],
                           card=[428 + i//2*438,168 + i%2*227,420,212],
                           target=[610,280], **{"class":"S"}) for i in range(4)]
        self.frame = np.zeros((720,1280,3),np.uint8)
        self.ctx = garage.GuardedDuelScan(None, Mock(return_value=self.frame),
                                           Mock(return_value=[]),Mock(return_value=[word("ocr")]))

    def test_read_current_capture_only_and_keep_fallback(self):
        with patch.object(garage,"read_visible_cards",return_value=self.cards), \
             patch.object(garage,"read_clipped_candidate",return_value=None):
            garage._visible(self.ctx,self.frame,[])
            self.ctx.recognize.assert_not_called()
            self.cards[0]["performance"] = [108,None]
            garage._visible(self.ctx,self.frame,[])
            self.assertEqual(self.ctx.recognize.call_args.args[1],(0,120,1280,500))
            self.assertEqual(self.ctx.list_rows.call_count,2)

    def test_changed_or_ambiguous_columns(self):
        self.assertTrue(garage._complete_columns(self.cards))
        for replacement in (dict(vehicle={"id":"1"}), dict(prefix_of_longer_title=True),
                            dict(card=[260,168,420,212]), dict(performance=None)):
            self.assertFalse(garage._complete_columns([dict(self.cards[0],**replacement),*self.cards[1:]]))

    def test_short_score_never_authorizes_input(self):
        for score, n in ((108,3),(109,1),(4109,1)):
            seen = [dict(self.cards[0],performance=[score,None])]
            with patch.object(garage,"_selection_title",return_value=True), \
                 patch.object(garage,"_visible",return_value=(seen,[])) as reads, \
                 patch.object(garage,"_search_cards",return_value=seen), \
                 patch.object(garage,"wait_or_stop"), patch.object(garage,"_click") as click:
                result = garage._finish_target(self.ctx,self.cards[0],1,[],"0",[],
                                                choose=True,expected_performance=4108,expected_stars=5)
                self.assertEqual(result["status"],"card_changed")
                self.assertEqual(reads.call_count,n)
                click.assert_not_called()


ARCHIVE = Path(__file__).resolve().parents[2] / "build/risk-1214-022513"


@unittest.skipUnless((ARCHIVE/"audit.json").exists(),"local private replay archive absent")
class ArchivedFrames(unittest.TestCase):
    def test_audit_and_overlay_controls(self):
        import hashlib
        labels = {r["sha256"]:r["category"] for r in json.loads((ARCHIVE/"audit.json").read_bytes())}
        expected = {"a8d17":"rank_countup", "65f90":"blueprint_reveal",
                    "bf1a4":"blueprint_reveal", "b6fdf":"duel_info"}
        seen = set()
        for source in ("ocr","quotes","other","extra","end"):
            for item in json.loads((ARCHIVE/(source+".json")).read_bytes()):
                path = ARCHIVE/item["file"]
                sha = hashlib.sha256(path.read_bytes()).hexdigest()
                if sha not in labels:
                    continue
                key = path.parent.name[:5] if path.name=="frame.png" else path.stem
                frame = cv2.resize(cv2.imread(str(path)), (1280,720))
                rows = item["words"]
                if key=="9e651":
                    rows = garage_edge_words(frame,rows)
                sample = Sample(frame,rows,None,None)
                seen.add(key)
                if key in expected:
                    popup = classify_common_popup(rows,frame=frame,inspect_loading_overlay=True)
                    self.assertEqual(popup.reason,expected[key])
                    self.assertIsNone(popup.target)
                    self.assertEqual(duel_welcome_close(sample) is not None,key=="b6fdf")
                    with self.assertRaisesRegex(Halt,"passive_screen:"+expected[key]):
                        require_clear(sample, allow_close_x=False)
                    for label in ("¥6","充值","确认","购买","点券","蓝币","取消"):
                        overlay = [*rows,word(label,780,475,.25)]
                        self.assertIsNone(passive_screen(frame,overlay))
                        with self.assertRaises(Halt, msg=(key,label)):
                            require_clear(Sample(frame,overlay,None,None))
                    changed = frame.copy()
                    changed[510:566,710:935] = (0,255,218)
                    self.assertIsNone(passive_screen(changed,rows))
                    if key=="65f90":
                        changed = frame.copy()
                        changed[235:265,698:744] = 255
                        self.assertIsNone(passive_screen(changed,rows))
                elif labels[sha][0] in "ABCDE":
                    with self.assertRaisesRegex(Halt,"forbidden_purchase"):
                        require_clear(sample,allow_close_x=False)
                else:
                    require_clear(sample,allow_close_x=False)
        self.assertEqual(len(seen),32)
        self.assertTrue(set(expected)<=seen)
