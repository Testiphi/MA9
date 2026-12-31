"""Vehicle exclusions from the Android car list through the classic picker."""
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ma9_agent import mp_car_selection as picker
from ma9_agent.car_slots import slot_order
from ma9_agent.engine.classic_selection import build_classic_strategy_and_ranks, choose_classic_car
from ma9_agent.engine.mp_flow import Choice
from ma9_agent.models import League
from ma9_agent.mp_card_screen import MPCardVisual
from ma9_agent.mp_car_exclusions import CarExclusions
from test_mp_runtime import _FakeContext, _FakeController, _make_detail_frame, _make_list_frame


TIER = League.PLATINUM
DISABLED = "PAGANI IMOLA"
ALLOWED = "MCLAREN SENNA"
RANKS = [(DISABLED, 4564, 6), (ALLOWED, 4407, 6)]
DISABLE = {"disabled_by_league": {TIER.label: ["IMOLA"]}}


def card(name, score, x, priority=None):
    return MPCardVisual(
        0, (x - 40, 195, 450, 227), True, "HAS_OIL", 1000, True, False, 6, 6,
        score, (x, 300), vehicle_title=name, priority_index=priority,
    )


class ClassicCarExclusionTests(unittest.TestCase):
    def picker(self, config, *, cards, actual=ALLOWED, ordered=False, slot=False, weak=False,
               after_touchdrive=None):
        frame = _make_list_frame(TIER)
        detail_frame = _make_detail_frame(play_lit=True, td_on=True)
        opened = []
        detail = SimpleNamespace(
            playable=True, fuel_cur=7, fuel_max=7, touchdrive_on=after_touchdrive is None,
            blocked_by_star_up_or_unlock=False,
            blocked_reason=None, to_dict=lambda: {"playable": True, "fuel_cur": 7, "fuel_max": 7},
        )
        perf = {"model": actual, "rating": 4350, "max_rank": dict((name, rank) for name, rank, _ in RANKS)[actual],
                "reason": "below_rank_floor" if weak else None}
        state = {"frame": frame}

        def action(kind, *args):
            if kind == "click" and args[1] == 300:
                opened.append(args)
                state["frame"] = detail_frame
            elif kind == "click":
                state["frame"] = frame

        ctrl = _FakeController(on_action=action)
        ctx = _FakeContext(ctrl)
        with ExitStack() as stack:
            mock = lambda name, **kw: stack.enter_context(patch.object(picker, name, **kw))
            scans = mock("scan_mp_viewport", return_value={"cards": cards, "dividers": []})
            mock("anchor_league_right_end", return_value={"anchored": True, "via_next_tab": False})
            mock("_wait_list_settled", return_value=frame)
            mock("_grid_swipe", return_value=True)
            mock("poll_classic_detail", return_value=(detail_frame, [], detail, False))
            mock("verify_classic_detail_identity", return_value=(detail_frame, [], actual, 4350, perf, None))
            if after_touchdrive is not None:
                mock("ensure_touchdrive_on_detail", return_value=detail)
                mock("read_detail_roi_words", return_value=[
                    {"text": name, "confidence": .99, "box": [172, 105 + index * 28, 100, 24]}
                    for index, name in enumerate(after_touchdrive.split(" ", 1))
                ])
            if slot:
                trace = [{"shifts": [], "direction": "forward"}]
                navigator = SimpleNamespace(frame=frame, trace=trace, seek=lambda *_a, **_k: cards[0])
                stack.enter_context(patch("ma9_agent.mp_slot_search.SlotNavigator", return_value=navigator))
                mock("_same_ordered_card", return_value=True)
                stack.enter_context(patch("ma9_agent.car_slots.stationary_with_wallet", return_value=True))
            out = picker.select_mp_car_smart(
                ctx, TIER, rank_catalog=RANKS, ensure_owned_filter=slot,
                max_pages_per_league=1, auto_enable_td=after_touchdrive is not None,
                selection_strategy={"allow_lower_league_fallback": False, "cross_page_priority": ordered, **config},
                capture_fn=lambda _: state["frame"], ocr_fn=lambda *_: [], sleep=lambda _: None,
            )
        return out, opened, scans

    def test_first_viewport_skips_disabled_even_when_it_has_higher_rating(self):
        cards = [card(DISABLED, 4560, 250), card(ALLOWED, 4400, 750)]
        result, opened, _ = self.picker(DISABLE, cards=cards)
        self.assertEqual(result["status"], "selected_ready")
        self.assertEqual(opened, [(750, 300)])
        unchanged, opened, _ = self.picker({}, cards=cards, actual=DISABLED)
        self.assertEqual(unchanged["status"], "selected_ready")
        self.assertEqual(opened, [(250, 300)])

    def test_priority_list_omits_banned_car_before_scanning(self):
        config = {**DISABLE, "leagues": {TIER.label: [DISABLED, ALLOWED]}}
        result, opened, scans = self.picker(config, cards=[card(ALLOWED, 4400, 750, 0)], ordered=True)
        self.assertEqual(result["status"], "selected_ready")
        self.assertEqual(opened, [(750, 300)])
        priorities = [c.kwargs["league_priorities"] for c in scans.call_args_list if "league_priorities" in c.kwargs]
        self.assertIn([ALLOWED], priorities)
        self.assertTrue(all(DISABLED not in (names or []) for names in priorities))

    def test_explicit_slot_skips_named_disabled_vehicle_without_opening(self):
        config = {**DISABLE, "_car_slots": {TIER.label: slot_order("1")}}
        result, opened, _ = self.picker(config, cards=[card(DISABLED, 4560, 250)], slot=True)
        self.assertEqual(result["status"], "no_playable_car_found")
        self.assertEqual(opened, [])

    def test_detail_advertising_another_model_cannot_bypass_explicit_slot(self):
        config = {**DISABLE, "_car_slots": {TIER.label: slot_order("1")}}
        result, _, _ = self.picker(config, actual=DISABLED, cards=[card("", 4350, 250)], slot=True)
        self.assertNotEqual(result["status"], "selected_ready")
        self.assertFalse(result["starts_race"])

    def test_touchdrive_change_rechecks_the_final_detail_before_claiming_ready(self):
        result, opened, _ = self.picker(
            DISABLE, cards=[card(ALLOWED, 4400, 750)], after_touchdrive=DISABLED,
        )
        self.assertEqual(result["status"], "car_disabled")
        self.assertEqual(opened, [(750, 300)])
        self.assertFalse(result["starts_race"])

    def test_rank_fallback_pool_never_opens_a_disabled_below_threshold_card(self):
        config = {**DISABLE, "_stock_ranks": {DISABLED: 1900}, "zero_swipe_fast_reuse": False}
        result, opened, _ = self.picker(config, cards=[card(DISABLED, 4000, 250)], actual=DISABLED, weak=True)
        self.assertEqual(result["status"], "no_playable_car_found")
        self.assertEqual(opened, [])

    def test_policy_keeps_player_exclusions_in_lower_tiers_and_preserves_similar_models(self):
        excluded = CarExclusions(
            {"disabled_by_league": {TIER.label: ["DODGE VIPER GTS"], League.BRONZE.label: ["E1400"]}},
            TIER.label, [("DODGE VIPER GTS", 3000, 5), ("DODGE VIPER GTS ACR", 4000, 6)],
        )
        self.assertTrue(excluded.excludes(League.BRONZE.label, "DODGE VIPER GTS"))
        self.assertTrue(excluded.excludes(League.BRONZE.label, "FORD MUSTANG MACH-E1400"))
        self.assertFalse(excluded.excludes(TIER.label, "DODGE VIPER GTS ACR"))
        self.assertFalse(excluded.excludes(TIER.label, "FORD MUSTANG MACH-E1400"))
        variants = [("DODGE VIPER GTS", 3000, 5), ("DODGE VIPER GTS ACR", 4000, 6)]
        self.assertEqual(excluded.slot_catalog(TIER.label, variants), [variants[1]])

    def test_android_private_data_config_overrides_bundle_for_the_classic_host(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle, files = root / "no_backup/ma9_bundle", root / "files/ma9_data"
            assets, writable = bundle / "data/sources", files / "config"
            assets.mkdir(parents=True)
            writable.mkdir(parents=True)
            (assets / "cn_max_rank_catalog.csv").write_text(
                "title,rank_base,score,stars_symbol\nMCLAREN SENNA,1900,4407,★★★★★\n", encoding="utf-8",
            )
            (assets / "mp_car_selection_strategy.json").write_text(
                json.dumps({"leagues": {TIER.label: [DISABLED]}}), encoding="utf-8",
            )
            (writable / "mp_car_selection_strategy.json").write_text(
                json.dumps({"schema_version": 1, "leagues": {TIER.label: [ALLOWED]}, **DISABLE}), encoding="utf-8",
            )
            host = SimpleNamespace(root=bundle, data_root=files, context=SimpleNamespace())
            strategy, ranks = build_classic_strategy_and_ranks(host, None, {})
        self.assertEqual(strategy["leagues"][TIER.label], [ALLOWED])
        self.assertEqual(strategy["disabled_by_league"], {TIER.label: ("IMOLA",)})
        self.assertEqual(ranks[0][0], ALLOWED)

    def test_classic_host_rejects_a_banned_detail_before_chosen(self):
        host = SimpleNamespace(
            context=object(), capture=lambda *_: None, read_area=lambda *_: [], read_roi_batch=None,
            clock=SimpleNamespace(sleep=lambda *_: None),
        )
        found = dict(status="selected_ready", league=TIER.label, initial_detail_title=DISABLED,
                     performance={"model": DISABLED, "rating": 4500})
        with patch.object(picker, "select_mp_car_smart", return_value=found):
            result, error = choose_classic_car(host, TIER.label, strategy=DISABLE, ranks=RANKS, options={})
        self.assertEqual(result.choice, Choice.UNSURE)
        self.assertEqual(error["raw"]["status"], "car_disabled")


if __name__ == "__main__":
    unittest.main()
