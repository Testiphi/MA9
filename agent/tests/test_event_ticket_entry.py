"""Ticket entry probes use repository artwork and synthetic counters, never a device or a purchase."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock

import numpy as np

from ma9_agent import daily_event_screen as screen
from ma9_agent.event_ticket_entry import find_ticket_plus
from ma9_agent.viewport import ViewportLayout, bind_capture, layout_of_frame


IMAGES = Path(__file__).resolve().parents[2] / "assets/resource/image"
DAILY = IMAGES / "daily_events"


def word(text, box, score=.995):
    return dict(text=text, box=list(box), confidence=score)


def fixture(count, *, detail=False, width=1280, height=720, left=0, right=0, garage=False):
    frame = np.full((height, width, 3), 24, np.uint8)
    layout = ViewportLayout(width, height, width, height, 0, width, left, right)
    bind_capture(frame, layout=layout)
    frame[:55, left:width-right] = 210
    frame[:48, left:left+58] = 254
    for x, y in ((32, 28), (42, 16), (42, 40)):
        frame[y:y+4, left+x:left+x+4] = 20
    # The top bar's two real-looking green crosses are never eligible.
    for px in (width-right-494, width-right-298):
        frame[16:44, px-13:px+13] = screen._template(DAILY, "refill_plus")

    strip = screen._template(DAILY, "list_tickets_full").copy()
    x = width-right-(161 if garage else (97 if detail else 65))
    y = (184 if detail else 108) + (height-720)//8
    if count == 0:
        strip[7:42, 94:113] = 0
    elif count == 1:
        one = strip[7:42, 97:111].copy()
        strip[7:42, 94:132] = 0
        strip[7:42, 115:129] = one
    # The meter contracts on the left when the numerator goes from two digits to one.
    shift = 0 if count == 10 else 16
    ix, iy = x-122+shift, y-1
    frame[y-26:y+23, x-193:x+27] = strip
    frame[y-26:y+23, x-193:x-193+shift] = 0
    frame[y-26:y+23, x-193+shift:x-193+shift+93] = strip[:, :93]
    ico = screen._template(DAILY, "detail_tickets" if detail else "tickets")
    h, w = ico.shape[:2]
    frame[iy-h//2:iy-h//2+h, ix-w//2:ix-w//2+w] = ico
    rows = [
        word("TOUCHDRIVE" if detail else "单人奖励", (640, height-92, 153, 28)),
        word(f"{count}/10+", (ix+21, y-16, x-ix-5, 32)),
        word("35,000+", (width-right-600, 16, 120, 28)),
        word("1,000,000+", (width-right-435, 16, 151, 28)),
    ]
    return frame, rows, (x, y)


def probe(frame, rows, count=0, **kw):
    return find_ticket_plus(frame, rows, images=IMAGES, tickets=count, **kw)


class TicketEntryTests(TestCase):
    def test_hub_or_detail_only_at_the_activity_meter_across_aspect_ratios(self):
        for width, height, left, right in ((1280, 720, 0, 0), (1280, 800, 0, 0), (1560, 720, 42, 0),
                                           (1600, 720, 78, 0), (1680, 720, 0, 64)):
            for detail in (False, True):
                for count in (0, 1):
                    with self.subTest(size=(width, height), detail=detail, count=count):
                        f, rows, point = fixture(count, detail=detail, width=width, height=height,
                                                 left=left, right=right)
                        self.assertEqual(probe(f, rows, count), point)
                        self.assertEqual(probe(f, rows, count, read_line=lambda _, roi: [word(f"{count}/10", roi)]),
                                         point)
                        self.assertIsNone(probe(f, rows, 1-count))

    def test_expected_low_count_never_overrides_real_or_clipped_ten(self):
        frame, rows, _ = fixture(10, detail=True)
        for value in (None, "0", False, True, 0., -1, 2, 10, 11):
            self.assertIsNone(probe(frame, rows, value))
        for count in (0, 1):
            rows[1]["text"] = f"{count}/10+"
            self.assertIsNone(probe(frame, rows, count, read_line=lambda _, roi: [word(f"{count}/10", roi)]))
        frame, rows, _ = fixture(1)
        rows[1]["text"] = "0/10+"
        self.assertIsNone(probe(frame, rows))

    def test_fully_occluded_digit_of_a_full_meter_does_not_become_a_low_meter(self):
        for detail in (False, True):
            for count, start, stop in ((0, 94, 112), (1, 112, 132)):
                with self.subTest(detail=detail, count=count):
                    frame, rows, (cx, cy) = fixture(10, detail=detail)
                    # No OS overlay metadata. The cover has exactly the black bar's colour.
                    frame[cy-16:cy+15, cx-193+start:cx-193+stop] = 0
                    rows[1]["text"] = f"{count}/10+"
                    local = Mock(side_effect=lambda _, roi: [word(f"{count}/10", roi)])
                    self.assertIsNone(probe(frame, rows, count, read_line=local))
                    local.assert_not_called()

    def test_only_same_frame_strong_fraction_can_restore_an_omitted_l1_meter(self):
        frame, rows, point = fixture(0)
        labels = rows[:1] + rows[2:]
        self.assertIsNone(probe(frame, labels))
        lines = []

        def local(image, region):
            self.assertIs(image, frame)
            lines.append(region)
            return [word("0/10", region)]

        self.assertEqual(probe(frame, labels, read_line=local), point)
        self.assertEqual(len(set(lines)), 2)
        for bad in ("0/1", "1/10", "10/10", "0/10+", "0", ""):
            reader = Mock(side_effect=[[word("0/10", lines[0])], [word(bad, lines[1])]])
            self.assertIsNone(probe(frame, rows, read_line=reader))
        self.assertIsNone(probe(frame, labels, read_line=lambda _, box: [word("0/10", box, .93)]))
        self.assertIsNone(probe(frame, labels, read_line=lambda _, box: [word("0/10", (1, 2, 3, 4))]))
        self.assertEqual(probe(frame, labels, read_part=lambda *_: [rows[1]]), point)

    def test_multiple_counts_wrong_denominator_or_additional_symbols_are_vetoes(self):
        f, rows, (x, y) = fixture(0)
        for text in ("0/100", "3/10", "1/10+", "0/10-", "0/10++", "0/10¥", "0/8"):
            self.assertIsNone(probe(f, [dict(r, text=text) if i == 1 else r for i, r in enumerate(rows)]))
        for text in ("1/10", "0/10", "+", "4", "$", "50", "确认"):
            self.assertIsNone(probe(f, rows + [word(text, (x-58, y-13, 58, 26), .01)]))
        self.assertIsNone(probe(f, rows + [dict(text="购买", confidence=.01)]))

    def test_reject_missing_art_cross_or_denominator_and_non_ticket_crosses(self):
        f, rows, (x, y) = fixture(0)
        for region in ((x-127, x-83), (x-80, x-63), (x-61, x-47), (x-31, x-15), (x-12, x+12)):
            bad = f.copy()
            bad[y-20:y+21, region[0]:region[1]] = 0
            self.assertIsNone(probe(bad, rows))
        for replacement in ("minus", "square", "blue", "duplicate", "shift"):
            bad = f.copy()
            if replacement == "minus":
                bad[y-12:y+12, x-2:x+2] = 0
            elif replacement == "square":
                bad[y-10:y+11, x-10:x+11] = (0, 220, 184)
            elif replacement == "blue":
                bad[y-14:y+14, x-13:x+13] = (240, 110, 0)
            elif replacement == "duplicate":
                bad[y-14:y+14, x+20:x+46] = screen._template(DAILY, "refill_plus")
            else:
                bad[y-13:y+14, x-13:x+13] = 0
                bad[y-4:y+24, x-13:x+13] = screen._template(DAILY, "refill_plus")
            self.assertIsNone(probe(bad, rows), replacement)

    def test_untrusted_modal_garage_pass_fuel_and_overlay_never_open_a_quote(self):
        frame, rows, (x, y) = fixture(0)
        for label in ("补充票券", "所有票券", "立即补满", "购买", "取消", "充值", "¥68", "广告", "蓝币",
                      "补充油量", "赛季通行证", "解锁通行证", "车辆选择", "擂台资格赛", "网络异常", "精选奖励"):
            with self.subTest(label=label):
                self.assertIsNone(probe(frame, rows + [word(label, (301, 310, 206, 26), .01)]))
        garage, words, _ = fixture(0, garage=True)
        self.assertIsNone(probe(garage, words))
        dimmed = frame.copy()
        dimmed[:58] = 23
        self.assertIsNone(probe(dimmed, rows))
        for offset in (-104, -58, 0):
            bind_capture(frame, layout=layout_of_frame(frame), overlay=(x+offset-3, y-9, x+offset+8, y+10))
            self.assertIsNone(probe(frame, rows))
        self.assertIsNone(probe(None, rows))
        self.assertIsNone(probe(frame.astype(np.float32), rows))
        self.assertIsNone(find_ticket_plus(frame, rows, images=None, tickets=0))

    def test_a_hidden_modal_label_or_header_without_its_back_control_is_not_clear(self):
        f, rows, _ = fixture(0)
        no_arrow = f.copy()
        no_arrow[:48, :58] = 210
        self.assertIsNone(probe(no_arrow, rows))
        title = screen._template(DAILY, "refill_title")
        h, w = title.shape[:2]
        f[155:155+h, 488:488+w] = title
        self.assertIsNone(probe(f, rows))

    def test_meter_and_detail_cannot_share_a_frame(self):
        hub, rows, _ = fixture(1)
        detail, detail_rows, _ = fixture(1, detail=True)
        hub[148:220] = detail[148:220]
        self.assertIsNone(probe(hub, rows, 1))
        self.assertIsNone(probe(hub, detail_rows, 1))

    def test_split_number_and_plus_must_match_the_current_meter(self):
        f, rows, (x, y) = fixture(0)
        split = [word("0/", (x-84, y-13, 38, 26)), word("10", (x-47, y-13, 34, 26)),
                 word("+", (x-9, y-10, 20, 20))]
        self.assertEqual(probe(f, rows[:1] + split), (x, y))
        self.assertIsNone(probe(f, rows[:1] + split + [split[2]]))
        self.assertIsNone(probe(f, rows[:1] + [dict(split[0], text="1/"), *split[1:]],
                                read_line=lambda _, roi: [word("0/10", roi)]))

    def test_weak_ocr_inside_the_verified_icon_is_not_a_second_numerator(self):
        f, rows, (x, y) = fixture(1, detail=True)
        icon = word("4", (x-114, y-12, 16, 22), .47)
        self.assertEqual(probe(f, rows + [icon], 1), (x, y))
        self.assertIsNone(probe(f, rows + [dict(icon, box=[x-94, y-12, 29, 22])], 1))
        self.assertIsNone(probe(f, rows + [dict(icon, confidence=.96)], 1))
