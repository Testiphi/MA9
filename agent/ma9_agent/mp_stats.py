"""Multiplayer session statistics tracker & opt-in anonymized race-tape telemetry hook.

Tracks long-running autonomous session health (matches started/completed/failed,
self-healing restarts, coins earned via both top-bar delta and settlement OCR,
blue-token zero-spend audit, rating delta, strategy match rate, cars used) and
optionally records privacy-safe anonymized race tapes for offline route/model
optimization.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import time
import unicodedata
from typing import Any, Iterable, Mapping
import urllib.request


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


def parse_top_bar_currencies(
    ocr_words: Iterable[Mapping[str, Any]],
) -> dict[str, int | None]:
    """Read (blue_tokens, coins) from the top lobby/garage currency bar (1280x720).

    Calibrated top-bar boxes on 1280x720:
      - Blue tokens: x in [640..820], y <= 75 (e.g. ``31,199+``)
      - Coins/Credits: x in [820..1030], y <= 75 (e.g. ``8,732,980+``)
    """
    blue_tokens: int | None = None
    coins: int | None = None
    for row in ocr_words or ():
        if not isinstance(row, Mapping):
            continue
        box = row.get("box")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        cx = float(box[0]) + float(box[2]) / 2.0
        cy = float(box[1]) + float(box[3]) / 2.0
        if cy > 78:
            continue
        txt = str(row.get("text", "")).strip()
        # Require top-bar currency formatting ("+" suffix or comma-grouped / >= 1000) to avoid stray "1"
        has_currency_fmt = ("+" in txt) or ("," in txt) or ("，" in txt)
        if 640 <= cx <= 820 and blue_tokens is None and has_currency_fmt:
            blue_tokens = _parse_int_token(txt, lo=0, hi=50_000_000)
        elif 820 < cx <= 1035 and coins is None and has_currency_fmt:
            coins = _parse_int_token(txt, lo=100, hi=2_000_000_000)
    return {"blue_tokens": blue_tokens, "coins": coins}


def parse_settlement_rewards(
    ocr_words: Iterable[Mapping[str, Any]],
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

    m_rank = re.search(r"第\s*([1-8])\b", merged)
    if m_rank:
        finish_rank = int(m_rank.group(1))
    m_time = re.search(r"(\d{2}:\d{2}[:.]\d{3})", merged)
    if m_time:
        race_time = m_time.group(1)

    # Only parse earned coins on the actual "比赛奖励 / 总金币" screen (never rating numbers)
    if "总金币" in merged or "比赛奖励" in merged:
        for r in rows:
            box = r.get("box")
            if isinstance(box, (list, tuple)) and len(box) == 4:
                cx = float(box[0]) + float(box[2]) / 2.0
                cy = float(box[1]) + float(box[3]) / 2.0
                if cx <= 320 and 490 <= cy <= 625:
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


@dataclass
class MPSessionStats:
    """Live & persistent statistics for an autonomous Multiplayer run."""

    session_id: str = field(default_factory=lambda: time.strftime("%Y%m%d-%H%M%S"))
    started_at: float = field(default_factory=time.time)
    matches_started: int = 0
    matches_completed: int = 0
    matches_failed: int = 0
    restarts: int = 0
    strategies_matched: int = 0
    unmatched_tracks: int = 0
    coins_start: int | None = None
    coins_latest: int | None = None
    coins_earned_settlement: int = 0
    blue_tokens_start: int | None = None
    blue_tokens_latest: int | None = None
    rating_start: int | None = None
    rating_latest: int | None = None
    cars_used: dict[str, int] = field(default_factory=dict)
    tracks_seen: dict[str, int] = field(default_factory=dict)
    finish_ranks: list[int] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)

    def observe_currencies(self, *, coins: int | None = None, blue_tokens: int | None = None) -> None:
        if coins is not None:
            if self.coins_start is None:
                self.coins_start = coins
            self.coins_latest = coins
        if blue_tokens is not None:
            if self.blue_tokens_start is None:
                self.blue_tokens_start = blue_tokens
            self.blue_tokens_latest = blue_tokens

    def observe_rating(self, rating: int | None) -> None:
        if rating is not None:
            if self.rating_start is None:
                self.rating_start = rating
            self.rating_latest = rating

    def record_match_result(
        self,
        *,
        completed: bool,
        car_label: str | None = None,
        track_key: str | None = None,
        strategy_matched: bool = False,
        settlement_coins: int | None = None,
        finish_rank: int | None = None,
        error_reason: str | None = None,
    ) -> None:
        if completed:
            self.matches_completed += 1
        else:
            self.matches_failed += 1
            if error_reason:
                self.errors.append(
                    {"ts": time.strftime("%H:%M:%S"), "reason": str(error_reason)}
                )
        if strategy_matched:
            self.strategies_matched += 1
        elif track_key:
            self.unmatched_tracks += 1
        if car_label:
            self.cars_used[car_label] = self.cars_used.get(car_label, 0) + 1
        if track_key:
            self.tracks_seen[track_key] = self.tracks_seen.get(track_key, 0) + 1
        if settlement_coins is not None and settlement_coins > 0:
            self.coins_earned_settlement += int(settlement_coins)
        if finish_rank is not None:
            self.finish_ranks.append(int(finish_rank))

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
    def blue_tokens_spent(self) -> int:
        if self.blue_tokens_start is None or self.blue_tokens_latest is None:
            return 0
        return max(0, self.blue_tokens_start - self.blue_tokens_latest)

    @property
    def rating_delta(self) -> int | None:
        if self.rating_start is None or self.rating_latest is None:
            return None
        return self.rating_latest - self.rating_start

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "elapsed_s": round(max(0.0, time.time() - self.started_at), 1),
            "matches_started": self.matches_started,
            "matches_completed": self.matches_completed,
            "matches_failed": self.matches_failed,
            "restarts": self.restarts,
            "strategies_matched": self.strategies_matched,
            "unmatched_tracks": self.unmatched_tracks,
            "coins_start": self.coins_start,
            "coins_latest": self.coins_latest,
            "coins_earned_top_bar": self.coins_earned_top_bar,
            "coins_earned_settlement": self.coins_earned_settlement,
            "coins_earned": self.coins_earned_best,
            "blue_tokens_start": self.blue_tokens_start,
            "blue_tokens_latest": self.blue_tokens_latest,
            "blue_tokens_spent": self.blue_tokens_spent,
            "rating_start": self.rating_start,
            "rating_latest": self.rating_latest,
            "rating_delta": self.rating_delta,
            "finish_ranks": list(self.finish_ranks),
            "cars_used": dict(self.cars_used),
            "tracks_seen": dict(self.tracks_seen),
            "errors": list(self.errors[-20:]),
        }

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return p


# ---------------------------------------------------------------------------
# Opt-in anonymized race-tape recorder & pluggable upload interface
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class RaceTapeRecord:
    """Privacy-safe anonymized telemetry tape for one race (zero UID/account info)."""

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

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "timestamp": self.timestamp,
            "mode": self.mode,
            "league": self.league,
            "car_rating": self.car_rating,
            "car_stars": self.car_stars,
            "car_gold_max": self.car_gold_max,
            "city": self.city,
            "track": self.track,
            "strategy_matched": self.strategy_matched,
            "strategy_status": self.strategy_status,
            "accepted_progress": self.accepted_progress,
            "fired_actions": self.fired_actions,
            "missed_actions": self.missed_actions,
            "race_elapsed_s": round(float(self.race_elapsed_s), 3),
            "finish_rank": self.finish_rank,
            "race_time": self.race_time,
            "touch_counts": dict(self.touch_counts),
            "status": self.status,
        }


def append_race_tape(path: str | Path, record: RaceTapeRecord) -> Path:
    """Append one anonymized race tape record to a local JSONL tape file."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")
    return p


def upload_race_tape(
    endpoint_url: str | None,
    records: RaceTapeRecord | Iterable[RaceTapeRecord],
    *,
    api_token: str | None = None,
    timeout_s: float = 8.0,
) -> dict[str, Any]:
    """Strictly opt-in HTTPS upload hook for anonymized race tapes.

    Returns ``{"uploaded": False, "reason": "disabled"}`` whenever ``endpoint_url``
    is empty so distributed clients never make network calls unless explicitly
    configured by the user.
    """
    if not endpoint_url or not str(endpoint_url).strip():
        return {"uploaded": False, "reason": "disabled", "count": 0}
    url = str(endpoint_url).strip()
    if not (url.startswith("https://") or url.startswith("http://127.0.0.1") or url.startswith("http://localhost")):
        return {"uploaded": False, "reason": "insecure_endpoint_rejected", "count": 0}
    batch = [records.to_dict()] if isinstance(records, RaceTapeRecord) else [r.to_dict() for r in records]
    if not batch:
        return {"uploaded": False, "reason": "empty_batch", "count": 0}
    body = json.dumps({"schema_version": 1, "tapes": batch}, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "MA9-RaceTape/1"}
    if api_token:
        headers["Authorization"] = f"Bearer {api_token}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=float(timeout_s)) as resp:
            return {"uploaded": 200 <= resp.status < 300, "status": int(resp.status), "count": len(batch)}
    except Exception as exc:
        return {"uploaded": False, "reason": f"{type(exc).__name__}:{exc}", "count": len(batch)}
