"""Environment traffic-light diagnostics and plain-Chinese stop advice for ``dashboard_data``.

Pure read-only inspection with concise user-facing wording:
- Green items: ``<= 8`` chars short conclusion, empty ``advice_zh`` (not expanded in UI);
- Yellow/Red items: 1-sentence ``<= 20`` chars plain-Chinese fix hint;
- Zero developer jargon or internal English tokens in visible strings.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from ..ocr_models import verified_ocr_models
from .input_guard import INPUT_DISCONNECTED_PROMPT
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
    """Return ``(level_zh, reason_zh, next_step_zh)`` in plain, jargon-free Chinese."""
    raw = f"{fault}:{code}".lower().strip(":")
    if not raw or raw in ("idle", "none", "ready"):
        return ("就绪", "安全保护待命中", "点「连续挂多人中（2 小时）」或战利品即可开始。")
    if any(k in raw for k in ("goal", "completed", "round_limit", "finished", "target_reached")):
        return ("完成", "本批设定目标已达成", "无需处理，可随时开启下一批。")
    if "preview" in raw or "dry_run" in raw:
        return ("完成", "零发车预演已通过", "选车正常，可直接切换实战运行。")
    if any(k in raw for k in ("empty", "no_playable_car", "no_available_car", "tickets_exhausted")):
        return ("正常停止", "可用油量或免费票已用完", "等待自然回油或回票，系统绝不买油补票。")
    if "closed" in raw or "missing" in raw:
        return ("正常停止", "当期赛事暂未开放", "请确认游戏内活动开放时间后再试。")
    if any(k in raw for k in ("input_channel", "input:")):
        return ("出现异常", INPUT_DISCONNECTED_PROMPT, "请在系统设置重新开启 MA9 无障碍服务。")
    if any(k in raw for k in ("session", "conflict", "account_in_use")):
        return ("自愈中", "检测到异地登录，冷却等待中", "冷却结束自动重连，期间请勿强行抢登。")
    if any(k in raw for k in ("wallet", "dropped", "spending", "hazard", "purchase")):
        return ("出现异常", "检测到促销弹窗或余额变化已停手", "请先关闭游戏内商店框并核对蓝币。")
    if any(k in raw for k in ("unresolved", "start_unknown", "suspected_start")):
        return ("出现异常", "上局比赛状态待确认，已暂停新开赛", "请先看游戏不在比赛后，再人工确认解锁。")
    if "stopped" in raw:
        return ("正常停止", "已按指令安全停止", "可随时继续开始运行。")
    return ("出现异常", "画面未确认已安全暂停", "请检查游戏是否停在弹窗，回主页后重试。")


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
        verified_ocr_models(bundle_root)
    except ValueError:
        return {
            "key": "ocr_models",
            "label_zh": "文字识别库",
            "lamp": "red",
            "value_zh": "字库校验异常",
            "advice_zh": "识别文件损坏，请重新安装完整包",
        }
    if has_primary:
        return {
            "key": "ocr_models",
            "label_zh": "文字识别库",
            "lamp": "green",
            "value_zh": "字库完整",
            "advice_zh": "",
        }
    return {
        "key": "ocr_models",
        "label_zh": "文字识别库",
        "lamp": "red",
        "value_zh": "缺少字库",
        "advice_zh": "未找到识别文件，请重新释放安装包",
    }


def _capture_and_viewport_lamps(data_root: Path) -> tuple[dict[str, str], dict[str, str]]:
    lat = read_json_dict(data_root / "config/android_latency.json")
    cap_p50 = lat.get("capture_p50_ms")
    if isinstance(cap_p50, (int, float)):
        ms = int(round(cap_p50))
        cap_lamp = "green" if ms <= 90 else ("yellow" if ms <= 160 else "red")
        cap_val = f"延迟{ms}ms" if cap_lamp == "green" else f"偏慢{ms}ms"
        cap_adv = "" if cap_lamp == "green" else "请关闭高耗电后台或重测延迟"
    else:
        cap_lamp, cap_val, cap_adv = "green", "画面正常", ""

    raw_sz = lat.get("raw_size")
    if isinstance(raw_sz, list) and len(raw_sz) == 2 and all(type(x) is int and x > 0 for x in raw_sz):
        w, h = int(raw_sz[0]), int(raw_sz[1])
        ok_vp = h >= 540 and w >= int(h * 1.25)
        vp_lamp = "green" if ok_vp else "red"
        vp_val = "横屏正常" if ok_vp else "非横屏"
        vp_adv = "" if ok_vp else "请将游戏切为横屏后再启动"
    else:
        vp_lamp, vp_val, vp_adv = "green", "横屏正常", ""
    return (
        {"key": "capture", "label_zh": "截屏与延迟", "lamp": cap_lamp, "value_zh": cap_val, "advice_zh": cap_adv},
        {"key": "viewport", "label_zh": "屏幕方向", "lamp": vp_lamp, "value_zh": vp_val, "advice_zh": vp_adv},
    )


def _client_lamp(data_root: Path, rest_until: float, now_ts: float) -> dict[str, str]:
    if rest_until > now_ts:
        mins = max(1, int(round((rest_until - now_ts) / 60.0)))
        return {
            "key": "client",
            "label_zh": "游戏渠道服",
            "lamp": "yellow",
            "value_zh": f"冷却{mins}分",
            "advice_zh": "顶号冷却结束自动恢复，勿强行抢登",
        }
    from ..issue_report import sanitize_text
    ch_doc = read_json_dict(data_root / "config/game_channel.json")
    installed = ch_doc.get("installed")
    selected = sanitize_text(str(ch_doc.get("selected_channel") or "").strip())
    if isinstance(installed, list):
        if not installed:
            return {
                "key": "client",
                "label_zh": "游戏渠道服",
                "lamp": "yellow",
                "value_zh": "未扫到游戏",
                "advice_zh": "请先安装国服客户端",
            }
        if selected and selected != "自动":
            val = f"{selected[:4]}端就绪"
        elif len(installed) == 1 and isinstance(installed[0], Mapping):
            only = sanitize_text(str(installed[0].get("channel") or "国服"))[:4]
            val = f"{only}端就绪"
        else:
            val = f"已装{len(installed)}渠道"
        return {"key": "client", "label_zh": "游戏渠道服", "lamp": "green", "value_zh": val, "advice_zh": ""}
    return {"key": "client", "label_zh": "游戏渠道服", "lamp": "green", "value_zh": "渠道正常", "advice_zh": ""}


def _ledger_and_override_lamps(
    ledger_info: Mapping[str, Any],
    ov_status: Mapping[str, Any],
) -> tuple[dict[str, str], dict[str, str]]:
    open_entry = ledger_info.get("open_entry")
    if ledger_info.get("damaged"):
        led_lamp, led_val, led_adv = "red", "记录待核对", "请核对游戏内蓝币后重启应用"
    elif open_entry and open_entry.get("phase") == UNRESOLVED:
        led_lamp, led_val, led_adv = "red", "上局待确认", "确认游戏不在比赛后再人工解锁"
    elif open_entry:
        led_lamp, led_val, led_adv = "green", "本局保护中", ""
    else:
        led_lamp, led_val, led_adv = "green", "0消费正常", ""

    if not ov_status.get("valid", True):
        ov_lamp, ov_val, ov_adv = "yellow", "已回退内置", "外部规则包异常，已自动改用内置规则"
    elif ov_status.get("active"):
        ov_lamp, ov_val, ov_adv = "green", "热更已生效", ""
    else:
        ov_lamp, ov_val, ov_adv = "green", "内置默认", ""
    return (
        {"key": "start_ledger", "label_zh": "零消费保护", "lamp": led_lamp, "value_zh": led_val, "advice_zh": led_adv},
        {"key": "override_pack", "label_zh": "赛道规则包", "lamp": ov_lamp, "value_zh": ov_val, "advice_zh": ov_adv},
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
    """Evaluate the 7 traffic-light diagnostic rows with concise human-friendly copy."""
    modes = gray.get("modes") or {}
    eng_ok = bool(gray.get("enabled") and modes.get("multiplayer") and modes.get("daily_loot"))
    eng_row = {
        "key": "engine",
        "label_zh": "运行内核",
        "lamp": "green" if eng_ok else "yellow",
        "value_zh": "新核已启用" if eng_ok else "部分旧模式",
        "advice_zh": "" if eng_ok else "建议保持默认新内核开启",
    }
    cap_row, vp_row = _capture_and_viewport_lamps(data_root)
    cli_row = _client_lamp(data_root, rest_until, now_ts)
    led_row, ov_row = _ledger_and_override_lamps(ledger_info, ov_status)
    return [
        eng_row,
        cap_row,
        vp_row,
        cli_row,
        check_ocr_models_lamp(bundle_root),
        led_row,
        ov_row,
    ]


__all__ = ["build_diagnostics", "check_ocr_models_lamp", "human_stop_advice", "read_json_dict"]
