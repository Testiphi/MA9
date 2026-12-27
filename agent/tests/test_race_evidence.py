"""Check the same UI geometry, race gates and conflict policy on both hosts."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from ma9_agent import account_conflict as conflict
from ma9_agent.n74_cards import available_goals, condition_count
from ma9_agent.season_special import season_conditions
import test_gallery_evidence as gallery
from test_gallery_evidence import LAYOUTS, label


class CounterEvidence(TestCase):
    def test_moved_skip_counter_and_regular_counter_use_their_own_badge(self):
        for w, h in LAYOUTS:
            for skip in (False, True):
                for red in (False, True, None):
                    for peak in ((188, 233, 255), (255, 255, 255)):
                        with self.subTest(size=(w, h), skip=skip, red=red, peak=peak):
                            canvas = gallery.DisplayCast.cast(w, h, peak)
                            dx, dy = (w-1280)//2, (h-720)//2
                            x = 650 + dx
                            cy = (430 if skip else 485) + dy
                            distract = (485 if skip else 430) + dy
                            title = (486 if skip else 542) + dy
                            blue, pink = (167, 100, 6), (85, 7, 250)
                            for y, bgr in ((cy, {True: pink, False: blue, None: (31, 31, 31)}[red]),
                                           (distract, blue if red else pink)):
                                canvas[y-19:y+19, x-26:x+26] = np.round(np.array(bgr)*peak/255)
                            rows = [label("0/4", (x-18, cy-10, 36, 20)),
                                    label("完成比赛", (x-50, title-12, 100, 24))]
                            if skip:
                                rows.append(label("跳过20", (x-36, 540+dy, 72, 22)))
                            gate = {}
                            cards = season_conditions(rows, canvas, required_stars=gate)
                            self.assertEqual(cards, {"完成比赛": [0, 4]})
                            self.assertEqual(gate, {} if red is False else {"完成比赛": None})
                            self.assertEqual(available_goals(cards, gate, 6, verified_only=True),
                                             cards if red is False else {})

    def test_only_recognised_counter_forms_are_shared(self):
        for daily in (True, False):
            def read(text):
                return condition_count(text, None, None, 520, (400, 458), daily=daily)
            self.assertEqual(read("2/6"), (2, 6))
            self.assertEqual(read("31/4"), (1, 4))
            self.assertEqual(read("10/100"), (10, 100) if daily else None)
            for bad in ("0/0", "11/1", "111", "60/4", "确认1/2", "购买0/4", "0/4元", "0/4/1"):
                self.assertIsNone(read(bad), bad)


class ConflictPort:
    def __init__(self, change_frame=0):
        self.buffer = np.full((802, 1280, 3), 44, np.uint8)
        self.change_frame = change_frame
        self.count = 0
        self.taps, self.messages, self.wallets = [], [], []
        self.elapsed = 0

    def capture(self):
        self.count += 1
        if self.count == self.change_frame:
            self.buffer[86:114, 86:114] = 254
        return self.buffer

    def ocr(self, frame, roi):
        assert roi == (0, 0, 1280, 802)
        return []

    def tap(self, x, y):
        self.taps.append((x, y, self.elapsed))
        return True

    def sleep(self, seconds):
        self.elapsed += seconds

    def stopping(self):
        return False

    def reconnect(self, observations):
        with patch.object(conflict, "verified_conflict_close_target", return_value=(100, 100)), \
                patch("ma9_agent.nav_index.identify_screen", side_effect=observations):
            return conflict.handle_account_conflict_reconnect(
                self, SimpleNamespace(bundle_root=None), "30m", log_fn=self.messages.append,
                on_stable_wallet=self.wallets.append)


def sight(node="home", balances=(240, 1234)):
    return SimpleNamespace(node_id=node, is_home=node=="home", has_top_bar=bool(balances),
                           balances=balances, modal_close_x=(150, 150))


class ConflictEvidence(TestCase):
    def test_reused_pixel_buffer_must_not_hide_motion(self):
        for change, why in ((2, "account_conflict_changed"), (4, "post_wait_target_unstable")):
            port = ConflictPort(change)
            self.assertEqual(port.reconnect([sight("unknown", None)]), (False, why))
            self.assertFalse(port.taps)

    def test_already_online_requires_the_same_page_but_not_wallet_without_clicks(self):
        for second in (sight(), sight("daily"), sight(balances=(240, 1235)), sight("unknown", None), sight(balances=None)):
            port = ConflictPort()
            expected = (True, "already_online") if second.is_home else (False, "post_wait_screen_changed")
            self.assertEqual(port.reconnect([sight(), second]), expected)
            self.assertEqual(port.wallets, [second.balances] if expected[0] and second.balances else [])
            self.assertFalse(port.taps)
            self.assertGreaterEqual(port.elapsed, 1800)
            self.assertTrue(any("] 顶号剩29分" in s for s in port.messages))
            self.assertTrue(any("] 顶号剩15秒" in s for s in port.messages))

    def test_confirm_before_closing_promo_and_resuming(self):
        port = ConflictPort()
        promo = sight("modal.promo", None)
        result = port.reconnect([sight("unknown", None), promo, sight("unknown", None),
                                 promo, promo, sight(), sight(balances=(240, 1235)), sight(balances=(240, 1235))])
        self.assertEqual(result, (True, "reconnected"))
        self.assertEqual(port.count, 10)
        self.assertEqual(port.wallets, [(240, 1235)])
        self.assertEqual([(x, y) for x, y, _ in port.taps], [(100, 100), (150, 150)])
        self.assertGreaterEqual(port.taps[0][2], 1800)

    def test_both_login_paths_accept_two_clean_pages_with_covered_counters(self):
        for prefix in ([], [sight("unknown", None)]):
            port = ConflictPort()
            result = port.reconnect([*prefix, sight(balances=None), sight(balances=None)])
            self.assertEqual(result, (True, "reconnected" if prefix else "already_online"))
            self.assertEqual(len(port.taps), len(prefix))
            self.assertFalse(port.wallets)

    def test_price_and_confirmation_cannot_be_ignored(self):
        for text in ("确认", "充值", "购买", "￥6", "切换账号"):
            self.assertTrue(conflict._unsafe_dialog(ConflictPort().buffer, [label(text, (600, 150, 100, 32))]), text)

class TicketEvidence(TestCase):
    def test_same_vehicle_still_requires_same_price_and_trial_on_last_read(self):
        from ma9_agent.season_special import DynamicSeasonBase
        obj = object.__new__(DynamicSeasonBase)
        obj.base = SimpleNamespace(price=0)
        obj.ready = SimpleNamespace(car="test")
        obj.unlimited_fuel = True
        for metadata in ((0, True), (1, True), (0, False), None):
            def read(_car):
                if metadata is not None:
                    obj._last_detail_meta = metadata
                return obj.ready
            obj._last_detail_meta = (0, True)
            obj.observe_detail = read
            if metadata == (0, True):
                self.assertIs(obj._launch_observation(), obj.ready)
            else:
                with self.assertRaisesRegex(RuntimeError, "票价或无限试驾状态变化"):
                    obj._launch_observation()

    def test_start_label_can_only_confirm_the_measured_price(self):
        from ma9_agent.daily_event_screen import verified_start_rows
        from ma9_agent.viewport import layout_of_frame
        for w, h in LAYOUTS:
            layout = layout_of_frame(np.zeros((h, w, 3), np.uint8))
            box = (w-185, h-85, 70, 24)
            for cost in (0, 1, 2):
                rows = [label("开始令" + str(cost), box)]
                self.assertEqual(verified_start_rows(layout, rows, cost)[0]["text"], "开始")
                self.assertIsNone(verified_start_rows(layout, rows, (cost+1) % 3))
                for invalid in ("40", "价格", "确认", "购买", "取消", "￥", "补油"):
                    self.assertIsNone(verified_start_rows(layout, rows+[label(invalid, box, .01)], cost))

    def test_reread_does_not_discard_low_confidence_or_split_warnings(self):
        from ma9_agent.daily_events import DailyEvents
        obj = object.__new__(DailyEvents)
        obj.ctx = None
        obj.frame = np.zeros((802, 1280, 3), np.uint8)
        obj._roi = lambda *a: a[0]
        for hint in ("确认", "购买", "断线", "价格", "充值"):
            words = [label(t, (490 + i*21, 661, 20, 21), .05) for i, t in enumerate(hint)]
            obj.reader = SimpleNamespace(read=lambda *a: words)
            with self.assertRaisesRegex(RuntimeError, "复读遇到风险提示"):
                obj._detail_read((478, 629, 178, 68), "center", "bottom", "油量")

    def test_receipt_requires_one_start_but_optional_result_fields_are_telemetry(self):
        from ma9_agent.android_host import _ticket_settlement
        first = dict(event="authorized_start", price=2, tickets=10, balance=[50, 120], car="X")
        end = dict(event="race_receipt", car="X", tickets_used=2, tickets_left=8, balance=[50, 222],
                   coins=100, time="00:42.182")
        for race in (True, False):
            self.assertIsNone(_ticket_settlement([], race=race, attempted=False))
        one = _ticket_settlement([first, end], race=True, attempted=True)
        self.assertEqual(one, dict(tickets_used=2, tickets_left=8, coins=100, time="00:42.182"))
        seasonal = dict(event="receipt", price=0, tickets=10, balance=[50, 222], coins=102, car="X")
        self.assertEqual(_ticket_settlement([dict(first, price=0), seasonal],
                                            race=True, attempted=True)["coins"], 102)
        for race, attempted in ((False, False), (True, False), (False, True)):
            with self.assertRaises(RuntimeError):
                _ticket_settlement([first, end], race=race, attempted=attempted)
        for logs in ([first], [end], [end, first], [first, first, end], [first, end, end], []):
            with self.assertRaises(RuntimeError):
                _ticket_settlement(logs, race=True, attempted=True)
        for errors in (dict(car="Y"), dict(balance=[49, 222]), dict(balance=[50, 90]),
                       dict(tickets_left=7), dict(tickets_used=1), dict(coins=103), dict(coins=True)):
            result = _ticket_settlement([first, dict(end, **errors)], race=True, attempted=True)
            self.assertEqual(result["tickets_used"], 2)
            self.assertNotIsInstance(result["coins"], bool)

    def test_shared_overlay_node_text(self):
        from ma9_agent.daily_loot import _overlay_action
        for action in ("prize", "result", "reward", "reward_continue_retry", "star_later", "decline"):
            self.assertTrue(_overlay_action(action).startswith("结算·"))
        self.assertIn("现有票油", _overlay_action("开赛 test · 2 票"))
        self.assertEqual(_overlay_action("查看车辆"), "查看车辆")

    def test_counter_star_column_uses_the_same_geometry_at_all_three_scales(self):
        import cv2
        from ma9_agent.n74_cards import counter_stars
        from ma9_agent.viewport import template_scales
        from test_n74_star_cards import column
        for w, h in LAYOUTS:
            for scale in template_scales(h):
                for count in (1, 3, 6):
                    with self.subTest(size=(w,h), scale=scale, count=count):
                        canvas = np.full((h, w, 3), 32, np.uint8)
                        x = w//2
                        left = x-round(174*scale)-round(21*scale)
                        top = round(h/2-142*scale)
                        panel = column(count=count)[218:410, 835:878]
                        tile = cv2.resize(panel, (round(43*scale), round(192*scale)),
                                          interpolation=cv2.INTER_NEAREST_EXACT)
                        canvas[top:top+tile.shape[0], left:left+tile.shape[1]] = tile
                        self.assertEqual(counter_stars(canvas, x), count)
                        canvas[top:top+round(45*scale), left:left+tile.shape[1]] = 32
                        self.assertEqual(counter_stars(canvas, x), 0)

def scaled_offer(h=802, which=1, offset=-17):
    import cv2
    from ma9_agent.viewport import template_scales
    from ma9_agent.popup_vision import DailyOfferLayout
    ref, base = gallery.offer()
    geom = DailyOfferLayout(template_scales(h)[which], 640, h//2+offset)
    s = geom.scale
    transform = np.array([[s, 0., geom.cx-640*s], [0., s, geom.cy-360*s]])
    frame = cv2.warpAffine(ref, transform, (1280, h))
    rows = [dict(r, box=list(geom.roi(r["box"]))) for r in base]
    return frame, rows, geom

class LoginOfferTests(TestCase):
    def test_only_the_measured_close_button_is_clicked(self):
        for h, scale, offset in ((802, 1, -17), (802, 2, 0), (852, 2, -40), (852, 1, 0), (960, 1, 24)):
            with self.subTest(height=h, scale=scale, offset=offset):
                f, words, geom = scaled_offer(h, scale, offset)
                self.assertEqual(gallery.OfferTests().replay(f, words),
                                 (1, [("click", *geom.project(1080, 118))]))

    def test_reject_drift_dark_frame_and_second_frame_spend_tokens(self):
        f, words, geom = scaled_offer()
        for text in ("90", "价格", "¥", "确定", "取消", "补充油量", "支付", "￥6"):
            blocked = words + [label(text, geom.roi((641, 379, 7, 7)), .01)]
            self.assertEqual(gallery.OfferTests().replay(f, words, new_words=blocked), (0, []))
        pieces = [label("确", (20, 60, 20, 22), .01), label("认", (42, 60, 20, 22), .01)]
        self.assertEqual(gallery.OfferTests().replay(f, words + pieces), (0, []))
        drifted, _, _ = scaled_offer(offset=-14)
        clipped = f.copy()
        clipped[109:151, 1080:1128] = (0, 225, 255)
        content_changed = f.copy()
        content_changed[350:500, 600:700] = 80
        for last in (drifted, clipped, content_changed, np.zeros_like(f)):
            self.assertEqual(gallery.OfferTests().replay(f, words, changed=last), (0, []))

    def test_reconnect_uses_the_ordinary_offer_checks_before_two_lobby_frames(self):
        from ma9_agent.device_port import AndroidContextBridge, StoragePaths
        from test_gallery_evidence import ROOT

        f, words, geom = scaled_offer()
        for mode in ("clean", "price", "moved"):
            with self.subTest(mode=mode):
                port = ConflictPort()
                clean = port.buffer.copy()
                frames = iter([clean, clean, f, f, scaled_offer(offset=0)[0] if mode == "moved" else f,
                               clean, clean, clean])
                readings = iter([[], [], words, words + ([label("价格", (420, 250, 35, 17))] if mode=="price" else []),
                                 [], []])
                port.capture = lambda: next(frames)
                port.ocr = lambda *_: next(readings)
                port.tap = lambda x,y,**kw: not port.taps.append((x, y))
                storage = StoragePaths.desktop(ROOT)
                ctx = AndroidContextBridge(port, storage=storage)
                with patch.object(conflict, "verified_conflict_close_target", return_value=(100, 100)), \
                        patch("ma9_agent.nav_index.identify_screen", side_effect=[sight(), sight()]) as lobby:
                    outcome = conflict.handle_account_conflict_reconnect(port, storage, "immediate", context=ctx)
                if mode == "clean":
                    self.assertEqual(outcome, (True, "reconnected"))
                    self.assertEqual(lobby.call_count, 2)
                    self.assertEqual(port.taps, [(100, 100), geom.project(1080, 118)])
                else:
                    self.assertEqual(outcome, (False, "reconnect_offer_unverified"))
                    self.assertEqual(port.taps, [(100, 100)])

    def test_vehicle_evidence_must_cover_all_art_and_never_a_price(self):
        f, words, geom = scaled_offer()
        box = geom.roi((769, 345, 310, 135))
        letters = words+[label("ZD", box, .31)]
        self.assertEqual(gallery.OfferTests().replay(f, letters, new_words=words),
                         (1, [("click", *geom.project(1080, 118))]))
        for value in ("90", "OK", "NO", "AD", "9A", "订购", "价格", "$", "确认", "9.9"):
            self.assertEqual(gallery.OfferTests().replay(f, words+[label(value, box, .01)]), (0, []))
        other = f.copy()
        other[392:418, 788:812] = 0
        self.assertEqual(gallery.OfferTests().replay(other, letters), (0, []))
        warm = np.rint(f.astype(float)*np.array([188, 233, 255])/255).astype(np.uint8)
        self.assertEqual(gallery.OfferTests().replay(warm, letters),
                         (1, [("click", *geom.project(1080, 118))]))

    def test_clean_panel_never_uses_covered_pixels_or_leaks_hidden_state(self):
        from ma9_agent.viewport import bind_capture
        from ma9_agent.navigation import recover_navigation
        from test_gallery_evidence import ROOT, _FakeController, _FakeContext, StoragePaths

        f, words, geom = scaled_offer()
        dirty = f.copy()
        dirty[65:101, 300:500] = 40
        bind_capture(dirty, overlay=(300, 65, 500, 101))
        for mode in ("price", "drifted", "exception", "visible", "accepted"):
            with self.subTest(mode=mode):
                switches, trace = [], {}
                controller = _FakeController()
                ctx = _FakeContext(controller)
                ctx.set_overlay_stealth = lambda flag: not switches.append(flag)

                def capture(_):
                    if not switches or mode == "visible":
                        return dirty
                    if mode == "drifted":
                        return scaled_offer(offset=-8)[0]
                    if mode == "exception":
                        raise RuntimeError("capture failed")
                    if controller.actions:
                        return np.zeros_like(f)
                    return f

                def ocr(_, image, *args, **kw):
                    self.assertIsNot(image, dirty)
                    if mode == "price":
                        return words + [label("确认", (440, 370, 38, 22))]
                    return words

                def run():
                    return recover_navigation(ctx, ROOT, "daily", capture=capture, ocr=ocr,
                                              sleep=lambda x: None, report=trace)

                with patch("ma9_agent.vision_nodes.recognition_storage", return_value=StoragePaths.desktop(ROOT)):
                    if mode == "exception":
                        with self.assertRaisesRegex(RuntimeError, "capture failed"):
                            run()
                    else:
                        run()
                self.assertEqual(switches, [True, False])
                expected = [("click", *geom.project(1080, 118))] if mode=="accepted" else []
                self.assertEqual(controller.actions, expected)


class GalleryHeadingAndMeter(TestCase):
    def test_real_line_positions_are_joined_only_to_a_full_hunt_name(self):
        from ma9_agent import daily_event_screen as s
        frame = np.zeros((802, 1280, 3), np.uint8)
        cars = [{"title": s.GTR50}]
        prefix = label("寻车赛事：", (85, 210, 192, 44))
        model = label("NISSAN GTR-50", (284, 208, 337, 44))
        design = label("Italdesign", (80, 253, 225, 56))
        def title(*rows):
            return s.event_title(rows, cars, True, frame=frame)
        self.assertEqual(title(model, design, prefix), s.GTR50)
        self.assertEqual(title(label("寻车赛事：NISSANGTR-50", (86, 209, 531, 41)), design), s.GTR50)
        for other in (label("Italdesign", (515,253,225,56)), label("Italdesign", (80,253,225,56), .74),
                      label("Italdesign", (80,294,225,56)), label("购买Italdesign", (80,253,225,56))):
            self.assertIsNone(title(prefix, model, other))
        self.assertIsNone(title(prefix, model))
        self.assertIsNone(title(prefix, model, design, design))
        self.assertIsNone(title(model, design))
        self.assertIsNone(s.event_title([prefix, model, design], cars, True))

    def test_clipped_header_is_only_a_box_and_cannot_change_any_resource(self):
        from ma9_agent import daily_event_screen as s
        from test_meter_vision import fixture, word, IMAGES
        frame, (x, y) = fixture(1280, 802)
        frame[95:121,x+92:x+117] = 12
        frame[107:109,x+116:x+136] = (0,235,185)
        frame[98:118,x+125:x+127] = (0,235,185)
        for dx, color in ((0, (0,230,180)), (52, (190,230,255))):
            for a, b in ((29,35),(45,59)):
                frame[97:119,x+dx+a:x+dx+b] = color
            frame[101:115,x+dx+48:x+dx+56] = 12
        frame[97:119,x+65:x+70] = (190,230,255)
        full, bare = s.meter_fields(frame, (x,y))
        def read(roi):
            return [word("10/10+" if roi == full else "10/10", roi)]
        def proof(rows, reader=read):
            return s.clipped_gallery_meter_box(frame, rows, IMAGES, reader)
        clipped = [word("0/10+", (x+38,94,101,27))]
        self.assertIsNone(s.tickets(frame, clipped, IMAGES, read_line=read))
        self.assertEqual(proof(clipped), (full[1], full[0], full[2], full[3]))
        self.assertIsNone(proof(clipped, lambda roi: [word("0/10", roi)]))
        self.assertIsNone(proof([word("0/10+", (x+27,94,112,27))]))
        for t in ("确认", "￥", "购买", "8/10", "0"):
            self.assertIsNone(proof(clipped+[word(t, (x+38,94,16,27), .1)]))
        frame[97:119,x+29:x+35] = 12
        self.assertIsNone(proof(clipped))

    def test_reused_capture_buffer_does_not_hide_a_moving_entry(self):
        from ma9_agent.daily_events import DailyEvents
        s = object.__new__(DailyEvents)
        s.frame = np.zeros((802,1280,3),np.uint8)
        s.rows = []
        s.safe = lambda: None
        s.gallery = lambda: True
        s.current_tickets = lambda: 10
        def move(_):
            s.frame[723:747,1124:1220] ^= 255
        s.read = move
        with patch("ma9_agent.daily_events.read_balances",return_value=(1,2)):
            with self.assertRaisesRegex(RuntimeError,"未连续确认"):
                s._confirm_gallery_entry((1172,735), "D", lambda: "D", lambda: (1172,735))

    def test_separate_prefix_and_brand_are_sorted_by_baseline_and_real_overlap(self):
        from ma9_agent import daily_event_screen as s
        f = np.zeros((802,1280,3),np.uint8)
        cars = [{"title":s.GTR50}]
        model = label("NISSAN GTR-50 Italdesign", (226,130,506,50))
        def title(prefix, x=54, score=.99):
            return s.event_title([model, label(prefix,(x,135,196,41),score)], cars, frame=f)
        self.assertEqual(title("寻车赛事："), s.GTR50)
        self.assertEqual(title("寻车赛事：N"), s.GTR50)
        self.assertIsNone(title("寻车赛事：N",20))
        self.assertIsNone(title("寻车赛事：N",54,.84))
        self.assertIsNone(title("寻车赛事：B"))
        self.assertIsNone(title("寻车赛事包："))

    def test_cast_ticket_uses_the_same_numeral_and_never_normalises_away_damage(self):
        from ma9_agent import daily_event_screen as s
        from test_meter_vision import IMAGES
        for raw in (1,2):
            sample = s._template(IMAGES,"cost_"+("one" if raw == 1 else "two"))
            for w,h in LAYOUTS:
                f = gallery.DisplayCast.cast(w,h)
                y = 193 if h > 730 else 167
                region = f[y:y+34,229:287]
                region[:] = np.rint(sample * (np.array([188,233,255])/255)).astype(np.uint8)
                before = region.copy()
                self.assertEqual(s.ticket_cost(f,IMAGES),raw,(raw,w,h))
                self.assertTrue(np.array_equal(before,region))
                region[5:30,32:49] = region[0,0]
                self.assertIsNone(s.ticket_cost(f,IMAGES))

    def test_price_veto_in_the_original_event_menu_precedes_reward_filtering(self):
        from ma9_agent.daily_events import DailyEvents
        from ma9_agent.daily_condition_event import DailyConditionEventSession
        from ma9_agent.screen_risk import event_menu_warning
        f = gallery.DisplayCast.cast()
        for texts in (("确", "认"), ("价格",), ("兑换",), ("是否",), ("CAN", "CEL"),
                      ("pRiCe",), ("确定",), ("限时商品包", "传奇商店", "每日超能包")):
            rows = [label(v, (85+40*i,205,38,27), .03) for i,v in enumerate(texts)]
            self.assertTrue(event_menu_warning(f,rows))
            for klass in (DailyEvents,DailyConditionEventSession):
                s = object.__new__(klass)
                s.frame, s.rows, s.text = f, rows, "单人奖励"
                with self.assertRaisesRegex(RuntimeError,"价格"):
                    s.safe(cup=True)
            with self.assertRaisesRegex(RuntimeError,"价格"):
                s.stable()
        self.assertFalse(event_menu_warning(f,[label("寻车赛事", (52,132,500,49))]))
