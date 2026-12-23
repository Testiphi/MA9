"""Virtual time and scripted screens for the engine tests. No device, OCR or real clock."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zlib import crc32

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ma9_agent.engine.evidence import Control, PageCatalog, PageRead, PageSpec
from ma9_agent.engine.gateway import Gateway, Observer
from ma9_agent.engine.ledger import StartLedger

EPOCH = 1_798_000_000.0  # 2026-12-23 12:26:40 in China.


class VirtualClock:
    def __init__(self, wall=EPOCH):
        self.now, self.offset = 0.0, wall
        self.on_sleep = lambda: None

    def monotonic(self):
        return self.now

    def wall(self):
        return self.offset + self.now

    def sleep(self, seconds):
        self.now += max(0.0, seconds)
        self.on_sleep()


@dataclass(frozen=True)
class Screen:
    """What a frame means. The test page readers look at this instead of pixels.

    A button is written as its printed label, or as ``label#name`` when the page names it differently.
    """

    page: str | None
    facts: dict = field(default_factory=dict)
    buttons: tuple[str, ...] = ()
    words: tuple[str, ...] = ()
    moved: int = 0      # Differs while a control is still animating.


def car(balance, *words, page="detail", buttons=(), **facts):
    """A car page that proves everything a start needs. ``words`` are printed where a session expects its button."""
    blue, coins = balance
    return Screen(page, dict(dict(blue_tokens=blue, coins=coins, touchdrive=True), **facts), buttons, words)


def differing(before, after):
    """Like the comparison of two pictures. Every other screen differs in a place of its own."""
    return frozenset() if before == after else frozenset({(crc32(repr(after).encode()), 0)})


def rows(*words):
    return [dict(text=w, confidence=.99, box=[600, 300 + 40 * i, 80, 24]) for i, w in enumerate(words)]


def spec(name, *, explains=(), unless=(), **options) -> PageSpec:
    """A page that is recognized whenever the scripted screen says so.

    It can prove the rows it ``explains``, except next to a word of ``unless``.
    """
    def read(obs):
        screen = obs.frame
        if screen.page != name:
            return None
        controls = {}
        for i, (label, key) in enumerate(b.split("#") if "#" in b else (b, b) for b in screen.buttons):
            controls[key] = Control(label, (100 + 10 * i, 100), navigates=key == "选车")
        return PageRead(tuple(sorted(screen.facts.items())), screen.facts, controls,
                        tuple(r for r in obs.rows if r["text"] in explains and not {*unless} & {*screen.words}))
    return PageSpec(name, read, **options)


class Rig:
    """Gateway, ledger and clock around a function that returns the current screen."""

    def __init__(self, specs, screen=lambda: Screen(None), tap=lambda x, y: True, *, folder=None):
        self.temp = None if folder else TemporaryDirectory()
        self.folder = Path(folder or self.temp.name)
        self.clock, self.screen, self.tap = VirtualClock(), screen, tap
        self.stop = False
        self.reading = 0.0   # Seconds one OCR pass takes.
        self.events = []
        self.taps = []
        self.catalog = PageCatalog(specs, visual=lambda frame: False)
        self.open()

    def open(self):
        """Also what a new process does: everything is rebuilt from disk."""
        self.ledger = StartLedger(self.folder / "starts.jsonl", self.clock.wall)
        observer = Observer(self._capture, self._read, self.catalog, self.clock, lambda: self.stop)
        self.gateway = Gateway(observer, self._press, self.ledger, journal=self.journal,
                               moved=lambda a, b, box: (a.page, a.moved) != (b.page, b.moved), changed=differing)
        return self

    def _capture(self):
        self.clock.now += .12
        self.shown = self.screen()
        return self.shown

    def _read(self, screen):
        self.clock.now += self.reading
        return rows(*screen.words)

    def _press(self, x, y):
        # The point belongs to the frame the gateway just checked, not to whatever is shown now.
        self.taps.append(self.shown.buttons[(x - 100) // 10])
        return self.tap(x, y)

    def journal(self, event, **fields):
        self.events.append((event, fields))

    def settle(self, frames=5):
        for _ in range(frames):
            self.gateway.look()
            self.clock.sleep(.3)

    def close(self):
        if self.temp:
            self.temp.cleanup()
