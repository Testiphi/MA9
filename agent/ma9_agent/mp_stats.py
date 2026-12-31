"""Multiplayer session statistics tracker & opt-in anonymized race-tape telemetry hook.

Tracks session health, currency changes, ratings and optional privacy-safe route telemetry.
"""

from __future__ import annotations

from .ma9_log import log as event_log

from dataclasses import dataclass, field
import gzip
import hashlib
import json
from pathlib import Path
import re
import time
import unicodedata
from typing import Any, Iterable, Mapping
import os
import queue
import threading
import uuid
import urllib.request
from urllib.parse import urlsplit

from .currency_guard import has_blue_token_pixels, top_bar_anchors, top_bar_currency_rois
from .viewport import layout_of_frame


def save_guard_frame(session: Path, attempt: int, reason: str, frame) -> str:
    """Persist the decision image locally. Only its relative path goes in the round log."""
    import cv2
    ok, png = cv2.imencode(".png", frame)
    if not ok:
        raise ValueError("PNG encoding failed")
    # A colon in a nested guard's reason would create an NTFS alternate stream.
    label = re.sub(r"[^\w.-]", "_", reason)[:80] or "guard"
    path = session / "guards" / f"{attempt:03d}-{label}-{uuid.uuid4().hex}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(png.tobytes())
    return path.relative_to(session).as_posix()


def atomic_json(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with temp.open("w", encoding="utf8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    temp.replace(path)
    return path


def append_event(path: Path, event: dict, limit: int = 16 * 1024 * 1024) -> Path:
    """Keep a torn final line intact in its own segment. Never overwrite evidence."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    if path.exists() and path.stat().st_size:
        with path.open("rb") as stream:
            stream.seek(-1, 2)
            rotate = stream.read(1) != b"\n" or stream.tell() + len(data) > limit
        if rotate:
            for idx in range(1, 5):
                archive = path.with_suffix(f".{idx}.jsonl")
                if not archive.exists():
                    path.rename(archive)
                    break
            else:
                raise OSError("archive capacity reached")
    with path.open("ab") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return path



def _parse_int_token(text: str, *, lo: int, hi: int) -> int | None:
    cleaned = unicodedata.normalize("NFKC", str(text or "")).strip()
    m = re.search(r"(\d{1,3}(?:[,，.\s]\d{3})+|\d{2,9})", cleaned)
    if not m:
        return None
    digits = re.sub(r"[^\d]", "", m.group(1))
    if not digits:
        return None
    val = int(digits)
    return val if lo <= val <= hi else None


def _scan_top_bar_for_anchor(rows: list[Mapping[str, Any]], frame: Any, anchor: str, *,
                             layout: Any = None) -> dict[str, int | None]:
    rois = top_bar_currency_rois(frame, anchor=anchor, layout=layout)  # type: ignore[arg-type]
    blue_icon_roi = rois["blue_token_icon"]
    bx0, by0, bw, bh = rois["blue_token_text"]
    cx0, _cy0, cw, _ch = rois["coin_text"]
    blue_tokens = coins = None
    for row in rows:
        box = row.get("box")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        cx = float(box[0]) + float(box[2]) / 2.0
        cy = float(box[1]) + float(box[3]) / 2.0
        if not by0 <= cy <= (by0 + bh) or float(row.get("confidence", 1.0)) < 0.80:
            continue
        txt = unicodedata.normalize("NFKC", str(row.get("text", ""))).replace(" ", "")
        if not (bx0 <= cx <= bx0 + bw or cx0 <= cx <= cx0 + cw):
            continue
        # A cropped top-up sign can read as a dash. Require the intact cross on the original frame.
        if txt.endswith("-") and getattr(frame, "ndim", 0) == 3 and frame.shape[2] >= 3:
            import cv2
            from .daily_event_screen import _green_cross
            end, top, h = int(float(box[0]) + float(box[2])), int(box[1]), int(box[3])
            patch = frame[max(0, top):top+h, max(0, end-h):end+h, :3]
            if patch.size:
                glyphs = cv2.connectedComponentsWithStats(cv2.inRange(patch, (0, 176, 126), (99, 255, 255)))[2][1:]
                if sum(_green_cross(patch, g[:4]) for g in glyphs) == 1:
                    txt = txt[:-1] + "+"
        if not re.fullmatch(r"(?:\d{1,3}(?:[,.]\d{3})+|\d{1,9})[+十]?", txt):
            continue
        if not (txt.endswith(("+", "十")) or "," in txt or "." in txt):
            continue
        value = int(txt.rstrip("+十").replace(",", "").replace(".", ""))
        if bx0 <= cx <= (bx0 + bw) and value <= 50_000_000:
            if frame is not None and not has_blue_token_pixels(frame, blue_icon_roi, min_hits=5)[0]:
                continue
            if blue_tokens is not None and value != blue_tokens:
                return {"blue_tokens": None, "coins": None}
            blue_tokens = value
        elif cx0 <= cx <= (cx0 + cw):
            if coins is not None and value != coins:
                return {"blue_tokens": None, "coins": None}
            coins = value
    return {"blue_tokens": blue_tokens, "coins": coins}


def top_bar_read(rows, frame, layout, required=None):
    """Keep the projection with its amounts for subsequent digit and overlay checks."""
    reads = [(a, _scan_top_bar_for_anchor(rows, frame, a, layout=layout)) for a in top_bar_anchors(layout)]
    full = [pair for pair in reads if None not in pair[1].values()]
    if len(full) == 2 and full[0][1] != full[1][1]:
        return None, dict(blue_tokens=None, coins=None)
    if full:
        return full[-1]
    return next((pair for pair in reads if any(v is not None for k, v in pair[1].items()
                 if required is None or required == k)), reads[0])


def parse_top_bar_currencies(ocr_words: Iterable[Mapping[str, Any]], *, frame=None, layout=None, required=None):
    rows = [row for row in (ocr_words or ()) if isinstance(row, Mapping)]
    return top_bar_read(rows, frame, layout or layout_of_frame(frame), required)[1]


def parse_settlement_rewards(
    ocr_words: Iterable[Mapping[str, Any]],
    *, frame=None,
) -> dict[str, Any]:
    """Extract earned coins, finish rank, and finish time from post-race settlement OCR."""
    rows = [
        r for r in (ocr_words or ())
        if isinstance(r, Mapping) and str(r.get("text", "")).strip()
    ]
    merged = " ".join(str(r["text"]).strip() for r in rows)
    coins: int | None = None
    finish_rank: int | None = None
    race_time: str | None = None

    layout = layout_of_frame(frame)
    # The winner's upper banner can precede the local player's bottom row.
    own = []
    for r in rows:
        box = r.get("box")
        if isinstance(box, (list, tuple)) and len(box) == 4:
            x, y, w, h = map(float, box)
            if 0 <= layout.x_from_canvas(x + w / 2, "left") < (640 if layout.is_ultrawide else 510) and (
                    layout.y_from_canvas(y + h / 2, "bottom") > 590 or
                    (y + h / 2 < 170 and ("比赛奖励" in merged or "总金币" in merged))):
                own.append(str(r["text"]))
    local = " ".join(own) if own else ("" if "获胜者" in merged else merged)
    m_rank = re.search(r"第\s*([1-8])\b", local)
    if m_rank:
        finish_rank = int(m_rank.group(1))
    m_time = re.search(r"(\d{2}:\d{2}[:.]\d{3})", local)
    if m_time:
        race_time = m_time.group(1)

    # Only parse earned coins on the actual "比赛奖励 / 总金币" screen (never rating numbers)
    if "总金币" in merged or "比赛奖励" in merged:
        for r in rows:
            box = r.get("box")
            if isinstance(box, (list, tuple)) and len(box) == 4:
                cx = float(box[0]) + float(box[2]) / 2.0
                cy = float(box[1]) + float(box[3]) / 2.0
                if (0 <= layout.x_from_canvas(cx, "left") <= 320
                        and 490 <= layout.y_from_canvas(cy, "bottom") <= 625):
                    val = _parse_int_token(str(r["text"]), lo=100, hi=250_000)
                    if val is not None:
                        coins = val
                        break
        if coins is None:
            m_c = re.search(r"总金币[^\d]{0,10}(\d{1,3}(?:[,，]\d{3})+|\d{3,6})", merged)
            if m_c:
                coins = _parse_int_token(m_c.group(1), lo=100, hi=250_000)

    return {
        "coins_earned": coins,
        "finish_rank": finish_rank,
        "race_time": race_time,
    }


def format_duration_hms(seconds: float) -> str:
    """Format elapsed seconds as ``HH:MM:SS``."""
    total = max(0, int(round(float(seconds))))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


@dataclass
class CoinRun:
    """One user-started task, including navigation, retries and waits between batches."""
    started: float = field(default_factory=time.monotonic)
    earned: int = 0

    def snapshot(self, batch_coins=0):
        seconds = max(0., time.monotonic() - self.started)
        coins = self.earned + batch_coins
        return dict(workflow_elapsed_s=round(seconds, 1), workflow_coins_earned=coins,
                    coins_per_hour=_coin_rate(coins, seconds))


def _coin_rate(coins, seconds):
    return round(coins * 3600 / seconds) if seconds >= 10 and coins > 0 else None


@dataclass
class MPSessionStats:
    """Live & persistent statistics for an autonomous Multiplayer run."""

    session_id: str = field(default_factory=lambda: time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8])
    started_at: float = field(default_factory=time.time)
    started_at_iso: str = field(default_factory=lambda: time.strftime("%Y-%m-%dT%H:%M:%S"))
    last_restart_at: float | None = None
    last_restart_at_iso: str | None = None
    start_operations: int = 0
    matches_finished: int = 0
    results_confirmed: int = 0
    results_unknown: int = 0
    selection_failures: int = 0
    banners_recognized: int = 0
    strategies_executed: int = 0
    strategy_takeovers: int = 0
    visual_fallbacks: int = 0
    matches_started: int = 0
    matches_completed: int = 0
    matches_failed: int = 0
    restarts: int = 0
    popups_dismissed: int = 0
    strategies_matched: int = 0
    unmatched_tracks: int = 0
    total_strategy_actions_fired: int = 0
    priority_car_hits: int = 0
    fallback_car_hits: int = 0
    current_clean_streak: int = 0
    max_consecutive_clean_matches: int = 0
    coins_start: int | None = None
    coins_latest: int | None = None
    coins_earned_settlement: int = 0
    coin_run: CoinRun | None = None
    blue_tokens_start: int | None = None
    blue_tokens_latest: int | None = None
    league_start: str | None = None
    league_latest: str | None = None
    league_history: list[dict[str, Any]] = field(default_factory=list)
    rating_start: int | None = None
    rating_latest: int | None = None
    rating_min: int | None = None
    rating_max: int | None = None
    milestone_score_start: int | None = None
    milestone_score_latest: int | None = None
    rank_position_start: int | None = None
    rank_position_latest: int | None = None
    selection_durations_s: list[float] = field(default_factory=list)
    race_durations_s: list[float] = field(default_factory=list)
    match_cycle_durations_s: list[float] = field(default_factory=list)
    completed_phases: list[dict[str, float]] = field(default_factory=list)
    cars_used: dict[str, int] = field(default_factory=dict)
    tracks_seen: dict[str, int] = field(default_factory=dict)
    finish_ranks: list[int] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)

    balance_snapshots: list[dict[str, Any]] = field(default_factory=list)

    def observe_currencies(self, *, coins: int | None = None, blue_tokens: int | None = None,
                           stage: str = "confirmed", readings: list[int | None] | None = None) -> None:
        """Commit one checkpoint. Runtime callers pass consecutive independent OCR samples."""
        if readings is not None:
            blue_tokens = None
            if len(readings) >= 2 and readings[-1] is not None:
                value = readings[-1]
                jump = self.blue_tokens_latest is not None and abs(value - self.blue_tokens_latest) >= 1000
                needed = 3 if jump or value < 1000 else 2
                if readings[-needed:] == [value] * needed:
                    blue_tokens = value
        self.balance_snapshots.append(dict(ts=time.strftime("%H:%M:%S"), stage=stage,
                                           blue_tokens=blue_tokens, coins=coins, readings=readings))
        if coins is not None:
            if self.coins_start is None:
                self.coins_start = coins
            self.coins_latest = coins
        if blue_tokens is not None:
            if self.blue_tokens_start is None:
                self.blue_tokens_start = blue_tokens
            self.blue_tokens_latest = blue_tokens

    @property
    def balance_changes(self) -> list[int]:
        values = [x["blue_tokens"] for x in self.balance_snapshots if x["blue_tokens"] is not None]
        return [b - a for a, b in zip(values, values[1:])]

    @property
    def balance_complete(self) -> bool:
        return len(self.balance_snapshots) >= 2 and all(
            x["blue_tokens"] is not None for x in self.balance_snapshots
        )

    def observe_league(self, league_label: str | None) -> None:
        if not league_label:
            return
        lbl = str(league_label).strip()
        if not lbl:
            return
        if self.league_start is None:
            self.league_start = lbl
        if self.league_latest != lbl:
            self.league_history.append({"ts": time.strftime("%H:%M:%S"), "league": lbl})
            self.league_latest = lbl

    def observe_rating(self, rating: int | None) -> None:
        if rating is not None:
            val = int(rating)
            # A first placement has no pre-race rating. Never report a fictitious zero delta.
            if self.rating_start is None and self.league_start != "未排名":
                self.rating_start = val
            self.rating_latest = val
            self.rating_min = val if self.rating_min is None else min(self.rating_min, val)
            self.rating_max = val if self.rating_max is None else max(self.rating_max, val)

    def observe_lobby(
        self,
        *,
        league: str | None = None,
        rating: int | None = None,
        milestone_score: int | None = None,
        rank_position: int | None = None,
    ) -> None:
        """Record Classic Series Intro status (league, rating, series milestone score, leaderboard rank)."""
        self.observe_league(league)
        self.observe_rating(rating)
        if milestone_score is not None:
            val = int(milestone_score)
            if self.milestone_score_start is None:
                self.milestone_score_start = val
            self.milestone_score_latest = val
        if rank_position is not None:
            val = int(rank_position)
            if self.rank_position_start is None:
                self.rank_position_start = val
            self.rank_position_latest = val

    def record_restart(self, reason: str | None = None) -> None:
        self.restarts += 1
        event_log("MPR", 2, "recovery", count=self.restarts)
        self.last_restart_at = time.time()
        self.last_restart_at_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.current_clean_streak = 0
        if reason:
            self.errors.append({"ts": time.strftime("%H:%M:%S"), "reason": str(reason)})

    def record_popups_dismissed(self, count: int = 1) -> None:
        if count > 0:
            self.popups_dismissed += int(count)

    def record_match_result(
        self,
        *,
        completed: bool,
        car_label: str | None = None,
        used_priority_car: bool | None = None,
        track_key: str | None = None,
        strategy_matched: bool = False,
        fired_actions: int = 0,
        settlement_coins: int | None = None,
        finish_rank: int | None = None,
        selection_elapsed_s: float | None = None,
        race_elapsed_s: float | None = None,
        cycle_elapsed_s: float | None = None,
        error_reason: str | None = None,
    ) -> None:
        if completed:
            self.matches_completed += 1
            self.current_clean_streak += 1
            if self.current_clean_streak > self.max_consecutive_clean_matches:
                self.max_consecutive_clean_matches = self.current_clean_streak
        else:
            self.matches_failed += 1
            self.current_clean_streak = 0
            if error_reason:
                self.errors.append(
                    {"ts": time.strftime("%H:%M:%S"), "reason": str(error_reason)}
                )
        if strategy_matched:
            self.strategies_matched += 1
        else:
            self.unmatched_tracks += 1
        if fired_actions > 0:
            self.total_strategy_actions_fired += int(fired_actions)
        if used_priority_car is True:
            self.priority_car_hits += 1
        elif used_priority_car is False:
            self.fallback_car_hits += 1
        if car_label:
            self.cars_used[car_label] = self.cars_used.get(car_label, 0) + 1
        if track_key:
            self.tracks_seen[track_key] = self.tracks_seen.get(track_key, 0) + 1
        if settlement_coins is not None and settlement_coins > 0:
            self.coins_earned_settlement += int(settlement_coins)
        if finish_rank is not None:
            self.finish_ranks.append(int(finish_rank))
        if selection_elapsed_s is not None and selection_elapsed_s >= 0:
            self.selection_durations_s.append(round(float(selection_elapsed_s), 2))
        if race_elapsed_s is not None and race_elapsed_s >= 0:
            self.race_durations_s.append(round(float(race_elapsed_s), 2))
        if cycle_elapsed_s is not None and cycle_elapsed_s >= 0:
            self.match_cycle_durations_s.append(round(float(cycle_elapsed_s), 2))

    @property
    def elapsed_s(self) -> float:
        return max(0.0, time.time() - self.started_at)

    @property
    def healthy_uptime_s(self) -> float:
        """Continuous uptime since the most recent restart (or session start if 0 restarts)."""
        anchor = self.last_restart_at if self.last_restart_at is not None else self.started_at
        return max(0.0, time.time() - anchor)

    @property
    def coins_earned_top_bar(self) -> int | None:
        if self.coins_start is None or self.coins_latest is None:
            return None
        return max(0, self.coins_latest - self.coins_start)

    @property
    def coins_earned_best(self) -> int:
        delta = self.coins_earned_top_bar or 0
        return max(delta, self.coins_earned_settlement)

    @property
    def blue_tokens_spent(self) -> int | None:
        return sum(-d for d in self.balance_changes if d < 0) if self.balance_complete else None

    @property
    def blue_tokens_gained(self) -> int | None:
        return sum(d for d in self.balance_changes if d > 0) if self.balance_complete else None

    @property
    def rating_delta(self) -> int | None:
        if self.rating_start is None or self.rating_latest is None:
            return None
        return self.rating_latest - self.rating_start

    @property
    def milestone_score_earned(self) -> int | None:
        if self.milestone_score_start is None or self.milestone_score_latest is None:
            return None
        return max(0, self.milestone_score_latest - self.milestone_score_start)

    @property
    def rank_position_delta(self) -> int | None:
        if self.rank_position_start is None or self.rank_position_latest is None:
            return None
        # Positive means improved rank (moved from e.g. 14,400 to 14,000)
        return self.rank_position_start - self.rank_position_latest

    @property
    def win_count(self) -> int:
        return sum(1 for r in self.finish_ranks if r == 1)

    @property
    def podium_count(self) -> int:
        return sum(1 for r in self.finish_ranks if 1 <= r <= 3)

    @property
    def win_rate(self) -> float | None:
        return round(self.win_count / len(self.finish_ranks), 3) if self.finish_ranks else None

    @property
    def podium_rate(self) -> float | None:
        return round(self.podium_count / len(self.finish_ranks), 3) if self.finish_ranks else None

    @property
    def avg_finish_rank(self) -> float | None:
        return round(sum(self.finish_ranks) / len(self.finish_ranks), 2) if self.finish_ranks else None

    @property
    def rank_histogram(self) -> dict[str, int]:
        hist: dict[str, int] = {}
        for r in self.finish_ranks:
            k = str(r)
            hist[k] = hist.get(k, 0) + 1
        return dict(sorted(hist.items(), key=lambda kv: int(kv[0])))

    @property
    def strategy_match_rate(self) -> float | None:
        total = self.strategies_matched + self.unmatched_tracks
        return round(self.strategies_matched / total, 3) if total > 0 else None

    @property
    def matches_per_hour(self) -> float | None:
        sec = self.elapsed_s
        if sec < 10.0 or self.matches_completed == 0:
            return None
        return round(self.matches_completed * 3600.0 / sec, 2)

    def coin_summary(self):
        if self.coin_run is not None:
            return self.coin_run.snapshot(self.coins_earned_best)
        seconds = self.elapsed_s
        return dict(workflow_elapsed_s=round(seconds, 1), workflow_coins_earned=self.coins_earned_best,
                    coins_per_hour=_coin_rate(self.coins_earned_best, seconds))

    @property
    def coins_per_hour(self) -> int | None:
        return self.coin_summary()["coins_per_hour"]

    @staticmethod
    def _avg(values: list[float]) -> float | None:
        return round(sum(values) / len(values), 2) if values else None

    def record_completed_phases(self, marks: dict[str, float]) -> dict[str, float] | None:
        """Only aggregate complete monotonic traces. Missing HUD evidence is unknown."""
        keys = ("begin", "select", "selected", "sent", "entered", "exit", "returned")
        if not all(key in marks for key in keys):
            return None
        times = [marks[key] for key in keys]
        if any(a > b for a, b in zip(times, times[1:])):
            return None
        phases = ("prepare", "selection", "start_checks", "matching_loading", "in_race", "settlement")
        result = {name: round(b - a, 3) for name, a, b in zip(phases, times, times[1:])}
        self.completed_phases.append(result)
        return result

    def format_summary_line(self, *, totals=None) -> str:
        """One-line human-readable status summary for CLI/UI status bars."""
        lg = self.league_latest or "未知段位"
        rt = f"{self.rating_latest:,}" if self.rating_latest is not None else "-"
        rt_d = f" ({self.rating_delta:+d})" if self.rating_delta is not None else ""
        ms = f"{self.milestone_score_latest:,}" if self.milestone_score_latest is not None else "-"
        ms_d = f" (+{self.milestone_score_earned:,})" if self.milestone_score_earned else ""
        wr = f"{self.win_rate * 100:.0f}%" if self.win_rate is not None else "-"
        pr = f"{self.podium_rate * 100:.0f}%" if self.podium_rate is not None else "-"
        totals = totals or self.coin_summary()
        rate = totals["coins_per_hour"]
        cph = f" ({rate:,}/h)" if rate is not None else ""
        decrease = sum(-d for d in self.balance_changes if d < 0)
        blue = "蓝币余额采样不全"
        if decrease:
            blue = f"蓝币读数累计减少 {decrease:,}" + ("" if self.balance_complete else "（采样不全）")
        elif (not self.start_operations and not self.matches_started and self.balance_snapshots
              and self.balance_snapshots[-1].get("stage") == "intro"
              and self.balance_snapshots[-1].get("blue_tokens") is not None):
            blue = f"未发车，蓝币余额 {self.blue_tokens_latest:,}"
        elif self.balance_complete:
            blue = "蓝币未观测到减少"
        return (
            f"[运行 {format_duration_hms(totals['workflow_elapsed_s'])} | "
            f"{lg} {rt}{rt_d} | 系列赛分 {ms}{ms_d} | "
            f"闭环 {self.matches_completed}/{self.matches_started}(连稳{self.current_clean_streak}) "
            f"胜率{wr} 前三{pr} | "
            f"任务累计金币 +{totals['workflow_coins_earned']:,}{cph} | {blue} | 重启 {self.restarts}]"
        )

    def to_dict(self) -> dict[str, Any]:
        sec = self.elapsed_s
        h_sec = self.healthy_uptime_s
        totals = self.coin_summary()
        return {
            "session_id": self.session_id,
            "started_at_iso": self.started_at_iso,
            "updated_at_iso": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "elapsed_s": round(sec, 1),
            "uptime_s": round(sec, 1),
            "uptime_hms": format_duration_hms(sec),
            "healthy_uptime_s": round(h_sec, 1),
            "healthy_uptime_hms": format_duration_hms(h_sec),
            "last_restart_at_iso": self.last_restart_at_iso,
            "league_start": self.league_start,
            "league_latest": self.league_latest,
            "league_history": list(self.league_history[-20:]),
            "rating_start": self.rating_start,
            "rating_latest": self.rating_latest,
            "rating_delta": self.rating_delta,
            "rating_min": self.rating_min,
            "rating_max": self.rating_max,
            "milestone_score_start": self.milestone_score_start,
            "milestone_score_latest": self.milestone_score_latest,
            "milestone_score_earned": self.milestone_score_earned,
            "rank_position_start": self.rank_position_start,
            "rank_position_latest": self.rank_position_latest,
            "rank_position_delta": self.rank_position_delta,
            "start_operations": self.start_operations,
            "matches_started": self.matches_started,
            "matches_finished": self.matches_finished,
            "results_confirmed": self.results_confirmed,
            "results_unknown": self.results_unknown,
            "selection_failures": self.selection_failures,
            "banners_recognized": self.banners_recognized,
            "banner_recognition_rate": self.banners_recognized / self.matches_started if self.matches_started else None,
            "strategies_executed": self.strategies_executed,
            "strategy_execution_rate": self.strategies_executed / self.strategies_matched if self.strategies_matched else None,
            "strategy_takeovers": self.strategy_takeovers,
            "takeover_rate": self.strategy_takeovers / self.strategies_matched if self.strategies_matched else None,
            "visual_fallbacks": self.visual_fallbacks,
            "matches_completed": self.matches_completed,
            "matches_failed": self.matches_failed,
            "restarts": self.restarts,
            "popups_dismissed": self.popups_dismissed,
            "current_clean_streak": self.current_clean_streak,
            "max_consecutive_clean_matches": self.max_consecutive_clean_matches,
            "matches_per_hour": self.matches_per_hour,
            "avg_selection_s": self._avg(self.selection_durations_s),
            "avg_race_duration_s": self._avg(self.race_durations_s),
            "avg_match_cycle_s": self._avg(self.match_cycle_durations_s),
            "phase_sample_count": len(self.completed_phases),
            "avg_phases_s": {name: self._avg([sample[name] for sample in self.completed_phases])
                             for name in (self.completed_phases[0] if self.completed_phases else {})},
            "strategies_matched": self.strategies_matched,
            "unmatched_tracks": self.unmatched_tracks,
            "strategy_match_rate": self.strategy_match_rate,
            "total_strategy_actions_fired": self.total_strategy_actions_fired,
            "priority_car_hits": self.priority_car_hits,
            "fallback_car_hits": self.fallback_car_hits,
            "coins_start": self.coins_start,
            "coins_latest": self.coins_latest,
            "coins_earned_top_bar": self.coins_earned_top_bar,
            "coins_earned_settlement": self.coins_earned_settlement,
            "coins_earned": self.coins_earned_best,
            "batch_coins_per_hour": _coin_rate(self.coins_earned_best, sec),
            **totals,
            "blue_tokens_start": self.blue_tokens_start,
            "balance_snapshots": self.balance_snapshots,
            "balance_confidence": "sampled" if self.balance_complete else "unknown",
            "observed_decreases": sum(-v for v in self.balance_changes if v < 0) if self.balance_changes else None,
            "observed_increases": sum(v for v in self.balance_changes if v > 0) if self.balance_changes else None,
            "blue_tokens_net": sum(self.balance_changes) if self.balance_complete else None,
            "blue_tokens_latest": self.blue_tokens_latest,
            "blue_tokens_gained": self.blue_tokens_gained,
            "blue_tokens_spent": self.blue_tokens_spent,
            "win_count": self.win_count,
            "podium_count": self.podium_count,
            "win_rate": self.win_rate,
            "podium_rate": self.podium_rate,
            "avg_finish_rank": self.avg_finish_rank,
            "rank_histogram": self.rank_histogram,
            "finish_ranks": list(self.finish_ranks),
            "cars_used": dict(self.cars_used),
            "tracks_seen": dict(self.tracks_seen),
            "last_error": self.errors[-1] if self.errors else None,
            "errors": list(self.errors[-20:]),
            "summary_line": self.format_summary_line(totals=totals),
        }

    def save(self, path: str | Path) -> Path:
        return atomic_json(Path(path), self.to_dict())


# ---------------------------------------------------------------------------
# Opt-in anonymized race-tape recorder & pluggable upload interface
# ---------------------------------------------------------------------------

def parse_race_time_ms(race_time: str | None) -> int | None:
    """Parse game finish timer ``MM:SS:mmm`` or ``MM:SS.mmm`` into integer milliseconds."""
    if not race_time:
        return None
    m = re.search(r"(\d{1,2}):(\d{2})[:.](\d{3})", str(race_time).strip())
    if not m:
        return None
    mins, secs, ms = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if secs >= 60:
        return None
    return (mins * 60 + secs) * 1000 + ms


@dataclass(frozen=True, slots=True)
class RaceTapeRecord:
    """Privacy-safe anonymized Race Tape v2 packet (zero UID/account/IP info).

    Balances maximum training/optimization signal (track, car + rank/stars, exact
    strategy fingerprint, official race time/rank, 2% progress-split nitro curves,
    and sparse action transition events) with ultra-compact wire size (~0.5-1.0 KB
    gzipped per race).
    """

    schema_version: int
    timestamp: str
    mode: str
    league: str | None
    car_rating: int | None
    car_stars: int | None
    car_gold_max: bool | None
    city: str | None
    track: str | None
    strategy_matched: bool
    strategy_status: str | None
    accepted_progress: int
    fired_actions: int
    missed_actions: int
    race_elapsed_s: float
    finish_rank: int | None
    race_time: str | None
    touch_counts: dict[str, int]
    status: str
    # --- Race Tape v2 rich training/optimization fields (all optional for compat) ---
    car_name: str | None = None
    car_stars_total: int | None = None
    car_priority_index: int | None = None
    lobby_rating: int | None = None
    track_raw_ocr: str | None = None
    track_match_method: str | None = None
    strategy_sha256_12: str | None = None
    planned_actions: int = 0
    fallback_takeover: bool = False
    use_track_strategy: bool = True
    race_time_ms: int | None = None
    ticks: int = 0
    hud_liveness_hits: int = 0
    stop_reason: str | None = None
    progress_splits: list[list[Any]] = field(default_factory=list)
    control_events: list[list[Any]] = field(default_factory=list)
    client_version: str = "v0.1.0-baseline"
    tape_id: str | None = None
    cycle_status: str | None = None

    def resolved_race_time_ms(self) -> int | None:
        return self.race_time_ms if self.race_time_ms is not None else parse_race_time_ms(self.race_time)

    def resolved_tape_id(self) -> str:
        if self.tape_id:
            return self.tape_id
        seed = (
            f"{self.timestamp}|{self.mode}|{self.city}|{self.track}|"
            f"{self.car_name}|{self.car_rating}|{self.race_time}|{self.race_elapsed_s:.2f}"
        ).encode("utf-8")
        ts_slug = re.sub(r"[^0-9]", "", self.timestamp)[:14] or "00000000000000"
        return f"{ts_slug}-{hashlib.sha256(seed).hexdigest()[:8]}"

    def to_compact_packet(self) -> dict[str, Any]:
        """Serialize into the lightweight, gzip-optimized ``ma9-race-tape-v2`` wire packet."""
        nz_touches = {k: int(v) for k, v in (self.touch_counts or {}).items() if int(v) > 0}
        track_obj: dict[str, Any] = {
            "city": self.city,
            "name": self.track,
            "method": self.track_match_method,
        }
        car_obj = {
            k: v
            for k, v in {
                "name": self.car_name,
                "rank": self.car_rating,
                "stars": self.car_stars,
                "stars_max": self.car_stars_total,
                "gold": self.car_gold_max,
                "prio_idx": self.car_priority_index,
            }.items()
            if v is not None
        }
        lobby_obj = {
            k: v
            for k, v in {
                "league": self.league,
                "rating": self.lobby_rating,
            }.items()
            if v is not None
        }
        strat_obj: dict[str, Any] = {
            "enabled": bool(self.use_track_strategy),
            "matched": bool(self.strategy_matched),
            "status": self.strategy_status,
            "sha12": self.strategy_sha256_12,
            "planned": int(self.planned_actions),
            "fired": int(self.fired_actions),
            "missed": int(self.missed_actions),
            "takeover": bool(self.fallback_takeover),
        }
        result_obj: dict[str, Any] = {
            "status": self.status,
            "cycle": self.cycle_status,
            "stop": self.stop_reason,
            "rank": self.finish_rank,
            "time": self.race_time,
            "time_ms": self.resolved_race_time_ms(),
            "elapsed_s": round(float(self.race_elapsed_s), 2),
            "progress": int(self.accepted_progress),
            "ticks": int(self.ticks),
            "hud_hits": int(self.hud_liveness_hits),
            "touches": nz_touches,
        }
        return {
            "schema": "ma9-race-tape-v2",
            "v": 2,
            "id": self.resolved_tape_id(),
            "ts": self.timestamp,
            "ver": self.client_version,
            "mode": self.mode,
            "lobby": lobby_obj,
            "track": {k: v for k, v in track_obj.items() if v is not None},
            "car": car_obj,
            "strategy": {k: v for k, v in strat_obj.items() if v is not None},
            "result": {k: v for k, v in result_obj.items() if v is not None},
            # Sparse columnar arrays:
            #   splits: [[t_ms, p, nitro_pct, stage_code], ...] (>=2% progress checkpoints)
            #   events: [[t_ms, p, op, nitro_pct, src, tag], ...] (control transitions only)
            "splits": list(self.progress_splits[:60]),
            "events": list(self.control_events[:160]),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "ma9-race-tape-v2",
            "schema_version": 2,
            "tape_id": self.resolved_tape_id(),
            "timestamp": self.timestamp,
            "client_version": self.client_version,
            "mode": self.mode,
            "league": self.league,
            "lobby_rating": self.lobby_rating,
            "car_name": self.car_name,
            "car_rating": self.car_rating,
            "car_stars": self.car_stars,
            "car_stars_total": self.car_stars_total,
            "car_gold_max": self.car_gold_max,
            "car_priority_index": self.car_priority_index,
            "city": self.city,
            "track": self.track,
            "track_raw_ocr": self.track_raw_ocr,
            "track_match_method": self.track_match_method,
            "use_track_strategy": self.use_track_strategy,
            "strategy_matched": self.strategy_matched,
            "strategy_status": self.strategy_status,
            "strategy_sha256_12": self.strategy_sha256_12,
            "planned_actions": self.planned_actions,
            "accepted_progress": self.accepted_progress,
            "fired_actions": self.fired_actions,
            "missed_actions": self.missed_actions,
            "fallback_takeover": self.fallback_takeover,
            "race_elapsed_s": round(float(self.race_elapsed_s), 3),
            "finish_rank": self.finish_rank,
            "race_time": self.race_time,
            "race_time_ms": self.resolved_race_time_ms(),
            "ticks": self.ticks,
            "hud_liveness_hits": self.hud_liveness_hits,
            "stop_reason": self.stop_reason,
            "touch_counts": dict(self.touch_counts),
            "status": self.status,
            "splits": list(self.progress_splits[:60]),
            "events": list(self.control_events[:160]),
        }


def append_race_tape(path: str | Path, record: RaceTapeRecord) -> Path:
    """Append one compact anonymized Race Tape v2 packet to a local JSONL file."""
    return append_event(Path(path), record.to_compact_packet())


def build_race_tape_upload_payload(
    records: RaceTapeRecord | Iterable[RaceTapeRecord],
    *,
    compress: bool = True,
) -> tuple[bytes, int, int]:
    """Build compact (optionally gzip-compressed) wire payload for Race Tape v2 batch upload.

    Returns ``(wire_bytes, raw_byte_len, count)``.
    """
    items = [records] if isinstance(records, RaceTapeRecord) else list(records)
    packets = [r.to_compact_packet() for r in items]
    for packet in packets:
        packet["car"].pop("name", None)
        if not packet["strategy"]["matched"]:
            packet["track"].pop("name", None)
    raw = json.dumps(
        {"schema": "ma9-race-tape-batch-v2", "v": 2, "tapes": packets},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    wire = gzip.compress(raw, compresslevel=6) if compress else raw
    return wire, len(raw), len(packets)


def upload_race_tape(
    endpoint_url: str | None,
    records: RaceTapeRecord | Iterable[RaceTapeRecord],
    *,
    api_token: str | None = None,
    compress: bool = True,
    timeout_s: float = 8.0,
) -> dict[str, Any]:
    """Strictly opt-in HTTPS upload hook for compact gzipped Race Tape v2 batches.

    Returns ``{"uploaded": False, "reason": "disabled", "count": 0}`` whenever
    ``endpoint_url`` is empty so distributed clients never make network calls
    unless explicitly configured by the user.
    """
    if not endpoint_url or not str(endpoint_url).strip():
        return {"uploaded": False, "reason": "disabled", "count": 0}
    url = str(endpoint_url).strip()
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme == "https" or
                 (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}))
        valid = (valid and parsed.hostname and parsed.username is None and parsed.password is None
                 and not parsed.fragment and parsed.port != 0 and not re.search(r"[\s\\\x00-\x1f]", url))
    except ValueError:
        valid = False
    if not valid:
        return {"uploaded": False, "reason": "insecure_endpoint_rejected", "count": 0}
    wire, raw_len, count = build_race_tape_upload_payload(records, compress=compress)
    if count == 0:
        return {"uploaded": False, "reason": "empty_batch", "count": 0}
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "MA9-RaceTape/2",
        "X-MA9-Tape-Schema": "ma9-race-tape-batch-v2",
    }
    if compress:
        headers["Content-Encoding"] = "gzip"
    if api_token:
        headers["Authorization"] = f"Bearer {api_token}"
    req = urllib.request.Request(url, data=wire, headers=headers, method="POST")
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=float(timeout_s)) as resp:
            return {
                "uploaded": 200 <= resp.status < 300,
                "status": int(resp.status),
                "count": count,
                "raw_bytes": raw_len,
                "wire_bytes": len(wire),
                "compressed": bool(compress),
            }
    except Exception as exc:
        return {
            "uploaded": False,
            "reason": type(exc).__name__,
            "count": count,
            "raw_bytes": raw_len,
            "wire_bytes": len(wire),
            "compressed": bool(compress),
        }

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_uploads = queue.Queue(maxsize=8)
_upload_lock = threading.Lock()
_worker = None


def _upload_worker() -> None:
    while True:
        endpoint, tape, events = _uploads.get()
        try:
            try:
                result = upload_race_tape(endpoint, tape)
            except Exception as exc:
                result = {"uploaded": False, "reason": type(exc).__name__}
            append_event(events, dict(event="upload_result", tape=tape.resolved_tape_id(), **result))
        except Exception as exc:
            print(f"[MP] upload_result_log_failed {type(exc).__name__}", flush=True)
        finally:
            _uploads.task_done()
            del endpoint, tape


def enqueue_upload(endpoint: str, tape: RaceTapeRecord, events: Path) -> str:
    global _worker
    with _upload_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_upload_worker, daemon=True, name="mp-tape")
            _worker.start()
    try:
        _uploads.put_nowait((endpoint, tape, events))
        return "queued"
    except queue.Full:
        return "queue_full"
