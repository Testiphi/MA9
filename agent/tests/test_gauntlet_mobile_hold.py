"""Single-thread Android hold simulations with a virtual Beijing clock and a memory-only input port."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from gauntlet_replay import word
from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort
from ma9_agent.game_client import CHANNEL_BY_PACKAGE
from ma9_agent.gauntlet_budget import Budget
from ma9_agent.gauntlet_guard import Halt
from ma9_agent.gauntlet_hold import BEIJING
from ma9_agent.gauntlet_mobile_hold import MobileDefenseHold
from ma9_agent.viewport import bind_capture


SUNDAY = datetime(2026, 12, 27, 23, 43, 37, tzinfo=BEIJING)
TIMES = (20123, 21123, 22123, 23123, 24123)
CLIENT, OTHER = tuple(CHANNEL_BY_PACKAGE)[:2]
PREPARE = dict(event="defense_prepare", mode="race", rounds=1)
HOLD = dict(event="defense_hold", mode="race", rounds=1, hold_clock="23:43:37", hold_confirmed=True,
            hold_due=SUNDAY.isoformat())


class Phone:
    """Exercise DailyGuard, the real viewport projection and the port's final delivery veto."""

    def __init__(self, root, *, at=None, opts=None, width=1280, height=720, inset=0):
        self.storage = SimpleNamespace(data_root=root)
        self.week = root / "config/gauntlet-hold/20261227"
        self.wall = at or SUNDAY - timedelta(seconds=10)
        self.tick = 0.
        self.width, self.height, self.inset = width, height, inset
        self.package, self.ready, self.suspended, self.stopped = CLIENT, True, 0., False
        self.taps, self.delays, self.logs, self.rows = [], [], [], []
        self.times, self.blue, self.coins = TIMES, 33000, 9000000
        self.captures, self.tickets = 0, 5
        self.after_sleep = self.before_capture = self.before_delivery = lambda: None
        self.extra, self.overlay, self.moved = [], None, 0
        self.lit = self.ack = self.returned = True
        self.opts = dict(opts if opts is not None else HOLD)
        self.report = dict(event=self.opts.get("event"), mode="race", attempted=False, submitted=False,
                           pending_challenge=False, refreshes=0, ticket_debits=[], completed_challenges=0,
                           prepared_defense=False, reused_defense=True, races=[], qualification_times_ms=list(TIMES),
                           blue_before=self.blue, blue_after=self.blue, coins_before=self.coins, coins_after=self.coins)
        if "hold_clock" in self.opts:
            self.report["hold_clock"] = self.opts["hold_clock"]
        self.port = CallableDevicePort(capture_fn=self.capture, ocr_fn=lambda *_: self.rows,
                                       tap_fn=self.tap, stop_fn=self._stop_fn,
                                       pause_wait_fn=self.check_delivery, map_inputs_to_raw=True,
                                       supports_multitouch=True, safe_inset_left=inset)
        self.context = AndroidContextBridge(self.port)
        self.context.input_ready_fn = lambda: self.ready
        self.context.suspended_seconds_fn = lambda: self.suspended
        self.context.daily_game_port = SimpleNamespace(inspect=lambda: self.package)
        self.hold = MobileDefenseHold(self, self.opts, None, None, clock=lambda: self.wall,
                                      monotonic=lambda: self.tick, sleep=self.sleep)

    def _stop_fn(self):
        return self.stopped

    def _emit_log(self, message):
        self.logs.append(message)

    def advance(self, seconds):
        self.wall += timedelta(seconds=seconds)
        self.tick += seconds

    def sleep(self, seconds):
        self.delays.append(seconds)
        self.advance(seconds)
        self.after_sleep()

    def check_delivery(self):
        if self.report["attempted"] and not self.taps:
            self.before_delivery()
        return self.stopped

    def tap(self, x, y, contact):
        assert (self.week / "submit.json").is_file()
        self.taps.append((x, y, contact, self.wall))
        return self.ack

    def capture(self):
        self.captures += 1
        self.before_capture()
        frame = np.full((self.height, self.width, 3), 32, np.uint8)
        dx, dy = self.width - 1280, self.height - 720
        frame[15:46, 645+dx:676+dx] = (232, 124, 18)
        self.rows = [word(f"{self.blue:,}+", (695+dx, 14, 92, 30)),
                     word(f"{self.coins:,}+", (860+dx, 14, 126, 30)), *self.extra]
        if self.taps and self.returned:
            self.rows.extend((word("对决"), word("防御", (715+dx, 620+dy, 120, 44)),
                              word("挑战", (1020+dx, 620+dy, 120, 44)),
                              word(f"{self.tickets}/5", (910+dx, 70, 72, 28))))
        else:
            if self.lit:
                frame[606+dy:704+dy, 973+dx:1258+dx] = (19, 252, 196)
            self.rows.extend((word("资格赛结果", (80+self.inset, 72, 140, 30)),
                              word("完成资格赛", (1030+dx+self.moved, 636+dy, 172, 40))))
            for i, ms in enumerate(self.times):
                minute, tail = divmod(ms, 60000)
                text = f"{minute:02d}:{tail // 1000:02d}.{tail % 1000:03d}"
                self.rows.append(word(text, (144+234*i+dx//2, 235+dy//2, 140, 30)))
        return bind_capture(frame, overlay=self.overlay)

    def run(self):
        self.hold.preflight()
        self.hold.finish(TIMES, self.report)


class MobileHoldTests(unittest.TestCase):
    def root(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return Path(folder.name)

    def test_only_single_manual_confirmed_hold_can_schedule(self):
        variants = [dict(HOLD, **change) for change in (
            dict(event="ranked"), dict(event="qualifier"), dict(mode="preview"),
            dict(rounds=True), dict(rounds=2), dict(hold_confirmed=1), dict(hold_confirmed=False),
            dict(hold_clock="23:42:59"), dict(hold_clock="23:45:00"), dict(hold_clock="23:43:37 "),
            dict(refresh=True), dict(allow_submit_qualification=True), dict(snipe_submit_now=True),
            dict(run_limit="available"), dict(event="defense_prepare"))]
        variants.extend({k: v for k, v in HOLD.items() if k != key} for key in HOLD)
        for opts in variants:
            with self.subTest(opts=opts), self.assertRaises(Halt):
                Phone(self.root(), opts=opts)

    def test_prepare_saves_scores_without_a_tap_and_cannot_relaunch(self):
        root = self.root()
        phone = Phone(root, opts=PREPARE, at=SUNDAY-timedelta(days=1))
        self.assertIsNone(phone.hold.preflight())
        phone.hold.check_start()
        phone.report.update(prepared_defense=True, reused_defense=False,
                            races=[dict(race_slot=n, verified=True) for n in range(1, 6)])
        phone.hold.finish(TIMES, phone.report)
        self.assertEqual((phone.captures, phone.taps, phone.logs), (2, [], []))
        self.assertFalse(phone.report["attempted"] or phone.report["submitted"])
        self.assertEqual(phone.report["reason"], "qualification_held")
        self.assertNotIn("hold_due", phone.report)
        self.assertEqual([p.name for p in phone.week.iterdir()], ["held.json"])
        data = json.loads((phone.week / "held.json").read_bytes())
        self.assertEqual(data["times_ms"], list(TIMES))
        self.assertNotIn(CLIENT, str(data))
        self.assertFalse({"blue", "coins", "hold_confirmed"} & data.keys())
        new = Phone(root, at=SUNDAY-timedelta(hours=2))
        self.assertEqual(new.hold.preflight(), TIMES)
        with self.assertRaises(Halt):
            new.hold.check_start()
        self.assertFalse(new.taps)

    def test_separate_hold_new_wallet_and_one_verified_foreground_delivery(self):
        root = self.root()
        Phone(root, opts=PREPARE, at=SUNDAY-timedelta(days=1)).run()
        phone = Phone(root, at=SUNDAY-timedelta(seconds=110))
        phone.blue += 8
        phone.coins += 1234
        phone.report.update(blue_before=phone.blue, blue_after=phone.blue, coins_before=phone.coins,
                            coins_after=phone.coins)
        phone.run()
        self.assertEqual(phone.taps, [(1116, 656, 0, SUNDAY)])
        self.assertLessEqual(max(phone.delays), 30.)
        self.assertEqual(phone.captures, 6)
        report = phone.report
        self.assertEqual(report["hold_due"], SUNDAY.isoformat())
        self.assertEqual(report["attempted_at"], SUNDAY.isoformat(timespec="microseconds"))
        self.assertTrue(report["submitted"] and report["attempted"])
        self.assertFalse(report["hold_screen"])
        self.assertEqual((report["screen"], report["receipt"]), ("ranked_lobby", "ranked_lobby"))
        self.assertEqual({p.name for p in phone.week.iterdir()}, {"held.json", "submit.json", "submit.verified"})
        with self.assertRaises(Halt):
            Phone(root).hold.preflight()
        with self.assertRaises(Halt):
            phone.hold.finish(TIMES, phone.report)
        self.assertEqual(len(phone.taps), 1)

    def test_tablet_and_wide_insets_use_the_observed_finish_control(self):
        for w, h, inset in ((1280, 800, 0), (1360, 720, 0), (1440, 720, 0), (1560, 720, 48), (1600, 720, 78)):
            with self.subTest(w=w, h=h):
                phone = Phone(self.root(), width=w, height=h, inset=inset)
                phone.run()
                self.assertEqual(phone.taps, [(1116+w-1280, 656+h-720, 0, SUNDAY)])

    def test_saturday_hold_waits_in_foreground_until_the_pinned_beijing_sunday(self):
        phone = Phone(self.root(), at=SUNDAY-timedelta(days=1))
        phone.run()
        self.assertEqual(phone.taps, [(1116, 656, 0, SUNDAY)])
        self.assertEqual(phone.captures, 6)
        self.assertLessEqual(max(phone.delays), 30.)

    def test_wrong_week_cannot_reuse_or_move_a_retained_scoreboard(self):
        root = self.root()
        original = Phone(root, opts=PREPARE)
        original.run()
        before = (original.week / "held.json").read_bytes()
        next_due = SUNDAY + timedelta(days=7)
        next_at = next_due - timedelta(seconds=30)
        with self.assertRaisesRegex(Halt, "与本周不符"):
            Phone(root, at=next_at)
        new_approval = dict(HOLD, hold_due=next_due.isoformat())
        next_week = Phone(root, at=next_at, opts=new_approval)
        self.assertIsNone(next_week.hold.preflight())
        new = original.week.parent / "20270103"
        new.mkdir()
        (new / "held.json").write_bytes(before)
        with self.assertRaises(Halt):
            Phone(root, at=next_week.wall, opts=new_approval).hold.preflight()
        self.assertFalse(original.taps or next_week.taps)

    def test_only_weekend_and_safe_new_series_lead(self):
        for day in (2, 3, 4, 5, 6, -1):
            phone = Phone(self.root(), at=SUNDAY-timedelta(days=day), opts=PREPARE)
            with self.assertRaises(Halt):
                phone.hold.preflight()
        for seconds, allowed in ((901, True), (900, True), (899, False), (10, False)):
            phone = Phone(self.root(), at=SUNDAY-timedelta(seconds=seconds))
            phone.hold.preflight()
            if allowed:
                phone.hold.check_start()
            else:
                with self.assertRaises(Halt):
                    phone.hold.check_start()
            self.assertFalse(phone.taps)

    def test_custom_beijing_instant_and_strict_cutoff(self):
        for minute, sec, offset, expected in ((43, 0, -3, True), (44, 55, -3, True), (44, 55, 5.1, False),
                                             (43, 37, 4.64, True), (43, 37, 4.641, False), (43, 37, 6, False)):
            due = SUNDAY.replace(minute=minute, second=sec)
            at = (due + timedelta(seconds=offset)).astimezone(timezone(timedelta(hours=9)))
            phone = Phone(self.root(), opts=dict(HOLD, hold_clock=due.strftime("%H:%M:%S"),
                                                hold_due=due.isoformat()), at=at)
            with self.subTest(minute=minute, sec=sec, offset=offset):
                if expected:
                    phone.run()
                    self.assertTrue(phone.report["submitted"])
                    self.assertGreaterEqual(phone.taps[0][-1], due)
                    self.assertLess(phone.taps[0][-1], due.replace(minute=45, second=0))
                    self.assertLessEqual(phone.report["delay_seconds"], 5)
                else:
                    with self.assertRaises(Halt):
                        phone.run()
                    self.assertFalse(phone.taps)

    def test_stale_or_changed_score_or_channel_never_replaces_a_week(self):
        root = self.root()
        first = Phone(root, opts=PREPARE)
        first.run()
        saved = first.week / "held.json"
        before = saved.read_bytes()
        for change in ("scores", "channel", "supplied", "missing", "corrupt"):
            phone = Phone(root)
            if change == "channel":
                phone.package = OTHER
            with self.subTest(change=change), self.assertRaises(Halt):
                phone.hold.preflight()
                if change == "scores":
                    phone.times = TIMES[::-1]
                if change == "missing":
                    saved.unlink()
                if change == "corrupt":
                    saved.write_text("{}", encoding="utf-8")
                phone.hold.finish(TIMES[::-1] if change == "supplied" else TIMES, phone.report)
            self.assertFalse(phone.taps)
            if change in ("missing", "corrupt"):
                saved.write_bytes(before)
            self.assertEqual(saved.read_bytes(), before)

    def test_price_occlusion_and_identity_conflicts_veto_the_last_pair(self):
        for name, change in (
            ("price", dict(extra=[word("购买", (503, 390, 90, 30), .32)])),
            ("prompt", dict(extra=[word("是否确认")])),
            ("other_account", dict(extra=[word("切换账号")])),
            ("extra_time", dict(extra=[word("00:23.510")])),
            ("cost_label", dict(extra=[word("40", (1010, 635, 20, 30))])),
            ("overlay", dict(overlay=(974, 620, 1100, 691))),
            ("dark", dict(lit=False)), ("moved", dict(moved=12)),
            ("zero", dict(times=(*TIMES[:4], 0))), ("changed", dict(times=TIMES[::-1])),
            ("missing", dict(times=TIMES[:4])), ("orientation", dict(width=1600)),
        ):
            phone = Phone(self.root())
            phone.before_capture = lambda: vars(phone).update(change) if phone.captures == 4 else None
            with self.subTest(name=name), self.assertRaises(Halt):
                phone.run()
            self.assertFalse(phone.taps or (phone.week / "submit.json").exists())

    def test_hold_aborts_if_the_foreground_or_clock_changes(self):
        for effect in ("clock", "monotonic", "lost_input", "paused", "channel", "stopped", "revoked", "debit", "record"):
            phone = Phone(self.root(), at=SUNDAY-timedelta(minutes=3))

            def interrupt():
                if phone.delays[-1] <= 1:
                    return
                if effect == "clock":
                    phone.wall += timedelta(seconds=3)
                elif effect == "monotonic":
                    phone.tick -= 60
                elif effect == "lost_input":
                    phone.ready = False
                elif effect == "paused":
                    phone.suspended += 1
                elif effect == "channel":
                    phone.package = OTHER
                elif effect == "stopped":
                    phone.stopped = True
                elif effect == "revoked":
                    phone.opts["hold_confirmed"] = False
                elif effect == "debit":
                    phone.report["pending_challenge"] = True
                else:
                    (phone.week / "held.json").write_text("{}", encoding="utf8")

            phone.after_sleep = interrupt
            with self.subTest(effect=effect), self.assertRaises(Halt):
                phone.run()
            self.assertFalse(phone.taps or (phone.week / "submit.json").exists())

    def test_missing_and_changed_display_counters_do_not_block_a_verified_lobby(self):
        phone = Phone(self.root())
        phone.report.update(blue_before=12345, blue_after=None)
        phone.before_capture = lambda: vars(phone).update(blue=33001, coins=8999999) if phone.captures == 4 else None
        phone.run()
        self.assertEqual(len(phone.taps), 1)
        self.assertTrue(phone.report["submitted"])

    def test_lost_ack_changed_lobby_or_no_return_consumes_the_only_intent(self):
        for fail in ("ack", "lobby", "no_return", "verified_write"):
            phone = Phone(self.root())
            phone.ack, phone.returned = fail != "ack", fail != "no_return"
            write = Budget.write

            def interfere(path, data):
                if fail == "verified_write" and path.name == "submit.verified":
                    raise OSError
                write(path, data)

            def changed():
                if phone.captures == 6:
                    if fail == "lobby":
                        phone.tickets -= 1

            phone.before_capture = changed
            with self.subTest(fail=fail), patch.object(Budget, "write", side_effect=interfere), self.assertRaises(Halt):
                phone.run()
            if fail == "no_return":
                # Unchanged scoreboard inside submission window performs idempotent retries until expiry.
                self.assertGreater(len(phone.taps), 1)
            else:
                self.assertEqual(len(phone.taps), 1)
            self.assertTrue(phone.report["attempted"])
            self.assertFalse(phone.report["submitted"] or (phone.week / "submit.verified").exists())
            with self.assertRaises(Halt):
                Phone(phone.storage.data_root).hold.preflight()

    def test_stop_or_stall_during_intent_flush_or_native_pause_never_sends_late(self):
        for fail in ("stop", "stall", "adjust", "native_pause", "intent_failure", "held_failure"):
            phone = Phone(self.root())
            write = Budget.write

            def interfere(path, data):
                if (fail, path.name) in (("intent_failure", "submit.json"), ("held_failure", "held.json")):
                    raise OSError
                write(path, data)
                if path.name != "submit.json":
                    return
                if fail == "stop":
                    phone.stopped = True
                elif fail == "stall":
                    phone.advance(5.001)
                elif fail == "adjust":
                    phone.wall -= timedelta(seconds=1)
                elif fail == "native_pause":
                    phone.before_delivery = lambda: phone.advance(6)

            with self.subTest(fail=fail), patch.object(Budget, "write", side_effect=interfere), self.assertRaises(Halt):
                phone.run()
            self.assertFalse(phone.taps or phone.report["submitted"])

    def test_competing_lost_or_changed_intent_is_not_permission(self):
        for fail in ("race", "lost", "changed", "held", "channel", "verified"):
            phone = Phone(self.root())
            write = Budget.write

            def interfere(path, data):
                if path.name != "submit.json":
                    return write(path, data)
                if fail == "lost":
                    return
                if fail == "race":
                    write(path, {"prior": True})
                write(path, data)
                if fail == "changed":
                    path.write_text("{}", encoding="utf-8")
                if fail == "held":
                    (path.parent / "held.json").write_text("{}", encoding="utf-8")
                if fail == "verified":
                    write(path.with_suffix(".verified"), data)
                if fail == "channel":
                    phone.package = OTHER

            with self.subTest(fail=fail), patch.object(Budget, "write", side_effect=interfere), self.assertRaises(Halt):
                phone.run()
            self.assertFalse(phone.taps or phone.report["submitted"])

    def test_accessibility_alone_can_submit_with_verified_foreground_and_fresh_frames(self):
        phone = Phone(self.root())
        phone.port._supports_multitouch = False
        phone.run()
        self.assertTrue(phone.report["submitted"])
        self.assertEqual(phone.report["receipt"], "ranked_lobby")
        self.assertEqual(len(phone.taps), 1)

    def test_missing_foreground_or_input_and_reused_frame_do_not_authorize(self):
        for fail in ("package", "port", "ready", "same_frame"):
            phone = Phone(self.root())
            if fail == "package":
                phone.package = ""
            elif fail == "port":
                del phone.context.daily_game_port
            elif fail == "ready":
                phone.ready = False
            else:
                frame = phone.capture()
                phone.port._capture_fn = lambda: frame
            with self.subTest(fail=fail), self.assertRaises(Halt):
                phone.run()
            self.assertFalse(phone.taps)

    def test_partial_or_pending_series_never_enters_the_wait(self):
        for mutation in (dict(pending_challenge=True), dict(ticket_debits=[[5, 4]]),
                         dict(refreshes=1), dict(event="ranked"),
                         dict(mode="preview"), dict(hold_clock="23:44:00"), dict(prepared_defense=True),
                         dict(reused_defense=False), dict(races=[{}]), dict(qualification_times_ms=TIMES[::-1])):
            phone = Phone(self.root())
            phone.report.update(mutation)
            with self.subTest(mutation=mutation), self.assertRaises(Halt):
                phone.run()
            self.assertFalse(phone.taps or phone.logs)

    def test_five_completed_races_require_five_verified_slots_and_a_start_check(self):
        for fail in ("no_check", "slot", "unverified", "missing"):
            phone = Phone(self.root(), at=SUNDAY-timedelta(hours=1))
            phone.hold.preflight()
            races = [dict(race_slot=n, verified=True) for n in range(1, 6)]
            if fail != "no_check":
                phone.hold.check_start()
            if fail == "unverified":
                races[3]["verified"] = False
            if fail == "slot":
                races[0]["race_slot"] = True
            if fail == "missing":
                races.pop()
            phone.report.update(prepared_defense=True, reused_defense=False, races=races)
            with self.subTest(fail=fail), self.assertRaises(Halt):
                phone.hold.finish(TIMES, phone.report)
            self.assertFalse(phone.taps or phone.logs)
