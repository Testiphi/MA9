from datetime import date
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.gauntlet_trial import PROFILE, TIMINGS, NITRO, trial_profile, trial_strategy, fingerprint
from ma9_agent.gauntlet_runtime_hooks import _verified_trial_models, TDRaceHookState


class CombinedTrialTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "config").mkdir()
        self.cfg = trial_profile()
        self.cfg["day"] = date.today().isoformat()
        self.write()
        self.catalogs = {}
        for mode, name in (("arena", "gauntlet"), ("multiplayer", "all_261")):
            path = ROOT / f"data/generated/{name}_strategies_v2.json"
            tracks = json.loads(path.read_bytes())["tracks"]
            self.catalogs[mode] = {d.get("event_id"): d for c in tracks.values() for d in c.values()}

    def write(self):
        (self.root / "config" / PROFILE).write_text(json.dumps(self.cfg), encoding="utf8")

    def test_all_variants_are_isolated(self):
        self.assertEqual(len(self.cfg["multiplayer"]), 8)
        self.assertEqual(len(self.cfg["arena"]), 6)
        for mode, catalog in self.catalogs.items():
            mp = mode == "multiplayer"
            choices = list(self.cfg[mode].items()) + [
                (k,v) for k,v in self.cfg["alternatives"].items() if k in self.cfg[mode]]
            for event,key in choices:
                self.cfg[mode][event] = key
                self.write()
                doc = catalog[int(event)]
                original = fingerprint(doc)
                evidence = {}
                if key in NITRO:
                    self.assertIs(trial_strategy(self.root, doc, {}, arena_model="OTHER"), doc)
                kwargs = {"multiplayer_model": ""} if mp else {"arena_model": NITRO[key][-1] if key in NITRO else None}
                trial = trial_strategy(self.root, doc, evidence, **kwargs)
                # Live strategies evolve independently of the pinned trial profile.
                from ma9_agent.gauntlet_trial import WINDOWS
                pin = (TIMINGS | NITRO | WINDOWS)[key][1]
                if original != pin:
                    self.assertIs(trial, doc)
                    self.assertEqual(evidence, {})
                    continue
                self.assertEqual(evidence["trial"], key)
                self.assertEqual(original, fingerprint(doc))
                self.assertEqual(trial["status"], "scouted")
                self.assertEqual([a for a in doc["actions"] if a["id"] != key],
                                 [a for a in trial["actions"] if a["id"] != key])
                if key in TIMINGS:
                    self.assertEqual(next((a["progress_gte"] for a in trial["actions"] if a["id"] == key), None),
                                     TIMINGS[key][-1])
                stale = dict(doc, notes=["changed"])
                self.assertIs(trial_strategy(self.root, stale, {}, **kwargs), stale)

    def test_scope_and_expiry(self):
        doc = self.catalogs["multiplayer"][2052]
        self.cfg["arena"]["2052"] = self.cfg["multiplayer"]["2052"]
        self.write()
        self.assertIs(trial_strategy(self.root, doc, {}), doc)
        for cfg in (dict(self.cfg, enabled=False), dict(self.cfg, day="2000-01-01"), {}):
            self.cfg = cfg
            self.write()
            self.assertIs(trial_strategy(self.root, doc, {}, multiplayer_model=""), doc)

    def test_lineup_identity(self):
        rows = [dict(slot=i, track=dict(big="A", small=str(i)), vehicle_id=str(i),
                     status="assigned") for i in range(1,6)]
        rows[1].update(vehicle_id="car_3e780fbcb818eaa2", status="already_verified")
        identity = [(i, f"A/{i}") for i in range(1,6)]
        state = TDRaceHookState()
        state.trial_models = _verified_trial_models(rows, identity)
        self.assertEqual(state.trial_models, {2: "PEUGEOT 9X8"})
        state.reset_series()
        self.assertFalse(state.trial_models)
        self.assertFalse(_verified_trial_models(rows[::-1], identity))
        rows[4]["track"]["small"] = "6"
        self.assertFalse(_verified_trial_models(rows, identity))
