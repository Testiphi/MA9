"""Control placement from existing game artwork. No device or click backend."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import cv2
import numpy as np

from ma9_agent import daily_event_screen as screen, navigation
from ma9_agent.daily_loot import Loot
from ma9_agent.viewport import capture_canvas, layout_of_frame, template_scales

ROOT = Path(__file__).resolve().parents[2]
IMAGES = ROOT / "assets/resource/image"
DAILY = IMAGES / "daily_events"


def place(frame, source, scale, point):
    h, w = source.shape[:2]
    sample = cv2.resize(source, (round(w*scale), round(h*scale)))
    h, w = sample.shape[:2]
    x = min(frame.shape[1] - w, max(0, point[0] - w//2))
    y = min(frame.shape[0] - h, max(0, point[1] - h//2))
    frame[y:y+h, x:x+w] = sample
    return x+w//2, y+h//2


class ControlGeometryTests(TestCase):
    def test_home_colour_uses_distributed_white_without_moving_the_target(self):
        icon = navigation.navigation_template(ROOT)
        for w, h in ((1280,720), (1600,720), (1280,802), (1280,960)):
            for scale in template_scales(h):
                f = np.full((h, w, 3), 26, np.uint8)
                f[150:210, 710:806] = 0
                f[:50, :70] = 255
                f[198:262, 512:611] = 255
                f[-79:-24, -233:-75] = 255
                place(f, icon, scale, (w-30, 30))
                warm = np.rint(f.astype(float) * np.array([188,233,255])/255).astype(np.uint8)
                raw = warm.copy()
                self.assertTrue(navigation._home_icon(warm, icon), (w,h,scale))
                np.testing.assert_array_equal(warm, raw)
                self.assertFalse(navigation._home_icon(warm//2, icon))
                shifted = np.roll(warm, -10, axis=1)
                if w == 1600:
                    # Ultrawide uses the detected house center, including a cutout offset.
                    self.assertEqual(navigation.home_icon_point(shifted, icon), (w-40, 30))
                    self.assertEqual(navigation._home_point(shifted, icon), (w-40, 30))
                else:
                    self.assertFalse(navigation._home_icon(shifted, icon))
                if w == 1280 and h == 720:
                    boxed = cv2.copyMakeBorder(warm, 0, 0, 160, 160, cv2.BORDER_CONSTANT)
                    self.assertEqual(navigation._home_point(boxed), (1410, 30))
                    self.assertTrue(navigation._home_icon(boxed, icon))
                warm[-1, -1] = 255
                self.assertFalse(navigation._home_icon(warm, icon))
    def test_reference_controls_keep_their_center_on_all_three_tablet_scales(self):
        controls = {
            "osaka_top": (1006, 70, 1162, 171), "osaka_tower": (906, 149, 1064, 263),
            "osaka_base": (925, 330, 1075, 429), "osaka_bridge": (637, 208, 768, 326),
            "done_one_tablet": (402, 460, 514, 511), "done_two_tablet": (402, 460, 514, 511),
            "one_of_two": (403, 453, 513, 513), "home": (1220, 0, 1280, 60),
        }
        home = navigation.navigation_template(ROOT)
        for height in (720, 802, 853, 960):
            frame, layout = capture_canvas(np.full((height, 1280, 3), 27, np.uint8))
            for name, rect in controls.items():
                if height == 720 and name.endswith("_tablet"):
                    continue
                house = name == "home"
                source = home if house else screen._template(DAILY, name)
                bounds = layout.bounds_ltrb_to_canvas(rect, "right" if house else "center",
                                                       v_anchor="top" if house else "center")
                x, y, r, b = bounds
                for scale in template_scales(height, rounded=True):
                    with self.subTest(name=name, height=height, scale=scale):
                        frame[:] = 27
                        expected = place(frame, source, scale, ((x+r)//2, (y+b)//2))
                        if house:
                            self.assertTrue(navigation._home_icon(frame, source))
                            self.assertFalse(navigation._home_icon(frame//2, source))
                        else:
                            threshold = .97 if name.startswith("osaka") else .965
                            self.assertEqual(screen.match(frame, DAILY, name, bounds, threshold,
                                                          fixed_centers=True), expected)

    def test_home_index_tolerance_cannot_authorize_a_navigation_target(self):
        icon = navigation.navigation_template(ROOT)
        for height in (720, 802, 960):
            frame = np.full((height, 1280, 3), 27, np.uint8)
            for scale in template_scales(height, rounded=True):
                frame[:] = 27
                place(frame, icon, scale, (1246, 33))
                self.assertTrue(navigation._home_icon(frame, icon, discovery=True))
                self.assertFalse(navigation._home_icon(frame, icon))

    def test_event_and_loot_keep_literal_price_crops_and_reject_moved_centers(self):
        frame = np.zeros((960, 1280, 3), np.uint8)
        scale = template_scales(960, rounded=True)[-1]
        run = Loot.__new__(Loot)
        run.images, run.frame = IMAGES, frame
        for name in ("garage", "start_zero"):
            source = screen._template(IMAGES/"daily_loot", name)
            h, w = source.shape[:2]
            rect = (421, 222, 421+w, 222+h)
            for dx, dy in ((0, 0), (-1, 0), (0, 1), (1, 0), (0, -1)):
                frame[:] = 0
                pt = place(frame, source, scale, (421+w//2+dx, 222+h//2+dy))
                expected = pt if not dx and not dy and name == "garage" else None
                self.assertEqual(run.match(name, rect, .999), expected)
                self.assertIsNone(screen.match(frame, IMAGES/"daily_loot", name, rect, .999))

    def test_different_scale_duplicates_and_corrupt_assets_are_not_valid_targets(self):
        run = Loot.__new__(Loot)
        run.images = IMAGES
        run.frame = np.zeros((802, 1280, 3), np.uint8)
        source = screen._template(IMAGES/"daily_loot", "garage")
        for scale, pt in ((1., (222, 390)), (template_scales(802, rounded=True)[-1], (811, 390))):
            place(run.frame, source, scale, pt)
        area = (0, 235, 1080, 515)
        with self.assertRaisesRegex(RuntimeError, "ambiguous card"):
            run.match("garage", area, .998)
        self.assertIsNone(screen._unique_template_match(run.frame, IMAGES/"daily_loot", "garage", area, .998))
        with TemporaryDirectory() as temp:
            run.images = Path(temp)/"模板"
            folder = run.images/"daily_loot"
            folder.mkdir(parents=True)
            cv2.imencode(".png", np.full((56, 89, 3), (25, 150, 65), np.uint8))[1].tofile(folder/"flat.png")
            (folder/"broken.png").write_bytes(b"")
            for name in ("absent", "broken", "flat"):
                with self.assertRaisesRegex(RuntimeError, "missing template"):
                    run.match(name, area, .99)


class SeasonControlTests(TestCase):
    def test_season_tab_art_tracks_a_bottom_center_anchor(self):
        from ma9_agent.season_entry import season_tab_selected
        folder = IMAGES/"navigation/home/season"
        other = next(folder.glob("unselected_*.png")).stem
        for h, w, bars in ((720,1280,0), (802,1280,0), (960,1280,0), (720,1600,0), (720,1600,112)):
            frame = np.full((h,w,3), 68, np.uint8)
            if bars:
                frame[:,:bars] = frame[:,-bars:] = 0
            frame, layout = capture_canvas(frame)
            for scale in template_scales(h, rounded=True):
                for name in ("selected", other):
                    with self.subTest(h=h, w=w, bars=bars, scale=scale, name=name):
                        frame[h-120:,bars:w-bars] = 68
                        # The stored 78x62 crop contains the word alone. Paint the whole
                        # tab including its active rail and supply the measured word box.
                        x, y = ((498, 643) if layout.is_ultrawide else
                                layout.point_to_canvas((354, 673), "center", v_anchor="bottom"))
                        rows = [dict(text="赛季赛事", box=(x-39, y-31, 78, 62), confidence=.99)]
                        center = x - (59 if layout.is_ultrawide else 32)
                        frame[y-46:y+46, center-115:center+115] = 255 if name == "selected" else (124, 63, 23)
                        if name == "selected":
                            frame[y-50:y-46, center-115:center+115] = (89, 9, 238)
                        place(frame, screen._template(folder, name), scale, (x, y))
                        self.assertIs(season_tab_selected(frame, folder, layout, rows), name == "selected")
            frame[h-120:,bars:w-bars] = 68
            self.assertIsNone(season_tab_selected(frame, folder, layout))

    def test_n74_panel_and_chapter_counter_project_independent_edges(self):
        from ma9_agent import n74_entry as entry, n74_tickets
        from ma9_agent.n74 import Season, stage_cards
        for h,w,bars in ((720,1280,0),(802,1280,0),(960,1280,0),(720,1600,0),(720,1600,112)):
            raw = np.full((h,w,3), 75, np.uint8)
            if bars:
                raw[:,:bars] = raw[:,-bars:] = 0
            frame, layout = capture_canvas(raw)
            def word(text, xy, x_anchor="left", y_anchor="top", width=50):
                x,y = layout.point_to_canvas(xy, x_anchor, v_anchor=y_anchor)
                return dict(text=text, confidence=.99, box=[x-width//2, y-14, width, 28])

            button = layout.point_to_canvas((1100,532), "right", v_anchor="bottom")
            x,y,r,b = layout.bounds_ltrb_to_canvas((1017,510,1181,551), "right", v_anchor="bottom")
            frame[y:b,x:r] = (5, 245, 190)
            rows = [word("赛季赛事", (342,664), "center", "bottom"),
                    word("HYUNDAI N VISI0N 74", (204,105)), word("称霸模式", (120,171)),
                    word("HYUNDAI N VISION 74", (589,124)), word("称霸模式", (515,210)),
                    word("章节1", (1134,174), "right"), word("我的排名", (1113,217), "right"),
                    word("开始", (1103,533), "right","bottom")]
            self.assertTrue(entry.season_label(rows, frame=frame))
            self.assertEqual(entry.panel(rows,frame), ("N74章节入口",button))
            frame[y:b,x:r] = (85,215,157)  # generic CTA colours, insufficient for N74
            self.assertIsNone(entry.panel(rows,frame))
            rows[3]["text"] = "ASPARK OWL SP600"
            self.assertEqual(entry.panel(rows,frame), ("N74赛事卡", (212+bars,178)))
            if not layout.is_standard_16_9:
                self.assertIsNone(entry._season_clock(frame,rows))

            chapter = [word("HYUNDAI", (218,87)), word("N VISI0N 74", (256,123)),
                       word("155/428条件", (297,163)), word("阶段17", (351,236), "left", "center"),
                       word("补充：", (855,101), "right"), word("03分47秒", (957,101), "right"),
                       word("0/10+", (968,138), "right", width=103)]
            session = Season.__new__(Season)
            session.safe = lambda: None
            session.rows, session.text, session.frame = chapter, "章节4", frame
            self.assertEqual(session.overview(), [155,428])
            self.assertEqual(stage_cards(chapter,frame=frame), {17:326+bars})
            place(frame, screen._template(DAILY, "tickets"), 1., layout.point_to_canvas((896,140), "right"))
            self.assertEqual(n74_tickets.chapter_tickets(frame, chapter, DAILY), (0,227))
            self.assertIsNone(n74_tickets.chapter_tickets(frame, chapter+[word("3/10+",(960,133),"right")], DAILY))

    def test_season_checks_require_consecutive_frames_and_unchanged_geometry(self):
        from unittest.mock import Mock, patch
        from ma9_agent import n74_entry as entry, season_entry as season
        from ma9_agent.viewport import action_layout

        frame = np.full((720,1600,3), 68, np.uint8)
        first, _ = capture_canvas(frame)
        changed = frame.copy()
        changed[:,:112] = changed[:,-112:] = 0
        second, _ = capture_canvas(changed)
        self.assertNotEqual(action_layout(first), action_layout(second))
        self.assertIsNone(action_layout(np.zeros((1904,3040,3), np.uint8)))
        self.assertIsNone(action_layout(np.zeros((720,1280,3), np.float32)))
        rows = [dict(text="赛季赛事",box=[472,638,70,38],confidence=.99)]
        for module, enter in ((entry, entry.open_from_home),
                              (season, lambda s: season.open_season_event(s,kind="special_event"))):
            session = Mock(root=ROOT, bundle_root=ROOT, images=IMAGES, frame=first, rows=rows)
            session.read.side_effect = lambda *_: setattr(session, "frame", second)
            with patch.object(module, "guard_reason", return_value=None), \
                    patch.object(entry, "read_balances", return_value=(5,20)), \
                    patch.object(module, "route", return_value=("ready","main_tabs")), \
                    patch.object(module, "season_tab_selected", return_value=False):
                with self.assertRaisesRegex(RuntimeError,"画面尺寸变化"):
                    enter(session)
            if module is entry:
                session.tap.assert_not_called()
            else:
                # Season entry may switch tabs, never select an event card on unstable frames.
                self.assertLessEqual(session.tap.call_count, 2)
                for call in session.tap.call_args_list:
                    self.assertEqual(call.args[-1], "切换赛季赛事")
            session.tap.reset_mock()
            session.swipe.assert_not_called()
            session.frame = first
            session.read.side_effect = None
            with patch.object(module, "guard_reason", return_value=None), \
                    patch.object(entry, "read_balances", return_value=(5,20)), \
                    patch.object(module, "route", return_value=("ready","main_tabs")), \
                    patch.object(module, "season_tab_selected", side_effect=[False,None]*13):
                with self.assertRaisesRegex(RuntimeError,"season_tab_unconfirmed"):
                    enter(session)
            if module is entry:
                session.tap.assert_not_called()
            else:
                # Season entry may switch tabs, never select an event card on unstable frames.
                self.assertLessEqual(session.tap.call_count, 2)
                for call in session.tap.call_args_list:
                    self.assertEqual(call.args[-1], "切换赛季赛事")
            session.tap.reset_mock()
            session.swipe.assert_not_called()


class FrameComparisonTests(TestCase):
    def test_changed_fraction_matches_the_original_threshold_even_at_saturation(self):
        from ma9_agent.vision import changed_fraction

        sums = np.arange(766)
        cases = np.array([np.clip(sums-i, 0, 255) for i in (0,255,510)], np.uint8).T
        frame = np.tile(cases, (3,1,1))
        other = np.zeros_like(frame)
        rng = np.random.default_rng(402)
        random_frames = rng.integers(256, size=(2,222,451,3), dtype=np.uint8)
        before = random_frames.copy()
        for left, right in ((frame,other), (other,frame), tuple(random_frames),
                            (random_frames[0,5:11,9:22],random_frames[1,5:11,9:22])):
            for threshold in (0,28,40,42,84):
                original = (cv2.absdiff(left, right).mean(axis=2) > threshold).mean()
                self.assertEqual(changed_fraction(left, right, threshold), original)
        np.testing.assert_array_equal(random_frames, before)
        self.assertEqual(changed_fraction(frame,other[1:]),1.)
        self.assertEqual(changed_fraction(frame[:0],other[:0]),1.)
        self.assertEqual(changed_fraction(None,None),1.)

    def test_controller_reuse_cannot_hide_an_anchor_change(self):
        from ma9_agent.gauntlet_guard import Halt
        from ma9_agent.mp_event_runtime import EventSession, Event
        from ma9_agent.navigation import _stable_control
        from ma9_agent.viewport import bind_capture, capture_overlay, action_layout, snapshot_canvas
        from types import SimpleNamespace

        surface = np.full((720,1600,3), 35, np.uint8)
        bind_capture(surface, overlay=(212,12,392,50))
        surface, _ = capture_canvas(surface, safe_inset_right=12)
        saved = snapshot_canvas(surface)
        self.assertEqual(action_layout(saved).safe_inset_right,12)
        self.assertEqual(capture_overlay(saved),(212,12,392,50))
        def capture(*_):
            surface[620:660,1200:1360] = (155,156,155)
            return surface
        session = EventSession(Event.TRIAL, ROOT)
        session.guard = SimpleNamespace(capture=capture)
        box = (620,1200,160,40)
        with self.assertRaisesRegex(Halt,"event_screen_changed"):
            session._unchanged(surface, [box], settlement="standings")
        self.assertFalse(_stable_control((saved, surface),box))
        self.assertTrue(_stable_control((saved, snapshot_canvas(saved)),box))
        # Same button pixels, different active edge and different input coordinate space.
        changed = saved.copy()
        changed[:,:90] = changed[:,-90:] = 0
        changed,_ = capture_canvas(changed, safe_inset_right=12)
        self.assertFalse(_stable_control((saved,changed),box))


class MultiControlTests(TestCase):
    @staticmethod
    def canvases():
        for width,height,bar in ((1280,720,0),(1280,802,0),(1280,960,0),(1600,720,0),(1600,720,112)):
            frame = np.full((height,width,3), 40, np.uint8)
            if bar:
                frame[:,:bar] = frame[:,-bar:] = 0
            frame, _ = capture_canvas(frame)
            yield frame, bar, (width-1280)//2, (height-720)//2, width-1280-bar, height-720

    @staticmethod
    def word(text, x, y, score=.99):
        return dict(text=text, confidence=score, box=[x-24,y-12,48,24])

    def test_diamond_chest_needs_the_original_crest_and_both_local_features(self):
        from ma9_agent.common_popups import classify_common_popup
        from ma9_agent.mp_event_rewards import _classic_chest_page
        from ma9_agent.device_port import StoragePaths
        storage = StoragePaths.desktop(ROOT)
        shield = cv2.imread(str(IMAGES/"navigation/loop/chest_diamond.png"))
        for height in (720,802):
            f = np.full((height,1280,3),40,np.uint8)
            f[24:183,64:180] = shield
            f[-104:-33,1018:1240] = (0,210,255)
            rows = [self.word(t,x,y) for t,x,y in (
                ("钻石",118,100),("联赛",117,131),("钻石联赛",294,91),("晋级奖励",292,53),
                ("在系列赛中晋级新联赛的奖励",379,156),("领取",1129,height-68))]
            rows += [self.word(t,x,y+(height-720)//2) for t,x,y in (
                ("钻石",626,353),("联赛",620,387),("晋级宝箱",640,472))]
            logo = dict(text="日",confidence=.97,box=[106,31,24,25])
            star = dict(text="金",confidence=.14,box=[106,66,16,10])
            def page(*marks, image=f, assets=storage):
                labels = rows+list(marks)
                popup = classify_common_popup(labels,frame=image,allow_settlement=True)
                return _classic_chest_page(image,labels,popup,"钻石",storage=assets)
            point = (1129,height-68)
            self.assertEqual(page(logo,star),point)
            self.assertEqual(page(dict(star,text="★",confidence=.95),logo),point)
            self.assertIsNone(page(logo,star,assets=None))
            self.assertIsNone(page(logo,star,star))
            self.assertIsNone(page(logo,dict(star,confidence=.60)))
            self.assertIsNone(page(logo,dict(star,box=[1110,615,16,10])))
            for label in ("¥", "6", "1元", "0", "确认", "付费", "领取", "开包", "取消", "兑换"):
                self.assertIsNone(page(logo,dict(star,text=label)),label)
            for top,bottom in ((28,55),(62,81)):
                bad = f.copy()
                bad[top:bottom,100:140] = 120
                self.assertIsNone(page(logo,star,image=bad))

    def test_classic_chest_requires_confirmed_result_clean_league_and_static_panel(self):
        from ma9_agent.common_popups import classify_common_popup
        from ma9_agent.mp_event_rewards import classic_chest_target
        from types import SimpleNamespace
        proof = dict(start_sent=True,entered=True,race_finished=True,result_confirmed=True,
                     result_evidence=["result_screen","settlement_ocr"],player_league="黄金",
                     lobby=dict(league="黄金",league_source="starting_shield"))
        ctx = SimpleNamespace()
        for f, left, dx, dy, right, bottom in self.canvases():
            f[616+bottom:687+bottom,1018+right:1240+right] = (0,210,255)
            rows = [self.word(t,x+left,y) for t,x,y in (
                ("黄金",118,100),("联赛",117,131),("黄金联赛",294,91),("晋级奖励",292,53),
                ("在系列赛中晋级新联赛的奖励",379,156))]
            rows += [self.word(t,x+dx,y+dy) for t,x,y in (
                ("黄金",626,353),("联赛",620,387),("晋级宝箱",640,472))]
            target = (1129+right,652+bottom)
            rows.append(self.word("领取",*target))
            pop = classify_common_popup(rows,frame=f,allow_settlement=True)
            def check(row=proof,first=rows,second=rows,last=f):
                grabs = iter((f.copy(),last))
                return classic_chest_target(ctx,row,f,first,pop,capture_fn=lambda _:next(grabs),
                                            ocr_fn=lambda *_:second,sleep=lambda _:None)
            self.assertEqual(check(),target)
            self.assertEqual(check(dict(proof,player_league="白银",lobby={"league":"白银"})),target)
            for field in ("start_sent","entered","race_finished","result_evidence","result_confirmed"):
                self.assertIsNone(check({k:v for k,v in proof.items() if k != field}))
            for weak in (None, ["result_screen"], ["settlement_ocr"]):
                self.assertIsNone(check(dict(proof,result_evidence=weak)))
            self.assertIsNone(check(dict(proof,promotion_claimed=True)))
            silver = [dict(w, text=w["text"].replace("黄金","白银")) for w in rows]
            next_page = dict(proof,promotion_claimed=True,promotion_claims=["黄金"])
            self.assertIsNone(check(next_page))
            self.assertEqual(check(next_page,silver,silver),target)
            for value in ("日","5","9","¥5"):
                extra = self.word(value,117+left,51,.99)
                extra["box"] = [105+left,39,24,24]
                self.assertIsNone(check(next_page,silver+[extra],silver))
            self.assertIsNone(check(proof,silver,silver))
            for wrong in (["白银"], ["黄金","黄金"], ["黄金","白银"], ["钻石","黄金"]):
                self.assertIsNone(check(dict(next_page,promotion_claims=wrong),silver,silver))
            self.assertIsNone(check(dict(next_page,lobby={"league":"黄金"}),silver,silver))
            weak = [dict(w) for w in silver]
            weak[0]["confidence"] = .902
            self.assertIsNone(check(next_page,weak,weak))
            def local_roi(_,image,roi):
                if roi == (0,0,image.shape[1],image.shape[0]):
                    return weak
                return [silver[0]]
            self.assertEqual(classic_chest_target(ctx,next_page,f,weak,pop,capture_fn=lambda _:f,
                                                 ocr_fn=local_roi,sleep=lambda _:None),target)
            self.assertIsNone(check(next_page,silver+[self.word("¥",117+left,51,.01)],silver))
            self.assertIsNone(check(dict(proof,lobby={"league":"黄金"})))
            for i in range(len(rows)):
                self.assertIsNone(check(first=rows[:i]+rows[i+1:]))
            for risk in ("¥","商店","购买","确认","取消","价格","15","领取","免费","广告","晋级宝箱","补票","兑换"):
                bad = rows+[self.word(risk,target[0]-64,target[1],.02)]
                self.assertIsNone(check(first=bad))
                self.assertIsNone(check(second=bad))
            drift = f.copy()
            drift[bottom+642:bottom+690,right+1080:right+1190] = 128
            self.assertIsNone(check(last=drift))
            self.assertIsNone(check(second=rows[:-1]+[self.word("领取",target[0]+5,target[1])]))

    def test_multiplayer_grid_keeps_divider_rows_filter_and_slot_together(self):
        from test_mp_slot_handoff import grid, TIER
        from ma9_agent.car_slots import classic_card
        from ma9_agent.mp_card_screen import scan_mp_viewport, is_owned_filter_enabled_visual
        from ma9_agent.mp_slot_screen import classic_origin, last_column
        from ma9_agent.vehicle_screen import detect_cards
        base, raw = grid()
        for frame, _, dx, dy, right, _ in self.canvases():
            # A centered list, top-centered tabs, and a top-right filter are different anchors.
            frame[80:145,dx+530:dx+1025] = base[80:145,530:1025]
            frame[dy+187:dy+667,dx+90:dx+752] = base[187:667,90:752]
            rows = [dict(w,box=[x+dx,y+dy,width,height]) for w in raw
                    for x,y,width,height in [w["box"]] if y>180]
            view = scan_mp_viewport(frame,ocr_words=rows)
            self.assertEqual(classic_origin(frame,view,rows,TIER),210+dx)
            self.assertEqual(last_column(frame,view,-dx,1),2)
            self.assertEqual(detect_cards(frame),[(210+dx,195+dy,454,227),(210+dx,432+dy,454,227)])
            for slot,y in ((1,195),(2,432)):
                chosen = classic_card(view,slot,-dx)
                self.assertEqual(chosen.safe_target,(364+dx,y+dy+138))
            self.assertTrue(is_owned_filter_enabled_visual(frame))
            cool = frame.copy()
            cool[83:131,1105+right:1154+right] = 255
            self.assertFalse(is_owned_filter_enabled_visual(cool))
            # A measured warm ceiling in several distant regions may compensate
            # white inside a control. A lone patch must not establish that ceiling.
            warm = cool.copy()
            warm[50:75,312:332] = 0
            warm[10:41,145:288] = warm[470:540,145:238] = warm[520:582,-226:-146] = 255
            warm = np.rint(warm.astype(np.float32)*[.73,.91,1.]).astype(np.uint8)
            self.assertFalse(is_owned_filter_enabled_visual(warm))

    def test_score_is_never_inferred_from_a_second_number_or_a_weak_fragment(self):
        from ma9_agent.mp_detail_match import detail_score_field, detail_identity
        from ma9_agent.vehicle_screen import current_score
        for f, _, _, _, right, _ in self.canvases():
            def field(text, confidence=.99):
                return self.word(text,941+right,141,confidence)
            self.assertEqual(detail_score_field(f,[field("3,766")]), (3766,))
            rows = [field("3,676/3,766")]
            self.assertEqual(detail_score_field(f,rows), (3676,3766))
            self.assertEqual(detail_identity(rows,frame=f)[1], 3676)
            self.assertEqual(current_score("3,676／3,766"), 3676)
            self.assertEqual(detail_score_field(f, [field("676/3,766")]), (676, 3766))
            for bad in ([field("3,766/3,676")], [field("3,676/3,766",.93)],
                        [field("/3,766")], [field("76/3,766")], rows+[field("0",.02)]):
                self.assertFalse(detail_score_field(f,bad))

    def test_multiplayer_waits_for_both_car_rows_and_wallet_before_selection(self):
        from unittest.mock import patch
        from ma9_agent import mp_runtime as mp
        for f, _, dx, dy, right, _ in self.canvases():
            moving = f.copy()
            moving[260+dy:372+dy,170+dx:480+dx] = 209
            wallet = f.copy()
            wallet[30:45,688+right:851+right] = 192
            seq = iter((f,moving,wallet,f,f))
            with patch.object(mp, "_tap", return_value=True) as tap, \
                    patch.object(mp, "_is_stopping",return_value=False), \
                    patch.object(mp,"cancellable_sleep",return_value=lambda _:None), \
                    patch.object(mp,"selected_league",return_value=0):
                ok, last = mp._enter_car_list_from_intro(None,intro_frame=f,capture_fn=lambda _:next(seq))
            self.assertTrue(ok)
            self.assertIs(last,f)
            self.assertIsNone(next(seq,None))
            tap.assert_called_once()

    def test_pale_start_only_recovers_fuel_for_a_new_observation(self):
        from ma9_agent.mp_classic_screen import detail_fuel_rows, read_mp_detail_status
        from ma9_agent.button_frames import play_pulse
        for f, _, dx, _, right, bottom in self.canvases():
            point = (1110+right,650+bottom)
            f[650+bottom:686+bottom,820+right:888+right] = (0,250,195)
            rows = [self.word("开始",*point)]
            exact = self.word("4/4",540+dx,660+bottom)
            button = f[615+bottom:690+bottom,980+right:1240+right]
            for color in ((40,40,40),(199,199,199),(0,250,195)):
                button[:] = color
                self.assertFalse(play_pulse(f,point))
            button[:] = (215,245,250)
            self.assertTrue(play_pulse(f,point))
            extra = detail_fuel_rows(f,rows,lambda _: [exact],pulse=True)
            self.assertEqual(extra,[exact])
            detail = read_mp_detail_status(f,rows+extra,require_verified_fuel=True)
            self.assertEqual((detail.fuel_cur, detail.fuel_max),(4,4))
            self.assertFalse(detail.playable)
            for token in ("补油", "购买", "确认", "50", "0/4"):
                bad = rows+[self.word(token,*point,.01)]
                self.assertFalse(detail_fuel_rows(f,bad,lambda _: self.fail("guard"),pulse=True))

    def test_fuel_needs_two_local_fractions_and_keeps_all_vetoes(self):
        from ma9_agent.mp_classic_screen import detail_fuel_rows, read_mp_detail_status
        word = self.word
        for frame, _, dx, _, right, bottom in self.canvases():
            x, y = 545+dx, 660+bottom
            frame[615+bottom:690+bottom,980+right:1240+right] = (0,250,195)
            frame[650+bottom:686+bottom,820+right:888+right] = (0,250,195)
            good = word("5/5", x, y)
            rows = [word("开始",1100+right,648+bottom), word("575",x,y)]
            det = lambda r: read_mp_detail_status(frame,r,require_verified_fuel=True)
            self.assertFalse(det(rows).playable)
            seen = []
            def local(roi):
                seen.append(roi)
                return [good]
            extra = detail_fuel_rows(frame,rows,local)
            self.assertEqual(extra,[good])
            self.assertTrue(det(rows+extra).playable)
            layout = layout_of_frame(frame)
            expected = ([layout.roi_xywh_to_canvas(zone, "stretch", v_anchor="bottom")
                         for zone in ((490,630,110,56),(494,634,106,54))] if layout.is_ultrawide
                        else [(478+dx,629+bottom,178,68),(501+dx,635+bottom,108,56)])
            self.assertEqual(seen, expected)
            self.assertEqual(rows[1]["text"],"575")
            for token in ("0/5","2/5","05","0","5/6","补油","是否","确定","99元","价格","购买"):
                risk = [rows[0], word(token, x, y, .03)]
                self.assertFalse(detail_fuel_rows(frame,risk,lambda _: self.fail("veto must precede OCR")))
            for candidate in ([word("5/6",x,y)], [word("0/5",x,y,.02),good], [word("575",x,y)],
                              [word("5/5",x,y,.89)], [word("5/5",x+120,y)], [good,word("取消",x,y,.01)],
                              [word("5/5",x+12,y)], [good,word("加油",x,y,.05)], []):
                crops = iter(([good],candidate))
                self.assertFalse(detail_fuel_rows(frame,rows,lambda _: next(crops)))
            self.assertFalse(detail_fuel_rows(frame,rows+[word("50",1100+right,648+bottom,.03)], local))
            self.assertFalse(detail_fuel_rows(frame,[rows[0],good],local))
            frame[615+bottom:690+bottom,980+right:1240+right] = 40
            self.assertFalse(detail_fuel_rows(frame,rows,local))
            self.assertEqual(len(seen),2)

    def test_retry_and_pause_button_follow_the_correct_anchor_with_full_screen_vetoes(self):
        from ma9_agent.mp_interruptions import _explicit_control
        from ma9_agent.mp_runtime import _verified_interrupt_target
        from ma9_agent.popup_model import CommonPopupKind as Kind
        word = self.word
        for f, _, dx, dy, right, _ in self.canvases():
            retry = (615+dx, 481+dy)
            rows = [word("连接错误",600+dx,310+dy), word("重试",*retry)]
            self.assertEqual(_explicit_control(f, rows, Kind.CONNECTION_ERROR),retry)
            for bad in ("£","确认","取消","购买","该账号从另一台设备登录","并行存取行为"):
                self.assertIsNone(_explicit_control(f, rows+[word(bad,97,195,.01)], Kind.CONNECTION_ERROR))
            # Split price, in reverse OCR order, on the same baseline.
            self.assertIsNone(_explicit_control(f,rows+[word("买",145,173,.1),word("购",97,173,.1)],
                                                Kind.CONNECTION_ERROR))
            for y in (216,317,422,528,634):
                f[y+dy-12:y+dy+12,970+right:1220+right] = 245
            pt = (1100+right,216+dy)
            rows = [word("退出比赛",1100+right,634+dy),word("继续比赛",*pt)]
            self.assertEqual(_verified_interrupt_target(None,f,rows,Kind.IN_RACE_PAUSE_MENU,
                             capture_fn=lambda _:f,ocr_fn=lambda *_:rows),pt)
            if right or dy > 50:
                misplaced = rows[:1]+[word("继续比赛",1100,216)]
                self.assertIsNone(_explicit_control(f,misplaced,Kind.IN_RACE_PAUSE_MENU))
            count = 0
            def recycled(_):
                nonlocal count
                count += 1
                if count == 2:
                    f[pt[1]-15:pt[1]+15,pt[0]-50:pt[0]+50] = 85
                return f
            self.assertIsNone(_verified_interrupt_target(None,f,rows,Kind.IN_RACE_PAUSE_MENU,
                              capture_fn=recycled,ocr_fn=lambda *_:rows))

    def test_server_error_accepts_only_the_verified_centered_modal(self):
        from ma9_agent.mp_runtime import _verify_match_error
        from ma9_agent.mp_interruptions import MatchProbe, Probe

        probe = MatchProbe()
        for i,(f, _, dx, dy, _, _) in enumerate(self.canvases()):
            self.assertEqual(probe.inspect(f, 12+10*i, tutorial=False), Probe.NONE)
            self.assertEqual(probe.inspect(f, 19+10*i, tutorial=False), Probe.STABLE_MODAL)
            f[214+dy:278+dy,1040+dx:1124+dx] = (90,0,240)
            rows = [self.word("服务器错误",530+dx,290+dy),self.word("无法在服务器上执行操作[3]",625+dx,366+dy)]
            self.assertIsNone(_verify_match_error(None, f, lambda _:f, lambda *_:rows))
            f[214+dy:278+dy,1040+dx:1124+dx] = 0
            from popup_fixtures import paint_close
            paint_close(f,1082+dx,246+dy,size=64)
            # An even-sized component has a half-pixel centroid. Rounding
            # after cropping can choose either of its two middle rows.
            x, y = _verify_match_error(None, f, lambda _:f, lambda *_:rows)
            self.assertLessEqual(max(abs(x-1081.5-dx),abs(y-245.5-dy)), .5)
            for cue in ("售价","是否","并行存取","确认","￥","购买"):
                self.assertIsNone(_verify_match_error(None,f,lambda _:f,lambda *_:rows+[self.word(cue,79,145,.02)]))
            def overwrite(_):
                f[335+dy:395+dy,500+dx:760+dx] = 225
                return f
            self.assertIsNone(_verify_match_error(None,f,overwrite,lambda *_:rows))

    def test_reward_card_header_and_button_are_anchored_independently(self):
        from ma9_agent.gauntlet_guard import Halt, Sample
        from ma9_agent.mp_event_rewards import promotion_card, receipt_ready, reward_layout, settlement_button
        from ma9_agent.mp_event_runtime import _split_loss_hint
        from ma9_agent.mp_result_screen import _verified_loss_result
        word = self.word
        for f, left, dx, dy, right, bottom in self.canvases():
            with self.subTest(shape=f.shape,bar=left):
                f[626+bottom:681+bottom,1034+right:1232+right]=(0,201,255)
                target = (1120+right,652+bottom)
                card = [word("菜鸟",110+left,80),word("菜鸟联赛",310+left,90),
                        word("晋级奖励",310+left,48),word("在系列赛中晋级新联赛的奖励",381+left,155),
                        word("蓝币",695+dx,270+dy),word("25",640+dx,440+dy),word("领取",*target)]
                sample = lambda rows: Sample(f,rows,None,None)
                reward = promotion_card(sample(card))
                self.assertEqual((reward.league,reward.amount,reward.target),("菜鸟",25,target))
                for cue in ("买票","6元","确认","价格","¥","广告","取消","其他设备登录"):
                    self.assertIsNone(promotion_card(sample(card+[word(cue,100,75,.01)])))
                receipt = [word("你获得了这些奖励",640+dx,85),word("蓝币",710+dx,240+dy),
                           word("25",640+dx,480+dy)]
                opening = [word("点击任意位置跳过",650+dx,650+bottom)]
                ready = receipt+[word("继续",1150+right,660+bottom)]
                self.assertFalse(receipt_ready(sample(receipt+opening),25))
                self.assertTrue(receipt_ready(sample(ready),25))
                for bad in (ready+opening, ready+[word("是否",127,126,.1)], ready+[word("￥",1102+right,653+bottom,.1)]):
                    with self.assertRaises(Halt):
                        receipt_ready(sample(bad),25)
                with self.assertRaises(Halt):
                    receipt_ready(sample(ready),15)
                rows = [word("名人堂",135+left,80),word("蓝币",718+dx,241+dy),
                        word("28",650+dx,475+dy), word("继续",*target)]
                self.assertEqual(settlement_button(f,rows,target),"showcase")
                self.assertEqual(reward_layout(rows,frame=f),((round((650+dx)/20),"蓝币","28"),))
                self.assertFalse(reward_layout(rows+[word("蓝币",605+dx,316+dy,.01)],frame=f))
                with self.assertRaises(Halt):
                    settlement_button(f,rows+[word("确定",430+dx,344+dy,.1)],target)
                with self.assertRaises(Halt):
                    settlement_button(f,rows[:2]+rows[3:],target)
                loss = [word("评级分：1,611",225+left,583+bottom), word("￥35",354+left,582+bottom)]
                self.assertTrue(_split_loss_hint(loss,1646,frame=f))
                self.assertFalse(_split_loss_hint(loss,1645,frame=f))
                self.assertIsNone(_verified_loss_result(f,loss,1646))

    def test_ad_offer_is_read_only_and_only_the_lower_refusal_can_be_a_target(self):
        from types import SimpleNamespace
        from ma9_agent.gauntlet_guard import Halt
        from ma9_agent.mp_event_rewards import rating_offer, reward_badge_wait, settlement_button

        word = self.word
        popup = SimpleNamespace(reason="unverified_spend")
        for f, left, dx, dy, right, bottom in self.canvases():
            f[618+bottom:685+bottom,930+right:1220+right]=233
            target = (1060+right,650+bottom)
            upper = (1070+right,520+bottom)
            rows = [word("比赛奖励",340+left,76),word("总金币",137+left,510+bottom),
                    word("名人堂每日经验上限",1000+right,140), word("评级分",260+left,380+bottom),
                    word("观看广告",*upper), word("错失机会",*target)]
            crest = dict(text="£",confidence=.105,box=[970+right,72,39,39])
            self.assertTrue(rating_offer(rows,frame=f))
            self.assertTrue(reward_badge_wait(rows+[crest],popup,frame=f))
            self.assertFalse(reward_badge_wait(rows+[crest,word("50",1037+right,80)],popup,frame=f))
            self.assertIsNone(settlement_button(f,rows+[crest],target))
            self.assertIsNone(settlement_button(f,rows,upper))
            self.assertEqual(settlement_button(f,rows,target),"skip_ad")
            with self.assertRaises(Halt):
                settlement_button(f,rows+[word("确认",790+dx,345+dy,.01)],target)
