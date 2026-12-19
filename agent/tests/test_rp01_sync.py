"""Offline RP-01 tests. All writable fixtures live under MA9/build."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/"agent"))
from tools import sync_mea_strategy as sync, mea_sync_transaction as tx
from tools.mea_sync_audit import compare_entries
from tools.import_duel_selection_data import build as legacy
from ma9_agent.mea_strategy import MEAStrategyPlanner
from ma9_agent.duel_selection import load_reference, plan_attack


def write(path, data):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(data if isinstance(data,bytes) else tx.encode(data))


def tree(path):
    return {str(p.relative_to(path)): tx.digest(p.read_bytes()) if p.is_file() else None
            for p in path.rglob("*")}


class SyncTests(unittest.TestCase):
    def setUp(self):
        (ROOT/"build").mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=ROOT/"build")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root,self.up = self.base/"MA9",self.base/"upstream"
        self.csv = self.up/"数据源"/Path(tx.CSV).name
        self.cars = self.up/"repo/cars.json"
        self.scores = self.up/"repo/gauntlet_data.json"
        raw = ("title,class,league,score,stars_symbol,max_speed,acceleration,handling,nitro\n" +
               "".join(f"Car {i},S,传奇,4000,★★★★★★,400,80,60,65\n" for i in range(5))).encode()
        vehicles = [dict(title=f"Car {i}",id=sync.vehicle_id(f"Car {i}"),
                         league="精英" if i==0 else "传奇", **{"class":"S"}) for i in range(5)]
        catalog = dict(schema_version=1,source=Path(tx.CSV).name,vehicles=vehicles)
        self.car_doc = dict(cars=[dict(title=r["title"],nickname=f"n{i}",score=4000,max_speed=400,
                                        acceleration=80,handling=60,nitro=65,zones=list(sync.ZONES),
                                        star_rule=dict(min=1,max=6,default=6),**{"class":"S"})
                                  for i,r in enumerate(vehicles)],
                             _nickname_map={f"n{i}":r["title"] for i,r in enumerate(vehicles)})
        self.doc = dict(_version=2,tracks=[])
        for i in range(5):
            name = f"n{i}"
            car = dict(name=name, stars=5)
            normal = dict(cars=[car],time=30.11)
            special = dict(cars=[dict(name=name,stars=6,oc=True)],time=29.1,sc=True,sc_type="跳图")
            zone = {"理论":[normal,special],"高手":[deepcopy(normal)],"普通":[dict(cars=[car])],
                    "自动":[dict(cars=[dict(name=f"n{j}")]) for j in (i,i,(i+1)%5)]}
            self.doc["tracks"].append(dict(大地图="城",小地图=str(i),has_special_route=True,
                                           special_route_note="跳图",五区=deepcopy(zone),四区=deepcopy(zone)))
        strategy,auto,_ = sync.convert(tx.encode(self.car_doc),tx.encode(self.doc),catalog)
        for key, value in zip(tx.LOCAL,[raw,catalog,strategy,auto,{"Car 0":"精英"}]):
            write(self.root/key,value)
        self.doc["tracks"][0]["五区"]["高手"][0]["time"] = 29.9
        write(self.csv,raw)
        write(self.cars,self.car_doc)
        write(self.scores,self.doc)

    def run_check(self, error=None):
        before = tree(self.base)
        try:
            if error:
                with self.assertRaisesRegex((ValueError,KeyError,OSError),error):
                    sync.prepare(self.root,self.up)
            else:
                return sync.prepare(self.root,self.up)
        finally:
            self.assertEqual(before,tree(self.base))

    def apply(self, token):
        return tx.publish(self.root,self.up,False,token,sync.prepare)

    def test_preflight_and_consumers(self):
        report,out = self.run_check()
        self.assertEqual(report["comparison"]["operations"],{"time":1,"changed":1})
        self.assertEqual(report["comparison"]["auto"]["unique_per_group_total"],20)
        self.assertEqual(report["comparison"]["auto"]["entries"],30)
        for k,v in out.items():
            write(self.base/"candidate"/k,v)
        planner = MEAStrategyPlanner.from_file(self.base/"candidate"/tx.STRATEGY)
        ref = load_reference(self.base/"candidate"/tx.AUTO)
        catalog = json.loads(out[tx.CATALOG])
        self.assertEqual(catalog["vehicles"][0]["league"],"精英")
        self.assertEqual(legacy(self.up/"repo",catalog)[0]["tracks"],ref["tracks"])
        tracks = list(planner.tracks_by_pair)
        ids = set(planner.cars_by_id)
        self.assertTrue(plan_attack(tracks,"五区",ids,ref,catalog)["complete"])
        for tier in sync.TIERS:
            plan = planner.plan_lineup(tracks,"五区",ids,tier=tier)
            self.assertEqual(len(set(r["vehicle_id"] for r in plan["plans"][0]["slots"])),5)
        self.assertTrue(planner.plan_td_auto_first(tracks,"五区",ids)["plans"])
        entry = planner.tracks_by_pair[tracks[0]]["zones"]["五区"]["理论"][1]
        self.assertEqual((entry["sc_type"],entry["stars"],entry["oc"]),("跳图",6,True))

    def test_extensions(self):
        for i in range(22):
            self.car_doc["cars"].append(dict(title=f"Extension {i}",score=5100,max_speed=420,
                                             acceleration=83,handling=43,nitro=40,**{"class":"S"}))
        write(self.cars,self.car_doc)
        r,o = self.run_check()
        self.assertEqual(len(r["strategy"]["excluded"]),22)
        self.assertEqual(len(json.loads(o[tx.STRATEGY])["cars"]),5)
        self.doc["tracks"][0]["五区"]["自动"][0]["cars"][0]["name"]="Extension 0"
        write(self.scores,self.doc)
        self.run_check("referenced car missing")
        self.car_doc["cars"][-1].update(zones=["五区"],star_rule=dict(min=1),nickname="ex")
        write(self.cars,self.car_doc)
        write(self.scores,json.loads((self.scores).read_bytes()) | {"tracks":self.doc["tracks"][1:]})
        self.run_check("zoned car missing")

    def install_prior_extension(self, **fields):
        prior = deepcopy(self.car_doc)
        extension = dict(title="Outside CN", score=4455, max_speed=393, acceleration=85,
                         handling=61, nitro=76, **{"class": "S"})
        prior["cars"].append({**extension, **fields})
        catalog = json.loads((self.root / tx.CATALOG).read_bytes())
        v2, v1, _ = sync.convert(tx.encode(prior), tx.encode(self.doc), catalog)
        write(self.root / tx.STRATEGY, v2)
        write(self.root / tx.AUTO, v1)
        return {"cars.json": prior, "gauntlet_data.json": deepcopy(self.doc)}

    def test_only_proven_previous_exclusions_can_disappear_from_source(self):
        prior = self.install_prior_extension()
        self.car_doc["cars"][3]["score"] = 4201
        write(self.cars, self.car_doc)
        with patch.object(sync, "provenance", side_effect=lambda repo, name, *_: ({}, prior[name])):
            report, out = self.run_check()
            catalog = report["catalog"]
            self.assertEqual(catalog["removed"], [])
            self.assertEqual(catalog["upstream_removed"], ["Outside CN"])
            self.assertEqual(catalog["withdrawn_exclusions"], [
                dict(title="Outside CN", zones=[], references=0, aliases=[],
                     reason="not_in_cn_csv_unzoned_unreferenced")])
            self.assertEqual(report["car_changes"], {"Car 3": {"score": [4000, 4201]}})
            for name in (tx.CSV, tx.CATALOG, tx.AUTO):
                self.assertEqual(out[name], (self.root / name).read_bytes())
            result = self.apply(report["approval_sha256"])
            self.assertEqual(result["sha256"], report["after"])
            self.assertEqual(tx.restore(self.root, result["id"])["sha256"], report["before"])

    def test_withdrawal_rejects_missing_incompatible_or_referenced_history(self):
        prior = self.install_prior_extension()
        with patch.object(sync, "provenance", side_effect=lambda repo, name, *_: ({}, prior[name])):
            with patch.dict(prior, {"gauntlet_data.json": None}):
                self.run_check("both historical inputs")
            broken = deepcopy(prior["gauntlet_data.json"])
            broken["tracks"][0]["五区"]["高手"][0]["time"] = 25.1
            with patch.dict(prior, {"gauntlet_data.json": broken}):
                self.run_check("does not reproduce installed")
            broken["tracks"][0]["五区"]["高手"][0]["cars"][0]["name"] = "Outside CN"
            with patch.dict(prior, {"gauntlet_data.json": broken}):
                self.run_check("referenced car missing")
            with patch.dict(prior["cars.json"]["cars"][-1],
                            dict(nickname="external", zones=["四区"], star_rule=dict(min=1))):
                self.run_check("zoned car missing")
            # A case-only rename of an actual CN car cannot be treated as a withdrawal.
            self.car_doc["cars"][0]["title"] = "CAR 0"
            write(self.cars, self.car_doc)
            self.run_check("upstream deleted vehicles")

    def test_withdrawal_cannot_hide_alias_id_star_rule_or_renamed_extension(self):
        for fields in (dict(nickname="external"), dict(vehicle_id="user-id"), dict(star_rule=dict(min=1))):
            prior = self.install_prior_extension(**fields)
            with self.subTest(fields=fields), patch.object(sync, "provenance",
                    side_effect=lambda repo, name, *_: ({}, prior[name])):
                self.run_check("upstream deleted vehicles")
        prior = self.install_prior_extension()
        self.car_doc["cars"].append(dict(prior["cars.json"]["cars"][-1], title="OUTSIDE CN"))
        write(self.cars, self.car_doc)
        with patch.object(sync, "provenance", side_effect=lambda repo, name, *_: ({}, prior[name])):
            self.run_check("upstream deleted vehicles")

    def test_catalog_format_check_preserves_local_line_endings(self):
        path = self.root / tx.CATALOG
        canonical, _ = sync.build_catalog(sync.csv_rows(self.csv.read_bytes()), json.loads(path.read_bytes()),
                                          json.loads((self.root / tx.OVERRIDES).read_bytes()))
        for blob, formatting in ((tx.encode(canonical).replace(b"\n", b"\r\n"), False),
                                 (json.dumps(canonical).encode(), True)):
            write(path, blob)
            report, output = self.run_check()
            self.assertIs(report["catalog"]["catalog_format_only"], formatting)
            self.assertEqual(output[tx.CATALOG], blob)

    def test_invalid_references_and_fields(self):
        for case,error in [("unknown","unknown reference"),("multi","single car"),
                           ("time","invalid time"),("tier","missing or extra tier"),
                           ("oc","conflicting oc"),("route","sc_type"),("star","stars")]:
            data=deepcopy(self.doc)
            z=data["tracks"][0]["五区"]
            e=z["理论"][0]
            if case=="unknown": e["cars"][0]["name"]="not a car"
            if case=="multi": e["cars"]*=2
            if case=="time": del e["time"]
            if case=="tier": del z["普通"]
            if case=="oc": e["cars"][0]["oc"]="false"
            if case=="route": del z["理论"][1]["sc_type"]
            if case=="star": e["stars"]=4
            write(self.scores,data)
            self.run_check(error)

    def test_duplicate_and_conflicting_mappings(self):
        for what in ("title","nickname","alias"):
            c=deepcopy(self.car_doc)
            if what=="title": c["cars"].append(c["cars"][0])
            if what=="nickname": c["cars"][1]["nickname"]="n0"
            if what=="alias": c["_nickname_map"]["n1"]="Car 2"
            write(self.cars,c)
            self.run_check("duplicate|ambiguous")
        write(self.cars,b'{"cars":[],"cars":[]}')
        self.run_check("duplicate JSON key")

    def test_missing_files(self):
        for f in (self.csv,self.cars,self.scores,*(self.root/k for k in tx.LOCAL)):
            data=f.read_bytes()
            f.unlink()
            self.run_check(".*")
            write(f,data)

    def test_deleted_duplicate_id_and_auto_order(self):
        raw=self.csv.read_bytes()
        write(self.csv,raw+raw.splitlines(keepends=True)[1])
        self.run_check("duplicate CSV")
        write(self.csv,b"".join(raw.splitlines(keepends=True)[:-1]))
        self.run_check("drop existing")
        write(self.csv,raw)
        old=json.loads((self.root/tx.CATALOG).read_bytes())
        write(self.root/tx.CATALOG,dict(old,vehicles=[dict(old["vehicles"][0],id="bad"),*old["vehicles"][1:]]))
        self.run_check("stable ID")
        write(self.root/tx.CATALOG,old)
        auto=json.loads((self.root/tx.AUTO).read_bytes())
        auto["tracks"][1]["zones"]["四区"].reverse()
        write(self.root/tx.AUTO,auto)
        self.run_check("first-occurrence order")

    def test_stale_digest(self):
        for f in (self.csv,self.cars,self.scores,self.root/tx.OVERRIDES,self.root/tx.AUTO):
            report,_=self.run_check()
            raw=f.read_bytes()
            write(f,raw+b"\n")
            before=tree(self.base)
            with self.assertRaisesRegex(ValueError,"digest changed"):
                self.apply(report["approval_sha256"])
            self.assertEqual(tree(self.base),before)
            write(f,raw)

    def test_apply_and_restore(self):
        write(self.csv,self.csv.read_bytes().replace(b"4000",b"4100"))
        before=tx.snapshot(self.root)
        r,out=self.run_check()
        result=self.apply(r["approval_sha256"])
        self.assertEqual(tx.snapshot(self.root),{**before,**out})
        saved=(self.root/tx.OVERRIDES).read_bytes()
        write(self.root/tx.OVERRIDES,saved+b" ")
        with self.assertRaisesRegex(ValueError,"later edits"):
            tx.restore(self.root,result["id"])
        write(self.root/tx.OVERRIDES,saved)
        tx.restore(self.root,result["id"])
        self.assertEqual(tx.snapshot(self.root),before)

    def test_failure_and_recovery(self):
        write(self.csv,self.csv.read_bytes().replace("传奇".encode(),"宗师".encode()))
        before=tx.snapshot(self.root)
        r,_=self.run_check()
        replace=tx.replace
        for persistent in (False,True):
            def fail(path,blob):
                if path == self.root/tx.AUTO or (persistent and path==self.root/tx.STRATEGY and blob==before[tx.STRATEGY]):
                    raise OSError("injected I/O failure")
                replace(path,blob)
            with patch.object(tx,"replace",fail),self.assertRaisesRegex(OSError,"injected"):
                self.apply(r["approval_sha256"])
            journal=self.root/tx.STORE/"pending"
            if persistent:
                self.assertTrue(journal.exists())
                tx.restore(self.root,journal.read_text(),recover=True)
            self.assertFalse(journal.exists())
            self.assertEqual(tx.snapshot(self.root),before)

    def test_diff_preserves_duplicate_and_order(self):
        e = dict(name="A",vehicle_id="a",time=11,stars=4,oc=False)
        b = dict(e,name="B",vehicle_id="b")
        c = dict(e,stars=5,oc=True,sc=True,sc_type="跳图")
        ops=compare_entries([e,b,e],[b,c,e])
        self.assertEqual({o["kind"] for o in ops},{"changed","reordered"})
        self.assertEqual(next(o["fields"] for o in ops if o["kind"]=="changed"),["stars","oc","sc","sc_type"])
        self.assertEqual(compare_entries([e],[dict(e,time=11.0,sc=False)]),[])

    def test_changed_during_staging(self):
        before=tx.snapshot(self.root)
        report,_=self.run_check()
        count=0

        def changing(*args):
            nonlocal count
            count+=1
            if count==2:
                write(self.scores,self.scores.read_bytes()+b"\n")
            return sync.prepare(*args)
        with self.assertRaisesRegex(ValueError,"changed during staging"):
            tx.publish(self.root,self.up,False,report["approval_sha256"],changing)
        self.assertEqual(tx.snapshot(self.root),before)
        self.assertFalse((self.root/tx.STORE/"pending").exists())

    def test_corrupt_backup(self):
        r,_=self.run_check()
        result=self.apply(r["approval_sha256"])
        before=tx.snapshot(self.root)
        write(self.root/tx.STORE/result["id"]/Path(tx.STRATEGY).name,b"damaged")
        with self.assertRaisesRegex(ValueError,"backup checksum"):
            tx.restore(self.root,result["id"])
        self.assertEqual(tx.snapshot(self.root),before)

    def test_reject_foreign_version_and_bad_stats(self):
        write(self.scores,dict(self.doc,server="global"))
        self.run_check("server")
        write(self.scores,self.doc)
        for key,value in [("vehicle_id","car_changed"),("score",False),("handling",None)]:
            cars=deepcopy(self.car_doc)
            cars["cars"][0][key]=value
            write(self.cars,cars)
            self.run_check("stable ID|invalid")

    def test_csv_policy_and_ignored_extension_alias(self):
        self.csv.unlink()
        report,out=sync.prepare(self.root,self.up,True)
        self.assertTrue(report["skip_csv"])
        self.assertEqual(out[tx.CSV],(self.root/tx.CSV).read_bytes())
        self.car_doc["_nickname_map"]["old"]="not listed"
        write(self.cars,self.car_doc)
        with self.assertRaisesRegex(ValueError,"unknown alias target"):
            sync.prepare(self.root,self.up,True)
