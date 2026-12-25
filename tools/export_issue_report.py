"""Export a privacy-safe, sanitized diagnostic and track-telemetry Markdown snippet for GitHub Issues.

Reads only allowlisted local diagnostic summaries (stop reason, engine journal/board
counts, event log codes, and optional unmatched-track / v3 tape aggregate stats).
Never reads screenshots, config/garage.json, webhook files, or raw account balances,
and scrubs local paths, URLs, secrets, UIDs, and hardware serial numbers.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys
import zipfile
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

_SENSITIVE_KEY = re.compile(
    r"url|secret|password|token|authorization|webhook|endpoint|account|uid|player_id|"
    r"user_id|nickname|open_id|serial|address|before|after|balance|blue_tokens|coins",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://[^\s\"')>\]]+", re.IGNORECASE)
_WIN_USER_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\\s\"']+\\?", re.IGNORECASE)
_POSIX_USER_RE = re.compile(r"/(?:Users|home)/[^/\s\"']+/")
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\(?:[^\\\s\"':]+\\)+[^\\\s\"':]*")
_IPV4_PORT_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{2,5})?\b")
_UID_INLINE_RE = re.compile(r"(?i)\b(?:uid|userid|player_?id|账号|昵称)\s*[:=：]\s*[^\s,;，；\"']+")
_SERIAL_INLINE_RE = re.compile(r"\b[A-Z0-9]{8,16}\b")

_SAFE_UPPER_TOKENS = frozenset({
    "CLEAR", "GLYPH", "PRICE", "CONFIRM", "TOUCHDRIVE", "START_RACE",
    "UNRESOLVED", "TRANSIENT", "CONFLICT", "SPENDING", "HAS_OIL", "NO_OIL",
})


def sanitize_text(text: str, *, root: Path | None = None) -> str:
    """Scrub local filesystem paths, URLs, IPs, inline UIDs, and device serials."""
    out = str(text)
    if root is not None:
        for variant in {str(root), str(root).replace("\\", "/")}:
            if variant:
                out = out.replace(variant, "<MA9_ROOT>")
    out = _URL_RE.sub("<REDACTED_URL>", out)
    out = _UID_INLINE_RE.sub("<REDACTED_ID>", out)
    out = _WIN_USER_RE.sub("<USER_HOME>/", out)
    out = _POSIX_USER_RE.sub("<USER_HOME>/", out)
    out = _WIN_PATH_RE.sub("<LOCAL_PATH>", out)

    def _ip_repl(match: re.Match[str]) -> str:
        val = match.group(0)
        return "<LOOPBACK_ADB>" if val.startswith("127.0.0.1") else "<REDACTED_ADDR>"

    out = _IPV4_PORT_RE.sub(_ip_repl, out)

    def _serial_repl(match: re.Match[str]) -> str:
        tok = match.group(0)
        if tok in _SAFE_UPPER_TOKENS or tok.isdigit():
            return tok
        # Redact mixed alphanumeric hardware serials such as HA29ERJX
        if any(c.isalpha() for c in tok) and any(c.isdigit() for c in tok):
            return "<REDACTED_TOKEN>"
        return tok

    return _SERIAL_INLINE_RE.sub(_serial_repl, out)


def sanitize_obj(obj: Any, *, root: Path | None = None) -> Any:
    """Recursively scrub a JSON-like structure using strict key and string filters."""
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            key_str = str(k)
            if _SENSITIVE_KEY.search(key_str):
                cleaned[key_str] = "<REDACTED>"
            else:
                cleaned[key_str] = sanitize_obj(v, root=root)
        return cleaned
    if isinstance(obj, list):
        return [sanitize_obj(item, root=root) for item in obj]
    if isinstance(obj, str):
        return sanitize_text(obj, root=root)
    return obj


def _read_version_info(root: Path) -> dict[str, Any]:
    info: dict[str, Any] = {}
    manifest = root / "baseline_manifest.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            for k in ("version", "package_kind", "framework_version"):
                if k in data:
                    info[k] = sanitize_text(str(data[k]), root=root)
        except Exception:
            pass
    for rel in ("interface.json", "assets/interface.json"):
        iface = root / rel
        if iface.is_file():
            try:
                data = json.loads(iface.read_text(encoding="utf-8"))
                if data.get("version"):
                    info.setdefault("interface_version", sanitize_text(str(data["version"]), root=root))
                break
            except Exception:
                pass
    return info or {"version": "source-checkout"}


def _summarize_player_stop(debug_dir: Path, root: Path) -> dict[str, Any] | None:
    stop_file = debug_dir / "player-stop.json"
    if not stop_file.is_file():
        return None
    try:
        raw = json.loads(stop_file.read_text(encoding="utf-8"))
    except Exception:
        return {"error": "unreadable_player_stop_json"}
    if not isinstance(raw, dict):
        return None
    allow = ("task", "mode", "stage", "reason", "code", "suggestion", "updated_at", "timestamp")
    picked = {k: raw[k] for k in allow if k in raw}
    return sanitize_obj(picked or raw, root=root)


def _summarize_engine(debug_dir: Path, root: Path, *, max_journal: int = 20) -> dict[str, Any] | None:
    eng = debug_dir / "engine"
    if not eng.is_dir():
        return None
    summary: dict[str, Any] = {}
    board_p = eng / "board.json"
    if board_p.is_file():
        try:
            board = json.loads(board_p.read_text(encoding="utf-8"))
            jobs = {}
            for name, j in (board.get("jobs") or {}).items():
                if isinstance(j, dict):
                    jobs[name] = {
                        "rounds": j.get("rounds", 0),
                        "faults": j.get("faults", 0),
                        "empties": j.get("empties", 0),
                        "reason": sanitize_text(str(j.get("reason") or ""), root=root),
                        "parked": bool(j.get("parked_until", 0) > 0),
                    }
            summary["jobs"] = jobs
        except Exception:
            summary["jobs_error"] = "unreadable_board_json"

    starts_p = eng / "starts.jsonl"
    if starts_p.is_file():
        try:
            by_id: dict[Any, dict[str, Any]] = {}
            for line in starts_p.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.strip():
                    row = json.loads(line)
                    by_id[row.get("id")] = row
            phases = Counter(str(r.get("phase") or "unknown") for r in by_id.values())
            any_drops = any(bool((r.get("facts") or {}).get("drops")) for r in by_id.values())
            summary["ledger"] = {
                "unique_starts": len(by_id),
                "phases": dict(phases),
                "zero_balance_drops": not any_drops,
            }
        except Exception:
            summary["ledger_error"] = "unreadable_starts_jsonl"

    journal_p = eng / "journal.jsonl"
    if journal_p.is_file():
        try:
            lines = [l for l in journal_p.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
            tail = []
            for line in lines[-max_journal:]:
                row = json.loads(line)
                # Drop raw OCR words to prevent leaking player/club nicknames
                row.pop("words", None)
                tail.append(sanitize_obj(row, root=root))
            summary["journal_tail"] = tail
        except Exception:
            summary["journal_error"] = "unreadable_journal_jsonl"
    return summary or None


def _summarize_event_log(debug_dir: Path, root: Path, *, max_lines: int = 15) -> list[str]:
    log_p = debug_dir / "ma9-events.log"
    if not log_p.is_file():
        return []
    try:
        lines = [l.strip() for l in log_p.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
    except Exception:
        return []
    return [sanitize_text(line, root=root) for line in lines[-max_lines:]]


def _summarize_track_telemetry(debug_dir: Path, root: Path) -> dict[str, Any]:
    telemetry: dict[str, Any] = {}
    unmatched_p = debug_dir / "mp_unmatched_tracks.jsonl"
    if unmatched_p.is_file():
        counts: Counter[str] = Counter()
        for line in unmatched_p.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                city = sanitize_text(str(row.get("city") or row.get("big") or "?"), root=root)[:24]
                track = sanitize_text(str(row.get("track") or row.get("small") or row.get("raw") or "?"), root=root)[:40]
                counts[f"{city} / {track}"] += 1
            except Exception:
                continue
        if counts:
            telemetry["unmatched_tracks_top20"] = dict(counts.most_common(20))

    v3_dir = debug_dir / "training_tapes/batches-v3"
    if v3_dir.is_dir():
        agg: dict[str, dict[str, Any]] = {}
        for zp in sorted(v3_dir.glob("ma9-v3-*.zip")):
            try:
                with zipfile.ZipFile(zp) as zf:
                    for name in zf.namelist():
                        if not name.endswith(".json"):
                            continue
                        doc = json.loads(zf.read(name).decode("utf-8", errors="replace"))
                        meta = doc.get("meta") if isinstance(doc, dict) else None
                        if not isinstance(meta, dict) or not meta.get("complete"):
                            continue
                        tr = meta.get("track") if isinstance(meta.get("track"), dict) else {}
                        city = str(tr.get("city") or "")
                        track = str(tr.get("track") or "")
                        if not city or not track:
                            continue
                        race = meta.get("race") if isinstance(meta.get("race"), dict) else {}
                        res = meta.get("result") if isinstance(meta.get("result"), dict) else {}
                        fp12 = str(race.get("strategy_sha256_12") or "none")[:12]
                        key = f"{city}/{track}@{fp12}"
                        slot = agg.setdefault(key, {"complete": 0, "clean_no_takeover": 0, "p1_finishes": 0, "best_time": None})
                        slot["complete"] += 1
                        if (race.get("fired_actions") or 0) > 0 and race.get("fallback_takeover_triggered") is False:
                            slot["clean_no_takeover"] += 1
                        if res.get("finish_rank") == 1:
                            slot["p1_finishes"] += 1
                        rt = res.get("race_time")
                        if isinstance(rt, str) and re.fullmatch(r"\d{2}:\d{2}[.:]\d{3}", rt):
                            norm_rt = rt[:5] + "." + rt[6:]
                            if slot["best_time"] is None or norm_rt < slot["best_time"]:
                                slot["best_time"] = norm_rt
            except Exception:
                continue
        if agg:
            top_items = sorted(agg.items(), key=lambda kv: (-kv[1]["clean_no_takeover"], -kv[1]["complete"]))[:30]
            telemetry["strategy_runs_top30"] = {k: v for k, v in top_items}
    return telemetry


def build_issue_report(root: Path, *, debug_dir: Path | None = None, include_track_telemetry: bool = False) -> dict[str, Any]:
    root = Path(root).resolve()
    dbg = Path(debug_dir).resolve() if debug_dir is not None else (root / "debug")
    report: dict[str, Any] = {
        "schema": "ma9.sanitized_issue_report.v1",
        "privacy_notice": "Paths, URLs, secrets, balances, screenshots, and personal garage files are excluded.",
        "version": _read_version_info(root),
        "player_stop": _summarize_player_stop(dbg, root),
        "engine": _summarize_engine(dbg, root),
        "recent_events": _summarize_event_log(dbg, root),
    }
    if include_track_telemetry:
        report["track_telemetry"] = _summarize_track_telemetry(dbg, root)
    return report


def format_markdown(report: dict[str, Any]) -> str:
    lines = [
        "### MA9 自动脱敏诊断摘要",
        "",
        "> 本摘要由 `tools/export_issue_report.py` 本地生成，已自动剔除本机路径、账号/UID、余额数值、车库清单与截图。",
        "",
        f"- **版本信息**：`{json.dumps(report.get('version') or {}, ensure_ascii=False)}`",
    ]
    if report.get("player_stop"):
        lines.append(f"- **最近停机记录 (`player-stop.json`)**：`{json.dumps(report['player_stop'], ensure_ascii=False)}`")
    eng = report.get("engine")
    if isinstance(eng, dict):
        if "ledger" in eng:
            lines.append(f"- **状态机账本概览**：`{json.dumps(eng['ledger'], ensure_ascii=False)}`")
        if "jobs" in eng:
            lines.append(f"- **状态机任务统计**：`{json.dumps(eng['jobs'], ensure_ascii=False)}`")
        if eng.get("journal_tail"):
            lines.extend(["", "<details><summary>状态机最近事件尾部（已脱敏）</summary>", "", "```json"])
            for item in eng["journal_tail"]:
                lines.append(json.dumps(item, ensure_ascii=False))
            lines.extend(["```", "</details>"])
    if report.get("recent_events"):
        lines.extend(["", "<details><summary>最近事件码日志 (`ma9-events.log`)</summary>", "", "```text"])
        lines.extend(report["recent_events"])
        lines.extend(["```", "</details>"])
    if report.get("track_telemetry"):
        lines.extend([
            "",
            "<details><summary>匿名赛道识别与策略完赛统计（供维护者扩充别名与晋升路线）</summary>",
            "",
            "```json",
            json.dumps(report["track_telemetry"], ensure_ascii=False, indent=2),
            "```",
            "</details>",
        ])
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="MA9 分发包目录或源码根目录")
    parser.add_argument("--debug-dir", type=Path, help="指定 debug 目录（默认 <root>/debug）")
    parser.add_argument("--include-track-telemetry", action="store_true",
                        help="附带匿名未匹配赛道名与策略完赛统计（不含个人车库与截图）")
    parser.add_argument("--json", action="store_true", help="输出纯 JSON 而非 Markdown")
    parser.add_argument("--output", type=Path, help="保存到指定文件（默认打印到标准输出）")
    args = parser.parse_args(argv)

    report = build_issue_report(
        args.root,
        debug_dir=args.debug_dir,
        include_track_telemetry=args.include_track_telemetry,
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n" if args.json else format_markdown(report)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
        print(f"已导出脱敏诊断摘要：{args.output}", file=sys.stderr)
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
