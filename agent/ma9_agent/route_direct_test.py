"""Replay one route inside a manually entered race. No event or menu workflow."""
from __future__ import annotations

import json
from pathlib import Path
from time import monotonic, sleep

from .engine import route_share as routes
from .engine.race_loading import _loading_observation, loading_text_roi
from .loot_replay import LootReplay, resolve_track, track_resources
from .mp_control import click, stopping
from .mp_interruptions import _blocked_control
from .popup_vision import is_in_race_pause_menu_visual
from .race_controller import ScreenState, StrategyV2Controller, TD_TOUCH_COORDS_720P
from .race_strategy_schema import RaceStrategyCatalog
from .screen_evidence import center, compact, confidence, merged, only
from .selection_runtime import frame_of, ocr_roi
from .td_hud_reader import TDHudReader, is_race_hud_alive, resolve_progress_template_path
from .td_race_adapter import HUD_AGE_LIMIT_MS, MaaTDTouchActuator, default_race_screen_classifier
from .track_recognizer import TrackRecognizer
from .viewport import action_layout, full_frame_roi


_PICK = "无法确定赛道，请在路线页点选目标地图的「原位直测」。"
_RESULTS = {ScreenState.RESULT, ScreenState.REWARD, ScreenState.HALL_REWARD,
            ScreenState.RANK_CHANGE, ScreenState.AD_OPPORTUNITY}


def _from_code(code, key=None, *, expected_sha=None):
    decoded = routes.decode_share_code(code)
    if expected_sha is not None and decoded.sha256 != expected_sha:
        raise ValueError("路线校验失败")
    if key is not None and routes.route_key(decoded.city, decoded.track) != key:
        raise ValueError("所选地图与路线码不一致")
    if decoded.kind == routes.KIND_DAILY_LOOT:
        spec = dict(decoded.payload["loot"], city=decoded.city, track=decoded.track)
        # Keep the recorded timing, but never dispatch arbitrary imported screen coordinates.
        for gesture in spec["actions"]:
            op = gesture["op"]
            if op.startswith("swipe"):
                gesture["xy"] = TD_TOUCH_COORDS_720P[op + "_from"]
                gesture["end"] = TD_TOUCH_COORDS_720P[op + "_to"]
                gesture["duration_ms"] = min(300, gesture["duration_ms"])
            else:
                gesture["xy"] = TD_TOUCH_COORDS_720P["nitro" if op == "nitro" else "brake_drift"]
                if op == "tap_cut":
                    gesture["duration_ms"] = min(160, gesture["duration_ms"])
        first = spec["actions"][0]
        first.setdefault("anchor_ms", first["ms"])
        return LootReplay(decoded.event_id, rules={"routes": {str(decoded.event_id): spec}})
    doc = dict(decoded.payload["strategy"], schema_version=2, city=decoded.city, track=decoded.track)
    if decoded.event_id is not None:
        doc["event_id"] = decoded.event_id
    return doc


def _saved(data, key=None, *, explicit=False):
    """The editor moves the last save to the end. Disabled rows need explicit selection."""
    root = Path(data).resolve()
    path = root / routes.ROUTE_SHARE_STATE_REL
    if not path.is_file():
        return None
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ValueError("路线索引路径异常")
    state = json.loads(path.read_bytes())
    active = routes.override_status(root, routes=True)
    version = active["pack_version"] if active["active"] and active["valid"] else "disabled"
    if state.get("schema_version") != 1 or state.get("pack_version") != version:
        raise ValueError("路线索引已变化")
    for row in reversed(state["routes"]):
        actual = routes.route_key(row["city"], row["track"])
        if key is not None and actual != key:
            continue
        if not explicit and (row.get("enabled", True) is not True or version == "disabled"):
            continue
        code = row.get("code") or routes.export_route_override(root, actual)
        return _from_code(code, actual, expected_sha=row["sha256"])
    return None


class _Target:
    def __init__(self, bundle, data, options):
        self.data = data
        self.plan = None
        self.pair = None
        self.confirmed = False
        key = options.get("track_key") or None
        if options.get("route_code"):
            self.plan = _from_code(options["route_code"], key)
        elif key:
            if not isinstance(key, str) or "/" not in key:
                raise ValueError(_PICK)
            self.plan = _saved(data, key, explicit=True) or resolve_track(bundle, data, *key.split("/", 1))
        else:
            _, doc, _ = track_resources(bundle, data)
            self.catalog = RaceStrategyCatalog.from_payload(doc)
            self.maps = TrackRecognizer(self.catalog)
            self.recent = _saved(data)

    def loading(self, context, frame):
        if self.plan is not None:
            return
        rows = ocr_roi(context, frame, loading_text_roi(frame))
        pair, conflict = _loading_observation(frame, rows, self.maps, None, None, minimum=.86)
        if conflict or pair and self.pair and pair != self.pair:
            raise ValueError(_PICK)
        if pair:
            self.confirmed = pair == self.pair
            self.pair = pair

    def bind(self):
        if self.plan is None:
            if self.confirmed:
                key = routes.route_key(*self.pair)
                self.plan = _saved(self.data, key) or self.catalog.get(
                    *self.pair, allowed_statuses=None, allow_leaf_fallback=False)
            elif self.pair is None:
                self.plan = self.recent
        if not self.plan or (isinstance(self.plan, dict) and not self.plan.get("actions")):
            raise ValueError(_PICK)
        return self.plan


def _resume_point(frame, rows):
    layout = action_layout(frame)
    if not layout or not is_in_race_pause_menu_visual(frame):
        return None
    text = merged(rows)
    if "退出比赛" not in text and "游戏暂停" not in text:
        return None
    word = only(w for w in rows if compact(w.get("text")) in {"继续游戏", "返回游戏"})
    if not word or confidence(word) < .90:
        return None
    point = center(word.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
    left, top, right, bottom = layout.bounds_ltrb_to_canvas((960, 175, 1220, 258), "right", v_anchor="center")
    if point and left <= point[0] <= right and top <= point[1] <= bottom:
        return tuple(map(round, point))
    return None


class _Drive:
    def __init__(self, context, bundle, target, log_dir):
        self.ctx = context
        self.stop_file = Path(log_dir) / "STOP"
        self.target = target
        self.reader = TDHudReader(resolve_progress_template_path(bundle), detect_icons=True, max_jump=100)
        self.act = MaaTDTouchActuator(context.tasker.controller, context=context)
        self.controller = self.replay = None
        self.progress = None
        self.resume = None
        self.resumed = False
        self.start = monotonic()
        self.last_live = self.start
        self.streak = 0

    def stopped(self):
        return stopping(self.ctx) or self.stop_file.exists()

    def finish(self, reason):
        self.act.release_all()
        if self.progress is None:
            return False, "未检测到局内进度，已停止直测。"
        count = self.replay.fired if self.replay else self.controller.summary_stats()["fired_actions"]
        return True, f"{self.key} 原位直测完成，{reason}，进度 {self.progress}%，触发 {count} 步。"

    def gap(self, frame):
        self.act.release_all()
        self.streak = 0
        if self.controller:
            self.controller.note_route_gap(monotonic() - self.start)
        screen = default_race_screen_classifier(self.ctx, frame)
        if screen in _RESULTS:
            return self.finish("已进入结算")
        if screen not in (ScreenState.UNKNOWN, ScreenState.RACE):
            return False, "检测到局外弹窗，已停止直测。"
        rows = ocr_roi(self.ctx, frame, full_frame_roi(frame))
        text = merged(rows)
        if any(label in text for label in ("比赛结果", "比赛奖励", "比赛结算", "赛事结果", "失去资格")):
            return self.finish("已进入结算")
        if _blocked_control(frame, rows) or any(label in text for label in (
                "开始比赛", "选择车辆", "购买", "门票", "补充燃油", "充值", "商城")):
            return False, "请手动进入比赛加载页或局内后再启动直测。"
        point = _resume_point(frame, rows)
        if point and not self.resumed:
            self.target.bind()
            if point == self.resume:
                if self.stopped() or not click(self.ctx, *point):
                    return False, "未能继续游戏，已停止直测。"
                self.resumed = True
            self.resume = point
        else:
            self.resume = None
            if self.progress is None and not self.resumed:
                self.target.loading(self.ctx, frame)

    def begin(self):
        plan = self.target.bind()
        if isinstance(plan, LootReplay):
            self.replay = plan
            plan = plan.plan
        else:
            self.controller = StrategyV2Controller(plan, max_progress_jump=100)
            if self.controller.needs_four_slots:
                self.reader.enable_route_icons(four_slots=True)
        self.key = routes.route_key(plan["city"], plan["track"])

    def drive(self, frame, reading, now):
        elapsed = now - self.start
        if self.replay:
            cmd = self.replay.step(round(elapsed * 1000), self.progress, True, self.act)
            if self.act.drift_held and cmd.drift_cmd == "none":
                self.act.release_all()
        else:
            cmd = self.controller.step(elapsed, self.progress, reading.hud_snapshot, progress_accepted_now=True)
        if cmd.route_cmd == "tap":
            # An imported target may only select a visible TD circle, never an arbitrary button.
            x, y = cmd.route_target
            hit = only(ic for ic in reading.icons if (ic.cx-x)**2 + (ic.cy-y)**2 <= ic.radius**2)
            if hit is None:
                cmd.route_cmd = "none"
            else:
                cmd.route_target = action_layout(frame).point_to_canvas((hit.cx, hit.cy), "center")
        self.act.sync_viewport(frame)
        if not self.stopped() and (monotonic()-now)*1000 <= HUD_AGE_LIMIT_MS:
            self.act.apply(cmd)
        else:
            self.act.release_all()

    def run(self):
        while not self.stopped():
            now = monotonic()
            if now - self.start > 300 or (self.progress is None and now - self.start > 100):
                return False, _PICK if self.target.plan is None else "等待局内进度超时，已停止直测。"
            if self.progress is not None and now - self.last_live > 10:
                return False, "局内进度中断，已停止直测。"
            frame = frame_of(self.ctx)
            if self.stopped() or action_layout(frame) is None:
                return False, "已停止或画面不可用。"
            hud = is_race_hud_alive(frame)
            cues = sum((hud.pause_hit, hud.pink_hits >= 3, hud.minimap_rim_hits >= 4))
            if cues < 2 or is_in_race_pause_menu_visual(frame):
                result = self.gap(frame)
                if result:
                    return result
                sleep(.12)
                continue
            reading = self.reader.read_frame(frame, now-self.start)
            self.resume = None
            self.streak += 1
            raw = reading.progress_result
            if raw.raw_progress is not None and raw.raw_progress >= 99 and raw.confidence >= .62:
                if self.progress is None:
                    self.begin()
                self.progress = raw.raw_progress
                return self.finish("已冲线")
            if not reading.progress_accepted_now or self.streak < 2 or (monotonic()-now)*1000 > HUD_AGE_LIMIT_MS:
                self.act.release_all()
            else:
                if self.progress is None:
                    self.begin()
                    # Allow joining mid-race, then restore the ordinary jump guard.
                    self.reader.progress_tracker.max_jump = 25
                self.progress = reading.accepted_progress
                self.last_live = now
                self.resumed = False
                self.drive(frame, reading, now)
            sleep(.035)
        return False, "原位直测已停止。"


def run_in_race_route_test(context, bundle_root, data_root, log_dir, options=None) -> tuple[bool, str]:
    """Wait for a live HUD and return to the host without touching settlement controls."""
    try:
        if isinstance(options, str):
            options = json.loads(options)
        if options is not None and not isinstance(options, dict):
            return False, _PICK
        target = _Target(bundle_root, data_root, options or {})
        drive = _Drive(context, bundle_root, target, log_dir)
        try:
            return drive.run()
        finally:
            drive.act.release_all()
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        return False, f"原位直测已停止，{exc}"
