"""F2 Classic multiplayer lower-league fallback toggle and unclickable-tab stepdown tests."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_mp_runtime import ROOT, _FakeContext, _FakeController, _make_detail_frame, _make_list_frame
from ma9_agent import mp_car_selection as mp
from ma9_agent.engine import bridge
from ma9_agent.models import League


class ClassicLowerLeagueFallbackTests(unittest.TestCase):
    def test_android_bridge_defaults_classic_lower_league_fallback_on_and_respects_toggle(self):
        captured: list[dict] = []

        def fake_exec(*args, **kwargs):
            captured.append(dict(kwargs.get("selection_options") or {}))
            return SimpleNamespace(ok=True, port_error={})

        session = SimpleNamespace(
            context=SimpleNamespace(),
            storage=SimpleNamespace(bundle_root=ROOT, data_root=ROOT),
            _emit_log=lambda _m: None,
        )
        res_cls = lambda *a, **kw: SimpleNamespace(args=a, kwargs=kw)

        with patch.object(bridge, "execute_bridged_job", side_effect=fake_exec), \
             patch.object(bridge, "format_android_mp_result", return_value=res_cls()):
            bridge.run_android_bridged_task(session, "multiplayer", {"event": "classic", "mode": "preview"}, 0.0, res_cls)
            bridge.run_android_bridged_task(
                session, "multiplayer", {"event": "classic", "mode": "preview", "allow_lower_league_fallback": False}, 0.0, res_cls
            )
            bridge.run_android_bridged_task(session, "multiplayer", {"event": "trial", "mode": "preview"}, 0.0, res_cls)

        self.assertTrue(captured[0]["allow_lower_league_fallback"])
        self.assertFalse(captured[1]["allow_lower_league_fallback"])
        self.assertFalse(captured[2]["allow_lower_league_fallback"])

    def test_ordered_unclickable_higher_tab_steps_down_when_lower_fallback_enabled_and_halts_when_disabled(self):
        detail_frame = _make_detail_frame()
        list_gold = _make_list_frame(League.GOLD)

        def run_case(allow_lower: bool):
            state = {"detail": False, "anchored_leagues": []}

            def on_click(_act, _x, _y):
                state["detail"] = True

            ctrl = _FakeController(on_action=on_click)
            ctx = _FakeContext(ctrl)

            def fake_anchor(_ctx, target, **_kw):
                state["anchored_leagues"].append(target)
                # Platinum tab is empty/unclickable (car-pool mode); Gold tab anchors cleanly!
                if target == League.PLATINUM:
                    return {"anchored": False, "via_next_tab": False, "league": target.label}
                return {"anchored": True, "via_next_tab": True, "league": target.label}

            def fake_viewport(*_args, **_kwargs):
                card = mp.MPCardVisual(
                    0, (210, 195, 450, 227), True, "HAS_OIL", 1000, True,
                    False, 5, 5, 3229, (360, 260), priority_index=0, vehicle_title="GOLD CAR",
                )
                return {"cards": [card], "dividers": []}

            strat = {
                "cross_page_priority": True,
                "allow_lower_league_fallback": allow_lower,
                "leagues": {"白金": ["PLAT CAR"], "黄金": ["GOLD CAR"]},
            }
            with patch.object(mp, "anchor_league_right_end", side_effect=fake_anchor), \
                 patch.object(mp, "scan_mp_viewport", side_effect=fake_viewport), \
                 patch.object(mp, "detail_identity", return_value=([(120, 180, "GOLD CAR")], 3229)):
                out = mp.select_mp_car_smart(
                    ctx, League.PLATINUM, max_pages_per_league=1,
                    rank_catalog=[("GOLD CAR", 3300, 5)],
                    selection_strategy=strat,
                    capture_fn=lambda _: detail_frame if state["detail"] else list_gold,
                    ocr_fn=lambda *_: [{"text": "开始", "confidence": 0.99}],
                    sleep=lambda _: None,
                )
            return out, state["anchored_leagues"]

        res_on, leagues_on = run_case(True)
        self.assertEqual(res_on["status"], "selected_ready", res_on)
        self.assertEqual(res_on["league"], League.GOLD.label)
        self.assertEqual(leagues_on, [League.PLATINUM, League.GOLD])

        res_off, leagues_off = run_case(False)
        self.assertEqual(res_off["status"], "ordered_anchor_unconfirmed", res_off)
        self.assertEqual(leagues_off, [League.PLATINUM])


if __name__ == "__main__":
    unittest.main()
