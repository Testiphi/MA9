"""MP lifecycle tests with no repository output or live network."""
from __future__ import annotations

import json
import threading
import time
from unittest.mock import patch

import cv2
import numpy as np

from popup_fixtures import paint_close

from test_mp_runtime import (IsolatedMPTest, ROOT, _FakeContext, _FakeController, _make_detail_frame,
                             _make_list_frame)
from test_td_race_adapter import FakeController
from ma9_agent import mp_runtime as mp, mp_stats as ms, mp_car_selection as car_selection
from ma9_agent.common_popups import classify_common_popup, dismiss_common_popups, PopupActionKind
from ma9_agent.models import League
from ma9_agent.mp_control import cancellable_sleep
from ma9_agent.race_controller import TDControlCommand
from ma9_agent.runtime_config import RuntimeConfig
from ma9_agent.td_race_adapter import MaaTDTouchActuator
from ma9_agent.track_recognizer import TrackRecognizer

BLANK = np.zeros((720, 1280, 3), np.uint8)
INTRO = BLANK.copy()
INTRO[18:43, 648:673] = (240, 128, 20)
DETAIL = _make_detail_frame()
LIST = _make_list_frame(League.BRONZE)
HISTORICAL = ['动态奖励', 'DS E-Tense Performance', 'DS AUTOMOBILES', '「', '交易价格：', 'T80', '294', 'x2', 'MERCEDES-BENZ', 'CLK-GTR', 'C', '交易价格：', 'F40', 'x2', '图纸', 'MASERATI', 'MC12', 'C', '从这组奖励中选', '146+', '交易价格：', 'T40', '确认', 'x2$', '国纸', '一个', '31,465+', 'TOYOTA', 'GR SUPRA 2023', 'TOYOTA', 'x2', '纸', '9,215,968+', 'Peaga', 'Praga', 'BOHEMA', 'C', '交易价格：', 'T80', '我免费包！', 'x2', 'Acura', 'NSXG', 'ACURA', 'B', '円', '交']


def words(*texts):
    return [{"text": t, "confidence": .99} for t in texts]


class Reliability(IsolatedMPTest):
    def test_blue_car_on_loading_grid_only_allows_passive_observation(self):
        from ma9_agent.mp_loading import loading_grid_colour_only
        import cv2
        src = ROOT / "captures/多人游戏_赛道加载_神山垭口_坠落.png"
        frame = cv2.imdecode(np.frombuffer(src.read_bytes(), np.uint8), 1)
        frame[536:559,738:798] = (235,111,35)
        grid = [dict(text="3,997", confidence=.99, box=[x,488,64,24]) for x in (74,380,684)]
        grid += [dict(text="正在载入比赛……", confidence=.91, box=[1033,657,131,28]),
                 dict(text="FERRARI", confidence=.99, box=[650,270,120,25]),
                 dict(text="车手123", confidence=.99, box=[745,540,80,25])]
        det = mp._interruption(frame, grid)
        self.assertEqual(det.kind.value, "forbidden_purchase")
        self.assertIsNone(det.target)
        self.assertTrue(loading_grid_colour_only(frame, grid, det))
        self.assertFalse(loading_grid_colour_only(BLANK, grid, det))
        self.assertFalse(loading_grid_colour_only(frame, grid[1:], det))
        self.assertFalse(loading_grid_colour_only(frame, grid[:3], det))
        for cue in ("购买", "是否消耗", "确认", "点券", "取消", "蓝币", "¥6", "PAY"):
            self.assertFalse(loading_grid_colour_only(
                frame, grid + [dict(text=cue, confidence=.2)], det))

    def test_score_loss_glyph_requires_exact_layout_and_no_other_offer(self):
        frame = BLANK.copy()
        frame[610:680,910:1180] = (20,245,190)
        frame[573:592,335:351,2] = mp._LOSS_MASKS[0] * 185
        result = [dict(text=text, confidence=.99, box=box) for text, box in (
            ("你的排名", [42,566,120,32]), ("评级分：1,611￥35", [172,566,217,30]),
            ("你的用时", [280,615,92,30]), ("01:16.332", [281,641,160,36]),
            ("继续", [1032,631,57,32]))]
        self.assertEqual(classify_common_popup(result, frame=frame, allow_settlement=True).reason,
                         "reward_spend_overlay")
        self.assertEqual(mp._verified_loss_result(frame, result, 1646)[1:], (1611, 35))
        self.assertEqual(result[1]["text"], "评级分：1,611￥35")
        for cue in ("￥35", "购买", "取消", "消耗", "点券", "支付", "补油"):
            self.assertIsNone(mp._verified_loss_result(frame, result + words(cue), 1646))
        self.assertIsNone(mp._verified_loss_result(frame, result, 1647))
        self.assertIsNone(mp._verified_loss_result(frame, result[1:], 1646))
        frame[573:592,335:351] = 0
        self.assertIsNone(mp._verified_loss_result(frame, result, 1646))

    def test_first_series_requires_a_unique_shield_caption_dashes_and_zero(self):
        from ma9_agent.models import League
        from ma9_agent.mp_classic_screen import read_mp_lobby_status
        from ma9_agent.viewport import template_scales
        from ma9_agent.vision import load_template
        from ma9_agent.device_port import StoragePaths
        from test_mp_event_runtime import word

        folder = StoragePaths.desktop(ROOT).image_root
        for w, h in ((1280,720), (1600,720), (1280,802), (1280,960)):
            dy = h - 720
            rows = [word("幽灵系列赛", 156, 146), word("世界系列赛", 150, 187),
                    word("排行榜", 178, 650+dy), word("里程碑", 406, 650+dy),
                    word("1我的排名", 132, 603+dy), word("系列赛分数", 367, 603+dy)]
            for scale in template_scales(h):
                for league in (League.GOLD, League.PLATINUM, League.SILVER):
                    f = np.full((h, w, 3), 26, np.uint8)
                    f[571+dy:575+dy,80:90] = 255
                    f[571+dy:575+dy,94:104] = 255
                    f[559+dy:588+dy,315:333] = 255
                    f[562+dy:584+dy,320:329] = 0
                    logo = load_template(folder, f"navigation/loop/player_{league.label}.png", None)
                    logo = cv2.resize(logo, None, fx=scale, fy=scale)
                    bh,bw = logo.shape[:2]
                    f[291:291+bh,78:78+bw] = logo
                    caption = word("从这个联赛", 78+bw+14, 305)
                    def observe(extra):
                        return read_mp_lobby_status(rows + extra, frame=f, bundle_root=ROOT)
                    good = observe([caption])
                    self.assertEqual((good.league, good.league_source, good.rank_position, good.milestone_score),
                                     (league, "starting_shield", None, 0), (w,h,scale,league))
                    self.assertIsNone(observe([]).league)
                    self.assertIsNone(observe([caption, dict(caption, confidence=.96)]).league)
                    for alt in (word("青铜", 95, 318), word("1,600", 370, 570+dy, .05),
                                word("63", 121, 568+dy, .06)):
                        self.assertIsNone(observe([caption, alt]).league)
                    f[571+dy:575+dy,80:90] = 0
                    self.assertIsNone(observe([caption]).league)
                    f[571+dy:575+dy,80:90] = 255
                    f[291:291+bh,78:78+bw] = (20,156,255)
                    self.assertIsNone(observe([caption]).league)

    def test_adjacent_badge_offsets_demotion_only_on_verified_intro(self):
        from ma9_agent.models import League
        from ma9_agent.mp_classic_screen import read_mp_lobby_status
        from ma9_agent.viewport import template_scales
        from ma9_agent.vision import load_template
        from ma9_agent.device_port import StoragePaths

        root = ROOT
        badge = load_template(StoragePaths.desktop(root).image_root, "navigation/loop/player_黄金.png", None)
        self.assertIsNotNone(badge)
        for width, height in ((1280,720), (1600,720), (1280,802), (1280,960)):
            for sc in template_scales(height):
                with self.subTest(width=width, height=height, scale=sc):
                    frame = np.full((height, width, 3), 26, np.uint8)
                    token = cv2.resize(badge, None, fx=sc, fy=sc, interpolation=cv2.INTER_LINEAR)
                    top, left = round(height/2-69*sc), round(78*sc)
                    frame[top:top+token.shape[0],left:left+token.shape[1]] = token
                    rows = words("经典系列赛", "排行榜", "里程碑") + [
                        dict(text="1,175", box=[round(120*sc), height//2-65,75,30])]
                    def observe(lines):
                        return read_mp_lobby_status(lines, frame=frame, bundle_root=root)
                    self.assertEqual(observe(rows).league, League.GOLD)
                    self.assertEqual(observe(rows).league_source, "league_shield")
                    self.assertEqual(observe(rows[-1:]).league, League.SILVER)
                    self.assertEqual(observe(rows + words("白银")).league, League.SILVER)
                    frame[:, :] = 26
                    self.assertEqual(observe(rows).league, League.SILVER)
                    frame[top:top+token.shape[0],left:left+token.shape[1]] = (12,152,252)
                    self.assertEqual(observe(rows).league, League.SILVER)

    def test_diamond_badge_only_corrects_neighboring_rating_fallback(self):
        from unittest.mock import patch
        items = words("经典系列赛", "排行榜","里程碑") + [dict(text="1,611", box=[90,300,60,30])]
        self.assertEqual(mp.read_mp_lobby_status(items, frame=BLANK).league, League.EMERALD)
        with patch("ma9_agent.mp_classic_screen._diamond_shield", return_value=True):
            self.assertEqual(mp.read_mp_lobby_status(items, frame=BLANK).league, League.DIAMOND)
            self.assertEqual(mp.read_mp_lobby_status(items + words("翡翠"), frame=BLANK).league, League.EMERALD)

    def test_phase_report_requires_full_ordered_trace(self):
        stats = ms.MPSessionStats()
        marks = dict(begin=0, select=3, selected=12, sent=17, exit=130, returned=148)
        self.assertIsNone(stats.record_completed_phases(marks))
        self.assertIsNone(stats.record_completed_phases(dict(marks, entered=16)))
        self.assertEqual(stats.to_dict()["avg_phases_s"], {})
        phases = stats.record_completed_phases(dict(marks, entered=43))
        self.assertEqual(sum(phases.values()), 148)
        self.assertEqual(phases["matching_loading"], 26)
        self.assertEqual(phases["in_race"], 87)
        stats.record_completed_phases(dict(marks, entered=45))
        self.assertEqual(stats.to_dict()["phase_sample_count"], 2)
        self.assertEqual(stats.to_dict()["avg_phases_s"]["in_race"], 86)

    @classmethod
    def setUpClass(cls):
        cls.cat = RuntimeConfig.load(ROOT).load_race_strategies("all_261")
        cls.reader = TrackRecognizer(cls.cat, extra_tracks=mp.load_multiplayer_extra_tracks(
            ROOT / "data/sources/multiplayer_tracks.json"))

    def test_match_error_requires_stable_modal_and_clean_server_message(self):
        frame = BLANK.copy()
        paint_close(frame, 1082, 246, size=64)
        ctx = _FakeContext(_FakeController())
        def verify(lines, fresh=frame):
            return mp._verify_match_error(ctx, frame, lambda _: fresh, lambda *_: lines)
        msg = words("服务器错误", "无法在服务器上执行操作[3]")
        self.assertEqual(verify(msg), (1082, 245))
        for cue in ("购买", "点券", "消耗蓝币", "支付", "补油"):
            self.assertIsNone(verify(msg + words(cue)), cue)
        self.assertIsNone(verify(words("服务器错误", "无法在服务器上执行操作(4)")))
        self.assertIsNone(verify(msg, BLANK))
        ctx.tasker.stopping = True
        self.assertIsNone(verify(msg))

    @staticmethod
    def queue_notice(height=720):
        dy = (height-720)//2
        frame = np.zeros((height,1280,3),np.uint8)
        frame[208+dy:512+dy,150:1130] = (90,48,17)
        frame[208+dy:278+dy,150:1130] = (35,20,10)
        paint_close(frame,1082,246+dy,size=64)
        rows = [dict(text=t,confidence=.99,box=[x,y+dy,w,h]) for t,x,y,w,h in (
            ("未找到对手",190,227,154,33),("未找到对手。请稍后重试。",496,342,272,29),
            ("免责声明：由于游戏在此时段在线人数较低，可能需要花费更多时间才能找到对手。游戏向",173,385,932,22),
            ("更广范围受众开放后将会大幅改善该体验。",417,422,431,26),("+",1078,230,28,29))]
        return frame, rows

    def test_low_population_rejection_needs_three_clean_frames_and_no_extra_text(self):
        from ma9_agent.mp_interruptions import QUEUE_EMPTY, Probe, Response, recognize_interruption
        from ma9_agent.screen_risk import risk_words
        ctx = _FakeContext(_FakeController())
        for h in (720,802):
            img, rows = self.queue_notice(h)
            def verify(last):
                reads = iter((rows,rows,last))
                return mp._verify_match_error(ctx,img,lambda _:img.copy(),lambda *_:next(reads),QUEUE_EMPTY)
            self.assertEqual(risk_words(rows), ("花费",))
            self.assertEqual(verify(rows), (1082,245 if h == 720 else 287))
            self.assertIs(recognize_interruption(img,rows,stage="matching",probe=Probe.ERROR_LAYOUT).response,
                          Response.VERIFY_REJECTION)
            for stage, probe in (("race",Probe.ERROR_LAYOUT),("matching",Probe.NONE)):
                self.assertIsNot(recognize_interruption(img,rows,stage=stage,probe=probe).response,
                                 Response.VERIFY_REJECTION)
            for text in ("确认","¥6","购买","蓝币","消耗","另一台设备","重试","6","确定"):
                self.assertIsNone(verify(rows+[dict(text=text, confidence=.01,box=[575,399,64,20])]))
            for text in ("确认","6元","购买","点券","PAY","异地登录","花费","网络异常"):
                self.assertIsNone(verify(rows+[dict(text=text, confidence=.01,box=[24,91,64,20])]))
            for diff in (dict(text="需要花费更多时间"),dict(confidence=.969),dict(box=[179,268,932,25])):
                self.assertIsNone(verify(rows[:2]+[dict(rows[2],**diff)]+rows[3:]))
            self.assertIsNone(verify(rows[1:]))
            self.assertIsNone(verify(rows+[rows[2]]))
            with patch("ma9_agent.currency_guard.is_forbidden_purchase_visual",return_value=True):
                self.assertIsNone(verify(rows))
            img[293+(h-720)//2:333+(h-720)//2,171:1103] = (122,88,55)
            self.assertIsNone(verify(rows))

    def test_pause_requires_two_matching_buttons_and_fresh_frame(self):
        from test_common_popups import _frame_in_race_pause_menu
        frame = _frame_in_race_pause_menu()
        ctx = _FakeContext(_FakeController())
        data = words("退出比赛") + [dict(text="继续比赛", confidence=.99, box=[1040,196,120,40])]
        kind = mp.CommonPopupKind.IN_RACE_PAUSE_MENU
        for second, last, expected in ((data,frame,(1100,216)), (data,BLANK,None),
                                       (data+words("购买"),frame,None), (words("退出比赛"),frame,None)):
            captures = iter((frame,last))
            self.assertEqual(mp._verified_interrupt_target(ctx, frame, data, kind,
                capture_fn=lambda _:next(captures), ocr_fn=lambda *_:second), expected)
        ctx.tasker.stopping = True
        self.assertIsNone(mp._verified_interrupt_target(ctx, frame, data, kind,
            capture_fn=lambda _:self.fail(), ocr_fn=lambda *_:self.fail()))

    def test_loss_mask_detects_lit_loss_symbol(self):
        lit = BLANK.copy()
        lit[573:592, 335:351, 2] = mp._LOSS_MASKS[-1] * 185
        self.assertTrue(mp._lit_loss_symbol(lit))
        self.assertFalse(mp._lit_loss_symbol(BLANK))


    def test_currency_missing_noise_jump_and_reward_then_decrease(self):
        stats = ms.MPSessionStats()
        self.assertIsNone(stats.blue_tokens_spent)
        self.assertIn("蓝币余额采样不全", stats.format_summary_line())
        self.assertNotIn("减少", stats.format_summary_line())
        for readings in ([165], [165, 31465, 164], [None, None]):
            stats.observe_currencies(readings=readings)
            self.assertIsNone(stats.blue_tokens_latest)
        for text in ["$31,465+", "x2$", "円", "165+ 8"]:
            self.assertIsNone(ms.parse_top_bar_currencies([dict(text=text, box=[700, 15, 88, 27])],
                                                          frame=INTRO)["blue_tokens"])
        stats = ms.MPSessionStats()
        for samples in ([165, 31465, 31465], [31493, 31493], [31480, 31480]):
            stats.observe_currencies(readings=samples)
        self.assertEqual(stats.blue_tokens_start, 31465)
        self.assertEqual(stats.blue_tokens_spent, 13)
        self.assertEqual(stats.blue_tokens_gained, 28)
        self.assertEqual(stats.to_dict()["blue_tokens_net"], 15)
        stats.observe_currencies(readings=[165, 165])
        self.assertIsNone(stats.blue_tokens_spent)
        self.assertEqual(stats.to_dict()["observed_decreases"], 13)
        self.assertIn("蓝币读数累计减少 13（采样不全）", stats.format_summary_line())

    def test_historical_reward_and_spend_overlay(self):
        reward = words(*HISTORICAL)
        det = classify_common_popup(reward, frame=BLANK, allow_settlement=True)
        self.assertEqual(det.action, PopupActionKind.CHECK_AND_CONFIRM)
        split = words("动态", "奖励", "从这组奖励中选", "一个", "蓝币", "确认")
        self.assertEqual(classify_common_popup(split, allow_settlement=True).action,
                         PopupActionKind.CHECK_AND_CONFIRM)
        for purchase in ("确认购买", "消耗蓝币", "点券", "补充门票", "补充油量", "¥6.00", "支付"):
            self.assertEqual(classify_common_popup(split + words(purchase), allow_settlement=True).action,
                             PopupActionKind.ABORT_SAFE)

    def test_reward_recheck_and_cancel(self):
        choice = words(*HISTORICAL) + [{"text": "确认", "box": [600, 590, 80, 36]}]
        lit = BLANK.copy()
        lit[575:640, 520:760] = (25, 245, 192)
        for mode in ("dark", "changed", "buy", "stop", "lit", "failed"):
            ctrl = _FakeController()
            ctx = _FakeContext(ctrl)
            def sleep(_):
                if mode == "stop":
                    ctx.tasker.stopping = True
            def ocr(*_):
                if ctrl.actions:
                    if mode == "changed":
                        return []
                    if mode == "buy":
                        return choice + words("购买")
                return choice
            if mode == "failed":
                ctrl.post_click = lambda *_: None
            out = dismiss_common_popups(ctx, max_rounds=1, allow_settlement=True,
                capture_fn=lambda _: lit if mode != "dark" else BLANK, ocr_fn=ocr, sleep=sleep)
            # A lit button or a historic transcript is no proof that this
            # worker finished a race. The generic handler has no such receipt.
            self.assertEqual(ctrl.actions, [], mode)
            self.assertEqual(out.handled_count, 0, mode)

    def test_cancel_input_sequences(self):
        for drift, nitro, expected in [("double_tap_360", "tap_1", ["click"]),
                                       ("tap_cut", "tap_1", ["touch_down", "touch_up"]),
                                       ("hold", "double_tap", ["touch_down", "click", "touch_up"])]:
            ctrl = FakeController()
            ctx = _FakeContext(ctrl)
            def stop(_):
                ctx.tasker.stopping = True
            actuator = MaaTDTouchActuator(ctrl, context=ctx, sleep=stop)
            actuator.apply(TDControlCommand(drift_cmd=drift, nitro_cmd=nitro, route_cmd="swipe_left"))
            actuator.release_all()
            self.assertFalse(mp.no_inertia_swipe(ctx, 1, 2, 3, 4))
            self.assertFalse(mp._tap(ctx, 1, 2))
            self.assertEqual([e[0] for e in ctrl.events], expected)

    def test_cancel_real_wait(self):
        ctx = _FakeContext(_FakeController())
        trigger = threading.Timer(.04, setattr, args=(ctx.tasker, "stopping", True))
        trigger.start()
        t0 = time.monotonic()
        cancellable_sleep(ctx, time.sleep)(2)
        trigger.join()
        self.assertLess(time.monotonic() - t0, 1)

    def test_banner_aliases_status_and_ambiguity(self):
        for city, title, canonical in [
            ("冰火岛", "溜冰圆舞曲", "SLIPPERY WHEN ICY"), ("大桥海湾", "霓虹街道", "旧金山街道"),
            ("大桥海湾", "拥堵隧道", "TUNNEL JAM"), ("沙漠高速", "长路漫漫", "LONG RUN"),
            ("沙漠高速", "弯道争霸", "THE CURVE"), ("海港博物馆", "港湾疾驰", "SAN DIEGO HARBOR RUN")]:
            rec = self.reader.recognize_from_lines([city, title, "1圈"])
            self.assertEqual((rec.city, rec.track), (city, canonical))
            self.assertEqual(mp.strategy_decision(self.cat, rec, True, ("verified_live",))[1], "status_excluded")
        for city, title, canonical in [("明珠港口", "沿海巡游", "浦东崛起"),
                                       ("花都疾驰", "都市艺术", "SACRED HEART")]:
            rec = self.reader.recognize_from_lines([city, title])
            doc, reason = mp.strategy_decision(self.cat, rec, True, ("scouted", "verified_live"))
            self.assertEqual((reason, doc["track"]), ("matched", canonical))
        for city, title in [("大桥海湾", "长路漫漫"), ("沙漠高速", "长路漫步")]:
            rec = self.reader.recognize_from_lines([city, title])
            self.assertIsNone(mp.strategy_decision(self.cat, rec, True, ("scouted", "verified_live"))[0])
        self.assertFalse(TrackRecognizer(extra_tracks=[("冰火岛", "重名赛道"), ("明珠港口", "重名赛道")])
                         .recognize_from_lines(["重名赛道"]).matched)

    def test_no_upload_on_lookalike_host(self):
        for url in ("http://localhost.invalid", "http://127.0.0.1.invalid", "https://a:b@example.com",
                    "http://localhost@other", "https://", "https://host:bad", "http://["):
            self.assertEqual(ms.upload_race_tape(url, [])["reason"], "insecure_endpoint_rejected")

    def test_partial_line_rotation(self):
        path = self.outputs["race_tape_path"]
        path.write_bytes(b'{"torn":')
        ms.append_event(path, {"ok": True})
        self.assertTrue(json.loads(path.read_bytes())["ok"])
        self.assertEqual(path.with_suffix(".1.jsonl").read_bytes(), b'{"torn":')

    def test_classic_header_distinguishes_other_series_and_hub_tiles(self):
        common = words("排行榜", "里程碑", "钻石", "1,622")
        for label in ("限时系列赛", "世界系列赛", "典系列赛"):
            self.assertFalse(mp.read_mp_lobby_status(common + words(label)).on_intro_screen)
        tile = dict(text="经典系列赛", box=[140, 410, 160, 35])
        self.assertFalse(mp.read_mp_lobby_status(common + [tile]).on_intro_screen)
        for title in (("典系列赛", "典多人游戏"), ("经典系列赛",), ("CLASSIC SERIES",)):
            self.assertTrue(mp.read_mp_lobby_status(common + words(*title)).on_intro_screen)

    def test_verified_home_icon_only_leaves_clean_stable_subpage(self):
        import cv2
        icon = cv2.imdecode(np.frombuffer((ROOT / "assets/resource/image/navigation/home.png").read_bytes(),
                                         dtype=np.uint8), cv2.IMREAD_COLOR)
        page = BLANK.copy()
        page[7:53,1227:1274] = icon
        for mode in ("garage", "other_series", "dark", "lobby", "moving", "stop", "guard"):
            ctrl = _FakeController()
            ctx = _FakeContext(ctrl)
            def ocr(*args):
                if mode == "stop":
                    ctx.tasker.stopping = True
                if mode == "other_series":
                    return words("限时系列赛", "排行榜", "里程碑", "青铜", "1,100")
                if mode == "lobby":
                    return words("经典系列赛", "排行榜", "里程碑", "青铜", "1,100")
                return words("车辆等级", "仓库")
            with patch.object(mp, "classify_common_popup", return_value=mode == "guard"):
                mp._return_via_home(ctx, ROOT, page // 2 if mode == "dark" else page,
                    capture_fn=lambda _: BLANK if mode == "moving" or ctrl.actions else page,
                    ocr_fn=ocr, sleep=lambda _: None)
            self.assertEqual(len(ctrl.actions), int(mode in ("garage", "other_series")), mode)

    def test_evija_unknown_list_rating_needs_two_identical_detail_reads(self):
        catalog = mp.max_rank_catalog(ROOT)
        selection = dict(card=dict(vehicle_title="T EVIJA", rating=None),
                         initial_detail_title="LOTUS EVIJA", performance=dict(model="LOTUS EVIJA", rating=4432))
        ocr = [dict(text=t, box=b) for t, b in [
            ("EVIJA", [173, 133, 95, 28]), ("LOTUS", [173, 109, 85, 23]),
            ("4,432", [930, 121, 90, 35])]]
        self.assertTrue(mp._missing_card_rank_match(ocr, selection, catalog))
        self.assertFalse(mp._missing_card_rank_match(ocr, selection, catalog + [("EVIJA EVO", 4500, 6)]))
        for change in [dict(initial_detail_title=None), dict(card=dict(vehicle_title="T EVIJA",rating=4300)),
                       dict(performance=dict(model="LOTUS EVIJA",rating=4300))]:
            self.assertFalse(mp._missing_card_rank_match(ocr, dict(selection, **change), catalog))

    def test_akula_noisy_brand_still_requires_exact_unique_model_and_live_rating(self):
        catalog = mp.max_rank_catalog(ROOT)
        sel = dict(initial_detail_title="GINETTA AKULA", performance=dict(model="GINETTA AKULA",rating=4347))
        ocr = [dict(text=t, box=b) for t,b in [
            ("GINETTA",[173,109,85,23]),("AKULA",[173,133,95,28]),("4,347",[930,121,90,35])]]
        for name in ("Ginetto AKULA", "Sinetto AKULA"):
            sel["card"] = dict(vehicle_title=name, rating=None)
            self.assertTrue(mp._missing_card_rank_match(ocr, sel, catalog))
            self.assertFalse(mp._missing_card_rank_match(ocr, sel, catalog + [("AKULA EVO",4550,6)]))
            self.assertFalse(mp._missing_card_rank_match(ocr, dict(sel,initial_detail_title=""), catalog))
            self.assertFalse(mp._missing_card_rank_match(ocr, dict(sel,card=dict(sel["card"],rating=4222)), catalog))
        for name in ("GINETTO AKUL", "LEGO GINETTA AKULA", "UNKNOWN AKULA"):
            self.assertFalse(mp._unique_model_label(name, "GINETTA AKULA", catalog))

    def test_stop_during_drag_releases_only(self):
        ctrl = FakeController()
        ctx = _FakeContext(ctrl)
        def move(*args, **kwargs):
            raise AssertionError("unexpected move")
        ctrl.post_touch_move = move
        def stop(_):
            ctx.tasker.stopping = True
        self.assertFalse(mp.no_inertia_swipe(ctx, 100, 400, 950, 400, sleep=stop))
        self.assertEqual([e[0] for e in ctrl.events], ["touch_down", "touch_up"])

    def test_queued_upload_and_failure_log(self):
        gate = threading.Event()
        path = self.outputs["stats_path"].with_suffix(".jsonl")
        class Tape:
            def resolved_tape_id(self):
                return "test"
        def wait(*args):
            gate.wait(2)
            return dict(uploaded=False, reason="test")
        with patch.object(ms, "upload_race_tape", side_effect=wait):
            t0 = time.monotonic()
            try:
                self.assertEqual(ms.enqueue_upload("https://example.invalid/?secret", Tape(), path), "queued")
                self.assertLess(time.monotonic() - t0, 1)
            finally:
                gate.set()
                ms._uploads.join()
        self.assertNotIn("secret", path.read_text())
        self.assertFalse(json.loads(path.read_bytes())["uploaded"])

    def test_sesto_clipped_at_both_ends_requires_two_exact_readings(self):
        catalog = mp.max_rank_catalog(ROOT)
        title = "LAMBORGHINI SESTO ELEMENTO"
        data = dict(initial_detail_title=title, performance=dict(model=title, rating=4183),
                    card=dict(vehicle_title="- AMBORGHIN SESTO ELEMENT", rating=4183))
        ocr = [dict(text=t, box=b) for t,b in [
            ("LAMBORGHINI", [173,109,146,22]), ("SESTO ELEMENTO", [173,133,220,27]),
            ("4,183", [951,124,72,29])]]
        self.assertTrue(mp._clipped_card_match(ocr, data, catalog))
        self.assertFalse(mp._clipped_card_match(ocr, dict(data, initial_detail_title=None), catalog))
        self.assertFalse(mp._clipped_card_match(ocr, data, catalog + [("LEGO " + title, 4183, 6)]))
        ocr[2]["text"] = "4,182"
        self.assertFalse(mp._clipped_card_match(ocr, data, catalog))

    def test_missing_score_and_last_make_glyph_require_repeated_exact_detail(self):
        title = "LAMBORGHINI TEMERARIO"
        catalog = mp.max_rank_catalog(ROOT)
        selection = dict(card=dict(vehicle_title="LAMBORGHIN TEMERARIO", rating=None),
                         initial_detail_title=title, performance=dict(model=title, rating=4261))
        words = [dict(text=t, box=b) for t, b in [
            ("TEMERARIO", [173, 133, 151, 28]), ("LAMBORGHINI", [173, 109, 148, 23]),
            ("4,261/4,372", [855, 121, 162, 35])]]
        match = mp._missing_card_rank_match
        self.assertTrue(match(words, selection, catalog))
        self.assertFalse(match(words, selection, catalog + [("LEGO " + title, 4372, 6)]))
        self.assertFalse(match(words, dict(selection, initial_detail_title=""), catalog))
        for raw in ("LAMBORGHIN TEMERARI0", "LAMBORGHI TEMERARIO", "LAMBORGHIX TEMERARIO"):
            self.assertFalse(match(words, dict(selection, card=dict(vehicle_title=raw)), catalog))
        words[2]["text"] = "4,262/4,372"
        self.assertFalse(match(words, selection, catalog))

    def test_temerario_clipped_brand_and_zero_need_exact_detail_and_unique_model(self):
        title = "LAMBORGHINI TEMERARIO"
        catalog = mp.max_rank_catalog(ROOT)
        selection = dict(card=dict(vehicle_title="LAMBORGH TEMERARI0", rating=4261),
                         performance=dict(model=title, rating=4261))
        ocr = [dict(text=t, box=b) for t, b in [
            ("TEMERARIO", [173, 133, 151, 28]), ("LAMBORGHINI", [173, 109, 148, 23]),
            ("4,261/4,372", [855, 121, 162, 35])]]
        self.assertTrue(mp._clipped_card_match(ocr, selection, catalog))
        for name in ("LEGO " + title, "LAMBORGH TEMERARI0", title + " EVO"):
            self.assertFalse(mp._clipped_card_match(ocr, selection, catalog + [(name, 4372, 6)]))
        for name in ("LAMBORGH TEMERAR1O", "FERRARI TEMERARI0", "LAMBORGH TEMERARI0 EVO"):
            different = dict(selection, card=dict(vehicle_title=name, rating=4261))
            self.assertFalse(mp._clipped_card_match(ocr, different, catalog))
        ocr[2]["text"] = "4,262/4,372"
        self.assertFalse(mp._clipped_card_match(ocr, selection, catalog))

    def test_noisy_make_and_zero_need_unique_make_and_repeated_exact_details(self):
        title = "LAMBORGHINI TEMERARIO"
        catalog = mp.max_rank_catalog(ROOT)
        words = [dict(text=t, box=b) for t, b in [
            ("TEMERARIO", [173, 133, 151, 28]), ("LAMBORGHINI", [173, 109, 148, 23]),
            ("4,261/4,372", [855, 121, 162, 35])]]
        for raw in ("LAMRO DCU TEMERARI0", "LAMRORGH TEMERARI0"):
            data = dict(card=dict(vehicle_title=raw, rating=4261), initial_detail_title=title,
                        performance=dict(model=title, rating=4261))
            match = mp._clipped_card_match
            self.assertTrue(match(words, data, catalog))
            self.assertFalse(match(words, dict(data, initial_detail_title=None), catalog))
            for other in ("LEGO " + title, "LAMBO OTHER", title + " EVO"):
                self.assertFalse(match(words, data, catalog + [(other, 4372, 6)]))
            for card in (dict(vehicle_title=raw, rating=None), dict(vehicle_title=raw, rating=4260),
                         dict(vehicle_title="FERRARI TEMERARI0", rating=4261)):
                self.assertFalse(match(words, dict(data, card=card), catalog))

    def test_499p_repeated_detail_zero_requires_exact_unique_card_and_rank(self):
        title = "FERRARI 499P MODIFICATA"
        catalog = mp.max_rank_catalog(ROOT)
        selection = dict(card=dict(vehicle_title=title, rating=4520),
                         initial_detail_title="FERRARI 499P M0DIFICATA",
                         performance=mp.performance_gate(catalog, title, 4520))
        ocr = [{"text": "FERRARI", "box": [173, 108, 95, 23]},
               {"text": "499P M0DIFICATA", "box": [173, 133, 228, 27]},
               {"text": "4,520/4,572", "box": [858, 112, 120, 30]}]
        match = mp._repeated_detail_zero_match
        self.assertTrue(match(ocr, selection, catalog))
        for variant in ("LEGO " + title, title + " SE", selection["initial_detail_title"]):
            self.assertFalse(match(ocr, selection, catalog + [(variant, 4572, 6)]))
        for change in (dict(initial_detail_title=title), dict(card=dict(vehicle_title=title, rating=4519)),
                       dict(card=dict(vehicle_title="499P MODIFICATA", rating=4520))):
            self.assertFalse(match(ocr, dict(selection, **change), catalog))
        for i, text in ((0, "FERRAR1"), (1, "490P M0DIFICATA"), (2, "4,521")):
            other = [dict(item) for item in ocr]
            other[i]["text"] = text
            self.assertFalse(match(other, selection, catalog))

    def test_valhalla_scrolling_pair_requires_unique_overlap_brand_and_rank(self):
        title = "ASTON MARTIN VALHALLA CONCEPT CAR"
        catalog = mp.max_rank_catalog(ROOT)
        selection = dict(card=dict(vehicle_title=title, rating=4461),
                         performance=dict(model=title, rating=4461))

        def fragment(part, brand="ASTON MARTIN", rating="4,461", source=catalog):
            return mp._scroll_fragment([
                {"text": brand, "box": [173, 109, 158, 23]},
                {"text": part, "box": [172, 133, 220, 27]},
                {"text": rating, "box": [858, 112, 120, 30]}], selection, source)

        left = fragment("ALHALLA CONCEPT")
        right = fragment("ALLA CONCEPT CAR")
        self.assertTrue(mp._scroll_pair(left, right))
        self.assertFalse(mp._scroll_pair(right, right))
        self.assertTrue(mp._scroll_pair(left, fragment("NCEPT CAR")))
        self.assertFalse(mp._scroll_pair(fragment("VALHALLA"), fragment("NCEPT CAR")))
        self.assertIsNone(fragment("VALHALLA CONCEI"))
        self.assertIsNone(fragment("ALHALLA CONCEPT", rating="4,460"))
        self.assertIsNone(fragment("ALHALLA CONCEPT", brand="MARTIN"))
        self.assertIsNone(fragment("ALHALLA CONCEPT", source=catalog + [("LEGO " + title, 4515, 6)]))

    def test_hub_countdown_is_not_a_close_button(self):
        frame = BLANK.copy()
        frame[75:106, 805:840] = (90, 40, 230)
        self.assertIsNone(classify_common_popup(words("多人", "经典系列赛", "试驾挑战", "周末对决"),
                                                frame=frame, allow_settlement=True))

    def test_race_nodes_in_package_and_fresh_contact(self):
        from ma9_agent.td_race_adapter import _SCREEN_RECOGNITION_ORDER
        src = (ROOT / "tools/build_baseline_package.py").read_text("utf8")
        self.assertIn('"race_screens.json"', src.split("VERBATIM_PIPELINES = (")[1].split(")")[0])
        declared = json.loads((ROOT / "assets/resource/pipeline/race_screens.json").read_bytes())
        self.assertFalse({key for key, _ in _SCREEN_RECOGNITION_ORDER} - declared.keys())
        stale, current = FakeController(), FakeController()
        context = _FakeContext(stale)
        actuator = MaaTDTouchActuator(stale, context=context)
        context.tasker.controller = current
        actuator.apply(TDControlCommand(nitro_cmd="tap_1"))
        self.assertFalse(stale.events)
        self.assertEqual(current.events[0][0], "click")

    def test_own_result_not_winner_banner(self):
        result = ms.parse_settlement_rewards([
            dict(text="第1 获胜者！", box=[321, 35, 216, 143]),
            dict(text="01:23.232", box=[800, 63, 129, 28]),
            dict(text="第3", box=[41, 607, 152, 83]),
            dict(text="01:24.732", box=[282, 643, 159, 33]),
        ])
        self.assertEqual(result["finish_rank"], 3)
        self.assertEqual(result["race_time"], "01:24.732")

    def test_model_line_and_rating_both_required_when_brand_fragmented(self):
        selection = dict(card=dict(vehicle_title="M IBORGHINI INVENCIBLE", rating=3270),
                         detail=dict(touchdrive_on=True, fuel_cur=5, fuel_max=5))
        ocr = [dict(text=t, box=b) for t, b in [
            ("INVENCIBLE", [173, 133, 151, 28]), ("LAMBORGHINI", [173, 109, 148, 23]),
            ("3,270/3,662", [855, 121, 162, 35]), ("5/5", [510, 650, 60, 28]),
            ("开始", [1080, 640, 60, 30])]]
        self.assertIsNone(mp._verify_detail(DETAIL, ocr, selection)[0])
        selection["card"]["rating"] = 3400
        self.assertEqual(mp._verify_detail(DETAIL, ocr, selection)[0], "rating_changed")
        selection["card"]["rating"] = 3270
        ocr[0]["text"] = "SC63"
        self.assertEqual(mp._verify_detail(DETAIL, ocr, selection)[0], "vehicle_changed")

    def test_detail_stars_known_captures(self):
        import cv2
        for name, expected, reason in (("Nissan Z GT4", (2, 5), "below_star_floor"),
                                      ("Ferrari Monza SP1", (3, 4), None),
                                      ("Ferrari J50", (4, 4), None)):
            path = next((ROOT / "captures").glob(f"*车辆详情_{name}_可开始_TouchDrive开.png"), None)
            if not path:
                self.skipTest("local calibration captures unavailable")
            frame = cv2.imdecode(np.fromfile(path, np.uint8), 1)
            result = mp.detail_star_check(frame, {})
            self.assertEqual((result["lit"], result["total"]), expected)
            self.assertEqual(result["reason"], reason)

    def test_low_garage_relocates_highest_after_strict_scan(self):
        from ma9_agent.mp_detail_match import resolve_detail
        frames = {"screen": LIST}
        def click(_, x, y):
            frames["screen"] = DETAIL
        ctrl = _FakeController(on_action=click)
        ctx = _FakeContext(ctrl)
        cards = [mp.MPCardVisual(0,(x,195,450,227),True,"HAS_OIL",1000,False,
                                 False,1,6,rating,(x,250),vehicle_title=name)
                 for x,rating,name in [(100,2500,"WEAK"),(550,3100,"TEST"),(750,709,"CLIPPED")]]
        catalog=[("WEAK",4000,6),("TEST",4000,6),("CLIPPED",4800,6)]
        seen={}
        config={"_stock_ranks":{"WEAK":2000,"TEST":2000,"CLIPPED":600},"_observations":seen}
        full=[dict(text="Test",box=[170,110,100,22]),dict(text="3,100/3,500",box=[880,120,140,24])]
        def ocr(_,frame,roi):
            return full if roi==(0,0,1280,720) else words("开始")
        with (patch.object(car_selection,"scan_mp_viewport",return_value={"cards":cards,"dividers":[]}),
              patch.object(car_selection,"anchor_league_right_end",return_value={}) as anchor,
              patch.object(car_selection,"no_inertia_swipe")):
            sel=mp.select_mp_car_smart(ctx,League.BRONZE,capture_fn=lambda _:frames["screen"],
                rank_catalog=catalog,selection_strategy=config,ocr_fn=ocr,sleep=lambda _:None,max_pages_per_league=1)
        self.assertEqual(anchor.call_count,2)
        self.assertEqual(ctrl.actions,[("click",550,250)])
        self.assertTrue(sel["performance"]["rank_fallback"])
        self.assertEqual(set(seen),{"TEST","WEAK"})
        self.assertIsNone(resolve_detail(None,dict(rating=3100),full,sel,catalog,None,0).failure)
        self.assertEqual(resolve_detail(None,dict(rating=3101),full,sel,catalog,None,0).failure,"rating_changed")
        self.assertEqual(resolve_detail("unsafe_detail",dict(rating=3100),full,sel,catalog,None,7).failure,"unsafe_detail")

    def test_unbound_garage_comparison_cannot_add_ownership(self):
        from ma9_agent.user_garage_processing import compare_mp_observations
        root=self.outputs["stats_path"].parent
        (root/"debug").mkdir(exist_ok=True)
        (root/"debug/mp_garage_observations.json").write_text(json.dumps(dict(
            scope="unbound_partial",session_id="test",vehicles={"CAR A":{},"CAR B":{}})))
        vehicles={"a":{"name":"Car A"}}
        compare_mp_observations(root,root,vehicles)
        report=json.loads((root/"mp-crosscheck.json").read_bytes())
        self.assertEqual(report["also_seen"],["CAR A"])
        self.assertEqual(report["review_only"],["CAR B"])
        self.assertEqual(list(vehicles),["a"])

    def test_low_rank_priority_skipped_even_when_tier_maxed(self):
        weak = DETAIL.copy()
        for x in (228, 252, 275):
            weak[92:101, x-4:x+5] = (120, 120, 120)
        frames = {"screen": LIST}
        def click(kind, x, y, *rest):
            if kind != "click" or y == 106:
                return
            frames["screen"] = {(100, 250): weak, (40, 30): LIST, (550, 250): DETAIL}[(x, y)]
        ctrl = _FakeController(on_action=click)
        ctx = _FakeContext(ctrl)
        cards = [mp.MPCardVisual(0, (x, 195, 450, 227), True, "HAS_OIL", 1000, True,
                                 False, 6, 6, 3600 if prio == 0 else 3601, (x, 250), vehicle_title="WEAK" if prio == 0 else "TEST", priority_index=prio)
                 for x, prio in ((550, None), (100, 0))]
        with patch.object(car_selection, "scan_mp_viewport", return_value={"cards": cards, "dividers": []}):
            def ocr(_, frame, roi):
                if roi != (0, 0, 1280, 720):
                    return words("开始")
                text = "3,600/3,600" if frame is weak else "3,601/4,000"
                return [dict(text="Test", box=[170,110,100,22]), dict(text=text, box=[880,120,140,24])]
            sel = mp.select_mp_car_smart(ctx, League.BRONZE, capture_fn=lambda _: frames["screen"],
                                        rank_catalog=[("TEST",4000,6)], ocr_fn=ocr, sleep=lambda _: None)
        self.assertEqual(sel["status"], "selected_ready")
        self.assertEqual(sel["attempts"][0]["strength"]["reason"], "below_rank_floor")
        self.assertIsNone(sel["card"]["priority_index"])
        self.assertEqual(ctrl.actions, [("click", 100, 250), ("click", 40, 30), ("click", 550, 250)])

    def test_star_floor_and_unreadable_detail(self):
        self.assertEqual(mp.detail_star_check(BLANK, {})["reason"], "stars_unverified")
        frame = DETAIL.copy()
        frame[92:101, 295:304] = (120, 120, 120)
        self.assertIsNone(mp.detail_star_check(frame, {})["reason"])
        self.assertEqual(mp.detail_star_check(frame, {"max_missing_stars": 0})["reason"], "below_star_floor")
        frame[92:101, 271:280] = (120, 120, 120)
        self.assertEqual(mp.detail_star_check(frame, {})["reason"], "below_star_floor")
        frame[92:101, 201:210] = 0
        self.assertEqual(mp.detail_star_check(frame, {})["reason"], "stars_unverified")

    def test_distributed_profiles_and_safe_defaults(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("mp_builder", ROOT / "tools/build_baseline_package.py")
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        work = self.outputs["stats_path"].parent
        builder.write_interface(work, builder.build_options())
        interface = json.loads((work / "interface.json").read_bytes())
        self.assertEqual(len(interface["task"]), 19)
        season = next(t for t in interface["task"] if t["entry"] == "赛季_N74入口")
        self.assertFalse(season["default_check"])
        self.assertEqual(season["option"], ["特赛模式","通用补划"])
        mode = interface["option"]["特赛模式"]
        self.assertEqual(mode["default_case"], mode["cases"][0]["name"])
        self.assertEqual([case["pipeline_override"][season["entry"]]["custom_action_param"]
                          for case in mode["cases"]], [{"plan": p} for p in ("preview","available","wait","once","five")])
        from ma9_agent.n74_options import player_options
        wait = player_options(json.dumps(mode["cases"][2]["pipeline_override"][season["entry"]]["custom_action_param"]))
        self.assertEqual((wait.wait_minutes, wait.refill, wait.refill_limit), (60, False, 0))
        groups = {group["name"] for group in interface["group"]}
        self.assertTrue(all(task["group"][0] in groups for task in interface["task"]))
        options = interface["option"]
        first_preview = next(p["task"] for p in interface["preset"] if p["label"] == "首次预演（不发车）")
        self.assertEqual(len(first_preview), 2)
        common = next(p["task"] for p in interface["preset"] if p["label"] == "一键持续运行")
        self.assertEqual(len(common), 10)
        self.assertEqual(options["战利品模式"]["default_case"], "持续运行")
        loot = next(t for t in interface["task"] if t["entry"] == "每日车辆战利品_入口")
        self.assertTrue(loot["default_check"])
        self.assertEqual(loot["option"], ["战利品模式", "通用补划", "顺位兜底", "战利品开始条件", "战利品重启"])
        self.assertNotIn("战利品赛道", options)
        self.assertNotIn("局内启动", options)
        for case in options["战利品模式"]["cases"]:
            self.assertIn("rounds", case["pipeline_override"][loot["entry"]]["custom_action_param"])
        self.assertEqual([t["name"] for t in common if t["enabled"]], [t["name"] for t in interface["task"] if t["default_check"]])
        for profile in interface["preset"]:
            for task in profile["task"]:
                self.assertIn(task["name"], [item["name"] for item in interface["task"]])
                for key, value in task.get("option", {}).items():
                    self.assertIn(value, [case["name"] for case in options[key]["cases"]])
        self.assertEqual(options["多人_运行模式"]["default_case"], "实机自动开赛")
        self.assertEqual(options["多人_循环方式"]["default_case"], "持续运行")
        pipeline = json.loads((ROOT / "assets/resource/pipeline/mp_universal.json").read_bytes())
        defaults = pipeline["多人_通用循环入口"]["custom_action_param"]
        self.assertFalse(defaults["allow_start_race"])
        self.assertFalse(defaults["upload_race_tape_enabled"])
        from runtime_action import resolve_mp_loop_params
        nodes = {
            "多人_配置_自定义局数": {"attach": {"max_rounds": 999}},
            "多人_配置_自定义车单": {"attach": {"custom_priority_cars": "old"}},
            "多人_配置_段位锁定": {"attach": {"player_league": "传奇"}},
            "多人_配置_跑图磁带": {"attach": {"upload_race_tape_enabled": True}},
        }
        context = type("Context", (), {"get_node_data": staticmethod(nodes.get)})()
        classic = next(t for t in interface["task"] if t["label"] == "多人上")
        for index in (1, 2, 1):
            profile = next(p for p in interface["preset"] if p["label"] == "自定义")
            daily = index == 2
            selected = dict(next(t["option"] for t in profile["task"] if t["name"] == classic["name"]))
            if not daily:
                selected["多人_运行模式"] = "仅选车预演"
            pending = list(classic["option"])
            while pending:
                key = pending.pop()
                case = next(c for c in options[key]["cases"] if c["name"] == selected[key])
                pending.extend(case.get("option", []))
                nodes.update(case.get("pipeline_override", {}))
            effective = resolve_mp_loop_params(context, json.dumps(defaults))
            self.assertIs(effective["allow_start_race"], index == 2)
            self.assertFalse(effective.get("resume_daily"))
            self.assertEqual(bool(effective.get("repeat_batches")), daily)
            self.assertEqual(effective["max_rounds"], 20 if daily else 1)
            self.assertEqual(effective["car_selection_mode"], "smart_priority")
            self.assertEqual(effective["fuel_policy"], "smart")
            self.assertFalse(effective["upload_race_tape_enabled"])
            self.assertFalse(effective.get("player_league"))
            self.assertFalse(effective.get("custom_priority_cars"))
        nodes["多人_配置_运行模式"]["attach"]["allow_start_race"] = True
        nodes["多人_配置_运行局数"] = {"attach": {"use_custom_rounds": True}}
        nodes["多人_配置_高级设置"] = {"attach": {"advanced_enabled": True}}
        custom = resolve_mp_loop_params(context, json.dumps(defaults))
        self.assertEqual(custom["max_rounds"], 999)
        self.assertEqual(custom["player_league"], "传奇")
        self.assertNotIn("多人_星级限制", options)
        self.assertNotIn("多人_星级数值", options)
        self.assertIn("性能分倒序", [case["name"] for case in options["多人_选车方案"]["cases"]])

        # Simulate MFA retaining every previous selection, including the legacy index.
        nodes["多人_配置_用油方式"] = {"attach": {"fuel_policy": "rotate"}}
        def choose(key, index):
            case = options["多人_" + key]["cases"][index]
            nodes.update(case["pipeline_override"])
            return case.get("option", [])

        def policy():
            return resolve_mp_loop_params(context, json.dumps(defaults)).get("fuel_policy")

        self.assertNotIn("多人_用油方式", options)
        for key in ("多人_换车方式", "多人_倒序换车方式"):
            self.assertEqual(options[key]["default_case"], options[key]["cases"][0]["name"])
        self.assertEqual(len(options["多人_倒序换车方式"]["cases"]), 2)
        for mode in (0, 2, 3):
            children = choose("选车方案", mode)
            self.assertIn("多人_换车方式", children)
            self.assertEqual("多人_自定义车单" in children, mode == 3)
            for index, expected in enumerate(("smart", "drain", "rotate")):
                self.assertEqual(choose("换车方式", index), [])
                self.assertEqual(policy(), expected)
            self.assertEqual(choose("换车方式", 3), ["多人_进阶换车方式"])
            choose("进阶换车方式", 0)
            self.assertIsNone(policy())
            choose("进阶换车方式", 1)
            self.assertEqual(policy(), "auto")
            choose("换车方式", 1)
            self.assertEqual(choose("选车方案", 1), ["多人_倒序换车方式"])
            for index, expected in enumerate(("smart", "auto")):
                choose("倒序换车方式", index)
                self.assertEqual(policy(), expected)
            choose("选车方案", mode)
            self.assertEqual(policy(), "drain")
        nodes["多人_配置_选车方案"] = {"attach": {"car_selection_mode": "smart_priority"}}
        self.assertEqual(policy(), "rotate")

    def test_mixed_pass_only_closes_twice_verified_x(self):
        import cv2
        from types import SimpleNamespace
        from ma9_agent.common_popups import PASS_UNLOCK_CHECK
        image = cv2.imdecode(np.fromfile(ROOT / "captures/多人游戏_结算_通行证升级.png", np.uint8), 1)
        frame = cv2.resize(image, (1280, 720))
        words_pass = [dict(text=text, confidence=.99, box=box) for text, box in (
            ("级别", [482,132,83,46]), ("49", [554,121,92,61]), ("现已解锁", [633,131,163,51]),
            ("领取", [351,538,60,35]), ("购买赛季通行证", [805,541,186,32]))]
        node = json.loads((ROOT / "assets/resource/pipeline/race_screens.json").read_bytes())["多人结算_通行证升级关闭"]
        def native(name, im):
            self.assertEqual(name, "多人结算_通行证升级关闭")
            self.assertEqual(len(node["all_of"]), 4)
            for check in node["all_of"]:
                x, y, w, h = check["roi"]
                pat = cv2.imdecode(np.fromfile(ROOT / "assets/resource/image" / check["template"], np.uint8), 1)
                scores = cv2.matchTemplate(im[y:y+h, x:x+w], pat, cv2.TM_CCOEFF_NORMED)
                if float(scores.max()) < check["threshold"]:
                    return SimpleNamespace(hit=False)
            return SimpleNamespace(hit=True)

        det = classify_common_popup(words_pass, frame=frame, allow_settlement=True)
        self.assertEqual(det.reason, PASS_UNLOCK_CHECK)
        self.assertEqual(det.action, PopupActionKind.ABORT_SAFE)
        for mode in ("good", "changed", "stopped", "missing", "confirmation", "refill", "conflict",
                     "covered_x", "unverified_claim", "stuck"):
            with self.subTest(mode=mode):
                ctrl = _FakeController()
                ctx = _FakeContext(ctrl)
                if mode != "missing":
                    ctx.run_recognition = native
                fresh = frame.copy()
                if mode == "covered_x":
                    fresh[105:180,1080:1160] = 0
                if mode == "unverified_claim":
                    fresh[541:580,350:412] = (0, 203, 245)
                seq = iter([frame, BLANK if mode == "changed" else fresh,
                            frame if mode == "stuck" else BLANK, BLANK])
                def ocr(_, im, roi):
                    if im is BLANK:
                        return []
                    extra = {"confirmation": "确认购买", "refill": "补充门票", "conflict": "异地登录"}
                    return words_pass + words(extra.get(mode, "")) if im is fresh else words_pass
                def sleep(_):
                    if mode == "stopped":
                        ctx.tasker.stopping = True
                out = dismiss_common_popups(ctx, max_rounds=2, stop_on_spend=True, allow_settlement=True,
                        capture_fn=lambda _: next(seq), ocr_fn=ocr, sleep=sleep)
                expected = [("click", *det.target)] if mode in ("good", "stuck") else []
                self.assertEqual(ctrl.actions, expected)
                self.assertEqual(out.handled_count, int(mode == "good"))
                if mode not in ("good", "stopped"):
                    self.assertTrue(out.aborted)

    def test_alias_evidence_matches_both_bundles(self):
        evidence = json.loads((ROOT / "data/sources/mp_track_alias_evidence.json").read_bytes())
        self.assertEqual(len(evidence["verified"]), 108)
        for mode in ("multiplayer", "all_261"):
            cat = RuntimeConfig.load(ROOT).load_race_strategies(mode)
            reader = TrackRecognizer(cat, extra_tracks=mp.load_multiplayer_extra_tracks(
                ROOT / "data/sources/multiplayer_tracks.json"))
            for item in evidence["verified"] + evidence["overrides"] + evidence["held"]:
                rec = reader.recognize_from_lines([item["city"], item["alias"], "1圈"])
                doc, reason = mp.strategy_decision(cat, rec, True, ("verified_live", "scouted"))
                if "proof" in item or item in evidence["overrides"]:
                    self.assertEqual(reason, "matched", item)
                    self.assertEqual((doc["city"], doc["track"], doc["event_id"]),
                                     (item["city"], item["track"], item["strategy_event"]))
                    self.assertEqual(doc["status"], "scouted")
                    self.assertEqual(mp.strategy_decision(cat, rec, True, ("verified_live",))[1], "status_excluded")
                else:
                    self.assertIsNone(doc, item)

    def test_smart_fuel_hint_is_local_to_one_confirmed_result_and_league(self):
        strategy = {"fuel_policy": "smart", "leagues": {"青铜": ["first", "second"]}}
        mp.configure_fuel_policy(strategy)
        cards = [mp.MPCardVisual(0, (430,195,450,227), True, "HAS_OIL", 1000, True,
                                 False, 5, 5, 3229, (500,250), vehicle_title=name, priority_index=i)
                 for i, name in enumerate(("FIRST", "SECOND"))]
        row = dict(status="completed", returned=True, settled=True, result_confirmed=True,
                   selection=dict(league="青铜", card=cards[1].to_dict(),
                                  performance=dict(model="SECOND", rating=3229)),
                   final_detail=dict(fuel_cur=2, fuel_max=4))

        def best(league="青铜"):
            return max(cards, key=lambda c: mp._fuel_rank(c, strategy, league)).vehicle_title

        mp.advance_fuel_order(strategy, row)
        self.assertEqual(best(), "SECOND")
        self.assertEqual(best("钻石"), "FIRST")
        row["selection"].update(card=cards[0].to_dict(), performance=dict(model="FIRST", rating=3229))
        row["final_detail"]["fuel_cur"] = 1
        mp.advance_fuel_order(strategy, row)
        self.assertEqual(best(), "SECOND")
        self.assertTrue(row["fuel_order"]["last_unit"])
        self.assertEqual(strategy["leagues"]["青铜"], ["first", "second"])
        for invalid in (dict(settled=False), dict(returned=False), dict(result_confirmed=False),
                        dict(final_detail=dict(fuel_cur=0, fuel_max=4))):
            mp.advance_fuel_order(strategy, dict(row, **invalid))
            self.assertEqual(best(), "FIRST")
        self.assertFalse(strategy.get("cross_page_priority"))

    def test_ordered_card_rejects_changed_geometry_identity_fuel_rank_and_cover(self):
        a = np.random.default_rng(26).integers(0, 256, BLANK.shape, dtype=np.uint8)
        card = mp.MPCardVisual(1, (721,432,454,227), True, "HAS_OIL", 500, True,
                               False, 6, 6, 4375, (851,557))
        with patch("ma9_agent.mp_card_screen._detect_visible_card_boxes", return_value=[(*card.box,True)]) as boxes:
            b = a.copy()
            b[250:270,210:250] = 0
            self.assertTrue(mp._same_ordered_card(a, b, card))
            for x,y in [(1040,560),(750,470),(750,630),(851,557)]:
                b = a.copy()
                b[y:y+18,x:x+18] = 0
                self.assertFalse(mp._same_ordered_card(a, b, card))
            boxes.return_value = [(695,432,454,227,True)]
            self.assertFalse(mp._same_ordered_card(a, a, card))

    def test_position_memory_requires_confirmed_same_league_and_remaining_fuel(self):
        strategy = dict(fuel_policy="smart")
        sel = dict(league="青铜", owned_anchor=True, page=3,
                   performance=dict(model="JAGUAR XJR 15", rating=3229), card=dict(safe_target=[12,34]))
        row = dict(status="completed", selection=sel, final_detail=dict(fuel_cur=2, fuel_max=4),
                   settled=True, returned=True, result_confirmed=True, player_league="青铜",
                   post_lobby=dict(league="青铜"))
        for change in (dict(status="stopped"), dict(returned=False), dict(post_lobby=dict(league="钻石")),
                       dict(final_detail=dict(fuel_cur=1)), dict(selection=dict(sel, owned_anchor=False)),
                       dict(selection=dict(sel, card=dict(is_event_free_try=True)))):
            mp.advance_fuel_order(strategy, row)
            self.assertEqual(strategy["_position_hint"], dict(league="青铜", page=3,
                             model="JAGUAR XJR 15", rating=3229))
            mp.advance_fuel_order(strategy, dict(row, **change))
            self.assertNotIn("_position_hint", strategy)

    def test_position_probe_checks_landing_and_does_not_replay_old_coordinates(self):
        for mode in ("current", "offset", "late", "wrong", "empty", "changed", "stop", "failed"):
            state = dict(reads=0, detail=False)
            ctrl = _FakeController(on_action=lambda *_: state.update(detail=True))
            ctx = _FakeContext(ctrl)
            strategy = dict(cross_page_priority=True, leagues={"青铜": ["XJR-15"]},
                            _position_hint=dict(league="青铜", page=3, model="JAGUAR XJR 15", rating=3229))
            def viewport(*args, **kwargs):
                state["reads"] += 1
                if mode == "stop" or mode != "current" and not drag.called and not anchor.called:
                    return dict(cards=[], dividers=[])
                probe = anchor.call_count == 1
                if mode == "late" and probe and not state.setdefault("late", False):
                    state["late"] = True
                    return dict(cards=[], dividers=[])
                title = "LEGO JAGUAR XJR-15" if mode == "wrong" and probe else "JAGUAR XJR-15"
                fuel = "NO_OIL" if mode == "empty" and probe else "HAS_OIL"
                x = 510 if probe else 410
                car = mp.MPCardVisual(0, (x,195,450,227), True, fuel, 1000, True, False,
                                      5, 5, 3229, (x+80,250), vehicle_title=title, priority_index=0)
                return dict(cards=[car], dividers=[])
            def swipe(*args, **kwargs):
                if mode == "stop":
                    ctx.tasker.stopping = True
                return True
            def ocr(_, frame, roi):
                return [dict(text="Jaguar XJR-15", box=[170,110,150,22]),
                        dict(text="3,229", box=[950,120,80,24]), dict(text="开始", box=[1080,640,60,30])]
            with self.subTest(mode=mode), patch.object(car_selection, "is_modal_top_bar_dimmed", return_value=False), \
                    patch.object(car_selection, "scan_mp_viewport", side_effect=viewport), \
                    patch.object(car_selection, "_same_ordered_card", side_effect=lambda *a, **kw: mode != "changed" or anchor.call_count != 1), \
                    patch.object(car_selection, "no_inertia_swipe", side_effect=swipe) as drag, \
                    patch.object(car_selection, "anchor_league_right_end", return_value=dict(anchored=True,via_next_tab=True)) as anchor, \
                    patch.object(car_selection, "_tap", wraps=mp._tap) as tap:
                if mode == "failed":
                    tap.return_value = False
                out = mp.select_mp_car_smart(ctx, League.BRONZE, selection_strategy=strategy,
                        rank_catalog=[("JAGUAR XJR 15",3300,5)],
                        capture_fn=lambda _: DETAIL if state["detail"] else LIST, ocr_fn=ocr, sleep=lambda _:None)
                if mode == "stop":
                    self.assertEqual((out["status"], drag.call_count, tap.call_count), ("stopped",1,0))
                elif mode == "empty":
                    self.assertEqual(out["status"], "no_playable_car_found")
                    tap.assert_not_called()
                elif mode == "failed":
                    self.assertEqual((out["status"], tap.call_count), ("card_click_failed",1))
                else:
                    hit = mode if mode in ("current","offset") else "miss"
                    if mode == "late":
                        hit = "offset"
                        self.assertEqual(out["position_probe"]["samples"][-1]["stage"], "settled")
                    self.assertEqual(out["status"], "selected_ready")
                    self.assertEqual(out["position_probe"]["hit"], hit)
                    self.assertEqual(drag.call_count, 0 if hit == "current" else 3)
                    self.assertEqual(anchor.call_count, {"current":0,"offset":1,"miss":2}[hit])
                    self.assertEqual(ctrl.actions, [("click",590 if hit == "offset" else 490,250)])

    def test_numeric_fallback_stays_on_list_or_verifies_exact_detail_twice(self):
        for mode in ("match", "wrong", "weak", "out_of_list", "moved", "cover", "dry"):
            with self.subTest(mode=mode):
                calls = []
                def tap(ctx,x,y):
                    calls.append((x,y))
                    return True
                def ocr(_, frame, roi):
                    if frame is not DETAIL:
                        return [dict(text="青铜", box=[120,410,42,23], confidence=.98),
                                dict(text="车辆选择", box=[90,74,142,35], confidence=.99)]
                    return [dict(text="BMW Z4" if mode=="wrong" else "Jaguar XJR-15", box=[170,110,150,22]),
                            dict(text="3/5", confidence=.99, box=[520,645,68,31]),
                            dict(text="3,229",box=[950,120,80,24]),dict(text="开始",box=[1080,640,60,30])]
                ctx = _FakeContext(_FakeController())
                strategy = dict(cross_page_priority=True, leagues={"青铜":["KTM" if mode=="out_of_list" else "XJR-15"]},
                                _car_slots={"青铜":{"jaguarxjr15":1}})
                card = mp.MPCardVisual(0, (210,195,450,227), True, "NO_OIL" if mode=="dry" else "HAS_OIL",
                                       1100,True,False,5,5,2700 if mode=="weak" else 3229,(340,320))
                with patch.object(car_selection, "is_modal_top_bar_dimmed", return_value=mode=="cover"), \
                     patch("ma9_agent.mp_slot_search.is_modal_top_bar_dimmed", return_value=mode=="cover"), \
                     patch("ma9_agent.mp_slot_search.scan_mp_viewport", return_value=dict(cards=[card],dividers=[])), \
                     patch.object(car_selection, "scan_mp_viewport", return_value=dict(cards=[card],dividers=[])), \
                     patch.object(car_selection, "_same_ordered_card", return_value=mode!="moved"), \
                     patch.object(car_selection, "anchor_league_right_end", return_value=dict(anchored=True,via_next_tab=True)), \
                     patch.object(car_selection, "_tap", side_effect=tap):
                    out=mp.select_mp_car_smart(ctx,League.BRONZE,selection_strategy=strategy,
                        rank_catalog=[("JAGUAR XJR 15",3300,5)], max_pages_per_league=1,
                        capture_fn=lambda _: DETAIL if (340,320) in calls else LIST,ocr_fn=ocr,sleep=lambda _:None)
                self.assertFalse(out["starts_race"])
                if mode=="match":
                    self.assertEqual(out["status"],"selected_ready")
                    self.assertEqual(out["car_slot"],dict(ordinal=1,model="JAGUAR XJR 15",league="青铜",direction="forward"))
                elif mode=="wrong":
                    self.assertEqual(out["status"],"position_detail_changed")
                else:
                    self.assertNotIn((340,320), calls)

    def test_ordered_viewport_resample_never_replays_a_click(self):
        for mode in ("jitter_stable", "league_changed", "stop", "failed_click"):
            with self.subTest(mode=mode):
                state = dict(reads=0, detail=False)
                def viewport(*args, **kwargs):
                    state["reads"] += 1
                    title = "JAGUAR XJR-15"
                    if mode == "stop":
                        ctx.tasker.stopping = True
                    return {"cards": [mp.MPCardVisual(0, (500,195,450,227), True, "HAS_OIL", 1000, True,
                            False, 5, 5, 3229, (500,250), vehicle_title=title, priority_index=0)], "dividers": []}
                def click(*_):
                    state["detail"] = True
                ctrl = _FakeController(on_action=click)
                ctx = _FakeContext(ctrl)
                list_frames = iter([LIST, _make_list_frame(League.SILVER)]) if mode == "league_changed" else None
                def cap(_):
                    if state["detail"]:
                        return DETAIL
                    return next(list_frames, _make_list_frame(League.SILVER)) if list_frames else LIST
                with patch.object(car_selection, "scan_mp_viewport", side_effect=viewport), \
                     patch.object(car_selection, "pixel_fingerprint_2x3", side_effect=[(i,) for i in range(12)]), \
                     patch.object(car_selection, "anchor_league_right_end", return_value={"via_next_tab": True}), \
                     patch.object(car_selection, "_tap", wraps=mp._tap) as tap:
                    if mode == "failed_click":
                        def stop_on_rejection(*_):
                            ctx.tasker.stopping = True
                            return False
                        tap.side_effect = stop_on_rejection
                    out = mp.select_mp_car_smart(ctx, League.BRONZE, max_pages_per_league=1,
                        selection_strategy={"cross_page_priority": True, "leagues": {"青铜": ["JAGUAR"]}},
                        capture_fn=cap, ocr_fn=lambda *_: words("开始"), sleep=lambda _: None)
                self.assertGreaterEqual(state["reads"], 1)
                if mode == "jitter_stable":
                    self.assertEqual(out["status"], "selected_ready")
                    self.assertEqual(ctrl.actions, [("click", 500, 250)])
                else:
                    self.assertFalse(ctrl.actions)
                    self.assertEqual(tap.call_count, int(mode == "failed_click"))
                    self.assertEqual(out["status"], "stopped" if mode in ("stop", "failed_click") else "no_playable_car_found")

    def test_single_maximum_before_partial_rank_needs_two_full_fractions(self):
        from test_mp_event_runtime import word
        card = mp.MPCardVisual(0,(410,195,454,227),True,"HAS_OIL",1000,False,False,5,5,3676,
                               (540,320),vehicle_title="TEST EB110")
        for case in ("complete","changed","different_model","weak","price","missing","other_cap"):
            with self.subTest(case=case):
                control = _FakeController()
                samples = []
                def ocr(_, frame, area):
                    if not control.actions:
                        return []
                    if area != (0,0,1280,720):
                        return [word("开始",1105,649),word("5/5",545,662)]
                    samples.append(True)
                    second = len(samples) == 3
                    current = "3,766" if len(samples) == 1 else "3,676/3,766"
                    if second:
                        current = {"changed":"3,675/3,766","other_cap":"3,676/3,767",
                                   "missing":"3,676"}.get(case,current)
                    name = "EB112" if second and case == "different_model" else "EB110"
                    rows = [word("TEST",215,119), word(name,212,147),
                            word(current,945,138,.74 if second and case=="weak" else .997)]
                    if case == "price" and second:
                        rows.append(word("确认购买",650,405))
                    return rows
                with patch.object(car_selection,"scan_mp_viewport",return_value={"cards":[card],"dividers":[]}):
                    out = mp.select_mp_car_smart(_FakeContext(control),League.BRONZE,
                        rank_catalog=[("TEST EB110",3766,5)],
                        capture_fn=lambda _: DETAIL if control.actions else LIST,ocr_fn=ocr,sleep=lambda _:None)
                self.assertEqual(control.actions,[("click",540,320)])
                self.assertEqual(len(samples),3)
                self.assertEqual(out["status"]=="selected_ready",case=="complete",out)
                if case=="complete":
                    self.assertTrue(out["performance"]["cap_rechecked"])
                    self.assertEqual(out["performance"]["rating"],3676)

    def test_rejected_ordered_detail_discards_coordinates(self):
        state = {"detail": False, "reads": 0, "anchors": 0, "opened": 0}
        def click(_, x, y):
            if y == 250:
                state["opened"] += 1
                state["detail"] = True
            else:
                state["detail"] = False
        def anchor(*args, **kwargs):
            state["anchors"] += 1
            return {"via_next_tab": True}
        def viewport(*args, **kwargs):
            state["reads"] += 1
            return {"cards": [mp.MPCardVisual(0, (x,195,450,227), True, "HAS_OIL", 1000, True,
                        False, 5, 5, 3229, (x,250), priority_index=i, vehicle_title=("first", "second")[i])
                      for i,x in enumerate((210, 360 if not state["opened"] else 510))], "dividers": []}
        ctrl = _FakeController(on_action=click)
        ctx = _FakeContext(ctrl)
        def identity(*_, frame=None):
            return [(120, 180, "TEST")], 3600 if state["opened"] == 1 else 3601
        with patch.object(car_selection, "scan_mp_viewport", side_effect=viewport), \
             patch.object(car_selection, "anchor_league_right_end", side_effect=anchor), \
             patch.object(car_selection, "detail_identity", side_effect=identity):
            out = mp.select_mp_car_smart(ctx, League.BRONZE, max_pages_per_league=1,
                rank_catalog=[("TEST", 4000, 5)],
                selection_strategy={"cross_page_priority": True, "leagues": {"青铜": ["first", "second"]}},
                capture_fn=lambda _: DETAIL if state["detail"] else LIST,
                ocr_fn=lambda *_: words("开始"), sleep=lambda _: None)
        self.assertEqual(out["status"], "selected_ready")
        self.assertEqual(out["attempts"][0]["card"]["priority_index"], 0)
        self.assertEqual(out["card"]["priority_index"], 1)
        self.assertEqual(state["anchors"], 2)
        self.assertEqual([x for _,x,y in ctrl.actions if y == 250], [210,510])

    def test_ordered_anchor_requires_seen_neighbor_before_back_swipe(self):
        for arrives in (True, False):
            ctx = _FakeContext(_FakeController())
            frames = iter([League.EMERALD, League.EMERALD, League.EMERALD, League.DIAMOND, League.EMERALD]
                          if arrives else [League.EMERALD] * 8)
            with patch.object(car_selection, "_tap", return_value=True), \
                 patch.object(car_selection, "_recover_from_blueprint_modal", side_effect=lambda _c, f, **kw: f), \
                 patch.object(car_selection, "selected_league", side_effect=lambda frame: frame), \
                 patch.object(car_selection, "no_inertia_swipe", return_value=True) as swipe:
                anchor = mp.anchor_league_right_end(ctx, League.EMERALD, capture_fn=lambda _: next(frames),
                                                    sleep=lambda _: None, confirm_tab=True)
            self.assertEqual(anchor["anchored"], arrives)
            self.assertEqual(swipe.call_count, int(arrives))

    def test_cross_page_priority_relocates_without_stale_coordinates(self):
        for mode in ("found", "relocate", "missing", "stop"):
            with self.subTest(mode=mode):
                state = dict(page=0, sweep=-1, detail=False)
                def anchor(*args, **kwargs):
                    state.update(page=0, sweep=state["sweep"] + 1)
                    return {"via_next_tab": True}
                def swipe(*args, **kwargs):
                    state["page"] += 1
                    return True
                def viewport(*args, **kwargs):
                    if mode == "stop":
                        ctx.tasker.stopping = True
                    i = 0 if state["page"] == 1 and mode == "found" else 1
                    x = 500 if i == 0 else 230 if state["sweep"] == 0 else 350
                    cards = [mp.MPCardVisual(0, (x,195,450,227), True, "HAS_OIL", 1000, True,
                                    False, 5, 5, 3229, (x, 250), priority_index=i)]
                    if mode == "missing" and state["sweep"]:
                        cards = []
                    return {"cards": cards, "dividers": []}
                def click(*_):
                    state["detail"] = True
                ctrl = _FakeController(on_action=click)
                ctx = _FakeContext(ctrl)
                with patch.object(car_selection, "scan_mp_viewport", side_effect=viewport), \
                     patch.object(car_selection, "no_inertia_swipe", side_effect=swipe), \
                     patch.object(car_selection, "anchor_league_right_end", side_effect=anchor):
                    out = mp.select_mp_car_smart(ctx, League.BRONZE, max_pages_per_league=2,
                        selection_strategy={"cross_page_priority": True, "leagues": {"青铜": ["first", "second"]}},
                        capture_fn=lambda _: DETAIL if state["detail"] else LIST,
                        ocr_fn=lambda *_: words("开始"), sleep=lambda _: None)
                if mode in ("found", "relocate"):
                    self.assertEqual(out["status"], "selected_ready")
                    self.assertEqual(ctrl.actions, [("click", 500 if mode=="found" else 350, 250)])
                    self.assertEqual(out["card"]["priority_index"], 0 if mode=="found" else 1)
                else:
                    self.assertFalse(ctrl.actions)
                    self.assertEqual(out["status"], "stopped" if mode=="stop" else "ordered_relocation_failed")

    def test_max_rank_threshold_and_unknown(self):
        cat = mp.max_rank_catalog(ROOT)
        self.assertEqual(len(cat),354)
        stars = {"lit":4,"total":5}
        self.assertEqual(mp.performance_gate(cat, "Lamborghini SC63", 3642, stars)["reason"], "below_rank_floor")
        self.assertEqual(mp.performance_gate(cat, "Lamborghini SC63", 3655, stars)["reason"], "below_rank_floor")
        self.assertIsNone(mp.performance_gate(cat, "Lamborghini SC63", 3656, stars)["reason"])
        self.assertEqual(mp.performance_gate([("TEST",4000,5)],"TEST",3600,stars)["reason"], "below_rank_floor")
        sc18 = mp.performance_gate(cat, "Lamborghini SC18", 3672, dict(lit=4,total=6))
        self.assertEqual((sc18["max_rank"],sc18["min_rank"],sc18["reason"]), (4079,3672,None))
        self.assertEqual(mp.performance_gate(cat, "Lamborghini SC18", 3671)["reason"], "below_rank_floor")
        for invalid in [None, 4080, 0]:
            self.assertEqual(mp.performance_gate(cat, "Lamborghini SC18", invalid)["reason"], "rating_unverified")
        self.assertEqual(mp.performance_gate(cat,"Unknown",4200,stars)["reason"],"unknown_max_rank")
        self.assertIsNone(mp.performance_gate(cat,"Lamborghini SC63",4000,dict(lit=3,total=5))["reason"])

    def test_pass_token_only_on_reward_card(self):
        import cv2
        from ma9_agent.common_popups import PASS_UNLOCK_CHECK
        img = cv2.imdecode(np.fromfile(ROOT / "captures/多人游戏_结算_通行证升级.png", np.uint8), 1)
        for y in (227, 535):
            det = classify_common_popup(words("级别","50","现已解锁") + [dict(text="蓝币", box=[318,y,48,19], confidence=.99)],
                                          frame=img,allow_settlement=True)
            self.assertEqual(det.reason==PASS_UNLOCK_CHECK, y==227)
            self.assertEqual(det.action,PopupActionKind.ABORT_SAFE)

    def test_post_detail_back_waits_for_auto_jump_and_rescans_before_swiping(self):
        from ma9_agent.mp_car_selection import _wait_list_settled
        from ma9_agent.mp_card_screen import MPCardVisual

        # 1. _wait_list_settled waits through Back transition + auto-scroll motion until 2 still frames.
        moving1 = _make_list_frame(League.BRONZE)
        moving1[240:340, 200:500] = (40, 120, 220)
        moving2 = _make_list_frame(League.BRONZE)
        moving2[240:340, 420:720] = (200, 80, 30)
        settled = _make_list_frame(League.BRONZE)
        settled[240:340, 620:920] = (50, 200, 90)
        seq = iter([DETAIL, DETAIL, moving1, moving2, settled, settled, settled])
        sleeps = []
        ctx = _FakeContext(_FakeController())
        final = _wait_list_settled(ctx, lambda _: next(seq), lambda s: sleeps.append(s))
        self.assertIs(final, settled)
        self.assertGreaterEqual(len(sleeps), 6)

        # 2. After detail rejection causes auto-jump to a new viewport containing a playable car,
        # select_mp_car_smart MUST re-recognize and pick the newly visible car WITHOUT swiping first.
        page_a = _make_list_frame(League.BRONZE)
        page_a[220:360, 120:420] = (30, 60, 190)
        page_b = _make_list_frame(League.BRONZE)
        page_b[220:360, 520:820] = (40, 190, 90)
        state = {"screen": page_a, "swipes": 0, "opened": []}

        card_bad = MPCardVisual(
            row=0, box=(120, 200, 450, 227), fully_visible=True,
            fuel_status="HAS_OIL", fuel_lime_px=900, gold_max=False,
            is_event_free_try=False, stars_lit=5, stars_total=5,
            rating=3900, safe_target=(260, 310), vehicle_title="LAMBORGHINI SC63", priority_index=None,
        )
        card_good = MPCardVisual(
            row=0, box=(520, 200, 450, 227), fully_visible=True,
            fuel_status="HAS_OIL", fuel_lime_px=900, gold_max=False,
            is_event_free_try=False, stars_lit=5, stars_total=5,
            rating=3939, safe_target=(660, 310), vehicle_title="PORSCHE CARRERA GT", priority_index=None,
        )
        det_bad = _make_detail_frame()
        det_good = _make_detail_frame()

        def on_action(kind, x, y):
            if kind == "click":
                if (x, y) == card_bad.safe_target:
                    state["opened"].append("bad")
                    state["screen"] = det_bad
                elif (x, y) == card_good.safe_target:
                    state["opened"].append("good")
                    state["screen"] = det_good
                elif (x, y) == (40, 30):
                    # Returning from bad detail auto-jumps the list to page_b!
                    state["screen"] = page_b

        def fake_read(frame, **_kw):
            if frame is page_a:
                return {"cards": [card_bad], "dividers": []}
            return {"cards": [card_bad, card_good], "dividers": []}

        def fake_ocr(_ctx, frame, _roi):
            if frame is det_bad:
                return [
                    {"text": "0/4", "box": [510, 650, 60, 28], "confidence": 0.99},
                    {"text": "开始", "box": [1080, 640, 60, 30], "confidence": 0.99},
                    {"text": "3,900", "box": [950, 120, 80, 24], "confidence": 0.99},
                    {"text": "LAMBORGHINI", "box": [220, 118, 150, 20], "confidence": 0.99},
                    {"text": "SC63", "box": [220, 146, 80, 22], "confidence": 0.99},
                ]
            if frame is det_good:
                return [
                    {"text": "5/5", "box": [510, 650, 60, 28], "confidence": 0.99},
                    {"text": "开始", "box": [1080, 640, 60, 30], "confidence": 0.99},
                    {"text": "3,939", "box": [950, 120, 80, 24], "confidence": 0.99},
                    {"text": "PORSCHE", "box": [220, 118, 120, 20], "confidence": 0.99},
                    {"text": "CARRERA GT", "box": [220, 146, 150, 22], "confidence": 0.99},
                ]
            return []

        def count_swipe(*_a, **_kw):
            state["swipes"] += 1
            return True

        ctrl = _FakeController(on_action=on_action)
        ctx2 = _FakeContext(ctrl)
        catalog = [("LAMBORGHINI SC63", 4062, 5), ("PORSCHE CARRERA GT", 4010, 5)]
        with patch.object(car_selection, "anchor_league_right_end", return_value={"anchored": True, "via_next_tab": False}), \
             patch.object(car_selection, "_grid_swipe", side_effect=count_swipe), \
             patch.object(car_selection, "scan_mp_viewport", side_effect=fake_read):
            out = car_selection.select_mp_car_smart(
                ctx2, League.BRONZE, rank_catalog=catalog, ensure_owned_filter=False,
                selection_strategy={"zero_swipe_fast_reuse": False, "allow_lower_league_fallback": False},
                capture_fn=lambda _: state["screen"], ocr_fn=fake_ocr, sleep=lambda _: None,
            )
        self.assertEqual(out["status"], "selected_ready")
        self.assertEqual(out["performance"]["model"], "PORSCHE CARRERA GT")
        self.assertEqual(state["opened"], ["bad", "good"])
        self.assertEqual(state["swipes"], 0)


