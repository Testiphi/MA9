"""Bilingual (CN + EN) track-name normalizer, noise filter, and Multiplayer banner recognizer.

Calibrated directly on MA9's real 1280x720 Multiplayer captures:
  - ``captures/多人游戏_匹配中.png``
  - ``captures/多人游戏_赛道加载_神山垭口_坠落.png``
  - ``captures/多人游戏_赛道加载_沙漠高速_沙漠狂奔.png``

Key capabilities:
  1. Locate the aligned city, track and lap strips independently of title height.
  2. Match/loading phase classifier ``detect_mp_match_phase`` distinguishing
     ``searching_players``, ``track_banner_ready``, ``loading_race``, and
     ``waiting_players``.
  3. Three-layer bilingual track matching (``TrackRecognizer``):
       - 40+ CN/EN non-track UI/league/timestamp/lap noise rejection
       - 21 CN + 56 EN leading region header stripping & city mapping
       - Exact, alias/hotfix, two-line OCR stitching, and ambiguity-guarded
         fuzzy matching across all 83 Strategy v2 tracks + custom tracks
       - Graceful recognition of valid Multiplayer-only tracks (known city +
         clean track line not yet in the 83-track Gauntlet bundle) so the race
         adapter can log them and smoothly activate ``smart_drive_fallback``.
"""

from __future__ import annotations

from .mp_control import cancellable_sleep
from .mp_stats import append_event

from dataclasses import dataclass, field
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import time
import unicodedata
from typing import Any, Callable, Iterable, Mapping

import cv2
import numpy as np

from .race_strategy_schema import DEFAULT_ALLOWED_LIVE_STATUSES, RaceStrategyCatalog
from .selection_runtime import frame_of, ocr_roi
from .td_hud_reader import is_race_hud_alive


# Calibrated 1280x720 Multiplayer track banner ROIs (verified on real captures)
MP_BANNER_FULL_ROI_720P: tuple[int, int, int, int] = (115, 50, 540, 115)
MP_BANNER_CITY_ROI_720P: tuple[int, int, int, int] = (115, 50, 420, 44)
MP_BANNER_TRACK_ROI_720P: tuple[int, int, int, int] = (115, 90, 520, 45)
MP_SPECIAL_BANNER_ROI_720P: tuple[int, int, int, int] = (10, 113, 816, 174)
MP_SEARCH_STATUS_ROI_720P: tuple[int, int, int, int] = (360, 520, 900, 190)

# Legacy exported sample points. Detection uses strip geometry.
MP_BANNER_WHITE_PTS_720P: tuple[tuple[int, int], tuple[int, int]] = ((126, 72), (126, 110))
MP_BANNER_PINK_PT_720P: tuple[int, int] = (126, 149)


# Canonical CN city names -> EN region headers (all 22 cities verified against all_261_strategies_v2.json)
CN_CITY_TO_EN_HEADERS: dict[str, tuple[str, ...]] = {
    "冰火岛": ("FIRE ICE LAND", "FIRE & ICE LAND", "FROZEN WILDERNESS", "GREENLAND"),
    "凌空之巅": ("WINDY CITY", "THE WINDY CITY", "CHICAGO"),
    "古老斗技场": ("COLOSSEUM CITY", "ROME"),
    "大桥海湾": ("BRIDGE BAY", "SAN FRANCISCO"),
    "季风秘境": ("MONSOON REALM", "INDIA"),
    "富士山": ("MOUNT FUJI", "MT FUJI", "FUJI"),
    "摩登城市": ("THE MODERN CITY", "MODERN CITY", "BIG APPLE", "NEW YORK"),
    "旷野飙车": ("TUSCANY",),
    "明珠港口": ("PORT PEARL", "SHANGHAI"),
    "极昼之地": ("LAND OF MIDNIGHT SUN", "NORWAY"),
    "樱花港": ("SAKURA PORT", "OSAKA"),
    "沙漠迷雾": ("DESERT MYSTERY", "NILE VALLEY", "CAIRO"),
    "沙漠高速": ("DESERT FREEWAY", "NEVADA"),
    "海港博物馆": ("HARBOUR MUSEUM", "HARBOR MUSEUM", "SAN DIEGO HARBOR", "SAN DIEGO HARBOUR"),
    "热带天堂": ("TROPICAL PARADISE", "THE CARIBBEAN", "CARIBBEAN"),
    "狂野赛车场": ("RACING CIRCUIT", "AUCKLAND"),
    "狮城": ("LION CITY", "SINGAPORE"),
    "神山垭口": ("MOUNTAIN PASS", "HIMALAYAS", "THE HIMALAYAS"),
    "花都疾驰": ("CITY OF LIGHTS", "PARIS"),
    "西部牧场": ("RANCHVILLE", "U S MIDWEST", "US MIDWEST"),
    "雄鹰之城": ("CITY OF EAGLES", "LA BOCA REGION", "BUENOS AIRES"),
    "高地穿梭": ("HIGHLANDS", "SCOTLAND"),
}

EN_HEADER_TO_CN_CITY: dict[str, str] = {
    hdr: city
    for city, hdrs in CN_CITY_TO_EN_HEADERS.items()
    for hdr in hdrs
}

ALL_REGION_HEADERS_DESC: tuple[str, ...] = tuple(
    sorted(
        {*CN_CITY_TO_EN_HEADERS.keys(), *EN_HEADER_TO_CN_CITY.keys()},
        key=len,
        reverse=True,
    )
)

# Noise rejection patterns (bilingual CN + EN)
_TIMESTAMP_RE = re.compile(r"\d{1,2}\s*:\s*\d{2}")
_ORDINAL_RE = re.compile(r"\b\d+\s*(?:ST|ND|RD|TH)\b", re.IGNORECASE)
_LAP_EN_RE = re.compile(r"^\s*(?:[I1-9]|ONE|TWO|THREE)\s*LAPS?\b|LAP\s*[\(\[]\s*S\s*[\)\]]|LAPIS\)", re.IGNORECASE)
_LAP_CN_RE = re.compile(r"^(?:第?\s*[1-9一二三]\s*圈|圈数[:：]?\s*\d+)$")
_EN_LEAGUE_RE = re.compile(
    r"^(?:PRO|BRONZE|SILVER|GOLD|PLATINUM|EMERALD|MASTER|LEGEND|DIAMOND|UNRANKED)(?:\s+(?:I{1,3}|IV|V|\d+))?$"
)
_EN_CLUB_TITLE_RE = re.compile(r"^(?:SOVEREIGN|MARSHAL|GUARDIAN|HERALD|WARDEN)\s+(?:OF\b|[A-Z]$)")
_EN_CLASS_CUP_RE = re.compile(r"^CLASS\s+[SABCDR]\s+CUP$")
_EN_SINGLE_BTN_RE = re.compile(r"^(?:ST|ND|RD|TH|NEXT|CLAIM|PLAY|SKIP|RACE|CLUB|SHOP|STORE|NITRO|DRIFT|VS|CLASSIC)$")
_EN_SELECTION_RE = re.compile(
    r"^(?:[A-Z]{1,2}\s+)?SELECTION$|\b(?:S?ELECT\s+YOUR\s+CAR|YOUR\s+CAR\s+FOR\s+THIS\s+RACE|FOR\s+THIS\s+RACE)\b"
)
_EN_UI_NOISE_RE = re.compile(
    r"\b(?:YOUR TIME|BEST TIME|RACE TIME|TOTAL TIME|RESULTS|REWARDS|MILESTONES|LEADERBOARD|"
    r"SEARCHING|OPPONENTS|PLAYERS|FRESH BLOOD|WAITING|LOADING|GARAGE|MULTIPLAYER|"
    r"WEEKEND SERIES|GHOST SERIES|CLASSIC SERIES|LIMITED SERIES|TRIAL CHALLENGE|"
    r"DAILY EVENTS|SEASONAL EVENTS|SPECIAL EVENTS|SOLO EVENT|CAR HUNT|CAREER|STARWAY|"
    r"GRAND PRIX|GAUNTLET|DRIVE SYNDICATE|LEGEND PASS|PRIME PASS|PRIME BOX|FREE PACK|"
    r"AUTO CLAIM|TOUCHDRIVE|SHOCKWAVE|MISS OUT|CONTINUE|POSITION|RANK|LEAGUE|DIVISION)\b"
)
_CN_UI_NOISE_TOKENS: tuple[str, ...] = (
    "正在搜索",
    "搜索玩家",
    "寻找玩家",
    "正在载入",
    "载入比赛",
    "等待其他玩家",
    "寻找对手",
    "经典系列赛",
    "世界系列赛",
    "周末系列赛",
    "多人游戏",
    "每日赛事",
    "赛季赛事",
    "特殊赛事",
    "选择车辆",
    "车辆选择",
    "仅拥有",
    "性能分",
    "排名",
    "黄金联赛",
    "白金联赛",
    "白银联赛",
    "青铜联赛",
    "传奇联赛",
    "宗师联赛",
    "名次",
    "奖励",
    "里程碑",
    "排行榜",
    "资格赛",
)
# Standalone short CN UI buttons (exact match only, so track names like "漂移回响" are never rejected)
_CN_EXACT_NOISE_LABELS: frozenset[str] = frozenset(
    {"氮气", "漂移", "继续", "下一步", "领取", "商店", "车库", "对决", "经典"}
)


def normalize_track_text(text: str | None) -> str:
    """Normalize CN or EN track OCR text while preserving CJK chars, alphanumerics, and ``#``."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", str(text)).upper().strip()
    s = re.sub(r"[^A-Z0-9#\u4e00-\u9fff]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _compact_key(text: str) -> str:
    return re.sub(r"\s+", "", normalize_track_text(text))


def is_region_header_name(text: str | None) -> bool:
    """Return True if ``text`` is purely a known CN city or EN region header."""
    norm = normalize_track_text(text)
    if not norm:
        return False
    return norm in CN_CITY_TO_EN_HEADERS or norm in EN_HEADER_TO_CN_CITY


def canonical_city_of(region_text: str | None) -> str | None:
    """Resolve a CN city or EN region header to MA9's canonical CN city name."""
    norm = normalize_track_text(region_text)
    if not norm:
        return None
    if norm in CN_CITY_TO_EN_HEADERS:
        return norm
    return EN_HEADER_TO_CN_CITY.get(norm)


def strip_leading_region_header(text: str | None) -> tuple[str, str] | None:
    """If ``text`` starts with a known CN/EN region header + track tail, return ``(canonical_city, rest)``."""
    norm = normalize_track_text(text)
    if not norm:
        return None
    for hdr in ALL_REGION_HEADERS_DESC:
        if norm == hdr:
            continue
        if norm.startswith(hdr + " "):
            rest = norm[len(hdr) + 1 :].strip()
            city = canonical_city_of(hdr)
            if rest and city:
                return city, rest
        # For CJK city headers OCR sometimes omits whitespace: e.g. "神山垭口坠落"
        if hdr in CN_CITY_TO_EN_HEADERS and norm.startswith(hdr) and len(norm) > len(hdr):
            rest = norm[len(hdr) :].strip()
            if rest:
                return hdr, rest
    return None


def is_non_track_noise_text(text: str | None) -> bool:
    """Reject timestamps, lap counts, league names, ratings, and ~40 CN/EN UI strings."""
    if text is None:
        return True
    raw = unicodedata.normalize("NFKC", str(text)).strip()
    if not raw:
        return True
    upper = raw.upper()
    if _TIMESTAMP_RE.search(upper):
        return True
    if _ORDINAL_RE.search(upper):
        return True
    if _LAP_EN_RE.search(upper) or _LAP_CN_RE.match(raw):
        return True
    if re.fullmatch(r"[\d,.\s]+", raw):
        return True

    norm = normalize_track_text(raw)
    if not norm:
        return True
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", norm))
    if has_cjk:
        cjk_chars = re.findall(r"[\u4e00-\u9fff]", norm)
        if len(cjk_chars) < 2:
            return True
        if norm in _CN_EXACT_NOISE_LABELS:
            return True
        if any(tok in norm for tok in _CN_UI_NOISE_TOKENS):
            return True
        return False

    # Pure Latin/ASCII noise checks
    if len(norm) < 4:
        return True
    if len(re.sub(r"[^A-Z]", "", norm)) < 3:
        return True
    if norm in ("UNKNOWN", "AR SELECTION", "CAR SELECTION"):
        return True
    if _EN_SELECTION_RE.search(norm):
        return True
    if _EN_CLUB_TITLE_RE.match(norm):
        return True
    if _EN_LEAGUE_RE.match(norm):
        return True
    if _EN_CLASS_CUP_RE.match(norm):
        return True
    if _EN_SINGLE_BTN_RE.match(norm):
        return True
    if _EN_UI_NOISE_RE.search(norm):
        return True
    return False


def _normalize_frame_720p_rgb(frame: np.ndarray, *, bgr: bool = True) -> np.ndarray:
    arr = np.asarray(frame)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError(f"expected HxWx3 image frame, got shape={arr.shape}")
    h, w = arr.shape[:2]
    if (w, h) != (1280, 720):
        arr = cv2.resize(arr[:, :, :3], (1280, 720), interpolation=cv2.INTER_LINEAR)
    else:
        arr = arr[:, :, :3]
    return arr[:, :, ::-1] if bgr else arr


def locate_mp_banner(frame: np.ndarray, *, bgr: bool = True):
    """Return the lap strip (x, y, w, h) of a unique aligned banner in 720p-height space.

    Supports both standard 16:9 frames and full-screen/ultrawide mobile frames (18:9..21:9,
    with or without OS pillarbox or notch safe-area insets) without horizontal glyph squash.
    """
    from .viewport import REF_ASPECT, to_height_720p

    arr = np.asarray(frame)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError(f"expected HxWx3 image frame, got shape={arr.shape}")
    h_raw, w_raw = arr.shape[:2]
    is_wide = (w_raw / max(1, h_raw)) > REF_ASPECT + 0.03
    if is_wide:
        canvas_bgr, layout = to_height_720p(arr)
        full_rgb = canvas_bgr if not bgr else canvas_bgr[:, :, ::-1]
        x_origin = max(0, layout.active_left + 55)
        x_end = min(layout.canvas_width, layout.active_left + 860)
        max_rel_x = 235
    else:
        full_rgb = _normalize_frame_720p_rgb(arr, bgr=bgr)
        x_origin = 85
        x_end = 660
        max_rel_x = 85

    if x_end - x_origin < 120:
        return None
    rgb = full_rgb[10:220, x_origin:x_end]
    pink = cv2.inRange(rgb, (195, 0, 45), (255, 95, 145))
    if cv2.countNonZero(pink) < (640 if is_wide else 800):
        return None

    def strips(mask, min_width, min_height, max_height):
        stats = cv2.connectedComponentsWithStats(mask)[2][1:]
        return [
            (int(x) + x_origin, int(y) + 10, int(w), int(h))
            for x, y, w, h, area in stats
            if x <= max_rel_x
            and w >= min_width
            and min_height <= h <= max_height
            and area >= 0.30 * w * h
        ]

    def above(upper, lower):
        x, y, _, h = upper
        return abs(x - lower[0]) <= 8 and 0 <= lower[1] - (y + h) <= 12

    laps = strips(pink, 52 if is_wide else 65, 18 if is_wide else 19, 38)
    if not laps:
        return None
    white = strips(cv2.inRange(rgb, (220, 220, 220), (255, 255, 255)), 40 if is_wide else 48, 20 if is_wide else 22, 112)
    matches = [
        lap
        for lap in laps
        for track in white
        if above(track, lap)
        for city in white
        if city[3] <= 46 and above(city, track)
    ]
    return matches[0] if len(matches) == 1 else None


def mp_banner_ocr_roi(
    frame: np.ndarray,
    lap: tuple[int, int, int, int],
) -> tuple[int, int, int, int]:
    """Compute the track-banner OCR ROI in ``frame``'s own pixel coordinate system."""
    from .viewport import REF_ASPECT, ViewportLayout

    h_raw, w_raw = int(frame.shape[0]), int(frame.shape[1])
    x, y, _, h = lap
    canvas_roi = (max(0, x - 8), 10, MP_BANNER_FULL_ROI_720P[2], max(24, y + h - 10))
    if (w_raw, h_raw) == (1280, 720):
        return canvas_roi
    if (w_raw / max(1, h_raw)) > REF_ASPECT + 0.03:
        return ViewportLayout.from_frame(frame).canvas_roi_to_raw(canvas_roi)
    sx = w_raw / 1280.0
    sy = h_raw / 720.0
    rx = max(0, min(w_raw - 1, int(round(canvas_roi[0] * sx))))
    ry = max(0, min(h_raw - 1, int(round(canvas_roi[1] * sy))))
    rw = max(1, min(w_raw - rx, int(round(canvas_roi[2] * sx))))
    rh = max(1, min(h_raw - ry, int(round(canvas_roi[3] * sy))))
    return rx, ry, rw, rh


def is_mp_track_banner_lit(frame: np.ndarray, *, bgr: bool = True) -> bool:
    return locate_mp_banner(frame, bgr=bgr) is not None


def mp_navigation_blocked(frame, words=(), *, bgr=True) -> bool:
    """Veto navigation only. Never infer a race start or an outcome from this."""
    if detect_mp_match_phase(words, frame=frame, bgr=bgr) != "unknown":
        return True
    text = "".join(str(w.get("text", "")) for w in words).upper().replace(" ", "")
    if any(k in text for k in ("寻找对手", "正在匹配", "其他玩家和地点", "WAITINGFOROTHERPLAYERS",
                               "LOADINGRACE", "SEARCHING", "正在搜索", "正在载入")):
        return True
    # Central white VS on violet. Still visible when the small search caption
    # is missed, before the track name and lap banner have appeared.
    if frame is None or getattr(frame, "ndim", 0) != 3 or frame.shape[2] < 3:
        return False
    if frame.shape == (720, 1280, 3):
        patch = frame[320:378, 597:677]
    else:
        try:
            from .viewport import to_height_720p

            canvas, layout = to_height_720p(frame)
            x0, y0, w0, h0 = layout.roi_xywh_to_canvas((597, 320, 80, 58), "center")
            if w0 != 80 or h0 != 58:
                return False
            patch = canvas[y0 : y0 + h0, x0 : x0 + w0]
        except ValueError:
            return False
    b, g, r = cv2.split(patch if bgr else patch[:, :, ::-1])
    return (np.count_nonzero((b > 160) & (r > 72) & (g < 120) & (r < 210)) >= 2300
            and np.count_nonzero((b > 208) & (r > 208) & (g > 208)) >= 700)


def detect_mp_match_phase(
    ocr_words: Iterable[Mapping[str, Any]] = (),
    *,
    frame: np.ndarray | None = None,
    bgr: bool = True,
) -> str:
    """Classify the pre-race Multiplayer matching/loading phase."""
    if frame is not None and is_race_hud_alive(frame, bgr=bgr).alive:
        return "in_race_hud"
    if frame is not None and is_mp_track_banner_lit(frame, bgr=bgr):
        return "track_banner_ready"
    merged = " ".join(str(r.get("text", "")).strip() for r in ocr_words if isinstance(r, Mapping)).upper()
    if any(k in merged for k in ("正在搜索", "搜索玩家", "寻找玩家", "SEARCHING", "OTHER PLAYERS AND LOCATION")):
        return "searching_players"
    if any(k in merged for k in ("等待其他玩家", "WAITING FOR OTHER PLAYERS")):
        return "waiting_players"
    if any(k in merged for k in ("正在载入", "载入比赛", "LOADING RACE")):
        return "loading_race"
    return "unknown"


@dataclass(frozen=True, slots=True)
class TrackRecognitionResult:
    """Structured output of bilingual track recognition."""

    matched: bool
    city: str | None
    track: str | None
    method: str
    confidence: float
    raw_text: str | None
    in_strategy_catalog: bool = False
    strategy_status: str | None = None
    banner_lit: bool | None = None
    observed_lines: tuple[str, ...] = ()

    @property
    def canonical_key(self) -> str | None:
        if self.city and self.track:
            return f"{self.city}/{self.track}"
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "matched": self.matched,
            "city": self.city,
            "track": self.track,
            "canonical_key": self.canonical_key,
            "method": self.method,
            "confidence": round(float(self.confidence), 3),
            "raw_text": self.raw_text,
            "in_strategy_catalog": self.in_strategy_catalog,
            "strategy_status": self.strategy_status,
            "banner_lit": self.banner_lit,
            "observed_lines": list(self.observed_lines),
        }


class TrackRecognizer:
    """Bilingual CN/EN track recognizer backed by MA9's Strategy v2 catalog + alias layer."""

    def __init__(
        self,
        strategy_catalog: RaceStrategyCatalog | None = None,
        *,
        extra_tracks: Iterable[tuple[str, str]] = (),
        custom_aliases: Mapping[str, tuple[str, str]] | None = None,
    ) -> None:
        self.catalog = strategy_catalog or RaceStrategyCatalog()
        self._ambiguous_full: set[str] = set()
        self._pairs: set[tuple[str, str]] = set()
        self._by_compact_full: dict[str, tuple[str, str]] = {}
        self._by_compact_track: dict[str, list[tuple[str, str]]] = {}
        self._by_en_route: dict[str, list[tuple[str, str]]] = {}
        self._custom_aliases: dict[str, tuple[str, str]] = {}

        # Index all tracks from RaceStrategyCatalog (83 Gauntlet tracks with CN + EN + aliases)
        for city, city_map in self.catalog.bundle.get("tracks", {}).items():
            for track, doc in city_map.items():
                self._register_pair(
                    city,
                    track,
                    en_name=doc.get("en_route_name"),
                    aliases=doc.get("aliases", ()),
                )

        # Index extra tracks (e.g. multiplayer_tracks.json)
        for city, track in extra_tracks:
            if city and track and _compact_key(f"{city} {track}") not in self._by_compact_full:
                self._register_pair(city, track)

        # A reviewed display name may collide with another city's English route.
        # Explicit city hints still win, and user overrides are loaded last.
        for raw, pair in self.catalog.bundle.get("preferred_banner_aliases", {}).items():
            if (isinstance(pair, list) and len(pair) == 2
                    and tuple(pair) in self._by_compact_track.get(_compact_key(raw), ())):
                self.apply_custom_aliases({raw: tuple(pair)})
        if custom_aliases:
            self.apply_custom_aliases(custom_aliases)

    def _index_full(self, key, pair):
        if key in self._by_compact_full and self._by_compact_full[key] != pair:
            self._ambiguous_full.add(key)
        self._by_compact_full[key] = pair

    def _register_pair(
        self,
        city: str,
        track: str,
        *,
        en_name: str | None = None,
        aliases: Iterable[str] = (),
    ) -> None:
        pair = (city, track)
        self._pairs.add(pair)
        self._index_full(_compact_key(f"{city} {track}"), pair)
        self._by_compact_track.setdefault(_compact_key(track), []).append(pair)
        for alt in aliases:
            if alt:
                self._index_full(_compact_key(f"{city} {alt}"), pair)
                self._by_compact_track.setdefault(_compact_key(alt), []).append(pair)
        if en_name:
            en_c = _compact_key(en_name)
            if en_c:
                self._by_en_route.setdefault(en_c, []).append(pair)
                for hdr in CN_CITY_TO_EN_HEADERS.get(city, ()):
                    self._index_full(_compact_key(f"{hdr} {en_name}"), pair)

    def apply_custom_aliases(self, aliases: Mapping[str, tuple[str, str]]) -> int:
        """Install hotfix/user alias overrides mapping normalized raw text -> ``(city, track)``."""
        count = 0
        for raw, pair in aliases.items():
            norm = normalize_track_text(raw)
            if norm and isinstance(pair, (tuple, list)) and len(pair) == 2:
                self._custom_aliases[norm] = (str(pair[0]), str(pair[1]))
                count += 1
        return count

    def _enrich(
        self,
        pair: tuple[str, str],
        *,
        method: str,
        confidence: float,
        raw_text: str,
        banner_lit: bool | None = None,
        observed_lines: tuple[str, ...] = (),
    ) -> TrackRecognitionResult:
        city, track = pair
        doc = self.catalog.get(city, track, allowed_statuses=None, allow_leaf_fallback=False)
        return TrackRecognitionResult(
            matched=True,
            city=city,
            track=track,
            method=method,
            confidence=confidence,
            raw_text=raw_text,
            in_strategy_catalog=doc is not None,
            strategy_status=doc.get("status") if doc is not None else None,
            banner_lit=banner_lit,
            observed_lines=observed_lines,
        )

    def match_text(
        self,
        raw_text: str | None,
        *,
        city_hint: str | None = None,
        banner_lit: bool | None = None,
        observed_lines: tuple[str, ...] = (),
    ) -> TrackRecognitionResult | None:
        """Match a single normalized line (or ``city + track`` pair) against the catalog."""
        norm = normalize_track_text(raw_text)
        if not norm or is_region_header_name(norm) or is_non_track_noise_text(raw_text):
            return None

        resolved_city_hint = canonical_city_of(city_hint) if city_hint else None

        # 1. Custom/hotfix alias layer (exact or safe substring >= 4 chars)
        if norm in self._custom_aliases and resolved_city_hint in (None, self._custom_aliases[norm][0]):
            return self._enrich(
                self._custom_aliases[norm],
                method="custom_alias_exact",
                confidence=1.0,
                raw_text=str(raw_text).strip(),
                banner_lit=banner_lit,
                observed_lines=observed_lines,
            )
        # 2. Exact full (city + track) or EN (header + route) match
        comp = _compact_key(norm)
        if comp in self._ambiguous_full:
            return None
        if comp in self._by_compact_full:
            if resolved_city_hint not in (None, self._by_compact_full[comp][0]):
                return None
            return self._enrich(
                self._by_compact_full[comp],
                method="exact_full",
                confidence=1.0,
                raw_text=str(raw_text).strip(),
                banner_lit=banner_lit,
                observed_lines=observed_lines,
            )

        # 3. Exact leaf track name (CN or EN), disambiguated by city_hint if needed.
        # Checked BEFORE stripping leading region headers so real track names that
        # begin with a city word (e.g. "PARIS OF THE EAST" in Shanghai/明珠港口)
        # are never mis-stripped into another city.
        for table, tag in ((self._by_compact_track, "exact_cn_leaf"), (self._by_en_route, "exact_en_leaf")):
            cands = list(dict.fromkeys(table.get(comp, ())))
            if resolved_city_hint:
                filtered = [p for p in cands if p[0] == resolved_city_hint]
                if len(filtered) == 1:
                    return self._enrich(
                        filtered[0],
                        method=f"{tag}_with_city",
                        confidence=1.0,
                        raw_text=str(raw_text).strip(),
                        banner_lit=banner_lit,
                        observed_lines=observed_lines,
                    )
                if cands:
                    return None
            if len(cands) == 1:
                return self._enrich(
                    cands[0],
                    method=tag,
                    confidence=0.98,
                    raw_text=str(raw_text).strip(),
                    banner_lit=banner_lit,
                    observed_lines=observed_lines,
                )

        # The Osaka banner can mix simplified and traditional cherry glyphs.
        # Bind the complete title to its independent city and the catalog's
        # reviewed alias. Keep the original OCR for the per-race evidence.
        if resolved_city_hint == "樱花港" and comp == "欢迎来到櫻花港":
            targets = {p for p in self._by_compact_track.get("欢迎来到樱花港", ()) if p[0] == resolved_city_hint}
            if targets == {("樱花港", "WELCOME TO OSAKA")}:
                return self._enrich(
                    next(iter(targets)), method="exact_cn_variant_with_city", confidence=.98,
                    raw_text=str(raw_text).strip(), banner_lit=banner_lit, observed_lines=observed_lines,
                )

        # 4. Strip leading CN/EN region header and match tail recursively with city hint
        stripped = strip_leading_region_header(norm)
        if stripped is not None:
            hdr_city, rest = stripped
            if resolved_city_hint not in (None, hdr_city):
                return None
            if not is_region_header_name(rest) and not is_non_track_noise_text(rest):
                sub = self.match_text(
                    rest,
                    city_hint=hdr_city,
                    banner_lit=banner_lit,
                    observed_lines=observed_lines,
                )
                if sub is not None:
                    return sub
                # Known CN city + clean non-noise track name not yet in Gauntlet 83 catalog
                return self._enrich(
                    (hdr_city, rest),
                    method="known_city_unlisted_track",
                    confidence=0.85,
                    raw_text=str(raw_text).strip(),
                    banner_lit=banner_lit,
                    observed_lines=observed_lines,
                )

        # 5. Bounded fuzzy match (SequenceMatcher with strict ambiguity margin)
        pool: list[tuple[str, tuple[str, str]]] = []
        for k, cands in self._by_compact_track.items():
            for p in dict.fromkeys(cands):
                if resolved_city_hint is None or p[0] == resolved_city_hint:
                    pool.append((k, p))
        for k, cands in self._by_en_route.items():
            for p in dict.fromkeys(cands):
                if resolved_city_hint is None or p[0] == resolved_city_hint:
                    pool.append((k, p))

        if pool and len(comp) >= 2:
            scored = sorted(
                ((SequenceMatcher(None, comp, key, autojunk=False).ratio(), pair) for key, pair in pool),
                key=lambda item: item[0],
                reverse=True,
            )
            best_score, best_pair = scored[0]
            second_score = next((sc for sc, p in scored[1:] if p != best_pair), 0.0)
            min_thresh = 0.94 if re.search(r"[\u4e00-\u9fff]", comp) else 0.91
            if best_score >= min_thresh and (best_score - second_score) >= 0.08:
                return self._enrich(
                    best_pair,
                    method="fuzzy_unique",
                    confidence=best_score,
                    raw_text=str(raw_text).strip(),
                    banner_lit=banner_lit,
                    observed_lines=observed_lines,
                )

        # 6. Known city hint + clean non-noise track line (e.g. MP-only track "神山垭口" + "坠落")
        if resolved_city_hint is not None:
            return self._enrich(
                (resolved_city_hint, str(raw_text).strip()),
                method="known_city_unlisted_track",
                confidence=0.85,
                raw_text=str(raw_text).strip(),
                banner_lit=banner_lit,
                observed_lines=observed_lines,
            )

        return None

    def recognize_from_lines(
        self,
        lines: Iterable[str],
        *,
        banner_lit: bool | None = None,
    ) -> TrackRecognitionResult:
        """Recognize track from ordered OCR lines (region header tracking + two-line stitching)."""
        cleaned = [str(ln).strip() for ln in lines if str(ln or "").strip()]
        observed_tuple = tuple(cleaned)
        city_hint: str | None = None
        first_non_noise: str | None = None

        # Pass 1: find any region header first so it informs all candidate lines
        for ln in cleaned:
            if is_region_header_name(ln):
                city_hint = canonical_city_of(ln)
                break

        tentative = None
        # Pass 2: match single lines, then adjacent two-line stitches
        for idx, ln in enumerate(cleaned):
            if is_region_header_name(ln) or is_non_track_noise_text(ln):
                continue
            if first_non_noise is None:
                first_non_noise = ln
            hit = self.match_text(ln, city_hint=city_hint, banner_lit=banner_lit, observed_lines=observed_tuple)
            if hit is not None:
                if hit.method != "known_city_unlisted_track":
                    return hit
                tentative = tentative or hit
            if idx + 1 < len(cleaned):
                nxt = cleaned[idx + 1]
                if not is_region_header_name(nxt) and not is_non_track_noise_text(nxt):
                    pair_hit = self.match_text(
                        f"{ln} {nxt}",
                        city_hint=city_hint,
                        banner_lit=banner_lit,
                        observed_lines=observed_tuple,
                    )
                    if pair_hit is not None and pair_hit.in_strategy_catalog:
                        return pair_hit

        if tentative:
            return tentative

        return TrackRecognitionResult(
            matched=False,
            city=city_hint,
            track=None,
            method="unmatched",
            confidence=0.0,
            raw_text=first_non_noise,
            banner_lit=banner_lit,
            observed_lines=observed_tuple,
        )


def load_multiplayer_extra_tracks(path: str | Path) -> list[tuple[str, str]]:
    """Load ``(region, layout)`` pairs from ``data/sources/multiplayer_tracks.json``."""
    p = Path(path)
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []
    pairs: list[tuple[str, str]] = []
    for item in data.get("tracks", ()):
        if not isinstance(item, Mapping):
            continue
        city = str(item.get("region") or item.get("city") or "").strip()
        track = str(item.get("layout") or item.get("track") or "").strip()
        if city and track:
            pairs.append((city, track))
    return pairs


def record_unmatched_mp_track(
    log_path: str | Path,
    result: TrackRecognitionResult,
) -> Path:
    """Append an unmatched/unlisted CN track reading to JSONL for later alias backfill."""
    p = Path(log_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "city": result.city,
        "ocr_track": result.track or result.raw_text,
        "raw_text": result.raw_text,
        "method": result.method,
        "in_strategy_catalog": result.in_strategy_catalog,
        "observed_lines": list(result.observed_lines),
    }
    return append_event(p, entry)


def _stitch_ocr_lines_by_row(rows: list[Mapping[str, Any]]) -> list[str]:
    """Group horizontal OCR fragments on the same line left-to-right before vertical ordering."""
    positioned: list[tuple[float, float, float, str]] = []
    unpositioned: list[str] = []
    for r in rows:
        txt = str(r["text"]).strip()
        box = r.get("box")
        if isinstance(box, (list, tuple)) and len(box) == 4 and float(box[3]) > 0:
            x, y, _w, h = (float(v) for v in box)
            positioned.append((y + h / 2.0, x, h, txt))
        else:
            unpositioned.append(txt)
    if not positioned:
        return unpositioned
    positioned.sort(key=lambda item: (item[0], item[1]))
    lines: list[list[tuple[float, float, float, str]]] = []
    for cy, x, h, txt in positioned:
        if lines:
            prev_cy = sum(it[0] for it in lines[-1]) / len(lines[-1])
            prev_h = min(it[2] for it in lines[-1])
            if abs(cy - prev_cy) <= max(6.0, 0.45 * min(h, prev_h)):
                lines[-1].append((cy, x, h, txt))
                continue
        lines.append([(cy, x, h, txt)])
    out: list[str] = []
    for grp in lines:
        grp.sort(key=lambda it: it[1])
        out.append(" ".join(it[3] for it in grp))
    out.extend(unpositioned)
    return out


def detect_mp_track_from_ocr(
    ocr_words: Iterable[Mapping[str, Any]],
    recognizer: TrackRecognizer,
    *,
    frame: np.ndarray | None = None,
    bgr: bool = True,
    min_confidence: float = 0.55,
) -> TrackRecognitionResult:
    """Sort Multiplayer banner OCR rows top-to-bottom (with same-row left-to-right stitching) and recognize track."""
    banner_lit = is_mp_track_banner_lit(frame, bgr=bgr) if frame is not None else None
    rows = [
        r for r in (ocr_words or ())
        if isinstance(r, Mapping)
        and str(r.get("text", "")).strip()
        and float(r.get("confidence", 1.0)) >= min_confidence
    ]
    return recognizer.recognize_from_lines(_stitch_ocr_lines_by_row(rows), banner_lit=banner_lit)


def recognize_mp_track_before_race(
    context: Any,
    recognizer: TrackRecognizer,
    *,
    timeout_s: float = 12.0,
    poll_interval_s: float = 0.3,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    ocr_fn: Callable[[Any, np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> TrackRecognitionResult:
    """Poll Multiplayer pre-race screen until track is recognized, race HUD starts, or timeout."""
    sleep = cancellable_sleep(context, sleep)
    deadline = monotonic() + max(0.5, float(timeout_s))
    last_result = TrackRecognitionResult(
        matched=False, city=None, track=None, method="timeout", confidence=0.0, raw_text=None
    )

    while True:
        if getattr(getattr(context, "tasker", None), "stopping", False):
            return TrackRecognitionResult(
                matched=last_result.matched,
                city=last_result.city,
                track=last_result.track,
                method="stopped",
                confidence=last_result.confidence,
                raw_text=last_result.raw_text,
                in_strategy_catalog=last_result.in_strategy_catalog,
                strategy_status=last_result.strategy_status,
                banner_lit=last_result.banner_lit,
                observed_lines=last_result.observed_lines,
            )
        frame = capture_fn(context)
        if is_race_hud_alive(frame, bgr=True).alive:
            return TrackRecognitionResult(
                matched=last_result.matched,
                city=last_result.city,
                track=last_result.track,
                method=last_result.method if last_result.matched else "race_hud_started",
                confidence=last_result.confidence,
                raw_text=last_result.raw_text,
                in_strategy_catalog=last_result.in_strategy_catalog,
                strategy_status=last_result.strategy_status,
                banner_lit=False,
                observed_lines=last_result.observed_lines,
            )

        lap = locate_mp_banner(frame)
        if lap:
            words = ocr_fn(context, frame, mp_banner_ocr_roi(frame, lap))
            res = detect_mp_track_from_ocr(words, recognizer, frame=frame, bgr=True)
            last_result = res
            if res.matched:
                return res

        if monotonic() >= deadline:
            return last_result
        sleep(poll_interval_s)
