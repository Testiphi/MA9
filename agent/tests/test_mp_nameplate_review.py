import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from mp_nameplate_review import replay_nameplate


def frame(fragment, rank="4,461/4,515", brand="ASTON MARTIN"):
    words = [(brand, [173,109,157,23]), (fragment,[172,133,230,28])]
    if rank is None:
        words.extend([("4.",[952,128,24,24]), (",108",[970,123,66,34])])
    else:
        words.append((rank,[850,123,186,35]))
    return [dict(text=t, box=b, confidence=.98) for t,b in words]


class NameplateReview(unittest.TestCase):
    def setUp(self):
        self.title = "ASTON MARTIN VALHALLA CONCEPT CAR"
        self.cat = [(self.title,4515,6)]
        self.strength = {"lit":6,"total":6}

    def test_exact_overlapping_prefix_suffix(self):
        samples = [frame("ALLA CONCEPT CAR"),frame("ONCEPT CAR"),frame("VALHALL")]
        out = replay_nameplate(self.cat,self.title,samples,self.strength)
        self.assertEqual(out["rating"],4461)
        self.assertFalse(out["executable"])
        for label in ("VALHALLA","LEGO "+self.title):
            self.assertIsNone(replay_nameplate(self.cat,label,samples,self.strength))
        self.assertIsNone(replay_nameplate(self.cat,self.title,samples,self.strength,4450))
        for stars in (dict(lit=4,total=6), dict(reason="stars_unverified")):
            self.assertEqual(replay_nameplate(self.cat,self.title,samples,stars), out)

    def test_no_inference_from_truncated_or_conflicting_evidence(self):
        for other in (frame("ALLA CONCEPT CAR"),frame("VALHA"),frame("VALHALL","4,440"),
                      frame("VALHALL", "4,461","ASTON"),frame("VALHALL","/4,515")):
            self.assertIsNone(replay_nameplate(self.cat,self.title,[frame("ALLA CONCEPT CAR"),other],self.strength))

    def test_two_independent_adjacent_split_readings(self):
        samples = [frame("HURACAN E",None,"LAMBORGHINI"),frame("CAN EVO SPYDER",None,"LAMBORGHINI")]
        title = "LAMBORGHINI HURACAN EVO SPYDER"
        cat = [(title,4108,6)]
        out = replay_nameplate(cat,title,samples,self.strength)
        self.assertEqual(out["rating"],4108)
        samples[1][-1]["box"][0] += 16
        self.assertIsNone(replay_nameplate(cat,title,samples,self.strength))
