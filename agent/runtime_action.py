"""MaaFramework Agent entry actions for the incremental runtime migration."""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction

from ma9_agent.vision_nodes import recognize
from ma9_agent.runtime_config import RuntimeConfig
from ma9_agent.daily_event_options import daily_event_options
from ma9_agent.mp_options import MP_UNIVERSAL_CONFIG_NODES, resolve_mp_loop_params
from ma9_agent.task_options import action_object
from ma9_agent.ticket_workflows import run_ticket_task
from ma9_agent.garage_profile import load_profile, owned_vehicle_ids
from ma9_agent.vehicle_recognizer import available_candidates, recognize_visible
from ma9_agent.selection_runtime import frame_of, ocr_roi, select_recommended
from ma9_agent.vehicle_location_test import run_location_test
from ma9_agent.duel_map_screen import read_defense_overview, read_five_tracks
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
        from ma9_agent.mp_runtime import _emit_mp_gui_log
        from ma9_agent.mp_control import stopping

        if stopping(context):
            return False
        root = find_project_root()
        config = RuntimeConfig.load(root)
        params = json.loads(argv.custom_action_param or "null")
        if params == {"mode": "configuration_only"}:
            try:
                frame = context.tasker.controller.post_screencap().get(wait=True)
                height, width = frame.shape[:2]
            except Exception:
                _emit_mp_gui_log(context, "截图失败，请检查 MuMu 本地 ADB 和连接的模拟器实例")
                return False
            if stopping(context):
                return False
            from ma9_agent.viewport import ViewportLayout

            layout_ok = bool(height and width > height and height >= 720 and frame.max() >= 8)
            is_standard_16_9 = bool(height and abs(width * 9 - height * 16) <= 16)
            if layout_ok:
                try:
                    ViewportLayout.from_frame(frame)
                except ValueError:
                    layout_ok = False
            if not layout_ok:
                _emit_mp_gui_log(context, f"收到 {width}×{height}，请检查黑屏、横屏比例（推荐 16:9，兼容宽屏/平板）及截图方式，短边至少 720")
                return False
            path = root / "config/mp_car_selection_strategy.json"
            source = "内置"
            if path.exists():
                try:
                    doc = json.loads(path.read_text("utf8"))
                    if (not isinstance(doc, dict) or doc.get("schema_version") != 1
                            or not isinstance(doc.get("leagues"), dict) or not doc["leagues"]
                            or not all(isinstance(v, list) and all(isinstance(x, str) for x in v)
                                       for v in doc["leagues"].values())):
                        raise ValueError
                except (OSError, ValueError):
                    _emit_mp_gui_log(context, "个人车单无法读取，请用车单编辑器检查配置或恢复备份")
                    return False
                source = "个人"
            note = "控制器输出" if is_standard_16_9 else "控制器输出 · 已适配宽屏/平板画布"
            _emit_mp_gui_log(context, f"截图 {width}×{height}（{note}），使用{source}车单。请确认简体中文，再做仅选车预演")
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
        frame = frame_of(context)
        checks = {
            "selection_owned_on": "多人准备_仅拥有已开启",
            "selection_owned_off": "多人准备_开启仅拥有",
            "detail_touchdrive_on_start_visible": "TouchDrive_已开启",
        }
        hits = {}
        for label, node in checks.items():
            result = recognize(context, node, frame)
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
        frame = frame_of(context)
        states = {
            "owned_on": "多人准备_仅拥有已开启",
            "owned_off": "多人准备_开启仅拥有",
        }
        matched = {key: bool((result := recognize(context, node, frame)) and result.hit)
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
            frame = frame_of(context)
            server = recognize(context, "服务器错误关闭", frame)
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
        frame = frame_of(context)
        region = ocr_roi(context, frame, (55, 165, 1190, 160))
        report = read_five_tracks(region, reference)
        if not report["complete"]:
            page = ocr_roi(context, frame, (0, 0, 1280, 720))
            report = read_defense_overview(page, region, reference) or report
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
        from ma9_agent.track_recognizer import (
            TrackRecognizer,
            load_multiplayer_extra_tracks,
            recognize_mp_track_before_race,
            record_unmatched_mp_track,
        )

        root = find_project_root()
        params = json.loads(argv.custom_action_param or "{}")
        if not isinstance(params, dict):
            params = {}
        recognized_track: dict[str, Any] | None = None
        try:
            config = RuntimeConfig.load(root)
            auto_detect = bool(params.get("auto_detect_track", False))
            source = params.get("strategy_source")
            if source is None and (auto_detect or bool(params.get("multiplayer_mode", False))):
                source = "all_261"
            catalog = config.load_race_strategies(source)
            wait_for_icons = bool(params.get("wait_for_icons", False))
            enable_aerial_guard = bool(params.get("enable_aerial_guard", True))
            smart_drive_fallback = bool(params.get("smart_drive_fallback", True))

            if (
                auto_detect
                and not params.get("city")
                and not params.get("track")
                and not params.get("strategy_doc")
            ):
                extra = load_multiplayer_extra_tracks(root / "data/sources/multiplayer_tracks.json")
                recognizer = TrackRecognizer(catalog, extra_tracks=extra)
                rec = recognize_mp_track_before_race(
                    context,
                    recognizer,
                    timeout_s=float(params.get("track_detect_timeout_s", 18.0)),
                )
                recognized_track = rec.to_dict()
                allowed_raw = params.get("allowed_statuses")
                allowed = tuple(allowed_raw) if allowed_raw is not None else ("scouted", "verified_live")
                if rec.matched and rec.city and rec.track:
                    strategy_doc = catalog.get(rec.city, rec.track, allowed_statuses=allowed, allow_leaf_fallback=False)
                else:
                    strategy_doc = None
                if strategy_doc is None and (rec.city or rec.raw_text):
                    record_unmatched_mp_track(root / "debug/mp_unmatched_tracks.jsonl", rec)
            else:
                strategy_doc = resolve_track_strategy_from_params(catalog, params)

            tpl_path = resolve_progress_template_path(root)
            hud_reader = TDHudReader(
                tpl_path,
                detect_icons=wait_for_icons or enable_aerial_guard or smart_drive_fallback,
                detect_minimap=smart_drive_fallback,
            )
            summary = run_td_strategy_race(
                context,
                strategy_doc,
                hud_reader=hud_reader,
                wait_for_icons=wait_for_icons,
                enable_aerial_guard=enable_aerial_guard,
                smart_drive_fallback=smart_drive_fallback,
                progress_stall_fallback_s=float(params.get("progress_stall_fallback_s", 9.0)),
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

        payload = {"event": "ma9_td_race_run", **summary.to_dict()}
        if recognized_track is not None:
            payload["recognized_track"] = recognized_track
        print(json.dumps(payload, ensure_ascii=False), flush=True)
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
        if params.get("return_home") is True:
            from ma9_agent.popup_tool import run_popup_tool
            from ma9_agent.mp_runtime import _emit_mp_gui_log

            outcome = run_popup_tool(context)
            report = {"event": "ma9_popup_dismiss_safe", **outcome}
            destination = root / "debug/popup_dismiss_live.json"
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            reason = outcome["reason"]
            message = {
                "home": "已确认返回主页",
                "spend_guard": "检测到消费提示，请人工核对",
                "concurrent_login": "其他设备正在登录，请核对账号",
                "race_in_progress": "正在匹配或比赛，请先完成比赛",
                "retry_exhausted": "连接仍未恢复，请检查网络",
                "stopped": "已停止",
            }.get(reason, "未确认主页，请检查当前画面")
            _emit_mp_gui_log(context, f"[处理弹窗] {message}（{reason}）", enabled=True)
            return outcome["success"]
        outcome = dismiss_common_popups(
            context,
            stop_on_spend=True,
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


@AgentServer.custom_action("ma9_gauntlet_daily_diagnose")
class GauntletDailyDiagnoseAction(CustomAction):
    """Read-only Gauntlet daily screen classification & next-step advice without input."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from ma9_agent.gauntlet_daily_fsm import (
            GauntletDailyMode,
            GauntletDailyPolicy,
            GauntletDailyStateMachine,
            GauntletScreenState,
            observe_gauntlet_screen,
        )

        root = find_project_root()
        params = json.loads(argv.custom_action_param or "{}")
        if not isinstance(params, dict):
            params = {}
        config = RuntimeConfig.load(root)
        strategy_data = json.loads((root / "data/generated/duel_mea_strategy.json").read_text(encoding="utf-8"))
        catalog = config.load_race_strategies(params.get("strategy_source"))
        frame = frame_of(context)
        words = ocr_roi(context, frame, (0, 0, 1280, 720))
        obs = observe_gauntlet_screen(words, frame=frame, strategy_data=strategy_data, bgr=True)
        mode_raw = str(params.get("mode", GauntletDailyMode.OBSERVE_ONLY.value))
        policy = GauntletDailyPolicy(
            mode=GauntletDailyMode(mode_raw),
            one_race=params.get("one_race") is True,
            pause_at_three=params.get("pause_at_three") is True,
            finish_at_three=params.get("finish_at_three") is True,
            daily_blue_tickets=params.get("daily_blue_tickets") is True,
            lineup_only=params.get("lineup_only") is True,
            defense_only=params.get("defense_only") is True,
            inspect_only=params.get("inspect_only") is True,
            allow_ticket_fill=params.get("allow_ticket_fill") is True,
            allow_coin_refresh=params.get("allow_coin_refresh") is True,
            allow_start_race=False,
            allow_submit_qualification=False,
        )
        fsm = GauntletDailyStateMachine(policy, strategy_catalog=catalog)
        decision = fsm.decide(obs, frame=frame, bgr=True)
        report = {
            "event": "ma9_gauntlet_daily_diagnose",
            "read_only": True,
            "starts_race": False,
            "observation": obs.to_dict(),
            "decision": decision.to_dict(),
        }
        destination = root / "debug/gauntlet_daily_diagnose.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False), flush=True)
        return obs.screen is not GauntletScreenState.UNKNOWN


def player_action(name):
    from functools import wraps
    from ma9_agent.player_workflow import current, failure, gui_stop, reported_stop
    from ma9_agent.mp_control import stopping

    def decorate(run):
        @wraps(run)
        def checked(self, context, argv):
            task = {"每日寻车_入口": "寻车赛事", "每日杯赛_入口": "杯赛蓝币",
                    "持续运行入口": "持续运行", "多人_试驾挑战入口": "多人中",
                    "多人_周末对决入口": "多人右"}.get(getattr(argv, "node_name", ""), name)
            state = dict(task=task, stage="启动检查", recovery=[], evidence="debug/ma9-events.log")
            token = current.set(state)
            message_token = reported_stop.set(None)
            try:
                root = find_project_root()
                if (root / ".ma9-portable-root").is_file():
                    from ma9_agent.player_workflow import preflight
                    if stopping(context):
                        return False
                    try:
                        preflight(context, root, task)
                    except Exception as exc:
                        failure(context, root, state, str(exc))
                        return False
                if stopping(context):
                    return False
                ok = run(self, context, argv)
                if ok and name in ("开始唤醒", "每日赛事", "车辆战利品"):
                    from ma9_agent.mp_runtime import _emit_mp_gui_log
                    _emit_mp_gui_log(context, gui_stop(task, "completed"))
                if not ok and not stopping(context):
                    failure(context, find_project_root(), state, state.get("reason") or "未能确认安全完成")
                return ok
            except Exception as exc:
                if not stopping(context):
                    failure(context, find_project_root(), state, f"{type(exc).__name__} {exc}")
                raise
            finally:
                reported_stop.reset(message_token)
                current.reset(token)
        return checked
    return decorate


@AgentServer.custom_action("ma9_gauntlet_daily_run")
class GauntletDailyRunAction(CustomAction):
    """Run the bounded Gauntlet daily state machine (defaults to observe_only & no race start)."""

    @player_action("擂台")
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        root = find_project_root()
        from ma9_agent.gauntlet_options import resolve_gauntlet_options
        from ma9_agent.mp_continuation import exclusive, Refused
        from ma9_agent.player_workflow import stage
        try:
            params = resolve_gauntlet_options(context, action_object(argv.custom_action_param,
                                                                     error="invalid gauntlet options"))
        except ValueError as exc:
            if str(exc) != "hold_time_invalid":
                raise
            stage("核对擂台入口", reason=str(exc))
            return False
        try:
            with exclusive(root / "debug"):
                from ma9_agent.player_workflow import scheduled_duel
                def run_once():
                    from ma9_agent.mp_runtime import _emit_mp_gui_log
                    from ma9_agent.player_workflow import gui_stop
                    if params.get("confirmed_only") is True and not params.get("defense_only"):
                        _emit_mp_gui_log(context, "[擂台] 保票模式 · 只挑战已确认的下防，不刷新、不购票")
                    stage("核对擂台入口")
                    summary = self.execute(context, root, params, navigate=True)
                    if summary is None:
                        return False
                    stage("擂台日常", reason=summary.stop_reason, evidence="debug/gauntlet_daily_run.json")
                    ok = summary.status in {"stop_saved_tickets", "stop_daily_done", "stop_no_tickets",
                                            "stop_hold_qualified", "stop_dry_run_ready"}
                    if ok:
                        _emit_mp_gui_log(context, gui_stop("擂台", summary.stop_reason, status=summary.status))
                    return ok
                # Sunday enrollment has its own Beijing clock. The local
                # daily scheduler must neither postpone nor consume it.
                if params.get("hold_for_sunday") is True:
                    return run_once()
                return scheduled_duel(context, root, run_once)
        except Refused:
            stage("任务互斥", reason="已有任务正在运行")
            return False

    @staticmethod
    def _live_daily(params):
        from ma9_agent.gauntlet_options import live_daily
        return live_daily(params)

    @staticmethod
    def execute(context, root, params, navigate=False):
        from ma9_agent.gauntlet_daily_fsm import (
            GauntletDailyMode,
            GauntletDailyPolicy,
            run_gauntlet_daily_loop,
        )
        from ma9_agent.gauntlet_runtime_hooks import build_default_gauntlet_hooks
        from ma9_agent.gauntlet_options import bind_garage

        params = bind_garage(root, params)
        config = RuntimeConfig.load(root)
        strategy_data = json.loads((root / "data/generated/duel_mea_strategy.json").read_text(encoding="utf-8"))
        catalog = config.load_race_strategies(params.get("strategy_source"))
        allowed_statuses = params.get("allowed_strategy_statuses")
        # Same TD route admission as multiplayer. Keep draft-only priors out
        # and preserve explicit restrictions and catalog certification.
        allowed_tuple = tuple(allowed_statuses) if allowed_statuses is not None else ("verified_live", "scouted")
        mode = GauntletDailyMode(str(params.get("mode", GauntletDailyMode.OBSERVE_ONLY.value)))
        live_daily = GauntletDailyRunAction._live_daily(params)
        hold_window = None
        if params.get("hold_for_sunday") is True:
            from ma9_agent.gauntlet_hold import SundayWindow, DEFAULT_CLOCK
            if (mode is not GauntletDailyMode.QUALIFIER_HOLD or params.get("defense_only") is not True
                    or params.get("allow_start_race") is not True):
                raise ValueError("invalid gauntlet options")
            hold_window = SundayWindow(params.get("hold_clock", DEFAULT_CLOCK))
        policy = GauntletDailyPolicy(
            mode=mode,
            one_race=params.get("one_race") is True,
            pause_at_three=params.get("pause_at_three") is True,
            finish_at_three=params.get("finish_at_three") is True,
            daily_blue_tickets=params.get("daily_blue_tickets") is True,
            lineup_only=params.get("lineup_only") is True,
            defense_only=params.get("defense_only") is True,
            inspect_only=params.get("inspect_only") is True,
            confirmed_only=params.get("confirmed_only") is True,
            allow_ticket_fill=params.get("allow_ticket_fill") is True,
            target_gloves=int(params.get("target_gloves", 22)),
            prefer_revenge=bool(params.get("prefer_revenge", True)),
            prefer_sandbagger=bool(params.get("prefer_sandbagger", True)),
            allow_coin_refresh=params.get("allow_coin_refresh") is True,
            refresh_per_attack=params.get("refresh_per_attack") is True,
            max_coin_refresh_cost=int(params.get("max_coin_refresh_cost", 200_000)),
            daily_coin_refresh_limit=int(params.get("daily_coin_refresh_limit", 5)),
            control_score_after_3_wins=bool(params.get("control_score_after_3_wins", False)),
            allow_start_race=params.get("allow_start_race") is True,
            allow_submit_qualification=live_daily or params.get("allow_submit_qualification") is True,
            snipe_submit_now=params.get("snipe_submit_now") is True,
            submit_improved_defense=params.get("submit_improved_defense") is True,
            allow_strategy_statuses=allowed_tuple,
            max_steps=int(params.get("max_steps", 40)),
        )
        bind_hooks = bool(params.get("bind_runtime_hooks", mode is not GauntletDailyMode.OBSERVE_ONLY))
        def run_segment(*, enter=False):
            hooks = (
                build_default_gauntlet_hooks(
                    root,
                    strategy_data=strategy_data,
                    strategy_catalog=catalog,
                    vehicle_class=str(params.get("defense_class", "D")),
                    mixed_defense=live_daily or hold_window is not None,
                    zone_default=str(params.get("zone", "五区")),
                    allow_auto_select_fallback=bool(params.get("allow_auto_select_fallback", False)),
                    garage_account_label=params.get("garage_account_label"),
                    garage_scan_id=params.get("garage_scan_id"),
                    check_stopping=lambda: bool(context.tasker.stopping),
                    allowed_strategy_statuses=allowed_tuple,
                    wait_for_icons=bool(params.get("wait_for_icons", False)),
                    enable_aerial_guard=bool(params.get("enable_aerial_guard", True)),
                    smart_drive_fallback=bool(params.get("smart_drive_fallback", True)),
                )
                if bind_hooks
                else None
            )
            if (enter and (mode is GauntletDailyMode.SANDBAG_DAILY or hold_window is not None)
                    and policy.allow_start_race
                    and not (policy.one_race or policy.inspect_only or policy.lineup_only)):
                from ma9_agent.mp_entry import reach_multiplayer
                if context.tasker.stopping or not reach_multiplayer(context, root, "gauntlet", collect_ended=True):
                    return None, None
            summary = run_gauntlet_daily_loop(
                context,
                policy,
                strategy_data=strategy_data,
                strategy_catalog=catalog,
                defense_setup_hook=hooks["defense_setup_hook"] if hooks else None,
                attack_lineup_hook=hooks["attack_lineup_hook"] if hooks else None,
                owned_count=hooks.get("owned_count") if hooks else None,
                race_runner_hook=hooks["race_runner_hook"] if hooks else None,
                evidence_dir=root / "debug" / "gauntlet-guards",
                budget_root=root / "config",
                hold_window=hold_window,
            )
            report = {
                "event": "ma9_gauntlet_daily_run",
                "hooks_bound": hooks is not None,
                **summary.to_dict(),
            }
            if hooks is not None:
                report["attack_hook"] = hooks["attack_state"].to_dict()
                report["race_summaries"] = list(hooks["race_state"].summaries)
            return summary, report

        summary, report = run_segment(enter=navigate and not (hold_window and hold_window.missed_on_entry))
        if summary is None:
            return None
        from ma9_agent.gauntlet_reconnect import resume_once
        minutes = params.get("phone_minutes", 0)
        if (mode is GauntletDailyMode.SANDBAG_DAILY and policy.allow_start_race
                and not (policy.one_race or policy.inspect_only or policy.lineup_only)
                and summary.status == "stop_handoff_critical"
                and summary.stop_reason in ("account_conflict", "popup_handoff:concurrent_login",
                                            "popup:concurrent_login", "account_or_network_interruption")
                and type(minutes) is int and minutes in (10, 30, 60)):
            destination = root / "debug/gauntlet_phone_interrupted.json"
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
            recovery = resume_once(context, root, strategy_data, minutes, summary.guard or {})
            if recovery["status"] == "ready":
                summary, report = run_segment()
            report["phone_return"] = recovery
        destination = root / "debug/gauntlet_daily_run.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False), flush=True)
        return summary


@AgentServer.custom_action("ma9_mp_track_recognize")
class MPTrackRecognizeAction(CustomAction):
    """Read-only Multiplayer pre-race track banner recognition without game input."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from ma9_agent.track_recognizer import (
            MP_BANNER_FULL_ROI_720P,
            MP_SEARCH_STATUS_ROI_720P,
            TrackRecognizer,
            detect_mp_match_phase,
            detect_mp_track_from_ocr,
            is_mp_track_banner_lit,
            load_multiplayer_extra_tracks,
            recognize_mp_track_before_race,
        )

        root = find_project_root()
        params = json.loads(argv.custom_action_param or "{}")
        if not isinstance(params, dict):
            params = {}
        config = RuntimeConfig.load(root)
        catalog = config.load_race_strategies(params.get("strategy_source") or "all_261")
        extra = load_multiplayer_extra_tracks(root / "data/sources/multiplayer_tracks.json")
        recognizer = TrackRecognizer(catalog, extra_tracks=extra)

        poll_timeout = float(params.get("poll_timeout_s", 0.0))
        if poll_timeout > 0:
            result = recognize_mp_track_before_race(
                context,
                recognizer,
                timeout_s=poll_timeout,
                poll_interval_s=float(params.get("poll_interval_s", 0.3)),
            )
            phase = "track_banner_ready" if result.matched else result.method
        else:
            frame = frame_of(context)
            lit = is_mp_track_banner_lit(frame, bgr=True)
            banner_words = ocr_roi(context, frame, MP_BANNER_FULL_ROI_720P)
            status_words = () if lit else ocr_roi(context, frame, MP_SEARCH_STATUS_ROI_720P)
            phase = detect_mp_match_phase([*banner_words, *status_words], frame=frame, bgr=True)
            result = detect_mp_track_from_ocr(banner_words, recognizer, frame=frame, bgr=True)

        report = {
            "event": "ma9_mp_track_recognize",
            "read_only": True,
            "phase": phase,
            "recognition": result.to_dict(),
        }
        destination = root / "debug/mp_track_recognize_live.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False), flush=True)
        from ma9_agent.mp_runtime import _emit_mp_gui_log
        if result.matched:
            _emit_mp_gui_log(
                context,
                f"[多人赛道识别] 命中：{result.canonical_key}（方式={result.method}，阶段={phase}）",
            )
        else:
            _emit_mp_gui_log(
                context,
                f"[多人赛道识别] 未命中赛道横幅（阶段={phase}，OCR={result.raw_text or '无'}）",
            )
        return result.matched


@AgentServer.custom_action("ma9_wake_client")
class WakeClientAction(CustomAction):
    @player_action("开始唤醒")
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from ma9_agent.mp_continuation import exclusive, Refused
        from ma9_agent.startup import wake_and_prepare
        from ma9_agent.player_workflow import stage

        root = find_project_root()
        channel = json.loads(argv.custom_action_param or "{}").get("channel", "自动")
        if channel == "仅检测":
            from ma9_agent.game_client import wake
            return wake(context, channel, inspect_only=True)["status"] == "inspected"
        try:
            with exclusive(root / "debug"):
                return wake_and_prepare(context, root, channel)
        except Refused as exc:
            stage("等待其他任务结束", reason=str(exc))
            return False


@AgentServer.custom_action("ma9_mp_status_diagnose")
class MPStatusDiagnoseAction(CustomAction):
    """Read-only Multiplayer status inspector across all 9 leagues (intro, car list, detail)."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from ma9_agent.mp_runtime import (
            _emit_mp_gui_log,
            is_owned_filter_enabled_visual,
            read_mp_detail_status,
            read_mp_lobby_status,
            scan_mp_viewport,
        )
        from ma9_agent.mp_stats import parse_top_bar_currencies

        root = find_project_root()
        frame = frame_of(context)
        words = ocr_roi(context, frame, (0, 0, 1280, 720))
        lobby = read_mp_lobby_status(words)
        vp = scan_mp_viewport(frame, ocr_words=words, bgr=True)
        detail = read_mp_detail_status(frame, words, bgr=True)
        owned_on = is_owned_filter_enabled_visual(frame, bgr=True)
        curr = parse_top_bar_currencies(words)

        if lobby.on_intro_screen:
            screen_kind = "classic_intro"
        elif vp["selected_league_enum"] is not None:
            screen_kind = "car_list"
        elif detail.play_button_lit or detail.fuel_cur is not None or detail.touchdrive_on is not None:
            screen_kind = "car_detail"
        else:
            screen_kind = "unknown"

        report = {
            "event": "ma9_mp_status_diagnose",
            "read_only": True,
            "starts_race": False,
            "screen_kind": screen_kind,
            "currencies": curr,
            "lobby": lobby.to_dict(),
            "viewport": {
                "selected_league": vp["selected_league"],
                "owned_filter_enabled": owned_on,
                "dividers": vp["dividers"],
                "card_count": len(vp["cards"]),
                "cards": [c.to_dict() for c in vp["cards"]],
            },
            "detail": detail.to_dict(),
        }
        destination = root / "debug/mp_status_diagnose_live.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False), flush=True)
        if screen_kind == "classic_intro":
            _emit_mp_gui_log(
                context,
                f"[多人诊断] 多人上首页 | 段位={lobby.league.label if lobby.league else '未知'} | "
                f"评级分={lobby.rating} | 里程碑={lobby.milestone_score} | 排名={lobby.rank_position} | "
                f"金币={curr['coins']} | 蓝币={curr['blue_tokens']}",
            )
        elif screen_kind == "car_list":
            has_oil_cnt = sum(1 for c in vp["cards"] if c.fuel_status == "HAS_OIL")
            _emit_mp_gui_log(
                context,
                f"[多人诊断] 选车列表页 | 当前段位={vp['selected_league']} | 仅拥有={'开' if owned_on else '关'} | "
                f"可见车辆={len(vp['cards'])}（有油 {has_oil_cnt}）",
            )
        elif screen_kind == "car_detail":
            _emit_mp_gui_log(
                context,
                f"[多人诊断] 车辆详情页 | 可开赛={detail.playable} | 油量={detail.fuel_cur}/{detail.fuel_max} | "
                f"自动驾驶={'开' if detail.touchdrive_on else '关'} | 拦截={detail.blocked_reason or '无'}",
            )
        else:
            _emit_mp_gui_log(
                context,
                f"[多人诊断] 当前非多人核心页面（金币={curr['coins']} | 蓝币={curr['blue_tokens']}）",
            )
        return screen_kind != "unknown"


@AgentServer.custom_action("ma9_mp_smart_select")
class MPSmartSelectAction(CustomAction):
    """Smart all-9-league Multiplayer car selector (stops at verified detail screen, never starts race)."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from ma9_agent.models import League
        from ma9_agent.mp_runtime import load_mp_car_selection_strategy, max_rank_catalog, select_mp_car_smart, selected_league

        root = find_project_root()
        params = json.loads(argv.custom_action_param or "{}")
        if not isinstance(params, dict):
            params = {}
        league_param = params.get("player_league")
        if league_param:
            player_league = League.from_label(str(league_param))
        else:
            detected = selected_league(frame_of(context))
            if detected is None:
                print("[多人] 未识别选车段位，已停止", flush=True)
                return False
            player_league = detected

        result = select_mp_car_smart(
            context,
            player_league,
            ensure_owned_filter=bool(params.get("ensure_owned_filter", True)),
            auto_enable_td=bool(params.get("auto_enable_td", True)),
            require_verified_fuel=bool(params.get("require_verified_fuel", False)),
            max_pages_per_league=int(params.get("max_pages_per_league", 8)),
            selection_strategy=load_mp_car_selection_strategy(root), rank_catalog=max_rank_catalog(root),
        )
        report = {"event": "ma9_mp_smart_select", **result}
        destination = root / "debug/mp_smart_select_live.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False), flush=True)
        return result.get("status") == "selected_ready"


def _optional_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(str(value).strip())
    except Exception:
        return None


def _optional_bool(value: object) -> bool | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower()
    if s in ("1", "true", "yes", "y", "on"):
        return True
    if s in ("0", "false", "no", "n", "off"):
        return False
    return None


@AgentServer.custom_action("ma9_season_n74")
class N74SeasonAction(CustomAction):
    @player_action("N74称霸")
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return run_ticket_task(context, find_project_root(), argv, "n74")


@AgentServer.custom_action("ma9_season_special")
class SpecialEventAction(CustomAction):
    @player_action("特殊赛事")
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return run_ticket_task(context, find_project_root(), argv, "special_event")


@AgentServer.custom_action("ma9_weekend_rampage")
class WeekendRampageAction(CustomAction):
    @player_action("周末爆冲")
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return run_ticket_task(context, find_project_root(), argv, "weekend_rampage")


@AgentServer.custom_action("ma9_daily_condition")
class DailyConditionAction(CustomAction):
    @player_action("条件赛事")
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return run_ticket_task(context, find_project_root(), argv, "daily_condition")


@AgentServer.custom_action("ma9_treasure_hunt")
class TreasureHuntAction(CustomAction):
    @player_action("狂飙寻宝")
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return run_ticket_task(context, find_project_root(), argv, "treasure_hunt")


@AgentServer.custom_action("ma9_free_rewards")
class FreeRewardsAction(CustomAction):
    @player_action("免费福利")
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return run_ticket_task(context, find_project_root(), argv, "free_rewards")


@AgentServer.custom_action("ma9_daily_routine")
class DailyRoutineAction(CustomAction):
    @player_action("日常收尾")
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return run_ticket_task(context, find_project_root(), argv, "daily_routine")


@AgentServer.custom_action("ma9_push_test")
class PushTestAction(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from ma9_agent.daily_routine import run_daily_routine_task

        return run_daily_routine_task(context, find_project_root(), argv.custom_action_param or {"stage": "push_test"})


@AgentServer.custom_action("ma9_daily_events")
class TicketEventAction(CustomAction):
    @player_action("每日赛事")
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return run_ticket_task(context, find_project_root(), argv, "daily_events")


@AgentServer.custom_action("ma9_daily_loot")
class DailyLootAction(CustomAction):
    @player_action("车辆战利品")
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return run_ticket_task(context, find_project_root(), argv, "daily_loot")


@AgentServer.custom_action("ma9_mp_loop_run")
class MPLoopRunAction(CustomAction):
    """Repeatable all-9-league Multiplayer loop using the 261-track Strategy v2 bundle."""

    @player_action("多人上")
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from ma9_agent.mp_continuation import Refused, exclusive
        from ma9_agent.mp_runtime import _emit_mp_gui_log
        try:
            with exclusive(find_project_root() / "debug"):
                return self._run_locked(context, argv)
        except Refused as exc:
            from ma9_agent.player_workflow import stage
            stage("任务互斥", reason=str(exc))
            return False

    def _run_locked(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from ma9_agent.models import League
        from ma9_agent.mp_continuation import daily_binding, resume_plan, verify_lobby
        from ma9_agent.mp_runtime import _emit_mp_gui_log, load_mp_car_selection_strategy
        from ma9_agent.mp_workflows import run_batches

        root = find_project_root()
        from ma9_agent.remote_config import task_defaults
        fixed = {"多人循环3局_入口": 3, "多人循环20局_入口": 20}.get(getattr(argv, "node_name", ""))
        if fixed:
            # These development entries must never inherit continuous play or overrides.
            params = dict(max_rounds=fixed, allow_start_race=True, strategy_source="all_261",
                          upload_race_tape_enabled=False)
            raw = action_object(argv.custom_action_param)
            if (raw != params or type(raw["max_rounds"]) is not int
                    or raw["allow_start_race"] is not True or raw["upload_race_tape_enabled"] is not False):
                return False
        else:
            params = resolve_mp_loop_params(context, argv.custom_action_param)
            params = task_defaults(root, params, lambda: context.tasker.stopping)
        if context.tasker.stopping:
            return False
        config = RuntimeConfig.load(root)
        catalog = config.load_race_strategies(params.get("strategy_source") or "all_261")
        league_param = str(params.get("player_league") or "").strip()
        league_override = League.from_label(league_param) if league_param else None
        allowed_raw = params.get("allowed_statuses")
        allowed = tuple(allowed_raw) if allowed_raw is not None else ("scouted", "verified_live")

        strategy = load_mp_car_selection_strategy(root)
        if params.get("fuel_policy"):
            strategy["fuel_policy"] = params["fuel_policy"]
        resume = params.pop("resume_daily", False) is True
        binding = daily_binding(context, dict(params, allow_start_race=True) if resume else params, strategy)
        plan = None
        if resume:
            plan = resume_plan(root / "debug", binding)
            verify_lobby(context, plan, root)
            params.update(allow_start_race=True, max_rounds=plan["remaining"])
        if context.tasker.stopping:
            return False
        from ma9_agent.engine.bridge import gray_engine_enabled, run_desktop_mp_classic
        if not resume and not fixed and gray_engine_enabled(root, params=params, mode="multiplayer"):
            return run_desktop_mp_classic(context, root, params, strategy=strategy)
        from ma9_agent.mp_entry import reach_multiplayer
        from ma9_agent.mp_stats import CoinRun
        coin_run = CoinRun()
        trace = {}
        if not resume and not reach_multiplayer(context, root, "classic", report=trace,
                                               collect_ended=bool(params.get("allow_start_race"))):
            return False
        if trace.get("destination") == "event_ended":
            _emit_mp_gui_log(context, "[正常停止] [多人上] 赛事已结束 · 保留奖励")
            return not context.tasker.stopping
        result = run_batches(
            context,
            root,
            catalog,
            coin_run=coin_run,
            repeat=params.get("repeat_batches") is True,
            allowed_player_leagues=(League.SILVER, League.GOLD, League.PLATINUM) if fixed else None,
            idle_recovery=params.get("repeat_batches") is True and params.get("idle_recovery") is True,
            max_rounds=max(1, _optional_int(params.get("max_rounds")) or 1),
            daily_binding=binding, continuation=plan, track_active=True,
            allow_start_race=params.get("allow_start_race") is True,
            allowed_statuses=allowed,
            use_track_strategy=bool(params.get("use_track_strategy", True)),
            player_league_override=league_override,
            ensure_owned_filter=bool(params.get("ensure_owned_filter", True)),
            auto_enable_td=bool(params.get("auto_enable_td", True)),
            wait_for_icons=bool(params.get("wait_for_icons", False)),
            enable_aerial_guard=bool(params.get("enable_aerial_guard", True)),
            smart_drive_fallback=bool(params.get("smart_drive_fallback", True)),
            track_detect_timeout_s=float(params.get("track_detect_timeout_s", 55.0)),
            max_race_duration_s=float(params.get("max_race_duration_s", 220.0)),
            max_consecutive_errors=max(0, int(params.get("max_consecutive_errors", 3))),
            dismiss_attempts=max(1, min(8, int(params.get("dismiss_attempts", 5)))),
            selection_strategy=strategy,
            car_selection_mode=str(params.get("car_selection_mode", "smart_priority")),
            custom_priority_cars=params.get("custom_priority_cars"),
            zero_swipe_fast_reuse=_optional_bool(params.get("zero_swipe_fast_reuse")),
            allow_rank_fallback=_optional_bool(params.get("allow_rank_fallback")),
            allow_lower_league_fallback=_optional_bool(params.get("allow_lower_league_fallback")),
            stop_rule=str(params.get("stop_rule", "none")),
            stop_target_league=params.get("stop_target_league"),
            stop_target_rating=_optional_int(params.get("stop_target_rating")),
            stop_target_milestone=_optional_int(params.get("stop_target_milestone")),
            stop_target_rank=_optional_int(params.get("stop_target_rank")),
            dynamic_reward_mode=str(params.get("dynamic_reward_mode", "avoid_red_trade")),
            dynamic_reward_slot=max(1, min(5, _optional_int(params.get("dynamic_reward_slot")) or 1)),
            dynamic_reward_cars=params.get("dynamic_reward_cars"),
            reward_choices=params.get("reward_choices"),
            record_race_tape=bool(params.get("record_race_tape", True)),
            upload_race_tape_enabled=params.get("upload_race_tape_enabled") is True,
            upload_race_tape_url=str(params.get("upload_race_tape_url") or "").strip() or None,
        )
        from ma9_agent.mp_stats import atomic_json

        if result is None:
            return False
        public = {k: params[k] for k in ("max_rounds", "allow_start_race", "record_race_tape",
                                         "upload_race_tape_enabled") if isinstance(params.get(k), (int, bool))}
        report = {"event": "ma9_mp_loop_run", "resolved_params": public, **result}
        try:
            atomic_json(root / "debug/mp_loop_run_live.json", report)
        except Exception as exc:
            print(f"[MP] latest_report_failed {type(exc).__name__}", flush=True)
        stats = result["stats"]
        status = result["status"]
        completed = result["completed_rounds"]
        from ma9_agent.player_workflow import stage
        stage("多人上选车与比赛", reason=status, evidence="debug/mp_loop_run_live.json", completed=completed)
        print(json.dumps(dict(event="ma9_mp_loop_run", session_id=stats["session_id"],
                              status=status, completed_rounds=completed), ensure_ascii=False), flush=True)
        if context.tasker.stopping or completed != stats["matches_completed"]:
            return False
        return ((status == "completed" and completed == result["max_rounds"])
                or status in {"dry_run_ready", "stopped_target_reached"})


@AgentServer.custom_action("ma9_mp_all_milestones")
class MPAllMilestonesAction(CustomAction):
    @player_action("里程碑刷满")
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from ma9_agent.mp_continuation import Refused, exclusive
        from ma9_agent.mp_control import stopping
        from ma9_agent.mp_runtime import _emit_mp_gui_log
        from ma9_agent.mp_workflows import run_all_milestones

        from ma9_agent.player_workflow import DailyArena, stage
        if stopping(context) or argv.node_name not in ("持续运行入口", "多人_全部刷满入口"):
            return False
        try:
            from ma9_agent.daily_loot import game_date
            day = game_date()
            params = json.loads(argv.custom_action_param or "{}")
            chain = params == {"mode": "all_then_loot"}
            if chain != (argv.node_name == "持续运行入口") or (not chain and params != {"mode": "all_milestones"}):
                return False
            root = find_project_root()
            with exclusive(root / "debug"):
                from ma9_agent.mp_entry import reach_multiplayer
                from ma9_agent.mp_stats import CoinRun
                coin_run = CoinRun()
                if chain:
                    from ma9_agent.daily_loot import Loot
                    node = context.get_node_data("每日车辆战利品_赛道") or {}
                    track = (node.get("attach") or {}).get("track", "").strip()
                    if track and track != "自动识别":
                        Loot(context, root, root / "debug").strategy(track)
                arena = DailyArena(context, root, GauntletDailyRunAction.execute, day) if chain else None
                if arena and not arena.enabled:
                    arena = None
                from ma9_agent.startup import option, wake_and_prepare
                collect_weekend = option(context, "领取周末", "enabled", False)
                wait_fuel = not chain or option(context, "回油", "enabled", True)
                fallback = not chain or option(context, "回退", "enabled", True)
                stage("返回多人主页")
                if chain:
                    if not wake_and_prepare(context, root, option(context, "渠道", "channel", "自动"),
                                            multiplayer=True):
                        return False
                    if game_date() != day:
                        raise RuntimeError("日期切换，请复核赛事")
                elif not reach_multiplayer(context, root, "all", collect_ended=True):
                    return False
                report = run_all_milestones(context, root, coin_run=coin_run, daily=chain, arena=arena,
                                            wait_fuel=wait_fuel, fallback=fallback, collect_weekend=collect_weekend)
                if report["status"] == "no_open_events":
                    _emit_mp_gui_log(context, "[正常停止] [里程碑刷满] 当前多人赛事均已结束 · 已跳过")
                    return not stopping(context)
                if report["status"] not in ("completed", "fallback_ready"):
                    stage(report.get("current", "多人里程碑"), reason=report["status"],
                          recovery=report.get("read_failures", []), evidence="debug/mp_milestones/latest.json")
                if chain and report["status"] in ("completed", "fallback_ready") and not stopping(context):
                    import time
                    from types import SimpleNamespace
                    from ma9_agent.daily_loot import run
                    from ma9_agent.navigation import recover_navigation
                    stage("返回每日赛事", evidence="debug/mp_milestones/latest.json")
                    if game_date() != day or not recover_navigation(context, root, "daily"):
                        return False
                    _emit_mp_gui_log(context, "多人已刷满，转入车辆战利品循环" if report["status"] == "completed"
                                     else "多人仍有未完成项，转入车辆战利品循环")
                    log = root / "debug" / "daily_loot" / str(time.time_ns())
                    log.mkdir(parents=True)
                    return run(context, root, log, SimpleNamespace(
                        mode="race", track=track, rounds=-1, coin_run=coin_run, day=day,
                        arena=arena, expected_blue=report["handoff_blue"]))
        except (Refused, ValueError, OSError, TypeError, RuntimeError) as exc:
            from ma9_agent.player_workflow import current
            current.get()["reason"] = str(exc)
            return False
        if stopping(context):
            return False
        totals = "，".join(f"{i['name']} {i['score']}/{i['limit']}" for i in report["events"])
        status = report["status"]
        from ma9_agent.player_workflow import gui_line, reported_stop
        if status in ("completed", "partial"):
            label = "全部满分" if status == "completed" else "仍有未满项目，待车辆可用后可重新运行"
            level = "完成" if status == "completed" else "正常停止"
            _emit_mp_gui_log(context, gui_line("里程碑刷满", label, totals, level=level))
            reported_stop.set(status)
        return status == "completed"


@AgentServer.custom_action("ma9_mp_event_run")
class MPEventRunAction(CustomAction):
    """Trial challenge and weekend duel share a controller lock with classic MP."""

    @player_action("多人赛事")
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from ma9_agent.mp_continuation import Refused, exclusive
        from ma9_agent.mp_control import stopping
        from ma9_agent.mp_runtime import _emit_mp_gui_log
        from ma9_agent.mp_stats import atomic_json
        from ma9_agent.mp_workflows import resolve_series, run_series

        if stopping(context):
            return False
        root = find_project_root()
        try:
            settings = resolve_series(context, argv)
        except (ValueError, KeyError, TypeError, AttributeError):
            _emit_mp_gui_log(context, "赛事设置不完整，请重新选择试驾挑战或周末对决")
            return False
        try:
            with exclusive(root / "debug"):
                from ma9_agent.mp_entry import reach_multiplayer
                from ma9_agent.mp_stats import CoinRun
                coin_run = CoinRun()
                from ma9_agent.mp_event_pool import Event
                from ma9_agent.startup import option
                from ma9_agent.engine.bridge import gray_engine_enabled, run_desktop_mp_series
                collect = (settings.event == Event.WEEKEND and settings.live
                           and option(context, "领取周末", "enabled", False))
                if (not collect and not (settings.event == Event.WEEKEND and option(context, "周末", "enabled", False))
                        and gray_engine_enabled(root, mode="multiplayer")):
                    return run_desktop_mp_series(context, root, settings)
                if settings.event == Event.WEEKEND and (collect or option(context, "周末", "enabled", False)):
                    from ma9_agent.mp_workflows import MilestoneNavigation
                    from ma9_agent.gauntlet_guard import Halt
                    if not reach_multiplayer(context, root, "all"):
                        return False
                    try:
                        nav = MilestoneNavigation(context, root)
                        events = nav.hub()
                        if Event.WEEKEND in nav.closed:
                            if collect:
                                from ma9_agent.mp_closed import claim_weekend
                                claim_weekend(nav, events)
                                _emit_mp_gui_log(context, "[完成] [周末对决（多人右）] 奖励卡已收起 · 继续下一项")
                            else:
                                _emit_mp_gui_log(context, "[正常停止] [周末对决（多人右）] 赛事已结束 · 保留奖励")
                            return not stopping(context)
                        if Event.WEEKEND not in events:
                            _emit_mp_gui_log(context, "[正常停止] [周末对决（多人右）] 未开放 · 已跳过")
                            return not stopping(context)
                    except Halt as exc:
                        from ma9_agent.player_workflow import stage
                        stage("周末对决检查", reason=exc.reason)
                        return False
                else:
                    trace = {}
                    if not reach_multiplayer(context, root, settings.event, report=trace, collect_ended=settings.live):
                        return False
                    if trace.get("destination") == "event_ended":
                        from ma9_agent.player_workflow import gui_line
                        _emit_mp_gui_log(context, gui_line(settings.event.value, "赛事已结束", "保留奖励",
                                                            level="正常停止"))
                        return not stopping(context)
                result = run_series(context, root, settings, coin_run=coin_run)
                if result is None:
                    return False
                folder = root / "debug" / ("mp_" + settings.event.name.lower())
                atomic_json(folder / "latest.json", dict(event=settings.event.value, mode=settings.mode, **result))
                from ma9_agent.player_workflow import stage
                stage(settings.event.value, reason=result["status"], evidence=str((folder / "latest.json").relative_to(root)))
        except Refused as exc:
            from ma9_agent.player_workflow import stage
            stage("任务互斥", reason=str(exc))
            return False
        except OSError:
            from ma9_agent.player_workflow import stage
            stage("赛事记录", reason="无法读写赛事记录，请核对游戏状态和本地目录")
            return False
        if stopping(context) or result["completed_rounds"] != result["stats"]["matches_completed"]:
            return False
        status = result["status"]
        if not settings.live:
            return status == "dry_run_ready" and not result["starts_race"]
        return (status == "stopped_target_reached" and settings.limit
                or (status == "completed" and not settings.repeat
                    and result["completed_rounds"] == result["max_rounds"]))


@AgentServer.custom_action("ma9_basic_cycle_run")
class BasicCycleRunAction(CustomAction):
    """Formal desktop MFA three-task rotation reusing BasicCycle and AndroidHostSession."""

    @player_action("三项轮转")
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from ma9_agent.android_host import AndroidHostSession
        from ma9_agent.basic_cycle import resolve_basic_cycle_options, run_basic_cycle_session
        from ma9_agent.mp_continuation import Refused, exclusive
        from ma9_agent.mp_control import stopping
        from ma9_agent.mp_runtime import _emit_mp_gui_log
        from ma9_agent.player_workflow import current, gui_line, reported_stop, stage

        if stopping(context) or argv.node_name != "多人_三项轮转入口":
            return False
        root = find_project_root()
        try:
            cfg = resolve_basic_cycle_options(context, argv.custom_action_param)
        except (ValueError, KeyError, TypeError) as exc:
            _emit_mp_gui_log(context, gui_line("三项轮转", str(exc) or "三项轮转选项无效", level="出现异常"))
            return False
        try:
            with exclusive(root / "debug"):
                stage("三项轮转执行")
                host = AndroidHostSession(
                    root,
                    root,
                    desktop_context=context,
                    stop_fn=lambda: stopping(context),
                    log_fn=lambda msg: _emit_mp_gui_log(context, msg),
                )
                outcome = run_basic_cycle_session(
                    host,
                    root,
                    cfg.kind,
                    cfg.policy,
                    target_races=cfg.target_races,
                    reward_choices=cfg.reward_choices,
                    scope=cfg.scope,
                    stop_fn=lambda: stopping(context),
                    log_fn=lambda msg: _emit_mp_gui_log(context, msg),
                )
        except (Refused, ValueError, OSError, TypeError, RuntimeError) as exc:
            state = current.get()
            if state is not None:
                state["reason"] = str(exc)
            return False
        stage(
            "三项轮转结束",
            reason=outcome["stop_reason"],
            stop_category=outcome["stop_category"],
            evidence=outcome["summary_path"],
            completed=outcome["total_settled"],
        )
        if outcome["ok"]:
            level = "完成" if outcome["stop_category"] == "target_reached" else "正常停止"
            _emit_mp_gui_log(context, gui_line("三项轮转", outcome["summary"], level=level))
            reported_stop.set(outcome["stop_reason"])
            return not stopping(context)
        state = current.get()
        if state is not None:
            state["reason"] = outcome["stop_reason"] or "cycle_emergency_stop"
        return False
