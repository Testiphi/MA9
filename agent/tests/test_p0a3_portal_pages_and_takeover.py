"""Navigation-only portal evidence, replayed with the real catalog and gateway."""
import os
import site
import sys
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np

from engine_kit import Rig, Screen, VirtualClock, spec
from ma9_agent.android_gauntlet import _prepare_ranked
from ma9_agent.gauntlet_guard import Halt
from ma9_agent.engine.chart import Finish, Wait
from ma9_agent.engine.evidence import Observation, Risk, RiskReport
from ma9_agent.engine.gateway import Effect, Gateway, Observer
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.nav import DEFAULT_NAV_GRAPH, make_navigate_state, run_navigate_to
from ma9_agent.engine.nav.navigator import reset_portal
from ma9_agent.engine.portal_pages import PORTALS, duel_controls
from ma9_agent.viewport import bind_capture, capture_canvas, layout_of_frame
from test_v026_track3_viewport_nav import word
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
QA = ROOT.parents[1] / "v026_dual_qa_20261229"
ICON = cv2.imread(str(ROOT / "assets/resource/image/navigation/home.png"))
CAT = DEFAULT_REGISTRY.catalog_for(root=ROOT)


def portal(title, caption, width=1280, height=720, pos=.5, cut=1):
    frame, layout = capture_canvas(np.full((height, width, 3), 26, np.uint8))
    ih, iw = ICON.shape[:2]
    x, y = layout.active_right-round(iw*.64), round(.65*ih)
    top, left = y-ih//2, x-iw//2
    frame[top:top+ih, left:left+iw] = ICON
    bx, by, r = round(.09*width), round(pos*height), round(height*.03)
    cv2.circle(frame, (bx, by), r, (160, 90, 220), -1)
    bind_capture(frame, layout=layout, overlay=(bx-r, by-r, bx+r, by+r))
    rows = (word(title[:cut], width//4, height//5), word(title[cut:], width//4, height//5+31),
            word(caption, width//2, height//3), word("M9", bx, by),
            word("18,234", width//2, height//2), word("125", width*3//4, height//2),
            word("条件已保存", width//2, round(.96*height)))
    return Observation(1, 0., frame, rows)


def replay(*samples, first=None):
    clock, taps = VirtualClock(), []
    ledger = StartLedger(None, clock.wall)
    current = None

    def capture():
        nonlocal current
        current = first if first is not None and current is None else samples[min(len(taps), len(samples)-1)]
        return current.frame

    def tap(x, y):
        taps.append((x, y))
        return True

    observer = Observer(capture, lambda _: list(current.rows), CAT, clock, lambda: False)
    return SimpleNamespace(gateway=Gateway(observer, tap, ledger), clock=clock), taps


class PortalNavigation(TestCase):
    def test_queue_handoffs(self):
        # The gallery hands off to each event's own reader. Paid lookalikes have no graph edges.
        cases = (
            ("home.*", ("shop_packs", "home"), ("主页",)),
            ("daily.loot_hub", ("pass_rewards", "home", "daily_gallery", "loot_hub"), ("主页", "探索赛事", "战利品入口")),
            ("daily.gallery", ("loot_hub", "daily_gallery"), ("返回",)),
            ("daily.gallery", ("daily_hunt_hub", "daily_gallery"), ("返回",)),
            ("mp.hub", ("daily_cups_hub", "home", "hub"), ("主页", "多人")),
            ("duel.lobby", ("club_hub", "home", "hub", "duel_lobby"), ("主页", "多人", "对决")),
        )
        for goal, pages, buttons in cases:
            with self.subTest(goal=goal, source=pages[0]):
                frames = [Screen(p, {"active_tab": "home.daily"} if p == "home" else {},
                                 buttons=(b, "购买", "领取", "补充")) for p, b in zip(pages, (*buttons, "返回"))]
                rig = Rig([spec(p) for p in pages], lambda: frames[min(len(rig.taps), len(buttons))])
                self.addCleanup(rig.close)
                self.assertEqual(run_navigate_to(rig, goal).result, "arrived", rig.events[-3:])
                self.assertEqual(rig.taps, list(buttons))
                self.assertFalse(rig.ledger.in_flight)

    def test_graph_and_layout_variants(self):
        self.assertEqual(DEFAULT_NAV_GRAPH.problems(DEFAULT_REGISTRY), [])
        edge, = DEFAULT_NAV_GRAPH.plan_route("mp.hub", "duel.lobby")
        self.assertEqual((edge.control, edge.effect), ("对决", Effect.OPEN))
        cases = (("对决", "赛区V"), ("传奇商店", "免费包"), ("传奇通行证", "全部领取"), ("我的俱乐部", "成员"))
        self.assertEqual(CAT.read(portal("我的俱乐部", "里程碑")).page, "notice")
        for width, height in ((1280, 720), (1280, 802), (1570, 720), (1600, 720)):
            for name, (title, body) in zip(PORTALS, cases, strict=True):
                for i, pos in enumerate((.12, .5, .85)):
                    with self.subTest(name=name, width=width, pos=pos):
                        obs = portal(title, body, width, height, pos, 1+i % (len(title)-1))
                        seen = CAT.read(obs)
                        self.assertEqual((seen.page, seen.facts.get("nav_node")), (name, PORTALS[name]), seen.note)
                        self.assertEqual(set(seen.read.controls), {"主页"})
                        for dest in ("mp.hub", "daily.gallery", "daily.loot_hub"):
                            first = DEFAULT_NAV_GRAPH.plan_route(PORTALS[name], dest, available_controls={"主页"})[0]
                            self.assertEqual((first.control, first.effect), ("主页", Effect.BACK))

    def test_prices_never_become_targets(self):
        for title, caption in (("传奇通行证", "购买级别"), ("传奇商店", "免费包")):
            obs = portal(title, caption)
            for price in ("￥6", "1,288蓝币", "购买礼包", "确认购买", "是否兑换"):
                paid = replace(obs, rows=(*obs.rows, word(price, 640, 405)))
                seen = CAT.read(paid)
                if seen.page in PORTALS:
                    self.assertLessEqual(set(seen.read.controls), {"主页", "返回"})
                host, taps = replay(paid)
                reset_portal(host)
                self.assertEqual(taps, [], price)

    def test_pack_reference_is_not_a_store_heading(self):
        for width, height in ((1280, 802), (1600, 720)):
            obs = portal("试驾赛事", "精选奖励", width, height)
            for copy in ("限时卡包", "收集图纸，为限时卡包做好准备"):
                rows = (*obs.rows, word(copy, width//2, height//2), word("免费包", width//2, 3*height//4))
                seen = CAT.read(replace(obs, rows=rows))
                self.assertNotEqual(seen.page, "shop_packs")
                self.assertNotEqual(seen.facts.get("nav_node"), "shop.packs")

    def test_duel_context_and_vetoes(self):
        obs = portal("俱乐部", "里程碑")
        for label in ("对决", "擂台"):
            tabs = tuple(word(t, 160+i*174, 660) for i, t in enumerate(("每日", "赛季", "通行证")))
            rows = (*tabs, word("世界系列赛", 310, 450), word(label, 920, 410), word("赛区V", 920, 450),
                    word("周末对决", 610, 410))
            clear = replace(obs, rows=rows)
            self.assertEqual(duel_controls(clear)["对决"].point, (920, 410))
            for text in ("已结束", "确认购买", "50蓝币"):
                self.assertFalse(duel_controls(replace(clear, rows=(*rows, word(text, 920, 410)))))
            self.assertFalse(duel_controls(replace(obs, rows=(*obs.rows, word(label, 920, 410)))))
        seen = CAT.read(obs)
        state = make_navigate_state("approach", "mp.hub", on_target=Finish("ready"), pages=("menu",))
        run = SimpleNamespace(purse=Mock(), launched=False)
        unsafe = replace(seen, risk=RiskReport(Risk.DIALOG))
        self.assertIsInstance(state.on[seen.page](run, unsafe), Wait)
        host, taps = replay(obs)
        folder = self.enterContext(TemporaryDirectory())
        ledger = host.gateway.ledger = StartLedger(Path(folder)/"starts.jsonl", host.clock.wall)
        permit = ledger.reserve("classic")
        ledger.arm(permit)
        self.assertFalse(reset_portal(host))
        with self.assertRaisesRegex(Halt, "上一场比赛还没结算"):
            _prepare_ranked(host)
        self.assertEqual(run_navigate_to(host, "home.*").result, "nav_start_pending")
        self.assertTrue(ledger.in_flight)
        self.assertEqual(taps, [])

    def test_pack_shelf_variants(self):
        for w, h in ((1280, 720), (1280, 802), (1600, 720)):
            for cut, pos in enumerate((.15, .5, .85), 1):
                obs = portal("卡牌包详情", "精选", w, h, pos, cut)
                rows = [*obs.rows, *(word(s, w//7, round(y*h)) for s, y in
                                     (("热销", .3), ("新手专属", .4), ("卡牌包", .6)))]
                for x, n in ((.38, "15"), (.61, "1,280"), (.84, "3")):
                    rows.extend((word(f"最多可获得{n}张卡牌", round(x*w), round(.45*h)),
                                 word("立刻获取", round(x*w), round(.76*h))))
                with self.subTest(width=w, height=h, cut=cut):
                    shelf = replace(obs, rows=tuple(rows))
                    seen = CAT.read(shelf)
                    self.assertEqual((seen.page, set(seen.read.controls)), ("shop_packs", {"主页"}))
                    for cue in ("确认购买", "蓝币", "¥128.00"):
                        paid = replace(shelf, rows=(*rows, word(cue, w//2, h//2)))
                        self.assertEqual(CAT.read(paid).page, "purchase")
                        self.assert_blocked(paid)

    def assert_blocked(self, obs):
        host, taps = replay(obs)
        with self.assertRaisesRegex(Halt, "无法安全进入擂台") as error:
            _prepare_ranked(host)
        self.assertNotIn("结算", error.exception.reason)
        self.assertEqual(taps, [])

    @staticmethod
    def reader():
        with patch.object(sys, "path", [*sys.path, site.getusersitepackages()]):
            ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS") or ROOT.parents[2]/"assets/resource/model/ocr"))

        def read(path):
            frame = capture_canvas(cv2.imread(str(QA/path)))[0]
            return Observation(1, 0., frame, tuple(ocr(frame)))

        return read

    def test_onnx_mumu_store_to_gauntlet(self):
        read = self.reader()
        base = Path("v5_v029_117_1c97276a/mumu/repro_samples")
        blocked = read(base/"store_check/store_failed.png")
        self.assert_blocked(blocked)
        home = read("v2_proactive_matrix_mumu/repro_samples/free_readonly/manual_shop.png")
        hub = read("v3_mumu_5e2ee592/g_hub.png")
        multiplayer = CAT.read(home).read.controls["多人"].point
        duel = CAT.read(hub).read.controls["对决"].point
        for source in ("store_retry_20261230-022726-037924_gauntlet/store_retry_003.png",
                       "store_check/store_004.png"):
            store = read(base/source)
            grid = CAT.read(store)
            self.assertEqual((grid.page, grid.risk.level), ("shop_packs", Risk.CLEAR))
            self.assertEqual(set(grid.read.controls), {"返回", "主页"})
            missing = replace(store, rows=tuple(r for r in store.rows if "卡牌包详情" not in r["text"]))
            variants = [(store, "主页"), (missing, "主页")]
            for lost, other in (("主页", "返回"), ("返回", "主页")):
                frame = store.frame.copy()
                x, y, w, h = grid.read.controls[lost].box
                frame[y:y+h, x:x+w] = 0
                single = replace(store, frame=frame)
                self.assertEqual(set(CAT.read(single).read.controls), {other})
                transient = replace(missing, frame=frame)
                self.assertEqual(CAT.read(transient).page, "purchase")
                self.assert_blocked(transient)
                variants.append((single, other))
            host, taps = replay(store, home, hub, first=transient)
            _prepare_ranked(host)
            self.assertEqual(taps, [grid.read.controls["主页"].point, multiplayer])
            host, taps = replay(blocked, first=transient)
            self.assertFalse(reset_portal(host, duel=True))
            self.assertEqual(taps, [])
            for obs, label in variants:
                with self.subTest(source=source, exit=label):
                    host, taps = replay(obs, home, hub, portal("擂台", "防守阵容"))
                    _prepare_ranked(host)
                    self.assertEqual(taps, [grid.read.controls[label].point, multiplayer])
                    self.assertEqual(run_navigate_to(host, "duel.lobby").result, "arrived")
                    self.assertEqual(taps, [grid.read.controls[label].point, multiplayer, duel])
                    self.assertFalse(host.gateway.ledger.in_flight)

    def test_onnx_takeover_and_duel(self):
        read = self.reader()
        for hall, shop in (("v3_mumu_5e2ee592/g_hub.png", "v2_proactive_matrix_mumu/shop_now.png"),
                           ("w6_y700/hrun.png", "y700_hw_free_12s.png")):
            hub, store = read(hall), read(shop)
            seen, grid = CAT.read(hub), CAT.read(store)
            self.assertEqual((seen.page, grid.page), ("hub", "shop_packs"))
            self.assertEqual((grid.risk.level, grid.raw.level), (Risk.CLEAR, Risk.DIALOG))
            self.assertEqual(set(grid.read.controls), {"主页", "返回"})
            for control in grid.read.controls.values():
                x, y, width, height = control.box
                covered = bind_capture(store.frame.copy(), layout=layout_of_frame(store.frame),
                                       overlay=(x, y, x+width, y+height))
                self.assertEqual(CAT.read(replace(store, frame=covered)).page, "purchase")
            # Keep both navigation icons, title, rail and footers visible under the offer.
            h, w = store.frame.shape[:2]
            for cue in ("购买商品包", "1,688蓝币", "￥68.00", "观看广告", "确认购买"):
                with self.subTest(store=shop, cue=cue):
                    paid = replace(store, rows=(*store.rows, word(cue, w//2, round(.65*h))))
                    hazard = CAT.read(paid)
                    self.assertEqual((hazard.page, hazard.risk.level), ("purchase", Risk.DIALOG))
                    self.assertTrue(hazard.spec.hazard)
                    self.assertLessEqual(set(hazard.read.controls), {"X"})
                    host, taps = replay(paid)
                    self.assertFalse(reset_portal(host))
                    self.assertEqual(taps, [])
            for duel in (False, True):
                host, taps = replay(store, hub)
                self.assertTrue(reset_portal(host, duel=duel))
                self.assertEqual(taps, [grid.read.controls["主页"].point])
            host, taps = replay(hub, portal("擂台", "防守阵容"))
            result = run_navigate_to(host, "duel.lobby")
            self.assertEqual(result.result, "arrived")
            self.assertEqual(taps, [seen.read.controls["对决"].point])
            self.assertFalse(host.gateway.ledger.in_flight)
