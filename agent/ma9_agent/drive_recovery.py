"""Shared touch diagnostics and bounded between-race recovery for TD events."""
from types import SimpleNamespace

from .gauntlet_drive import AttackDriveCheck, drive_label, record_drive_feedback
from .gauntlet_drive_settings import (
    check_page, complete_review, reach_hub, request_review, review_controls, review_record,
)
from .gauntlet_guard import DailyGuard, Halt
from .navigation import _home_icon, navigation_template, route


class _EventGuard(DailyGuard):
    def __init__(self, context, capture, ocr, sleep, check, source):
        super().__init__(context, capture, ocr, sleep, None)
        self.external_check = check
        self.drive_source = source
        self.require_actuation = True

    def check(self):
        super().check()
        self.external_check()


class DriveSession:
    """Each attempt has fresh telemetry. Counters and one settings visit span the run."""

    def __init__(self, context, root, source, capture, ocr, sleep, check):
        self.io = _EventGuard(context, capture, ocr, sleep, check, source)
        self.root = root
        self.bundle_root = getattr(getattr(context, "storage", None), "bundle_root", root)
        self.label = drive_label(root)
        self.attempted = False
        self.returning = None
        self.report = self.tape = None
        self.loaded = False

    def watch(self, capture, tape, report):
        # While driving, preserve the event's original interrupt and Stop checks.
        self.io.latest = None
        self.report = report
        self.tape = tape
        monitor = SimpleNamespace(io=self.io, check=self.io.check, capture=capture)
        options = {}
        if tape is None:
            # No training consent: retain no images, coordinates, or full telemetry.
            self.tape = SimpleNamespace(rows=[], error=None, dropped=0, inputs_dropped=0)
            options["on_drive_tick"] = self._tick
        else:
            tape.settings["drive_check"] = report
        options["capture_fn"] = AttackDriveCheck(monitor, self.label, report, self.tape).capture
        return options

    def _tick(self, ms, reading, command, touches):
        rows = self.tape.rows
        if len(rows) >= 10000:
            self.tape.dropped += 1
            return
        hud = reading.hud_snapshot
        rows.append(dict(ms=ms, accepted=reading.accepted_progress,
                         hud=SimpleNamespace(nitro_fill=hud.nitro_fill, nitro_stage=hud.nitro_stage),
                         liveness=SimpleNamespace(alive=reading.hud_liveness.alive),
                         touches={k: touches[k] for k in ("nitro_tap", "nitro_double_tap")},
                         command=SimpleNamespace(nitro_cmd=command.nitro_cmd)))

    def settled(self, track):
        """Only called after a confirmed result and a clean return to the event."""
        if self.tape is None:
            return
        record_drive_feedback(self.io, self.tape, self.report, track)
        self.tape = None
        if self.io.drive_blocked:
            current = review_record(self.root) or {}
            # Never consume or replace a paid BO5 checkpoint from another mode.
            if not current.get("resume"):
                request_review(self.root, self.io.drive_blocked)

    def review(self, blue=None, coins=None):
        """Run before preparing another race. Never navigate on the ordinary path."""
        if self.returning is not None:
            raise Halt("操控复核尚未确认返回原赛事")
        if self.loaded and not self.io.drive_blocked:
            return False
        self.loaded = True
        record = review_record(self.root)
        if not record:
            if self.io.drive_blocked:
                raise Halt("操控复核记录缺失")
            return False
        if self.attempted:
            raise Halt("操控复核后再次无响应，请断开手柄并检查触摸屏智能操作")
        self.attempted = True
        self.io.check()
        first = self.io.read("drive_event_return")
        balance = first.blue, first.coins
        check_page(first, balance)
        if (blue is not None and first.blue != blue) or (coins is not None and first.coins != coins):
            raise Halt("操控复核赛事余额不一致")
        from .gauntlet_daily_fsm import observe_gauntlet_screen
        def classify(sample):
            return observe_gauntlet_screen(sample.words, frame=sample.frame, bgr=True)
        home = navigation_template(self.bundle_root)
        if home is None:
            raise Halt("操控复核缺少主页图标")
        if _home_icon(first.frame, home):
            self.io.wait(.35)
            fresh = self.io.read("drive_event_verify")
            check_page(fresh, balance)
            if not all(_home_icon(s.frame, home) and route(s.frame, s.words, "main", home) == ("home", (1250,30))
                       for s in (first, fresh)):
                raise Halt("操控复核赛事主页入口变化")
            self.io.tap((1250,30), "drive_event_home")
            self.io.wait(1)
            first = None
        hub = reach_hub(self.io, self.root, classify, balance, initial=first)
        _, changed = review_controls(self.io, hub, classify(hub), classify, self.root,
                                     commit=False, source=self.io.drive_source)
        self.returning = balance, changed, record
        return True

    def returned(self, blue, coins):
        """The caller verifies its own event and currency before resuming."""
        if self.returning is None:
            return
        balance, changed, record = self.returning
        if (blue, coins) != balance or review_record(self.root) != record:
            raise Halt("操控复核返回赛事时余额或复核记录变化")
        if record.get("resume"):
            self.io.nitro_unresponsive = self.io.weak_losses = 0
            self.io.drive_blocked = None
        else:
            complete_review(self.io, self.root, record["reason"], changed)
        self.returning = None
