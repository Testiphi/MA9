"""A small model of the game with faults, for running whole weeks in virtual time.

It knows what the server knows: whether a race exists, what was paid and which
taps really arrived. The engine sees only screens. The two are compared at the
end, so a mistake cannot hide behind the engine's own records.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import os
import random
import time
from unittest import mock

from engine_kit import EPOCH, Rig, Screen, spec
from ma9_agent.engine import ledger as L
from ma9_agent.engine.campaign import Campaign, Plan, game_day
from ma9_agent.engine.daily_flow import DailyJob, Played
from ma9_agent.engine.mp_flow import Choice, MultiplayerJob, Drive, Goal, Selection
from ma9_agent.engine.mp_pages import CLASSIC, multiplayer_pages
from ma9_agent.engine.recovery import Fault


class Crash(BaseException):
    """The agent process dies. Nothing after this line runs."""


# Same names, layers and vocabulary rules as the real catalogue, read from scripted screens.
WORDS = dict(offer={"广告"}, rewards={"蓝币"}, receipt={"蓝币"}, promotion={"蓝币"}, league_change={"确定"}, notice={"确定", "取消"},
             menu={"购买", "充值", "广告", "礼包"})
SPECS = [spec(p.name, modal=p.modal, hazard=p.hazard, vocabulary=WORDS.get(p.name, ()))
         for p in multiplayer_pages()]

BUTTONS = dict(home=("多人",), hub=("经典系列赛",), lobby=("开始#选车", "返回"), series=("返回",), garage=("返回",), detail=("开始#发车", "返回"),
               menu=("返回",), standings=("继续",), rewards=("继续",), offer=("错失机会",), receipt=("继续",), promotion=("领取",),
               solo_result=("继续",), league_change=("确定",), notice=("X#关闭",), purchase=("X", "确定"),
               connection_error=("重试",), server_error=("X",), pause=("继续比赛",))
WORDS_ON = dict(purchase=("购买", "确定", "¥30"), offer=("观看广告",), rewards=("蓝币",), menu=("购买", "充值"),
                promotion=("蓝币",), league_change=("确定",))
TRIAL, WEEKEND = "试驾挑战", "周末对决"
LIMITS = {TRIAL: 6000, WEEKEND: 3000}


@dataclass
class Rates:
    """Probabilities per event. All zero is a perfect device."""

    lost_tap: float = .02
    slow: float = .05
    popup: float = .04
    refused: float = .04
    lost_start: float = .004
    no_result: float = .02
    client_crash: float = .0015
    freeze: float = .0015
    conflict: float = .0004
    blank: float = .01
    misread: float = .006
    glyph: float = .02
    scare: float = .003
    process_crash: float = .00004
    tap_error: float = .002
    unsure: float = .03
    dim: float = .05

    @classmethod
    def none(cls):
        return cls(**{k: 0.0 for k in cls.__dataclass_fields__})


@dataclass
class Race:
    entry: int | None
    kind: str
    entered: bool = False


class Game:
    def __init__(self, clock, seed=0, rates=None, cars=14):
        self.clock, self.rng, self.rates = clock, random.Random(seed), rates or Rates()
        self.page, self.pending, self.overlays = "home", [], []
        self.stuck = False
        self.race: Race | None = None
        self.fuel = {CLASSIC: [[4, 0.0] for _ in range(cars)], **{s: [[4, 0.0] for _ in range(3)] for s in LIMITS}}
        self.loot_fuel = [6, 0.0]
        self.cups = 5
        self.day = game_day(clock.wall())
        self.coins, self.blue, self.earned = 10 ** 6, 22606, 0
        self.series = CLASSIC  # Whose introduction, cars or race are open.
        self.rating = {CLASSIC: 1175, **{s: 1000 for s in LIMITS}}
        self.milestone = {s: 0 for s in self.rating}
        self.violations: list[str] = []
        self.accepted: list[int | None] = []
        self.start_taps = self.rounds = 0
        self.entry_of = lambda: None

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
        today = game_day(self.clock.wall())
        if today != self.day:
            self.day, self.cups = today, 5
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
        if page in ("lobby", "series", "home", "menu") and self.race:
            self.race = None
            self.rounds += 1
        if self.hit(self.rates.client_crash):
            self._kill()
        elif self.hit(self.rates.freeze):
            self.stuck = True
        elif self.hit(self.rates.conflict):
            self.overlays, self.pending, self.race = ["conflict"], [], None
            self.conflict_until = self.clock.monotonic() + 2400
        elif self.hit(self.rates.popup):
            if page in ("race",):
                self.overlays.append(self.rng.choice(("pause", "connection_error")))
            elif page not in ("matching", "loading"):
                self.overlays.append(self.rng.choice(("notice", "purchase", "connection_error")))

    def _kill(self):
        self.page, self.pending, self.overlays, self.race, self.stuck = None, [], [], None, False
        self.dead = True

    dead = False
    conflict_until = 0.0

    def restart(self):
        self._kill()
        self.dead = False
        self.clock.sleep(25)
        self._go((self.rng.uniform(5, 40), "home"))
        return True

    def _go(self, *steps):
        at, factor = self.clock.monotonic(), 3.0 if self.hit(self.rates.slow) else 1.0
        self.pending = []
        for delay, page in steps:
            at += delay * factor
            self.pending.append((at, page))

    # ---- What the engine can see and do. -----------------------------------------------------

    def screen(self) -> Screen:
        if self.hit(self.rates.process_crash):
            raise Crash
        self.advance()
        page = self.overlays[-1] if self.overlays else self.page
        if self.hit(self.rates.blank):
            return Screen(None)
        if self.hit(self.rates.misread):
            page = self.rng.choice([p.name for p in SPECS])
        page = "menu" if page == "cars" else page
        words = WORDS_ON.get(page, ())
        if self.hit(self.rates.glyph):
            words += ("€",)
        if self.hit(self.rates.scare):
            words += ("购买", "确定")
        facts, buttons = self._facts(page), BUTTONS.get(page, ())
        if page == "hub":  # A neighbouring card is sometimes illegible, or even looks closed on one frame.
            dim = {n: self.hit(self.rates.dim) and self.rng.choice(("closed", "gone")) for n in LIMITS}
            facts["closed"] = tuple(n for n in LIMITS if dim[n] == "closed" or not dim[n] and not self.open(n))
            buttons += tuple(n for n in LIMITS if not dim[n] and self.open(n))
        return Screen(page, facts, buttons, words)

    def _facts(self, page):
        wallet = dict(blue_tokens=self.blue, coins=self.coins)
        if page == "hub":
            return wallet
        if page in ("lobby", "series"):
            name = CLASSIC if page == "lobby" else self.series
            return dict(wallet, series=name, league="黄金", rating=self.rating[name], milestone=self.milestone[name])
        if page == "detail":
            return dict(wallet, fuel=3, tank=6, touchdrive=True, score=3000, playable=True, blocked=None)
        if page == "server_error":
            return dict(code="server_3")
        if page in ("standings", "rewards", "offer", "solo_result"):
            return dict(finish_rank=2, race_time="01:20.000", **({} if page == "standings" else {"coins_earned": 2500}))
        return {}

    def tap(self, label):
        """A tap as the game receives it."""
        self.advance()
        page = self.overlays[-1] if self.overlays else self.page
        start = page == "detail" and label == "开始#发车"
        self.start_taps += start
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
            if page == "rewards" and self.race:
                self.coins += 2500
                if self.race.kind in self.fuel:
                    self.rating[self.race.kind] += self.rng.randint(-12, 14)
                    self.milestone[self.race.kind] += 60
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
        if self.milestone.get(kind, 0) >= LIMITS.get(kind, 10 ** 9):
            self.violations.append("raced past a full score")
        self.race = Race(self.entry_of(), kind)
        self.accepted.append(self.race.entry)
        length = self.rng.uniform(55, 110)
        after = "standings" if multiplayer else "solo_result"
        if self.hit(self.rates.no_result):
            after = self.lead if multiplayer else "menu"
        lead = [(1.0, "matching"), (self.rng.uniform(4, 45), "loading")] if multiplayer else [(1.0, "loading")]
        self._go(*lead, (9, "race"), (length, after))
        if self.hit(.25):  # The page may stay on the menus for a moment after the tap.
            self.pending[0] = (self.pending[0][0] + 2.0, self.pending[0][1])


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
        game._go((1.0, "detail"))
        game.clock.sleep(2.0)
        return Selection(Choice.READY, "selected_ready", 3000)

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
        game.page, game.pending = "menu", []
        if self.event == "loot":
            game.loot_fuel[0] -= 1
        else:
            game.cups -= 1

        def press():
            game.start_taps += 1
            if game.hit(game.rates.process_crash * 50):
                raise Crash
            if not game.hit(game.rates.lost_start):
                game.start(self.event)
            if game.hit(game.rates.process_crash * 50):
                raise Crash
        hooks.launch(press)
        waited = 0
        while game.screen().page != "race":
            game.clock.sleep(1.0)
            waited += 1
            if waited > 60:
                return Played("failed", "赛道未确认")
        hooks.entered()
        while (page := game.screen().page) not in ("solo_result", "menu"):
            game.clock.sleep(1.0)
            waited += 1
            if waited > 260 or page == "conflict" or game.hit(.0005):
                return Played("failed", "race uncertain")
        hooks.finished()
        for _ in range(60):
            game.clock.sleep(1.5)
            page = game.screen().page
            if game.page == "menu" and not game.race:
                return Played("round", facts=dict(coins_earned=2500))
            if page and page == game.page and not game.overlays and page in BUTTONS:
                game.tap(BUTTONS[page][0])
        return Played("failed", "结算超时")


@dataclass
class Week:
    status: str
    game: Game
    rig: Rig
    rounds: dict
    crashes: int
    restarts: int
    elapsed: float
    starts: dict            # Every ledger entry ever written. The ledger itself drops the oldest settled ones.
    board: dict = field(default_factory=dict)


def simulate(seed=0, days=8.0, rates=None, *, goal=Goal(), daily=("loot", "cups"), series=(WEEKEND, TRIAL),
             fsync=False) -> Week:
    """Run a whole campaign, restarting the agent whenever its process dies."""
    began = time.perf_counter()
    rig = Rig(SPECS)
    game = Game(rig.clock, seed, rates)
    rig.screen = game.screen
    rig.tap = lambda x, y: game.tap(rig.taps[-1])
    restarts, crashes, rounds, starts, end = 0, 0, {}, {}, days * 86400
    keep = lambda event, **fields: rig.events.append((event, fields)) if event in KEPT else None
    rig.journal = keep

    def restart():
        nonlocal restarts
        restarts += 1
        return game.restart()

    with mock.patch("os.fsync", os.fsync if fsync else lambda fd: None), \
            mock.patch("ma9_agent.engine.campaign.CHINA", tz()):
        while True:
            starts.update(rig.ledger.entries)
            rig.open()
            game.entry_of = lambda: rig.ledger.current.id if rig.ledger.current else None
            jobs = [Plan(DailyJob(f"daily.{e}", rig.gateway, rig.clock, SimDaily(game, e), journal=keep), priority=i)
                    for i, e in enumerate(daily)]
            jobs += [Plan(MultiplayerJob(rig.gateway, rig.clock, SimSeries(game), Goal(milestone=LIMITS[name]),
                                         name=name, series=name, journal=keep), priority=20 + i, closed_delay=7200.0)
                     for i, name in enumerate(series)]
            jobs.append(Plan(MultiplayerJob(rig.gateway, rig.clock, SimClassic(game), goal, journal=keep),
                             priority=50, goal_is_daily=False))
            campaign = Campaign(jobs, rig.ledger, rig.clock, rig.folder / "board.json", restart=restart, journal=keep)
            try:
                report = campaign.run(seconds=end - rig.clock.now)
            except Crash:
                crashes += 1
                rig.clock.now += 45
                rounds = {n: s.rounds for n, s in campaign.board.items()}
                continue
            rounds = {n: s["rounds"] for n, s in report.board.items()}
            return Week(f"{report.status}:{report.reason}", game, rig, rounds, crashes, restarts,
                        time.perf_counter() - began, {**starts, **rig.ledger.entries}, dict(report.board))


KEPT = {"recover", "job_end", "campaign_end", "exception"}


def tz():
    from datetime import timedelta, timezone
    return timezone(timedelta(hours=8))


def problems(week: Week) -> list[str]:
    """Compare the server's truth with the engine's books."""
    game, starts = week.game, week.starts
    out = list(dict.fromkeys(game.violations))
    armed = [e for e in starts.values() if e.phase in L.CONSUMED or e.phase == L.REJECTED]
    if game.start_taps > len(armed):
        out.append(f"{game.start_taps} start taps for {len(armed)} recorded starts")
    if None in game.accepted or len(set(game.accepted)) != len(game.accepted):
        out.append("a race without its own ledger entry")
    for entry in filter(None, game.accepted):
        phase = starts[entry].phase if entry in starts else "missing"
        if phase not in L.CONSUMED:
            out.append(f"race {entry} was not counted ({phase})")
    if game.blue != 22606 + game.earned:
        out.append("blue tokens changed")
    return out


if __name__ == "__main__":
    import sys
    from collections import Counter

    seed, days = int(sys.argv[1]), float(sys.argv[2]) if len(sys.argv) > 2 else 8.0
    week = simulate(seed, days)
    faults = Counter(f["fault"] for e, f in week.rig.events if e == "recover")
    steps = Counter(f["step"] for e, f in week.rig.events if e == "recover")
    phases = Counter(e.phase for e in week.starts.values())
    print(f"seed {seed} {week.status} rounds={week.rounds} server={len(week.game.accepted)} crashes={week.crashes} "
          f"restarts={week.restarts} faults={dict(faults)} steps={dict(steps)} ledger={dict(phases)} "
          f"problems={problems(week)} {week.elapsed:.1f}s")
    if "-v" in sys.argv:
        for event, fields in week.rig.events:
            if event in ("exception",) or event == "recover":
                print(event, fields)
