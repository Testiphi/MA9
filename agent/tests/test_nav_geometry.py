"""Shared navigation coordinates, raw input round trips and two-observation rewards."""
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest import TestCase

import cv2
import numpy as np

from popup_fixtures import paint_close

from ma9_agent.device_port import CallableDevicePort, MaaDeviceAdapter
from ma9_agent.free_rewards import finish_reward_handoff, wait_missions_panel
from ma9_agent.nav_index import NavExplorer, ScreenObservation, control_allowed, identify_screen
from ma9_agent.navigation import navigation_template
from ma9_agent.reward_controls import free_pack, mission_claim, random_toss, reward_control
from ma9_agent.screen_evidence import back_arrow
from ma9_agent.viewport import action_layout, bind_capture, capture_canvas

ROOT = Path(__file__).resolve().parents[2]


def word(label, x, y, score=.99, width=54):
    return dict(text=label, box=[round(x)-width//2, round(y)-10, width, 20], confidence=score)


def image(width=1600, height=720, *, bars=0):
    frame = np.full((height, width, 3), 35, np.uint8)
    if bars:
        frame[:, :bars] = frame[:, -bars:] = 0
    return frame


def arrows(frame, left, right):
    frame[7:53, right-53:right-6] = navigation_template(ROOT)
    frame[8:48, left+58:left+222] = (44, 201, 219)
    frame[:48, left:left+58] = 245
    for x, y in ((32, 28), (42, 16), (42, 40)):
        frame[y:y+5, left+x:left+x+5] = 15


def missions(x=0, y=0):
    return [word("每日目标", x+311, y+110), word("赛季任务", x+478, y+110),
            word("章节04", x+140, y+255), word("完成任务以获得该奖励", x+530, y+220)]


def board(width=1600, height=720, bars=0, *, count="7"):
    frame = image(width, height, bars=bars)
    dx = width-bars-1280
    dy = (height-720)//2
    arrows(frame, bars, width-bars)
    rows = [word("获得特殊奖励还需", bars+310, 415+dy), word("0/48圈", bars+220, 180+dy),
            word("准备就绪", dx+1120, dy+400), word("随机日1", dx+1043, dy+524),
            word("获取", dx+1201, dy+524), word("任务", dx+1121, dy+610),
            word("0", dx+1233, dy+275, width=16)]
    if count is not None:
        rows.append(word(count, dx+1060, dy+275, width=16))
    return frame, rows


class NavigationGeometryTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def explorer(self, frames, sheets, *, fail=False, hide=None):
        self.taps = []
        def click(x, y, *_):
            self.taps.append((x, y))
            return not fail

        frames, sheets = iter(frames), iter(sheets)
        port = CallableDevicePort(
            capture_fn=lambda: next(frames, image()), ocr_fn=lambda *_: next(sheets, []),
            tap_fn=click, map_inputs_to_raw=True, sleep_fn=lambda _: None, overlay_stealth_fn=hide)
        return NavExplorer(port, self.root, bundle_root=ROOT)

    def test_full_width_ocr_keeps_edges_and_never_applies_bars_twice(self):
        for w, h, bars in ((1280, 720, 0), (1280, 802, 0), (1280, 960, 0),
                           (1600, 720, 0), (1600, 720, 112), (1734, 720, 0), (1680, 720, 200)):
            with self.subTest(size=(w,h,bars)):
                f = image(w, h, bars=bars)
                arrows(f, bars, w-bars)
                f[202:220, bars+22:bars+44] = (0, 0, 254)
                def ocr(pixels, roi):
                    self.assertEqual(roi, (0, 0, w, h))
                    self.assertEqual(pixels[211, bars+30, 2], 254)
                    return [word("¥", bars+30, 211, .03, 12)]
                port = CallableDevicePort(capture_fn=lambda: f, ocr_fn=ocr, safe_inset_left=8 if bars else 0)
                canvas, rows, obs = NavExplorer(port, self.root, bundle_root=ROOT).observe()
                self.assertTrue(obs.has_home_icon and obs.has_back_arrow)
                self.assertTrue(back_arrow(canvas))
                self.assertEqual(obs.anchors["escape:back_arrow"], [bars+38, 28])
                self.assertFalse(control_allowed(canvas, rows, (w-bars-30, 30)))

    def test_same_live_ocr_point_on_desktop_and_android_through_inverse_resize(self):
        for w, h, bars in ((1280,720,0), (1280,802,0), (1600,720,0), (1600,720,112)):
            f = image(w, h, bars=bars)
            dx, dy = (w-1280)//2, (h-720)//2
            rows = missions(dx, dy)
            raw = cv2.resize(f, (2*w, 2*h), interpolation=cv2.INTER_NEAREST)
            taps = []
            controller = SimpleNamespace(
                post_screencap=lambda: SimpleNamespace(get=lambda wait: raw),
                post_click=lambda x,y: taps.append((x,y)) or SimpleNamespace(wait=lambda: SimpleNamespace(succeeded=True)))
            context = SimpleNamespace(tasker=SimpleNamespace(controller=controller))
            ports = (
                MaaDeviceAdapter(context, sleep_fn=lambda _: None),
                CallableDevicePort(capture_fn=lambda: raw, ocr_fn=lambda *_: rows, map_inputs_to_raw=True,
                                   tap_fn=lambda x,y,*_: taps.append((x,y)) or True, sleep_fn=lambda _: None),
            )
            for port in ports:
                exp = NavExplorer(port, self.root, bundle_root=ROOT, ocr_fn=lambda _: rows)
                edge = next(e for e in exp.graph.edges if e.edge_id == "missions_tab:daily_goals")
                exp.execute_edge(edge)
            self.assertEqual(taps, [(2*(dx+311), 2*(dy+110))]*2, (w,h,bars))

    def test_second_frame_price_critical_motion_or_new_raw_size_never_grants_tap(self):
        f = image()
        rows = missions(160)
        after = [(f, rows+[word(text, 64, 220, .02)]) for text in ("¥", "是否", "价格", "确认")]
        after += [(f, rows+[word("确", 40, 310, .04, 25), word("认", 65, 310, .05, 25)]),
                  (f, rows+[word("每日目标", 585, 110)]), (f, missions(168)),
                  (image(3200,1440), rows), (image(bars=50), rows), (f, rows[1:])]
        for other, new_rows in after:
            exp = self.explorer([f,other], [rows,new_rows])
            exp.execute_edge(next(e for e in exp.graph.edges if e.edge_id == "missions_tab:daily_goals"))
            self.assertEqual(self.taps, [])
        exp = self.explorer([f,f], [rows,rows+[word("网络错误", 75, 380, .01)]])
        with self.assertRaisesRegex(RuntimeError, "critical_popup"):
            exp.execute_edge(next(e for e in exp.graph.edges if e.edge_id == "missions_tab:daily_goals"))
        self.assertEqual(self.taps, [])

    def test_stale_action_coordinates_and_failed_input_are_not_success(self):
        f, rows = image(), missions(160)
        exp = self.explorer([f,f], [rows,rows], fail=True)
        with self.assertRaisesRegex(RuntimeError, "nav_tap_failed"):
            exp.execute_edge(next(e for e in exp.graph.edges if e.edge_id == "missions_tab:daily_goals"))
        self.assertEqual(self.taps, [(471,110)] * 2)
        self.assertEqual(exp.total_edges_executed, 0)
        exp = self.explorer([f,f], [rows,rows])
        exp.execute_edge(next(e for e in exp.graph.edges if e.edge_id == "enter:season.treasure_hunt"))
        self.assertEqual(self.taps, [])

    def test_estimated_cross_is_never_a_target(self):
        f = image()
        rows = [word("此包内可能包含的物品", 420, 200), word("掉落几率", 1080, 215)]
        for labels in (rows, missions(160)):
            obs = identify_screen(f, labels)
            self.assertIsNone(obs.modal_close_x)
            self.assertIsNone(reward_control(f, labels, obs, allow_pack=True))
        f[101:131, 1326:1356] = (120, 40, 230)
        self.assertIsNone(identify_screen(f, rows).modal_close_x)
        paint_close(f, 1341, 116, size=30)
        obs = identify_screen(f, rows)
        self.assertIsNotNone(obs.modal_close_x)
        self.assertIsNone(reward_control(f, rows, obs))
        self.assertEqual(reward_control(f, rows, obs, allow_pack=True).kind, "close")


    def test_board_actions_follow_right_edge_and_require_random_coins(self):
        for w, h, bars in ((1280,720,0), (1280,802,0), (1280,960,0), (1600,720,112), (1734,720,0)):
            frame, rows = board(w,h,bars)
            obs = identify_screen(frame, rows, root=ROOT)
            self.assertEqual(obs.node_id, "season.treasure_hunt")
            self.assertEqual(obs.discovered["random_coins"], 7)
            self.assertEqual(obs.discovered["select_coins"], 0)
            toss = random_toss(frame, rows, obs)
            self.assertEqual(toss.point, (w-bars-237, 524+(h-720)//2))
            self.assertEqual(obs.anchors["open:missions.treasure_from_board"], [w-bars-159,610+(h-720)//2])
            frame2, rows2 = board(w,h,bars,count="6")
            self.assertFalse(random_toss(frame2,rows2,identify_screen(frame2,rows2,root=ROOT)).stable_with(toss))
            for count in (None, "0", "7/8", "+5", "17:30"):
                f, r = board(w,h,bars,count=count)
                self.assertIsNone(random_toss(f,r,identify_screen(f,r,root=ROOT)))
        for extra in (word("2",1380,275,.01), word("获取",1362,524,.01), word("确认",60,185,.01),
                      word("¥",70,200,.01), word("支付",1362,524,.01), word("购买",1362,524,.01)):
            f, r = board()
            r.append(extra)
            self.assertIsNone(random_toss(f,r,identify_screen(f,r,root=ROOT)))
        f, r = board()
        f[503:534,1310:1330] = (225,130,20)
        self.assertIsNone(random_toss(f,r,identify_screen(f,r,root=ROOT)))

    def test_coin_number_only_from_full_field_and_two_independent_strong_lines(self):
        for w, h, bars in ((1280,720,0), (1280,802,0), (1600,720,112), (1734,720,0)):
            frame, rows = board(w,h,bars,count=None)
            dx, dy = w-1280-bars, (h-720)//2
            cv2.rectangle(frame,(dx+983,dy+249),(dx+1034,dy+301),(25,40,222),4)
            frame[dy+263:dy+285, dx+995:dx+1018] = 245
            frame[dy+266:dy+283, dx+1056:dx+1066] = 245
            actual = []
            def read(roi):
                actual.append(roi)
                return [dict(text="7",box=roi,confidence=.993)]
            obs = identify_screen(frame, rows, root=ROOT, read_line=read)
            self.assertEqual(obs.discovered["random_coins"],7)
            self.assertEqual(len(set(actual)),2)
            for l,t,bw,bh in actual:
                self.assertTrue(l <= dx+1056 and l+bw >= dx+1066 and t <= dy+266 and t+bh >= dy+283)
            def count(data, reader):
                return identify_screen(frame, data, root=ROOT, read_line=reader).discovered["random_coins"]
            self.assertIsNone(count(rows, lambda roi: []))
            self.assertIsNone(count(rows, lambda roi: [dict(text="7",box=roi,confidence=.96)]))
            self.assertIsNone(count(rows, lambda roi: [dict(text="7",box=[1,2,3,4],confidence=.99)]))
            self.assertIsNone(count(rows, lambda roi: [dict(text="7",box=roi,confidence=.99)]*2))
            self.assertIsNone(count(rows, lambda roi: [dict(text="7" if roi==actual[0] else "8",
                                                           box=roi,confidence=.99)]))
            for text in ("8","7.0","7/8"):
                self.assertIsNone(count(rows+[word(text,dx+1061,dy+275,.30)], read))
            self.assertIsNone(count(rows+[word("是否购买",92,445,.02)], read))
            weak = rows+[word("7",dx+1061,dy+275,.76)]
            self.assertIsNone(count(weak, None))
            self.assertEqual(count(weak, read), 7)
            frame[dy+266:dy+283,dx+1041:dx+1050] = 245
            self.assertIsNone(count(rows, read))

    def test_no_paying_for_skip_or_continue_and_no_guess_in_grid(self):
        for w, h in ((1280,720), (1280,802), (1280,960), (1600,720)):
            f = image(w,h)
            for label,point,kind in (("点击任意位置跳过",(w//2,h-56),"skip"), ("继续",(w-150,h-60),"continue")):
                rows = [word("你获得了这些奖励",w//2,130), word(label,*point)]
                obs = identify_screen(f,rows)
                self.assertEqual(reward_control(f,rows,obs).kind,kind)
                self.assertEqual(reward_control(f,rows,obs).point,point)
                for danger in ("¥","购买","确认","支付","兑换","广告","取消","确定","消耗"):
                    bad = rows+[word(danger,40,240,.01)]
                    self.assertIsNone(reward_control(f,bad,obs))
                self.assertIsNone(reward_control(f,rows+[rows[-1]],obs))
                grid = [word(v,110,y) for y,v in zip((100,175,250),("高级通行证","卡牌包","每日超能包"))]
                self.assertIsNone(reward_control(f,rows+grid+[word("货币",110,315)],obs))
                self.assertIsNone(reward_control(f,rows,ScreenObservation("car.detail")))
        f = image()
        rows = [word("你获得了这些奖励",800,130),word("继续",1450,660)]
        obs = identify_screen(f,rows)
        bind_capture(f,layout=action_layout(f),overlay=(1410,635,1500,680))
        self.assertIsNone(reward_control(f,rows,obs))

    def test_handoff_needs_fresh_consecutive_safe_observations_and_restores_overlay(self):
        frame = image()
        rows = [word("你获得了这些奖励",800,130), word("继续",1440,668)]
        changed = [rows[0],word("继续",1470,668)]
        masked = rows+[word("确认",60,370,.02)]
        hidden = []
        exp = self.explorer([frame]*6, [rows,masked,rows,changed,changed,missions(160)], hide=hidden.append)
        obs = finish_reward_handoff(exp,ScreenObservation("reward.reveal"))
        self.assertEqual(obs.node_id,"missions.season")
        self.assertEqual(hidden,[True,False])
        self.assertEqual(self.taps,[(1470,668)])
        exp = self.explorer([frame]*3,[rows,masked,missions(160)])
        finish_reward_handoff(exp,ScreenObservation("reward.reveal"))
        self.assertEqual(self.taps,[])
        hidden.clear()
        exp = self.explorer([frame]*2,[rows]*2,hide=hidden.append,fail=True)
        with self.assertRaisesRegex(RuntimeError, "nav_tap_failed"):
            finish_reward_handoff(exp,ScreenObservation("reward.reveal"))
        self.assertEqual(hidden,[True,False])

    def test_claim_needs_full_list_and_unambiguous_gold_on_both_frames(self):
        frame = image()
        frame[314:394,580:1350] = (15,180,210)
        rows = [word("每日目标",471,110), word("成就",304,110), word("重置还需",255,255),
                word("领取",1290,354), word("完成每日目标",790,354)]
        good = identify_screen(frame,rows)
        self.assertEqual(good.node_id,"missions.daily_goals")
        self.assertEqual(mission_claim(frame,rows,good).point,(1290,354))
        for bgr in ((230,230,230),(0,252,166),(222,130,20)):
            alt = frame.copy()
            alt[334:374,1220:1335] = bgr
            self.assertIsNone(mission_claim(alt,rows,good))
        bad = rows+[word("跳过50",1230,354,.15)]
        exp = self.explorer([frame]*2,[bad,rows])
        self.assertFalse(wait_missions_panel(exp,"missions.daily_goals",max_polls=2)[3])
        exp = self.explorer([frame]*3,[bad,rows,rows])
        self.assertTrue(wait_missions_panel(exp,"missions.daily_goals",max_polls=3)[3])
        exp = self.explorer([frame]*2,[rows, rows[:-1]+[word("其他任务",790,354)]])
        self.assertFalse(wait_missions_panel(exp,"missions.daily_goals",max_polls=2)[3])


    def test_shop_tab_must_be_active_allowlisted_and_free_in_both_frames(self):
        allowed = ("卡牌包","狂飙寻宝","特殊赛事","多人游戏")
        for w,h,bars in ((1280,720,0),(1280,802,0),(1600,720,112),(1734,720,0)):
            f = image(w,h,bars=bars)
            x, y = w-bars-217, 353+(h-720)//2
            f[8:48,bars+75:w-bars-90] = 195
            f[238:262,bars+68:bars+180] = (14,190,220)
            f[y-23:y+23,x-97:x+97] = (15,180,215)
            rows = [word("限时商品包",bars+112,100),word("卡牌包",bars+112,175),
                    word("狂飙寻宝",bars+112,250),word("货币",bars+112,350),
                    word("免费",x,y),word("观看广告",x,y+210)]
            obs = identify_screen(f,rows)
            self.assertEqual(obs.node_id,"shop.packs")
            def pick(pixels, words, page=obs):
                return free_pack(pixels,words,page,"狂飙寻宝",allowed)
            good = pick(f,rows)
            self.assertEqual(good.point,(x,y))
            self.assertIsNone(free_pack(f,rows,obs,"特殊赛事",allowed))
            self.assertIsNone(free_pack(f,rows,obs,"狂飙寻宝",("特殊赛事",)))
            for token in ("购买","购买商品包￥98.00","观看广告","50","钻石","确认","代币"):
                self.assertIsNone(pick(f,rows+[word(token,x+28,y,.02)]))
            self.assertIsNone(pick(f,rows+[word("¥",bars+60,400,.01)]))
            for color in ((230,130,20),(10,245,180),(229,229,229)):
                copy = f.copy()
                copy[y-20:y+20,x-78:x+78] = color
                self.assertIsNone(pick(copy,rows,identify_screen(copy,rows)))
            button = f.copy()
            button[y-15:y+15,x+48:x+68] = (215,125,20)
            self.assertIsNone(pick(button,rows,identify_screen(button,rows)))
            # A priced card cannot be treated as free, even with a misleading gold highlight.
            px,py = x-426,y+210
            priced = rows+[word("购买商品包￥98.00",px,py,.99,138)]
            self.assertIsNone(pick(f,priced))
            f[py-22:py+22,px-92:px+92] = (18,235,176)
            self.assertIsNone(pick(f,priced+[word("确认",x-210,200,.03)]))
            self.assertIsNone(pick(f,priced+[word("¥",px,py,.02)]))
            self.assertIsNone(pick(f,priced+[word("售价",px+25,py-80,.03)]))
            self.assertEqual(pick(f,priced).point,(x,y))
            self.assertFalse(control_allowed(f,priced,(px,py),shop_grid=True))
            self.assertFalse(control_allowed(f,priced,(px,py-210),shop_grid=True))
            self.assertFalse(control_allowed(f,priced,(x,y)))

    def test_free_pack_preview_only_opens_when_expected_and_not_on_price_or_ad(self):
        f = image()
        rows = [word("此包内可能包含的物品",470,150),word("掉落几率",1200,180),word("免费",800,641)]
        f[611:670,694:910] = (15,180,210)
        obs = identify_screen(f,rows)
        self.assertIsNone(reward_control(f,rows,obs))
        self.assertEqual(reward_control(f,rows,obs,allow_pack=True).point,(800,641))
        for extra in ("免费","广告","领取","￥","确认","50","是否","购买"):
            self.assertIsNone(reward_control(f,rows+[word(extra,830,635,.1)],obs,allow_pack=True))
        f[625:650,735:752] = (230,124,18)
        self.assertIsNone(reward_control(f,rows,obs,allow_pack=True))

    def test_season_fallback_cannot_enter_another_event_or_use_a_single_frame(self):
        from ma9_agent.treasure_hunt import TreasureHuntSession

        f = image()
        rows = [word("狂飙寻宝",214,315)]
        obs = ScreenObservation("home.season",layout=action_layout(f))
        card = TreasureHuntSession._season_target(f,rows,obs)
        self.assertEqual(card.point,(214,315))
        self.assertIsNone(TreasureHuntSession._season_target(f,rows+[word("寻宝",208,483)],obs))
        self.assertIsNone(TreasureHuntSession._season_target(f,[word("车联",214,315)],obs))
        f[510:551,1337:1501] = (25,241,187)
        entry = [word("进入",1420,532)]
        for title in ("周末爆冲", "车联", "狂飙寻宝特殊赛事", ""):
            obs.discovered["hero_title"] = title
            self.assertIsNone(TreasureHuntSession._season_target(f,entry,obs,enter=True))
        obs.discovered["hero_title"] = "狂飙寻宝"
        self.assertIsNone(TreasureHuntSession._season_target(f,[word("开始",1420,532)],obs,enter=True))
        target = TreasureHuntSession._season_target(f,entry,obs,enter=True)
        self.assertEqual(target.point,(1420,532))
        exp = self.explorer([],[])
        exp.observe = lambda: (f,entry,obs)
        session = TreasureHuntSession(exp,mode="inspect")
        self.assertFalse(session._confirm_season_target(card))
        self.assertEqual(self.taps,[])
        self.assertTrue(session._confirm_season_target(target,enter=True))
        self.assertEqual(self.taps,[(1420,532)])

    def test_sharing_raw_buffer_does_not_preserve_previous_overlay_or_geometry(self):
        frame = image()
        f, _ = capture_canvas(frame)
        rows = [word("你获得了这些奖励",800,130),word("继续",1450,660)]
        first = reward_control(f,rows,identify_screen(f,rows))
        self.assertIsNotNone(first)
        frame[:,:88] = frame[:,-88:] = 0
        g, _ = capture_canvas(frame)
        second = reward_control(g,rows,identify_screen(g,rows))
        self.assertFalse(second.stable_with(first))

    def test_pending_reveal_cannot_be_skipped_by_back_to_back_caller_shortcuts(self):
        from ma9_agent.daily_routine import ensure_home_handoff
        frame = image()
        bad = [word("你获得了这些奖励",800,110), word("继续",1450,660),word("售价",220,450,.1)]
        exp = self.explorer([frame]*45,[bad]*45)
        data = self.root / "data/generated"
        data.mkdir(parents=True)
        (data / "vehicle_catalog.json").write_text('{"vehicles":[]}',encoding="utf8")
        self.assertFalse(ensure_home_handoff(exp.port,self.root))
        self.assertEqual(self.taps,[])
