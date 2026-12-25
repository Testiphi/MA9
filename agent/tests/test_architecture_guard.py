"""Automated architecture governance, dependency, size, and static graph safety gates.

Enforces Phase 1 structural invariants across ``agent/``:
1. Unidirectional dependencies: ``engine/`` never imports ``maa``, ``android_host``, or
   ``runtime_action``; non-boundary ``engine/`` modules never import legacy workflow runners;
   all ``engine/`` modules import cleanly in a ``maa``-free Python 3.10+ interpreter.
2. Complexity caps: every ``engine/`` module (and every new module under ``agent/``) stays
   ``<= 600`` lines per file and ``<= 90`` lines per function; historical oversized files
   and functions are locked under a shrink-only monotonic baseline.
3. Static graph & extension contracts: every registered ``ModePlugin`` passes ``Chart.problems()``,
   ``PagePack`` composition rejects silent collisions, ``ActionIntent`` forbids wallet spend,
   and ``PageMotionPolicy`` injects cleanly into ``Gateway``.
"""
from __future__ import annotations

import ast
from pathlib import Path
import subprocess
import sys
import unittest

import numpy as np

from ma9_agent.engine.chart import Budget, Chart, Effect, Finish, Go, Press, State
from ma9_agent.engine.common_pages import _style_part_trade_strip, build_common_page_pack
from ma9_agent.engine.detail_guard import DetailMotionGuard, PageMotionPolicy, unexplained
from ma9_agent.engine.evidence import Control, Observation, PageRead, PageSpec, Risk
from ma9_agent.engine.mode_plugin import (
    DEFAULT_REGISTRY,
    ActionIntent,
    ModeCategory,
    ModePlugin,
    ModeRegistry,
    SchedulePolicy,
)
from ma9_agent.engine.page_pack import PagePack, compose_page_packs

ROOT = Path(__file__).resolve().parents[2]
AGENT_DIR = ROOT / "agent"
ENGINE_DIR = AGENT_DIR / "ma9_agent" / "engine"

MAX_FILE_LINES = 600
MAX_FUNC_LINES = 90

FORBIDDEN_ANYWHERE_IN_ENGINE = frozenset({
    "maa",
    "runtime_action",
    "ma9_agent.android_host",
    "android_host",
})

FORBIDDEN_LEGACY_RUNNERS_IN_CORE = frozenset({
    "basic_cycle",
    "daily_condition_event",
    "daily_events",
    "daily_loot",
    "daily_routine",
    "free_rewards",
    "gauntlet_daily_fsm",
    "mp_event_runtime",
    "mp_runtime",
    "mp_workflows",
    "n74",
    "player_workflow",
    "season_special",
    "ticket_workflows",
    "treasure_hunt",
})

# Shrink-only legacy file line caps (no engine/ file may EVER appear here).
LEGACY_FILE_LINE_CAPS: dict[str, int] = {
    "ma9_agent/android_host.py": 1985,
    "ma9_agent/basic_cycle.py": 1252,
    "ma9_agent/common_popups.py": 1352,
    "ma9_agent/currency_guard.py": 793,
    "ma9_agent/daily_condition_event.py": 1211,
    "ma9_agent/daily_event_screen.py": 2610,
    "ma9_agent/daily_events.py": 2124,
    "ma9_agent/daily_loot.py": 3661,
    "ma9_agent/device_port.py": 761,
    "ma9_agent/duel_lineup_maps.py": 836,
    "ma9_agent/duel_lineup_slot.py": 628,
    "ma9_agent/duel_vehicle_runtime.py": 1632,
    "ma9_agent/duel_vehicle_screen.py": 707,
    "ma9_agent/gauntlet_controls.py": 1500,
    "ma9_agent/gauntlet_daily_fsm.py": 3099,
    "ma9_agent/gauntlet_guard.py": 1073,
    "ma9_agent/gauntlet_runtime_hooks.py": 740,
    "ma9_agent/global_garage_mfa_two_page.py": 1567,
    "ma9_agent/global_garage_prepare_executor.py": 981,
    "ma9_agent/global_garage_prepare_loop.py": 905,
    "ma9_agent/global_garage_prepare_observation.py": 631,
    "ma9_agent/global_garage_screen.py": 3842,
    "ma9_agent/mea_map_layout.py": 1145,
    "ma9_agent/mea_strategy.py": 2164,
    "ma9_agent/mfa_coordinate_seam_gate.py": 676,
    "ma9_agent/mfa_host_witness_reader.py": 1584,
    "ma9_agent/mp_car_selection.py": 1265,
    "ma9_agent/mp_classic_screen.py": 767,
    "ma9_agent/mp_detail_match.py": 1081,
    "ma9_agent/mp_event_rewards.py": 1967,
    "ma9_agent/mp_event_runtime.py": 1065,
    "ma9_agent/mp_runtime.py": 2727,
    "ma9_agent/mp_stats.py": 997,
    "ma9_agent/mp_workflows.py": 611,
    "ma9_agent/n74.py": 2940,
    "ma9_agent/nav_index.py": 2038,
    "ma9_agent/navigation.py": 894,
    "ma9_agent/popup_recognition.py": 984,
    "ma9_agent/popup_vision.py": 1332,
    "ma9_agent/race_controller.py": 1248,
    "ma9_agent/race_strategy_schema.py": 908,
    "ma9_agent/screen_risk.py": 902,
    "ma9_agent/season_special.py": 1758,
    "ma9_agent/td_hud_reader.py": 884,
    "ma9_agent/td_race_adapter.py": 988,
    "ma9_agent/track_recognizer.py": 909,
    "ma9_agent/user_garage_processing.py": 1543,
    "ma9_agent/webhook_notifier.py": 640,
    "runtime_action.py": 1740,
}

# Shrink-only legacy function line caps (no engine/ function may EVER appear here).
LEGACY_FUNC_LINE_CAPS: dict[str, int] = {
    "ma9_agent/account_conflict.py:handle_account_conflict_reconnect": 219,
    "ma9_agent/android_host.py:run_chaquopy_task": 123,
    "ma9_agent/android_host.py:_execute_task": 174,
    "ma9_agent/android_host.py:_run_latency_probe": 100,
    "ma9_agent/android_host.py:_run_engine_preview": 105,
    "ma9_agent/android_host.py:_run_gauntlet": 106,
    "ma9_agent/android_host.py:_run_multiplayer": 228,
    "ma9_agent/android_host.py:_run_ticket_event": 115,
    "ma9_agent/android_host.py:_run_daily_loot": 156,
    "ma9_agent/basic_cycle.py:run_basic_cycle_session": 113,
    "ma9_agent/basic_cycle.py:__init__": 118,
    "ma9_agent/basic_cycle.py:accept_mp": 125,
    "ma9_agent/common_popups.py:dismiss_common_popups": 284,
    "ma9_agent/currency_guard.py:evaluate_purchase_popup": 114,
    "ma9_agent/currency_guard.py:evaluate_refill_modal": 107,
    "ma9_agent/cycle_policy.py:classify_selection_outcome": 149,
    "ma9_agent/daily_condition_event.py:parse_daily_condition_cards": 124,
    "ma9_agent/daily_condition_event.py:play": 99,
    "ma9_agent/daily_events.py:find_car": 95,
    "ma9_agent/daily_loot.py:loop": 189,
    "ma9_agent/daily_loot.py:locate_loot": 103,
    "ma9_agent/daily_loot.py:numbered_card": 108,
    "ma9_agent/daily_loot.py:scan_cards": 101,
    "ma9_agent/daily_loot.py:verify": 104,
    "ma9_agent/daily_loot.py:loading_map": 171,
    "ma9_agent/daily_loot.py:drive": 95,
    "ma9_agent/daily_loot.py:_trade_contents": 147,
    "ma9_agent/daily_loot.py:_settle_inner": 185,
    "ma9_agent/daily_recovery.py:_home_control_ocr_fallback": 113,
    "ma9_agent/duel_attack_session.py:decide_attack_action": 130,
    "ma9_agent/duel_defense_setup.py:run_defense_setup": 195,
    "ma9_agent/duel_garage_survey.py:_run_garage_survey": 98,
    "ma9_agent/duel_home_zone.py:observe_home_zone": 103,
    "ma9_agent/duel_lineup_maps.py:observe_lineup_maps": 160,
    "ma9_agent/duel_lineup_slot.py:observe_lineup_slot": 139,
    "ma9_agent/duel_selection.py:plan_attack": 105,
    "ma9_agent/duel_selection.py:plan_live_weak_defense": 92,
    "ma9_agent/duel_slot_selection.py:select_vehicle_for_slot": 108,
    "ma9_agent/duel_vehicle_runtime.py:_sample_visible": 140,
    "ma9_agent/duel_vehicle_runtime.py:_stable_sample_visible": 92,
    "ma9_agent/duel_vehicle_runtime.py:_detail": 104,
    "ma9_agent/duel_vehicle_runtime.py:_finish_target": 179,
    "ma9_agent/duel_vehicle_runtime.py:scan": 324,
    "ma9_agent/gauntlet_controls.py:verified_race_target": 101,
    "ma9_agent/gauntlet_controls.py:finish_three": 129,
    "ma9_agent/gauntlet_controls.py:refresh_opponents": 95,
    "ma9_agent/gauntlet_daily_fsm.py:observe_gauntlet_screen": 480,
    "ma9_agent/gauntlet_daily_fsm.py:run_gauntlet_daily_loop": 912,
    "ma9_agent/gauntlet_daily_fsm.py:decide": 607,
    "ma9_agent/gauntlet_daily_fsm.py:after_series": 91,
    "ma9_agent/gauntlet_daily_fsm.py:execute": 271,
    "ma9_agent/gauntlet_drive_resume.py:resume_series": 106,
    "ma9_agent/gauntlet_guard.py:read": 172,
    "ma9_agent/gauntlet_guard.py:profile_labels": 175,
    "ma9_agent/gauntlet_guard.py:missing_map_rows": 141,
    "ma9_agent/gauntlet_runtime_hooks.py:make_attack_lineup_hook": 147,
    "ma9_agent/gauntlet_runtime_hooks.py:make_td_race_runner_hook": 176,
    "ma9_agent/gauntlet_runtime_hooks.py:_hook": 136,
    "ma9_agent/global_garage_mfa_prepare.py:run_prepare_owned": 157,
    "ma9_agent/global_garage_mfa_two_page.py:_run_collection": 674,
    "ma9_agent/global_garage_mfa_two_page.py:_coverage_evidence": 119,
    "ma9_agent/global_garage_mfa_two_page.py:run_raw_evidence": 105,
    "ma9_agent/global_garage_mfa_two_page.py:_run_segment_chain": 119,
    "ma9_agent/global_garage_mfa_two_page.py:capture_page": 186,
    "ma9_agent/global_garage_prepare_executor.py:execute": 195,
    "ma9_agent/global_garage_prepare_executor.py:_gate": 94,
    "ma9_agent/global_garage_prepare_loop.py:_sample": 119,
    "ma9_agent/global_garage_prepare_loop.py:_dispatch": 104,
    "ma9_agent/global_garage_screen.py:_bounded_name_panel_pixels": 103,
    "ma9_agent/global_garage_screen.py:_complete_name_pixels": 363,
    "ma9_agent/global_garage_screen.py:_bound_complete_model_image_identity": 99,
    "ma9_agent/global_garage_screen.py:_rtr_complete_model_image_identity": 126,
    "ma9_agent/global_garage_screen.py:_remaining_complete_label_image_identity": 112,
    "ma9_agent/global_garage_screen.py:_low_brand_identity": 132,
    "ma9_agent/global_garage_screen.py:read_card": 476,
    "ma9_agent/global_garage_screen.py:adopt_selective_roi": 125,
    "ma9_agent/global_garage_section_evidence.py:observe_c_section": 94,
    "ma9_agent/mea_map_layout.py:_match_opponent_car": 132,
    "ma9_agent/mea_map_layout.py:_parse_core": 100,
    "ma9_agent/mea_strategy.py:generate_ranked_schemes": 134,
    "ma9_agent/mea_strategy.py:diagnose_opponent_track": 150,
    "ma9_agent/mea_strategy.py:generate_matchup_schemes": 693,
    "ma9_agent/mea_strategy.py:plan_bo5_matchup": 92,
    "ma9_agent/mea_strategy.py:plan_td_auto_first": 332,
    "ma9_agent/mfa_coordinate_seam_gate.py:validate_seam_snapshot": 419,
    "ma9_agent/mfa_host_witness_reader.py:_read_instance": 93,
    "ma9_agent/mfa_host_witness_reader.py:_read_event": 194,
    "ma9_agent/mfa_host_witness_reader.py:_assemble": 131,
    "ma9_agent/mp_car_selection.py:select_mp_car_smart": 905,
    "ma9_agent/mp_car_selection.py:_try_card": 271,
    "ma9_agent/mp_car_selection.py:ordered_search": 114,
    "ma9_agent/mp_classic_screen.py:read_mp_lobby_status": 161,
    "ma9_agent/mp_classic_screen.py:read_mp_detail_status": 137,
    "ma9_agent/mp_dynamic_reward.py:confirm_dynamic": 108,
    "ma9_agent/mp_event_rewards.py:_classic_receipt_page": 106,
    "ma9_agent/mp_garage_index.py:summarize": 97,
    "ma9_agent/mp_runtime.py:_navigate_home_to_classic_intro": 124,
    "ma9_agent/mp_runtime.py:run_mp_repeatable_loop": 2175,
    "ma9_agent/mp_runtime.py:prepare": 189,
    "ma9_agent/mp_runtime.py:settle": 593,
    "ma9_agent/mp_runtime.py:detail_check": 154,
    "ma9_agent/mp_runtime.py:interrupt_screen": 100,
    "ma9_agent/mp_runtime.py:play": 261,
    "ma9_agent/mp_workflows.py:run_all_milestones": 193,
    "ma9_agent/n74.py:local_plan": 127,
    "ma9_agent/n74.py:play": 201,
    "ma9_agent/nav_index.py:identify_screen": 564,
    "ma9_agent/nav_index.py:_default_edges": 161,
    "ma9_agent/navigation.py:route": 196,
    "ma9_agent/navigation.py:recover_navigation": 463,
    "ma9_agent/navigation.py:inspect": 145,
    "ma9_agent/pack_recovery.py:inspect_pending_classic_pack": 159,
    "ma9_agent/pack_recovery.py:recover_original_classic_pack": 250,
    "ma9_agent/passive_screen.py:passive_screen": 109,
    "ma9_agent/popup_recognition.py:payment": 104,
    "ma9_agent/popup_recognition.py:settlement": 106,
    "ma9_agent/popup_tool.py:run_popup_tool": 120,
    "ma9_agent/popup_vision.py:daily_ad_artifacts": 100,
    "ma9_agent/race_controller.py:step": 578,
    "ma9_agent/season_entry.py:open_season_event": 142,
    "ma9_agent/season_special.py:season_event_options": 118,
    "ma9_agent/season_special.py:inspect_car": 98,
    "ma9_agent/season_special.py:enter": 93,
    "ma9_agent/season_special.py:play": 151,
    "ma9_agent/td_race_adapter.py:run_td_strategy_race": 496,
    "ma9_agent/td_route_retry.py:before_apply": 94,
    "ma9_agent/track_recognizer.py:match_text": 148,
    "ma9_agent/treasure_hunt.py:run": 144,
    "ma9_agent/user_garage_processing.py:adopt_processing_name": 199,
    "ma9_agent/user_garage_processing.py:process_saved": 373,
    "runtime_action.py:execute": 126,
    "runtime_action.py:_run_locked": 122,
}


def _imported_targets(tree: ast.AST, pkg_parts: tuple[str, ...]) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = node.module or ""
            else:
                keep = len(pkg_parts) - node.level
                prefix = ".".join(pkg_parts[:max(0, keep)])
                base = f"{prefix}.{node.module}" if (prefix and node.module) else (prefix or node.module or "")
            found.append((node.lineno, base))
            for alias in node.names:
                if base:
                    found.append((node.lineno, f"{base}.{alias.name}"))
                else:
                    found.append((node.lineno, alias.name))
    return found


class ArchitectureGuardTests(unittest.TestCase):
    def test_engine_unidirectional_dependencies(self):
        violations: list[str] = []
        boundary_files = {"host.py", "bridge.py"}
        for path in sorted(ENGINE_DIR.glob("*.py")):
            tree = ast.parse(path.read_text("utf-8"), filename=path.name)
            imports = _imported_targets(tree, ("ma9_agent", "engine", path.stem))
            for lineno, target in imports:
                parts = set(target.split("."))
                top = target.split(".")[0]
                if top == "maa" or (parts & FORBIDDEN_ANYWHERE_IN_ENGINE):
                    violations.append(f"engine/{path.name}:{lineno} imports forbidden host/maa module {target!r}")
                if path.name not in boundary_files and (parts & FORBIDDEN_LEGACY_RUNNERS_IN_CORE):
                    violations.append(f"engine/{path.name}:{lineno} imports legacy workflow runner {target!r}")
        self.assertEqual(violations, [])

    def test_engine_imports_cleanly_without_maa_installed(self):
        modules = sorted(f"ma9_agent.engine.{p.stem}" for p in ENGINE_DIR.glob("*.py") if p.stem != "__init__")
        probe_no_maa = (
            "import builtins, importlib\n"
            "real_import = builtins.__import__\n"
            "def guard(name, *a, **kw):\n"
            "    if name == 'maa' or name.startswith('maa.'):\n"
            "        raise ModuleNotFoundError('maa blocked by architecture guard')\n"
            "    return real_import(name, *a, **kw)\n"
            "builtins.__import__ = guard\n"
            f"for mod in {modules!r}:\n"
            "    importlib.import_module(mod)\n"
            "print('NO_MAA_OK', len(" + repr(modules) + "))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", "-c", probe_no_maa],
            cwd=str(AGENT_DIR),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, f"{sys.executable} failed:\n{proc.stderr}\n{proc.stdout}")
        self.assertIn("NO_MAA_OK", proc.stdout)

        py310 = Path(r"E:\Software\AndroidBuild\python310\python.exe")
        if py310.is_file():
            probe_py310 = (
                "import builtins, importlib, pathlib, sys, types\n"
                "real_import = builtins.__import__\n"
                "def guard(name, *a, **kw):\n"
                "    if name == 'maa' or name.startswith('maa.'):\n"
                "        raise ModuleNotFoundError('maa blocked by architecture guard')\n"
                "    return real_import(name, *a, **kw)\n"
                "builtins.__import__ = guard\n"
                "root = pathlib.Path('.').resolve()\n"
                "for p in sorted((root / 'ma9_agent').rglob('*.py')):\n"
                "    compile(p.read_bytes(), str(p), 'exec', dont_inherit=True)\n"
                "for third_party in ('cv2', 'numpy'):\n"
                "    try:\n"
                "        __import__(third_party)\n"
                "    except ModuleNotFoundError:\n"
                "        from unittest.mock import MagicMock\n"
                "        m = MagicMock(__name__=third_party)\n"
                "        m.ndarray = object\n"
                "        sys.modules[third_party] = m\n"
                "pkg = types.ModuleType('ma9_agent')\n"
                "pkg.__path__ = [str(root / 'ma9_agent')]\n"
                "sys.modules['ma9_agent'] = pkg\n"
                f"for mod in {modules!r}:\n"
                "    importlib.import_module(mod)\n"
                "print('PY310_OK', len(" + repr(modules) + "))\n"
            )
            p310 = subprocess.run(
                [str(py310), "-X", "utf8", "-B", "-c", probe_py310],
                cwd=str(AGENT_DIR),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(p310.returncode, 0, f"Python 3.10 check failed:\n{p310.stderr}\n{p310.stdout}")
            self.assertIn("PY310_OK", p310.stdout)

    def test_allowlists_never_exempt_engine_modules(self):
        self.assertEqual([k for k in LEGACY_FILE_LINE_CAPS if "engine/" in k], [])
        self.assertEqual([k for k in LEGACY_FUNC_LINE_CAPS if "engine/" in k], [])

    def test_file_and_function_size_caps_with_shrink_only_baseline(self):
        file_violations: list[str] = []
        func_violations: list[str] = []
        for path in sorted(AGENT_DIR.rglob("*.py")):
            rel = path.relative_to(AGENT_DIR).as_posix()
            if rel.startswith("tests/"):
                continue
            source = path.read_text("utf-8")
            line_count = len(source.splitlines())
            file_cap = LEGACY_FILE_LINE_CAPS.get(rel, MAX_FILE_LINES)
            if line_count > file_cap:
                file_violations.append(f"{rel}: {line_count} lines > cap {file_cap}")
            tree = ast.parse(source, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    fn_lines = node.end_lineno - node.lineno + 1
                    key = f"{rel}:{node.name}"
                    fn_cap = LEGACY_FUNC_LINE_CAPS.get(key, MAX_FUNC_LINES)
                    if fn_lines > fn_cap:
                        func_violations.append(f"{key}@{node.lineno}: {fn_lines} lines > cap {fn_cap}")
        self.assertEqual(file_violations, [])
        self.assertEqual(func_violations, [])

    def test_all_registered_mode_plugins_pass_static_graph_safety(self):
        self.assertGreaterEqual(len(DEFAULT_REGISTRY.keys()), 6)
        for plugin in DEFAULT_REGISTRY.plugins():
            with self.subTest(mode=plugin.key):
                self.assertEqual(plugin.validate(ROOT), [])
                proj = plugin.status_of("round", "settle", {"coins": 3200, "rating": 1820})
                self.assertEqual(proj.mode, plugin.key)
                self.assertEqual(proj.metrics["coins"], 3200)

    def test_page_pack_composition_and_mode_plugin_extensibility(self):
        p1 = PagePack("base_test", (PageSpec("alpha", lambda obs: PageRead()),))
        p2 = PagePack("ext_test", (PageSpec("beta", lambda obs: PageRead(), covers=frozenset({"alpha"})),))
        catalog = compose_page_packs(p1, p2)
        self.assertEqual(set(catalog.pages), {"alpha", "beta"})

        clash = PagePack("clash", (PageSpec("alpha", lambda obs: None),))
        with self.assertRaises(ValueError):
            compose_page_packs(p1, clash)

        chart = Chart(
            "free_sweep_demo",
            "scan",
            states={
                "scan": State(
                    "scan",
                    on={"alpha": lambda run, now: Press("领取", Effect.CONTINUE, then="done")},
                    exits=frozenset({"done"}),
                    effects=frozenset({Effect.CONTINUE}),
                    budget=Budget(15, inputs=2),
                ),
                "done": State("done", on={"beta": lambda run, now: Finish("claimed")}, budget=Budget(10)),
            },
        )
        reg = ModeRegistry()
        plugin = reg.register(ModePlugin(
            key="sweep.free_demo",
            title="免费巡检示例",
            category=ModeCategory.ZERO_SPEND_SWEEP,
            chart=chart,
            page_packs=lambda root, rl, rp: (p1, p2),
            schedule=SchedulePolicy(priority=5, renewed_daily=True),
            intent=ActionIntent("free_claim", requires_start_lock=False),
        ))
        self.assertEqual(plugin.validate(), [])

        bad_chart = Chart(
            "unsafe_loop",
            "launch",
            states={
                "launch": State(
                    "launch",
                    on={"alpha": lambda run, now: Go("launch")},
                    exits=frozenset({"launch"}),
                    effects=frozenset({Effect.START_RACE}),
                ),
            },
        )
        with self.assertRaises(ValueError):
            reg.register(ModePlugin(
                key="unsafe.demo",
                title="非法重发图",
                category=ModeCategory.RACE_LOOP,
                chart=bad_chart,
                page_packs=lambda root, rl, rp: (p1,),
            ))

    def test_action_intent_forbids_wallet_currencies_and_enforces_contracts(self):
        for forbidden in ("blue_tokens", "coins", "real_money"):
            with self.assertRaises(ValueError):
                ActionIntent("spend", cost_currency=forbidden, cost_amount=10)
        free_intent = ActionIntent("race_start")
        self.assertEqual(free_intent.validate_facts({}), "balance_before_start_unknown")
        self.assertEqual(free_intent.validate_facts({"before": (100, 200), "price": 1}), "unexpected_ticket_cost")
        self.assertIsNone(free_intent.validate_facts({"before": (100, 200), "price": 0}))

        debit_intent = ActionIntent("ticket_debit", cost_currency="duel_ticket", cost_amount=1)
        self.assertEqual(debit_intent.validate_facts({"before": (100, 200), "price": 2}), "unexpected_debit_amount")
        self.assertIsNone(debit_intent.validate_facts({"before": (100, 200), "price": 1}))

    def test_motion_policy_protocol_and_style_part_receipt_guard(self):
        class NullMotionPolicy:
            def decision_rois(self, page): return ()
            def mute_diff_regions(self, seen, frame): return []
            def discover_self_motion(self, proof, *, starting=True, changed_fn=None): return frozenset(), frozenset()
            def explain_word(self, row, before, after_frame, **kw): return None

        policy: PageMotionPolicy = NullMotionPolicy()
        self.assertIsInstance(DetailMotionGuard(), object)
        frame = np.zeros((720, 1280, 3), np.uint8)
        cat = compose_page_packs(build_common_page_pack())
        for post_race_page in ("standings", "solo_result", "rewards", "offer"):
            self.assertTrue(cat.pages[post_race_page].rotating, post_race_page)
        before = cat.read(Observation(1, 0.0, frame, ()))
        after = cat.read(Observation(2, 0.1, frame, ({"text": "NEW", "confidence": 0.99, "box": [100, 100, 40, 20]},)))
        self.assertEqual(unexplained(before, after, frozenset({(5, 5)}), motion_policy=policy), "words")


if __name__ == "__main__":
    unittest.main()
