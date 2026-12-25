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
from ma9_agent.engine.gateway import (PULSE, Effect, Gateway, Observer, Verdict, changed_cells, lively_cells, new_strokes,
                                      unexplained)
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

    def test_the_mixed_row_is_acknowledged_once_and_never_on_a_disproved_currency_sign(self):
        clean, glare = mixed_cards(802, -33), mixed_cards(802, -33, glare=True)
        seen = look(*glare)
        self.assertEqual((seen.risk.level, seen.raw.level, seen.read.provisional), (Risk.CLEAR, Risk.DIALOG, True))
        self.assertEqual(len(self.pressed(clean)[0]), 1)
        self.assertEqual(len(self.pressed(glare, glare, clean, clean)[0]), 1)   # They confirm it, a clean one decides.
        taps, held = self.pressed(glare)
        self.assertEqual((taps, set(held)), ([], {"unstable", "provisional"}))
        for fault in (dict(damage=True), dict(local="£48"), dict(local="49")):
            frame, rows = mixed_cards(802, -33, glare=True, **fault)
            self.assertGreaterEqual(look(frame, rows).risk.level, Risk.ASK, fault)
            self.assertEqual(self.pressed((frame, rows))[0], [], fault)
        self.assertEqual(self.pressed(mixed_cards(802, -33, coins="88,000"), mixed_cards(802, -33, coins="89,000"),
                                      mixed_cards(802, -33, coins="88,000"), (clean[0] * 0, ()))[0], [])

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
    """The comparison of whole pictures on a real car page. Two captures of it at rest differ in badges at most."""

    def test_nothing_that_could_be_a_dialog_is_too_small_or_too_faint(self):
        frame = shot(J50)[0]
        self.assertEqual(changed_cells(frame, frame.copy()), frozenset())
        noise = np.random.default_rng(1).integers(-6, 7, frame.shape)
        self.assertEqual(changed_cells(frame, np.clip(frame.astype(int) + noise, 0, 255).astype(np.uint8)), frozenset())
        for x in range(60, 1200, 190):
            for y in range(120, 700, 95):
                later = frame.copy()
                cv2.putText(later, "BUY", (x, y), cv2.FONT_HERSHEY_SIMPLEX, .8, (255, 255, 255) if frame[y - 8, x].mean() < 128 else (0, 0, 0), 2)
                self.assertTrue(changed_cells(frame, later), (x, y))
        for step in (30, 60, 90):                      # A label that is fading in. The OCR reads all of these.
            for text, x, y in (("BUY", 520, 590), ("OK", 200, 540), ("$1", 800, 130)):
                faint, mask = frame.astype(int), np.zeros(frame.shape[:2], np.uint8)
                cv2.putText(mask, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, .45, 1, 1)
                faint[mask > 0] += step
                self.assertTrue(changed_cells(frame, np.clip(faint, 0, 255).astype(np.uint8)), (step, text))
        veil = (frame * .8).astype(np.uint8)           # The page darkens when a dialog opens.
        self.assertGreater(len(changed_cells(frame, veil)), 200)
        self.assertEqual(len(changed_cells(frame, frame[:700])), 64 * 36)

    def test_the_switch_of_touchdrive_is_a_change(self):
        """Everywhere else these two captures, taken at different times, only differ where the page glows by itself."""
        glow = lively_cells(read(J50))
        cells = changed_cells(shot(J50)[0], shot("车辆详情_Ferrari J50_可开始_TouchDrive关")[0])
        switch = {(x, y) for x, y in cells if 41 <= x <= 47 and 32 <= y <= 34}
        self.assertEqual(len(switch), 21)
        self.assertEqual(cells - glow, switch)
        self.assertLessEqual({(12, 2), (13, 2), (14, 2), (10, 8)}, cells)      # The crown and the bar.
        full, part = (capture("TVR Sagaris_可开始_" + name) for name in ("TouchDrive开", "未满油_TouchDrive开"))
        cells = changed_cells(full, part) - glow
        fuel = {(x, y) for x, y in cells if y >= 30}                           # Its number. The line above it counts.
        self.assertEqual({y for x, y in fuel}, {32, 33})
        self.assertLessEqual(len(cells - fuel), 1)                             # An edge of the car, on another visit.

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

    def test_only_the_button_itself_is_printed_where_the_page_glows(self):
        """A change of any other number or control of a car page starts the evidence over."""
        frame, seen = shot(J50)[0], read(J50)
        glow = lively_cells(seen)
        self.assertEqual(len(glow), 312)        # Of 2304: Start, car title/card, fuel clock, store toggle & bouncing [!] badges.
        for what, x, y in (("tokens", 560, 38), ("tokens", 584, 38), ("coins", 866, 38), ("coins", 960, 38),
                           ("score", 1000, 150), ("fuel", 525, 672), ("fuel", 550, 672)):
            other = frame.copy()
            cv2.putText(other, "8", (x, y), cv2.FONT_HERSHEY_SIMPLEX, .7, (0, 0, 255), 2)
            self.assertTrue(changed_cells(frame, other) - glow, what)
        for name, control in seen.read.controls.items():
            x, y, w, h = control.box
            inside = glow & {(i // 20, j // 20) for i in range(x, x + w) for j in range(y, y + h)}
            self.assertEqual(bool(inside), name == "发车")

    def slow_start(self, picture, rows, reading=.31, *, special=(None, ()), glimpse=None, tries=1, back=False,
                   below=()):
        """One start on a device that reads slowly. ``picture(n)`` is what capture number n shows. A host that takes
        ``glimpse`` seconds for a part of a picture reads ``rows`` there, or those of the one ``special`` picture.
        ``back`` presses that button instead. ``below`` is what the difference to an older picture shows."""
        film, count, sent = Film(self, J50), [], []

        def capture():
            film.clock.sleep(.03)
            count.append(1)
            return picture(len(count))

        def part(image, places, scale):
            film.clock.sleep(glimpse)
            known = special[1] if special[0] is not None and np.array_equal(image[:720], special[0]) else rows
            return [r for r in (*known, *(dict(r, box=[r["box"][0], r["box"][1] + 720, *r["box"][2:]]) for r in below))
                    if any(x < r["box"][0] + r["box"][2] and r["box"][0] < right
                           and y < r["box"][1] + r["box"][3] and r["box"][1] < bottom for x, y, right, bottom in places)]
        observer = film.gateway.observer
        observer._capture, observer._parts = capture, part if glimpse else None
        observer._recognize = lambda image: film.clock.sleep(reading) or (special[1] if image is special[0] else rows)
        for _ in range(3):
            film.gateway.look()
        film.gateway._tap = lambda x, y: sent.append((x, y)) or True
        permit = film.ledger.reserve("classic")
        permit.doubt = lambda seen: None if seen.facts.get("playable") else PULSE if seen.facts.get("pulse") else "not_usable"
        for n in range(tries):
            result = film.gateway.press("返回", Effect.BACK) if back else film.gateway.press("发车", Effect.START_RACE, permit)
            if result.dispatched:
                break
            film.gateway.look()
        self.tries = n + 1
        return len(sent), result.reason

    HELD, SENT = (0, "changed_while_reading"), (1, "")

    def test_how_thoroughly_a_changed_place_is_read_depends_on_the_device(self):
        """Completely when that is quick, otherwise in parts, and once more enlarged while the picture is new enough."""
        frame, rows = shot(J50)
        asked, film, seen = [], Film(self, J50), read(J50)
        observer = film.gateway.observer
        for reading, glimpse, fits, full, scales in ((.18, .02, SCALES, 1, ()), (.31, .05, SCALES, 0, SCALES), (.31, .11, SCALES, 0, SCALES[:1]),
                                                     (.31, .02, SCALES[:1], 0, SCALES), (.31, .02, (), 1, SCALES[:1])):
            asked.clear()
            observer._recognize = lambda image: asked.append("all") or rows
            observer._parts = lambda image, places, scale: (film.clock.sleep(glimpse) or asked.append(scale)
                                                            or ([] if scale in fits else None))
            observer.reading, at = reading, film.clock.monotonic()
            again = observer.reread(seen, Observation(9, at, frame), frozenset({(12, 1)}))
            self.assertEqual((asked.count("all"), tuple(a for a in asked if a != "all")), (full, tuple(scales)), (reading, glimpse, fits))
            self.assertEqual((again.page, again.obs.at, again.obs.seq), ("detail", at, 9))

    def test_a_dialog_anywhere_stops_a_slow_start_and_a_page_at_rest_does_not(self):
        frame, rows = shot(J50)
        for place in (None, (40, 100), (900, 40), (560, 330), (60, 620)):
            later = frame.copy()
            if place:
                cv2.rectangle(later, place, (place[0] + 200, place[1] + 60), (40, 18, 100), -1)
            result = self.slow_start(lambda n: later if n == 5 else frame, rows)      # The one after the last reading.
            self.assertEqual(result, self.HELD if place else self.SENT, place)

    def test_a_place_that_blinks_may_only_look_as_it_did_on_a_frame_that_was_read(self):
        """An independent review found it: a price in the last picture was sent, because its place had blinked."""
        frame, rows = shot(J50)
        lit, price = frame.copy(), frame.copy()
        cv2.rectangle(lit, (470, 610), (670, 640), (90, 160, 90), -1)
        cv2.putText(price, "BUY $99", (480, 636), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)
        self.assertLess(len(changed_cells(frame, lit)), 36)
        for last, result in ((frame, self.SENT), (lit, self.SENT), (price, self.HELD)):
            self.assertEqual(self.slow_start(lambda n: last if n == 5 else (frame, lit)[n % 2], rows), result)
        self.assertEqual(self.slow_start(lambda n: lit if n == 5 else frame, rows), self.HELD)     # Never read.

    def test_what_appears_where_the_page_glows_is_read(self):
        """The third review: a price between two words of the top bar, or on the button itself, went out with the tap."""
        frame, rows = shot(J50)
        for x, y in ((236, 34), (1000, 640)):
            shimmer, edge, price, covered = (frame.copy() for _ in range(4))
            shimmer[2:58, 230:314] = cv2.addWeighted(frame[2:58, 230:314], .8, np.full((56, 84, 3), 255, np.uint8), .2, 0)
            cv2.rectangle(edge, (240, 8), (300, 30), (200, 200, 90), -1)
            cv2.putText(price, "BUY $99", (x, y), cv2.FONT_HERSHEY_SIMPLEX, .5, (0, 0, 255), 2)
            cv2.rectangle(covered, (1050, 625), (1180, 675), (20, 20, 20), -1)
            self.assertFalse(changed_cells(frame, price) - lively_cells(read(J50)))
            offer = [*rows, dict(text="BUY $99", confidence=.99, box=[x, y - 14, 70, 18])]
            wordless = [r for r in rows if r["text"] != "开始"]
            for last, words, sent in ((shimmer, rows, 1), (edge, rows, 4), (price, offer, 0), (price, rows, 0), (covered, wordless, 0)):
                for glimpse in (.05, None):
                    result = self.slow_start(lambda n: last if n >= 5 else frame, rows, special=(last, words), glimpse=glimpse)
                    self.assertEqual(result[0], int(sent == 1 and glimpse is not None), (x, y, glimpse, result))
            # What was drawn there, and is no word, has to be proven on whole frames first. An offer never is.
            for last, words, sent in ((edge, rows, 1), (price, offer, 0), (covered, wordless, 0)):
                result = self.slow_start(lambda n: last if n >= 5 else frame, rows, special=(last, words), glimpse=.05, tries=6)
                self.assertEqual((result[0], self.tries > 1), (sent, True), (x, y, result))

    def test_what_a_newer_picture_shows_has_to_be_accounted_for(self):
        """The fourth review: "$99" was read as 399 and as 499, or as nothing, and that cleared the offer."""
        frame, rows = shot(J50)
        clock = dict(text="15分58秒后补充", confidence=.99, box=[473, 608, 130, 20])
        before = CATALOG.read(Observation(1, 0.0, frame, (*rows, clock)))
        offer, glow = frame.copy(), frame.copy()
        cv2.putText(offer, "$99", (237, 43), cv2.FONT_HERSHEY_SIMPLEX, .52, (255, 255, 255), 2)
        glow[2:58, 230:314] = cv2.addWeighted(frame[2:58, 230:314], .8, np.full((56, 84, 3), 255, np.uint8), .2, 0)
        top, line = frozenset((x, y) for x in range(11, 16) for y in range(3)), frozenset((x, 30) for x in range(23, 32))
        word = lambda text, box, sure=.99: dict(text=text, confidence=sure, box=box)
        place = [237, 30, 32, 16]
        for image, words, cells, new in (
                (frame, (), top, None), (glow, (), top, None), (offer, (), top, "strokes"), (offer, (), line, None),
                (offer, (word("$99", place),), top, "words"), (offer, (word("399", place),), top, "words"),
                (offer, (word("×", place, .1),), top, "strokes"), (glow, (word("×", place, .1),), top, None),
                (frame, (word("日", place, .8),), top, "words"), (frame, (word("日", place, .8),), line, None),
                (frame, (word("15分57秒后补充", clock["box"]),), line, None), (frame, (word("1小时02分后补充", clock["box"]),), line, None),
                (frame, (word("15分57秒后购买", clock["box"]),), line, "words"), (frame, (word("$15", clock["box"]),), line, "words"),
                (frame, (word("15分58秒后补充", [700, 608, 130, 20]),), line | {(36, 30)}, "words")):
            after = CATALOG.read(Observation(2, 1.0, image, (*rows, *words)))
            self.assertEqual(unexplained(before, after, cells), new, (words, sorted(cells)[0]))
        self.assertIsNone(unexplained(before, CATALOG.read(Observation(2, 1.0, offer, rows)), top, moving=top))
        self.assertTrue(new_strokes(frame, frame[:700], top))

    def test_pale_print_on_an_icon_is_found_in_the_difference(self):
        """An independent review found it: the reading of the small place was empty, and the lines of the crown hid the rest."""
        frame, rows = shot(J50)
        priced = pale_price(frame)
        cells = changed_cells(frame, priced)
        self.assertFalse(cells - lively_cells(read(J50)))
        self.assertFalse(new_strokes(frame, priced, cells))
        self.assertTrue(new_strokes(frame, priced, cells, faint=True))
        word = lambda text, sure=.9, box=(246, 28, 22, 18): dict(text=text, confidence=sure, box=[*box])
        for below, result in (((word("¥6"),), self.HELD), ((word("$9", .4),), self.HELD), ((word("36"),), self.HELD),
                              ((word("36", .4),), self.HELD), ((word("BUV"),), self.HELD),
                              ((word("👍"),), self.SENT), ((word("0", .25),), self.SENT), ((), self.SENT)):
            self.assertEqual(self.slow_start(lambda n: priced if n >= 5 else frame, rows, glimpse=.05, below=below), result, below)

    def test_sparks_keep_only_a_start_waiting(self):
        """An independent review found it: a few of them at random places, and a result page was never left on a slow device."""
        frame, rows = shot(J50)
        noise = np.random.default_rng(8)

        def sparks(count):
            image = frame.copy()
            for x, y in noise.integers((60, 230), (1200, 560), (count, 2)).tolist():
                cv2.line(image, (x - 5, y), (x + 5, y), (255, 255, 255), 2)
                cv2.line(image, (x, y - 5), (x, y + 5), (255, 255, 255), 2)
            return image
        for count in (1, 4, 8):
            looks = [sparks(count) for _ in range(40)]
            for reading in (.31, 1.0):
                self.assertEqual(self.slow_start(lambda n: looks[n % 40], rows, reading, glimpse=.05, tries=4, back=True), self.SENT)
                self.assertEqual(self.slow_start(lambda n: looks[n % 40], rows, reading, glimpse=.05, tries=4)[0], 0)
            # Something longer is no spark, even if nobody can read it. Nor is the first one of all.
            price = looks[5].copy()
            cv2.putText(price, "BUY $99", (500, 400), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)
            self.assertEqual(self.slow_start(lambda n: looks[n] if n < 5 else price, rows, glimpse=.05, back=True), self.HELD)
            self.assertEqual(self.slow_start(lambda n: frame if n < 5 else looks[n], rows, glimpse=.05, back=True), self.HELD)

    def test_art_that_moves_keeps_only_a_start_waiting(self):
        """It has edges like print. What three complete readings found different every time, and clean, may differ again."""
        frame, rows = shot(J50)
        noise, looks = np.random.default_rng(4), []
        for _ in range(9):
            looks.append(frame.copy())
            for x, y in noise.integers((420, 300), (800, 480), (30, 2)):
                cv2.line(looks[-1], (int(x), int(y)), (int(x) + 25, int(y) + 12), (240, 240, 240), 2)
        price = looks[0].copy()
        cv2.putText(price, "BUY $99", (500, 400), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)
        offer = [*rows, dict(text="BUY $99", confidence=.99, box=[500, 375, 140, 30])]
        moving, resting = lambda n: looks[n % 9], lambda n: looks[0]
        for reading in (.31, 1.0):
            show = lambda before, last=None: lambda n: before(n) if last is None or n < 5 else last
            start = lambda picture, **options: self.slow_start(picture, rows, reading, special=(price, offer), glimpse=.05, **options)
            self.assertEqual(start(show(moving), back=True), self.SENT, reading)
            self.assertEqual(start(show(moving, price), back=True, tries=6)[0], 0)
            self.assertEqual(start(show(resting, looks[1]), back=True), self.HELD)       # Nothing had moved there before.
            self.assertEqual(start(show(lambda n: looks[n == 2], looks[2]), back=True), self.HELD)   # Once is no motion.
            self.assertEqual(start(show(moving), tries=6)[0], 0)
        # Light that moves where a car page glows does not excuse what is printed there, not even if nobody can read it.
        bright = [frame.copy() for _ in range(5)]
        for n, image in enumerate(bright):
            image[2:58, 230:314] = cv2.addWeighted(frame[2:58, 230:314], .95 - .1 * n, np.full((56, 84, 3), 255, np.uint8), .05 + .1 * n, 0)
        priced = bright[4].copy()
        cv2.putText(priced, "$99", (237, 43), cv2.FONT_HERSHEY_SIMPLEX, .6, (0, 0, 160), 2)
        for last, result in ((bright[4], self.SENT), (priced, self.HELD)):
            self.assertEqual(self.slow_start(lambda n: bright[n - 1] if n < 5 else last, rows, glimpse=.05), result)

    def test_the_seconds_until_the_next_fuel_do_not_keep_a_slow_device_from_starting(self):
        """An independent review found it: with a tank that is not full, this line changes every second."""
        frame, rows, digits = shot(J50)[0].copy(), shot(J50)[1], {}
        frame[608:633, 470:712] = capture("TVR Sagaris_可开始_未满油_TouchDrive开")[608:633, 470:712]
        rows = [r for r in rows if not (470 <= r["box"][0] < 712 and 600 < r["box"][1] < 633)]
        offer = [*rows, dict(text="BUY $99", confidence=.99, box=[480, 612, 100, 18])]
        rows.append(dict(text="09分11秒后补充", confidence=.99, box=[480, 612, 126, 18]))
        for name, printed in (("Ferrari J50_无燃油_TouchDrive开", "1558"), ("TVR Sagaris_可开始_未满油_TouchDrive开", "0911"),
                              ("Porsche Panamera Turbo S_无燃油_TouchDrive开", "1624"),
                              ("Mercedes-Benz Mercedes-AMG GT Black Series_可开始_TouchDrive开", "2257")):
            for x, digit in zip((480, 491, 519, 530), printed):
                digits.setdefault(digit, capture(name)[612:630, x:x + 11])

        def second(n):
            """09:12 to 09:02, and again. A three is on none of the captures."""
            image = frame.copy()
            for x, digit in zip((480, 491, 519, 530), f"09{('12', '11', '10', '09', '08', '07', '06', '05', '04', '02')[n % 10]}"):
                image[612:630, x:x + 11] = digits[digit]
            return image
        self.assertLess(len(changed_cells(second(1), frame)), 3)       # Drawn as the game does it, to a pixel.
        looks = [second(n) for n in range(10)]
        clock = lambda n, step: looks[int(n * step) % 10]
        for reading, step in ((.31, .4), (.8, .9), (1.0, 1.1)):
            self.assertEqual(self.slow_start(lambda n: clock(n, step), rows, reading, glimpse=.08, tries=6), self.SENT, reading)
        bought = frame.copy()
        cv2.putText(bought, "BUY $99", (480, 628), cv2.FONT_HERSHEY_SIMPLEX, .6, (255, 255, 255), 2)
        result = self.slow_start(lambda n: bought if n >= 5 else frame, rows, special=(bought, offer), glimpse=.08, tries=3)
        self.assertEqual(result[0], 0)

    def test_the_glow_of_real_car_pages_delays_a_start_and_does_not_prevent_it(self):
        """No two frames look the same. The crown and the light of the button are the same art on every car page, so
        their pixels come from every capture of one that can start. Everything else that glows is that of this car."""
        frame, rows = shot(J50)
        own = [frame] + [capture("车辆详情_Ferrari J50_" + name) for name in ("可开始_TouchDrive关", "无燃油_TouchDrive开")]
        looks = []
        for path in sorted((ROOT / "captures").glob("*车辆详情*可开始*TouchDrive开.png")):
            other = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
            if other.shape == frame.shape:
                looks.append(frame.copy())
                for x, y in lively_cells(read(J50)):
                    shared = y < 3 and 11 <= x < 16 or y >= 30 and x >= 48
                    area = slice(y * 20, y * 20 + 20), slice(x * 20, x * 20 + 20)
                    looks[-1][area] = (other if shared else own[len(looks) % 3])[area]
        self.assertGreater(len(looks), 25)
        self.assertGreater(np.mean([len(changed_cells(a, b)) > 12 for a, b in zip(looks, looks[7:])]), .2)
        for reading, glimpse in ((.31, .06), (.31, .1), (1.0, .06)):
            needed = []
            for start in range(0, len(looks), 3):
                shows = lambda n: looks[(start + n * 3) % len(looks)]
                self.assertEqual(self.slow_start(shows, rows, reading, glimpse=glimpse, tries=12), self.SENT)
                needed.append(self.tries)
            self.assertLessEqual(max(needed), 6)          # Of the twelve that a start may take.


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
        self.assertEqual(seen_ok.page, "receipt")
        self.assertEqual(seen_ok.risk.level, Risk.CLEAR, seen_ok.risk.words)
        self.assertIn("继续", seen_ok.read.controls)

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


if __name__ == "__main__":
    unittest.main()
