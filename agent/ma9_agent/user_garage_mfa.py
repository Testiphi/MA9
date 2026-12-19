"""Two explicit user tasks: existing RAW scan, then saved-image export."""
from __future__ import annotations

import json
from pathlib import Path
import time

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction

from .global_garage_mfa_two_page import coverage_package_root, run_raw_evidence
from . import user_garage_processing as p
from .task_options import attachment
from .player_workflow import stop_message

SCAN_ACTION = "ma9_user_garage_scan"
EXPORT_ACTION = "ma9_user_garage_export"
ACCUMULATE_ACTION = "ma9_user_garage_accumulate"
PROCESSING_SECONDS = 3600
DETAIL_MESSAGES = {
    "checking": "正在核对被遮挡车辆的星级",
    "garage_detail_limit": "已达到详情补读上限，继续扫描车辆列表",
}


def deep_enabled(context):
    options = attachment(context, "用户车库_扫描方式", keys=("deep_scan",))
    enabled = options.get("deep_scan", False)
    if type(enabled) is not bool:
        raise ValueError("invalid scan option")
    return enabled


def image_words(context, image, roi, model="", *, only_rec=False):
    from maa.pipeline import JOCR, JRecognitionType
    parameter = JOCR(roi=roi, model=model, only_rec=only_rec)
    result = context.run_recognition_direct(JRecognitionType.OCR, parameter, image)
    if result is None:
        raise RuntimeError("saved_image_ocr_not_started")
    return [{"text": item.text, "confidence": float(item.score), "box": list(item.box)}
            for item in result.all_results]


def gui_message(context, text):
    """Existing GUI focus log channel, with a direct no-op action only."""
    print(text, flush=True)
    try:
        entry = "MA9UserGarageProgress"
        detail = context.run_action(entry, box=(0,0,0,0), pipeline_override={entry: {
            "action": "DoNothing", "pre_delay": 0, "post_delay": 0,
            "pre_wait_freezes": 0, "post_wait_freezes": 0, "next": [],
            "focus": {"Node.Action.Starting": {"content": text, "display": "log", "trace": False}}}})
        if detail is None or not getattr(detail, "success", False):
            # Starting focus can already have fired during cancellation; an
            # absent action result is not proof of delivery to the GUI.
            print("界面阶段提示回执未确认，业务结果仍按实际处理记录保留。", flush=True)
    except Exception as error:
        # Notification delivery must not turn a valid export into a failure.
        print(f"界面阶段提示未能显示：{error}", flush=True)


def progress_message(context, session, folder, event):
    phase, current, total = event["phase"], event["current"], event["total"]
    collected = "扫描已自动正常结束。" if session.get("scan_end") == "automatic_tail" else "本次扫描图片已保存。"
    if phase == "recognition":
        text = ("开始识别保存图片" if current == 0 else "正在识别保存图片") + f"：{current}/{total}。"
        if current == 0:
            text += "游戏画面保持静止是正常的，正在处理已保存图片。请等待导出；点停止会取消识别。"
    elif phase == "merging":
        text = f"图片识别已处理 {current}/{total}，正在归并车辆名称。"
    elif phase == "exporting":
        text = "车辆名称已归并，正在导出车库文件。"
    elif phase == "complete":
        text = f"车库文件已输出：`{event['file']}`。已对应 {event['vehicles']} 个名称，未决观察 {event['unresolved']} 条（不是车辆数量）。不代表全库无遗漏。"
    elif phase == "cancelled":
        text = f"{collected}识别已取消：{current}/{total}。保存图片和已写入缓存保留，尚未导出车库文件。保存目录：`{folder}`。"
    else:
        text = f"{collected}识别或导出未完成：{current}/{total}。保存图片和已写入缓存保留，车库文件未完成输出。"
    gui_message(context, text)


def process_context(context, root, folder, session, manifest):
    started = time.monotonic()
    calls = 0
    detail_frames = sum(len(v.get("detail_sources", ())) for v in manifest.get("detail_visits", ()))
    allowance = 14 * len(manifest["frames"]) + 2 * detail_frames
    def stopping():
        if time.monotonic() - started >= PROCESSING_SECONDS:
            raise RuntimeError("processing_time_budget_exhausted")
        return context.tasker.stopping
    def recognize(image, roi, model="", *, only_rec=False):
        nonlocal calls
        if stopping():
            raise RuntimeError("processing_cancelled")
        calls += 1
        if calls > allowance:
            raise RuntimeError("processing_ocr_budget_exhausted")
        return image_words(context, image, roi, model, only_rec=only_rec)
    recognize.supports_only_rec = True
    recognize.named_model_pins = p.verified_ocr_models(root)
    from .garage_stars import StarPreviews
    previews = StarPreviews()
    result = p.process_saved(root, folder, session, manifest, recognize, stopping, star_previews=previews,
        progress=lambda event: progress_message(context, session, folder, event))
    if session.get("export_written") and "detail_star_count" in session and not context.tasker.stopping:
        gui_message(context, f"深度扫描已从详情页补读 {session['detail_star_count']} 辆车的星级")
    if session.get("export_written") and not context.tasker.stopping:
        try:
            from .mp_garage_index import write_planner
            count = write_planner(root, folder, stopping=stopping, star_previews=previews)
            gui_message(context, f"已生成本地车单编辑器，确认 {count} 辆。请在本次导出目录打开 MA9-选车顺序.html。")
        except Exception as exc:
            print(f"[车库] 车单编辑器生成失败 {type(exc).__name__}，已保留车库导出。", flush=True)
    return result


def parameters(argv, export=False):
    # Pinned SDK CustomAction.RunArg.custom_action_param is a JSON string.
    value = json.loads(argv.custom_action_param)
    allowed = {"account_label", "scan_id", "confirmed_end", "selection", "mode", "source_mode", "source_root"} if export else {"account_label"}
    if not isinstance(value, dict) or set(value) - allowed:
        raise ValueError("unexpected user-garage task parameters")
    p.account_key(value.get("account_label"))
    return value


@AgentServer.custom_action(SCAN_ACTION)
class UserGarageScan(CustomAction):
    def run(self, context, argv):
        folder, session = None, None
        try:
            args = parameters(argv)
            deep = deep_enabled(context)
            root = coverage_package_root()
            from .navigation import recover_navigation
            if not recover_navigation(context, root, "garage"):
                return False
            folder, session = p.new_session(root, args["account_label"])
            from .user_garage_tail import TailObserver
            print(f"开始扫描账号 {session['account_label']}，扫描编号 {session['scan_id']}。检测到末端布局及连续成功滑动收敛后自动结束并识别导出；未证末端按原预算/异常停止。", flush=True)
            options = {}
            if deep:
                from .garage_detail_scan import DeepScan
                session["scan_mode"] = "deep"
                p.write(folder / "scan-session.json", session)
                def live_ocr(image, roi, **kwargs):
                    return image_words(context, image, roi, **kwargs)
                live_ocr.named_model_pins = p.verified_ocr_models(root)
                options["deep_scan"] = DeepScan(root, session, live_ocr,
                    lambda code: gui_message(context, DETAIL_MESSAGES[code]))
            _, summary_path = run_raw_evidence(context, root, raw_observer=TailObserver(), **options)
            p.record_capture(root, folder, session, summary_path)
            if context.tasker.stopping:
                return False
            reason = session.get("original_raw_reason")
            if deep and reason in ("garage_detail_unverified", "garage_return_unverified", "garage_detail_guard"):
                level, text = stop_message(reason)
                gui_message(context, f"[{level}] {text}")
                return False
            if session["scan_end"] == "automatic_tail":
                gui_message(context, "扫描已自动正常结束，图片已保存。正在准备识别本次扫描。")
                manifest = p.prepare_processing(root, folder, session, mode="automatic_tail", stopping=lambda: context.tasker.stopping)
                process_context(context, root, folder, session, manifest)
                print(f"末端正常结束，已导出 {session['vehicle_count']} 个名称，未决观察 {session['unresolved_observation_count']}；文件 {folder / 'garage.json'}。全库无漏车未自动认证。", flush=True)
                return session["export_written"]
            if not session.get("source_summary") or not p.load(summary_path).get("position_sample_count"):
                gui_message(context, "扫描准备未完成，尚无已确认采样位置。请确认位于全局车库列表或筛选面板后重试。")
                return False
            gui_message(context, f"扫描已停止，图片保存在 `{folder}`。末端尚未确认，车库文件尚未导出。")
            return False
        except Exception as error:
            if folder is not None:
                if session.get("scan_end") == "running":
                    session["scan_end"] = "failure"
                session.update(scan_error=str(error), export_written=False)
                p.write(folder / "scan-session.json", session)
            if session and session.get("scan_end") == "automatic_tail":
                # process_saved already emits its precise cancelled/failed phase.
                if session.get("processing_status") not in ("cancelled", "failed"):
                    gui_message(context, f"扫描已自动正常结束，识别准备未完成。图片已保存，尚未导出车库文件。保存目录：`{folder}`。")
                print(f"后处理未完成（采集已正常结束）：{error}", flush=True)
            else:
                gui_message(context, "扫描未正常完成；已保存的图片保留，尚未导出车库文件。")
                print(f"扫描阶段停止：{error}", flush=True)
            return False


@AgentServer.custom_action(EXPORT_ACTION)
class UserGarageExport(CustomAction):
    def run(self, context, argv):
        folder, session = None, None
        try:
            args = parameters(argv, export=True)
            root = coverage_package_root()
            selection = args.get("selection", "specified" if args.get("scan_id") else "latest")
            if selection not in ("latest", "specified"):
                raise ValueError("invalid scan selection")
            if selection == "latest" and args.get("scan_id"):
                raise ValueError("latest selection has no scan-id textbox")
            if selection == "specified" and not args.get("scan_id"):
                raise ValueError("specified selection requires its 32-hex scan_id")
            source_mode = args.get("source_mode", "current_package")
            if source_mode == "current_package":
                if args.get("source_root"):
                    raise ValueError("current-package source does not accept another root")
                folder, session = p.select_session(root, args["account_label"], args.get("scan_id"))
            elif source_mode == "specified_package":
                if not isinstance(args.get("source_root"), str) or not args["source_root"].strip():
                    raise ValueError("explicit prior package root is required")
                folder, session = p.import_session(args["source_root"], root, args["account_label"], args.get("scan_id"),
                                                   stopping=lambda: context.tasker.stopping)
            else:
                raise ValueError("invalid source mode")
            if session.get("export_written") or (folder / "garage.json").exists():
                raise ValueError("this scan was already exported; select a new scan instead of overwriting")
            modes = {"resume_automatic_tail": "automatic_tail", "partial_saved_prefix": "saved_prefix", "normal_confirmed": "confirmed_end"}
            if args.get("mode", "partial_saved_prefix") not in modes:
                raise ValueError("invalid processing mode")
            mode = modes[args.get("mode", "partial_saved_prefix")]
            manifest = p.prepare_processing(root, folder, session, mode=mode, confirmed_end=args.get("confirmed_end"),
                                            stopping=lambda: context.tasker.stopping)
            print(f"账号 {session['account_label']}、扫描 {session['scan_id']}；绑定原summary SHA256 {session['source_summary_sha256']}。处理模式 {mode}，识别 {len(manifest['frames'])} 张保存图；原采集状态 {session['scan_end']}保持。", flush=True)
            process_context(context, root, folder, session, manifest)
            print(f"已导出 {session['vehicle_count']} 个车型名称，未决观察 {session['unresolved_observation_count']}；文件 {folder / 'garage.json'}。保存前缀文件不表示采集成功或全库无遗漏；尾声明与原取消/未知输入分开。", flush=True)
            return session["export_written"]
        except Exception as error:
            if not session or session.get("processing_status") not in ("cancelled", "failed"):
                gui_message(context, "识别或导出未完成，请检查所选扫描和任务参数；已有保存图片保持，未完成车库文件输出。")
            print(f"识别或导出阶段停止：{error}", flush=True)
            return False


@AgentServer.custom_action(ACCUMULATE_ACTION)
class UserGarageAccumulate(CustomAction):
    def run(self, context, argv):
        try:
            args = json.loads(argv.custom_action_param)
            allowed = {"account_label", "scan_id", "selection", "source_mode", "source_root"}
            if not isinstance(args, dict) or set(args) - allowed:
                raise ValueError("unexpected cumulative garage parameters")
            key = p.account_key(args.get("account_label"))
            selection = args.get("selection", "latest")
            if selection not in ("latest", "specified") or (
                    selection == "latest" and args.get("scan_id")) or (
                    selection == "specified" and not args.get("scan_id")):
                raise ValueError("invalid cumulative scan selection")
            root = coverage_package_root()
            source_mode = args.get("source_mode", "current_package")
            if source_mode == "current_package" and not args.get("source_root"):
                source_root = root
            elif source_mode == "specified_package" and isinstance(args.get("source_root"), str) and args["source_root"].strip():
                from pathlib import Path
                source_root = Path(args["source_root"]).resolve()
            else:
                raise ValueError("invalid cumulative source package")
            folder, session = p.select_session(source_root, args["account_label"], args.get("scan_id"))
            from .garage_profile import merge_user_garage
            target = root / "output/user-garage/accounts" / key / "garage.json"
            profile = p.load_profile(target)
            merge_user_garage(profile, source_root, session["scan_id"], args["account_label"],
                              stopping=lambda: context.tasker.stopping)
            if context.tasker.stopping:
                return False
            p.save_profile(target, profile)
            if not context.tasker.stopping:
                from .mp_garage_index import write_planner
                name = f"MA9-累计车单-{len(profile['scan_sources'])}.html"
                try:
                    write_planner(root, target.parent, cumulative=profile, filename=name,
                                  stopping=lambda: context.tasker.stopping)
                    gui_message(context, f"累计车单已生成，打开 `{target.parent / name}` 可补录新车或调整多人和擂台顺序。")
                except FileExistsError:
                    gui_message(context, f"已保留原累计车单 `{target.parent / name}`。")
                except Exception as error:
                    gui_message(context, f"累计记录已保存，车单生成失败，原因为 {error}。")
            gui_message(context, f"累计车库已输出：`{target}`。账号标签 {profile['account_label']}，已累计 {len(profile['scan_sources'])} 次扫描、{len(p.owned_vehicle_ids(profile))} 个已拥有名称。原扫描文件保持；历史来源分扫描保存，不代表本次新识别或全库无遗漏。")
            return True
        except Exception as error:
            gui_message(context, f"累计车库未完成：{error}。已有扫描和累计文件保持。")
            return False
