"""Write-ahead records for one Android Gauntlet run."""
from __future__ import annotations

import json
import os
import time

from .engine.ledger import ACCEPTED, BOOKED, FINISHED, PRESSED, Receipt, StartLedger
from .gauntlet_guard import Halt, require_clear


def wallet(sample):
    values = (sample.blue, sample.coins)
    if any(type(value) is not int or value < 0 for value in values):
        raise Halt("未确认蓝币和金币余额")
    return values


def verify_visible_wallet(sample, previous, *, same=False):
    for before, after in zip(previous, (sample.blue, sample.coins)):
        if after is not None and (after < before or (same and after != before)):
            raise Halt("擂台余额发生未确认的变化")


class PriorGauntletStart(Halt):
    """A stored start still needs manual inspection in the game."""


class MobileGauntletLedger:
    def __init__(self, root, session_dir, limit, *, kind="ranked"):
        self.session = session_dir.name
        self.path = session_dir / "races.jsonl"
        self.starts = StartLedger(root / "gauntlet-mobile-starts.jsonl", time.time)
        if self.starts.current is not None:
            raise PriorGauntletStart("上次擂台扣券或开赛尚未结算，请核对游戏内的进度")
        self.kind = kind
        self.limit = limit
        self.permit = None
        self.pending_race = None
        self.tickets = None
        self.initial_wallet = self.last_wallet = None
        self.debit = None
        self.results = []
        self.settled = []
        self.debits = []

    def write(self, event, **facts):
        with self.path.open("a", encoding="utf-8") as out:
            out.write(json.dumps(dict(event=event, challenge=len(self.settled)+1, **facts),
                                 ensure_ascii=False) + "\n")
            out.flush()
            os.fsync(out.fileno())

    def check_wallet(self, sample, *, same=False):
        if self.kind == "qualification":
            current = (sample.blue, sample.coins)
            if self.initial_wallet is None:
                self.initial_wallet = current
            self.last_wallet = current
            return current
        current = wallet(sample)
        if self.last_wallet is not None and (
            (same and current != self.last_wallet)
            or any(after < before for before, after in zip(self.last_wallet, current))
        ):
            raise Halt("擂台余额发生未确认的变化")
        if self.last_wallet is None:
            self.initial_wallet = self.last_wallet = current
        return current

    def reserve(self, sample, *, tickets=None):
        if self.permit is not None or len(self.settled) >= self.limit:
            raise Halt("本轮擂台尚未结算或已达到场次上限")
        if self.kind == "ranked" and (type(tickets) is not int or not 1 <= tickets <= 5
                                      or self.tickets not in (None, tickets)):
            raise Halt("对决券数量与上一轮核对结果不一致")
        balance = self.check_wallet(sample, same=True)
        self.permit = self.starts.reserve(self.kind, before=balance, session=self.session,
                                          tickets=tickets, challenge=len(self.settled)+1)
        self.write("challenge_reserved", tickets=tickets, balance=balance, kind=self.kind)
        self.starts.arm(self.permit)

    def confirm_debit(self, sample, before, after):
        if (not self.permit or self.debit is not None or type(before) is not int or before != after+1
                or self.permit.entry.facts["tickets"] != before):
            raise Halt("未确认恰好扣除一张已有对决券")
        self.check_wallet(sample, same=True)
        self.starts.advance(PRESSED, delivered=True)
        self.starts.advance(ACCEPTED, ticket_debit=[before, after])
        self.write("ticket_debit", before=before, after=after, balance=self.last_wallet)
        self.debit = [before, after]
        self.debits.append(self.debit)

    def arm_race(self, slot, tracks):
        if (self.permit is None or self.pending_race is not None or slot != len(self.results)+1
                or type(slot) is not int or not 1 <= slot <= 5 or len(tracks) != 5
                or (self.kind == "ranked" and self.debit is None)):
            raise Halt("未确认擂台下一场及对应赛道")
        self.write("race_armed", slot=slot, track=tracks[slot-1], ticket_debit=self.debit)
        self.pending_race = slot

    def race_result(self, slot, receipt, screen):
        if self.pending_race != slot or not receipt:
            raise Halt("未确认擂台单场结算")
        if self.kind == "qualification" and self.starts.current.phase != ACCEPTED:
            self.starts.advance(PRESSED, delivered=True)
            self.starts.advance(ACCEPTED)
        self.write("race_verified", slot=slot, receipt=receipt, screen=screen)
        self.results.append(dict(slot=slot, **receipt))
        self.pending_race = None

    def close(self, sample, screen, *, preserve_qualification=False):
        if self.permit is None or self.pending_race is not None or len(self.results) != 5:
            raise Halt("擂台结算记录不全")
        require_clear(sample, allow_close_x=False)
        current = self.check_wallet(sample, same=preserve_qualification)
        entry = self.starts.advance(FINISHED, terminal_screen=screen)
        closed = self.starts.settle(Receipt(self.kind, self.session, entry.id, 0, current,
                                           (self.session, len(self.settled)+1, screen)))
        if closed.phase != BOOKED:
            raise Halt("擂台结算与账本记录不一致")
        self.write("challenge_settled", screen=screen, balance=current, ticket_debit=self.debit,
                   results=self.results)
        self.settled.append(dict(screen=screen, balance=current, ticket_debit=self.debit,
                                 results=self.results))
        self.tickets = self.debit[1] if self.debit else None
        self.last_wallet = current
        self.permit = self.pending_race = self.debit = None
        self.results = []
