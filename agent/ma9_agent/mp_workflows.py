"""Player-facing MP settings and safe transitions between long-running batches."""
from __future__ import annotations

from dataclasses import dataclass
import json

from .mp_control import stopping
from .mp_event_pool import Event
from .mp_event_screen import CLASSIC_LIMIT


BATCH_SIZE = 20
RUN_LENGTHS = {"preview": 1, "single": 1, "three": 3, "milestone": BATCH_SIZE, "continuous": BATCH_SIZE}


@dataclass(frozen=True)
class RunDisplay:
    """Describe the player's goal independently of the bounded journal size."""
    event: str
    target: int
    offset: int | None
    score_limit: int | None
    condition: str

    @classmethod
    def from_options(cls, series, target, offset, rule, milestone):
        if series:
            name, limit = series.event.value, series.limit
        else:
            name = "经典多人"
            limit = (CLASSIC_LIMIT if rule in ("series_full", "series_full_or_legend")
                     else milestone if rule == "target_milestone" else None)
        condition = f"系列赛 {limit} 分" if limit else ""
        if not series:
            if rule == "series_full_or_legend":
                condition += "或升入传奇"
            elif rule and rule != "none" and not condition:
                condition = "自定义目标"
        return cls(name, target, offset, limit, condition)

    @property
    def goal(self):
        if self.offset is None:
            return f"最多 {self.target} 局" + (f"，{self.condition}即停" if self.condition else "")
        return f"{self.condition}即停" if self.condition else "持续运行"

    def count(self, n):
        return f"{n}/{self.target}" if self.offset is None else str(self.offset+n)

    def snapshot(self, completed):
        return dict(event_name=self.event, run_goal=self.goal, series_limit=self.score_limit,
                    workflow_completed=(self.offset or 0)+completed)


@dataclass(frozen=True)
class SeriesSettings:
    event: Event
    mode: str
    allow_weak: bool

    @property
    def repeat(self):
        return self.mode in {"milestone", "continuous"}

    @property
    def live(self):
        return self.mode != "preview"

    @property
    def limit(self):
        return self.mode not in {"preview", "continuous"}


def resolve_series(context, argv):
    """Only the named task can opt into live play. Missing choices default to preview."""
    params = json.loads(argv.custom_action_param or "{}")
    if not isinstance(params, dict) or set(params) != {"event"}:
        raise ValueError("invalid event task")
    event = Event(params["event"])
    if argv.node_name != f"多人_{event.value}入口":
        raise ValueError("event entry mismatch")

    def option(suffix, key, default):
        node = context.get_node_data(f"{event.value}_配置_{suffix}")
        if not isinstance(node, dict):
            raise ValueError("missing event option node")
        data = node.get("attach", {})
        if not isinstance(data, dict) or set(data) - {key}:
            raise ValueError("invalid event option")
        return data.get(key, default)

    mode = option("运行", "mode", "preview")
    weak = option("选车", "allow_weak", False)
    if not isinstance(mode, str) or mode not in RUN_LENGTHS or type(weak) is not bool:
        raise ValueError("invalid event choices")
    return SeriesSettings(event, mode, weak)


def complete_batch(report, expected):
    """A successful status alone does not grant permission for more starts."""
    stats, rows = report.get("stats"), report.get("rounds")
    if (report.get("status") != "completed" or report.get("stop_reason") or report.get("diagnostics")
            or not isinstance(stats, dict) or not isinstance(rows, list) or len(rows) != expected):
        return False
    counts = (report.get("max_rounds"), report.get("completed_rounds"),
              stats.get("matches_completed"), stats.get("start_operations"))
    if any(type(n) is not int or n != expected for n in counts):
        return False
    for index, row in enumerate(rows, 1):
        if (not isinstance(row, dict) or row.get("round") != index
                or row.get("status") != "completed" or row.get("stop_reason")
                or not all(row.get(k) is True for k in (
                    "start_sent", "entered", "race_finished", "result_confirmed", "settled", "returned"))):
            return False
        evidence = row.get("result_evidence")
        if not isinstance(evidence, list) or not ("result_screen" in evidence or "settlement_ocr" in evidence):
            return False
    return True


def run_batches(context, root, catalog, *, repeat=False, **kwargs):
    """Keep only one bounded batch in memory. Each batch writes an independent journal."""
    from .mp_runtime import _emit_mp_gui_log, run_mp_repeatable_loop

    if repeat and (kwargs.get("allow_start_race") is not True or kwargs.get("continuation")
                   or kwargs.get("daily_binding") or kwargs.get("max_rounds") != BATCH_SIZE):
        raise ValueError("invalid continuous workflow")
    count = 0
    while not stopping(context):
        result = run_mp_repeatable_loop(context, root, catalog, workflow_offset=count if repeat else None, **kwargs)
        if not repeat:
            return result
        done = result.get("completed_rounds")
        if type(done) is int and 0 <= done <= BATCH_SIZE:
            count += done
        result["workflow_completed"] = count
        if stopping(context) or result.get("status") != "completed":
            return result
        if not complete_batch(result, BATCH_SIZE):
            result["status"] = "batch_unverified"
            _emit_mp_gui_log(context, "无法核对上一批的结算记录，已停止。请检查游戏状态")
            return result
        _emit_mp_gui_log(context, f"本次已完成 {count} 局，继续前将重新核对赛事和停止条件")
    return None


def run_series(context, root, settings):
    from .mp_event_runtime import EventSession
    from .mp_runtime import load_mp_car_selection_strategy
    from .runtime_config import RuntimeConfig

    if stopping(context):
        return None
    series = EventSession(settings.event, root, stop_at_limit=settings.limit, allow_weak=settings.allow_weak)
    catalog = RuntimeConfig.load(root).load_race_strategies("all_261")
    return run_batches(context, root, catalog, series=series, repeat=settings.repeat,
                       allow_start_race=settings.live, max_rounds=RUN_LENGTHS[settings.mode],
                       selection_strategy=load_mp_car_selection_strategy(), upload_race_tape_enabled=False)
