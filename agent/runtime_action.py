"""MaaFramework Agent entry actions for the incremental runtime migration."""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction

from ma9_agent.runtime_config import RuntimeConfig
from ma9_agent.garage_profile import load_profile, owned_vehicle_ids
from ma9_agent.vehicle_recognizer import available_candidates, recognize_visible
from ma9_agent.selection_runtime import frame_of, ocr_roi, select_recommended
from ma9_agent.vehicle_location_test import run_location_test
from ma9_agent.duel_map_screen import read_five_tracks
from ma9_agent.duel_vehicle_runtime import scan as scan_duel_vehicles
from ma9_agent.duel_defense_setup import run_defense_setup
from ma9_agent.account_conflict import account_conflict_from_ocr


@AgentServer.custom_action("ma9_account_conflict_diagnose")
class AccountConflictDiagnoseAction(CustomAction):
    """Recognize another-device login and leave recovery to the caller."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del argv
        root = find_project_root()
        frame = frame_of(context)
        report = account_conflict_from_ocr(ocr_roi(context, frame, (140, 200, 1000, 330)))
        destination = root / "debug/account_conflict_live.json"
        destination.parent.mkdir(exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"event": "ma9_account_conflict", **report}, ensure_ascii=False), flush=True)
        return report["detected"]


@AgentServer.custom_action("ma9_account_conflict_recover")
class AccountConflictRecoverAction(CustomAction):
    """Close a confirmed other-device login popup so navigation can restart."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del argv
        root = find_project_root()
        report = account_conflict_from_ocr(
            ocr_roi(context, frame_of(context), (140, 200, 1000, 330)))
        clicked = False
        if report["detected"]:
            clicked = bool(context.tasker.controller.post_click(1090, 244).wait().succeeded)
        report = {**report, "clicked_close": clicked,
                  "reenter_entry": "对决_资格赛入口" if clicked else None}
        destination = root / "debug/account_conflict_live.json"
        destination.parent.mkdir(exist_ok=True)
        destination.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"event": "ma9_account_conflict_recover", **report},
                         ensure_ascii=False), flush=True)
        return clicked


def find_project_root() -> Path:
    configured = os.environ.get("MA9_PROJECT_ROOT")
    if configured:
        root = Path(configured).resolve()
        if (root / "data/multiplayer_profile.json").is_file():
            return root
        raise FileNotFoundError(f"MA9_PROJECT_ROOT does not contain runtime data: {root}")
    # Portable packages opt into isolation. Search the executable's ancestry
    # first so launching it from another account's cwd cannot redirect it.
    for start in (Path(sys.executable).resolve().parent, Path.cwd(),
                  Path(__file__).resolve().parent):
        for candidate in (start, *start.parents):
            if (candidate / ".ma9-portable-root").is_file():
                if not (candidate / "data/multiplayer_profile.json").is_file():
                    raise FileNotFoundError(f"MA9 portable root does not contain runtime data: {candidate}")
                return candidate
    candidates: list[Path] = []
    for start in (Path.cwd(), Path(sys.executable).resolve().parent,
                  Path(__file__).resolve().parent):
        candidates.extend((start, *start.parents))
    candidates = list(dict.fromkeys(candidates))
    valid = [path for path in candidates if (path / "data/multiplayer_profile.json").is_file()]
    # During local development the distributable lives in MA9/install while the
    # account strategy remains in MA9/config. Prefer the same account root as GUI.
    for candidate in valid:
        if (candidate / "config/garage.json").is_file():
            return candidate
    if valid:
        return valid[0]
    raise FileNotFoundError("cannot locate MA9 runtime data; set MA9_PROJECT_ROOT")


@AgentServer.custom_action("ma9_runtime_validate")
class RuntimeValidateAction(CustomAction):
    """Validate data sources before the runtime controller takes over a task."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del context
        config = RuntimeConfig.load(find_project_root())
        params = json.loads(argv.custom_action_param or "null")
        print(
            json.dumps(
                {
                    "event": "ma9_runtime_validated",
                    "params": params,
                    **config.summary(),
                },
                ensure_ascii=False,
            )
        )
        return True


@AgentServer.custom_action("ma9_selection_diagnose")
class SelectionDiagnoseAction(CustomAction):
    """Read one game frame and report the selection/detail state without input."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del argv
        frame = context.tasker.controller.post_screencap().get(wait=True)
        checks = {
            "selection_owned_on": "多人准备_仅拥有已开启",
            "selection_owned_off": "多人准备_开启仅拥有",
            "detail_touchdrive_on_start_visible": "TouchDrive_已开启",
        }
        hits = {}
        for label, node in checks.items():
            result = context.run_recognition(node, frame)
            hits[label] = bool(result and result.hit)
        if hits["selection_owned_on"] and not hits["selection_owned_off"]:
            state = "selection_owned_on"
        elif hits["selection_owned_off"] and not hits["selection_owned_on"]:
            state = "selection_owned_off"
        elif hits["detail_touchdrive_on_start_visible"]:
            state = "detail_ready"
        else:
            state = "unknown"
        report = {
            "event": "ma9_selection_diagnosis",
            "time": datetime.now().isoformat(timespec="seconds"),
            "state": state,
            "checks": hits,
            "image_size": [int(frame.shape[1]), int(frame.shape[0])],
        }
        destination = find_project_root() / "debug" / "selection_diagnostic.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False), flush=True)
        return state != "unknown"


@AgentServer.custom_action("ma9_vehicle_recognize")
class VehicleRecognizeAction(CustomAction):
    """List visible recommended vehicles without clicking or inferring fuel."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del argv
        config = RuntimeConfig.load(find_project_root())
        frame = context.tasker.controller.post_screencap().get(wait=True)
        states = {
            "owned_on": "多人准备_仅拥有已开启",
            "owned_off": "多人准备_开启仅拥有",
        }
        matched = {key: bool((result := context.run_recognition(node, frame)) and result.hit)
                   for key, node in states.items()}
        state = "owned_on" if matched["owned_on"] else "owned_off" if matched["owned_off"] else "unknown"
        garage_path = config.project_root / "config/garage.json"
        garage = load_profile(garage_path) if garage_path.is_file() else None
        owned_ids = owned_vehicle_ids(garage) if garage is not None else None
        candidates, missing = available_candidates(config.project_root, config.rotation, owned_ids)
        visible = recognize_visible(context, frame, candidates) if state != "unknown" else []
        report = {
            "event": "ma9_visible_vehicles",
            "time": datetime.now().isoformat(timespec="seconds"),
            "state": state,
            "visible": visible,
            "template_count": len(candidates),
            "garage_filter": "owned_profile" if garage is not None else "none",
            "garage_owned_count": len(owned_ids) if owned_ids is not None else None,
            "missing_template_count": len(missing),
            "missing_templates": missing,
            "note": "Only names and positions are recognized; ownership, fuel, and eligibility require separate checks.",
        }
        destination = config.project_root / "debug" / "vehicle_recognition.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False), flush=True)
        return state != "unknown"


@AgentServer.custom_action("ma9_select_recommended")
class SelectRecommendedAction(CustomAction):
    """Apply the account's full priority list with OCR, then resume the loop."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        config = RuntimeConfig.load(find_project_root())
        if config.selection_strategy is None:
            return False
        params = json.loads(argv.custom_action_param or "{}")
        player_league = params["player_league"]
        catalog = json.loads((config.project_root / "data/generated/vehicle_catalog.json").read_text(encoding="utf-8"))
        result = select_recommended(context, config.project_root, player_league,
                                    catalog, config.rotation, config.selection_strategy)
        prefix = argv.node_name.removesuffix("推荐选车入口")
        round_prefix = prefix.split("服务器恢复", 1)[0]
        server_close = round_prefix + "服务器错误关闭"
        if result["status"] not in {"selected", "fallback"}:
            frame = context.tasker.controller.post_screencap().get(wait=True)
            server = context.run_recognition(server_close, frame)
            if server and server.hit:
                result["status"] = "server_error"
        destination = config.project_root / "debug" / "selection_runtime.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"event": "ma9_selection_runtime", **result}, ensure_ascii=False), flush=True)
        interrupts = [round_prefix + "广告关闭", server_close]
        if result["status"] == "server_error":
            return context.override_next(argv.node_name, [server_close])
        if result["status"] == "selected":
            return context.override_next(argv.node_name,
                                         [*interrupts, prefix + "确认准备并开始",
                                          prefix + "原地开启TouchDrive"])
        if result["status"] == "fallback":
            return context.override_next(argv.node_name, [*interrupts, prefix + "倒序兜底_入口"])
        return False


@AgentServer.custom_action("ma9_vehicle_location_test")
class VehicleLocationTestAction(CustomAction):
    """Locate one chosen car and stop on its details without starting a race."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del argv
        root = find_project_root()
        request_path = root / "config/vehicle_search_test.json"
        request = json.loads(request_path.read_text(encoding="utf-8"))
        catalog = json.loads((root / "data/generated/vehicle_catalog.json").read_text(encoding="utf-8"))
        rotation = json.loads((root / "data/generated/champion_rotation.json").read_text(encoding="utf-8"))
        garage = load_profile(root / "config/garage.json")
        report = run_location_test(context, catalog, rotation, garage, request)
        destination = root / "debug/vehicle_location_test.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"event": "ma9_vehicle_location_test", **report}, ensure_ascii=False), flush=True)
        return report["status"] == "found"


@AgentServer.custom_action("ma9_duel_read_tracks")
class DuelReadTracksAction(CustomAction):
    """Read all five ordered map pairs from the current lineup without input."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del argv
        root = find_project_root()
        reference = json.loads((root / "data/generated/duel_auto_candidates.json").read_text(encoding="utf-8"))
        report = read_five_tracks(ocr_roi(context, frame_of(context), (55, 165, 1190, 160)), reference)
        destination = root / "debug/duel_tracks_live.json"
        destination.parent.mkdir(exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"event": "ma9_duel_tracks", **report}, ensure_ascii=False), flush=True)
        return report["complete"]


@AgentServer.custom_action("ma9_duel_vehicle_scan")
class DuelVehicleScanAction(CustomAction):
    """Scan one Duel class, optionally opening or assigning a named vehicle."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        root = find_project_root()
        params = json.loads(argv.custom_action_param or "{}")
        if params.get("request_file"):
            request_path = (root / "config" / params["request_file"]).resolve()
            if request_path.parent != (root / "config").resolve():
                raise ValueError("Duel request must be a file in config")
            params = json.loads(request_path.read_text(encoding="utf-8"))
        catalog = json.loads((root / "data/generated/vehicle_catalog.json").read_text(encoding="utf-8"))
        report = scan_duel_vehicles(context, params.get("class", "D"), catalog["vehicles"],
                                    target_id=params.get("vehicle_id"),
                                    choose=params.get("choose", False),
                                    max_pages=params.get("max_pages", 25),
                                    expected_performance=params.get("performance"),
                                    expected_stars=params.get("stars"))
        destination = root / "debug/duel_vehicle_scan_live.json"
        destination.parent.mkdir(exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"event": "ma9_duel_vehicle_scan", **report}, ensure_ascii=False), flush=True)
        return report["status"] in {"edge_reached", "class_boundary", "detail_verified", "assigned"}


@AgentServer.custom_action("ma9_duel_defense_setup")
class DuelDefenseSetupAction(CustomAction):
    """Plan or assign all five qualification-defense cars without starting."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        params = json.loads(argv.custom_action_param or "{}")
        try:
            report = run_defense_setup(context, find_project_root(), params)
        except Exception as exc:
            print(json.dumps({"event": "ma9_duel_defense_setup",
                              "status": "stopped", "error": str(exc),
                              "starts_race": False}, ensure_ascii=False), flush=True)
            return False
        print(json.dumps({"event": "ma9_duel_defense_setup",
                          "status": report["status"],
                          "mode": report["mode"],
                          "vehicle_class": report["vehicle_class"],
                          "assigned": len(report["assigned"]),
                          "starts_race": False}, ensure_ascii=False), flush=True)
        return report["status"] in {"planned", "five_assigned", "already_configured"}


@AgentServer.custom_action("ma9_duel_slot_test")
class DuelSlotTestAction(CustomAction):
    """Locate a user-confirmed test car from the current defensive slot only."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del argv  # No GUI override may enable choosing or redirect input files.
        from ma9_agent.duel_slot_test import run_slot_test
        try:
            report, destination = run_slot_test(context, find_project_root())
        except Exception as error:
            print(json.dumps({"event": "ma9_duel_slot_test_error",
                              "error": str(error), "starts_race": False},
                             ensure_ascii=False), flush=True)
            return False
        print(json.dumps({"event": "ma9_duel_slot_test", "status": report["status"],
                          "report_file": str(destination), "starts_race": False},
                         ensure_ascii=False), flush=True)
        return report["status"] == "located"


@AgentServer.custom_action("ma9_duel_slot_assign_test")
class DuelSlotAssignTestAction(CustomAction):
    """Assign one explicitly confirmed car and stop on the verified same slot."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del argv  # Mode and request filename are fixed by this distinct entry.
        from ma9_agent.duel_slot_test import run_slot_test
        try:
            report, destination = run_slot_test(context, find_project_root(), choose=True)
        except Exception as error:
            print(json.dumps({"event": "ma9_duel_slot_assign_test_error",
                              "error": str(error), "starts_race": False},
                             ensure_ascii=False), flush=True)
            return False
        print(json.dumps({"event": "ma9_duel_slot_assign_test", "status": report["status"],
                          "report_file": str(destination), "starts_race": False},
                         ensure_ascii=False), flush=True)
        return (report["status"] == "assigned"
                and report.get("assignment_complete") is True
                and report.get("starts_race") is False)


@AgentServer.custom_action("ma9_duel_slot_verify")
class DuelSlotVerifyAction(CustomAction):
    """Inspect the configured current slot; never execute assignment."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del argv
        from ma9_agent.duel_slot_verify import verify_current_slot
        try:
            report, destination = verify_current_slot(context, find_project_root())
        except Exception as error:
            print(json.dumps({"event": "ma9_duel_slot_verify_error", "error": str(error),
                              "read_only": True, "starts_race": False}, ensure_ascii=False), flush=True)
            return False
        print(json.dumps({"event": "ma9_duel_slot_verify", "status": report["status"],
                          "report_file": str(destination), "read_only": True,
                          "starts_race": False}, ensure_ascii=False), flush=True)
        return (report["status"] == "lineup_verified"
                and report.get("configuration_verified") is True
                and report.get("read_only") is True
                and report.get("selection_attempted") is False
                and report.get("starts_race") is False)


@AgentServer.custom_action("ma9_duel_lineup_maps_test")
class DuelLineupMapsTestAction(CustomAction):
    """Read five defensive map pairs in the isolated account root, without input."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del argv  # The GUI cannot redirect files, choose a car or change the mode.
        from ma9_agent.duel_lineup_maps_test import run_lineup_maps_test
        try:
            report, destination = run_lineup_maps_test(context, find_project_root())
        except Exception as error:
            print(json.dumps({"event": "ma9_duel_lineup_maps_test_error",
                              "error": str(error), "read_only": True,
                              "selection_attempted": False, "starts_race": False},
                             ensure_ascii=False), flush=True)
            return False
        print(json.dumps({"event": "ma9_duel_lineup_maps_test",
                          "status": report["status"], "maps_verified": report["maps_verified"],
                          "expanded_slot": report["expanded_slot"], "tracks": report["tracks"],
                          "report_file": str(destination), "read_only": True,
                          "selection_attempted": False, "starts_race": False},
                         ensure_ascii=False), flush=True)
        return (report["status"] == "verified"
                and report.get("maps_verified") is True
                and report.get("stable") is True
                and report.get("read_only") is True
                and report.get("selection_attempted") is False
                and report.get("starts_race") is False)


@AgentServer.custom_action("ma9_duel_home_zone")
class DuelHomeZoneAction(CustomAction):
    """Start a one-use read-only zone session from the current home page."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del argv
        from ma9_agent.duel_zone_session import start_zone_session
        try:
            report, destination = start_zone_session(context, find_project_root())
        except Exception as error:
            print(json.dumps({"event": "ma9_duel_home_zone_error", "error": str(error),
                              "read_only": True, "selection_attempted": False,
                              "starts_race": False}, ensure_ascii=False), flush=True)
            return False
        print(json.dumps({"event": "ma9_duel_home_zone", "status": report["status"],
                          "selected_zone": report.get("selected_zone"),
                          "report_file": str(destination), "read_only": True,
                          "starts_race": False}, ensure_ascii=False), flush=True)
        return (report.get("status") == "zone_ready" and report.get("zone_verified") is True
                and report.get("session_ready") is True and report.get("selected_zone") in {"五区", "四区"}
                and report.get("read_only") is True and report.get("selection_attempted") is False
                and report.get("starts_race") is False)


@AgentServer.custom_action("ma9_duel_zone_candidates")
class DuelZoneCandidatesAction(CustomAction):
    """Read new lineup maps and preview candidates for the same zone session."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del argv
        from ma9_agent.duel_zone_session import finish_zone_candidates
        try:
            report, destination = finish_zone_candidates(context, find_project_root())
        except Exception as error:
            print(json.dumps({"event": "ma9_duel_zone_candidates_error", "error": str(error),
                              "read_only": True, "selection_attempted": False,
                              "starts_race": False}, ensure_ascii=False), flush=True)
            return False
        print(json.dumps({"event": "ma9_duel_zone_candidates", "status": report["status"],
                          "selected_zone": report.get("selected_zone"),
                          "report_file": str(destination), "read_only": True,
                          "starts_race": False}, ensure_ascii=False), flush=True)
        return (report.get("status") == "candidates_ready" and report.get("zone_verified") is True
                and report.get("maps_verified") is True and report.get("selected_zone") in {"五区", "四区"}
                and report.get("read_only") is True and report.get("selection_attempted") is False
                and report.get("starts_race") is False)


@AgentServer.custom_action("ma9_duel_garage_survey")
class DuelGarageSurveyAction(CustomAction):
    """Collect an isolated garage using only allowed class tabs and swipes."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del argv
        from ma9_agent.duel_garage_survey import run_garage_survey
        try:
            report, destination = run_garage_survey(context, find_project_root())
        except Exception as error:
            print(json.dumps({"event": "ma9_duel_garage_survey_error", "error": str(error),
                              "navigation_attempted": None, "selection_attempted": False,
                              "starts_race": False, "allocation_ready": False},
                             ensure_ascii=False), flush=True)
            return False
        print(json.dumps({"event": "ma9_duel_garage_survey", "status": report["status"],
                          "traversal_finished": report["traversal_finished"],
                          "unique_vehicle_count": report["unique_vehicle_count"],
                          "navigation_attempted": report["navigation_attempted"],
                          "coverage_complete": False, "allocation_ready": False,
                          "selection_attempted": False, "starts_race": False,
                          "report_file": str(destination)}, ensure_ascii=False), flush=True)
        return (report.get("status") == "review_required" and report.get("traversal_finished") is True
                and report.get("browse_only") is True and report.get("coverage_complete") is False
                and report.get("allocation_ready") is False and report.get("selection_attempted") is False
                and report.get("starts_race") is False
                and all(item.get("allowed") is True for item in report.get("input_attempts", [])))


@AgentServer.custom_action("ma9_duel_garage_page_probe")
class DuelGaragePageProbeAction(CustomAction):
    """Fixed readonly current-page diagnostic; GUI arguments cannot enable input."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del argv
        from ma9_agent.duel_garage_survey import run_garage_page_probe
        try:
            report, destination = run_garage_page_probe(context, find_project_root())
        except Exception as error:
            print(json.dumps({"event": "ma9_duel_garage_page_error", "error": str(error)},
                             ensure_ascii=False), flush=True)
            return False
        print(json.dumps({"event": "ma9_duel_garage_page_probe", "status": report["status"],
                          "report_file": str(destination)}, ensure_ascii=False), flush=True)
        return (report.get("status") == "observed" and report.get("stable") is True
                and report.get("read_only") is True and report.get("profile_updated") is False
                and report.get("navigation_attempted") is False
                and report.get("selection_attempted") is False and report.get("starts_race") is False
                and report.get("coverage_complete") is False and report.get("allocation_ready") is False
                and report.get("input_attempts") == []
                and isinstance(report.get("confirmed_records"), list) and bool(report["confirmed_records"])
                and type(report.get("captures")) is int and 4 <= report["captures"] <= 10)


@AgentServer.custom_action("ma9_duel_garage_remainder")
class DuelGarageRemainderAction(CustomAction):
    """Collect only B/C/D; arguments cannot expand scope or enable selection."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        del argv
        from ma9_agent.duel_garage_survey import run_garage_remainder
        try:
            report, destination = run_garage_remainder(context, find_project_root())
        except Exception as error:
            print(json.dumps({"event": "ma9_duel_garage_remainder_error", "error": str(error)},
                             ensure_ascii=False), flush=True)
            return False
        print(json.dumps({"event": "ma9_duel_garage_remainder", "status": report["status"],
                          "report_file": str(destination)}, ensure_ascii=False), flush=True)
        summaries = report.get("classes")
        return (report.get("status") == "review_required"
                and report.get("scope_classes") == ["B", "C", "D"]
                and report.get("scope_traversal_finished") is True
                and report.get("traversal_finished") is False
                and report.get("browse_only") is True
                and report.get("navigation_attempted") is True
                and report.get("coverage_complete") is False and report.get("allocation_ready") is False
                and report.get("selection_attempted") is False and report.get("starts_race") is False
                and isinstance(summaries, dict) and set(summaries) == {"B", "C", "D"}
                and all(isinstance(item, dict) and item.get("claimed_scan_complete") is True
                        and item.get("status") in ("class_boundary", "edge_reached")
                        for item in summaries.values())
                and isinstance(report.get("input_attempts"), list)
                and bool(report["input_attempts"])
                and all(isinstance(item, dict) and item.get("allowed") is True
                        and item.get("kind") in ("click", "swipe")
                        and item.get("class") in ("B", "C", "D")
                        for item in report["input_attempts"]))


@AgentServer.custom_action("ma9_td_race_run")
class TDRaceRunAction(CustomAction):
    """Run one TouchDrive race using Strategy Format v2 + multi-touch adapter."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from ma9_agent.td_hud_reader import TDHudReader, resolve_progress_template_path
        from ma9_agent.td_race_adapter import resolve_track_strategy_from_params, run_td_strategy_race

        root = find_project_root()
        params = json.loads(argv.custom_action_param or "{}")
        if not isinstance(params, dict):
            params = {}
        try:
            config = RuntimeConfig.load(root)
            source = params.get("strategy_source")
            catalog = config.load_race_strategies(source)
            strategy_doc = resolve_track_strategy_from_params(catalog, params)
            wait_for_icons = bool(params.get("wait_for_icons", False))
            tpl_path = resolve_progress_template_path(root)
            hud_reader = TDHudReader(tpl_path, detect_icons=wait_for_icons)
            summary = run_td_strategy_race(
                context,
                strategy_doc,
                hud_reader=hud_reader,
                wait_for_icons=wait_for_icons,
                max_duration_s=float(params.get("max_duration_s", 150.0)),
                start_timeout_s=float(params.get("start_timeout_s", 25.0)),
                post_race_missing_s=float(params.get("post_race_missing_s", 2.5)),
            )
        except Exception as error:
            print(
                json.dumps({"event": "ma9_td_race_error", "error": str(error)}, ensure_ascii=False),
                flush=True,
            )
            return False

        print(
            json.dumps({"event": "ma9_td_race_run", **summary.to_dict()}, ensure_ascii=False),
            flush=True,
        )
        return summary.status == "finished_race"


@AgentServer.custom_action("ma9_popup_diagnose")
class PopupDiagnoseAction(CustomAction):
    """Read-only common-popup & spending-guard classifier without input."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from ma9_agent.common_popups import classify_common_popup

        root = find_project_root()
        params = json.loads(argv.custom_action_param or "{}")
        if not isinstance(params, dict):
            params = {}
        frame = frame_of(context)
        words = ocr_roi(context, frame, (0, 0, 1280, 720))
        detection = classify_common_popup(
            words,
            frame=frame,
            bgr=True,
            allow_generic_close_x=bool(params.get("allow_generic_close_x", True)),
            allow_settlement=bool(params.get("allow_settlement", False)),
            allow_free_refill=bool(params.get("allow_free_refill", False)),
            allow_watch_ad=bool(params.get("allow_watch_ad", False)),
        )
        report = {
            "event": "ma9_popup_diagnose",
            "detected": detection is not None,
            "detection": detection.to_dict() if detection is not None else None,
            "read_only": True,
        }
        destination = root / "debug/popup_diagnose_live.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False), flush=True)
        return detection is not None


@AgentServer.custom_action("ma9_popup_dismiss_safe")
class PopupDismissSafeAction(CustomAction):
    """Safely dismiss recurring popups while enforcing the hard currency guard."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from ma9_agent.common_popups import dismiss_common_popups

        root = find_project_root()
        params = json.loads(argv.custom_action_param or "{}")
        if not isinstance(params, dict):
            params = {}
        outcome = dismiss_common_popups(
            context,
            max_rounds=int(params.get("max_rounds", 3)),
            carousel_max_swipes=int(params.get("carousel_max_swipes", 12)),
            allow_generic_close_x=bool(params.get("allow_generic_close_x", True)),
            allow_settlement=bool(params.get("allow_settlement", False)),
            allow_free_refill=bool(params.get("allow_free_refill", False)),
            allow_watch_ad=bool(params.get("allow_watch_ad", False)),
        )
        report = {"event": "ma9_popup_dismiss_safe", **outcome.to_dict()}
        destination = root / "debug/popup_dismiss_live.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False), flush=True)
        return (not outcome.aborted) and (outcome.handoff_kind is None)
