"""A counter can confirm existing tickets, never authorize buying them."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock

import numpy as np

from ma9_agent import daily_event_screen as screen
from ma9_agent.device_port import CallableDevicePort
from ma9_agent.mp_observation import FrameReader
from ma9_agent.selection_runtime import ocr_roi


IMAGES = Path(__file__).resolve().parents[2] / "assets/resource/image/daily_events"


def word(text, box, score=.995):
    return dict(text=text, box=list(box), confidence=score)


def fixture(width=1280, height=720):
    frame = np.full((height, width, 3), 12, np.uint8)
    x, y = width-173, 106
    tpl = screen._template(IMAGES, "tickets")
    h, w = tpl.shape[:2]
    frame[y-h//2:y-h//2+h, x-w//2:x-w//2+w] = tpl
    frame[107:109, x+94:x+114] = (0, 235, 185)
    frame[98:118, x+103:x+105] = (0, 235, 185)
    return frame, (x, y)


class TicketFieldTests(TestCase):
    @staticmethod
    def full_detail(width=1280, height=802):
        frame = np.full((height, width, 3), 12, np.uint8)
        x, y = width-218, 196
        template = screen._template(IMAGES, "detail_tickets")
        h, w = template.shape[:2]
        frame[y-h//2:y-h//2+h, x-w//2:x-w//2+w] = template
        frame[y:y+2,x+122:x+142] = (0,235,185)
        frame[y-9:y+11,x+131:x+133] = (0,235,185)
        for dx, color in ((0, (0,230,180)), (52, (190,230,255))):
            for a, b in ((29,35), (45,59)):
                frame[y-11:y+11,x+dx+a:x+dx+b] = color
            frame[y-7:y+7,x+dx+48:x+dx+56] = 12
        frame[y-11:y+11,x+65:x+70] = (190,230,255)
        full, bare = screen.meter_fields(frame, (x,y))
        left = x+38
        def read(roi):
            for box, sign in ((full, "+"), (bare, "")):
                l, t, w, h = box
                if roi == box:
                    return [word("10/10"+sign, roi)]
                if roi == (left, t, l+w-left, h):
                    return [word("0/10"+sign, roi)]
            raise AssertionError(roi)
        clipped = word("0/10+", (left, y-16, 106, 32))
        split = [word("0/10-", (left, y-15, 89, 32), .89),
                 word("+", (x+117, y-6, 20, 17), .86)]
        return frame, (x, y), read, [clipped], split

    def test_missing_leading_stroke_needs_previous_full_meter_and_four_exact_lines(self):
        for h in (802, 960):
            frame, (x, y), read, clipped, split = self.full_detail(height=h)
            for rows in (clipped, split):
                def prove(labels=rows, f=frame, previous=10, reader=read):
                    return screen.confirm_full_detail_meter(f, labels, IMAGES, reader, previous=previous)
                seen = Mock(side_effect=read)
                self.assertTrue(prove(reader=seen))
                self.assertEqual(len(set(call.args[0] for call in seen.call_args_list)), 4)
                self.assertIsNone(screen.tickets(frame, rows, IMAGES, True, read_line=read))
                for n in (None, 0, 1, 8, 9, 10., True):
                    self.assertFalse(prove(previous=n))
                for i in range(4):
                    for bad in ("0/10", "9/10+", "10/0", "8/10", "￥", ""):
                        target = seen.call_args_list[i].args[0]
                        def wrong(roi):
                            return [word(bad, roi, .96)] if roi == target else read(roi)
                        self.assertFalse(prove(reader=wrong))
                    def other(roi):
                        return [word("1/10", roi)] if roi == target else read(roi)
                    self.assertFalse(prove(reader=other))
                for risk in ("确认", "取消", "购买", "补票", "¥", "价格", "支付", "￥99", "蓝币"):
                    self.assertFalse(prove(rows+[word(risk, (82, 590, 60, 18), .01)]))
                for conflict in ("5/10", "10/10", "2", "0/10", "+", "0/10-"):
                    self.assertFalse(prove(rows+[word(conflict, (x+66, y-9, 38, 18), .01)]))
                for l, r in ((29, 35), (45, 59), (65, 70), (81, 87), (97, 111), (122, 142)):
                    f = frame.copy()
                    f[y-12:y+12, x+l:x+r] = 12
                    self.assertFalse(prove(f=f))
                f = frame.copy()
                f[y-10:y+11, x+131:x+133] = 12
                self.assertFalse(prove(f=f))
                self.assertFalse(prove(f=frame[:720]))
            for invalid in ([split[0]], [split[0], word("+", (x+143, y-7, 20, 17))],
                            [word("0/10-", (x+38, y-15, 74, 32)), split[1]],
                            [word("0/10+", (x+27, y-15, 113, 32))]):
                self.assertFalse(prove(invalid))

    def test_ticket_recheck_does_not_use_filtered_text_or_carry_a_previous_frame(self):
        from types import SimpleNamespace
        from ma9_agent.daily_loot import Loot
        frame, (x, y), read, rows, _ = self.full_detail()
        s = object.__new__(Loot)
        s.frame, s.rows, s.directory, s.ctx = frame, rows, IMAGES, None
        s.reader = SimpleNamespace(read=lambda ctx, f, roi, **kw: read(roi) if kw.get("only_rec") else [])
        self.assertIsNone(s.current_tickets(detail=True))
        s.base = SimpleNamespace(tickets=10)
        self.assertIsNone(s.current_tickets(detail=True, rows=rows))
        self.assertEqual(s.current_tickets(detail=True), 10)
        s.frame = frame.copy()
        s.frame[y-11:y+11, x+29:x+35] = 12
        self.assertEqual(s.current_tickets(detail=True), 0)

    def test_only_a_separately_proven_icon_can_be_outside_the_field(self):
        for w, h in ((1280,720), (1280,802), (1280,960), (1600,720)):
            frame, icon = fixture(w,h)
            x, y = icon
            full, bare = screen.meter_fields(frame, icon)
            self.assertEqual(full, (x+20, 92, 98, 32))
            self.assertEqual(bare, (x+22, 94, 69, 28))
            indicator = word("4", (x-17,y-17,34,34), .12)
            visible = word("7/10+", (x+23,92,96,29))
            line = Mock(side_effect=lambda roi: [word("7/10+" if roi == full else "7/10", roi)])
            self.assertEqual(screen.tickets(frame, [visible], IMAGES, read_line=line), 7)
            line.assert_not_called()
            self.assertEqual(screen.tickets(frame,[visible,indicator],IMAGES,read_line=line),7)
            self.assertEqual([call.args[0] for call in line.call_args_list], [full,bare])
            for extra in ("购买", "确认", "$", "加油", "价格", "取消", "2/10", "0/10", "6"):
                # Even a weak digit extends into the actual numerator.
                noise = word(extra, (x+20,97,22,24), .04)
                self.assertIsNone(screen.tickets(frame, [visible,noise], IMAGES, read_line=line))
            for extra in ("确认", "购买", "支付", "￥", "4/10"):
                risk = dict(indicator, text=extra)
                self.assertIsNone(screen.tickets(frame, [visible,risk], IMAGES, read_line=line))

    def test_require_two_exact_local_reads_and_complete_meter(self):
        frame, (x,y) = fixture()
        full,bare = screen.meter_fields(frame, (x,y))
        rows = [word("9", (x+26,95,20,26)), word("/10+", (x+47,95,70,26))]
        valid = [word("9/10+",full)]
        self.assertEqual(screen.tickets(frame,rows,IMAGES,read_line=Mock(
            side_effect=[valid,[word("9/10",bare)]])), 9)
        for bad in ([], [word("9/10+",bare)], [word("9/10",full)],
                    [word("9/10",bare,.96)], [word("9/11",bare)], [word("0/10",bare)],
                    [word("9/10",bare),word("取消",bare,.1)]):
            self.assertIsNone(screen.tickets(frame,rows,IMAGES,read_line=Mock(side_effect=[valid,bad])))
        a, b = rows
        for t1,t2 in (("1","0/10+"),("9/","/10"),("09","/10+"),("9","/100+"),("9","/10-")):
            bad = [dict(a,text=t1),dict(b,text=t2)]
            self.assertIsNone(screen.tickets(frame,bad,IMAGES,read_line=Mock(return_value=valid)))

    def test_low_counters_do_not_gain_authority_from_fallback(self):
        frame, (x,y) = fixture()
        for n in range(6):
            line = Mock()
            direct = [word(f"{n}/10+", (x+23,92,96,29))]
            self.assertEqual(screen.tickets(frame,direct,IMAGES,read_line=line),n)
            line.assert_not_called()
            if n < 2:
                rows = direct + [word("4", (x-17,y-17,34,34),.1)]
                self.assertIsNone(screen.tickets(frame,rows,IMAGES,read_line=line))
                line.assert_not_called()

    def test_cross_shape_position_and_uniqueness(self):
        frame, icon = fixture()
        self.assertIsNotNone(screen.meter_fields(frame, icon))
        x, y = icon
        for change in ("dash","duplicate","filled","offset"):
            f = frame.copy()
            if change == "dash":
                f[98:118,x+103:x+105] = 0
            elif change == "duplicate":
                f[98:118,x+130:x+150] = f[98:118,x+94:x+114]
            elif change == "filled":
                f[98:118,x+94:x+114] = (0,235,185)
            else:
                f = np.roll(f, 11, axis=0)
            self.assertIsNone(screen.meter_fields(f, icon))

    def test_line_and_detector_have_distinct_cache_keys_with_same_roi(self):
        frame, icon = fixture()
        roi = screen.meter_fields(frame, icon)[0]
        seen = []
        def read(f, r, **kw):
            seen.append(kw.get("only_rec",False))
            return [word("9/10+" if seen[-1] else "9",r)]
        port = CallableDevicePort(capture_fn=lambda: frame,ocr_fn=read)
        reader = FrameReader(lambda _:frame, ocr_roi, lambda:None)
        for _ in range(2):
            reader.capture(port)
            self.assertEqual(reader.read(port, frame, roi)[0]["text"], "9")
            for _ in range(2):
                self.assertEqual(reader.read(port,frame,roi,only_rec=True)[0]["text"], "9/10+")
        self.assertEqual(seen,[False,True,False,True])

    def test_split_white_denominator_over_busy_cup_background_requires_triple_local_proof(self):
        frame, (x, y) = fixture()
        # Paint two separated lime numerator strokes so _numerator_conflict allows 10
        frame[y-11:y+11, x+29:x+35] = (0, 230, 180)
        frame[y-11:y+11, x+45:x+59] = (0, 230, 180)
        full, bare = screen.meter_fields(frame, (x, y))
        rows = [
            word("10", (x + 28, 96, 34, 21), .998),
            word("/", (x + 56, 101, 11, 12), .087),
            word("-", (x + 66, 103, 18, 5), .103),
            word("0", (x + 86, 101, 20, 14), .609),
        ]
        line = lambda roi: [word("10/10+" if roi == full else "10/10", roi, .994)]
        det = lambda roi: [word("10/10", roi, .999)] if roi == bare else []
        self.assertIsNone(screen.tickets(frame, rows, IMAGES, read_line=line))
        self.assertEqual(screen.tickets(frame, rows, IMAGES, reread=det, read_line=line), 10)
        overlap_rows = [
            word("10", (x + 28, 96, 34, 21), .998),
            word("0/10", (x + 52, 96, 55, 21), .839),
        ]
        self.assertEqual(screen.tickets(frame, overlap_rows, IMAGES, reread=det, read_line=line), 10)
        # Competing numerator digit, trailing dash over '+' cross, or low-counter <2 must still fail
        self.assertIsNone(screen.tickets(frame, rows + [word("6", (x + 24, 97, 16, 20), .2)],
                                         IMAGES, reread=det, read_line=line))
        self.assertIsNone(screen.tickets(frame, rows[:-2] + [word("-", (bare[0] + bare[2] + 6, 103, 18, 5), .2)],
                                         IMAGES, reread=det, read_line=line))
        low_rows = [word("1", (x + 32, 96, 18, 21), .998), *rows[1:]]
        low_line = lambda roi: [word("1/10+" if roi == full else "1/10", roi, .994)]
        low_det = lambda roi: [word("1/10", roi, .999)] if roi == bare else []
        self.assertIsNone(screen.tickets(frame, low_rows, IMAGES, reread=low_det, read_line=low_line))

