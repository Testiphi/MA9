"""A deterministic, in-memory controller. No automation backend or real assets."""
from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Callable

import numpy as np

from popup_fixtures import paint_close

from ma9_agent.gauntlet_daily_fsm import GauntletDailyMode, GauntletDailyPolicy, run_gauntlet_daily_loop


def word(text, box=(90, 88, 135, 26), confidence=.99):
    return dict(text=text, box=list(box), confidence=confidence)


@dataclass
class Scene:
    rows: list[dict] = field(default_factory=list)
    blue: int | None = 32919
    coins: int | None = 9000000
    icon: bool = True
    paint: Callable | None = None

    def render(self, index):
        frame = np.zeros((720, 1280, 3), np.uint8)
        rows = list(self.rows)
        if self.blue is not None:
            rows.append(word(f"{self.blue:,}+", (695, 14, 92, 30)))
        if self.icon:
            frame[15:46, 645:676] = (232, 124, 18)
        if self.coins is not None:
            rows.append(word(f"{self.coins:,}+", (860, 14, 126, 30)))
        if self.paint:
            self.paint(frame)
        frame[9, 11] = (index % 256, 123, 187)
        return frame, rows


def lobby(*, gloves=0, tickets=0, rows=(), **kwargs):
    return Scene([word("对决"), word("防御"), word("挑战"), word(f"{tickets}/5", (910, 70, 72, 28)),
                  word(f"{gloves}/22", (70, 620, 80, 25)), *rows], **kwargs)


def opponents(label="刷新 25,000 金币", *, gloves=0, tickets=4, rows=(), **kwargs):
    return Scene([word("挑战"), word(f"{tickets}/5", (910, 70, 72, 28)),
                  word(f"{gloves}/22", (70, 620, 80, 25)), word(label, (971, 121, 208, 40)),
                  *rows], **kwargs)


def profile(x=1160):
    def draw(frame):
        paint_close(frame, x, 150)
    return Scene([word("对手信息"), *[
        word(value, (110 + 219*i, 451, 84, 26))
        for i, value in enumerate(("4500", "4300", "4000", "3900", "3700"))]], paint=draw)


def inspect_three(final=None):
    scenes = [opponents()]
    for i in range(3):
        scenes.extend([profile(), profile(), final if i == 2 and final is not None else opponents()])
    return scenes


def confirm(text="消耗 25,000 金币刷新对手", *, label="确定", x=636, lit=True,
            token=False, extra=(), **kwargs):
    def draw(frame):
        if lit:
            frame[504:553, x-80:x+80] = (15, 242, 181)
        if token:
            frame[420:456, 530:560] = (233, 125, 18)
    return Scene([word(text, (453, 425, 360, 34)), word(label, (x-35, 514, 70, 28)),
                  *extra], paint=draw, **kwargs)


class DailyReplay:
    def __init__(self, scenes):
        self.scenes = list(scenes)
        self.tasker = SimpleNamespace(controller=self, stopping=False)
        self.events = []
        self.clicks = []
        self.captures = 0
        self.current = self.rows = None
        self.stop_at = None
        self.leaks = []
        self.fail_at = None
        self.on_event = lambda event: None

    def event(self, event):
        if self.tasker.stopping:
            self.leaks.append(event)
        self.events.append(event)
        self.on_event(event)
        if self.stop_at == len(self.events):
            self.tasker.stopping = True

    def capture(self, _ctx):
        self.event("capture")
        self.captures += 1
        self.current, self.rows = self.scenes[self.captures - 1].render(self.captures)
        return self.current

    def ocr(self, _ctx, frame, roi):
        self.event("ocr")
        assert frame is self.current and roi == (0, 0, 1280, 720)
        return list(self.rows)

    def sleep(self, seconds):
        self.event("wait")

    def post_click(self, x, y):
        self.event("click")
        self.clicks.append((x, y))
        return SimpleNamespace(wait=lambda: SimpleNamespace(succeeded=len(self.clicks) != self.fail_at))

    def run(self, *, policy=None, evidence_dir=None, **kwargs):
        return run_gauntlet_daily_loop(
            self, policy or GauntletDailyPolicy(mode=GauntletDailyMode.SANDBAG_DAILY,
                                               allow_coin_refresh=True, prefer_revenge=False,
                                               max_steps=12),
            ocr_fn=self.ocr, capture_fn=self.capture, sleep=self.sleep, evidence_dir=evidence_dir, **kwargs)
