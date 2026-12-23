"""The page catalogue on committed captures, and one complete race over real pixels.

``fixtures/engine/ocr_rows.json`` holds PP-OCR output for these captures. Text that is neither a number nor known
interface wording was replaced by dots, so it contains no player names.
"""
import json
from pathlib import Path
import unittest
from unittest import mock

import cv2
import numpy as np

from engine_kit import Rig, VirtualClock
from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort, StoragePaths
from ma9_agent.engine import ledger as L
from ma9_agent.engine.evidence import Observation, PageCatalog, Risk
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Verdict
from ma9_agent.engine.host import Host
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mp_flow import Choice, MultiplayerJob, Drive, Selection
from ma9_agent.engine.mp_pages import multiplayer_pages

ROOT = Path(__file__).resolve().parents[2]
ROWS = json.loads((Path(__file__).parent / "fixtures/engine/ocr_rows.json").read_text("utf-8"))
CATALOG = PageCatalog(multiplayer_pages(ROOT))
_shots, _seen = {}, {}


def shot(name):
    """(frame, rows) of the one capture whose file name ends like this."""
    if name not in _shots:
        path, = [p for p in ROWS if Path(p).stem == name or Path(p).stem == "多人游戏_" + name]
        frame = cv2.imdecode(np.fromfile(ROOT / path, np.uint8), cv2.IMREAD_COLOR)
        _shots[name] = frame, tuple(dict(text=t, confidence=c, box=[x, y, w, h]) for t, c, x, y, w, h in ROWS[path])
    return _shots[name]


def read(name):
    if name not in _seen:
        frame, rows = shot(name)
        _seen[name] = CATALOG.read(Observation(1, 0.0, frame, rows))
    return _seen[name]


PAGES = {
    "主页未选中_无奖励": ("home", {}), "传奇通行证_主页选中_有奖励": ("home", {}),
    "主页选中_白金": ("hub", dict(closed=("试驾挑战", "周末对决"))),
    "主页选中_无奖励": ("hub", dict(closed=("周末对决",))),
    "经典系列赛_首页_白金": ("lobby", dict(league="白金", rating=1319, milestone=34000)),
    "经典系列赛_首页_白银": ("lobby", dict(league="白银", rating=1124)),
    "经典系列赛_首页_黄金": ("lobby", dict(league="黄金", rating=1175)),
    "结算_返回后": ("lobby", dict(league="白银", rating=1128)),
    "选车_白金起点_仅拥有开启": ("garage", dict(league="白金")),
    "选车_白银起点_仅拥有开启": ("garage", dict(league="白银")),
    "车辆详情_Ferrari J50_可开始_TouchDrive开": ("detail", dict(playable=True, touchdrive=True, score=3229, fuel=5)),
    "车辆详情_Ferrari J50_可开始_TouchDrive关": ("detail", dict(touchdrive=False, score=3229)),
    "车辆详情_Ferrari J50_无燃油_TouchDrive开": ("detail", dict(playable=False, fuel=0)),
    "车辆详情_Porsche Panamera Turbo S_可开始_TouchDrive开": ("detail", dict(playable=True, fuel=4)),
    "车辆详情_Porsche Panamera Turbo S_无燃油_TouchDrive开": ("detail", dict(playable=False, fuel=0)),
    "车辆详情_Renault TREZOR_不可开始_缺图纸": ("menu", {}),
    "车辆详情_Ferrari 599XX EVO_段位不可用_黄金": ("menu", {}),
    "匹配中": ("matching", {}), "赛道加载_沙漠高速_沙漠狂奔": ("loading", {}),
    "赛道加载_神山垭口_坠落": ("loading", {}), "比赛中_神山垭口_坠落_进度18": ("race", {}),
    "比赛中_神山垭口_坠落_进度91": ("race", {}),
    "结算_成绩": ("standings", dict(finish_rank=6, race_time="01:35.132")),
    "结算_奖励": ("rewards", dict(finish_rank=6, coins_earned=2520)), "结算_跳过广告": ("offer", {}),
    "结算_通行证升级": ("purchase", {}), "段位_降级_到白银": ("league_change", {}),
    "段位_升级_到黄金": ("receipt", {}), "服务器错误": ("server_error", dict(code="server_3")),
    "名人堂奖励": ("receipt", {}),
}


class CatalogTests(unittest.TestCase):
    def test_every_capture_is_one_known_page(self):
        self.assertEqual(len(PAGES), len(ROWS))
        for name, (page, facts) in PAGES.items():
            with self.subTest(name):
                seen = read(name)
                self.assertEqual(seen.page, page, seen.note)
                self.assertEqual({k: seen.facts.get(k) for k in facts}, facts)

    def test_only_a_ready_car_offers_a_start(self):
        offers = {n for n in PAGES if "发车" in read(n).read.controls}
        self.assertEqual(offers, {n for n in PAGES if "_可开始_" in n})

    def test_the_season_pass_offer_can_only_be_closed(self):
        seen = read("结算_通行证升级")
        self.assertTrue(seen.spec.hazard)
        self.assertEqual(set(seen.read.controls), {"X"})

    def test_a_hallucinated_currency_sign_is_noise_and_not_an_offer(self):
        """OCR reads a euro sign into the demotion badge. No price stands next to it."""
        seen = read("段位_降级_到白银")
        self.assertEqual((seen.risk.level, seen.risk.words), (Risk.GLYPH, ("€",)))

    def test_nothing_is_recognised_without_text(self):
        for name in ("结算_通行证升级", "车辆详情_Ferrari J50_可开始_TouchDrive开"):
            seen = CATALOG.read(Observation(1, 0.0, shot(name)[0], ()))
            self.assertNotIn("发车", seen.read.controls if seen.read else {})


J50 = "车辆详情_Ferrari J50_可开始_TouchDrive开"


class Film:
    """Real captures in the order of a race. Only a tap inside the right button moves it on."""

    ROUTE = {("主页未选中_无奖励", "多人"): "主页选中_白金", ("主页选中_白金", "经典系列赛"): "经典系列赛_首页_黄金",
             ("经典系列赛_首页_黄金", "选车"): "选车_白银起点_仅拥有开启",
             (J50, "发车"): ("匹配中", "赛道加载_神山垭口_坠落", "比赛中_神山垭口_坠落_进度18"),
             ("结算_成绩", "继续"): "结算_奖励", ("结算_奖励", "继续"): "结算_跳过广告",
             ("结算_跳过广告", "错失机会"): "结算_通行证升级", ("结算_通行证升级", "X"): "段位_降级_到白银",
             ("段位_降级_到白银", "确定"): "结算_返回后"}

    def __init__(self, case, start="主页未选中_无奖励"):
        self.case, self.name, self.later, self.pressed = case, start, [], []
        self.temp = Rig([])  # Only for its folder and clock.
        case.addCleanup(self.temp.close)
        self.clock = VirtualClock()
        self.ledger = StartLedger(self.temp.folder / "starts.jsonl", self.clock.wall)
        observer = Observer(self.capture, lambda frame: shot(self.name)[1], CATALOG, self.clock, lambda: False)
        self.events = []
        journal = lambda event, **fields: self.events.append((event, fields))
        self.gateway = Gateway(observer, self.tap, self.ledger, journal=journal)
        self.job = MultiplayerJob(self.gateway, self.clock, self, journal=journal)

    def show(self, *names):
        self.later = [(self.clock.monotonic() + 3.0 * i, n) for i, n in enumerate(names)]

    def capture(self):
        self.clock.sleep(.2)
        while self.later and self.later[0][0] <= self.clock.monotonic():
            self.name = self.later.pop(0)[1]
        return shot(self.name)[0]

    def tap(self, x, y):
        for control, target in read(self.name).read.controls.items():
            left, top, w, h = target.box
            if left <= x <= left + w and top <= y <= top + h:
                self.pressed.append((self.name, control))
                following = self.ROUTE[self.name, control]
                self.show(*((following,) if isinstance(following, str) else following))
                return True
        self.case.fail(f"tap at {x},{y} hits nothing on {self.name}")

    def choose(self, league):
        self.case.assertEqual((league, self.name), ("黄金", "选车_白银起点_仅拥有开启"))
        self.show(J50)
        return Selection(Choice.READY, "selected_ready", 3229)

    def drive(self, entered, *, joining):
        self.case.assertFalse(joining)
        entered()
        self.show("结算_成绩")
        return Drive.FINISHED


class ReplayTests(unittest.TestCase):
    def test_one_race_from_the_home_page_back_to_the_lobby(self):
        film = Film(self)
        outcome = film.job.run()
        self.assertEqual((outcome.kind, outcome.result), ("finished", "round"), film.events[-5:])
        self.assertEqual(film.pressed, list(Film.ROUTE))  # Every button exactly once, in this order.
        entry, = film.ledger.entries.values()
        self.assertEqual(entry.phase, L.SETTLED)
        self.assertEqual({k: entry.facts[k] for k in ("finish_rank", "coins_earned", "confirmed")},
                         dict(finish_rank=6, coins_earned=2520, confirmed=True))

    def test_the_same_race_through_the_android_bridge(self):
        """A 1920x1080 phone, taps in its own pixels, and a read-only bundle beside a private data folder."""
        film, taps = Film(self), []

        def tap(x, y, *_):
            taps.append((x, y))
            return film.tap(x / 1.5, y / 1.5)

        port = CallableDevicePort(capture_fn=lambda: cv2.resize(film.capture(), (1920, 1080)),
                                  ocr_fn=lambda image, roi, **_: list(shot(film.name)[1]), tap_fn=tap,
                                  map_inputs_to_raw=True)
        storage = StoragePaths.android(bundle_root=ROOT, data_root=film.temp.folder)
        with mock.patch("ma9_agent.engine.host.SystemClock", lambda stopping: film.clock):
            host = Host(AndroidContextBridge(port, storage=storage), film.temp.folder / "ignored")
        outcome = MultiplayerJob(host.gateway, host.clock, film, journal=host.journal).run()
        self.assertEqual((outcome.kind, outcome.result), ("finished", "round"))
        self.assertEqual(film.pressed, list(Film.ROUTE))
        self.assertTrue(any(x > 1280 or y > 720 for x, y in taps))
        entry, = StartLedger(film.temp.folder / "debug/engine/starts.jsonl", film.clock.wall).entries.values()
        self.assertEqual((entry.phase, entry.facts["confirmed"]), (L.SETTLED, True))

    def test_the_start_page_of_a_stranger_is_left_and_not_pressed(self):
        """A car page this run did not choose is only something to go back from."""
        film = Film(self, J50)
        film.ROUTE = {**Film.ROUTE, (J50, "返回"): "主页未选中_无奖励"}
        film.job.run()
        self.assertEqual(film.pressed[0], (J50, "返回"))
        self.assertEqual(film.pressed.count((J50, "发车")), 1)

    def test_an_empty_car_and_a_switched_off_touchdrive_never_start(self):
        for name in ("车辆详情_Ferrari J50_无燃油_TouchDrive开", "车辆详情_Ferrari J50_可开始_TouchDrive关"):
            with self.subTest(name):
                film = Film(self)
                film.choose = lambda league, name=name: (film.show(name), Selection(Choice.READY, "", 3229))[1]
                outcome = film.job.run()
                self.assertEqual((outcome.kind, outcome.result), ("failed", "car_not_ready"))
                self.assertEqual(film.ledger.used(), 0)

    def test_the_gateway_refuses_everything_but_closing_on_the_purchase_page(self):
        film = Film(self, "结算_通行证升级")
        for _ in range(6):
            film.gateway.look()
        for effect in (Effect.OPEN, Effect.CONTINUE, Effect.BACK):
            self.assertEqual(film.gateway.press("X", effect).verdict, Verdict.VETO)
        self.assertEqual(film.pressed, [])
        self.assertEqual(film.gateway.press("X", Effect.DISMISS).verdict, Verdict.SENT)


if __name__ == "__main__":
    unittest.main()
