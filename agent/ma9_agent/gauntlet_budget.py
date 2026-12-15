"""Local acceptance budget. A pending debit can never be retried."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path

from .gauntlet_guard import Halt


def active():
    now = datetime.now(timezone(timedelta(hours=9)))
    return "202612130000" <= now.strftime("%Y%m%d%H%M") < "202612140029"


def game_day():
    # CN duel counter resets at 09:00 JST (08:00 China).
    return (datetime.now(timezone(timedelta(hours=9))) - timedelta(hours=9)).strftime("%Y%m%d")


def season_buffer():
    now = datetime.now(timezone(timedelta(hours=9)))
    return "202612140029" <= now.strftime("%Y%m%d%H%M") < "202612140045"


class Budget:
    def __init__(self, root):
        self.folder = Path(root) / "gauntlet-20261213"

    def refresh_count(self, day, gloves):
        # A completed challenge awards at least one glove, even on defeat.
        # A ticket refill or process restart does not replenish this allowance.
        self.used("coin")
        if game_day() != day or type(gloves) is not int or not 0 <= gloves < 22:
            raise Halt("refresh_progress_unverified")
        base = self.folder.parent / "gauntlet-refresh"
        paths = sorted(base.glob("*/*/coin-*.json"))
        used = 0
        for path in paths:
            receipt = path.with_suffix(".verified")
            if not receipt.is_file():
                raise Halt("coin_pending_review")
            before = json.loads(path.read_bytes())
            after = json.loads(receipt.read_bytes())
            if after["blue"] != before["blue"] or after["coins"] != before["coins"] - before["price"]:
                raise Halt("coin_receipt_mismatch")
            if path.parent == base / day / str(gloves):
                used += 1
                if path.name != f"coin-{used}.json":
                    raise Halt("coin_receipt_gap")
        return used

    def reserve_refresh(self, day, gloves, used, price, sample):
        if (self.refresh_count(day, gloves) != used or used >= 5 or season_buffer()
                or type(price) is not int or not 0 < price <= 200000
                or sample.blue is None or sample.coins is None or sample.coins < price):
            raise Halt("refresh_budget_or_balance")
        folder = self.folder.parent / "gauntlet-refresh" / day / str(gloves)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"coin-{used+1}.json"
        self.write(path, dict(price=price, blue=sample.blue, coins=sample.coins))
        return path

    def daily_count(self):
        folder = self.folder.parent / "gauntlet-tickets" / game_day()
        entries = sorted(folder.glob("blue-*.json"))
        for i, path in enumerate(entries, 1):
            if path.name != f"blue-{i}.json" or not path.with_suffix(".verified").is_file():
                raise Halt("daily_ticket_pending_review")
            before = json.loads(path.read_bytes())
            after = json.loads(path.with_suffix(".verified").read_bytes())
            if (after["blue"] != before["blue"] - before["price"]
                    or after["coins"] != before["coins"] or after["tickets"] != before["tickets"]+1):
                raise Halt("daily_receipt_mismatch")
        return len(entries)

    def daily_reserve(self, sample, tickets, day, price=40, expected_count=None):
        used = self.daily_count()
        if (game_day() != day or season_buffer() or used >= 5 or tickets != 0
                or (expected_count is not None and used != expected_count)
                or type(price) is not int or not 0 < price <= 100
                or sample.blue is None or sample.blue < price or sample.coins is None):
            raise Halt("daily_ticket_limit_or_balance")
        folder = self.folder.parent / "gauntlet-tickets" / day
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"blue-{used+1}.json"
        self.write(path, dict(blue=sample.blue, coins=sample.coins, tickets=tickets, price=price, quantity=1))
        return path

    def _prefix(self, kind):
        if kind != "coin":
            return kind
        # Preserve pre-reset debits, and never bypass a pending charge.
        for path in self.folder.glob("coin-[0-9]*.json"):
            receipt = path.with_suffix(".verified")
            if not receipt.exists() or not receipt.read_bytes():
                raise Halt("coin_pending_review")
        return "coin_reset"

    def used(self, kind):
        prefix = self._prefix(kind)
        for n in range(1, (10 if kind == "coin" else 1) + 1):
            path = self.folder / f"{prefix}-{n}.json"
            if not path.exists():
                return n - 1
            receipt = path.with_suffix(".verified")
            if not receipt.exists() or not receipt.read_bytes():
                raise Halt(kind + "_pending_review")
        return n

    def reserve(self, kind, price, sample, quantity=1):
        if not active():
            raise Halt("acceptance_expired")
        if (type(price) is not int or price <= 0 or sample.blue is None or sample.coins is None
                or kind not in ("coin", "ticket") or
                price > (min(200_000, sample.coins) if kind == "coin" else sample.blue)):
            raise Halt("invalid_debit")
        self.folder.mkdir(parents=True, exist_ok=True)
        n = self.used(kind) + 1
        if n > (10 if kind == "coin" else 1):
            raise Halt(kind + "_budget_exhausted")
        path = self.folder / f"{self._prefix(kind)}-{n}.json"
        self.write(path, dict(price=price, quantity=quantity, blue=sample.blue, coins=sample.coins))
        return path

    @staticmethod
    def write(path, data):
        with path.open("x", encoding="utf8") as file:
            json.dump(dict(time=datetime.now().isoformat(), **data), file)
            file.flush()
            os.fsync(file.fileno())

    def verify(self, path, sample):
        self.write(path.with_suffix(".verified"), dict(blue=sample.blue, coins=sample.coins))
