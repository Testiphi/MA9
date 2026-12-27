"""Use real append-only ledgers and the normal gateway for interrupted Android sessions."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from engine_kit import VirtualClock
from ma9_agent.engine import ledger as L
from ma9_agent.engine.evidence import Control, PageCatalog, PageRead, PageSpec
from ma9_agent.engine.gateway import Gateway, Observer
from ma9_agent.engine.host import Host
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.reentry import resume_at_menu


class ReentryTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.path = self.data/"debug/engine/starts.jsonl"
        self.clock = VirtualClock()
        self.taps = []

    def interrupted(self, phase=L.PRESSED):
        ledger = L.StartLedger(self.path, self.clock.wall)
        permit = ledger.reserve("daily.loot", price=0, before=(30, 500), session="original")
        ledger.arm(permit)
        if phase != L.ARMED:
            ledger.advance(L.PRESSED)
        if phase in (L.ENTERED, L.FINISHED):
            ledger.advance(L.ENTERED)
        if phase in (L.FINISHED, L.UNRESOLVED):
            ledger.advance(phase)
        return ledger

    def host(self, *pages):
        names = list(pages)
        def capture():
            page = names.pop(0) if len(names) > 1 else names[0]
            return np.full((720, 1280, 3), pages.index(page)+24, np.uint8)

        def inspect(obs, page):
            if page != pages[int(obs.frame[0, 0, 0])-24]:
                return None
            targets = {"继续": Control("继续", (1060, 650)), "错失机会": Control("错失机会", (480, 650)),
                       "发车": Control("开始", (1100, 660)), "返回": Control("返回", (40, 30)),
                       "主页": Control("主页", (1250, 30))}
            return PageRead((page,), {}, targets)
        specs = tuple(PageSpec(k, lambda obs, k=k: inspect(obs, k), hazard=k == "purchase")
                      for k in set(pages) if k != "unknown")
        ledger = L.StartLedger(self.path, self.clock.wall)
        observer = Observer(capture, lambda _: [], PageCatalog(specs), self.clock, lambda: False)
        gateway = Gateway(observer, lambda x, y: self.taps.append((x, y)) or True, ledger)
        return NS(context=NS(), clock=self.clock, data_root=self.data, gateway=gateway, observer=observer,
                  ledger=ledger, journal=Mock())

    def test_preview_never_opens_even_an_unreadable_production_ledger(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b"damaged\n")
        with patch.object(L.StartLedger, "_load", side_effect=AssertionError("opened ledger")):
            ctx = NS(tasker=NS(stopping=False, controller=None))
            host = Host(ctx, self.data, preview=True, modes=("daily.loot",))
            self.assertFalse(host.ledger.in_flight)
            with self.assertRaises(L.StartWithheld):
                host.ledger.reserve("daily.loot")
        self.assertEqual(self.path.read_bytes(), b"damaged\n")

    def test_reentered_menu_archives_once_without_credit_and_allows_a_new_permit(self):
        for phase, page in zip((L.ARMED, L.PRESSED, L.ENTERED, L.FINISHED, L.UNRESOLVED),
                               ("home", "menu", "loot_garage", "loot_hub", "daily_gallery")):
            ledger = self.interrupted(phase)
            with self.assertRaises(L.StartBlocked):
                ledger.archive_interruption(ledger.current, page=page)
            before = self.path.read_bytes()
            session = self.host(page)
            self.assertTrue(resume_at_menu(session))
            self.assertFalse(resume_at_menu(session))
            self.assertEqual(self.taps, [])
            self.assertTrue(self.path.read_bytes().startswith(before))
            reopened = L.StartLedger(self.path, self.clock.wall)
            old = reopened.last("daily.loot")
            self.assertEqual((old.phase, old.facts["was"], old.facts["reason"]),
                             (L.UNCREDITED, phase, "user_session_reentered"))
            self.assertFalse(reopened.income())
            self.assertEqual(reopened.used(), old.id)
            reopened.reserve("daily.loot")
            reopened.cancel_unarmed("test")
            self.path = self.data / (phase+".jsonl")

    def test_settlement_only_continues_through_the_earned_pages(self):
        self.interrupted(L.FINISHED)
        session = self.host("solo_result", "rewards", "triple_offer", "receipt", "loot_hub")
        self.assertTrue(resume_at_menu(session))
        self.assertEqual(self.taps, [(1060, 650), (1060, 650), (480, 650), (1060, 650)])
        self.assertFalse(session.ledger.in_flight)
        self.assertEqual(session.ledger.used(), 1)

    def test_unknown_active_change_modal_and_pending_spend_keep_original_entry(self):
        self.interrupted()
        original = self.path.read_bytes()
        for pages in (("race",), ("loading",), ("menu", "race"), ("matching",), ("purchase",),
                      ("unknown",), ("detail", "loading"), ("pause",)):
            with self.subTest(pages=pages), self.assertRaises(L.StartBlocked):
                resume_at_menu(self.host(*pages))
        with patch("ma9_agent.engine.reentry.pending_event_refill", return_value=True), self.assertRaises(L.StartBlocked):
            resume_at_menu(self.host("home"))
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(self.taps)

    def test_tool_and_automatic_detail_archive_without_pressing_start_or_claim(self):
        for page, manual in (("home", True), ("unknown", True), ("profile", True), ("detail", True),
                             ("rewards", True), ("detail", False)):
            with self.subTest(page=page, manual=manual):
                self.path = self.data / f"{page}-{manual}.jsonl"
                self.interrupted(L.UNRESOLVED)
                host = self.host(page)
                if page == "profile":
                    host.observer._recognize = lambda _: [dict(text="账号登录", box=[82, 91, 152, 30], confidence=.99)]
                self.assertTrue(resume_at_menu(host, manual=manual))
                self.assertEqual(host.observer.full_ocr_calls, 2)
                self.assertFalse(self.taps)
                entry = host.ledger.entries[1]
                self.assertEqual((entry.phase, entry.facts["return_page"]), (L.UNCREDITED, page))
                self.assertFalse(entry.facts["credited"])

    def test_tool_refuses_active_frames_pending_refill_and_the_current_session(self):
        current = self.interrupted(L.ENTERED)
        original = self.path.read_bytes()
        for name in ("race", "matching", "loading", "pause"):
            with self.subTest(name=name), self.assertRaises(L.StartBlocked):
                resume_at_menu(self.host("unknown", name), manual=True)
        for protection in ("pending", "started", "current", "hud", "movement"):
            host = self.host("unknown")
            if protection == "started":
                host.context.event_start_attempted = True
            if protection == "current":
                host.ledger = current
            if protection == "movement":
                host.observer._capture = lambda: np.full((720, 1280, 3), 30+160*(host.observer.seq%2), np.uint8)
            with self.subTest(protection=protection), self.assertRaises(L.StartBlocked), \
                    patch("ma9_agent.engine.reentry.pending_event_refill", return_value=protection == "pending"), \
                    patch("ma9_agent.engine.reentry._hud", return_value=protection == "hud"):
                resume_at_menu(host, manual=True)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(self.taps)

    def test_cross_mode_reentry_reads_cup_page_then_restores_loot_catalog(self):
        from test_engine_daily_cups_and_host import _cup_hub_frame, screen, ROOT

        self.interrupted(L.ENTERED)
        _, c1, c2, c3 = screen.ROTATIONS[0][0]
        goals = (screen.Goal(c1, 0, 1, 155), screen.Goal(c2, 0, 2, 75), screen.Goal(c3, 1, 1, 60))
        frame, rows = _cup_hub_frame(screen.GRADES[0], goals, tickets="7/10+")
        host = self.host("unknown")
        host.root, host.registry = ROOT, DEFAULT_REGISTRY
        host.read_line = host.read_part = None
        host.observer._capture, host.observer._recognize = lambda: frame.copy(), lambda _: rows
        original = host.observer.catalog = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)
        self.assertNotIn("daily_cups_hub", original.pages)
        self.assertTrue(resume_at_menu(host))
        self.assertEqual(host.ledger.entries[1].facts["return_page"], "daily_cups_hub")
        self.assertIs(host.observer.catalog, original)
        self.assertFalse(self.taps)
