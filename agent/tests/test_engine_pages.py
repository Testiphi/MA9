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
import mp_promotion_fixtures as drawn
from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort, StoragePaths
from ma9_agent.engine import ledger as L
from ma9_agent.engine.closeup import (GAP, SCALES, add_rows, arrange, read_difference, read_places,
                                      with_difference)
from ma9_agent.engine.evidence import Car, Observation, PageCatalog, Risk
from ma9_agent.engine.gateway import PULSE, Effect, Gateway, Observer, Verdict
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


def capture(name):
    """The pixels of any committed capture, also of one without archived text."""
    path, = (ROOT / "captures").glob(f"*{name}.png")
    return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)


def read(name):
    if name not in _seen:
        frame, rows = shot(name)
        _seen[name] = CATALOG.read(Observation(1, 0.0, frame, rows))
    return _seen[name]


def trade_card():
    """No capture in the repository shows an earned card with a trade value, so this one is drawn."""
    frame, rows, _ = drawn.receipt(cards=True)
    return frame, tuple(rows)


def mixed_cards(height, dx, *, coins="88,000", tokens="28", glare=False, damage=False, local="48"):
    """Blueprint, gold and tokens in one scrolled row, drawn like the archived captures that are not public.

    With ``glare`` the red T is read as a pound sign. ``local`` is what the line reader then sees.
    """
    frame, rows, _ = drawn.receipt()
    base, dy = frame, (height - 720) // 2
    frame = np.zeros((height, 1280, 3), np.uint8)
    frame[:140], frame[-140:] = base[:140], base[-140:]
    word = lambda text, x, y, w=52, c=.99: dict(text=text, box=[x - w // 2, y - 11, w, 22], confidence=c)
    x = 74 + dx
    rows = [*rows[:2], word("继续", 1154, height - 62), word("史诗卡牌", x, 192 + dy), word("图纸", x + 84, 224 + dy),
            word("x1", x + 76, 249 + dy), word("交易价格：", x, 504 + dy),
            word("£48", x + 2, 528 + dy, 54, .74) if glare else word("T48", x + 2, 528 + dy)]
    if glare:
        frame[494 + dy:514 + dy, max(0, x - 35):x + 35] = (64, 0, 255)
        frame[500 + dy:504 + dy, x - 31:x + 19] = 255
        frame[520 + dy:536 + dy, x + 1:x + 19] = (0, 210, 241)
    frame[521 + dy:536 + dy, x - 21:x - 6] = (83, 0, 255)
    frame[523 + dy:526 + dy, x - 18:x - 8] = 0
    frame[526 + dy:534 + dy, x - 14:x - 12] = 0
    if damage:
        frame[523 + dy:535 + dy, x - 15:x - 11] = (64, 0, 255)
    images = StoragePaths.desktop(ROOT).image_root
    for left, title, value, art in ((x + 283, "金币", coins, "navigation/loop/award_credits.png"),
                                    (x + 566, "蓝币", tokens, "daily_events/award_token.png")):
        art = cv2.imdecode(np.fromfile(images / art, np.uint8), 1)
        top, side = 334 + dy - art.shape[0] // 2, left + 4 - art.shape[1] // 2
        frame[top:top + art.shape[0], side:side + art.shape[1]] = art
        rows += [word(title, left + 80, 224 + dy), word(value, left, 455 + dy)]
    LINES[frame.tobytes()] = local, 515 + dy
    return frame, tuple(rows)


LINES = {}


def read_line(frame, roi):
    """The line reader, for the caption and the amount below it."""
    local, middle = LINES[frame.tobytes()]
    return [dict(text="交易价格：" if roi[1] + roi[3] / 2 < middle else local, box=roi, confidence=.996)]


MIXED = PageCatalog(multiplayer_pages(ROOT, read_line))
look = lambda frame, rows: MIXED.read(Observation(1, 0.0, frame, tuple(rows)))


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
    "车辆详情_Porsche Mission R_可开始_TouchDrive开": ("detail", dict(playable=False, pulse=True, score=3229, fuel=5)),
    "车辆详情_Porsche Panamera Turbo S_可开始_TouchDrive开": ("detail", dict(playable=True, fuel=4)),
    "车辆详情_Porsche Panamera Turbo S_无燃油_TouchDrive开": ("detail", dict(playable=False, fuel=0)),
    "车辆详情_Renault TREZOR_不可开始_缺图纸": ("menu", {}),
    "车辆详情_Ferrari 599XX EVO_段位不可用_黄金": ("menu", {}),
    "匹配中": ("matching", dict(matchmaking=True)), "赛道加载_沙漠高速_沙漠狂奔": ("loading", {}),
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
        self.assertEqual(offers, {n for n in PAGES if "_可开始_" in n and not read(n).facts["pulse"]})

    def test_the_season_pass_offer_can_only_be_closed(self):
        seen = read("结算_通行证升级")
        self.assertTrue(seen.spec.hazard)
        self.assertEqual(set(seen.read.controls), {"X"})

    def test_a_hallucinated_currency_sign_is_noise_and_not_an_offer(self):
        """OCR reads a euro sign into the demotion badge. No price stands next to it, only the button of the page."""
        seen = read("段位_降级_到白银")
        self.assertEqual((seen.risk.level, seen.risk.words), (Risk.ASK, ("€", "确定")))

    def test_an_earned_token_card_is_explained_and_nothing_else_is(self):
        """The title belongs to the card because its amount is printed under it. Any other word stays a warning."""
        frame, rows = shot("名人堂奖励")
        look = lambda words: CATALOG.read(Observation(1, 0.0, frame, tuple(words)))
        self.assertEqual((look(rows).risk.level, look(rows).raw.level), (Risk.CLEAR, Risk.NOUN))
        amount = [r for r in rows if r["text"] != "28"]
        self.assertEqual(look(amount).risk.level, Risk.NOUN)
        title = next(r for r in rows if r["text"] == "蓝币")
        beside = lambda text, dx: dict(text=text, confidence=.9, box=[title["box"][0] + dx, title["box"][1], 60, 24])
        for extra, level in ((beside("使用", -70), Risk.NOUN), (beside("蓝币", 300), Risk.NOUN), (beside("购买", 200), Risk.OFFER),
                             (beside("确认", 200), Risk.ASK), (beside("价格", 200), Risk.ASK), (beside("¥6", 200), Risk.OFFER)):
            self.assertGreaterEqual(look([*rows, extra]).risk.level, level, extra)

    def test_a_trade_value_is_explained_only_on_a_card_whose_every_mark_was_found(self):
        frame, rows = trade_card()
        look = lambda words, image=frame: CATALOG.read(Observation(1, 0.0, image, tuple(words)))
        seen = look(rows)
        self.assertEqual((seen.page, seen.risk.level, seen.raw.level), ("receipt", Risk.CLEAR, Risk.ASK))
        caption = next(r for r in rows if r["text"] == "交易价格:")["box"]
        for text in ("购买", "支付", "充值", "广告", "确认", "¥6", "交易价格:"):
            for dx, dy in ((0, 48), (90, 0), (-90, 24)):    # Next to the caption, where the first version was blind.
                extra = dict(text=text, confidence=.9, box=[caption[0] + dx, caption[1] + dy, 60, 24])
                self.assertGreater(look([*rows, extra]).risk.level, Risk.GLYPH, (text, dx, dy))
        plain = frame.copy()
        plain[caption[1] + 20:caption[1] + 70, caption[0] - 60:caption[0] + 160] = 0   # Without the red mark.
        self.assertEqual(look(rows, plain).risk.level, Risk.ASK)
        for missing in ("图纸", "20", "稀有卡牌"):
            self.assertEqual(look([r for r in rows if r["text"] != missing]).risk.level, Risk.ASK, missing)

    def test_a_mixed_row_of_earned_cards_is_explained_wherever_it_rests(self):
        for height in (720, 802):
            for dx in (-39, -35, -33, -17, 0, 8, 75, 218):
                frame, rows = mixed_cards(height, dx)
                seen = look(frame, rows)
                self.assertEqual((seen.page, seen.risk.level, seen.read.identity[1:], seen.read.provisional),
                                 ("receipt", Risk.CLEAR, ("48", 88000, (28,)), False), (height, dx, seen.risk, seen.note))
                self.assertEqual(seen.raw.level, Risk.NOUN)
                self.assertEqual(set(seen.read.controls), {"继续"})

    def test_a_mixed_row_that_is_not_proven_stays_a_warning(self):
        for dx in (-33, 0):
            self.unproven(dx)

    def unproven(self, dx):
        frame, rows = mixed_cards(802, dx)
        dark = lambda left, top, w, h: (lambda f: f.__setitem__((slice(top, top + h), slice(left, left + w)), 0) or f)(frame.copy())
        damaged = [("no gold art", dark(293 + dx, 330, 144, 98)), ("no token art", dark(573 + dx, 330, 144, 98)),
                   ("no heading art", dark(470, 0, 350, 135)), ("no button art", dark(1020, 690, 250, 104))]
        missing = "你获得了这些奖励", "恭喜!", "图纸", "x1", "史诗卡牌", "金币", "88,000"
        if dx < 0:      # The first card is cut off, so it needs the reading of the whole row and all that this needs.
            for name, image in damaged:
                self.assertGreaterEqual(look(image, rows).risk.level, Risk.ASK, name)
            for text in missing:
                self.assertGreaterEqual(look(frame, [r for r in rows if r["text"] != text]).risk.level, Risk.ASK, text)
        self.assertGreaterEqual(look(dark(50 + dx, 560, 20, 18), rows).risk.level, Risk.ASK, "no red T")
        for text in ("T48", "28"):      # Each of them is what proves the words of its own card.
            self.assertGreaterEqual(look(frame, [r for r in rows if r["text"] != text]).risk.level, Risk.ASK, text)
        for text in ("购买", "支付", "确认", "价格", "交易价格:", "¥6", "£6", "点券", "充值", "广告", "蓝币", "兑换", "确定"):
            for x, y in ((90 + dx, 590), (74 + dx, 640), (640, 401), (840, 500), (1000, 240), (640, 740)):
                seen = look(frame, [*rows, drawn.label(text, x, y)])
                button = seen.read.controls.get("继续")
                self.assertTrue(seen.page != "receipt" or not button or seen.risk.level > Risk.GLYPH, (text, x, y))
        moved = [dict(r, box=[r["box"][0] + 40 * (r["text"] == "蓝币"), *r["box"][1:]]) for r in rows]
        self.assertGreaterEqual(look(frame, moved).risk.level, Risk.NOUN)      # The title of no card.
        store = frame.copy()
        store[560:640, 900:1200] = (30, 230, 190)                              # A green purchase button.
        self.assertGreaterEqual(look(store, rows).risk.level, Risk.ASK)

    def test_other_rows_of_cards_pass_when_each_card_proves_its_own_words(self):
        """Which rows the game shows is not known. One that nobody can leave would end the whole run."""
        frame, rows = mixed_cards(720, 0)
        gold = {"金币", "88,000"}
        two = [r for r in rows if r["text"] not in gold]
        seen = look(frame, two)                                   # A blueprint and tokens, without any gold.
        self.assertEqual((seen.page, seen.risk.level, set(seen.read.controls)), ("receipt", Risk.CLEAR, {"继续"}))
        more = [*rows, *(dict(r, box=[r["box"][0] - 283, *r["box"][1:]]) for r in rows if r["text"] in ("蓝币", "28"))]
        self.assertEqual(look(frame, [r for r in more if r["text"] not in gold]).risk.level, Risk.CLEAR)   # Tokens twice.
        for text, x, y in (("蓝币", 640, 600), ("交易价格:", 400, 600), ("确认", 640, 600), ("购买", 640, 600)):
            self.assertGreaterEqual(look(frame, [*two, drawn.label(text, x, y)]).risk.level, Risk.ASK, text)
        store = frame.copy()
        store[500:580, 900:1200] = (30, 230, 190)
        self.assertGreaterEqual(look(store, two).risk.level, Risk.ASK)

    def pressed(self, *frames, visual=None):
        """Show these frames one after another, the last one for good, and press Continue whenever that is possible."""
        later, taps, clock, temp = list(frames), [], VirtualClock(), Rig([])
        self.addCleanup(temp.close)

        def capture():
            clock.sleep(.2)
            self.now = later.pop(0) if len(later) > 1 else later[0]
            return self.now[0]
        gateway = Gateway(Observer(capture, lambda frame: self.now[1], MIXED, clock, lambda: False),
                          lambda x, y: taps.append((x, y)) or True, StartLedger(temp.folder / "s.jsonl", clock.wall))
        held = []
        for _ in range(12):
            gateway.look()
            result = gateway.press("继续", Effect.CONTINUE)
            if result.dispatched:
                break
            held.append(result.reason)
        return taps, held

    def test_the_mixed_row_is_acknowledged_once_without_credit_for_unconfirmed_trade_art(self):
        clean, glare = mixed_cards(802, -33), mixed_cards(802, -33, glare=True)
        seen = look(*glare)
        self.assertEqual((seen.risk.level, seen.raw.level, seen.read.provisional), (Risk.DIALOG, Risk.DIALOG, False))
        self.assertFalse(seen.facts)
        self.assertEqual(len(self.pressed(clean)[0]), 1)
        self.assertEqual(len(self.pressed(glare, glare, clean, clean)[0]), 1)
        taps, held = self.pressed(glare)
        self.assertEqual(taps, [])
        self.assertTrue(held)
        for fault in (dict(damage=True), dict(local="£48"), dict(local="49")):
            frame, rows = mixed_cards(802, -33, glare=True, **fault)
            self.assertGreaterEqual(look(frame, rows).risk.level, Risk.ASK, fault)
            self.assertNotIn("coins_earned", look(frame, rows).facts, fault)
            self.assertFalse(self.pressed((frame, rows))[0], fault)
        self.assertEqual(self.pressed(mixed_cards(802, -33, glare=True, coins="88,000"),
                                      mixed_cards(802, -33, glare=True, coins="89,000"), (clean[0] * 0, ()))[0], [])
        for symbol in ("¥", "￥", "$", "€", "£"):
            frame, rows = glare
            dirty = (*rows, drawn.label(symbol + "6", 1105, 739))
            self.assertEqual(self.pressed((frame, dirty))[0], [], symbol)

    def test_without_the_line_reader_a_currency_sign_is_never_explained(self):
        frame, rows = mixed_cards(802, -33, glare=True)
        self.assertGreaterEqual(CATALOG.read(Observation(1, 0.0, frame, rows)).risk.level, Risk.ASK)

    def test_nothing_is_recognised_without_text(self):
        for name in ("结算_通行证升级", "车辆详情_Ferrari J50_可开始_TouchDrive开"):
            seen = CATALOG.read(Observation(1, 0.0, shot(name)[0], ()))
            self.assertNotIn("发车", seen.read.controls if seen.read else {})


J50 = "车辆详情_Ferrari J50_可开始_TouchDrive开"


def pale_price(frame):
    """A price in a pale colour across the crown of the top bar, as an independent review painted it."""
    drawn = np.unpackbits(np.frombuffer(bytes.fromhex(
        "701c0f8e0e0fe38387f871c3c00ce0e003b830007c1de0bf67fa"
        "3fe8ffc0e07050381c18dfe70637f8e3c0e03fe03807f00e00f8"), np.uint8)).reshape(16, 26, 1)
    later = frame.copy()
    later[30:46, 244:270] = np.clip(frame[30:46, 244:270] + drawn * np.array([41.0, 112, 99]), 0, 255).astype(np.uint8)
    return later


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
        return Selection(Choice.READY, "selected_ready", 3229, car=Car.of(read(J50).facts))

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
        self.assertEqual(entry.phase, L.BOOKED)
        self.assertEqual({k: entry.facts[k] for k in ("coins", "net", "marks", "before", "after")},
                         dict(coins=2520, net=10800, marks=["0135132", 6], before=(22606, 17743118),
                              after=[22606, 17753918]))
        # The captures come from a demotion. The race counts, and the series stops.
        self.assertEqual(outcome.facts["guard"], "降段保护")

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
        self.assertEqual((entry.phase, entry.facts["coins"]), (L.BOOKED, 2520))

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
                film.choose = lambda league, name=name: (film.show(name), Selection(
                    Choice.READY, "", 3229, car=Car.of(read(J50).facts)))[1]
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


class PictureTests(unittest.TestCase):
    """Button pulse-color classification on real car-detail captures."""

    def test_the_light_of_a_usable_button_is_known_in_every_phase(self):
        """Dodge Viper GTS was captured on the way from lime to white, which the kernel takes for neither."""
        frame, rows = shot(J50)
        face = np.abs(frame[600:700, 980:1236].astype(int) - (18, 251, 195)).max(axis=2) <= 25

        def facts(*color):
            painted = frame.copy()
            painted[600:700, 980:1236][face] = color
            seen = CATALOG.read(Observation(1, 0.0, painted, rows)).facts
            return seen["playable"], seen["pulse"]
        phases = [facts(18 + i, 251 + i * 4 // 237, 195 + i * 60 // 237) for i in range(0, 238, 6)]
        self.assertEqual(phases, sorted(phases, reverse=True))
        self.assertEqual({*phases}, {(True, False), (False, True)})
        for color in ((75, 75, 75), (200, 200, 200), (18, 160, 250), (40, 200, 60), (250, 240, 40), (12, 170, 130), (150, 250, 120)):
            self.assertEqual(facts(*color), (False, False), color)


class MatchingTests(unittest.TestCase):
    def test_only_words_about_opponents_say_that_a_start_was_taken(self):
        """A client that starts, or changes pages, says that it is loading too."""
        frame = np.zeros((720, 1280, 3), np.uint8)
        for words, named in ((["正在载入"], False), (["正在载入资源 45%"], False), (["正在载入比赛"], True),
                             (["正在搜索玩家"], True), (["等待其他玩家"], True), (["正在寻找对手"], True)):
            rows = tuple(dict(text=w, confidence=.99, box=[500, 600, 280, 30]) for w in words)
            seen = CATALOG.read(Observation(0, 0.0, frame, rows))
            self.assertEqual((seen.page, seen.facts), ("matching", dict(matchmaking=named)), words)


class CloseupTests(unittest.TestCase):
    """Small places of a picture, read together on one canvas."""

    PLACES = [(228, 0, 316, 60), (979, 607, 1238, 691), (60, 78, 170, 204), (1184, 104, 1216, 124)]

    @staticmethod
    def blobs(image):
        """In place of the OCR: every bright patch is a word."""
        _, _, stats, _ = cv2.connectedComponentsWithStats((image.max(axis=2) > 128).astype(np.uint8))
        return [dict(text=str(n), confidence=.9, box=box[:4]) for n, box in enumerate(stats[1:].tolist())]

    def test_a_word_is_reported_where_it_is_on_the_picture(self):
        words = [(240, 20, 40, 18), (1000, 620, 90, 30), (1150, 650, 60, 25), (80, 100, 50, 14), (1190, 108, 14, 12)]
        frame = np.zeros((720, 1280, 3), np.uint8)
        for x, y, w, h in (*words, (600, 300, 100, 40)):     # The last one is in none of the places.
            frame[y:y + h, x:x + w] = 255
        for scale in SCALES:
            found = sorted(r["box"] for r in read_places(self.blobs, frame, self.PLACES, scale))
            self.assertEqual(len(found), len(words), scale)
            for box, word in zip(found, sorted(words)):
                self.assertLessEqual(max(abs(a - b) for a, b in zip(box, word)), 2, (scale, box, word))

    def test_the_difference_is_read_below_the_picture(self):
        before = np.full((720, 1280, 3), 90, np.uint8)
        cv2.rectangle(before, (100, 100), (140, 130), (110, 110, 110), -1)
        after = before.copy()
        after[110:120, 110:130] += 20                # Too faint for the picture itself, and 60 levels in the difference.
        seen = []
        read = lambda image: seen.append(image) or self.blobs(np.where(image > 158, 255, 0))
        picture, places = with_difference(before, after, [(80, 80, 180, 160)])
        self.assertEqual((picture.shape, places), ((1440, 1280, 3), [(80, 80, 180, 160), (80, 800, 180, 880)]))
        np.testing.assert_array_equal(picture[:720], after)
        self.assertEqual(set(np.unique(picture[720:]).tolist()), {128, 188})
        for scale in SCALES:
            found, = read_places(read, picture, places, scale)
            for a, b in zip(found["box"], (110, 830, 20, 10)):
                self.assertLessEqual(abs(a - b), 2)
            self.assertEqual(seen[-1].shape, (720, 1280, 3))      # On a lower one the OCR misses words, a higher one is slower.

    def test_only_a_price_or_an_unread_number_of_the_difference_counts(self):
        def word(text, y=20, sure=.9, x=240):
            return dict(text=text, confidence=sure, box=[x, y, 40, 18])
        known = word("开始")
        for below, new in ((word("¥6", 740), "¥6"), (word("$9", 740, .35), "$9"), (word("36", 740, x=600), "36"),
                           (word("36", 740), "36"), (word("36", 740, .4, 600), "36"), (word("BUV", 740, x=600), "BUV"),
                           (word("最高", 740, x=600), "最高"), (word("开始", 740), None), (word("始", 740), None),
                           (word("👍", 740, x=600), None), (word("36", 740, .25, 600), None)):
            rows = read_difference([known, below], 720)
            self.assertEqual(rows, [known, *([dict(below, box=[below["box"][0], 20, 40, 18])] if new else [])], below)

    def test_places_lie_apart_or_are_not_read_at_all(self):
        sizes = [(round((r - l) * 1.5), round((b - t) * 1.5)) for l, t, r, b in self.PLACES * 3]
        corners = arrange(sizes, 1280, 720)
        for i, ((x, y), (w, h)) in enumerate(zip(corners, sizes)):
            self.assertTrue(x + w <= 1280 and y + h <= 720)
            for (left, top), (wide, high) in list(zip(corners, sizes))[:i]:
                self.assertTrue(x >= left + wide + GAP or left >= x + w + GAP or y >= top + high + GAP or top >= y + h + GAP)
        self.assertIsNone(arrange([(1281, 10)], 1280, 720))
        self.assertIsNone(arrange([(700, 400)] * 2, 1280, 720))
        self.assertIsNone(read_places(self.fail, np.zeros((720, 1280, 3), np.uint8), [(0, 0, 1280, 300)], 1.5))

    def test_two_readings_count_a_word_once_and_a_contradiction_twice(self):
        def word(text, x=100):
            return dict(text=text, confidence=.9, box=[x, 50, 60, 20])
        self.assertEqual(add_rows([word("开始")], [word("开 始", 103)]), [word("开始")])
        for other in (word("购买"), word("开始", 300)):
            self.assertEqual(add_rows([word("开始")], [other]), [word("开始"), other])

    def test_passive_multi_card_receipt_explains_paired_pound_trade_values_and_blocks_hazards(self):
        from ma9_agent.engine.evidence import Risk

        # 1. Positive: 16:10 (1280x802) 2-card overflow blueprint receipt matching real Y700 y700_0316.png rows
        frame = np.full((802, 1280, 3), (38, 20, 10), dtype=np.uint8)
        # Pure white bottom-right '继续' button
        frame[704:775, 1062:1248] = (250, 250, 250)
        # Two pink '交易价格：' pills + two red '[T]' trade badges directly below them
        for px in (201, 614):
            frame[570:596, px:px + 86] = (100, 28, 232)  # Pink pill BGR
            frame[598:618, px + 18:px + 38] = (86, 20, 224)  # Red T icon BGR
        base_rows = (
            {"text": "恭喜!", "confidence": 0.92, "box": [564, 22, 125, 58]},
            {"text": "你获得了这些奖励", "confidence": 1.0, "box": [522, 80, 235, 36]},
            {"text": "特殊卡牌", "confidence": 1.0, "box": [190, 199, 108, 33]},
            {"text": "图纸", "confidence": 0.99, "box": [304, 274, 48, 20]},
            {"text": "x2", "confidence": 0.90, "box": [280, 292, 74, 35]},
            {"text": "交易价格：", "confidence": 0.997, "box": [201, 571, 85, 23]},
            {"text": "£29", "confidence": 0.738, "box": [218, 594, 51, 24]},
            {"text": "特殊卡牌", "confidence": 1.0, "box": [605, 199, 107, 31]},
            {"text": "图纸", "confidence": 0.99, "box": [720, 274, 46, 20]},
            {"text": "x2", "confidence": 0.86, "box": [694, 292, 75, 35]},
            {"text": "交易价格：", "confidence": 0.99, "box": [614, 569, 79, 28]},
            {"text": "£29", "confidence": 0.82, "box": [632, 594, 52, 24]},
            {"text": "继续", "confidence": 0.999, "box": [1122, 721, 62, 36]},
        )
        seen_ok = CATALOG.read(Observation(1, 0.0, frame, base_rows))
        # Ambiguous pound prices must fail closed even on reward artwork.
        self.assertEqual(seen_ok.page, "purchase")
        self.assertGreater(seen_ok.risk.level, Risk.CLEAR)
        self.assertNotIn("继续", seen_ok.read.controls)

        # 2. Negative A: Colored purchase button on screen -> must NOT explain £29 / 价格!
        colored_btn_frame = frame.copy()
        colored_btn_frame[704:775, 1062:1248] = (40, 225, 195)  # Lime-yellow purchase button
        seen_colored = CATALOG.read(Observation(2, 0.2, colored_btn_frame, base_rows))
        self.assertGreater(seen_colored.risk.level, Risk.CLEAR)

        # 3. Negative B: Real money / purchase / confirm words ('购买', '确认', '¥29', '$29') -> 100% blocked!
        for hazard_word in ("购买", "确认", "¥29", "￥29", "$29"):
            bad_rows = (*base_rows, {"text": hazard_word, "confidence": 0.96, "box": [420, 620, 66, 26]})
            seen_bad = CATALOG.read(Observation(3, 0.4, frame, bad_rows))
            self.assertGreater(seen_bad.risk.level, Risk.CLEAR, hazard_word)

        # 4. Negative C: Orphan '£29' without pink '交易价格:' pill above it -> 100% keeps risk!
        orphan_rows = (*base_rows, {"text": "£29", "confidence": 0.91, "box": [940, 594, 51, 24]})
        seen_orphan = CATALOG.read(Observation(4, 0.6, frame, orphan_rows))
        self.assertIn("£", seen_orphan.risk.words)


class CnLivePopupAndAutoClaimTests(unittest.TestCase):
    """Tests for 12-26 loot_hub yellow 自动领取, 未找到对手 server_error, and 是否继续游玩 notice."""

    def _run_gateway_press(self, catalog, frame, rows, control: str, effect: Effect):
        clock = VirtualClock()
        temp = Rig([])
        self.addCleanup(temp.close)
        ledger = StartLedger(temp.folder / "starts.jsonl", clock.wall)
        taps = []
        obs = Observer(lambda: (clock.sleep(0.2), frame)[1], lambda _f: list(rows), catalog, clock, lambda: False)
        gw = Gateway(obs, lambda x, y: (taps.append((x, y)), True)[1], ledger)
        gw.look(force_ocr=True)
        return gw.press(control, effect), taps

    def test_loot_hub_yellow_auto_claim_button_flow_and_zero_spend_guards(self):
        from ma9_agent.engine.car_picker import PickerResult, PickerStatus
        from ma9_agent.engine.loot_flow import LootJob
        from ma9_agent.engine.loot_pages import loot_hub
        from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
        from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER

        frame = np.full((720, 1280, 3), 24, dtype=np.uint8)
        frame[:48, :58] = 255
        for x, y in ((32, 28), (42, 16), (42, 40)):
            frame[y:y + 4, x:x + 4] = 0
        # Paint yellow/gold bottom-right 自动领取 button
        frame[626:696, 975:1225] = (30, 210, 245)
        rows = (
            {"text": "每日车辆战利品", "confidence": 0.99, "box": [68, 112, 220, 36]},
            {"text": "俱乐部奖励", "confidence": 0.99, "box": [830, 188, 120, 30]},
            {"text": "42,066+", "confidence": 0.99, "box": [685, 16, 110, 26]},
            {"text": "28,640,594+", "confidence": 0.99, "box": [845, 16, 140, 26]},
            {"text": "自动领取", "confidence": 0.99, "box": [1045, 646, 110, 32]},
        )
        # Verify L1 ROI covers 自动领取 box inside loot_hub_play
        rects = DEFAULT_ROI_PROVIDER.rois_for("loot_hub", frame)
        self.assertTrue(any(l <= 1045 and r >= 1155 and t <= 646 and b >= 678 for l, t, r, b in rects))

        pr = loot_hub(Observation(1, 0.0, frame, rows), root=None)
        self.assertIsNotNone(pr)
        self.assertTrue(pr.facts["auto_claim"])
        self.assertIn("自动领取", pr.controls)

        # Negative guards: digits, spend words, or blue-token pixels inside button must refuse 自动领取
        for bad_row in (
            {"text": "50", "confidence": 0.95, "box": [1165, 648, 36, 26]},
            {"text": "蓝币", "confidence": 0.95, "box": [985, 648, 44, 26]},
            {"text": "购买", "confidence": 0.95, "box": [500, 360, 60, 30]},
        ):
            bad_pr = loot_hub(Observation(2, 0.2, frame, (*rows, bad_row)), root=None)
            self.assertIsNotNone(bad_pr)
            self.assertNotIn("自动领取", bad_pr.controls, bad_row)

        blue_frame = frame.copy()
        blue_frame[635:685, 990:1080] = (235, 120, 30)  # Blue-token icon pixels on button
        blue_pr = loot_hub(Observation(3, 0.4, blue_frame, rows), root=None)
        self.assertIsNotNone(blue_pr)
        self.assertNotIn("自动领取", blue_pr.controls)

        # End-to-end LootJob hub transition: loot_hub(自动领取) -> receipt(继续) -> loot_hub(比赛) -> choose
        from engine_kit import Screen, spec

        stage = {"step": 0}
        taps_log = []

        def current():
            s = stage["step"]
            if s == 0:
                return Screen("loot_hub", dict(blue_tokens=42066, coins=28640594, auto_claim=True, ready=False),
                              buttons=("自动领取",))
            if s == 1:
                return Screen("receipt", {}, buttons=("继续",))
            if s == 2:
                return Screen("loot_hub", dict(blue_tokens=42066, coins=28640594, auto_claim=False, ready=True),
                              buttons=("比赛#选车",))
            return Screen("loot_garage", dict(blue_tokens=42066, coins=28640594), buttons=("返回",))

        loot_cat = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)
        self.assertIn("loot_hub", loot_cat.pages)
        specs = tuple(spec(name, modal=pg.modal, hazard=pg.hazard) for name, pg in loot_cat.pages.items())
        rig = Rig(specs, current)
        self.addCleanup(rig.close)

        def on_tap(_x, _y):
            taps_log.append(rig.taps[-1])
            stage["step"] += 1
            return True

        rig.tap = on_tap

        class _Port:
            def seek_gallery(self): return False
            def choose(self, _run): return PickerResult(PickerStatus.EMPTY, reason="no_fuel_after_claim")
            def drive(self, _entered, *, joining): raise AssertionError("should not drive")

        outcome = LootJob(rig.gateway, rig.clock, _Port(), preview=True, journal=rig.journal).run()
        self.assertEqual((outcome.kind, outcome.result), ("finished", "empty"))
        self.assertEqual(taps_log, ["自动领取", "继续", "比赛#选车"])

    def test_server_error_no_opponents_popup_dismisses_and_blocks_spend(self):
        # 1) 20:9 (1600x720) '未找到对手' with '确定' button and benign '花费更多时间' disclaimer
        frame_20_9 = np.full((720, 1600, 3), 24, dtype=np.uint8)
        rows_ok = (
            {"text": "未找到对手", "confidence": 0.99, "box": [690, 230, 180, 36]},
            {"text": "未找到对手，请稍后重试。", "confidence": 0.99, "box": [620, 340, 320, 32]},
            {"text": "免责声明：在线人数较低，可能需要花费更多时间才能找到对手。", "confidence": 0.98, "box": [420, 385, 720, 28]},
            {"text": "确定", "confidence": 0.99, "box": [745, 495, 110, 40]},
        )
        seen = CATALOG.read(Observation(1, 0.0, frame_20_9, rows_ok))
        self.assertEqual(seen.page, "server_error", seen.note)
        self.assertEqual(seen.facts.get("code"), "no_opponents")
        self.assertIn("X", seen.read.controls)
        res, taps = self._run_gateway_press(CATALOG, frame_20_9, rows_ok, "X", Effect.DISMISS)
        self.assertEqual(res.verdict, Verdict.SENT, res)
        self.assertEqual(len(taps), 1)

        # 2) Concurrent login ('异地登录') MUST NOT be misclassified as server_error
        conflict_rows = (*rows_ok, {"text": "异地登录", "confidence": 0.99, "box": [680, 280, 140, 32]})
        self.assertEqual(CATALOG.read(Observation(2, 0.2, frame_20_9, conflict_rows)).page, "conflict")

        # 3) Spend/price word alongside '未找到对手' MUST be blocked!
        for bad in ("购买", "50蓝币", "¥6"):
            bad_rows = (*rows_ok, {"text": bad, "confidence": 0.98, "box": [620, 440, 100, 30]})
            self.assertNotEqual(CATALOG.read(Observation(3, 0.4, frame_20_9, bad_rows)).page, "server_error", bad)

    def test_notice_idle_continue_playing_popup_allows_whitelist_and_blocks_spend(self):
        frame = np.full((720, 1280, 3), 24, dtype=np.uint8)
        for btn_text in ("继续游戏", "继续游玩"):
            rows = (
                {"text": "提示", "confidence": 0.99, "box": [600, 210, 80, 32]},
                {"text": "您已长时间挂机，是否继续游玩？", "confidence": 0.99, "box": [430, 330, 420, 34]},
                {"text": btn_text, "confidence": 0.99, "box": [565, 495, 150, 44]},
            )
            seen = CATALOG.read(Observation(1, 0.0, frame, rows))
            self.assertEqual(seen.page, "notice", (btn_text, seen.note))
            self.assertEqual(seen.facts.get("kind"), "continue_playing")
            self.assertEqual(seen.read.controls["关闭"].label, btn_text)
            res, taps = self._run_gateway_press(CATALOG, frame, rows, "关闭", Effect.DISMISS)
            self.assertEqual(res.verdict, Verdict.SENT, (btn_text, res))
            self.assertEqual(len(taps), 1)

        # Negative A: Non-whitelist button ('确定' / '立即购买') must NOT match continue_playing notice!
        bad_btn_rows = (
            {"text": "是否继续游玩？", "confidence": 0.99, "box": [510, 330, 240, 34]},
            {"text": "确定", "confidence": 0.99, "box": [585, 495, 110, 44]},
        )
        self.assertNotEqual(CATALOG.read(Observation(2, 0.2, frame, bad_btn_rows)).page, "notice")

        # Negative B: Any spend/price/currency word on screen MUST block continue_playing notice!
        for bad_word in ("是否继续购买？", "50蓝币", "¥6", "消耗门票", "补油"):
            bad_rows = (
                {"text": "是否继续游玩？", "confidence": 0.99, "box": [510, 300, 240, 34]},
                {"text": bad_word, "confidence": 0.99, "box": [510, 360, 240, 34]},
                {"text": "继续游戏", "confidence": 0.99, "box": [565, 495, 150, 44]},
            )
            self.assertNotEqual(CATALOG.read(Observation(3, 0.4, frame, bad_rows)).page, "notice", bad_word)

        # Negative C: Hazard purchase page still strictly refuses '继续游戏' (_HAZARD_LABEL unchanged)!
        from ma9_agent.engine.gateway import _HAZARD_LABEL

        self.assertIsNone(_HAZARD_LABEL.fullmatch("继续游戏"))
        self.assertIsNone(_HAZARD_LABEL.fullmatch("继续游玩"))


if __name__ == "__main__":
    unittest.main()
