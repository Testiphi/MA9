"""Synthetic event-ticket panels using the project's existing small control assets."""
from pathlib import Path
import unittest

import cv2
import numpy as np

from ma9_agent.event_ticket_panel import read_full_notice, read_ticket_panel
from ma9_agent.screen_evidence import compact
from ma9_agent.viewport import bind_capture, capture_canvas, layout_of_frame, snapshot_canvas

IMAGES = Path(__file__).resolve().parents[2] / "assets/resource/image"


def row(text, x, y, w=70, h=25, score=.995):
    return dict(text=text, box=[x-w//2, y-h//2, w, h], confidence=score)


def paste(f, key, x, y, scale=1.):
    source = np.fromfile(IMAGES / "daily_events" / (key+".png"), np.uint8)
    patch = cv2.resize(cv2.imdecode(source, cv2.IMREAD_COLOR), None, fx=scale, fy=scale)
    h, w = patch.shape[:2]
    f[y:y+h, x:x+w] = patch


def shell(width, height, inset):
    f, _ = capture_canvas(np.full((height, width, 3), (24, 14, 12), np.uint8), safe_inset_left=inset)
    x, y = (width+inset)//2, height//2
    paste(f, "refill_title", x-144, y-207)
    paste(f, "refill_close", x+491, y-209)
    return f, [row("补充票券", x-48, y-176, 166, 48), row("X", x+520, y-179, 46, 46, .52)], x, y


def panel(width=1280, height=720, inset=0, left="35", right="ad_disabled", tickets="6/10"):
    f, rows, x, y = shell(width, height, inset)
    f[y-117:y-77, x-16:x+186] = (69, 0, 249)
    paste(f, "tickets", x-64, y-56, 1.45)
    rows += [row("补充等待时间", x-108, y-97, 168), row("05分45秒", x+84, y-98, 191),
             row("你想立即补满吗？", x-128, y+35, 166), row("下次免费补充：06小时10分", x+86, y+35, 236)]
    if tickets is not None:
        rows.append(row(tickets, x+59, y-31, 141, 58))
    bx, by = x-177, y+142
    f[y+70:y+100, x-348:x-6] = (75, 0, 255)
    f[y+100:y+185, x-348:x-6] = (20, 248, 194)
    paste(f, "refill_all", x-249, y+71)
    rows.append(row("所有票券", bx, y+85, 82))
    if left.isdigit():
        dx = 18 if len(left) == 1 else 29
        paste(f, "refill_blue", bx-dx-19, by-19)
        start = bx+1 if len(left) == 2 else bx+12
        for i, _ in enumerate(left):
            f[by-14:by+15, start+23*i:start+23*i+17] = (49, 30, 14)
        rows += [row("A", bx-dx, by, 13, 13, .51), row(left, bx+20, by, 54, 36)]
    else:
        for offset in (-55, -32, -9, 14, 43):
            f[by-10:by+11, bx+offset:bx+offset+13] = (49, 30, 14)
        rows.append(row(left, bx, by, 126, 34))
    if right:
        rx = x+177
        f[y+70:y+100, x+6:x+348] = (75, 0, 255)
        rows.append(row("1张票券", rx, y+85))
        dark = right == "ad_disabled"
        ink, bg = ((245, 245, 245), (43, 22, 13)) if dark else ((43, 22, 13), (245, 245, 245))
        f[y+100:y+185, x+6:x+348] = bg
        if right.startswith("ad"):
            cv2.circle(f, (rx-51, by), 12, ink, 1)
            cv2.fillConvexPoly(f, np.array([[rx-55, by-5], [rx-55, by+5], [rx-47, by]]), ink)
            cv2.putText(f, "WATCH", (rx-28, by+6), cv2.FONT_HERSHEY_SIMPLEX, .54, ink, 1)
            rows.append(row("观看广告", rx, by, 138, 36))
        elif right == "free_one":
            cv2.putText(f, "FREE", (rx-20, by+8), cv2.FONT_HERSHEY_SIMPLEX, .60, ink, 2)
            rows += [row("免费", rx, by, 57, 35), row("剩余：17/50?", rx+105, y+196, 138, 28)]

    def read(roi):
        l, t, w, h = roi
        if abs(l+w/2-bx) > 2:
            return []
        cy = t+h/2
        value = "所有票券" if abs(cy-y-85) < 2 else left if abs(cy-by) < 2 else ""
        return [dict(text=value, confidence=.998, box=roi)] if value else []
    return f, rows, read


def rewritten(rows, original, **edits):
    return [dict(r, **edits) if compact(r["text"]) == original else r for r in rows]


def notice(width, height, inset):
    f, rows, x, y = shell(width, height, inset)
    paste(f, "tickets_full", x-80, y-114)
    rows.extend([row("10/10", x+41, y-85, 117, 44),
                 row("太棒了！你的票券已满。", x-15, y+51, 260, 30),
                 row("比赛等你来战。开始比赛吧！", x-16, y+95, 315, 34)])
    return f, rows


def three_columns(width=1280, height=800, inset=0, left="25", right="ad"):
    f, rows, read = panel(width, height, inset, left, right, tickets="5/10")
    x, y = (width+inset)//2, height//2
    cards = f[y+70:y+185, x-348:x+348].copy()
    f[y+70:y+185, x-348:x+348] = (88, 43, 25)
    f[y+70:y+185, x-547:x-205] = cards[:, :342]
    f[y+70:y+185, x+205:x+547] = cards[:, -342:]
    f[y+70:y+102, x-193:x+193] = (62, 0, 245)
    f[y+76:y+97, x-58:x+59:5] = 255
    f[y+106:y+182, x-190:x+190] = (12, 212, 245)
    f[y+117:y+166, x-166:x-117] = (40, 20, 24)
    for word in rows:
        box = word["box"]
        if box[1] >= y+60:
            box[0] += -199 if box[0] < x else 199
    rows += [row("每日免费补充", x, y+88, 128), row("购买", x-59, y+132, 56, 30),
             row("传奇通行证", x-22, y+160, 129, 34), row("A", x-42, y-26, 41, 43, .85)]
    if right == "ad":
        rx, by = x+376, y+142
        cv2.circle(f, (rx-51, by), 12, (43, 22, 13), -1)
        cv2.fillConvexPoly(f, np.array([[rx-55, by-5], [rx-55, by+5], [rx-47, by]]), (255, 255, 255))
        rows.append(row("口", rx-47, by, 18, 16, .22))

    def lines(roi):
        return [dict(r, box=roi) for r in read((roi[0]+199, *roi[1:]))]
    return f, rows, lines


class EventTicketPanelTests(unittest.TestCase):
    def assert_no_offer(self, frame, words, read):
        result = read_ticket_panel(frame, words, read)
        if result:
            self.assertIsNone(result.left_point, result)
            self.assertIsNone(result.right_point, result)

    def test_left_and_right_are_independent_on_phone_tablet_and_cutout(self):
        for width, height, inset in ((1280, 720, 0), (1280, 800, 0), (1280, 882, 0), (1600, 720, 64)):
            for offer in ("35", "免费补充1", "免费补充 2"):
                for right in ("ad", "ad_disabled", "free_one", None):
                    with self.subTest(canvas=(width, height, inset), left=offer, right=right):
                        f, rows, reader = panel(width, height, inset, offer, right)
                        p = read_ticket_panel(f, rows, reader, images=IMAGES)
                        self.assertIsNotNone(p)
                        self.assertEqual(p.left, "paid" if offer.isdigit() else "free_full")
                        self.assertEqual(p.right, right or "unknown")
                        self.assertEqual(p.price, int(offer) if offer.isdigit() else None)
                        self.assertEqual(p.free_full_remaining, None if offer.isdigit() else int(offer[-1]))
                        self.assertEqual(p.free_single_remaining, 17 if right == "free_one" else None)
                        self.assertIsNone(p.right_point)
                        self.assertEqual(p.left_point, ((width+inset)//2-177, height//2+142))
                        self.assertEqual(p.close_point, ((width+inset)//2+520, height//2-179))
                        self.assertIsNone(read_full_notice(f, rows))

    def test_three_columns_only_expose_the_left_plate_and_the_close(self):
        for width, height, inset in ((1280, 720, 0), (1280, 800, 0), (1600, 720, 78)):
            for right in ("ad", "ad_disabled", None):
                with self.subTest(size=(width, height, inset), right=right):
                    f, rows, read = three_columns(width, height, inset, right=right)
                    p = read_ticket_panel(f, rows, read)
                    self.assertIsNotNone(p)
                    self.assertEqual((p.left, p.price, p.tickets), ("paid", 25, 5))
                    self.assertEqual((p.right, p.right_point), (right or "unknown", None))
                    self.assertEqual(p.left_point, ((width+inset)//2-376, height//2+142))
                    self.assertEqual(p.close_point, ((width+inset)//2+520, height//2-179))
                    self.assertIsNone(read_full_notice(f, rows))

    def test_the_pass_offer_must_remain_exact_local_and_separate(self):
        f, rows, read = three_columns()
        for extra in ("确认", "价格", "购买", "传奇通行证", "10", "购买通行证", "免费"):
            with self.subTest(extra=extra):
                self.assert_no_offer(f, [*rows, row(extra, 718, 538)], read)
        for original, replacement in (("购买", "充值"), ("购买", "确认购买"), ("传奇通行证", "商品"),
                                      ("所有票券", "每日免费补充"), ("每日免费补充", "限时特惠")):
            self.assert_no_offer(f, rewritten(rows, original, text=replacement), read)
        self.assert_no_offer(f, rewritten(rows, "购买", box=[270, 517, 54, 30]), read)
        self.assert_no_offer(f, rewritten(rows, "购买", confidence=.17), read)
        self.assert_no_offer(f, [*rows, row("购买", 226, 545)], read)
        self.assert_no_offer(f, [*rows, row("确定购买", 997, 545)], read)
        for x, y, w, h in ((448, 473, 375, 25), (447, 506, 388, 78), (133, 511, 70, 66)):
            damaged = snapshot_canvas(f)
            damaged[y:y+h, x:x+w] = 0
            self.assert_no_offer(damaged, rows, read)

    def test_three_columns_do_not_require_optional_art_or_precise_wallet_alignment(self):
        f, rows, read = three_columns(left="45", right=None)
        rows += [row("内容未知", 1053, 551)]
        p = read_ticket_panel(f, rows, read)
        self.assertEqual((p.price, p.left_point, p.right, p.right_point), (45, (264, 542), "unknown", None))
        p = read_ticket_panel(f, rows, None)
        self.assertEqual((p.left_point, p.right_point, p.close_point), (None, None, (1160, 221)))

    def test_each_valid_price_is_read_from_the_offer_and_does_not_require_a_wallet(self):
        for amount in range(5, 51, 5):
            for tickets in ("3/10", None):
                with self.subTest(price=amount, tickets=tickets):
                    f, rows, reader = panel(left=str(amount), tickets=tickets)
                    p = read_ticket_panel(f, rows, reader)
                    self.assertEqual((p.left, p.price), ("paid", amount))
                    self.assertEqual(p.tickets, 3 if tickets else None)
                    self.assertIsNotNone(p.left_point)

    def test_left_rejects_replaced_currency_and_changed_or_unsupported_amounts(self):
        f, rows, read = panel()
        for text in ("40", "$35", "35元", "A35", "35+", "免费补充1", "免费", "观看广告"):
            with self.subTest(forged=text):
                self.assert_no_offer(f, rewritten(rows, "35", text=text), read)
        for bad in ("0", "55", "9", "免费补充0", "免费补充3", "免费补充", "免费补充1+"):
            self.assert_no_offer(*panel(left=bad))
        blank = snapshot_canvas(f)
        blank[483:521, 415:453] = (20, 248, 194)
        cv2.circle(blank, (434, 502), 14, (40, 26, 11), -1)
        self.assert_no_offer(blank, rows, read)

    def test_modal_conflicts_hazard_copy_and_a_second_x_never_return_any_point(self):
        f, rows, reader = panel()
        for clue in ("买票", "确认", "确定", "取消", "补充油量", "加油", "解锁", "购买传奇通行证", "再抽",
                     "你要支付", "充值", "蓝币", "35元", "账号异常", "连接失败", "价格", "补充票券", "X", "广告"):
            with self.subTest(clue=clue):
                self.assertIsNone(read_ticket_panel(f, rows+[row(clue, 660, 323, score=.05)], reader))
        self.assertIsNone(read_ticket_panel(f, rows+[row("购", 220, 312), row("买", 264, 312)], reader))
        other = snapshot_canvas(f)
        paste(other, "refill_close", 840, 235)
        self.assertIsNone(read_ticket_panel(other, rows, reader))

    def test_title_and_cross_alone_only_close_and_no_cross_means_no_result(self):
        f, rows, reader = panel()
        p = read_ticket_panel(f, rows[:2], reader)
        self.assertEqual(p.close_point, (1160, 181))
        self.assertIsNone(p.left_point)
        self.assertIsNone(p.right_point)
        for x, y, w, h in ((492, 152, 200, 62), (1125, 145, 81, 74)):
            missing = snapshot_canvas(f)
            missing[y:y+h, x:x+w] = 0
            self.assertIsNone(read_ticket_panel(missing, rows, reader))
        self.assertIsNone(read_ticket_panel(f, rewritten(rows, "补充票券", text="补充油量"), reader))
        self.assertIsNone(read_ticket_panel(f, rows, reader, images=IMAGES / "missing"))

    def test_missing_x_text_does_not_replace_visual_proof_and_malformed_rows_fail_closed(self):
        f, rows, read = panel()
        without_x = [r for r in rows if r["text"] != "X"]
        self.assertEqual(read_ticket_panel(f, without_x, read).close_point, (1160, 181))
        for invalid in ({"text":"35", "box":[0, 0, 5]}, None, {"text":"", "box":[0, 0, 35, 35]}):
            self.assertIsNone(read_ticket_panel(f, [*rows, invalid], read))
        for invalid in (None, (), 1, [None], [{"text":"35", "box":9, "confidence":.99}]):
            self.assert_no_offer(f, rows, lambda roi: invalid)

    def test_ambiguous_right_side_can_never_grant_a_point_or_choose_the_left_side(self):
        for kind, source, fake in (("ad", "观看广告", "免费"), ("ad_disabled", "观看广告", "免费"),
                                   ("free_one", "免费", "观看广告")):
            with self.subTest(right=kind):
                f, rows, reader = panel(right=kind)
                p = read_ticket_panel(f, rewritten(rows, source, text=fake), reader)
                self.assertEqual((p.left, p.right, p.right_point), ("paid", "unknown", None))

    def test_extra_fees_even_outside_the_left_slot_are_not_lost(self):
        f, rows, reader = panel(right=None)
        for fee in ("币种:金币", "5红币", "钻石", "+", "现金"):
            self.assert_no_offer(f, [*rows, row(fee, 870, 510, score=.03)], reader)
        self.assert_no_offer(f, [*rows, row("所有票券", 942, 445)], reader)

    def test_unknown_or_overlapping_offer_does_not_create_an_action(self):
        f, rows, reader = panel(left="免费补充2", right="free_one")
        for text in ("1", "免费", "+", "5", "其他"):
            self.assert_no_offer(f, rows+[row(text, 430, 508, score=.08)], reader)
        self.assert_no_offer(f, rewritten(rows, "1张票券", box=[501, 436, 345, 25]), reader)
        self.assert_no_offer(f, rewritten(rows, "免费补充2", box=[610, 473, 184, 39]), reader)
        self.assert_no_offer(f, rewritten(rows, "所有票券", text="1张票券"), reader)
        self.assert_no_offer(f, rewritten(rows, "免费补充2", confidence=.25), reader)
        self.assert_no_offer(f, rows, None)
        for box in ((400, 477, 524, 517), (568, 301, 640, 370), (1120, 151, 1201, 218)):
            image = bind_capture(f.copy(), layout=layout_of_frame(f), overlay=box)
            self.assert_no_offer(image, rows, reader)
        offside = bind_capture(f.copy(), layout=layout_of_frame(f), overlay=(760, 458, 946, 550))
        p = read_ticket_panel(offside, rows, reader)
        self.assertEqual((p.left, p.right), ("free_full", "unknown"))

    def test_missing_masks_color_change_or_extra_ink_invalidate_the_left_action(self):
        f, rows, reader = panel()
        for x, y, w, h in ((292, 430, 342, 30), (576, 304, 56, 52), (644, 244, 179, 39),
                           (320, 462, 44, 76), (450, 478, 32, 39), (300, 486, 12, 10)):
            with self.subTest(box=(x, y, w, h)):
                damaged = snapshot_canvas(f)
                damaged[y:y+h, x:x+w] = 0
                self.assert_no_offer(damaged, rows, reader)

    def test_conflicting_incomplete_or_weak_local_lines_reject_even_when_the_button_looks_valid(self):
        f, rows, reader = panel()
        for failure in ("wrong", "weak", "missing", "multiple", "shifted"):
            calls = []

            def altered(roi):
                reply = reader(roi)
                calls.append(roi)
                if len(calls) != 3:
                    return reply
                return {"wrong": [dict(reply[0], text="25")], "weak": [dict(reply[0], confidence=.75)],
                        "missing": [], "multiple": reply*2, "shifted": [dict(reply[0], box=[2, 2, 6, 8])]}[failure]

            self.assert_no_offer(f, rows, altered)
            self.assertEqual(len(calls), 3)

    def test_paid_limit_near_refresh_and_full_meter_keep_only_the_close_location(self):
        f, rows, reader = panel()
        self.assert_no_offer(f, rewritten(rows, "05分45秒", text="09秒"), reader)
        self.assert_no_offer(f, rewritten(rows, "6/10", text="10/10"), reader)
        self.assert_no_offer(f, rows+[row("8/10", 698, 330)], reader)

    def test_full_notice_requires_receipt_words_meter_art_and_only_one_cross(self):
        for width, height, inset in ((1280, 720, 0), (1280, 800, 0), (1600, 720, 64)):
            f, rows = notice(width, height, inset)
            self.assertEqual(read_full_notice(f, rows), ((width+inset)//2+520, height//2-179))
            self.assertIsNone(read_ticket_panel(f, rows, None))
            for invalid in (rows[:-1], rows+[row("确认", 820, 338)], rows+[row("领取", 605, 423)],
                            rewritten(rows, "10/10", text="8/10"), rows+[row("10/10", 700, 310)]):
                self.assertIsNone(read_full_notice(f, invalid))
            blank = snapshot_canvas(f)
            blank[height//2-120:height//2-30, (width+inset)//2-92:(width+inset)//2+158] = 0
            self.assertIsNone(read_full_notice(blank, rows))


if __name__ == "__main__":
    unittest.main()
