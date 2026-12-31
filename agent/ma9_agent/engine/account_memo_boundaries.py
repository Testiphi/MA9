"""Local account state, independent of installed assets and rule pack versions."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sys
import threading
import unicodedata

from .. import game_client

# Register by application ID only. Neither device manufacturer nor an SDK
# overlay identifies the account. The host's foreground map is a separate copy.
LENOVO_PACKAGE = "com.aligames.kuang.kybc.lenovo"
game_client._HOST_GAMES.setdefault(LENOVO_PACKAGE, "联想")


def register_android_channels(clients, channels):
    """Extend Android discovery without changing the desktop interface/launcher contract."""
    clients.setdefault("联想", (LENOVO_PACKAGE, ".MainActivity"))
    channels.setdefault(LENOVO_PACKAGE, "联想")


if sys.platform == "android" or hasattr(sys, "getandroidapilevel") or os.getenv("ANDROID_ROOT") == "/system":
    register_android_channels(game_client.CLIENTS, game_client.CHANNEL_BY_PACKAGE)

BEIJING = timezone(timedelta(hours=8))  # Android Python may not ship an IANA database.
STATE_FILE = Path("state/account_memo.json")
LEAGUES = dict(zip(("青铜", "白银", "黄金", "白金", "传奇"),
                   ("bronze", "silver", "gold", "platinum", "legend")))


def inventory_base_path(data_dir, package):
    """The Android bridge may have already bound the daily memo to a bucket.

    AccountMemoStore adds the package/anchor suffix itself. Start from the
    unsuffixed base even on hosts with only MA9_ACCOUNT_MEMO_PATH available.
    """
    path = resolve_account_memo_path(data_dir)
    if package and re.fullmatch(r"account_memo\.[0-9a-f]{64}\.json", path.name):
        return path.with_name(STATE_FILE.name)
    return path


def resolve_account_memo_path(data_dir: str | Path | None = None) -> Path:
    if data_dir is not None:
        return Path(data_dir) / STATE_FILE
    if path := os.environ.get("MA9_ACCOUNT_MEMO_PATH"):
        return Path(path)
    if root := os.environ.get("MA9_DATA_DIR"):
        return Path(root) / STATE_FILE
    files = Path("/data/data/com.ma9.host/files")
    return (files / "ma9_data" if files.is_dir() else Path.cwd() / ".ma9_runtime") / STATE_FILE


def beijing(now: datetime | float | None = None) -> datetime:
    if now is None:
        return datetime.now(BEIJING)
    if isinstance(now, datetime):
        return now.astimezone(BEIJING) if now.tzinfo else now.replace(tzinfo=BEIJING)
    return datetime.fromtimestamp(now, BEIJING)


def compute_game_day_key(now: datetime | float | None = None) -> str:
    return (beijing(now) - timedelta(hours=8)).date().isoformat()


def compute_weekly_maint_epoch(now: datetime | float | None = None) -> str:
    current = beijing(now)
    when = current.replace(hour=15, minute=30, second=0, microsecond=0)
    when -= timedelta(days=(when.weekday() - 3) % 7)
    if when > current:
        when -= timedelta(weeks=1)
    return when.isoformat(timespec="minutes")


def normalize_event_key(event_key: str) -> str:
    return " ".join(str(event_key or "").lower().split())


def normalize_league_key(league: str) -> str:
    key = normalize_event_key(getattr(league, "value", league))
    return LEAGUES.get(key, key)


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tmp.open("w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
        os.replace(tmp, path)
    except (OSError, ValueError, TypeError, RecursionError):
        # A read-only device or a full disk must never stop a race.
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def name_key(title: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", title).casefold() if c.isalnum())


@lru_cache(maxsize=2)
def vehicle_index(root: Path) -> tuple[dict, dict]:
    """Canonical titles win. Never assert ownership from an ambiguous search token."""
    rows = read_json(root / "generated/vehicle_catalog.json").get("vehicles") or []
    cars = {v["id"]: v for v in rows if isinstance(v, dict) and v.get("id") and v.get("title")}
    titles = {name_key(v["title"]): vid for vid, v in cars.items()}
    aliases, planned = {}, {}
    sources = root / "sources"
    nicknames = read_json(sources / "vehicle_cn_nicknames.json")
    planner = read_json(sources / "planner_names.json")
    for vid, car in cars.items():
        for index, names in ((planned, planner.get(car["title"], [])),
                             (aliases, nicknames.get(vid, {}).get("aliases", []))):
            for name in names:
                key = name_key(name)
                if index.setdefault(key, vid) != vid:
                    index[key] = None
    aliases.update(planned)
    for alias, title in read_json(sources / "vehicle_name_aliases.json").items():
        if vid := titles.get(name_key(title)):
            aliases[name_key(alias)] = vid
    return cars, {**aliases, **titles}


def vehicle_data_root() -> Path:
    # Chaquopy code lives under files/, separately from the extracted read-only bundle.
    here = Path(__file__).resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parents[2] / "data"
    for parent in here.parents:
        if parent.name == "files":
            bundle = parent.parent / "no_backup/ma9_bundle/data"
            if bundle.is_dir():
                return bundle
    return here.parents[3] / "data"


def lookup_vehicle(vehicle_id: str, title: str) -> tuple[str, dict]:
    try:
        cars, index = vehicle_index(vehicle_data_root())
        vid = vehicle_id or index.get(name_key(title)) or ""
        return vid, cars.get(vid, {})
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError):
        return vehicle_id, {}
