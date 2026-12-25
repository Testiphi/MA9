"""Environment traffic-light diagnostics and human-friendly stop advice for ``dashboard_data``.

Pure read-only inspection of ``engine_gray.json``, ``android_latency.json``, OCR models,
``starts.jsonl`` lock state, ``account.json`` rest cooldown, and ``override_status``.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from ..ocr_models import ENGLISH_OCR_PINS, verified_ocr_models
from .ledger import UNRESOLVED


def read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def human_stop_advice(code: str, fault: str = "") -> tuple[str, str, str]:
    """Return ``(level_zh, reason_zh, next_step_zh)`` without importing legacy workflow modules."""
    raw = f"{fault}:{code}".lower().strip(":")
    if not raw or raw in ("idle", "none"):
        return ("就绪", "当前无停机告警，安全门禁待命中", "直接选择车辆战利品或多人模式开始运行即可。")
    if any(k in raw for k in ("goal", "completed", "round_limit", "finished", "target_reached")):
        return ("完成", "设定局数或里程碑目标已顺利达成", "无需人工处理，可随时开启下一批任务。")
    if "preview" in raw or "dry_run" in raw:
        return ("完成", "零发车状态机预演已通过", "选车与门禁核验正常，确认无误后可切换实战模式。")
    if any(k in raw for k in ("empty", "no_playable_car", "no_available_car", "tickets_exhausted")):
        return ("正常停止", "可用油量或免费活动票已用完（0 蓝币消耗）", "等待车辆自然回油或活动票恢复，系统绝不自动买油补票。")
    if "closed" in raw or "missing" in raw:
        return ("正常停止", "当期赛事暂未开放或等待每日刷新", "系统将按计划自动轮休，或检查游戏内赛事开放时间。")
    if any(k in raw for k in ("session", "conflict", "account_in_use")):
        return ("自愈中", "检测到异地登录/顶号，已进入 30 分钟保护冷却", "冷却期内请勿强行双开抢号，倒计时结束后会自动恢复。")
    if any(k in raw for k in ("wallet", "dropped", "spending", "hazard", "purchase")):
        return ("出现异常", "零消费安全门禁拦截到价格/弹窗或余额波动", "请先查看游戏画面关闭商店/促销框并核对顶栏蓝币，确认无误后再回主页重试。")
    if any(k in raw for k in ("unresolved", "start_unknown", "suspected_start")):
        return ("出现异常", "存在未决发车锁，为防重发已锁定新开赛", "请先看游戏是否仍在比赛；确认不在比赛并核查原始截图后，再执行人工解锁。")
    if "stopped" in raw:
        return ("正常停止", "已按用户指令安全停止", "在途状态已妥善保存，随时可继续运行。")
    return ("出现异常", f"运行安全暂停（{code[:48]}）", "请检查当前游戏画面是否停在异常弹窗，回到游戏主页后重试。")


def check_ocr_models_lamp(bundle_root: Path) -> dict[str, str]:
    primary_candidates = (
        bundle_root / "resource/model/ocr",
        bundle_root / "assets/resource/model/ocr",
        bundle_root / "ocr",
        bundle_root / "assets/MaaCommonAssets/OCR/ppocr_v5/zh_cn",
    )
    has_primary = any(
        all((folder / f).is_file() for f in ("det.onnx", "rec.onnx", "keys.txt"))
        for folder in primary_candidates
    )
    try:
        eng = verified_ocr_models(bundle_root)
    except ValueError:
        return {
            "key": "ocr_models",
            "label_zh": "OCR 识别模型完整性",
            "lamp": "red",
            "value_zh": "英文车名模型哈希校验失败",
            "advice_zh": "english_v4 模型文件损坏或被篡改，请重新释放完整安装包。",
        }
    if has_primary and eng:
        return {
            "key": "ocr_models",
            "label_zh": "OCR 识别模型完整性",
            "lamp": "green",
            "value_zh": f"PP-OCRv5 + english_v4 ({len(ENGLISH_OCR_PINS)} 项哈希通过)",
            "advice_zh": "中英文识别模型均完整无篡改。",
        }
    if has_primary:
        return {
            "key": "ocr_models",
            "label_zh": "OCR 识别模型完整性",
            "lamp": "green",
            "value_zh": "PP-OCRv5 主模型就绪（开发树模式）",
            "advice_zh": "主文字识别模型完整；打包分发时将自动校验 english_v4。",
        }
    return {
        "key": "ocr_models",
        "label_zh": "OCR 识别模型完整性",
        "lamp": "red",
        "value_zh": "未找到主 OCR 模型文件",
        "advice_zh": "缺少 det.onnx / rec.onnx / keys.txt，请检查 assets 或安装包目录。",
    }


def _capture_and_viewport_lamps(data_root: Path) -> tuple[dict[str, str], dict[str, str]]:
    lat = read_json_dict(data_root / "config/android_latency.json")
    cap_p50 = lat.get("capture_p50_ms")
    if isinstance(cap_p50, (int, float)):
        backend = str(lat.get("input_backend") or "本机通道")
        cap_lamp = "green" if cap_p50 <= 90 else ("yellow" if cap_p50 <= 160 else "red")
        cap_val = f"{backend} · 截屏 p50 {cap_p50}ms"
        cap_adv = (
            "帧延迟健康，满足自动驾驶与选车采样需求。"
            if cap_lamp == "green"
            else "截屏耗时偏高，建议关闭高耗电后台或重新执行延迟校准。"
        )
    else:
        cap_lamp, cap_val = "green", "桌面 / MuMu 标准控制器通道"
        cap_adv = "手机端首次运行前可先点一次「延迟校准」记录触控提前量。"

    raw_sz = lat.get("raw_size")
    if isinstance(raw_sz, list) and len(raw_sz) == 2 and all(type(x) is int and x > 0 for x in raw_sz):
        w, h = int(raw_sz[0]), int(raw_sz[1])
        ok_vp = h >= 540 and w >= int(h * 1.25)
        vp_lamp = "green" if ok_vp else "red"
        vp_val = f"{w}×{h}（{'横屏正常' if ok_vp else '非横屏/过低'}）"
        vp_adv = (
            "分辨率与宽高比符合自适应视口投影要求。"
            if ok_vp
            else "请将模拟器或手机切为横屏（建议 1280×720 或 16:9/20:9 横屏）。"
        )
    else:
        vp_lamp, vp_val = "green", "1280×720 基准自适应视口"
        vp_adv = "运行时自动按实际帧高度与安全区投影 UI 坐标。"
    return (
        {"key": "capture", "label_zh": "截屏通道与响应延迟", "lamp": cap_lamp, "value_zh": cap_val, "advice_zh": cap_adv},
        {"key": "viewport", "label_zh": "画面分辨率与视口比例", "lamp": vp_lamp, "value_zh": vp_val, "advice_zh": vp_adv},
    )


def _ledger_and_override_lamps(
    ledger_info: Mapping[str, Any],
    ov_status: Mapping[str, Any],
) -> tuple[dict[str, str], dict[str, str]]:
    open_entry = ledger_info.get("open_entry")
    if ledger_info.get("damaged"):
        led_lamp, led_val = "red", "starts.jsonl 账本存在损坏记录"
        led_adv = "请先备份 debug/engine/starts.jsonl 并人工核查最后一条发车状态。"
    elif open_entry and open_entry.get("phase") == UNRESOLVED:
        led_lamp = "red"
        led_val = f"未决发车锁 #{open_entry.get('id')} ({open_entry.get('job')})"
        led_adv = "为严防重复扣油/扣票已停机：请人工查看游戏画面与截图确认无在途比赛后再解锁。"
    elif open_entry:
        led_lamp = "green"
        led_val = f"在途事务 #{open_entry.get('id')} ({open_entry.get('phase')})"
        led_adv = "单局发车锁正常持有中，结算核账后自动闭环。"
    else:
        led_lamp, led_val = "green", "0 未决锁 · 最多发一次门禁闭环正常"
        led_adv = "所有历史发车事务均已核账闭环，无悬挂锁。"

    if not ov_status.get("valid", True):
        ov_lamp = "yellow"
        ov_val = "热更包校验未通过 · 已安全回退内置资源"
        ov_adv = f"检测到异常（{', '.join(ov_status.get('warnings', [])[:2])}），已自动 fail-closed 使用内置数据。"
    elif ov_status.get("active"):
        ov_lamp = "green"
        ov_val = f"热更包 {ov_status.get('pack_version')}（{ov_status.get('file_count')} 个纯数据文件）"
        ov_adv = "SHA-256 与结构校验全部通过，纯数据热覆盖生效中。"
    else:
        ov_lamp, ov_val = "green", "内置基准资源（无外部覆盖）"
        ov_adv = "后续赛事/路线更新可直接导入离线 .ma9p 纯数据规则包免重装升级。"
    return (
        {"key": "start_ledger", "label_zh": "发车账本锁与防重发", "lamp": led_lamp, "value_zh": led_val, "advice_zh": led_adv},
        {"key": "override_pack", "label_zh": "纯数据热更新规则包", "lamp": ov_lamp, "value_zh": ov_val, "advice_zh": ov_adv},
    )


def build_diagnostics(
    bundle_root: Path,
    data_root: Path,
    gray: Mapping[str, Any],
    ledger_info: Mapping[str, Any],
    ov_status: Mapping[str, Any],
    rest_until: float,
    now_ts: float,
) -> list[dict[str, str]]:
    """Evaluate the 7 traffic-light diagnostic rows with plain-Chinese repair advice."""
    modes = gray.get("modes") or {}
    eng_lamp = "green" if (gray.get("enabled") and modes.get("multiplayer") and modes.get("daily_loot")) else "yellow"
    eng_val = "事务状态机内核（多人 + 战利品已接管）" if eng_lamp == "green" else "部分模式处于旧回退开关"
    eng_adv = (
        "发车门禁 Policy(3, 0.40, CLEAR) 与静止帧省电已启用。"
        if eng_lamp == "green"
        else "建议保持 config/engine_gray.json 默认开启状态机内核。"
    )
    cap_row, vp_row = _capture_and_viewport_lamps(data_root)
    if rest_until > now_ts:
        mins = max(1, int(round((rest_until - now_ts) / 60.0)))
        cli_lamp, cli_val = "yellow", f"顶号保护冷却中（剩余约 {mins} 分钟）"
        cli_adv = "检测到另一设备登录，冷却结束后自动重连，避免反复互顶封号。"
    else:
        cli_lamp, cli_val = "green", "国服客户端通道正常 · 无顶号冷却"
        cli_adv = "支持国服华为/官服客户端自动唤醒与跨日安全回主页。"
    led_row, ov_row = _ledger_and_override_lamps(ledger_info, ov_status)
    return [
        {"key": "engine", "label_zh": "引擎核心与架构模式", "lamp": eng_lamp, "value_zh": eng_val, "advice_zh": eng_adv},
        cap_row,
        vp_row,
        {"key": "client", "label_zh": "游戏客户端与顶号保护", "lamp": cli_lamp, "value_zh": cli_val, "advice_zh": cli_adv},
        check_ocr_models_lamp(bundle_root),
        led_row,
        ov_row,
    ]


__all__ = ["build_diagnostics", "check_ocr_models_lamp", "human_stop_advice", "read_json_dict"]
