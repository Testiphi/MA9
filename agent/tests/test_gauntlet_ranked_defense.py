"""Ranked-only defense actions, with simulated receipts and no live data."""
import base64
import tempfile
import unittest
import zlib
from unittest.mock import Mock, patch

import cv2
import numpy as np

from gauntlet_replay import word
from ma9_agent.gauntlet_budget import Budget, game_day
from ma9_agent.gauntlet_daily_fsm import observe_gauntlet_screen
from ma9_agent.gauntlet_guard import Halt, Sample
from ma9_agent.gauntlet_progress import completion
from ma9_agent.gauntlet_ranked_defense import leg_time, open_overview, open_setup, ranked_slot, submit_result
from ma9_agent.gauntlet_tickets import _TIERS, fill_daily, fill_defense_ticket


def classify(s):
    return observe_gauntlet_screen(s.words, frame=s.frame)


def board(progress="22/22", count=0, blue=30000):
    frame = np.full((720,1280,3),255,np.uint8)
    frame[106:126,795:814] = (0,130,230)
    frame[113:125,898:908] = (0,245,190)
    rows = [word("对决"), word("防御"), word("挑战"), word("每日挑战奖励"),
            word(f"{count}/5+", (837,106,60,29)), word(progress, (104,640,90,30))]
    return Sample(frame, rows, blue, 1234567)


def quote(price="▲40"):
    frame = np.full((720,1280,3),255,np.uint8)
    for x, width, encoded in zip((394,798), (100,76), _TIERS[0][1:]):
        frame[478:553,x-94:x+192] = (0,245,190)
        mask = np.unpackbits(np.frombuffer(zlib.decompress(base64.b64decode(encoded)),
                                          dtype=np.uint8)).reshape(48,width)
        frame[492:540,x:x+width][mask>0] = 0
    rows = [word(t, (x-36,y-10,72,20)) for t,x,y in
            (("补充对决券",640,180), ("0/5",640,360), ("要立刻购买1张票券吗?",640,427),
             ("还可购买：5张",640,581), ("30,000+",740,30), ("1,234,567+",920,30),
             (price,444,515), ("8",836,515))]
    return Sample(frame, rows, 30000, 1234567)


def overview():
    f = np.full((720,1280,3),255,np.uint8)
    f[636:694,994:1238] = (25,89,252)
    glyph = np.zeros((30,30),np.uint8)
    cv2.fillConvexPoly(glyph, np.array([(16,0),(29,8),(12,29),(0,22)]),1)
    glyph[:7,20:26] = 0
    for y,w,h,color in ((97,27,29,(0,140,230)), (653,24,26,(65,44,0))):
        f[y:y+h,1121:1121+w][cv2.resize(glyph,(w,h))>0] = color
    rows = [word("防御", (73,88,65,36)), word("提升你的主场时间", (788,652,180,26)),
            word("提升1", (1053,647,121,37)), word("1/5", (1178,95,48,32))]
    return Sample(f, rows, 30000, 1234567)


class RankedEntryTest(unittest.TestCase):
    @patch("ma9_agent.mea_map_layout.parse_ma9_gauntlet_screen")
    def test_ranked_slot_requires_horizontal_anchor_map_order_and_button(self, parse):
        tracks = [("城市",str(i)) for i in range(5)]
        f = np.zeros((720,1280,3),np.uint8)
        f[484:530,656:821] = (0,245,190)
        words = [word("防御",(60,87,70,43)), word("离开",(1112,87,64,36)),
                 word("自动选车",(150,645,83,24)), word("开始",(1082,641,64,36)),
                 word("更换车辆",(710,500,56,14))]
        s = Sample(f,words,None,None)
        layout = dict(layout="defense_cards",status="complete",
            diagnostics=dict(expanded_slot=2,anchor=dict(kind="horizontal_map_header",slot=2),
                             cells=[(58,172),(172,906),(906,1020),(1020,1134),(1134,1248)]),
            slots=[dict(big=a,small=b) for a,b in tracks])
        parse.return_value = layout
        self.assertEqual(ranked_slot(s,{},tracks)["slot"],2)
        self.assertIsNone(ranked_slot(s,{},tracks[::-1]))
        self.assertIsNone(ranked_slot(Sample(f,words[:-1],None,None),{},tracks))
        for invalid in (dict(layout="challenge"), dict(status="incomplete"),
                        dict(diagnostics=dict(layout["diagnostics"],expanded_slot=None))):
            parse.return_value = dict(layout,**invalid)
            self.assertIsNone(ranked_slot(s,{},tracks))
        parse.return_value = layout
        f[484:530,656:821] = 0
        f[484:530,543:708] = (0,245,190)
        words[-1] = word("更换车辆",(597,500,56,14))
        self.assertIsNone(ranked_slot(s,{},tracks))

    def test_only_red_defense_control(self):
        page = board(count=1)
        page.words[1:3] = [word("防御",(790,666,56,36)),word("挑战",(1087,666,56,36))]
        page.frame[650:719,690:945] = (25,89,252)
        io = Mock()
        io.read.side_effect = [page, overview()]
        self.assertEqual(classify(open_overview(io,page,classify,day=game_day(),tickets=1)).screen.value,
                         "defense_overview")
        io.tap.assert_called_once_with((818,684), "defense_overview_failed")
        page.frame[650:719,690:945] = (0,133,250)
        io = Mock()
        with self.assertRaises(Halt):
            open_overview(io,page,classify,day=game_day(),tickets=1)
        io.tap.assert_not_called()

    @patch("ma9_agent.gauntlet_ranked_defense.read_defense_overview")
    def test_ticket_icon_price_and_tracks_rechecked(self, read):
        expected = [("city",str(i)) for i in range(5)]
        read.return_value = dict(tracks=[dict(big=a,small=b) for a,b in expected])
        for change in ("ok","icon","price","counter","blue","map","balance"):
            io = Mock()
            s = overview()
            maps = expected
            count = [word("1/5")]
            if change == "icon":
                s.frame[647:683,1116:1154] = (25,89,252)
            if change == "price":
                s.words[2]["text"] = "提升2"
            if change == "blue":
                s.frame[649:680,1160:1198] = (210,140,20)
            if change == "map":
                maps = expected[::-1]
            if change == "counter":
                count = [word("2/5")]
            if change == "balance":
                s = Sample(s.frame, s.words, s.blue-1, s.coins)
            io.ocr_fn.side_effect = [[word("1/5")], [word("1/5")], [], [word("1/5")], count, []]
            io.read.side_effect = [s, board()]
            if change == "ok":
                open_setup(io,overview(),classify,{},maps,day=game_day())
                io.tap.assert_called_once_with((1113,665), "defense_improve_failed")
            else:
                with self.assertRaises(Halt, msg=change):
                    open_setup(io,overview(),classify,{},maps,day=game_day())
                io.tap.assert_not_called()


class DefenseResultTest(unittest.TestCase):
    def test_explicit_ranked_lineup_binds_only_its_five_routes(self):
        from types import SimpleNamespace
        from ma9_agent.gauntlet_daily_fsm import GauntletActionKind as Action
        from ma9_agent.gauntlet_runtime_hooks import TDRaceHookState, _bind_race_strategy
        from ma9_agent.gauntlet_trial import fingerprint
        cat = Mock()
        doc = {"event_id":123, "status":"scouted"}
        cat.get.return_value = doc
        slots = [dict(slot=i,track=dict(big="city",small=str(i)),verified=True,vehicle_id=str(i),
                      **{"class":"D" if i<=3 else "S"}) for i in range(1,6)]
        for slot in slots[3:]:
            slot.update(zone="五区",tier="高手",reference_seconds=25.3)
        strategies = [dict(doc, slot=i,track=f"city/{i}",strategy_found=True,
                           strategy_hash=fingerprint(doc)[:12]) for i in range(1,6)]
        meta = dict(series_kind="qualification",race_slot=1,strategies=strategies)
        state = TDRaceHookState()
        dec = SimpleNamespace(action=Action.START_QUALIFICATION_RACES,metadata=meta)
        def run():
            return _bind_race_strategy(dec,state,cat,("scouted",))[0]
        self.assertIsNone(run())
        meta["ranked_defense"] = slots
        self.assertIsNone(run())
        meta["series_kind"] = "ranked_defense"
        for change in (dict(verified=False),dict(vehicle_id="2"),dict(tier="自动"),
                       dict(zone="四区"),dict(reference_seconds=0),{"class":"D"}):
            old = slots[4]
            slots[4] = dict(old,**change)
            self.assertIsNone(run())
            slots[4] = old
        self.assertIs(run(), doc)
        dec.action = Action.ADVANCE_BO5_NEXT_RACE
        for i in range(2,6):
            state.current_race_slot = i-2
            meta.update(race_slot=i,result_slot=i-1)
            self.assertIs(run(), doc)
        slots[3]["vehicle_id"] = "other"
        self.assertIsNone(run())
        dec.action = Action.START_QUALIFICATION_RACES
        meta.update(race_slot=1,result_slot=None)
        strategies[0]["strategy_hash"] = "stale"
        self.assertIsNone(run())

    def test_ranked_result_reads_right_hand_car_and_compares_both_clocks(self):
        vehicle = dict(id="car1",title="Tushek Aeon E")
        slot = dict(slot=1,vehicle_id="car1",track=dict(big="摩登城市",small="公园竞速"))
        old = "00:50.235"
        title = word("比赛#1未能提升",(68,70,230,35))
        rows = [title, word("摩登城市",(60,105,86,20)),word("公园竞速",(245,105,82,20)),
                word(old,(370,215,174,30)),word("00:52.766",(738,215,174,30)),
                word("TUSHEK",(997,150,91,20)),word("AEON E",(985,176,98,22))]
        s = Sample(np.zeros((720,1280,3),np.uint8),rows,None,None)
        def check(previous=old):
            return leg_time(s,classify,slot,[vehicle],previous=previous)
        self.assertEqual(check(),"00:52.766")
        self.assertEqual(classify(s).bo5_race_kind,"ranked_defense")
        for previous in (None,"00:50.236","00:52.766"):
            with self.assertRaises(Halt):
                check(previous)
        for bad in ("比赛#1失利","比赛#1已完成","比赛#2未能提升","比赛#1已提升"):
            title["text"] = bad
            with self.assertRaises(Halt):
                check()
        title["text"] = "比赛#1已提升"
        rows[4]["text"] = "00:35.911"
        self.assertEqual(check(),"00:35.911")
        rows.append(word("00:39.881",(738,215,174,30)))
        with self.assertRaises(Halt):
            check()

    def test_solo_clock_must_belong_to_the_expected_slot_car_and_map(self):
        vehicle = dict(id="car1",title="Tushek Aeon E")
        rows = [word("比赛#1 已完成"), word("摩登城市",(60,105,86,20)),
                word("公园竞速",(245,105,82,20)), word("00:22.849",(441,215,174,30)),
                word("TUSHEK",(736,150,91,20)), word("AEON E",(728,176,98,22))]
        s = Sample(np.zeros((720,1280,3),np.uint8),rows,None,None)
        slot = dict(slot=1,vehicle_id=vehicle["id"],track=dict(big="摩登城市",small="公园竞速"))
        self.assertEqual(leg_time(s,classify,slot,[vehicle]), "00:22.849")
        for bad in (dict(slot,slot=2),dict(slot,vehicle_id="other"),
                    dict(slot,track=dict(big="摩登城市",small="其他"))):
            with self.assertRaises(Halt):
                leg_time(s,classify,bad,[vehicle])
        rows.append(word("00:23.456",(440,210,171,34)))
        with self.assertRaises(Halt):
            leg_time(s,classify,slot,[vehicle])

    def test_submit_only_when_both_columns_and_both_frames_match(self):
        tracks = [("城市", f"赛道{i}") for i in range(5)]
        old = [f"00:4{i}.500" for i in range(5)]
        new = [f"00:3{i}.000" for i in range(5)]
        def result():
            frame = np.full((720,1280,3),255,np.uint8)
            for x in (238,1056):
                frame[647:705,x-142:x+142] = (0,245,190)
            rows = [word("防御结果",(86,170,122,30)),
                    word("保持主场时间",(152,662,172,28)), word("提交时间",(998,662,116,28))]
            for i,(big,small) in enumerate(tracks):
                y = 247+60*i
                rows.extend([word(big,(610,y-16,74,15)),word(small,(605,y,84,16)),
                             word(old[i],(420,y-14,105,28)),word(new[i],(765,y-14,105,28))])
            return Sample(frame, rows, 30000, 1234567)
        for change in ("ok","comma","mismatch","map","home","race","duplicate","amount","button"):
            second = result()
            if change in ("comma","mismatch"):
                second.words[6]["text"] = "00:30,000" if change=="comma" else "00:30,001"
            if change == "map":
                second.words[4]["text"] = "其他赛道"
            if change == "home":
                second.words[5]["text"] = old[1]
            if change == "race":
                second.words[-1]["text"] = "00:00.000"
            if change == "duplicate":
                second.words.append(second.words[-1])
            if change == "amount":
                second.words.append(word("40",(1158,657,41,26)))
            if change == "button":
                second.frame[647:705,960:1198] = 127
            io = Mock()
            io.read.side_effect = [second,board()]
            if change in ("ok","comma"):
                submit_result(io,result(),classify,tracks,old,new,day=game_day())
                io.tap.assert_called_once_with((1056,676), "defense_submit_failed")
            else:
                with self.assertRaises(Halt,msg=change):
                    submit_result(io,result(),classify,tracks,old,new,day=game_day())
                io.tap.assert_not_called()


class RankedTicketTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.io = Mock()
        self.io.budget = Budget(tmp.name)
        self.day = game_day()
        self.root = tmp.name

    def purchase(self, page, day=None):
        return fill_defense_ticket(self.io, page, classify, day=day or self.day, expected_count=0)

    def test_daily_cannot_buy_after_target_or_defense_before_target(self):
        with self.assertRaises(Halt):
            fill_daily(self.io, board(), classify)
        with self.assertRaises(Halt):
            self.purchase(board())
        completion(self.root, self.day, 22)
        for page in (board(""), board("21/22"), board("23/22"), board(count=1)):
            with self.assertRaises(Halt):
                self.purchase(page)
        with self.assertRaises(Halt):
            self.purchase(board(), "19700101")
        self.io.tap.assert_not_called()

    def test_left_blue_once_only(self):
        completion(self.root, self.day, 22)
        receipt = board(count=1, blue=29960)
        self.io.read.side_effect = [board(), quote(), quote(), receipt, receipt]
        self.assertIs(self.purchase(board()), receipt)
        self.assertEqual(self.io.budget.daily_count(), 1)
        with self.assertRaises(Halt):
            self.purchase(board())
        self.assertEqual([c.args[0] for c in self.io.tap.call_args_list], [(904,120), (360,515)])

    def test_changed_quote_or_progress_blocks_debit(self):
        completion(self.root, self.day, 22)
        self.io.read.side_effect = [board("21/22"), board(), quote(), quote("▲50")]
        with self.assertRaises(Halt):
            self.purchase(board())
        self.io.tap.assert_not_called()
        with self.assertRaises(Halt):
            self.purchase(board())
        self.assertEqual(self.io.tap.call_count, 1)
        self.assertEqual(self.io.budget.daily_count(), 0)

    def test_bad_receipt_stays_pending(self):
        completion(self.root, self.day, 22)
        self.io.read.side_effect = [board(), quote(), quote(), board(count=1, blue=29961)]
        with self.assertRaisesRegex(Halt, "receipt"):
            self.purchase(board())
        with self.assertRaisesRegex(Halt, "pending"):
            self.purchase(board())
        self.assertEqual(self.io.tap.call_count, 2)
