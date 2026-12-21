"""Exercise the packaged MFA popup entry on local screenshots, without ADB."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

import cv2
import numpy as np
from maa.agent_client import AgentClient
from maa.controller import CustomController
from maa.resource import Resource
from maa.tasker import Tasker

ROOT = Path(__file__).resolve().parents[1]
HOME = "主页面_英语"
# Each synthetic tap transitions to Home. Validate the tap independently.
CASES = {
    HOME: ("home", None),
    "连接错误": ("home", (640, 496)),
    "车库外观广告": ("home", (964, 570)),
    "多人游戏_服务器错误": ("home", (1082, 247)),
    "多人游戏_结算_通行证升级": ("home", (1120, 144)),
    "每日超能礼包广告": ("home", (1080, 118)),
    "BXR氮气特效广告": ("spend_guard", None),
    "多人游戏_比赛中_神山垭口_坠落_进度50": ("race_in_progress", None),
    "多人游戏_匹配中": ("race_in_progress", None),
    "多人游戏_赛道加载_神山垭口_坠落": ("race_in_progress", None),
    "多人游戏_赛道加载_沙漠高速_沙漠狂奔": ("race_in_progress", None),
    "多人游戏_结算_奖励": ("settlement_continue", None),
    "synthetic_refill": ("home", (1039, 183)),
    "synthetic_refill_confirm": ("popup_changed_or_blocked", None),
    "synthetic_refill_missing_x": ("popup_changed_or_blocked", None),
}


def load(name):
    if name.startswith("synthetic_refill"):
        # No device capture is available for these dialogs. Use real X artwork
        # but keep the mocked layout separate from the historical samples.
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        frame[155:570, 220:1059] = (62, 34, 16)
        for text, pos in [("REFILL FUEL", (490, 196)), ("WATCH AD", (335, 512)),
                          ("CONFIRM" if name.endswith("_confirm") else "25", (700, 512))]:
            cv2.putText(frame, text, pos, cv2.FONT_HERSHEY_SIMPLEX, 1.4,
                        (255, 255, 255), 3, cv2.LINE_AA)
        if not name.endswith("_missing_x"):
            data = (ROOT / "assets/resource/image/navigation/loop/server_close.png").read_bytes()
            cross = cv2.imdecode(np.frombuffer(data, np.uint8), 1)
            frame[163:163+cross.shape[0], 1020:1020+cross.shape[1]] = cross
        return frame
    data = (ROOT / "captures" / (name + ".png")).read_bytes()
    frame = cv2.imdecode(np.frombuffer(data, np.uint8), 1)
    if frame is None or frame.shape != (720, 1280, 3):
        raise ValueError(name)
    return frame


class Replay(CustomController):
    def __init__(self):
        super().__init__()
        self.home = self.frame = load(HOME)
        self.inputs = []

    def connect(self):
        return True

    def request_uuid(self):
        return "offline"

    def reject(self, *args):
        self.inputs.append("unexpected")
        return False

    start_app = stop_app = swipe = touch_move = click_key = input_text = key_down = key_up = reject

    def shell(self, *args):
        self.reject()
        return None

    def screencap(self):
        return (self.home if self.inputs else self.frame).copy()

    def click(self, x, y, *args):
        self.inputs.append((x, y))
        return True

    def touch_down(self, contact, x, y, *args):
        return self.click(x, y)

    def touch_up(self, contact):
        return True


def exercise(work, pkg, tasker, ctrl):
    # The player menu no longer exposes this diagnostic. Bind to its packaged
    # entry directly and verify that it still has only the safe popup action.
    entry = "通用弹窗_入口"
    nodes = [node for path in (pkg / "resource/pipeline").glob("*.json")
             for name, node in json.loads(path.read_bytes()).items() if name == entry]
    if (len(nodes) != 1 or nodes[0].get("custom_action") != "ma9_popup_dismiss_safe"
            or nodes[0].get("action") != "Custom" or nodes[0].get("recognition") != "DirectHit"
            or nodes[0].get("custom_action_param") != {"return_home": True}
            or any(nodes[0].get(key) for key in ("next", "on_error", "interrupt"))):
        raise ValueError("missing or altered safe popup replay entry")
    report = pkg / "debug/popup_dismiss_live.json"
    failed = 0
    for name, (reason, target) in CASES.items():
        if (work / "stop.request").exists():
            raise InterruptedError
        ctrl.frame = load(name)
        ctrl.inputs.clear()
        before = report.stat().st_mtime_ns if report.exists() else None
        job = tasker.post_task(entry)
        deadline = time.monotonic() + 40
        while not job.done:
            if (work / "stop.request").exists() or time.monotonic() > deadline:
                raise InterruptedError(name)
            time.sleep(.1)
        fresh = report.exists() and report.stat().st_mtime_ns != before
        result = json.loads(report.read_bytes()) if fresh else {}
        taps = ctrl.inputs
        valid = not taps if target is None else (
            len(taps) == 1 and taps[0] != "unexpected"
            and all(abs(x-y) <= 6 for x, y in zip(taps[0], target))
        )
        ok = (valid and result.get("reason") == reason
              and job.succeeded == result.get("success") == (reason == "home"))
        failed += int(not ok)
        row = dict(name=name, passed=ok, job=job.succeeded, inputs=taps, report=result)
        with (work / "cases.jsonl").open("a", encoding="utf8") as out:
            print(json.dumps(row, ensure_ascii=False), file=out)
        print(name, ok, result.get("reason"), taps, flush=True)
    return int(bool(failed))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("work", type=Path, help="new isolated directory outside the package")
    args = parser.parse_args()
    work = args.work.resolve()
    if work.is_relative_to(args.package.resolve()):
        parser.error("work must be outside the package")
    work.mkdir(parents=True)
    pkg = work / "MA9-baseline"
    shutil.copytree(args.package, pkg)
    manifest = json.loads((pkg / "baseline_manifest.json").read_bytes())
    for key, digest in manifest["files"].items():
        if (work / "stop.request").exists():
            raise InterruptedError
        if hashlib.sha256((pkg / key).read_bytes()).hexdigest() != digest:
            raise ValueError(key)
    os.chdir(work)
    Tasker.set_log_dir(str(work / "host"))
    resource, ctrl, tasker = Resource(), Replay(), Tasker()
    if not (resource.post_bundle(pkg / "resource").wait().succeeded
            and ctrl.post_connection().wait().succeeded and tasker.bind(resource, ctrl)):
        raise RuntimeError("Maa initialization failed")
    client = AgentClient.create_tcp()
    exe = pkg / "agent/ma9-agent/ma9-agent.exe"
    env = os.environ.copy()
    env.pop("MA9_PROJECT_ROOT", None)
    with (work / "agent.log").open("xb") as log:
        process = subprocess.Popen([str(exe), client.identifier], cwd=pkg, env=env,
                                   stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            if not (client.bind(resource) and client.register_sink(resource, ctrl, tasker)
                    and client.connect()):
                raise RuntimeError("Agent connection failed")
            return exercise(work, pkg, tasker, ctrl)
        finally:
            if tasker.running:
                tasker.post_stop().wait()
            client.disconnect()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
