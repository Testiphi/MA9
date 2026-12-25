"""Copy one closed Android cycle and only its linked audit evidence over USB."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import subprocess


SESSION = re.compile(r"\d{8}-\d{6}-[a-f0-9]{8}", re.ASCII)
LOOT = re.compile(r"android-\d{8}-\d{6}-\d{6}", re.ASCII)
REPORT = re.compile(r"\d{8}-\d{6}-\d{6}_(multiplayer|daily_loot)\.json", re.ASCII)
BASE = "files/ma9_data/debug"


def _valid(value, pattern):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("无效的会话编号或回执名")
    return value


def reader(adb: Path, serial: str):
    if not serial or serial.strip() != serial:
        raise ValueError("需指定完整的设备序列号")
    cmd = [str(adb), "-s", serial, "exec-out", "run-as", "com.ma9.host.debug"]

    def read(path, *, listing=False):
        operation = ["ls", "-1"] if listing else ["cat"]
        return subprocess.check_output([*cmd, *operation, BASE + "/" + path], timeout=30)

    return read


def collect(read, session: str):
    """Resolve all links in memory before writing. Do not copy screenshots or preferences."""
    session = _valid(session, SESSION)
    files = {}

    def get(path):
        data = read(path)
        if path.endswith(".jsonl"):
            if not data.endswith(b"\n"):
                raise ValueError("不完整的事件日志")
            content = [json.loads(line) for line in data.splitlines()]
        else:
            content = json.loads(data)
        files[path] = data
        return content

    folder = "basic_cycle/" + session
    summary = get(folder + "/summary.json")
    if summary.get("session") != session or summary.get("state") not in ("completed","aborted"):
        raise ValueError("轮转仍在运行或会话编号不一致")
    events = get(folder + "/events.jsonl")
    if not events or events[-1].get("event") != "end":
        raise ValueError("缺少轮转结束回执")
    expected = {}
    for item in events:
        if item.get("event") != "accepted" or not item.get("session"):
            continue
        key = item["key"]
        if key not in ("classic", "trial", "daily_loot"):
            raise ValueError("未知的轮转项目")
        link = _valid(item["session"], LOOT if key == "daily_loot" else SESSION)
        if link in expected:
            raise ValueError("轮转中出现重复的业务会话")
        expected[link] = (key, item["skipped"])

    # Report timestamps are completion times. Use the next cycle only as an
    # upper bound, and always join on the business session ID, never on time.
    names = read("basic_cycle", listing=True).decode().splitlines()
    until = min((n[:15] for n in names if SESSION.fullmatch(n) and n[:15] > session[:15]), default="~")
    matched = set()
    for name in sorted(read("android_runs", listing=True).decode().splitlines()):
        match = REPORT.fullmatch(name)
        if not match or not session[:15] <= name[:15] <= until:
            continue
        path = "android_runs/" + name
        data = read(path)
        host = json.loads(data)
        report = host.get("report") or {}
        loot = match[1] == "daily_loot"
        links = (report.get("sessions") or [PurePosixPath(report.get("log_dir") or "").name]
                 if loot else [report.get("session")])
        if not isinstance(links, list) or not links or links[0] not in expected:
            continue
        first = links[0]
        key, skipped = expected[first]
        if first in matched or host.get("task_id") != match[1] or loot != (key == "daily_loot"):
            raise ValueError("宿主回执重复或项目不符")
        matched.add(first)
        files[path] = data
        if skipped or summary["kind"] in ("check","preview"):
            continue
        if loot:
            for link in links:
                get("daily_loot/" + _valid(link, LOOT) + "/events.jsonl")
        else:
            prefix = "mp_trial/sessions/" if key == "trial" else "sessions/"
            for filename in ("summary.json", "rounds.jsonl"):
                get(prefix + first + "/" + filename)
    if matched != set(expected):
        raise ValueError("未找到所有已接收业务会话的唯一宿主回执")
    if any(read(path) != files[path] for path in (folder+"/summary.json", folder+"/events.jsonl")):
        raise ValueError("轮转记录在读取过程中发生变化")
    return files


def write_new(output: Path, files):
    output.mkdir(parents=True, exist_ok=False)
    (output / "android_runs").mkdir()
    hashes = {}
    for name, data in files.items():
        path = output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as file:
            file.write(data)
        hashes[name] = sha256(data).hexdigest()
    with (output / "manifest.json").open("x", encoding="utf-8") as file:
        json.dump(hashes, file, indent=2, sort_keys=True)


def main():
    parser = argparse.ArgumentParser(description="只读导出 MA9 安卓调试宿主的一次已结束轮转")
    parser.add_argument("--adb", required=True, type=Path)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--output", required=True, type=Path, help="新的本地 debug 目录，已有目录不覆盖")
    parser.add_argument("session")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("输出目录已存在")
    files = collect(reader(args.adb, args.serial), args.session)
    write_new(args.output, files)
    print(f"{args.session} 已导出 {len(files)} 份记录")


if __name__ == "__main__":
    main()
