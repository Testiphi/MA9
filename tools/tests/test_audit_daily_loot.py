"""Synthetic, offline checks for the two hosts' common loot journal."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools.audit_daily_loot import audit


def race(n):
    events = [
        ("cycle_start", dict(round=n)),
        ("ready", dict(car="ktm", fuel=6)),
        ("tap", dict(action="start zero tickets")),
        ("loading_map", dict(city="地图",track="路线",source="loading_ocr",conflict=False)),
        ("drive", dict(status="finished_race",track="地图/路线",planned=14,actions=14,missed=0)),
        ("time", dict(seconds=23.218)),
        ("settlement_currency_recheck", {}),
        ("hub_confirmed", dict(reads=2)),
        ("tape", dict(tape_id=f"loot{n}",settled=True)),
        ("payout", dict(amount=4200)),
        ("settled", dict(car="ktm",round=n,coins=4200*n,race_time="00:23.218",cycle_elapsed_s=73.1)),
    ]
    return [dict(event=key,elapsed=(n-1)*75+i,**fields) for i,(key,fields) in enumerate(events)]


def receipt(names, n=2):
    return dict(task_id="daily_loot",ok=True,status="completed",report=dict(
        mode="race",sessions=names,rounds_requested=2,rounds_settled=n,race_in_flight=False,
        coins_earned=n*4200,balance_before=[200,9000],balance_after=[200,9000+n*4200]))


def write(folder, rows):
    folder.mkdir(exist_ok=True,parents=True)
    (folder/"events.jsonl").write_bytes(b"".join(
        json.dumps(r, ensure_ascii=False).encode("utf8")+b"\n" for r in rows))


class LootAuditTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)/"race-a"
        self.next = Path(tmp.name)/"race-b"

    def test_offline_changes_cannot_cover_an_online_shortfall(self):
        write(self.folder, race(1))
        write(self.next, race(2))
        host = receipt(["race-a", "race-b"])
        report = host["report"]
        report.update(conflict_detections=1, balance_after=[40, 5200],
                      wallet_breaks=[dict(settled=1, previous=[200, 13200], baseline=[40, 1000])],
                      wallet_rebases=[dict(wallet=[40, 1000], offline_seconds=1800)])
        result = audit([self.folder, self.next], host=host)
        self.assertTrue(result["verified"], result["errors"])
        self.assertEqual(result["wallet_delta"], [0, 8400])
        report["balance_after"][0] -= 1
        self.assertFalse(audit([self.folder, self.next], host=host)["verified"])
        report["balance_after"] = [40, 99999]
        report["wallet_breaks"][0]["previous"][1] -= 1
        self.assertFalse(audit([self.folder, self.next], host=host)["verified"])

    def test_two_sessions_reconnect_once_and_wallet(self):
        write(self.folder,race(1))
        write(self.next,race(2))
        host = receipt(["race-a","race-b"])
        result = audit([self.folder,self.next],host=host)
        self.assertTrue(result["verified"],result["errors"])
        self.assertEqual(result["actions"],28)
        self.assertEqual(result["currency_rechecks"],2)
        self.assertEqual(result["wallet_delta"],[0,8400])
        self.assertEqual(result["routes"],{"地图/路线":2})
        self.assertFalse(audit([self.next,self.folder],host=host)["verified"])
        self.assertFalse(audit([self.folder,self.folder],expected=2)["verified"])
        for name,value in (("rounds_settled",1),("balance_before",[201,9000]),
                           ("balance_after",[200,17000]),("coins_earned",4200),("race_in_flight",True)):
            bad = receipt(["race-a","race-b"])
            bad["report"][name] = value
            self.assertFalse(audit([self.folder,self.next],host=bad)["verified"])

    def test_loading_observation_and_action_order_are_required(self):
        for event,field,value in (
            ("ready","fuel",0),("tap","action","start"),("loading_map","source","schedule"),
            ("loading_map","conflict",True),("drive","track","地图/另一条"),
            ("drive","status","unverified"),("time","seconds",25),
            ("hub_confirmed","reads",1),("tape","settled",False),("tape","tape_id","loot1"),
            ("payout","amount",4400),("settled","round",1),("settled","coins",0),
        ):
            r = race(2)
            next(v for v in r if v["event"] == event)[field] = value
            write(self.folder, race(1)+r)
            self.assertFalse(audit([self.folder],expected=2)["verified"], (event,field,value))
        r = race(1)
        r[3],r[4] = r[4],r[3]
        write(self.folder, r)
        self.assertFalse(audit([self.folder],expected=1)["verified"])

    def test_partial_last_line_and_start_do_not_count_as_a_result(self):
        write(self.folder,race(1)+race(2)[:4])
        with (self.folder/"events.jsonl").open("ab") as f:
            f.write(b'{"event":"drive"')
        result = audit([self.folder])
        self.assertEqual((result["settled"],result["starts"],result["coins"]),(1,2,4200))
        self.assertTrue(result["partial"] and result["in_flight"])
        self.assertTrue(result["consistent"])
        self.assertFalse(result["verified"])
        self.assertFalse(audit([self.folder],expected=1)["verified"])

    def test_preview_and_empty_folder_do_not_verify_a_race(self):
        write(self.folder,race(1)[:2])
        self.assertFalse(audit([self.folder],expected=1)["verified"])
        self.assertFalse(audit([],expected=1)["verified"])
        self.assertFalse(audit([self.folder],host=receipt(["race-a"],0))["verified"])
