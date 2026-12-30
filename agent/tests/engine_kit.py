"""Virtual time and scripted screens for the engine tests. No device, OCR or real clock."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zlib import crc32

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ma9_agent.engine.evidence import Control, PageCatalog, PageRead, PageSpec
from ma9_agent.engine.gateway import Gateway, Observer
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.start_button_readiness import start_lit
from ma9_agent.mp_classic_screen import MP_DETAIL_PLAY_BTN_ROI_720P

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
    glow: int = 0       # Differs while a place shimmers in which ``GLOWS`` says that it may.
    shape = 720, 1280, 3    # Of the canvas on which ``rows`` puts the words. Not a field.


GLOWS = (((228, 0, 316, 40), "left", "top"),)    # A place on the bar at the top, beside every word.
FIGURES = "350.5", "80.34", "48.31", "64.48"      # Of the Ferrari J50.


def car(balance, *words, page="detail", buttons=(), **facts):
    """A car page that proves everything a start needs. ``words`` are printed where a session expects its button."""
    blue, coins = balance
    return Screen(page, dict(dict(blue_tokens=blue, coins=coins, touchdrive=True, fuel=3, tank=3, score=3229,
                                  playable=True), **facts), buttons, words)


class DetailFrame(np.ndarray):
    """Keep scripted metadata while providing actual button pixels for multiplayer."""
    x, y, w, h = MP_DETAIL_PLAY_BTN_ROI_720P
    start = x+w//2, y+h//2

    def __new__(cls, screen):
        frame = np.full(screen.shape, 60, np.uint8).view(cls)
        frame.script = screen
        frame.__dict__.update(vars(screen))
        x, y, w, h = MP_DETAIL_PLAY_BTN_ROI_720P
        frame[y:y+h, x:x+w] = (18, 250, 195) if screen.facts.get("start_lit", True) else (12, 165, 128)
        return frame


def differing(before, after):
    """Like the comparison of two pictures. Every other screen differs in a place of its own."""
    before, after = getattr(before, "script", before), getattr(after, "script", after)
    if before is not after and replace(before, glow=after.glow) == after:
        return frozenset({(12, 0)}) if before.glow != after.glow else frozenset()
    place = crc32(repr(after).encode())
    return frozenset() if before == after else frozenset({(place % 64, 2 + place // 64 % 34)})      # Never where a page shimmers.


def rows(*words):
    return [dict(text=w, confidence=.99, box=[600, 300 + 40 * i, 80, 24]) for i, w in enumerate(words)]


def printed(before, after, cells, known=(), *, faint=False):
    """Like the search for new strokes: a word that was not there, and that no reading accounts for.

    A scripted screen has no pixels, so nothing pale can hide in the difference of two."""
    old = rows(*before.words)
    return not faint and any(r not in old and r["box"] not in known for r in rows(*after.words))


def spec(name, *, explains=(), unless=(), **options) -> PageSpec:
    """A page that is recognized whenever the scripted screen says so.

    It can prove the rows it ``explains``, except next to a word of ``unless``. As on a real page, a car that is found
    ``playable`` has its figures, unless the screen says otherwise.
    """
    def read(obs):
        screen = obs.frame
        if screen.page != name:
            return None
        controls = {}
        for i, (label, key) in enumerate(b.split("#") if "#" in b else (b, b) for b in screen.buttons):
            controls[key] = Control(label, (100 + 10 * i, 100), navigates=key == "选车")
        facts = {**(dict(figures=FIGURES) if screen.facts.get("playable") else {}), **screen.facts}
        if isinstance(screen, DetailFrame) and "发车" in controls:
            controls["发车"] = replace(controls["发车"], point=screen.start)
            facts.setdefault("price", 0)
            facts["start_lit"] = start_lit(obs, controls["发车"])
        return PageRead(tuple(sorted(facts.items())), facts, controls,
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
        self.glimpse = None  # Seconds the changed parts of a frame take, on a host that can read them.
        self.events = []
        self.taps = []
        self.catalog = PageCatalog(specs, visual=lambda frame: False)
        self.open()

    def open(self):
        """Also what a new process does: everything is rebuilt from disk."""
        self.ledger = StartLedger(self.folder / "starts.jsonl", self.clock.wall)
        observer = Observer(self._capture, self._read, self.catalog, self.clock, lambda: self.stop,
                            parts=self._part if self.glimpse is not None else None)
        self.gateway = Gateway(observer, self._press, self.ledger, journal=self.journal,
                               moved=lambda a, b, box: (a.page, a.moved) != (b.page, b.moved), changed=differing,
                               strokes=printed)
        return self

    def _capture(self):
        self.clock.now += .12
        self.shown = self.screen()
        if isinstance(self.shown, Screen) and self.shown.page == "detail" and "开始#发车" in self.shown.buttons:
            return DetailFrame(self.shown)
        return self.shown

    def _read(self, screen):
        self.clock.now += self.reading
        return rows(*screen.words)

    def _part(self, screen, places, scale):
        self.clock.now += self.glimpse
        return [r for r in rows(*screen.words) if any(left < r["box"][0] + 40 < right and top < r["box"][1] + 12 < bottom
                                                      for left, top, right, bottom in places)]

    def _press(self, x, y):
        # The point belongs to the frame the gateway just checked, not to whatever is shown now.
        index = self.shown.buttons.index("开始#发车") if (x, y) == DetailFrame.start else (x - 100) // 10
        self.taps.append(self.shown.buttons[index])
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
