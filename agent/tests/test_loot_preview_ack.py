"""A successful Android input acknowledgement does not imply that the artwork was selected."""
from unittest import TestCase

from engine_kit import Rig, Screen, spec
from test_loot_fast_path import CATALOG
from ma9_agent.engine.loot_flow import LootJob


CARD = "每日车辆战利品#战利品卡片"
ENTRY = "进入#战利品入口"


class PreviewAckTests(TestCase):
    def play(self, after, second=True):
        def screen():
            if not rig.taps:
                return Screen("daily_gallery", {"nav_node": "daily.gallery"}, (CARD,))
            return after(rig)

        pages = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in CATALOG.pages.values()]
        rig = Rig(pages, screen)
        self.addCleanup(rig.close)
        self.times = []
        def tap(x, y):
            self.times.append(rig.clock.monotonic())
            return second if len(rig.taps) == 2 else True
        rig.tap = tap
        result = LootJob(rig.gateway, rig.clock, object(), preview=True, journal=rig.journal).run()
        self.assertFalse(rig.ledger.entries)
        return rig.taps, result.result

    def test_first_tap_ignored_then_entry_appears(self):
        def transition(rig):
            if ENTRY in rig.taps:
                return Screen("loot_hub", {"cost_unconfirmed": True})
            return Screen("daily_gallery", {"nav_node": "daily.gallery"}, (CARD,) if len(rig.taps) < 2 else (ENTRY,))
        taps, reason = self.play(transition)
        self.assertEqual(reason, "loot_ticket_not_free")
        self.assertEqual(taps, [CARD, CARD, ENTRY])
        self.assertGreaterEqual(self.times[1] - self.times[0], 3)

    def test_stalled_entry_has_its_own_input_limit(self):
        taps, reason = self.play(lambda r: Screen("daily_gallery", {}, (ENTRY,)))
        self.assertEqual((taps, reason), ([CARD, ENTRY, ENTRY], "loot_entry_unconfirmed"))

    def test_retry_bounded_for_sent_and_uncertain(self):
        for second in (True, False):
            taps, reason = self.play(lambda r: Screen("daily_gallery", {"nav_node": "daily.gallery"}, (CARD,)), second)
            self.assertEqual((taps, reason), ([CARD, CARD], "loot_selection_unconfirmed"))

    def test_selected_moved_or_priced_card_is_not_retried(self):
        for screen in (Screen("daily_gallery", {"loot_selected": True}, (CARD,)),
                       Screen("daily_gallery", {}, ("返回", "其他", CARD)),
                       Screen("daily_gallery", {}, (CARD,), ("购买",)),
                       Screen("daily_gallery")):
            self.assertEqual(self.play(lambda r: screen)[0], [CARD])
