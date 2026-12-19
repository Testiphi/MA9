"""Evidence for a covered row is separate from an unsuccessful star reading."""
import unittest

import numpy as np

from ma9_agent import garage_stars as stars
from ma9_agent.mp_garage_index import summarize
from test_garage_recorded_labels import saved_frame


_SCAN = "build/g22/scan/MA9-baseline/debug/global_garage_raw_evidence/*/segment-"
_TIMER = ("3/*/frame-007.png", "cacbc0bc9c5cc40cc2cfb550ea0f37a3b91b6a4a40c77899c7df7a104b6388c4")
_READY = ("16/*/frame-005.png", "c2d3b31ba28df1eb5c4da49a09d42966a321d953300b3e09719fb35a34edd93a")


def card(x, y, state="normal"):
    return dict(card=[x, y, 399, 199], owned="owned", clipped={"left": False, "right": False},
                explicit_state=state, explicit_flags=[] if state == "normal" else [state])


class CoverPixelsTest(unittest.TestCase):
    def test_timer_needs_clock_text_and_ribbon(self):
        image = saved_frame(_SCAN + _TIMER[0], _TIMER[1])
        x, y = 751, 441
        sample = card(x, y)
        self.assertEqual(stars.observe_stars(image, sample), (None, "countdown"))
        for left, right in ((4, 28), (31, 65), (66, 101), (101, 133), (156, 200), (0, 200)):
            blank = image.copy()
            blank[y:y+28, x+left:x+right] = (67, 1, 208)
            with self.subTest(region=(left, right)):
                self.assertEqual(stars.observe_stars(blank, sample), (None, None))
        for bad in (dict(owned="unknown"), dict(geometry_uncertain=True), dict(out_of_bounds=True),
                    dict(clipped={"right": True}), dict(clipped=None), dict(conflicts=["class"]),
                    dict(explicit_state="conflict"), dict(card=[x, y, 180, 199])):
            self.assertEqual(stars.observe_stars(image, dict(sample, **bad)), (None, None))

    def test_upgrade_requires_text_and_a_matching_header(self):
        image = saved_frame(_SCAN + _READY[0], _READY[1])
        x, y = 629, 441
        sample = card(x, y, "upgrade_ready")
        self.assertEqual(stars.observe_stars(image, sample), (None, "upgrade_ready"))
        for changed in (card(x, y), dict(sample, explicit_flags=[]), dict(sample, explicit_state="normal")):
            self.assertEqual(stars.observe_stars(image, changed), (None, None))
        blank = image.copy()
        blank[y+2:y+25, x+44:x+129] = (5, 187, 243)
        self.assertEqual(stars.observe_stars(blank, sample), (None, None))
        # Exposing only the first star still cannot justify reading a tier.
        partial = image.copy()
        strip = partial[y+6:y+25, x+6:x+25]
        strip[:] = np.uint8(strip * (1 - stars.STAR[:, :, None]) + stars.STAR[:, :, None] * (18, 239, 255))
        self.assertEqual(stars.observe_stars(partial, sample), (None, None))

    def test_real_red_and_gold_cards_with_exposed_stars(self):
        examples = (
            ("65/*/frame-005.png", "06ccf50004814ffa224faf5c6bd2eb75fe5efd055a60664caa386558b12316ed",
             704, (1, 6)),
            ("66/*/frame-008.png", "fa3134143dda6a4e24bd5bd6ca45b680b14ec2fd4fe8f9a3e2083dbddf848821",
             780, (6, 6)),
            ("1/*/frame-001.png", "945b18cc9d8663db6b5e71691980bde7a7b191a26ac0000751065151cd346750",
             219, (3, 3)),
        )
        for path, digest, x, pair in examples:
            with self.subTest(name=path):
                image = saved_frame(_SCAN + path, digest)
                for state in ("normal", "upgrade_ready"):
                    sample = card(x, 225, state)
                    self.assertEqual(stars.observe_stars(image, sample), (pair, None))
                    self.assertIsNone(stars._banner(image[225:253, x:x+200], sample))


class CoverVoteTest(unittest.TestCase):
    def setUp(self):
        self.sources = [dict(native_job_id=n, scan_id="scan", card=[100, 225, 399, 199]) for n in range(1, 5)]
        self.profile = dict(scan_id="scan", observation_ledger_sha256="checked", vehicles={"car": {}})
        self.verified = dict(profile=self.profile, owned_records=[
            dict(vehicle_id="car", observations=[dict(source=s) for s in self.sources])])

    def item(self, i, kind="countdown", *, score=3100):
        state = "upgrade_ready" if kind == "upgrade_ready" else "normal"
        raw = dict(card(100, 225, state), performance=[score, 3200])
        obs = dict(vehicle_id="car", resolution="two_independent_frame_name_support",
                   source=self.sources[i], raw=raw)
        if isinstance(kind, tuple):
            obs["star_band"] = kind
        elif kind is not None:
            obs["star_occlusion"] = kind
        return obs

    def vote(self, *items):
        row = dict(confirmed=True, id="car", cap=5, top=4400, stock=1780,
                   tier_ranks=(2000, 2500, 3200, 3700, 4400), tierStarHint=5, starCandidate=5)
        summarize([row], self.verified, items)
        return row.get("starCandidate"), row.get("tierStarHint")

    def test_evidence_must_be_positive_consistent_and_bound(self):
        for kind in ("countdown", "upgrade_ready"):
            a, b = self.item(0, kind), self.item(1, kind)
            self.assertEqual(self.vote(a, b), (None, 3))
            for problem in (self.item(2, None), self.item(2, "unknown"), self.item(2, []),
                            self.item(2, "upgrade_ready" if kind == "countdown" else "countdown"),
                            dict(self.item(2, kind), star_band=[0, 6]),
                            dict(self.item(2, kind), star_band=None),
                            dict(b, raw=dict(b["raw"], card=[500, 225, 399, 199])),
                            dict(b, raw=dict(b["raw"], stars=[3, 5])),
                            dict(b, raw=dict(b["raw"], explicit_state="unlockable"))):
                self.assertEqual(self.vote(a, b, problem), (None, None))
            for items in ((a, a), (a, self.item(1, kind, score=3099)), (a, self.item(1, None))):
                self.assertEqual(self.vote(*items), (None, None))
        self.profile.pop("observation_ledger_sha256")
        self.assertEqual(self.vote(self.item(0), self.item(1)), (None, None))

    def test_exposed_frames_always_take_precedence_and_cannot_be_outvoted(self):
        a, b = self.item(0), self.item(1)
        visible = self.item(2, (3, 5))
        self.assertEqual(self.vote(a, b, visible), (None, None))
        self.assertEqual(self.vote(a, b, visible, visible), (None, None))
        self.assertEqual(self.vote(a, b, visible, self.item(3, (3, 5))), (3, None))
        self.assertEqual(self.vote(a, visible, self.item(3, (3, 5)), self.item(1, (4, 5))), (None, None))
        self.assertEqual(self.vote(a, b, self.item(2, (4, 5)), self.item(3, (4, 5))), (None, None))
