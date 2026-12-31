"""Unit and synthetic integration tests for multi-column Trial picker and Huawei restart."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import unittest

import numpy as np

from ma9_agent import game_client as game
from ma9_agent.engine.car_picker import (
    CarCandidate,
    PolicyAction,
    ScanSummary,
    TrialCarPolicy,
    TrialCardReader,
    detect_trial_cards,
    detect_trial_dividers,
    is_regulated_ribbon,
    is_trial_garage_frame,
    is_trial_left_origin,
    is_trial_right_tail,
    read_trial_top_tabs,
    trial_swipe_points,
)
from ma9_agent.engine.car_picker.card_reader import _card_warning_ribbon
from ma9_agent.engine.car_picker.hunt_picker import _best_playable
from ma9_agent.engine.evidence import Evidence, Observation, PageCatalog
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.viewport import layout_of_frame

ROOT = Path(__file__).resolve().parents[2]


def _word(text: str, x: int, y: int, bw: int = 64, bh: int = 20, conf: float = 0.98) -> dict:
    return {"text": text, "box": [x, y, bw, bh], "confidence": conf}


def _paint_trial_frame(
    *,
    height: int = 720,
    active_tab: int | None = 0,
    cards: tuple[tuple[int, int, int, int, str], ...] = (),
    dividers: tuple[tuple[int, str], ...] = (),
) -> tuple[np.ndarray, list[dict]]:
    """Synthesize a clean 16:9 or Y700 16:10 Trial garage frame without real screenshots."""
    frame = np.full((height, 1280, 3), (45, 22, 12), dtype=np.uint8)
    layout = layout_of_frame(frame)
    dy = layout.extra_height // 2
    # Back arrow top-left
    frame[:48, :58] = 255
    for px, py in ((32, 28), (42, 16), (42, 40)):
        frame[py:py + 4, px:px + 4] = 0
    # Top 5 shield tabs
    for idx, ref_x in enumerate((784, 839, 894, 949, 1004)):
        cx = round(layout.x_to_canvas(ref_x, "center"))
        frame[90:118, cx - 10:cx + 10] = (140, 140, 190)
        if active_tab == idx:
            frame[132:136, cx - 20:cx + 20] = (110, 20, 230)
    rows = [
        _word("车辆选择", 100, 82, 110, 32),
        _word("117,893+", 700, 18, 95, 26),
        _word("19,118+", 880, 18, 90, 26),
    ]
    frame[18:43, 648:673] = (240, 128, 20)

    for x, y, w, h, kind in cards:
        # Card body + crisp white border (visible to both 720p and tall edge detectors)
        frame[y:y + h, x:x + w] = (55, 165, 215)
        frame[y:y + 2, x:x + w] = 245
        frame[y + h - 2:y + h, x:x + w] = 245
        frame[y:y + h, x:x + 2] = 245
        frame[y:y + h, x + w - 2:x + w] = 245
        s = h / 227.0
        ry0, ry1 = y + round(3 * s), y + round(25 * s)
        rx0, rx1 = x + round(8 * s), x + round(191 * s)
        if kind == "regulated":
            frame[ry0:ry1, rx0:rx1] = (36, 121, 222)  # Orange '规定车辆' ribbon
        elif kind == "warning":
            frame[ry0:ry1, rx0:rx1] = (18, 220, 235)  # Yellow/lime warning ribbon
        # Green fuel badge bottom-left
        fy0, fy1 = y + round(190 * s), y + round(214 * s)
        fx0, fx1 = x + round(12 * s), x + round(80 * s)
        frame[fy0:fy1, fx0:fx1] = (30, 230, 165)

    for cx, label in dividers:
        # Vertical dotted line above and below shield
        for dot_y in range(225 + dy, 355 + dy, 20):
            frame[dot_y:dot_y + 4, cx - 2:cx + 2] = 235
        for dot_y in range(505 + dy, 635 + dy, 20):
            frame[dot_y:dot_y + 4, cx - 2:cx + 2] = 235
        if label:
            rows.append(_word(label, cx - 22, 396 + dy, 44, 22))
    return frame, rows


class TrialPolicyPureTests(unittest.TestCase):
    def test_recheck_rejects_same_position_replacement_and_changed_detail(self):
        from dataclasses import replace
        from ma9_agent.engine.evidence import Car
        policy = TrialCarPolicy("菜鸟", allow_weak=False)
        chosen = self._cand("A", 3800, 4000, "小白", fuel=3)
        self.assertTrue(policy.matches_recheck(chosen, replace(chosen, fuel=4)))
        for change in (dict(vehicle_id="B"), dict(tier="职业"), dict(fuel=2), dict(score=3500),
                       dict(regulated=False), dict(uncertain=True)):
            self.assertFalse(policy.matches_recheck(chosen, replace(chosen, **change)))
        for score, tank, fuel in ((None, 4, 3), (3500, 4, 3), (3800, 6, 3), (3800, 4, 2)):
            self.assertIsNone(policy.detail_facts(chosen, Car(None, score, tank, fuel)))
        self.assertIsNotNone(policy.detail_facts(chosen, Car(None, 3800, 4, 3)))

    def test_real_survey_proofs_are_required_before_switching_to_loot(self):
        from dataclasses import replace
        from ma9_agent.basic_cycle import confirmed_trial_selection_skip
        from ma9_agent.engine.bridge import BridgeSummary
        from ma9_agent.engine.campaign import Report
        from ma9_agent.engine.cycle_bridge import format_android_mp_result
        from ma9_agent.engine.trial_selection import _trial_availability

        dry = replace(self._cand("A", 3800, 4000, "小白", fuel=0, playable=False), reason="no_fuel")
        weak = replace(self._cand("B", 3600, 4000, "小白"), reason="ready")
        full = replace(weak, score=4000)
        scan = ScanSummary(1, False, True, True, 0, candidates_seen=(dry,))
        result = SimpleNamespace(summary=scan, reason="event_no_available_car")
        for pages, reason, wait in (([(dry,), (dry,)], "event_no_available_car", True),
                                    ([(dry,), (weak,)], "event_no_recommended_car", False)):
            result.reason = reason
            verdict = _trial_availability("小白", result, pages)
            self.assertEqual((verdict.wait_eligible, verdict.switch_item_eligible, verdict.stop_for_review),
                             (wait, True, False))
            summary = BridgeSummary(True, "skipped", "empty", 0, 0, 0, Report("finished", "", {}, {}),
                                    facts=dict(lobby={"milestone": 82}, phase=reason, availability=verdict.to_dict()))
            outcome = format_android_mp_result(SimpleNamespace(), "trial", "多人中", live=True, started=0.,
                                               summary=summary, port_error={}, cycle=None, pilot=None,
                                               evidence_fn=None, result_cls=lambda *args: args)
            self.assertEqual(outcome[2], "skipped")
            self.assertTrue(confirmed_trial_selection_skip(outcome[-1]))
            self.assertEqual(outcome[-1]["milestone"], 82)
        result.reason = "event_no_available_car"
        for pages in ([], [(dry,)], [(dry,), ()], [(dry,), (full,)], [(dry,), (replace(dry, capacity=0),)],
                      [(dry,), (replace(dry, uncertain=True),)], [(dry,), (replace(dry, score=3900),)]):
            self.assertTrue(_trial_availability("小白", result, pages).stop_for_review)
        self.assertTrue(_trial_availability("未排名", result, [(dry,), (dry,)]).wait_eligible)
        self.assertTrue(_trial_availability("未知", result, [(dry,), (dry,)]).stop_for_review)
        result.summary = replace(scan, swept_to_end=False)
        self.assertTrue(_trial_availability("小白", result, [(dry,), (dry,)]).switch_item_eligible)
        result.summary = replace(result.summary, at_right_edge=False)
        self.assertTrue(_trial_availability("小白", result, [(dry,), (dry,)]).stop_for_review)

    def _cand(self, vid: str, score: int, max_score: int, tier: str, fuel: int = 4, *,
              playable: bool = True, uncertain: bool = False, regulated: bool = True) -> CarCandidate:
        return CarCandidate(
            vid, vid, score, max_score, fuel, 4, None, 6, (300, 320), (150, 195, 454, 227),
            playable=playable, uncertain=uncertain, tier=tier, regulated=regulated,
        )

    def test_surveys_unlocked_tiers_picks_highest_and_rewinds_when_needed(self):
        policy = TrialCarPolicy(player_league="菜鸟", allow_weak=True)
        c_tushek = self._cand("tushek", 4782, 4782, "小白", fuel=4)
        c_icona = self._cand("icona", 4868, 4868, "小白", fuel=4)
        c_venom_dry = self._cand("venom", 4963, 4963, "菜鸟", fuel=0, playable=False)
        c_pro_locked = self._cand("pro_car", 5100, 5100, "职业", fuel=4, playable=False)

        # Viewport 0 (小白 2 cols, not yet swept) -> SCROLL_NEXT
        s0 = ScanSummary(0, True, False, False, 0, candidates_seen=(c_tushek, c_icona))
        self.assertEqual(policy.decide((c_tushek, c_icona), s0)[0], PolicyAction.SCROLL_NEXT)

        # Viewport 1 hits locked 职业 divider while 菜鸟 Venom is empty -> rewinds left to Icona (4868)
        s1 = ScanSummary(1, False, False, True, 0, candidates_seen=(c_tushek, c_icona, c_venom_dry, c_pro_locked),
                         locked_tier_reached=True)
        act, target, reason = policy.decide((c_venom_dry, c_pro_locked), s1)
        self.assertEqual((act, target), (PolicyAction.SCROLL_PREV, None))
        self.assertIn("icona", reason)

        # Back on Viewport 0 with survey complete -> picks Icona (4868 > 4782)
        s2 = ScanSummary(2, True, False, True, 0, candidates_seen=(c_tushek, c_icona, c_venom_dry),
                         locked_tier_reached=True)
        act2, target2, _ = policy.decide((c_tushek, c_icona), s2)
        self.assertEqual((act2, target2), (PolicyAction.PICK, c_icona))

    def test_unranked_maps_to_novice_and_strict_empty_and_weak_rules(self):
        p_unranked = TrialCarPolicy(player_league="未排名", allow_weak=False)
        self.assertEqual(p_unranked.max_tier_idx, 0)
        weak_car = self._cand("weak", 3500, 4800, "小白", fuel=4)
        higher_car = self._cand("higher", 4963, 4963, "菜鸟", fuel=4)
        self.assertFalse(p_unranked.is_eligible(weak_car))
        self.assertFalse(p_unranked.is_eligible(higher_car))

        # Swept with 0 uncertain and only weak car -> EMPTY('event_no_recommended_car')
        s_end = ScanSummary(1, True, True, True, 0, candidates_seen=(weak_car,))
        self.assertEqual(p_unranked.decide((weak_car,), s_end), (PolicyAction.EMPTY, None, "event_no_recommended_car"))

        # Unresolved candidates prevent an empty verdict.
        s_unc = ScanSummary(1, True, True, True, 1, candidates_seen=())
        self.assertEqual(p_unranked.decide((), s_unc)[0], PolicyAction.UNSURE)


class TrialVisionAndLayoutTests(unittest.TestCase):
    def test_multi_column_empty_bottom_regulated_ribbon_and_divider_binding(self):
        # Model IMG 1: 2 columns (3 cards, bottom-right empty) under 小白 + trailing 菜鸟 divider.
        cards_1 = (
            (213, 199, 453, 227, "regulated"),
            (213, 432, 453, 227, "regulated"),
            (676, 199, 453, 227, "regulated"),
        )
        f1, r1 = _paint_trial_frame(height=720, active_tab=0, cards=cards_1, dividers=((143, "小白"), (1197, "菜鸟")))
        r1.extend([
            _word("规定车辆", 280, 204), _word("4,782", 240, 238), _word("4/4", 245, 388),
            _word("TUSHEK", 525, 332), _word("TS 900 RACER PRO", 525, 350, 120),
            _word("规定车辆", 280, 437), _word("4,821", 240, 471), _word("4/4", 245, 621),
            _word("BUGATTI", 525, 565), _word("CHIRON PUR SPORT", 525, 583, 125),
            _word("规定车辆", 743, 204), _word("4,868", 703, 238), _word("4/4", 708, 388),
            _word("ICONA", 988, 332), _word("VULCANO SPYDER", 988, 350, 118),
        ])
        ev1 = Evidence.for_frame(r1, f1)
        self.assertEqual(read_trial_top_tabs(f1).active_tier, "小白")
        self.assertEqual(is_trial_garage_frame(f1, ev1), (True, "小白"))
        self.assertTrue(is_trial_left_origin(f1, ev1))
        boxes1 = detect_trial_cards(f1)
        self.assertEqual(len(boxes1), 3)
        for box in boxes1:
            self.assertTrue(is_regulated_ribbon(f1, box))
            self.assertFalse(_card_warning_ribbon(f1, box))

        # Garage PageSpec recognizes Trial frame cleanly.
        cat = PageCatalog(multiplayer_pages(ROOT))
        seen = cat.read(Observation(1, 0.0, f1, tuple(r1)))
        self.assertEqual(seen.page, "garage")
        self.assertTrue(seen.facts.get("trial_garage"))

        # Novice player stops immediately on IMG 1 because trailing 菜鸟 divider is locked!
        novice_reader = TrialCardReader(ROOT, player_league="小白")
        novice_cands = novice_reader.read_visible(f1, r1)
        self.assertTrue(novice_reader.last_locked_tier_reached)
        self.assertEqual([c.title for c in novice_cands],
                         ["Tushek TS 900 Racer Pro", "Bugatti Chiron Pur Sport", "Icona Vulcano Spyder"])
        self.assertTrue(all(c.playable and not c.uncertain and c.regulated and c.tier == "小白" for c in novice_cands))

        # Rookie player continues from IMG 1 -> IMG 2 (single-row Hennessey under 菜鸟) without false tail!
        rookie_reader = TrialCardReader(ROOT, player_league="菜鸟")
        rookie_reader.read_visible(f1, r1)
        self.assertFalse(rookie_reader.last_locked_tier_reached)
        cards_2 = (
            (142, 196, 454, 227, "regulated"),
            (733, 196, 453, 227, "regulated"),
        )
        f2, r2 = _paint_trial_frame(height=720, active_tab=1, cards=cards_2, dividers=((664, "菜鸟"),))
        r2.extend([
            _word("规定车辆", 209, 201), _word("4,868", 169, 235), _word("4/4", 174, 385),
            _word("ICONA", 454, 329), _word("VULCANO SPYDER", 454, 347, 118),
            _word("规定车辆", 800, 201), _word("4,963", 760, 235), _word("4/4", 765, 385),
            _word("HENNESSEY", 1045, 329, 85), _word("VENOM GT", 1045, 347, 90),
        ])
        cands2 = rookie_reader.read_visible(f2, r2)
        self.assertEqual([(c.title, c.tier, c.score, c.playable) for c in cands2], [
            ("Icona Vulcano Spyder", "小白", 4868, True),
            ("Hennessey Venom GT", "菜鸟", 4963, True),
        ])
        self.assertFalse(rookie_reader.last_at_tail)
        # Adaptive swipe_next shifts column 2 near x=140 instead of hardcoded pitch=591.
        p1, p2, _ = trial_swipe_points(f1, "next")
        self.assertGreater(p1[0] - p2[0], 400)
        self.assertLess(p1[0] - p2[0], 620)

    def test_warning_ribbon_and_higher_tier_veto_on_y700_16_10(self):
        # Y700 16:10 (1280x802): card height ~227, extra_height=82, dy=41.
        cards = (
            (213, 236, 454, 227, "warning"),   # Yellow/lime upgrade warning under 小白
            (804, 236, 454, 227, "regulated"), # Locked 职业 car for 菜鸟 player
        )
        frame, rows = _paint_trial_frame(height=802, active_tab=1, cards=cards, dividers=((143, "小白"), (734, "职业")))
        rows.extend([
            _word("4,782", 240, 275), _word("4/4", 245, 425),
            _word("TUSHEK", 525, 369), _word("TS 900 RACER PRO", 525, 387, 120),
            _word("4,963", 831, 275), _word("4/4", 836, 425),
            _word("HENNESSEY", 1116, 369, 85), _word("VENOM GT", 1116, 387, 90),
        ])
        reader = TrialCardReader(ROOT, player_league="菜鸟")
        cands = reader.read_visible(frame, rows)
        self.assertTrue(reader.last_locked_tier_reached)
        self.assertEqual(len(cands), 2)
        self.assertEqual((cands[0].playable, cands[0].uncertain, cands[0].reason), (False, False, "locked_or_upgrade"))
        self.assertEqual((cands[1].playable, cands[1].uncertain, cands[1].reason), (False, False, "higher_league"))

    def test_italic_slash_fuel_717_parses_cleanly_while_rejecting_invalid_triples(self):
        import cv2
        from ma9_agent.engine.car_picker.card_reader import _has_fuel_slash_ink, _parse_fuel, _read_card_fuel

        for raw, expected in (
            ("7/7", (7, 7)),
            ("717", (7, 7)),
            ("515", (5, 5)),
            ("616", (6, 6)),
            ("315", (3, 5)),
            ("017", (0, 7)),
            ("0110", (0, 10)),
            ("414", (4, 4)),
            ("8110", (8, 10)),
            ("10110", (10, 10)),
            ("6|7", (6, 7)),
            ("6｜7", (6, 7)),
        ):
            self.assertEqual(_parse_fuel(raw), expected, raw)
        for bad in ("010", "999", "0108", "05108", "1234", "7113", "2021", "2026/12/31"):
            self.assertIsNone(_parse_fuel(bad), bad)
        # Overflow is valid, but a digit standing in for the slash still needs visual proof.
        from ma9_agent.engine.car_picker.card_reader import _parse_fuel_detail
        for raw, expected in (("714", (7, 4)), ("912", (9, 2)), ("112", (1, 2)), ("1012", (10, 2))):
            self.assertEqual(_parse_fuel_detail(raw), (expected, True))

        # Rendered dark-on-lime pill: slanted '/' passes while upright '1' rejects; low lime rejects; conflict rejects.
        box = (100, 200, 454, 227)
        frame = np.full((720, 1280, 3), 25, dtype=np.uint8)
        frame[385:418, 110:190] = (30, 230, 165)  # Lime pill (>= 0.35)
        # Draw left digit, slanted '/' (top-right to bottom-left), and right digit
        cv2.rectangle(frame, (135, 394), (143, 410), (20, 35, 30), -1)
        cv2.line(frame, (154, 394), (148, 410), (20, 35, 30), 2)
        cv2.rectangle(frame, (160, 394), (168, 410), (20, 35, 30), -1)
        self.assertTrue(_has_fuel_slash_ink(frame, box))
        ev_717 = Evidence.for_frame([_word("717", 120, 390, 60, 28, 0.90)], frame)
        self.assertEqual(_read_card_fuel(ev_717, frame, box, lambda _: "717"), ((7, 7), False))
        # Conflicting local read must strictly reject!
        self.assertEqual(_read_card_fuel(ev_717, frame, box, lambda _: "6/7"), (None, True))

        # Upright vertical middle bar (not a slanted slash) must reject inferred slash!
        upright = frame.copy()
        upright[385:418, 110:190] = (30, 230, 165)
        cv2.rectangle(upright, (135, 394), (143, 410), (20, 35, 30), -1)
        cv2.rectangle(upright, (150, 394), (153, 410), (20, 35, 30), -1)
        cv2.rectangle(upright, (160, 394), (168, 410), (20, 35, 30), -1)
        self.assertFalse(_has_fuel_slash_ink(upright, box))
        self.assertEqual(_read_card_fuel(ev_717, upright, box, lambda _: "717"), (None, True))

        # Unlit dark pill (lime < 0.35) must reject inferred non-zero fuel!
        dim = frame.copy()
        dim[385:418, 110:190] = (40, 50, 45)
        self.assertEqual(_read_card_fuel(ev_717, dim, box, lambda _: "717"), (None, True))

    def test_detail_italic_fuel_verifies_slanted_slash_with_local_crop_and_rejects_upright(self):
        import cv2
        from ma9_agent.engine.mp_pages import _detail_italic_fuel_rows

        # Y700 16:10 (1280x802) bottom-center fuel readout at [512, 729, 50, 31]
        frame = np.full((802, 1280, 3), 25, dtype=np.uint8)
        frame[726:762, 476:504] = (30, 210, 220)  # Yellow/lime fuel-can icon to left
        # Render white numerator, white/yellow slanted '/', and yellow denominator ('7/7')
        cv2.rectangle(frame, (518, 735), (528, 755), (240, 240, 240), -1)
        cv2.line(frame, (541, 735), (533, 755), (240, 240, 240), 2)
        cv2.rectangle(frame, (547, 735), (557, 755), (15, 200, 235), -1)
        rows = (_word("717", 512, 729, 50, 31, 0.96),)
        obs = Observation(1, 0.0, frame, rows)
        seen = SimpleNamespace(
            blocked_reason=None, fuel_cur=None, play_button_lit=True,
            touchdrive_on=True, play_button_text="开始",
        )
        good_local = lambda _f, _roi: [{"text": "717", "box": [514, 727, 48, 30], "confidence": 0.92}]
        out = _detail_italic_fuel_rows(obs, seen, None, good_local)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["text"], "7/7")

        # 515 with white+yellow slash passes cleanly
        obs_515 = Observation(2, 0.0, frame, (_word("515", 512, 729, 50, 31, 0.95),))
        out_515 = _detail_italic_fuel_rows(obs_515, seen, None, lambda _f, _r: [{"text": "515", "box": [514, 727, 48, 30], "confidence": 0.93}])
        self.assertEqual(out_515[0]["text"], "5/5")

        # Partial fuel ('2/7' -> '217') with tight left box touching yellow fuel-can edge (x=504)
        # AND regen caption ('01小时44分后补充') above it must still verify cleanly.
        obs_217 = Observation(
            3, 0.0, frame,
            (_word("01小时44分后补充", 493, 712, 151, 24, 0.99), _word("217", 505, 729, 55, 31, 0.94)),
        )
        out_217 = _detail_italic_fuel_rows(
            obs_217, seen, None,
            lambda _f, _r: [
                {"text": "01小时44分后补充", "box": [493, 712, 151, 24], "confidence": 0.99},
                {"text": "217", "box": [505, 729, 55, 31], "confidence": 0.92},
            ],
        )
        self.assertEqual(len(out_217), 1)
        self.assertEqual(out_217[0]["text"], "2/7")

        # Conflicting local crop must reject
        bad_local = lambda _f, _roi: [{"text": "6/7", "box": [514, 727, 48, 30], "confidence": 0.95}]
        self.assertEqual(_detail_italic_fuel_rows(obs, seen, None, bad_local), [])
        # Upright middle bar ('575' / vertical '1', no slanted slash) must reject
        upright = frame.copy()
        upright[733:758, 530:545] = 25
        cv2.rectangle(upright, (535, 735), (538, 755), (240, 240, 240), -1)
        self.assertEqual(_detail_italic_fuel_rows(Observation(3, 0.0, upright, rows), seen, None, good_local), [])
        # Red empty-tank numerator ink must reject
        red_num = frame.copy()
        cv2.rectangle(red_num, (518, 735), (528, 755), (30, 35, 235), -1)
        self.assertEqual(_detail_italic_fuel_rows(Observation(4, 0.0, red_num, rows), seen, None, good_local), [])
        # Zero fuel ('017') or unlit/wrong button or spend risk word must strictly reject
        obs_zero = Observation(5, 0.0, frame, (_word("017", 512, 729, 50, 31, 0.96),))
        self.assertEqual(_detail_italic_fuel_rows(obs_zero, seen, None, lambda _f, _r: [{"text": "017", "box": [514, 727, 48, 30], "confidence": 0.92}]), [])
        seen_unlit = SimpleNamespace(blocked_reason=None, fuel_cur=None, play_button_lit=False, touchdrive_on=True, play_button_text="开始")
        self.assertEqual(_detail_italic_fuel_rows(obs, seen_unlit, None, good_local), [])
        obs_spend = Observation(6, 0.0, frame, (*rows, _word("购买", 600, 360, 50, 24, 0.95)))
        self.assertEqual(_detail_italic_fuel_rows(obs_spend, seen, None, good_local), [])

    def test_hunt_highest_picks_strongest_fuelled_candidate(self):
        low = CarCandidate("a", "Lotus Evora Sport 410", 2123, 2123, 6, 6, 3, 3, (200, 300), (80, 195, 454, 227), True, False)
        high = CarCandidate("b", "Acura NSX GT3 Evo", 4120, 4120, 4, 5, 5, 5, (700, 300), (580, 195, 454, 227), True, False)
        dry = CarCandidate("c", "Ferrari 599XX Evo", 4300, 4300, 0, 5, 5, 5, (700, 530), (580, 432, 454, 227), False, False)
        self.assertEqual(_best_playable((low, dry, high)), high)

    def test_pink_empty_fuel_pill_resolves_as_zero_not_uncertain(self):
        from ma9_agent.engine.car_picker.card_reader import _read_card_fuel
        from ma9_agent.engine.evidence import Evidence

        frame = np.full((720, 1280, 3), 20, dtype=np.uint8)
        box = (160, 200, 454, 227)
        # Paint pink empty-fuel pill (BGR ~ [84, 55, 240]) in fuel pill region (12..80, 190..214)
        frame[200 + 190:200 + 214, 160 + 12:160 + 80] = (84, 55, 240)
        ev = Evidence.for_frame([{"text": "--", "confidence": 0.9, "box": [190, 392, 30, 18]}], frame)
        pair, bad = _read_card_fuel(ev, frame, box, lambda roi: "--")
        self.assertEqual((pair, bad), ((0, 0), False))
        # If any digit is present, pink pill must NOT swallow it as empty!
        ev_dig = Evidence.for_frame([{"text": "7", "confidence": 0.9, "box": [190, 392, 30, 18]}], frame)
        self.assertEqual(_read_card_fuel(ev_dig, frame, box, lambda roi: "7"), (None, True))

    def test_trial_policy_latches_swept_to_end_across_left_rewind(self):
        policy = TrialCarPolicy("菜鸟", allow_weak=True)
        c1 = CarCandidate("bugatti_chiron_pur_sport", "Bugatti Chiron Pur Sport", 4821, 4821, 7, 7, None, 6,
                          (200, 550), (160, 440, 454, 227), True, False, tier="小白")
        c2 = CarCandidate("icona_vulcano_spyder", "Icona Vulcano Spyder", 4868, 4868, 0, 0, None, 6,
                          (650, 300), (620, 200, 454, 227), False, False, tier="小白")
        # After sweeping right and rewinding back to origin (at_left_edge=True, at_right_edge=False, swept_to_end=True)
        summary = ScanSummary(swipes=3, at_left_edge=True, at_right_edge=False, swept_to_end=True,
                              uncertain_count=0, candidates_seen=(c1, c2), max_swipes=8)
        action, target, reason = policy.decide((c1, c2), summary)
        self.assertEqual(action, PolicyAction.PICK)
        self.assertEqual(target.vehicle_id, "bugatti_chiron_pur_sport")


class HuaweiRestartOwnHostTests(unittest.TestCase):
    def test_restart_current_reopens_huawei_when_ma9_host_debug_is_revealed(self):
        state = {
            "active": game.component(*game.CLIENTS["华为"]),
            "home": "com.zui.launcher/.drawer.NormalLauncher",
            "sent": [],
            "closed": [],
        }

        def post_shell(cmd, timeout):
            if cmd.startswith("pm list"):
                text = "".join("package:" + p + "\r\n" for p, _ in game.CLIENTS.values())
            elif cmd == game.HOME:
                text = state["home"]
            elif cmd == game.FOCUS:
                text = f"topResumedActivity=ActivityRecord{{123 u0 {state['active']} t287, isEmbedded=false}}"
            elif cmd.startswith("cmd package"):
                text = next(f"{p}/{a}" for p, a in game.CLIENTS.values() if cmd.endswith(" " + p))
            elif cmd.startswith("am start"):
                state["sent"].append(cmd)
                state["active"] = cmd.split()[-1]
                text = "Starting: Intent"
            else:
                raise AssertionError(cmd)
            return SimpleNamespace(done=True, succeeded=True, get=lambda: text)

        def post_stop_app(package):
            state["closed"].append(package)
            # Reveal our own MA9 debug host underneath Huawei Asphalt 9 (exact Y700 failure scenario)
            state["active"] = "com.ma9.host.debug/com.ma9.host.ui.MainActivity"
            return SimpleNamespace(done=True, succeeded=True)

        ctrl = SimpleNamespace(post_shell=post_shell, post_stop_app=post_stop_app)
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=ctrl))
        self.assertEqual(game.restart_current(ctx, confirm=lambda: True, checkpoint=lambda: None), "华为")
        self.assertEqual(state["closed"], ["com.aligames.kuang.kybc.huawei"])
        self.assertEqual(state["sent"], [f"am start {game.LAUNCH} -n {game.component(*game.CLIENTS['华为'])}"])


if __name__ == "__main__":
    unittest.main()
