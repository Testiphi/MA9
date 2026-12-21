"""Replay measured card boundaries with generated, account-independent frames."""
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

import numpy as np

from ma9_agent import mp_event_runtime as runtime
from ma9_agent import mp_event_selection as select
from ma9_agent.car_slots import series_positions
from ma9_agent.gauntlet_guard import Halt
from ma9_agent.mp_event_pool import Event
from ma9_agent.mp_event_screen import _same_body
from ma9_agent.screen_evidence import Evidence
from ma9_agent.vehicle_screen import card_patch, card_roi, detect_cards, visible_card_boxes


def page(h=802, height=236, xs=(211,819), *, two_rows=False):
    f=np.full((h,1280,3),27,np.uint8)
    dy=(h-720)//2
    w=2*height-1
    ys=(422+dy-height-1,432+dy) if two_rows else (422+dy-height-1,)
    if h==720:
        ys=(195,432) if two_rows else (195,)
    for x in xs:
        for y in ys:
            f[y:y+height,x:x+w]=(210,150,160)
    return f


def label(x,name,score=.99):
    return {"text":name,"confidence":score,"box":[x-96,435,54,24]}


class SeriesCardTests(unittest.TestCase):
    def test_measured_802_and_clipped_edge(self):
        f=page()
        self.assertEqual(detect_cards(f),[(211,226,471,236)])
        self.assertEqual(visible_card_boxes(f,partial=True),
                         [(211,226,471,236,True),(819,226,461,236,False)])
        self.assertEqual(visible_card_boxes(page(xs=(65,546),two_rows=True)),
                         [(65,226,471,236,True),(546,226,471,236,True),
                          (65,473,471,236,True),(546,473,471,236,True)])
        self.assertEqual(len(detect_cards(page(720,227,(210,801),two_rows=True))),4)

    def test_independent_card_scale_and_y_anchors(self):
        for h,height in ((802,227),(802,236),(802,239),(802,253),(960,263)):
            f=page(h,height,(130,),two_rows=True)
            boxes=detect_cards(f)
            self.assertEqual(len(boxes),2,(h,height))
            x,y,w,k=boxes[0]
            self.assertEqual(k,height)
            self.assertEqual(y+height,421+(h-720)//2)
            region=card_roi(boxes[0],12,190,59,22)
            self.assertEqual(card_patch(f,boxes[0],12,190,59,22).shape[:2],(region[3],region[2]))
            self.assertEqual(boxes[1][1],432+(h-720)//2)
        # A bar without the corresponding lower edge or a scaled neighbour is not a card.
        f=page()
        f[365:570,211:682]=180
        self.assertFalse(detect_cards(f))
        f=page(xs=(142,))
        f[235:462,750:1204]=210
        self.assertFalse(detect_cards(f))

    def test_column_shield_ocr_cannot_use_player_tier_or_override_another_label(self):
        f=page()
        def check(rows,local):
            return select._column_tier(Evidence.for_frame(rows,f),211,lambda roi:local,frame=f)
        self.assertEqual(check([label(211,"小白",.66)],[label(211,"小白",.97)]),"小白")
        self.assertIsNone(check([label(211,"小白",.66)],[label(211,"职业")]))
        self.assertIsNone(check([label(819,"菜鸟")],[]))
        self.assertIsNone(check([label(211,"职业"),label(211,"小白")],[]))
        self.assertIsNone(check([], [label(211,"小白",.8)]))

    def test_slide_preserves_a_witness_and_corrects_pitch(self):
        s=object.__new__(runtime.EventSession)
        s.guard,s.event,s.sleep=Mock(),Event.TRIAL,Mock()
        for xs,step in [((211,819),85),((142,750),624)]:
            frame=page(xs=xs)
            s.guard.capture.return_value=frame.copy()
            with patch.object(runtime,"touch_swipe",return_value=True) as swipe,patch.object(
                    runtime,"stationary_with_wallet",return_value=True):
                s._slide(SimpleNamespace(frame=frame),1)
                _,a,b,_=swipe.call_args.args
                self.assertEqual(a[0]-b[0],step)
                self.assertEqual(a[1],b[1])
                self.assertEqual(swipe.call_args.kwargs["end_hold_ms"],180)
        frame=page(xs=(142,))
        s.guard.capture.return_value=frame
        with patch.object(runtime,"touch_swipe") as swipe,patch.object(runtime,"stationary_with_wallet",return_value=True):
            self.assertRaises(Halt,s._slide,SimpleNamespace(frame=frame),1)
            swipe.assert_not_called()

    def test_overlap_reconstructs_only_known_ordinals(self):
        before,after=page(),page(xs=(142,750))
        self.assertTrue(_same_body(before,after,detect_cards(before)[0],detect_cards(after)[0]))
        after[250:423,168:405]=21
        self.assertFalse(_same_body(before,after,detect_cards(before)[0],detect_cards(after)[0]))
        def slot(x,vid,tier):
            return dict(box=(x,226,471,236),canvas_height=802,vehicle_id=vid,required_league=tier)
        one=[slot(211,"a","小白")]
        two=[slot(142,"a","小白"),slot(750,"b","菜鸟")]
        three=[slot(142,"b","菜鸟"),slot(750,"c","职业")]
        self.assertEqual(series_positions([one,two,three],True),{"a":1,"b":3,"c":5})
        self.assertEqual(series_positions([one,three],True),{})
        self.assertEqual(series_positions([one,two,[slot(142,"b","菜鸟"),slot(750,"a","小白")]],True),{})


class ClosedNeighborTest(unittest.TestCase):
    def fixture(self):
        from test_mp_event_runtime import screen, word
        frame, words = screen(np.zeros((720,1280,3),np.uint8), ("多人",795,657), ("10天09小时",497,90),
                              ("幽灵系列赛",497,420), ("世界系列赛",497,455))
        frame[630:685,690:810] = 252
        frame[490:565,650:915] = (133,30,87)
        frame[507:548,667:899] = (185,244,255)
        return frame, words+[word("赛事结束",783,90),word("奖励已就绪",783,484),word("领取",783,527)]

    def test_world_column_only_when_neighbor_has_ended(self):
        from ma9_agent.mp_closed import ended_right_card
        from ma9_agent.navigation import route
        from ma9_agent.mp_event_pool import Event
        frame, rows = self.fixture()
        self.assertIsNone(ended_right_card(frame, rows))
        self.assertEqual(route(frame,rows,"classic",None,skip_unlisted=True)[:2],("ready","hub"))
        self.assertEqual(route(frame,rows,Event.TRIAL,None,skip_unlisted=True)[:2],("ready","event_absent"))

    def test_no_entry_without_frame_or_with_conflicting_text(self):
        from test_mp_event_runtime import word
        from ma9_agent.mp_hub import upper_entry
        frame, rows = self.fixture()
        self.assertIsNone(upper_entry(rows))
        self.assertIsNotNone(upper_entry(rows, frame=frame))
        for veto in ("购买","确认","6元","重连","领取"):
            self.assertIsNone(upper_entry(rows+[word(veto,340,255,.04)], frame=frame))
        frame[490:565,650:915] = 0
        self.assertIsNone(upper_entry(rows,frame=frame))


    def test_active_columns_before_final_reward(self):
        from test_mp_event_runtime import screen, word
        from ma9_agent.mp_event_pool import Event
        from ma9_agent.mp_event_screen import locate_entry
        from ma9_agent.mp_hub import upper_entry
        f, rows = screen(np.zeros((720,1280,3),np.uint8), ("多人",795,657), ("10天09小时",355,90),
                         ("幽灵系列赛",355,420), ("世界系列赛",355,455), ("03天06小时",640,90),
                         ("试驾挑战",640,420), ("大师系列赛",640,455), ("赛事结束",925,90),
                         ("奖励已就绪",925,484), ("领取",925,527))
        f[630:685,690:810] = 252
        f[507:548,809:1041] = (0,217,245)
        self.assertEqual(upper_entry(rows,frame=f).x,355)
        self.assertEqual(locate_entry(rows,Event.TRIAL,frame=f).point,(640,420))
        self.assertIsNone(locate_entry(rows,Event.WEEKEND,frame=f))
        for changed in (rows+[word("购买",990,200,.03)], rows+[word("大师系列赛",818,455,.10)],
                        rows+[word("擂台",925,420)], rows[:-1], rows[:4]+rows[5:]):
            self.assertIsNone(upper_entry(changed,frame=f))
            self.assertIsNone(locate_entry(changed,Event.TRIAL,frame=f))


    def test_missing_tab_or_pulsing_label_requires_two_new_clean_samples(self):
        from ma9_agent.mp_hub import stable_neighbor_entry, upper_entry
        from test_mp_event_runtime import word
        f, rows = self.fixture()
        def check(series):
            it = iter(series)
            return stable_neighbor_entry(f, rows, lambda: next(it,None), upper_entry,
                                         lambda a,b: a.text == b.text and a.point == b.point)
        for missing in (rows[:-1],[r for r in rows if r["text"] != "多人"]):
            self.assertIsNone(check([(f,missing),(f,rows)]))
            self.assertEqual(check([(f,missing),(f,rows),(f,rows)]).x,497)
        for unsafe in ("确认","购买","6元","领取"):
            self.assertIsNone(check([(f,rows+[word(unsafe,266,311,.02)]),(f,rows),(f,rows)]))
        self.assertIsNone(check([(f,rows[:-1])]*11+[(f,rows),(f,rows)]))


class GoldCardScoreTests(unittest.TestCase):
    def test_suffix_alone_and_catalog_alone_never_restore_a_score(self):
        from ma9_agent.mp_card_screen import MPCardVisual, recheck_gold_card_rating
        from dataclasses import replace
        from unittest.mock import Mock
        for h,box in ((720,(52,195,454,227)),(802,(65,226,471,236))):
            f=np.zeros((h,1280,3),np.uint8)
            card=MPCardVisual(0,box,True,"HAS_OIL",500,True,False,5,5,929,(155,380),
                              vehicle_title="SAMPLE CAR")
            catalog=[("SAMPLE CAR",3929,5)]
            def read(text,score=.99):
                return [dict(text=text,confidence=score)]
            ocr=Mock(side_effect=[read("3,929"),read("3，929")])
            self.assertEqual(recheck_gold_card_rating(f,card,catalog,ocr).rating,3929)
            self.assertEqual([call.args[2] for call in ocr.call_args_list],["","english_v4"])
            self.assertEqual(card.rating,929)
            for wrong in (read("3,929",.84),read("2,929"),read("3,929/4,000"),[],read("929")):
                ocr=Mock(side_effect=[read("3,929"),wrong])
                self.assertIs(recheck_gold_card_rating(f,card,catalog,ocr),card)
            ocr=Mock()
            for changes in (dict(fully_visible=False),dict(rating=3929),dict(rating=930),
                            dict(gold_max=False),dict(is_event_free_try=True),dict(vehicle_title="SAMPLE CAR SE")):
                other=replace(card,**changes)
                self.assertIs(recheck_gold_card_rating(f,other,catalog,ocr),other)
            self.assertIs(recheck_gold_card_rating(f,card,catalog*2,ocr),card)
            ocr.assert_not_called()
