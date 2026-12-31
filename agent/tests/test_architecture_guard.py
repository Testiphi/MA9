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
from functools import lru_cache
import gc
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import NamedTuple
import unittest
from unittest import mock
import warnings

import numpy as np

from ma9_agent.engine.chart import Budget, Chart, Effect, Finish, Go, Press, State
from ma9_agent.engine.common_pages import build_common_page_pack
from ma9_agent.engine.evidence import (
    Control,
    Observation,
    PageCatalog,
    PageRead,
    PageSpec,
    Risk,
    Sighting,
    compact,
    strip_system_edge_noise,
)
from ma9_agent.engine.gateway import Gateway, Observer
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mode_plugin import (
    DEFAULT_REGISTRY,
    ActionIntent,
    ModeCategory,
    ModePlugin,
    ModeRegistry,
    SchedulePolicy,
)
from ma9_agent.engine.page_pack import PagePack, compose_page_packs
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, PAGE_ROI_TABLE, PageRoiProvider

ROOT = Path(__file__).resolve().parents[2]
AGENT_DIR = ROOT / "agent"
MA9_PACKAGE_DIR = AGENT_DIR / "ma9_agent"
ENGINE_DIR = MA9_PACKAGE_DIR / "engine"

FORBIDDEN_PY311_PLUS_MODULES: frozenset[str] = frozenset({
    "annotationlib",
    "tomllib",
    "wsgiref.types",
})

FORBIDDEN_PY311_PLUS_STDLIB_ATTRS: dict[str, frozenset[str]] = {
    "asyncio": frozenset({"Runner", "TaskGroup", "timeout", "timeout_at"}),
    "contextlib": frozenset({"chdir"}),
    "datetime": frozenset({"UTC"}),
    "enum": frozenset({"EnumCheck", "ReprEnum", "StrEnum", "global_enum", "member", "nonmember", "verify"}),
    "inspect": frozenset({"BufferFlags", "markcoroutinefunction"}),
    "itertools": frozenset({"batched"}),
    "math": frozenset({"cbrt", "exp2", "fma", "sumprod"}),
    "typing": frozenset({
        "LiteralString",
        "Never",
        "NoDefault",
        "NotRequired",
        "ReadOnly",
        "Required",
        "Self",
        "TypeAliasType",
        "TypeIs",
        "TypeVarTuple",
        "Unpack",
        "assert_never",
        "assert_type",
        "clear_overloads",
        "dataclass_transform",
        "get_overloads",
        "override",
        "reveal_type",
    }),
}

MAX_FILE_LINES = 600
MAX_FUNC_LINES = 90

FORBIDDEN_ANYWHERE_IN_ENGINE = frozenset({
    "maa",
    "runtime_action",
    "ma9_agent.android_host",
    "android_host",
    "navigation",
    "nav_index",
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
    "ma9_agent/android_host.py": 1754,
    "ma9_agent/basic_cycle.py": 1241,
    "ma9_agent/common_popups.py": 1352,
    "ma9_agent/currency_guard.py": 790,
    "ma9_agent/daily_condition_event.py": 1173,
    "ma9_agent/daily_event_screen.py": 1836,
    "ma9_agent/daily_events.py": 2115,
    "ma9_agent/daily_loot.py": 3652,
    "ma9_agent/device_port.py": 713,
    "ma9_agent/duel_lineup_maps.py": 836,
    "ma9_agent/duel_lineup_slot.py": 628,
    "ma9_agent/duel_vehicle_runtime.py": 1632,
    "ma9_agent/duel_vehicle_screen.py": 707,
    "ma9_agent/gauntlet_controls.py": 1500,
    "ma9_agent/gauntlet_daily_fsm.py": 3057,
    "ma9_agent/gauntlet_guard.py": 1073,
    "ma9_agent/gauntlet_runtime_hooks.py": 691,
    "ma9_agent/global_garage_mfa_two_page.py": 1567,
    "ma9_agent/global_garage_prepare_executor.py": 981,
    "ma9_agent/global_garage_prepare_loop.py": 905,
    "ma9_agent/global_garage_prepare_observation.py": 631,
    "ma9_agent/global_garage_screen.py": 3781,
    "ma9_agent/mea_map_layout.py": 1145,
    "ma9_agent/mea_strategy.py": 2164,
    "ma9_agent/mfa_coordinate_seam_gate.py": 676,
    "ma9_agent/mfa_host_witness_reader.py": 1584,
    "ma9_agent/mp_car_selection.py": 1262,
    "ma9_agent/mp_classic_screen.py": 738,
    "ma9_agent/mp_detail_match.py": 1081,
    "ma9_agent/mp_event_rewards.py": 1967,
    "ma9_agent/mp_event_runtime.py": 1065,
    "ma9_agent/mp_stats.py": 997,
    "ma9_agent/n74.py": 2936,
    "ma9_agent/nav_index.py": 2037,
    "ma9_agent/navigation.py": 884,
    "ma9_agent/popup_recognition.py": 980,
    "ma9_agent/popup_vision.py": 1327,
    "ma9_agent/race_controller.py": 1244,
    "ma9_agent/race_strategy_schema.py": 908,
    "ma9_agent/screen_risk.py": 902,
    "ma9_agent/season_special.py": 1748,
    "ma9_agent/td_hud_reader.py": 849,
    "ma9_agent/td_race_adapter.py": 987,
    "ma9_agent/track_recognizer.py": 903,
    "ma9_agent/user_garage_processing.py": 1543,
    "ma9_agent/webhook_notifier.py": 640,
    "runtime_action.py": 1627,
}

# Shrink-only legacy function line caps (no engine/ function may EVER appear here).
LEGACY_FUNC_LINE_CAPS: dict[str, int] = {
    "ma9_agent/account_conflict.py:handle_account_conflict_reconnect": 219,
    "ma9_agent/android_host.py:run_chaquopy_task": 115,
    "ma9_agent/android_host.py:_execute_task": 174,
    "ma9_agent/android_host.py:_run_latency_probe": 100,
    "ma9_agent/android_host.py:_run_engine_preview": 105,
    "ma9_agent/android_host.py:_run_gauntlet": 106,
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
    "ma9_agent/mp_runtime.py:_navigate_home_to_classic_intro": 118,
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
}

CORE_ANTI_BACKFLOW_MODULES: tuple[str, ...] = (
    "gateway.py",
    "observer.py",
    "chart.py",
    "chart_spec.py",
)

FORBIDDEN_PIXEL_DIFF_TOKENS: frozenset[str] = frozenset({
    "changed_cells",
    "smooth_backdrop_ok",
    "calcOpticalFlowFarneback",
    "_CAR_GLOW",
    "DetailMotionGuard",
    "detail_guard",
    "diff_motion",
    "motion_policy",
})

FORBIDDEN_CORE_COLOR_TOKENS: frozenset[str] = frozenset({
    "cyan_pulse",
    "play_pulse",
    "on_the_way",
})

# Zero-New-Feature on Legacy God Modules: exact (max_lines, max_defs) shrink-only ceiling.
LEGACY_GOD_LINE_AND_SYMBOL_CAPS: dict[str, tuple[int, int]] = {
    "ma9_agent/basic_cycle.py": (1241, 54),
    "ma9_agent/common_popups.py": (1352, 38),
    "ma9_agent/daily_condition_event.py": (1173, 42),
    "ma9_agent/daily_event_screen.py": (1836, 87),
    "ma9_agent/daily_events.py": (2115, 101),
    "ma9_agent/daily_loot.py": (3652, 176),
    "ma9_agent/duel_vehicle_runtime.py": (1632, 50),
    "ma9_agent/gauntlet_controls.py": (1500, 67),
    "ma9_agent/gauntlet_daily_fsm.py": (3057, 64),
    "ma9_agent/gauntlet_guard.py": (1073, 42),
    "ma9_agent/global_garage_mfa_two_page.py": (1567, 51),
    "ma9_agent/global_garage_screen.py": (3781, 82),
    "ma9_agent/mp_car_selection.py": (1262, 26),
    "ma9_agent/mp_event_rewards.py": (1967, 80),
    "ma9_agent/mp_event_runtime.py": (1065, 55),
    "ma9_agent/n74.py": (2936, 103),
    "ma9_agent/nav_index.py": (2037, 50),
    "ma9_agent/season_special.py": (1748, 60),
}

# Single Car-Picker / Race-Launch Entrypoint Guard: frozen shrink-only caps outside ma9_agent/engine/.
FROZEN_NON_ENGINE_SELECT_START_FUNCS: dict[str, int] = {
    "ma9_agent/daily_events.py": 1,
    "ma9_agent/daily_loot.py": 2,
    "ma9_agent/mp_car_selection.py": 1,
}

FROZEN_NON_ENGINE_SWIPE_CALLS: dict[str, int] = {
    "ma9_agent/android_host.py": 1,
    "ma9_agent/common_popups.py": 1,
    "ma9_agent/daily_condition_event.py": 3,
    "ma9_agent/daily_event_claims.py": 1,
    "ma9_agent/daily_events.py": 6,
    "ma9_agent/device_port.py": 3,
    "ma9_agent/duel_garage_survey.py": 1,
    "ma9_agent/duel_vehicle_runtime.py": 1,
    "ma9_agent/free_rewards.py": 1,
    "ma9_agent/global_garage_mfa_two_page.py": 1,
    "ma9_agent/global_garage_prepare_executor.py": 1,
    "ma9_agent/mp_car_selection.py": 1,
    "ma9_agent/n74.py": 7,
    "ma9_agent/nav_index.py": 2,
    "ma9_agent/season_entry.py": 2,
    "ma9_agent/season_special.py": 5,
    "ma9_agent/selection_runtime.py": 1,
    "ma9_agent/treasure_hunt.py": 1,
}


MAX_LEGACY_L1_MODE_REFS: dict[str, int] = {
    "car_picker/card_reader.py": 1,  # daily_loot template directory
    "car_picker/column_memory.py": 7,  # trial settlement and per-league memory prefixes
    "car_picker/mp_fastnav.py": 3,  # classic memory prefixes
    "car_picker/mp_memo_adapter.py": 1,  # classic memory prefix
    "ledger.py": 2,  # daily.loot receipt and coin cap
    "menu_evidence.py": 3,  # daily.gallery, mp.hub, daily_loot
    "purse.py": 1,  # daily.loot_hub navigation node
}


# Counts alone would allow replacing one legacy mode with a new one.
_L1_LEGACY_LITERALS = {
    "car_picker/card_reader.py": ["daily_loot"],
    "car_picker/column_memory.py": ["classic:"] * 5 + ["series.trial", "series.trial:"],
    "car_picker/mp_fastnav.py": ["classic:"] * 3,
    "car_picker/mp_memo_adapter.py": ["classic:"],
    "ledger.py": ["daily.loot"] * 2,
    "menu_evidence.py": ["daily.gallery", "daily_loot", "mp.hub"],
    "purse.py": ["daily.loot_hub"],
}


def l1_mode_refs(source):
    tree = ast.parse(source)
    hits = set()
    modes = set(DEFAULT_REGISTRY.keys()) | {"season_special", "gauntlet", "car_hunt", "free_pack", "daily_loot"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if (node.value.startswith(("daily.", "mp.", "season.", "gauntlet.", "series.", "classic:"))
                    or node.value in modes):
                hits.add(node)
        if isinstance(node, ast.Compare):
            terms = [node.left, *node.comparators]
            for left, op, right in zip(terms, node.ops, terms[1:]):
                if not isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)):
                    continue
                for key, value in ((left, right), (right, left)):
                    if any((isinstance(k, ast.Name) and k.id == "mode_key")
                           or (isinstance(k, ast.Attribute) and k.attr == "mode_key")
                           or (isinstance(k, ast.Constant) and k.value == "mode_key") for k in ast.walk(key)):
                        hits.update(v for v in ast.walk(value) if isinstance(v, ast.Constant)
                                    and isinstance(v.value, str) and v.value)
    return sorted((node.lineno, node.value) for node in hits)


def legacy_cap_headroom(threshold: int = 32, *, max_slack: int | None = None) -> list[str]:
    """Run this file with --audit-legacy-caps [lines] to list both tables to tighten."""
    if max_slack is not None:
        threshold = max_slack + 1
    if threshold < 1:
        raise ValueError("threshold must be positive")
    suggestions = []
    for rel, cap in sorted(LEGACY_FILE_LINE_CAPS.items()):
        path = AGENT_DIR / rel
        lines = len(path.read_text("utf-8").splitlines()) if path.is_file() else 0
        if cap - lines >= threshold or lines <= MAX_FILE_LINES:
            tables = "LEGACY_FILE_LINE_CAPS"
            if rel in LEGACY_GOD_LINE_AND_SYMBOL_CAPS:
                tables += " + LEGACY_GOD_LINE_AND_SYMBOL_CAPS"
            target = str(lines) if lines > MAX_FILE_LINES else "remove line exemption"
            suggestions.append(f"{rel}: {cap} -> {target} ({cap - lines} spare lines) [{tables}]")
    return suggestions


def _cap_increases(previous: dict, current: dict) -> list[str]:
    """Deletion is allowed. New exemptions and increases in any dimension are not."""
    violations = []
    for key, cap in current.items():
        old = previous.get(key)
        if old is None:
            violations.append(f"{key}: new exemption {cap}")
        elif isinstance(cap, tuple):
            if any(a > b for a, b in zip(cap, old)):
                violations.append(f"{key}: {old} -> {cap}")
        elif cap > old:
            violations.append(f"{key}: {old} -> {cap}")
    return violations


def _previous_cap_tables():
    """Compare working edits and the last committed guard change without importing old code."""
    if not (ROOT / ".git").exists():
        return  # Source exports still enforce the local size caps.
    path = Path(__file__).resolve().relative_to(ROOT).as_posix()
    revisions = subprocess.check_output(
        ["git", "log", "-2", "--format=%H", "--", path], cwd=ROOT, encoding="utf-8"
    )
    for revision in revisions.splitlines():
        source = subprocess.check_output(["git", "show", f"{revision}:{path}"], cwd=ROOT, encoding="utf-8")
        yield revision, {
            node.target.id: ast.literal_eval(node.value)
            for node in ast.parse(source).body
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
            and node.target.id in {"LEGACY_FILE_LINE_CAPS", "LEGACY_FUNC_LINE_CAPS", "LEGACY_GOD_LINE_AND_SYMBOL_CAPS", "MAX_LEGACY_L1_MODE_REFS"}
        }


def _resolve_py310_executable(
    *,
    env: dict[str, str] | None = None,
    which_fn=shutil.which,
    cur_version: tuple[int, int] | None = None,
    cur_executable: str | None = None,
) -> Path | None:
    environ = os.environ if env is None else env
    explicit = environ.get("MA9_PY310_EXE", "").strip()
    if explicit:
        candidate = Path(explicit)
        if candidate.is_file():
            return candidate
        resolved = which_fn(explicit)
        if resolved:
            return Path(resolved)
        raise FileNotFoundError(f"MA9_PY310_EXE points to missing interpreter: {explicit!r}")
    found = which_fn("python3.10")
    if found:
        return Path(found)
    ver = sys.version_info[:2] if cur_version is None else cur_version
    exe = sys.executable if cur_executable is None else cur_executable
    if ver == (3, 10) and exe:
        return Path(exe)
    if os.name == "nt" and (launcher := which_fn("py")):
        result = subprocess.run([launcher, "-3.10", "-I", "-c", "import sys; print(sys.executable)"],
                                capture_output=True, text=True)
        if not result.returncode and Path(result.stdout.strip()).is_file():
            return Path(result.stdout.strip())
    return None


class _Analysis(NamedTuple):
    functions: list
    classes: int
    swipes: int
    violations: list
    imports: list
    crops: list


@lru_cache(maxsize=640)
def _analysis(source: str, rel: str):
    """Reuse a single AST analysis across size, import and crop guards."""
    # These short-lived trees otherwise trigger collections of unrelated pytest
    # fixtures. Restore the caller's GC state on errors as well as normal return.
    enabled = gc.isenabled()
    try:
        gc.disable()
        return _scan_source(source, rel)
    finally:
        if enabled:
            gc.enable()


def _scan_source(source: str, rel: str):
    tree = ast.parse(source, filename=rel)
    nodes = []
    funcs = []
    swipes = classes = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.append((node.name, node.lineno, node.end_lineno - node.lineno + 1))
        elif isinstance(node, ast.ClassDef):
            classes += 1
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            swipes += node.func.attr in ("post_swipe", "swipe", "swipe_horizontal", "swipe_vertical")
        if type(node).__name__ in {"Import", "ImportFrom", "Attribute", "TryStar", "TypeAlias", "TemplateStr",
                                   "ClassDef", "FunctionDef", "AsyncFunctionDef"}:
            nodes.append(node)
    imports, crops = [], []
    if rel.startswith("ma9_agent/engine/"):
        pkg = Path(rel).with_suffix("").parts
        imports = _imported_targets(nodes, pkg)
        crops = _crop_lines(tree, rel.removeprefix("ma9_agent/engine/"))
    return _Analysis(funcs, classes, swipes, _compatibility(nodes, rel), imports, crops)


def _metrics(source: str, rel: str):
    return _analysis(source, rel)[:4]


def _scan_py311_plus_violations(source: str, rel: str) -> list[str]:
    return _metrics(source, rel)[3]


def _compatibility(nodes, rel):
    violations: list[str] = []
    mod_aliases: dict[str, str] = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in FORBIDDEN_PY311_PLUS_MODULES or alias.name.split(".")[0] == "tomllib":
                    violations.append(f"{rel}:{node.lineno} imports Python 3.11+ module {alias.name!r}")
                if alias.asname:
                    mod_aliases[alias.asname] = alias.name
                elif "." not in alias.name:
                    mod_aliases[alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            mod = node.module
            if mod in FORBIDDEN_PY311_PLUS_MODULES or mod.split(".")[0] == "tomllib":
                violations.append(f"{rel}:{node.lineno} imports from Python 3.11+ module {mod!r}")
            forbidden_syms = FORBIDDEN_PY311_PLUS_STDLIB_ATTRS.get(mod)
            if forbidden_syms:
                for alias in node.names:
                    if alias.name in forbidden_syms:
                        violations.append(f"{rel}:{node.lineno} imports Python 3.11+ symbol '{mod}.{alias.name}'")

    try_star_cls = getattr(ast, "TryStar", None)
    type_alias_cls = getattr(ast, "TypeAlias", None)
    tpl_str_cls = getattr(ast, "TemplateStr", None)
    for node in nodes:
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            target_mod = mod_aliases.get(node.value.id)
            if target_mod in FORBIDDEN_PY311_PLUS_STDLIB_ATTRS and node.attr in FORBIDDEN_PY311_PLUS_STDLIB_ATTRS[target_mod]:
                violations.append(f"{rel}:{node.lineno} accesses Python 3.11+ attribute '{target_mod}.{node.attr}'")
        if try_star_cls is not None and isinstance(node, try_star_cls):
            violations.append(f"{rel}:{node.lineno} uses Python 3.11+ except* (TryStar) syntax")
        if type_alias_cls is not None and isinstance(node, type_alias_cls):
            violations.append(f"{rel}:{node.lineno} uses Python 3.12+ 'type X = ...' syntax")
        if tpl_str_cls is not None and isinstance(node, tpl_str_cls):
            violations.append(f"{rel}:{node.lineno} uses Python 3.14+ t-string syntax")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and getattr(node, "type_params", None):
            violations.append(f"{rel}:{node.lineno} uses Python 3.12+ PEP 695 generic type parameter syntax on {node.name!r}")
    return violations


def _imported_targets(tree: ast.AST | list, pkg_parts: tuple[str, ...]) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for node in (ast.walk(tree) if isinstance(tree, ast.AST) else tree):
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


_IMAGE_NAMES = frozenset({
    "frame", "img", "image", "im", "screen", "screenshot", "shot", "canvas",
    "bgr", "rgb", "bgra", "rgba", "gray", "grey", "hsv", "crop", "roi", "pixels", "bitmap",
})


def _fixed_pixel_axis(axis: ast.expr) -> bool:
    """Ignore strides, channel selection and small fixed feature grids."""
    def magnitude(bound):
        if isinstance(bound, ast.UnaryOp) and isinstance(bound.op, (ast.USub, ast.UAdd)):
            bound = bound.operand
        return abs(bound.value) if isinstance(bound, ast.Constant) and type(bound.value) is int else 0

    if not isinstance(axis, ast.Slice):
        return False
    lo, hi = magnitude(axis.lower), magnitude(axis.upper)
    return min(lo, hi) > 32 or max(lo, hi) > 64


class _PixelCropVisitor(ast.NodeVisitor):
    """Follow simple local frame aliases in source order, including chained assignments."""

    def __init__(self):
        self.aliases: set[str] = set()
        self.lines: list[int] = []
        self.unclassified: list[ast.Subscript] = []

    def _image(self, value):
        if isinstance(value, ast.Name):
            if value.id in self.aliases:
                return True
            name = value.id
        elif isinstance(value, ast.Attribute):
            name = value.attr
        elif isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
            return value.func.attr in {"copy", "astype"} and self._image(value.func.value)
        elif isinstance(value, ast.Subscript):
            return self._image(value.value)
        elif isinstance(value, ast.IfExp):
            return self._image(value.body) or self._image(value.orelse)
        else:
            return False
        name = name.lower().strip("_")
        return name in {"raw", "view", "src"} or name.rsplit("_", 1)[-1] in _IMAGE_NAMES

    def visit_FunctionDef(self, node):
        outer = self.aliases
        args = node.args
        self.aliases = outer.difference(
            arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg)
            if arg is not None
        )
        self.generic_visit(node)
        self.aliases = outer

    visit_AsyncFunctionDef = visit_Lambda = visit_FunctionDef

    def visit_If(self, node):
        self.visit(node.test)
        before = self.aliases.copy()
        for stmt in node.body:
            self.visit(stmt)
        then = self.aliases
        self.aliases = before
        for stmt in node.orelse:
            self.visit(stmt)
        self.aliases.update(then)

    def visit_Assign(self, node):
        if node.value is None:
            return
        self.visit(node.value)
        image = self._image(node.value)
        for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
            self.visit(target)
            if isinstance(target, ast.Name):
                if image:
                    self.aliases.add(target.id)
                else:
                    self.aliases.discard(target.id)

    visit_AnnAssign = visit_NamedExpr = visit_Assign

    def visit_Subscript(self, node):
        axes = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
        if any(_fixed_pixel_axis(axis) for axis in axes[:2]):
            if self._image(node.value):
                self.lines.append(node.lineno)
            elif len(axes) >= 2 and all(isinstance(axis, ast.Slice) for axis in axes[:2]):
                # A helper may return either a frame or an unrelated matrix.
                self.unclassified.append(node)
        self.generic_visit(node)


def _raw_page_crops(source: str, *, filename: str | None = None) -> list[int]:
    return _crop_lines(ast.parse(source, filename=filename or "<snippet>"), filename)


def _crop_lines(tree, filename):
    visitor = _PixelCropVisitor()
    visitor.visit(tree)
    if filename == "loot_pages.py":
        visitor.lines.extend(node.lineno for node in visitor.unclassified)
    elif filename:
        for node in visitor.unclassified:
            warnings.warn(f"{filename}:{node.lineno}: check possible frame crop {ast.unparse(node)}", stacklevel=2)
    return sorted(set(visitor.lines))


class ArchitectureGuardTests(unittest.TestCase):
    def test_page_crops_use_resolution_aware_bounds(self):
        paths = sorted(ENGINE_DIR.rglob("*.py"))
        self.assertTrue(paths)
        violations = []
        for path in paths:
            rel = path.relative_to(ENGINE_DIR).as_posix()
            for line in _analysis(path.read_text("utf-8"), "ma9_agent/engine/" + rel).crops:
                violations.append(f"{rel}:{line}")
        self.assertEqual(violations, [], f"Scale spatial crop bounds with the viewport: {violations}")

    def test_raw_crop_guard_examples(self):
        self.assertEqual(_raw_page_crops("frame[100:300,400:800]\nimg[:,33:200,:3]"), [1, 2])
        self.assertEqual(_raw_page_crops(
            "img[:,:,:3]\nframe[0:1,32:64]\nframe[100*h:300*h,400*w:800*w]\nother[100:200,300:400]"
        ), [])

    def test_engine_unidirectional_dependencies(self):
        violations: list[str] = []
        boundary_files = {"host.py", "bridge.py"}
        for path in sorted(ENGINE_DIR.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            rel = path.relative_to(ENGINE_DIR).as_posix()
            imports = _analysis(path.read_text("utf-8"), "ma9_agent/engine/" + rel).imports
            for lineno, target in imports:
                parts = set(target.split("."))
                top = target.split(".")[0]
                if top == "maa" or (parts & FORBIDDEN_ANYWHERE_IN_ENGINE):
                    violations.append(f"engine/{rel}:{lineno} imports forbidden host/maa/legacy-nav module {target!r}")
                if rel not in boundary_files and (parts & FORBIDDEN_LEGACY_RUNNERS_IN_CORE):
                    violations.append(f"engine/{rel}:{lineno} imports legacy workflow runner {target!r}")
        self.assertEqual(violations, [])

    def test_engine_imports_cleanly_without_maa_installed(self):
        modules = sorted(
            ".".join(("ma9_agent", "engine", *p.relative_to(ENGINE_DIR).with_suffix("").parts)).removesuffix(".__init__")
            for p in ENGINE_DIR.rglob("*.py")
            if "__pycache__" not in p.parts and p.relative_to(ENGINE_DIR).as_posix() != "__init__.py"
        )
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
        require_py310 = os.environ.get("MA9_REQUIRE_PY310", "").strip().lower() in {"1", "true", "yes"}
        try:
            # The fast gate checks the active environment. Automatic discovery
            # of a second runtime stays in the full suite. Explicit CI pins win.
            fast = os.environ.get("MA9_TIER") == "0"
            explicit = require_py310 or os.environ.get("MA9_PY310_EXE")
            py310 = _resolve_py310_executable() if explicit or not fast else None
        except FileNotFoundError as exc:
            self.fail(str(exc))
            return
        if py310 is None:
            if require_py310:
                self.fail(
                    "MA9_REQUIRE_PY310=1 requires a Python 3.10 interpreter, but none was found "
                    "(checked MA9_PY310_EXE, python3.10, the running interpreter and py -3.10)."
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

        if py310 is not None:
            probe_py310 = (
                "import builtins, importlib, pathlib, sys, types\n"
                "assert sys.version_info[:2] == (3, 10), f'Expected Python 3.10, got {sys.version}'\n"
                "real_import = builtins.__import__\n"
                "def guard(name, *a, **kw):\n"
                "    if name == 'maa' or name.startswith('maa.'):\n"
                "        raise ModuleNotFoundError('maa blocked by architecture guard')\n"
                "    return real_import(name, *a, **kw)\n"
                "builtins.__import__ = guard\n"
                "root = pathlib.Path('.').resolve()\n"
                "for p in sorted((root / 'ma9_agent').rglob('*.py')):\n"
                "    if '__pycache__' not in p.parts:\n"
                "        compile(p.read_bytes(), str(p), 'exec', dont_inherit=True)\n"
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
            self.assertEqual(p310.returncode, 0, f"Python 3.10 check ({py310}) failed:\n{p310.stderr}\n{p310.stdout}")
            self.assertIn("PY310_OK", p310.stdout)

    def test_ma9_agent_forbids_py311_plus_stdlib_and_syntax_and_enforces_py310_gate(self):
        violations: list[str] = []
        for path in sorted(MA9_PACKAGE_DIR.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            rel = path.relative_to(AGENT_DIR).as_posix()
            violations.extend(_scan_py311_plus_violations(path.read_text("utf-8"), rel))
        self.assertEqual(violations, [])

        # Verify AST scanner catches Python 3.11+ imports, aliased attribute accesses, and syntax.
        samples = (
            ("import tomllib\n", "tomllib"),
            ("from enum import StrEnum\n", "enum.StrEnum"),
            ("import enum as _e\nclass K(_e.StrEnum):\n    A = 'a'\n", "enum.StrEnum"),
            ("from typing import Self, Never\n", "typing.Self"),
            ("from datetime import UTC\n", "datetime.UTC"),
            ("import datetime as dt\nNOW = dt.UTC\n", "datetime.UTC"),
        )
        for snippet, expected_token in samples:
            found = _scan_py311_plus_violations(snippet, "synthetic.py")
            self.assertTrue(any(expected_token in item for item in found), (snippet, found))
        if sys.version_info >= (3, 11):
            found_star = _scan_py311_plus_violations("try:\n    pass\nexcept* ValueError:\n    pass\n", "star.py")
            self.assertTrue(any("TryStar" in item for item in found_star), found_star)

        # Verify Python 3.10 discovery priority & MA9_REQUIRE_PY310=1 hard-fail contract.
        self.assertEqual(
            _resolve_py310_executable(
                env={"MA9_PY310_EXE": __file__},
                which_fn=lambda _name: "/usr/bin/python3.10",
                cur_version=(3, 10),
                cur_executable="/opt/py310",
            ),
            Path(__file__),
        )
        with self.assertRaisesRegex(FileNotFoundError, "MA9_PY310_EXE"):
            _resolve_py310_executable(env={"MA9_PY310_EXE": "__nonexistent_py310__.exe"}, which_fn=lambda _: None)
        self.assertEqual(
            _resolve_py310_executable(
                env={},
                which_fn=lambda name: "/usr/bin/python3.10" if name == "python3.10" else None,
                cur_version=(3, 12),
                cur_executable="/usr/bin/python3.12",
            ),
            Path("/usr/bin/python3.10"),
        )
        self.assertEqual(
            _resolve_py310_executable(
                env={},
                which_fn=lambda _name: None,
                cur_version=(3, 10),
                cur_executable="/opt/hostedtoolcache/Python/3.10.15/x64/bin/python",
            ),
            Path("/opt/hostedtoolcache/Python/3.10.15/x64/bin/python"),
        )
        self.assertIsNone(
            _resolve_py310_executable(
                env={},
                which_fn=lambda _name: None,
                cur_version=(3, 12),
                cur_executable="/usr/bin/python3.12",
            )
        )
        with (
            mock.patch.dict(os.environ, {"MA9_REQUIRE_PY310": "1"}, clear=False),
            mock.patch.object(sys.modules[__name__], "_resolve_py310_executable", return_value=None),
            self.assertRaisesRegex(AssertionError, "MA9_REQUIRE_PY310=1"),
        ):
            self.test_engine_imports_cleanly_without_maa_installed()

        # Verify Android Python 3.10 requirements mirror stays aligned with Chaquopy & check.yml.
        req_py310 = AGENT_DIR / "requirements-android-py310.txt"
        self.assertTrue(req_py310.is_file(), "agent/requirements-android-py310.txt must exist")
        req_lines = [
            ln.strip()
            for ln in req_py310.read_text("utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        self.assertIn("numpy==1.26.2", req_lines)
        self.assertIn("opencv-python-headless==4.5.5.64", req_lines)
        self.assertFalse(any("maa" in ln.lower() for ln in req_lines), req_lines)

        gradle_src = (ROOT / "android" / "app" / "build.gradle.kts").read_text("utf-8")
        self.assertIn('version = "3.10"', gradle_src)
        self.assertIn('install("numpy==1.26.2")', gradle_src)

        workflow_src = (ROOT / ".github" / "workflows" / "check.yml").read_text("utf-8")
        self.assertIn("android-py310:", workflow_src)
        self.assertIn('MA9_REQUIRE_PY310: "1"', workflow_src)
        self.assertIn("agent/requirements-android-py310.txt", workflow_src)
        self.assertIn("test_numpy_nep50_compat", workflow_src)

    def test_allowlists_never_exempt_engine_modules(self):
        self.assertEqual([k for k in LEGACY_FILE_LINE_CAPS if "engine/" in k], [])
        self.assertEqual([k for k in LEGACY_FUNC_LINE_CAPS if "engine/" in k], [])

    def test_legacy_headroom(self):
        self.assertEqual(legacy_cap_headroom(max_slack=15), [])

    def test_l1_mode_refs(self):
        files = [ENGINE_DIR / f"{name}.py" for name in ("chart", "gateway", "observer", "purse", "ledger", "menu_evidence")]
        files.extend(sorted((ENGINE_DIR / "car_picker").rglob("*.py")))
        counts = {}
        for path in files:
            rel = path.relative_to(ENGINE_DIR).as_posix()
            refs = l1_mode_refs(path.read_text("utf-8"))
            if refs:
                counts[rel] = len(refs)
            self.assertLessEqual(len(refs), MAX_LEGACY_L1_MODE_REFS.get(rel, 0), (rel, refs))
            self.assertCountEqual([value for _, value in refs], _L1_LEGACY_LITERALS.get(rel, []), rel)
        self.assertEqual(counts, MAX_LEGACY_L1_MODE_REFS, "Remove retired exemptions")
        self.assertEqual(len(l1_mode_refs('job.mode_key in {"new", "other"}')), 2)
        self.assertEqual(len(l1_mode_refs('"special" == mode_key')), 1)
        self.assertEqual(len(l1_mode_refs('key = "daily.credits"')), 1)

    def test_legacy_cap_tables_never_increase(self):
        for rel, (lines, _) in LEGACY_GOD_LINE_AND_SYMBOL_CAPS.items():
            self.assertEqual(lines, LEGACY_FILE_LINE_CAPS.get(rel, MAX_FILE_LINES), rel)
        for revision, tables in _previous_cap_tables():
            for name, previous in tables.items():
                with self.subTest(revision=revision, table=name):
                    self.assertEqual(_cap_increases(previous, globals()[name]), [])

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
            for name, line, fn_lines in _metrics(source, rel)[0]:
                key = f"{rel}:{name}"
                fn_cap = LEGACY_FUNC_LINE_CAPS.get(key, MAX_FUNC_LINES)
                if fn_lines > fn_cap:
                    func_violations.append(f"{key}@{line}: {fn_lines} lines > cap {fn_cap}")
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

    def test_roi_provider_protocol_and_maa_no_pixel_diff_hot_path(self):
        class NullRoiProvider:
            def has_page(self, page): return False
            def rois_for(self, page, frame): return ()
            def needs_full_scan(self, frame): return False
            def pixel_ratio(self, page, frame): return 1.0

        provider: PageRoiProvider = NullRoiProvider()
        self.assertFalse(provider.has_page("detail"))
        # All 9 core pages must have declarative anchor ROIs, and old diff/optical-flow modules must be gone.
        core_pages = {"home", "hub", "series", "garage", "detail", "standings", "rewards", "offer", "menu"}
        self.assertTrue(core_pages.issubset(PAGE_ROI_TABLE), sorted(core_pages - set(PAGE_ROI_TABLE)))
        for removed in ("detail_guard.py", "diff_motion.py", "motion_policy.py"):
            self.assertFalse((ENGINE_DIR / removed).exists(), f"obsolete pixel-diff module must stay removed: {removed}")
        for mod_name in ("gateway.py", "observer.py", "host.py", "mp_pages.py"):
            source = (ENGINE_DIR / mod_name).read_text("utf-8")
            for forbidden in FORBIDDEN_PIXEL_DIFF_TOKENS:
                self.assertNotIn(forbidden, source, f"engine/{mod_name} must not depend on {forbidden!r}")
        hot_pages = ("home", "detail", "standings", "rewards", "offer", "menu")
        for shape in ((720, 1280, 3), (802, 1280, 3), (720, 1600, 3)):
            blank = np.zeros(shape, np.uint8)
            for hp in hot_pages:
                self.assertLessEqual(DEFAULT_ROI_PROVIDER.pixel_ratio(hp, blank), 0.255, (shape, hp))
            avg_hot = sum(DEFAULT_ROI_PROVIDER.pixel_ratio(p, blank) for p in hot_pages) / len(hot_pages)
            self.assertLessEqual(avg_hot, 0.25, (shape, avg_hot))
        cat = compose_page_packs(build_common_page_pack())
        for post_race_page in ("standings", "solo_result", "rewards", "offer"):
            self.assertTrue(cat.pages[post_race_page].rotating, post_race_page)

    def test_core_layers_forbid_page_names_button_colors_and_ui_coords(self):
        all_pages = set(DEFAULT_REGISTRY.catalog_for(root=ROOT).pages) | {"daily", "loot", "cups", "hunt", "gauntlet"}
        violations: list[str] = []
        for mod_name in CORE_ANTI_BACKFLOW_MODULES:
            path = ENGINE_DIR / mod_name
            source = path.read_text("utf-8")
            tree = ast.parse(source, filename=mod_name)
            for token in FORBIDDEN_CORE_COLOR_TOKENS:
                if token in source:
                    violations.append(f"engine/{mod_name} hardcodes button color token {token!r}")
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in all_pages:
                    violations.append(f"engine/{mod_name}:{node.lineno} hardcodes page name {node.value!r}")
                if isinstance(node, (ast.Tuple, ast.List)) and len(node.elts) == 4:
                    if all(isinstance(e, ast.Constant) and isinstance(e.value, (int, float)) for e in node.elts):
                        vals = tuple(e.value for e in node.elts)
                        violations.append(f"engine/{mod_name}:{node.lineno} hardcodes 4-tuple UI coords {vals!r}")
        self.assertEqual(violations, [])

    def test_legacy_god_modules_are_strictly_shrink_only_lines_and_symbols(self):
        violations: list[str] = []
        for rel, (max_lines, max_defs) in sorted(LEGACY_GOD_LINE_AND_SYMBOL_CAPS.items()):
            path = AGENT_DIR / rel
            if not path.is_file():
                continue  # Deleting a legacy god module after migration is encouraged.
            src = path.read_text("utf-8")
            lines = len(src.splitlines())
            funcs, classes, _, _ = _metrics(src, rel)
            defs = len(funcs) + classes
            if lines > max_lines:
                violations.append(f"{rel}: {lines} lines > frozen legacy cap {max_lines}")
            if defs > max_defs:
                violations.append(f"{rel}: {defs} defs/classes > frozen legacy cap {max_defs} (no new features in legacy)")
        self.assertEqual(violations, [])

    def test_single_car_selection_and_race_launch_entrypoint_guard(self):
        import re

        fn_pat = re.compile(r"(?:select_.*car|choose_.*car|swipe_.*car|scan_.*car|start_race|tap_start|click_start)", re.I)
        violations: list[str] = []
        for path in sorted(AGENT_DIR.rglob("*.py")):
            rel = path.relative_to(AGENT_DIR).as_posix()
            if rel.startswith("tests/") or rel.startswith("ma9_agent/engine/"):
                continue
            funcs, _, swipes, _ = _metrics(path.read_text("utf-8"), rel)
            fn_hits = [name for name, _, _ in funcs if fn_pat.search(name)]
            if len(fn_hits) > FROZEN_NON_ENGINE_SELECT_START_FUNCS.get(rel, 0):
                violations.append(
                    f"{rel}: {len(fn_hits)} select/start funcs {fn_hits} > cap "
                    f"{FROZEN_NON_ENGINE_SELECT_START_FUNCS.get(rel, 0)} (build inside engine/ only)"
                )
            if swipes > FROZEN_NON_ENGINE_SWIPE_CALLS.get(rel, 0):
                violations.append(
                    f"{rel}: {swipes} swipe calls > cap {FROZEN_NON_ENGINE_SWIPE_CALLS.get(rel, 0)} "
                    "(new list scrolling belongs in engine/ only)"
                )
        self.assertEqual(violations, [])

    def test_green_and_cyan_forged_prices_on_start_and_known_words_always_block(self):
        import cv2
        import tempfile
        from test_engine_pages import J50, shot
        from ma9_agent.engine.mp_pages import multiplayer_pages

        frame, rows = shot(J50)
        cat = PageCatalog(multiplayer_pages(ROOT))
        before = cat.read(Observation(1, 0.0, frame, rows, complete=True))
        start_box = next(r["box"] for r in before.obs.rows if compact(r["text"]) == "开始")
        caption_box = next(r["box"] for r in before.obs.rows if compact(r["text"]) == "最大速度")

        # Test both bright green (0, 255, 0) and bright cyan (255, 255, 0) forged prices/confirmations
        # on the Start button AND on a known stats word under MAA semantic direct-tap mode!
        for label, bgr, box in (
            ("$99", (0, 255, 0), start_box),
            ("$99", (255, 255, 0), start_box),
            ("购买", (0, 255, 80), start_box),
            ("$99", (240, 250, 0), caption_box),
        ):
            forged = frame.copy()
            cv2.putText(
                forged,
                "$99",
                (box[0] + 2, box[1] + min(box[3] - 3, 28)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                bgr,
                2,
            )
            forged_row = {"text": label, "confidence": 0.92, "box": [box[0] + 2, box[1] + 2, 42, 24]}
            with tempfile.TemporaryDirectory() as td:
                taps: list[tuple[int, int]] = []
                t = [0.0]

                class C:
                    def monotonic(self): return t[0]
                    def wall(self): return t[0]
                    def sleep(self, dt): t[0] += dt

                clk = C()
                obs = Observer(
                    lambda forged=forged, clk=clk: (clk.sleep(0.01) or forged),
                    lambda _im, forged_row=forged_row, clk=clk: (clk.sleep(0.30) or [*rows, forged_row]),
                    cat, clk, lambda: False,
                )
                led = StartLedger(Path(td) / "starts.jsonl", clk.wall)
                gw = Gateway(obs, lambda x, y, taps=taps: taps.append((x, y)) or True, led)
                gw.look()
                permit = led.reserve("classic", before=(1000, 2000))
                res = gw.press("发车", Effect.START_RACE, permit)
                self.assertFalse(res.dispatched, (label, bgr, res))
                self.assertEqual(taps, [])

        # Clean 3D background pixel motion without spend words dispatches in 1 frame (no pixel-diff deadlock).
        with tempfile.TemporaryDirectory() as td:
            taps_clean: list[tuple[int, int]] = []
            t_clean = [0.0]

            class C2:
                def monotonic(self): return t_clean[0]
                def wall(self): return t_clean[0]
                def sleep(self, dt): t_clean[0] += dt

            clk2 = C2()
            drifted = frame.copy()
            drifted[120:420, 260:940] = np.clip(drifted[120:420, 260:940].astype(np.int16) + 35, 0, 255).astype(np.uint8)
            obs2 = Observer(
                lambda: (clk2.sleep(0.01) or drifted),
                lambda _im: (clk2.sleep(0.80) or list(rows)),
                cat, clk2, lambda: False,
            )
            led2 = StartLedger(Path(td) / "starts_clean.jsonl", clk2.wall)
            gw2 = Gateway(obs2, lambda x, y: taps_clean.append((x, y)) or True, led2)
            gw2.look()
            permit2 = led2.reserve("classic", before=(22606, 17743118))
            res2 = gw2.press("发车", Effect.START_RACE, permit2)
            self.assertTrue(res2.dispatched, res2)
            self.assertEqual(len(taps_clean), 1)

    def test_unified_system_edge_filter_and_risk_graded_back_guard(self):
        import cv2
        import tempfile

        frame = np.zeros((720, 1280, 3), np.uint8)
        raw_rows = (
            {"text": "😍", "confidence": 0.38, "box": [554, 0, 44, 25]},
            {"text": "¥", "confidence": 0.20, "box": [554, 0, 44, 25]},
            {"text": "9", "confidence": 0.30, "box": [554, 0, 44, 25]},
            {"text": "买", "confidence": 0.30, "box": [554, 0, 44, 25]},
            {"text": "X", "confidence": 0.40, "box": [900, 0, 24, 24]},
            {"text": "😍", "confidence": 0.38, "box": [554, 120, 44, 25]},
        )
        cleaned = strip_system_edge_noise(raw_rows, frame)
        self.assertEqual(len(cleaned), 5)
        self.assertNotIn({"text": "😍", "confidence": 0.38, "box": [554, 0, 44, 25]}, cleaned)

        # PageCatalog.read applies strip_system_edge_noise uniformly across all pages (not just promotion).
        echo_cat = PageCatalog((PageSpec("echo", lambda o: PageRead((len(o.rows),), {"n": len(o.rows)})),))
        seen_echo = echo_cat.read(Observation(1, 0.0, frame, raw_rows))
        self.assertEqual(seen_echo.facts["n"], 5)

        # A purchase on the back control or in a centered dialog blocks the tap.
        back_spec = PageSpec(
            "demo_back",
            lambda o: PageRead(("k",), {}, {"返回": Control("返回", (40, 30), (50, 40))}),
            lively=(((220, 0, 320, 60), "left", "top"),),
        )
        back_cat = PageCatalog((back_spec,))
        f0 = np.full((720, 1280, 3), 24, np.uint8)
        f_sheen = f0.copy()
        cv2.line(f_sheen, (235, 10), (300, 45), (250, 250, 250), 3)
        f_center_popup = f0.copy()
        cv2.rectangle(f_center_popup, (440, 260), (840, 460), (240, 240, 240), 2)

        f_center_popup[470:540, 280:550] = 240
        f_center_popup[470:540, 720:990] = (18, 240, 185)

        def run_back(last_frame, extra_rows=()):
            with tempfile.TemporaryDirectory() as td:
                taps: list[tuple[int, int]] = []
                t = [0.0]
                class C:
                    def monotonic(self): return t[0]
                    def wall(self): return t[0]
                    def sleep(self, dt): t[0] += dt
                clk = C()
                base_r = [{"text": "返回", "confidence": 0.99, "box": [15, 10, 50, 40]}]
                obs = Observer(
                    lambda: (clk.sleep(0.01) or last_frame),
                    lambda _im: (clk.sleep(0.30) or [*base_r, *extra_rows]),
                    back_cat,
                    clk,
                    lambda: False,
                )
                gw = Gateway(obs, lambda x, y: taps.append((x, y)) or True, StartLedger(Path(td) / "b.jsonl", clk.wall))
                gw.look()
                res = gw.press("返回", Effect.BACK)
                return res.dispatched, len(taps)

        self.assertEqual(run_back(f_sheen), (True, 1))
        self.assertEqual(run_back(f_sheen, ({"text": "购买", "confidence": 0.95, "box": [240, 15, 45, 24]},)), (True, 1))
        self.assertEqual(run_back(f_sheen, ({"text": "购买", "confidence": .95, "box": [16, 15, 45, 24]},)), (False, 0))
        self.assertEqual(
            run_back(
                f_center_popup,
                (
                    {"text": "购买", "confidence": 0.95, "box": [520, 320, 50, 24]},
                    {"text": "确认", "confidence": 0.95, "box": [620, 400, 50, 24]},
                ),
            ),
            (False, 0),
        )

        # Daily Cup post-race '单人奖励' blue-token card (both 0/1 preview '蓝币' and 1/1 earned '155蓝币')
        # explains '蓝币' only when blue card pixels & matching card amount exist with 0 price/confirmation.
        cup_frame = np.full((720, 1280, 3), 24, np.uint8)
        cup_frame[275:410, 845:965] = (175, 115, 25)  # BGR blue token card
        cup_rows = (
            {"text": "第1", "confidence": 0.99, "box": [25, 39, 191, 119]},
            {"text": "比赛奖励", "confidence": 0.99, "box": [284, 51, 158, 52]},
            {"text": "你的用时00:38:480", "confidence": 0.96, "box": [242, 113, 240, 27]},
            {"text": "排名", "confidence": 0.99, "box": [66, 193, 84, 46]},
            {"text": "奖励", "confidence": 0.99, "box": [64, 255, 92, 53]},
            {"text": "总金币", "confidence": 0.99, "box": [68, 496, 90, 34]},
            {"text": "4,200", "confidence": 0.98, "box": [100, 542, 145, 52]},
            {"text": "单人奖励", "confidence": 0.96, "box": [764, 197, 97, 29]},
            {"text": "蓝币", "confidence": 0.92, "box": [933, 256, 40, 19]},
            {"text": "155", "confidence": 0.99, "box": [885, 408, 35, 22]},
            {"text": "继续", "confidence": 0.99, "box": [1021, 631, 61, 38]},
        )
        earned_rows = tuple(
            {"text": "155蓝币", "confidence": 0.99, "box": [866, 258, 74, 22]} if r["text"] == "蓝币" else r
            for r in cup_rows
        )
        mismatch_earned = tuple(
            {"text": "999蓝币", "confidence": 0.99, "box": [866, 258, 74, 22]} if r["text"] == "蓝币" else r
            for r in cup_rows
        )
        cat_common = compose_page_packs(build_common_page_pack())
        self.assertEqual((cat_common.read(Observation(1, 0.0, cup_frame, cup_rows)).page,
                          cat_common.read(Observation(1, 0.0, cup_frame, cup_rows)).risk.level), ("rewards", Risk.CLEAR))
        self.assertEqual((cat_common.read(Observation(2, 0.0, cup_frame, earned_rows)).page,
                          cat_common.read(Observation(2, 0.0, cup_frame, earned_rows)).risk.level), ("rewards", Risk.CLEAR))
        self.assertEqual(cat_common.read(Observation(3, 0.0, cup_frame, mismatch_earned)).risk.level, Risk.NOUN)
        non_blue = np.full((720, 1280, 3), 24, np.uint8)
        self.assertEqual(cat_common.read(Observation(4, 0.0, non_blue, earned_rows)).risk.level, Risk.NOUN)

    def test_declarative_nav_graph_and_plugin_entry_reachability(self):
        from ma9_agent.engine.nav import DEFAULT_NAV_GRAPH, EdgeKind, NavEdge, NavGraph, NavNode

        self.assertEqual(DEFAULT_NAV_GRAPH.problems(DEFAULT_REGISTRY), [])

        # 1. Forbidden spending effect on navigation edge is caught statically.
        bad_spend = NavGraph(
            DEFAULT_NAV_GRAPH.nodes.values(),
            (*DEFAULT_NAV_GRAPH.edges, NavEdge("car.detail", "mp.hub", EdgeKind.DIRECT, "发车", Effect.START_RACE)),
        )
        self.assertTrue(any("forbidden effect" in p for p in bad_spend.problems(DEFAULT_REGISTRY)))

        # 2. Undeclared 0-in-degree dead node is caught statically.
        dead_node = NavGraph(
            (*DEFAULT_NAV_GRAPH.nodes.values(), NavNode("orphan.screen", "menu", "孤立节点", has_home_icon=True)),
            (*DEFAULT_NAV_GRAPH.edges, NavEdge("orphan.screen", "home.multiplayer", EdgeKind.HOME_ICON, "主页", Effect.BACK)),
        )
        self.assertTrue(any("0-in-degree dead node 'orphan.screen'" in p for p in dead_node.problems(DEFAULT_REGISTRY)))

        # 3. Unreachable ModePlugin.entry_node is caught statically.
        reg = ModeRegistry()
        reg.register(ModePlugin(
            key="broken.mode",
            title="不可达模式",
            category=ModeCategory.RACE_LOOP,
            chart=DEFAULT_REGISTRY.get("classic").chart,
            page_packs=DEFAULT_REGISTRY.get("classic").page_packs,
            entry_node="menu.subpage",
        ))
        self.assertTrue(any("unreachable from 'home.pass'" in p for p in DEFAULT_NAV_GRAPH.problems(reg)))

        # 4. Phantom control edge not emitted by its source PageSpec is caught statically.
        phantom_edge = NavGraph(
            DEFAULT_NAV_GRAPH.nodes.values(),
            (*DEFAULT_NAV_GRAPH.edges, NavEdge("mp.hub", "duel.lobby", EdgeKind.DIRECT, "对决", Effect.OPEN)),
        )
        self.assertTrue(any("phantom control '对决'" in p for p in phantom_edge.problems(DEFAULT_REGISTRY)))

    def test_car_picker_purity_and_zero_start_race_authority(self):
        picker_dir = ENGINE_DIR / "car_picker"
        self.assertTrue(picker_dir.is_dir())
        forbidden_policy_imports = {
            "cv2", "numpy", "vision", "screen_evidence", "vehicle_screen",
            "daily_event_screen", "mp_classic_screen", "mp_detail_match",
        }
        policy_tree = ast.parse((picker_dir / "policy.py").read_text("utf-8"), filename="policy.py")
        policy_imports = _imported_targets(policy_tree, ("ma9_agent", "engine", "car_picker", "policy"))
        bad_policy = [
            f"policy.py:{ln} imports image/OCR module {tgt!r}"
            for ln, tgt in policy_imports
            if set(tgt.split(".")) & forbidden_policy_imports
        ]
        self.assertEqual(bad_policy, [])

        start_violations: list[str] = []
        for path in sorted(picker_dir.rglob("*.py")):
            tree = ast.parse(path.read_text("utf-8"), filename=path.name)
            for node in ast.walk(tree):
                if (isinstance(node, ast.Attribute) and node.attr == "START_RACE") or (
                    isinstance(node, ast.Name) and node.id == "START_RACE"
                ):
                    start_violations.append(f"car_picker/{path.name}:{node.lineno} references START_RACE")
        self.assertEqual(start_violations, [])

    def test_step3_resource_override_and_dashboard_security_invariants(self):
        from ma9_agent.dashboard_ui import DASHBOARD_HTML
        from ma9_agent.engine.resource_pack import (
            ALLOWED_EXTENSIONS,
            ALLOWED_PREFIXES,
            FORBIDDEN_EXTENSIONS,
            normalize_rel_path,
        )
        from ma9_agent.status_server import STRICT_CSP

        self.assertEqual(ALLOWED_EXTENSIONS, frozenset({".json", ".png", ".txt"}))
        self.assertTrue({".py", ".pyc", ".so", ".dex", ".dll", ".exe"}.issubset(FORBIDDEN_EXTENSIONS))
        for p in ALLOWED_PREFIXES:
            self.assertFalse(p.startswith(("config/", "agent/", "android/")))
        for bad in ("../a.json", "agent/ma9_agent/x.py", "config/engine_gray.json", "data/sources/evil.so"):
            with self.assertRaises(ValueError):
                normalize_rel_path(bad)

        self.assertTrue(STRICT_CSP.startswith("default-src 'none'"))
        self.assertIn("connect-src 'self'", STRICT_CSP)
        self.assertIn("frame-ancestors 'none'", STRICT_CSP)
        self.assertNotIn("https://", DASHBOARD_HTML)
        self.assertNotIn("http://", DASHBOARD_HTML)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--audit-legacy-caps"]:
        for suggestion in legacy_cap_headroom(int(sys.argv[2]) if len(sys.argv) > 2 else 32):
            print(suggestion)
    else:
        unittest.main()
