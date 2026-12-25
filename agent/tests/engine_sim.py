"""A small model of the game with faults, for running whole weeks in virtual time.

It knows what the server knows: whether a race exists, what it paid and which
taps really arrived. The engine sees only screens. Every line of the ledger is
checked against that while it is written, and both sides are compared once more
at the end, so a mistake cannot hide behind the engine's own records.

The process can die at any frame, around every tap, before, during and after
every single write to the ledger, and before and after every one to the account
record or the board. It has no faults of the storage and no jumps of the clock.
Those are tested one by one, in ``test_engine_chart`` and ``test_engine_host``.

A halt is the end of a run, unless a ``person`` is simulated. That one comes by
hours later, restarts the client and releases an open start. Results with and
without a person say different things, so they are always reported apart.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
import os
import random
import time
from unittest import mock

from engine_kit import EPOCH, GLOWS, Rig, Screen, rows, spec
from ma9_agent.engine import ledger as L
from ma9_agent.engine.campaign import REFRESH, Campaign, Plan, day_start, game_day, next_game_day
from ma9_agent.engine.daily_flow import DailyJob, Played
from ma9_agent.engine.evidence import Car, Risk, assess_risk
from ma9_agent.engine.mp_flow import Choice, MultiplayerJob, Drive, Goal, Selection
from ma9_agent.engine.mp_pages import CLASSIC, multiplayer_pages
from ma9_agent.engine.recovery import Fault, ladders
from ma9_agent.mp_stats import atomic_json


class Crash(BaseException):
    """The agent process dies. Nothing after this line runs."""


# Same names, layers and explanations as the real catalogue, read from scripted screens.
EXPLAINS = dict(receipt=dict(explains=("蓝币",)), promotion=dict(explains=("蓝币",)),
                menu=dict(explains=("购买", "充值"), unless=("确定",)))
SPECS = [spec(p.name, modal=p.modal, hazard=p.hazard, lively=GLOWS if p.lively else (), **EXPLAINS.get(p.name, {}))
         for p in multiplayer_pages()]

BUTTONS = dict(home=("多人",), hub=("经典系列赛",), lobby=("开始#选车", "返回"), series=("返回",), garage=("返回",), detail=("开始#发车", "返回"),
               menu=("返回",), standings=("继续",), rewards=("继续",), offer=("错失机会",), receipt=("继续",), promotion=("领取",),
               solo_result=("继续",), league_change=("确定",), notice=("X#关闭",), purchase=("X", "确定"),
               connection_error=("重试",), server_error=("X",), pause=("继续比赛",))
WORDS_ON = dict(purchase=("购买", "确定", "¥30"), offer=("观看广告",), receipt=("蓝币",), menu=("购买", "充值"),
                promotion=("蓝币",), league_change=("确定",))
START_WORD, START_POINT = ("开始",), (640, 312)   # The Start button of a daily event and where it is printed.
TRIAL, WEEKEND = "试驾挑战", "周末对决"
LIMITS = {TRIAL: 6000, WEEKEND: 3000}


@dataclass
class Rates:
    """Probabilities per event. All zero is a perfect device."""

    lost_tap: float = .02
    slow: float = .05
    popup: float = .04
    refused: float = .04
    lost_start: float = .002
    no_result: float = .02
    client_crash: float = .0003
    freeze: float = .0002
    conflict: float = .0002
    blank: float = .01
    misread: float = .006
    glyph: float = .02
    scare: float = .003
    process_crash: float = .00004
    tap_error: float = .002
    unsure: float = .03
    dim: float = .05
    late_pay: float = .04
    missing: float = .15
    write_crash: float = .0006
    gives_up: float = .0005      # Of a daily session, per frame of a race.
    pale: float = .12            # The Start button in the other phase of its pulse, per frame.
    glow: float = .5             # The top bar shimmers.
    swapped: float = .002        # Another car with the same score and tank, per frame of a car page.
    leftover: float = .05        # The result pages of some older race are still open at the menu.
    digit: float = .01           # A balance of which one digit is misread, per frame.
    drain: float = .0001         # The account loses coins while the engine is signed in, per page between races.
    stall: float = .0004         # A picture arrives seven seconds after it was taken, per frame.
    unread: float = .01          # The figures of a car are not read, per frame of its page.
    late: float = .3             # A daily session of the last ten minutes of a day reaches its car just before midnight.

    @classmethod
    def none(cls):
        return cls(**{k: 0.0 for k in cls.__dataclass_fields__})


@dataclass
class Race:
    entry: int | None
    kind: str
    coins: int
    entered: bool = False
    over: bool = False      # It has a result. Only its pages are left.


class Game:
    def __init__(self, clock, seed=0, rates=None, cars=14):
        self.clock, self.rng, self.rates = clock, random.Random(seed), rates or Rates()
        self.page, self.pending, self.overlays = "home", [], []
        self.stuck = False
        self.race: Race | None = None
        self.fuel = {CLASSIC: [[4, 0.0] for _ in range(cars)], **{s: [[4, 0.0] for _ in range(3)] for s in LIMITS}}
        self.loot_fuel = [6, 0.0]
        self.cups, self.event = 5, None                # Tickets, and the daily event whose car page is open.
        self.day = game_day(clock.wall() - REFRESH)
        self.coins, self.blue, self.earned, self.elsewhere = 10 ** 6, 22606, 0, 0
        self.late: list[tuple[float, int]] = []        # Income the top bar does not show yet.
        self.paid: dict[int | None, int] = {}          # What each race really brought.
        self.result = self.stamp = 0                   # Coins and time on the open result pages.
        self.absent: str | None = None                 # What brings a missing event back.
        self.fallen: dict[str, float] = {}             # Until when a series whose rating fell must rest.
        self.protect = False
        self.series = CLASSIC  # Whose introduction, cars or race are open.
        self.car = self.chosen = 0                     # On the open car page, and the one that was picked.
        self.shown = Screen(None)                      # The latest picture anybody took.
        self.taken, self.fresh = 0.0, 0                # When, and how many there were since nobody looked for a while.
        self.rating = {CLASSIC: 1175, **{s: 1000 for s in LIMITS}}
        self.milestone = {s: 0 for s in self.rating}
        self.violations: list[str] = []
        self.accepted: list[int | None] = []
        self.start_taps = self.rounds = 0
        self.conflict_seen: float | None = None        # When the engine first saw that somebody else is playing.
        self.entry_of = lambda: None
        self.known = lambda: None                      # The baseline of the engine.
        self.drains = 0
        self.drained = False                           # Below it since this sign-in, so no race may start any more.

    def hit(self, rate):
        return rate > 0 and self.rng.random() < rate

    # ---- Time. -------------------------------------------------------------------------------

    def advance(self):
        now = self.clock.monotonic()
        for tank in (*(t for pool in self.fuel.values() for t in pool), self.loot_fuel):
            while tank[0] < 6 and now - tank[1] >= 2400:
                tank[0], tank[1] = tank[0] + 1, tank[1] + 2400
            if tank[0] >= 6:
                tank[1] = now
        today = game_day(self.clock.wall() - REFRESH)
        if today != self.day:
            self.day, self.cups = today, 5
            self.absent = self.rng.choice(("another look", "a restart")) if self.hit(self.rates.missing) else None
            self.overlays.append("notice")
            for name in LIMITS:
                if date.fromisoformat(today).weekday() == {TRIAL: 0, WEEKEND: 5}[name]:
                    self.milestone[name] = 0  # A new cycle.
            if not self.open(self.series) and self.page in ("series", "cars", "detail") and not self.race:
                self.page, self.pending = "hub", []  # The series ended while its pages were open.
        while self.pending and self.pending[0][0] <= now and not self.stuck:
            self._arrive(self.pending.pop(0)[1])

    def open(self, name):
        return name != WEEKEND or date.fromisoformat(self.day).weekday() >= 5

    @property
    def lead(self):
        """The page every way back from a race of this series ends on."""
        return "lobby" if self.series == CLASSIC else "series"

    def _arrive(self, page):
        self.page = page
        if page == "race":
            self.race.entered = True
        if self.race and page in ("standings", "solo_result", "lobby", "series", "home", "menu"):
            self._pay()
            if page not in ("standings", "solo_result"):
                self.race = None
                self.rounds += 1
        if page == "home" and self.entry_of() is None and self.hit(self.rates.leftover):
            self.result, self.stamp = self.rng.randrange(1500, 3000), self.stamp + 1
            self.overlays.append("rewards")
        if page in ("hub", "lobby", "series") and self.entry_of() is None and self.hit(self.rates.drain):
            self.coins, self.drains = self.coins - 40_000, self.drains + 1
            self.drained = self.known() is not None
        if self.hit(self.rates.client_crash):
            self._kill()
        elif self.hit(self.rates.freeze):
            self.stuck = True
        elif self.hit(self.rates.conflict):
            self.overlays, self.pending, self.race = ["conflict"], [], None
            self.blue, self.elsewhere = self.blue - 10, self.elsewhere + 10   # Whoever took it over also spends.
            self.coins -= 4000
        elif self.hit(self.rates.popup):
            if page in ("race",):
                self.overlays.append(self.rng.choice(("pause", "connection_error")))
            elif page not in ("matching", "loading"):
                self.overlays.append(self.rng.choice(("notice", "purchase", "connection_error")))

    def _pay(self):
        """The server credits a race when it ends, whether or not anybody sees the result."""
        race = self.race
        if race.over:
            return
        race.over, self.result, self.paid[race.entry] = True, race.coins, race.coins
        self.stamp += 1
        self.coins += race.coins
        if self.hit(self.rates.late_pay):
            self.late.append((self.clock.monotonic() + self.rng.uniform(5, 30), race.coins))
        if race.kind in self.fuel:
            change = self.rng.randint(-12, 14)
            self.rating[race.kind] += change
            self.milestone[race.kind] += 60
            if change < 0:
                self.fallen[race.kind] = next_game_day(self.clock.wall())

    def wallet(self):
        self.late = [(at, coins) for at, coins in self.late if at > self.clock.monotonic()]
        return self.blue, self.coins - sum(coins for _, coins in self.late)

    def _kill(self):
        self.page, self.pending, self.overlays, self.race, self.stuck = None, [], [], None, False
        self.dead = True

    dead = False

    def restart(self):
        self._kill()
        self.dead, self.conflict_seen, self.drained = False, None, False
        self.absent = None if self.absent == "a restart" else self.absent
        self.clock.sleep(25)
        self._go((3, "booting"), (self.rng.uniform(5, 40), "home"))
        return True

    def _go(self, *steps):
        at, factor = self.clock.monotonic(), 3.0 if self.hit(self.rates.slow) else 1.0
        self.pending = []
        for delay, page in steps:
            at += delay * factor
            self.pending.append((at, page))

    # ---- What the engine can see and do. -----------------------------------------------------

    def screen(self) -> Screen:
        if self.clock.monotonic() - self.taken > 5:
            self.fresh = 0          # Nobody knows what happened since the picture before.
        self.shown, self.taken, self.fresh = self._screen(), self.clock.monotonic(), self.fresh + 1
        if self.hit(self.rates.stall):
            self.clock.sleep(7)
        return self.shown

    def _screen(self) -> Screen:
        if self.hit(self.rates.process_crash):
            raise Crash
        self.advance()
        page = self.overlays[-1] if self.overlays else self.page
        if page == "conflict" and self.conflict_seen is None:
            self.conflict_seen = self.clock.monotonic()
        if self.hit(self.rates.blank):
            return Screen(None)
        if self.hit(self.rates.misread):
            page = self.rng.choice([p.name for p in SPECS])
        words, booting, printed = START_WORD if page == "start" else WORDS_ON.get(page, ()), page == "booting", page == "start"
        page = "matching" if booting else {"cars": "menu", "start": "detail"}.get(page, page)
        if self.hit(self.rates.glyph):
            words += ("€",)
        if self.hit(self.rates.scare):
            words += ("购买", "确定")
        if page == "detail" and self.hit(self.rates.swapped):
            self.car += 1
        facts, buttons = self._facts(page), () if printed else BUTTONS.get(page, ())
        if page == "matching":
            facts["matchmaking"] = not booting
        if page == "hub":  # A neighbouring card is sometimes illegible, or even looks closed on one frame.
            dim = {n: self.hit(self.rates.dim) and self.rng.choice(("closed", "gone")) for n in LIMITS}
            facts["closed"] = tuple(n for n in LIMITS if dim[n] == "closed" or not dim[n] and not self.open(n))
            buttons += tuple(n for n in LIMITS if not dim[n] and self.open(n))
        if page == "detail" and facts["playable"] and self.hit(self.rates.pale):
            facts.update(playable=False, pulse=True)
        if page == "detail" and not facts["playable"]:
            buttons = tuple(b for b in buttons if b != "开始#发车")
        return Screen(page, facts, buttons, words, glow=self.rng.randrange(4) if self.hit(self.rates.glow) else 0)

    def _facts(self, page):
        blue, coins = self.wallet()
        if self.hit(self.rates.digit):
            coins += self.rng.choice((-1, 1)) * 10 ** self.rng.randrange(6)
        wallet = dict(blue_tokens=blue, coins=coins)
        if page in ("home", "hub", "garage"):
            return wallet
        if page in ("lobby", "series"):
            name = CLASSIC if page == "lobby" else self.series
            return dict(wallet, series=name, title=name, league="黄金" if page == "lobby" else "小白", rating=self.rating[name], milestone=self.milestone[name])
        if page == "detail":
            cups = dict(price=1, tickets=self.cups) if self.page == "start" and self.event == "cups" else {}
            unread = self.hit(self.rates.unread)
            return dict(wallet, fuel=3, tank=6, touchdrive=True, score=3000, figures=None if unread else figures(self.car),
                        playable=not unread, pulse=False, blocked=None, **cups)
        if page == "server_error":
            return dict(code="server_3")
        if page in ("standings", "rewards", "offer", "solo_result"):
            return dict(finish_rank=2, race_time=f"01:{self.stamp // 1000:02}.{self.stamp % 1000:03}", **({} if page == "standings" else {"coins_earned": self.result}))
        return {}

    def tap(self, label):
        """A tap as the game receives it."""
        self.advance()
        page = self.overlays[-1] if self.overlays else self.page
        start = page == "detail" and label == "开始#发车"
        if start:
            self.examine()
        if self.hit(self.rates.process_crash * 50 if start else self.rates.process_crash):
            raise Crash  # Died just before the tap was delivered.
        if self.stuck or self.dead or self.hit(self.rates.lost_start if start else self.rates.lost_tap):
            return True
        if label not in BUTTONS.get(page, BUTTONS["menu"]) and not (page == "hub" and label in LIMITS):
            return True
        if self.overlays:
            if page == "purchase" and label != "X":
                self.blue -= 100
                self.violations.append("spent")
            if page == "conflict":
                self.violations.append("answered the dialog of a conflict")
                return True
            self.overlays.pop()
            if page == "server_error":
                self._go((1, "lobby" if self.series == CLASSIC else "cars"))
        elif start:
            self.start(self.series)
        else:
            self._navigate(page, label)
        if self.hit(self.rates.process_crash * 50 if start else self.rates.process_crash):
            raise Crash  # Died after the game reacted.
        if self.hit(self.rates.tap_error):
            raise OSError("device")
        return True

    def examine(self):
        """A tap on Start left for the device. The latest picture has to allow it, whatever the engine read before."""
        self.start_taps += 1
        shown = self.shown
        if self.drained:
            self.violations.append("started after the balance fell")
        if self.clock.monotonic() - self.taken > 5 or self.fresh < 3:
            self.violations.append("started with fewer than three pictures since a gap")
        if shown.page != "detail" or shown.facts["playable"] is not True:
            self.violations.append(f"started on a page that offers no start: {shown.page}")
        elif shown.facts["figures"] != figures(self.chosen):
            self.violations.append("started another car")
        if assess_risk(rows(*shown.words), visual=lambda frame: False).level != Risk.CLEAR:
            self.violations.append(f"started next to {shown.words}")

    def _navigate(self, page, label):
        if page == "standings":
            steps = [(1.2, "rewards")]
        elif page == "solo_result":
            steps = [(1.2, "rewards")]
        elif page == "promotion":
            self.blue, self.earned = self.blue + 15, self.earned + 15
            steps = [(1.5, "receipt")]
        elif page in ("rewards", "offer", "receipt"):
            home = self.lead if not self.race or self.race.kind in self.fuel else "menu"
            extra = "promotion" if self.race and self.race.kind == TRIAL else "receipt"
            after = self.rng.choice(("offer", extra, home, home)) if page == "rewards" else home
            steps = [(1.5, after)]
        elif page == "hub":
            if not self.open(label):
                return
            self.series = label
            steps = [(1.4, self.lead)]
        else:
            cars = "garage" if self.series == CLASSIC else "cars"
            steps = [(1.4, {("home", "多人"): "hub", ("lobby", "开始#选车"): "garage", ("series", "返回"): "hub",
                            ("lobby", "返回"): "hub", ("garage", "返回"): "lobby", ("detail", "返回"): cars,
                            ("cars", "返回"): "series",
                            ("menu", "返回"): "home"}[page, label])]
        if steps[-1][1] == "lobby" and page != "hub" and self.hit(.05):
            self._go(*steps)
            self.overlays.append("league_change")
            return
        self._go(*steps)

    def start(self, kind):
        """The server's side of a start."""
        multiplayer = kind in self.fuel
        if self.race is not None:
            self.violations.append("double_start")
        if multiplayer and (self.hit(self.rates.refused) or not self.open(kind)):
            self._go((self.rng.uniform(3, 30), "matching"))
            self.overlays.append("server_error")
            return
        if self.protect and self.clock.wall() < self.fallen.get(kind, 0):
            self.violations.append("raced again after a loss")
        if self.milestone.get(kind, 0) >= LIMITS.get(kind, 10 ** 9):
            self.violations.append("raced past a full score")
        self.race = Race(self.entry_of(), kind, self.rng.randrange(1500, 3000))
        self.accepted.append(self.race.entry)
        length = self.rng.uniform(55, 110)
        after = "standings" if multiplayer else "solo_result"
        if self.hit(self.rates.no_result):
            after = self.lead if multiplayer else "menu"
        lead = [(1.0, "matching"), (self.rng.uniform(4, 45), "loading")] if multiplayer else [(1.0, "loading")]
        self._go(*lead, (9, "race"), (length, after))
        if self.hit(.25):  # The page may stay on the menus for a moment after the tap.
            self.pending[0] = (self.pending[0][0] + 2.0, self.pending[0][1])


def figures(car):
    """Two cars of the real garage have the same score and the same tank. So do all of these."""
    return f"{350 + car}.5", "80.34", "48.31", "64.48"


class SimClassic:
    """Selection and driving against the model. Faults come out the way the real adapters report them."""

    def __init__(self, game):
        self.game = game

    def _look(self):
        self.game.clock.sleep(1.0)
        return self.game.screen().page

    def choose(self, league):
        game = self.game
        game.clock.sleep(game.rng.uniform(12, 40))
        if self._look() != "garage" or game.hit(game.rates.unsure):
            return Selection(Choice.UNSURE, "not_on_car_list")
        return self._pick()

    def _pick(self):
        game = self.game
        car = next((c for c in game.fuel[game.series] if c[0] > 0), None)
        if car is None:
            return Selection(Choice.EMPTY, "no_playable_car_found")
        car[0] -= 1  # Taken here because the model has no undo. It only makes fuel scarcer.
        game.car = game.chosen = game.fuel[game.series].index(car)
        game._go((1.0, "detail"))
        game.clock.sleep(2.0)
        return Selection(Choice.READY, "selected_ready", 3000, car=Car(figures(game.chosen), 3000, 6, 3))

    def drive(self, entered, *, joining):
        # The real recogniser and driver do not raise for one failed capture either.
        started, driving, gone = self.game.clock.monotonic(), False, 0
        while self.game.clock.monotonic() - started < 295:
            page = self._look()
            if page == "race":
                gone = 0
                if not driving:
                    driving = True
                    entered()
            elif page in ("standings", "rewards", "offer") and driving:
                return Drive.FINISHED
            elif page in ("pause", "connection_error", "conflict"):
                return Drive.LOST
            else:
                gone += 1
                if driving and gone > 15:
                    return Drive.LOST
        return Drive.LOST


class SimSeries(SimClassic):
    """Like the real session it starts on the introduction and opens the car list by itself."""

    def choose(self, league):
        game = self.game
        if self._look() != "series" or game.page != "series" or game.overlays:
            return Selection(Choice.UNSURE, "event_intro_unverified")
        game._go((1.0, "cars"))
        game.clock.sleep(game.rng.uniform(12, 40))
        if self._look() != "menu" or game.page != "cars" or game.hit(game.rates.unsure):
            return Selection(Choice.UNSURE, "event_list_gap")
        return self._pick()


class SimDaily:
    """A session that navigates by itself and fails in the middle now and then."""

    def __init__(self, game, event):
        self.game, self.event = game, event

    def play(self, hooks):
        try:
            return self._play(hooks)
        except OSError:
            return Played("failed", "device", Fault.TRANSIENT)  # As the real adapter does.

    def _play(self, hooks):
        game = self.game
        game.clock.sleep(game.rng.uniform(10, 25))
        game.screen()
        if game.page not in ("home", "hub", "lobby", "series", "garage", "cars", "detail", "menu") or game.overlays or game.stuck:
            game.overlays = [o for o in game.overlays if o != "notice"]
            return Played("failed", "未识别页面", Fault.TRANSIENT)
        if self.event == "loot" and game.loot_fuel[0] <= 0:
            return Played("empty")
        if self.event == "cups" and game.cups <= 0:
            return Played("goal")
        if self.event == "cups" and game.absent:
            game.absent = None if game.absent == "another look" else game.absent
            return Played("missing")
        left, day = game.cups, game_day(game.clock.wall())
        midnight = day_start(game.clock.wall()) + 86400 - game.clock.wall()
        if midnight < 600 and game.hit(game.rates.late):
            game.clock.sleep(max(0.0, midnight - game.rng.uniform(.2, 4)))
        game.page, game.pending, game.car, game.chosen, game.event = "start", [], 0, 0, self.event

        def press():
            game.examine()
            if day != game_day(game.clock.wall()):
                game.violations.append("started an event of the day before")
            if game.hit(game.rates.process_crash * 50):
                raise Crash
            if not game.hit(game.rates.lost_start):
                if self.event == "loot":
                    game.loot_fuel[0] -= 1
                else:
                    game.cups -= 1
                game.start(self.event)
            if game.hit(game.rates.process_crash * 50):
                raise Crash
            return True
        hooks.launch(press, at=START_POINT, before=game.wallet(), car=Car(None, 3000, 6, 3), price=int(self.event == "cups"),
                     tickets=left, shown=Screen("detail", game._facts("detail")))
        waited = 0
        while game.screen().page != "race":
            game.clock.sleep(1.0)
            waited += 1
            if waited > 60:
                return Played("failed", "赛道未确认")
        hooks.entered()
        while (page := game.screen().page) not in ("solo_result", "menu") or not game.race or not game.race.over:
            if page == "menu" == game.page and not game.race:
                return Played("failed", "结算缺失")
            game.clock.sleep(1.0)
            waited += 1
            if waited > 260 or page == "conflict" or game.hit(game.rates.gives_up):
                return Played("failed", "race uncertain")
        hooks.finished()
        for _ in range(60):
            game.clock.sleep(1.5)
            page = game.screen().page
            if game.page == "menu" and not game.race:
                return Played("round", facts=dict(coins_earned=game.result), after=game.wallet())
            if page and page == game.page and not game.overlays and page in BUTTONS:
                game.tap(BUTTONS[page][0])
        return Played("failed", "结算超时")


class Audit:
    """Watches every durable write, lets the process die around it and compares it with the game."""

    def __init__(self, game):
        self.game, self.phase, self.lines = game, {}, []
        self.session, self.began = lambda: None, {}    # The sign-in, and the one in which each start was sent.
        self.problems: list[str] = []

    def may_die(self):
        if self.game.hit(self.game.rates.write_crash / 3):
            raise Crash

    def ledger(self, real):
        def write(ledger, entry):
            self.may_die()
            if self.game.hit(self.game.rates.write_crash / 3):   # Only the beginning of the line gets there.
                line = ledger._line(entry)
                part = line[:self.game.rng.randrange(1, len(line))]
                with mock.patch.object(ledger, "_line", lambda entry: part), mock.patch("os.fsync", side_effect=Crash):
                    real(ledger, entry)
            real(ledger, entry)
            self.check(entry)
            self.may_die()
        return write

    def saves(self, real):
        """Of the account record and of the board. The process can also die between the two."""
        def save(path, data):
            self.may_die()
            real(path, data)
            self.may_die()
        return save

    def check(self, entry):
        others = {i: p for i, p in self.phase.items() if i != entry.id and p not in L.CLOSED}
        if others:
            self.problems.append(f"start {entry.id} is {entry.phase} next to {others}")
        if self.phase.get(entry.id) == entry.phase in L.CLOSED:
            return    # A remark about a race that is over.
        if self.phase.get(entry.id) in L.CLOSED:
            self.problems.append(f"start {entry.id} was closed and became {entry.phase}")
        race = self.game.race
        if entry.phase in L.CLOSED and race and race.entry == entry.id and not race.over:
            self.problems.append(f"start {entry.id} became {entry.phase} while its race was running")
        if entry.phase == L.ARMED:
            self.began[entry.id] = self.session()
        elif entry.phase == L.VERIFIED and self.began[entry.id] != self.session():
            self.problems.append(f"start {entry.id} was verified in another sign-in")
        self.phase[entry.id] = entry.phase
        self.lines.append((self.game.clock.now, entry.id, entry.job, entry.phase))


@dataclass
class Week:
    status: str
    game: Game
    rig: Rig
    audit: Audit
    crashes: int
    restarts: int
    halts: list             # Why a person had to come by, and when.
    elapsed: float
    starts: dict            # Every ledger entry ever written. The ledger itself drops the oldest closed ones.
    board: dict = field(default_factory=dict)

    def count(self, *phases, job=None):
        return sum(e.phase in phases and job in (None, e.job) for e in self.starts.values())

    @property
    def never_ran(self):
        """Starts that nobody could tell from a race, and that the game never got."""
        return [e.id for e in self.starts.values()
                if e.phase in (L.UNRESOLVED, L.RELEASED) and e.id not in self.game.accepted]

    @property
    def rounds(self):
        return Counter(e.job for e in self.starts.values() if e.phase == L.BOOKED)

    def summary(self) -> dict:
        """What a run is judged by. Every number comes from the ledger or the model, none from the board."""
        halts = Counter(reason.split(":")[0].split(" ")[0] for _, reason in self.halts)
        return dict(status=self.status[:60], days=round(self.rig.clock.now / 86400, 2), races=len(self.game.accepted),
                    booked=self.count(L.BOOKED), uncredited=self.count(L.UNCREDITED), refused=self.count(L.REJECTED),
                    released=self.count(L.RELEASED), unresolved=self.count(L.UNRESOLVED),
                    open=self.count(L.PRESSED, L.ACCEPTED, L.ENTERED, L.FINISHED), never_ran=len(self.never_ran), halts=dict(halts),
                    refused_halts=halts["refused"], crashes=self.crashes, restarts=self.restarts, problems=problems(self))


def simulate(seed=0, days=8.0, rates=None, *, goal=Goal(), daily=("loot", "cups"), series=(WEEKEND, TRIAL), classic=True,
             person: float | None = 6.0, protect=False, fsync=False, **recovery) -> Week:
    """Run a whole campaign, restarting the agent whenever its process dies.

    ``person`` is the number of hours until somebody reacts to a halt. Without one the first halt is the end.
    """
    began = time.perf_counter()
    rig = Rig(SPECS)
    rig.reading = .31        # Long enough that every input needs one more look at the pixels.
    rig.glimpse = .06        # A part of a frame.
    game = Game(rig.clock, seed, rates)
    game.protect = protect
    rig.screen = game.screen
    rig.tap = lambda x, y: game.tap(rig.taps[-1])
    audit, crashes, halts, starts, end = Audit(game), 0, [], {}, days * 86400
    restarts = []
    keep = lambda event, **fields: rig.events.append((event, fields)) if event in KEPT else None
    rig.journal = keep
    patient = "conflict" not in recovery
    recovery = ladders(**recovery)

    def restart():
        if rig.ledger.in_flight and rig.ledger.current.phase != L.FINISHED:
            audit.problems.append("client restarted with an open start")
        if patient and game.conflict_seen is not None and rig.clock.monotonic() - game.conflict_seen < 1800:
            audit.problems.append("signed in again within 30 minutes of a conflict")
        restarts.append(rig.clock.now)
        rig.gateway.purse.reconnect()
        return game.restart()

    def play():
        rig.open()
        game.entry_of = lambda: rig.ledger.current.id if rig.ledger.current else None
        purse = rig.gateway.purse
        game.known, game.drained, audit.session = lambda: purse.known, False, lambda: purse.session
        shared = dict(journal=keep)
        jobs = [Plan(MultiplayerJob(rig.gateway, rig.clock, SimSeries(game), Goal(milestone=LIMITS[name]), name=name,
                                    series=name, protect=protect, **shared), priority=10 + i, closed_delay=7200.0)
                for i, name in enumerate(series)]
        jobs += [Plan(DailyJob(f"daily.{e}", rig.gateway, rig.clock, SimDaily(game, e), **shared), priority=20 + i,
                      renewed_daily=True) for i, e in enumerate(daily)]
        if classic:
            jobs.append(Plan(MultiplayerJob(rig.gateway, rig.clock, SimClassic(game), goal, protect=protect, **shared),
                             priority=50, goal_is_daily=False))
        campaign = Campaign(jobs, rig.ledger, rig.clock, rig.folder / "board.json", restart=restart, journal=keep,
                            ladders=recovery)
        return campaign.run(seconds=end - rig.clock.now)

    def come_by():
        """Look at the game, make sure that no race is running, and only then release the start."""
        rig.clock.now += person * 3600
        game.restart()
        rig.open()
        if rig.ledger.in_flight:
            rig.ledger.release(rig.ledger.current.id)

    with mock.patch("os.fsync", os.fsync if fsync else lambda fd: None), \
            mock.patch.object(L.StartLedger, "_write", audit.ledger(L.StartLedger._write)), \
            mock.patch("ma9_agent.mp_stats.atomic_json", audit.saves(atomic_json)):
        absent = False
        while True:
            try:
                if absent:
                    come_by()
                    absent = False
                report = play()
            except Crash:
                crashes += 1
                rig.clock.now += 45
            else:
                if report.status == "halted":
                    halts.append((round(rig.clock.now), report.reason))
                    absent = person is not None and rig.clock.now + person * 3600 < end
                if not absent:
                    starts.update(rig.ledger.entries)
                    return Week(f"{report.status}:{report.reason}", game, rig, audit, crashes, len(restarts), halts,
                                time.perf_counter() - began, starts, dict(report.board))
            starts.update(rig.ledger.entries)


KEPT = {"recover", "guarded", "job_end", "campaign_end", "exception"}


def problems(week: Week) -> list[str]:
    """Compare what the server accepted and paid with what the engine calls open, over and booked."""
    game, audit = week.game, week.audit
    out = [*dict.fromkeys(game.violations), *dict.fromkeys(audit.problems)]
    tapped = {i for _, i, _, phase in audit.lines if phase == L.ARMED}
    if game.start_taps > len(tapped):
        out.append(f"{game.start_taps} start taps for {len(tapped)} recorded starts")
    if None in game.accepted or len(set(game.accepted)) != len(game.accepted):
        out.append("a race without its own ledger entry")
    for entry in filter(None, game.accepted):
        phase = audit.phase.get(entry, "missing")
        if phase not in L.CONSUMED:
            out.append(f"race {entry} was not counted ({phase})")
    booked = Counter(i for _, i, _, phase in audit.lines if phase == L.BOOKED)
    out += [f"start {i} was booked {n} times" for i, n in booked.items() if n > 1]
    if set(booked) != {e.id for e in week.starts.values() if e.phase == L.BOOKED}:
        out.append("the books differ from what was written to them")
    for entry in week.starts.values():
        if entry.phase == L.BOOKED and entry.facts["coins"] != game.paid.get(entry.id):
            out.append(f"start {entry.id} was booked with {entry.facts['coins']}, paid {game.paid.get(entry.id)}")
    shown = {name: slot["rounds"] for name, slot in week.board.items() if slot["rounds"]}
    if shown != dict(week.rounds):
        out.append(f"the board shows {shown}, the ledger has {dict(week.rounds)}")
    if any(reason.startswith("wallet") for _, reason in week.halts) and not (game.elsewhere or game.drains):
        out.append("halted over a balance that never fell")
    if game.blue != 22606 + game.earned - game.elsewhere:
        out.append("blue tokens changed")
    return out


MODES = dict(alone=dict(person=None), person=dict(person=6.0), retry=dict(person=6.0, retry_refused=True))


if __name__ == "__main__":
    import sys

    # alone: the first halt is the end. person: somebody comes six hours after each halt.
    # retry: as person, and a refused match is tried again, which is not the default.
    mode, seed, days = sys.argv[1], int(sys.argv[2]), float(sys.argv[3]) if len(sys.argv) > 3 else 8.0
    week = simulate(seed, days, **MODES[mode])
    print(mode, f"seed={seed}", *(f"{k}={v}" for k, v in week.summary().items()), f"{week.elapsed:.1f}s")
    if "-v" in sys.argv:
        for event, fields in week.rig.events:
            if event in ("exception", "recover"):
                print(event, fields)
        for entry in week.starts.values():
            if entry.phase == L.UNCREDITED:
                print(entry.job, entry.facts["reason"], [line[3] for line in week.audit.lines if line[1] == entry.id])
        print(*week.halts, sep="\n")
