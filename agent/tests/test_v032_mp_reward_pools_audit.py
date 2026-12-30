"""Milestone order and card text fixtures independent of the picker aliases."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase

import cv2
import numpy as np

from ma9_agent.mp_reward_options import CatalogPicker, verified_model

ROOT = Path(__file__).resolve().parents[2]
THUMBS = ROOT / "assets/resource/image/ui/rewards"
POOLS = json.loads((ROOT / "data/sources/mp_reward_pools.json").read_bytes())["pools"]
VEHICLES = json.loads((ROOT / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
CATALOG = {v["id"]: v for v in VEHICLES}

# Maker and model lines, in pool order. Include the shortened blueprint labels.
BLUEPRINTS = {
    "bp_bronze": [
        ("HYUNDAI", "IONIQ 5 N"), ("VOLKSWAGEN", "ELECTRIC R"), ("PORSCHE", "911 CARRERA RS 3.8"),
        ("ALFA ROMEO", "GIULIA GTAM"), ("GINETTA", "G60"), ("LAMBORGHINI", "COUNTACH 25TH ANNIVERSARY"),
        ("LOTUS", "EMEYA"), ("BMW", "I8 ROADSTER"), ("PRAGA", "R1"),
    ],
    "bp_silver": [
        ("TVR", "SAGARIS"), ("ARASH", "AF10"), ("BOLWELL", "MK X NAGARI 500"),
        ("NISSAN", "370Z NISMO NEON EDITION"), ("FERRARI", "MONZA SP1"), ("BENTLEY", "MULLINER BACALAR"),
        ("PORSCHE", "911 50 YEARS DESIGN"), ("SALEEN", "S1"), ("DONKERVOORT", "D8 GTO"),
    ],
    "bp_gold": [
        ("DS", "E-TENSE PERFORMANCE"), ("MERCEDES-BENZ", "CLK-GTR"), ("MASERATI", "MC12"),
        ("TOYOTA", "GR SUPRA 2023"), ("PRAGA", "BOHEMA"), ("ACURA", "NSX GT3 EVO"),
        ("PORSCHE", "911 GT3 R RENNSPORT"), ("DODGE", "CHARGER SRT HELLCAT REDEYE"), ("MCLAREN", "GT"),
    ],
    "bp_platinum": [
        ("LAMBORGHINI", "INVENCIBLE"), ("ASTON MARTIN", "DBS SUPERLEGGERA"), ("FERRARI", "ENZO FERRARI"),
        ("BMW", "M4 GT3"), ("MCLAREN", "750S COUPE"), ("FORMULA E", "GEN 2"),
        ("PORSCHE", "CARRERA GT"), ("MCLAREN", "765LT"), ("LAMBORGHINI", "REVENTÓN"),
    ],
    "bp_emerald": [
        ("LAMBORGHINI", "REVUELTO"), ("LAMBORGHINI", "AVENTADOR SVJ ROADSTER"), ("APOLLO", "EVO"),
        ("MCLAREN", "600LT SPIDER"), ("MCLAREN", "SENNA GTR"), ("MCLAREN", "SOLUS GT"), ("PAGANI", "HUAYRA R"),
    ],
    "bp_diamond": [
        ("LAMBORGHINI", "TEMERARIO"), ("PEUGEOT", "9X8"), ("FERRARI", "SF90 XX STRADALE"),
        ("LEXUS", "ELECTRIFIED SPORT"), ("ASTON MARTIN", "DBS GT ZAGATO"), ("NISSAN", "GT-R NEON"),
        ("FORMULA E", "GEN 3 EVO"),
    ],
    "bp_elite": [
        ("SALEEN", "S7 TWIN TURBO"), ("ASTON MARTIN", "VALKYRIE"), ("NIO", "EP9"),
        ("ZENVO", "TS1 GT ANNIVERSARY"), ("MCLAREN", "SENNA"), ("LAMBORGHINI", "COUNTACH LPI 800-4"),
        ("PININFARINA", "BATTISTA"),
    ],
    "bp_master": [
        ("DEUS", "VAYANNE"), ("KOENIGSEGG", "REGERA"), ("BXR", "BAILEY BLADE GT1"),
        ("ASPARK", "OWL"), ("SSC", "ULTIMATE AERO TT"), ("KOENIGSEGG", "GEMERA"),
    ],
    "bp_legend": [
        ("CZINGER", "21C"), ("ZENVO", "AURORA TUR"), ("SSC", "TUATARA"),
        ("RAESR", "TARTARUS"), ("ICONA", "VULCANO SPYDER"), ("KOENIGSEGG", "AGERA RS"),
    ],
}
DECALS = [
    ("car_b4dee8fac1ff50af", "TECHRULES", "AT96"),
    ("car_55b5313f37e42e85", "RAESR", "TACHYON SPEED"),
    ("car_7cd3ff2de04b650e", "ASTON MARTIN", "VALHALLA"),
    ("car_41dd3635c44ba9a3", "FORMULA E", "GEN 2"),
    ("car_e1c0f0455a16f168", "LAMBORGHINI", "HURACAN STO"),
    ("car_ee54778ad1bdb594", "RENAULT", "TREZOR"),
    ("car_0cc8beed8f36ae89", "MERCEDES-AMG", "GT BLACK SERIES"),
    ("car_0cc6e978d0dff6d0", "SSC", "TUATARA"),
    ("car_97d064e66754b5d3", "RIMAC", "CONCEPT ONE"),
    ("car_ad3713da36d5a513", "W MOTORS", "LYKAN HYPERSPORT"),
]


class MilestoneAudit(TestCase):
    def test_pool_order_titles_and_catalog_classes(self):
        self.assertEqual([p["id"] for p in POOLS], [*BLUEPRINTS, "decal_34000"])
        self.assertEqual([p["kind"] for p in POOLS], ["blueprint"] * 9 + ["decal"])
        self.assertEqual(POOLS[-3]["title"], "宗师（25400多通x2 / 26400一般x1）")
        self.assertEqual(POOLS[-2]["title"], "传奇（30700多通x2 / 31700一般x1）")
        decals = POOLS[-1]["candidates"]
        self.assertEqual([c["id"] for c in decals], [cid for cid, _, _ in DECALS])
        self.assertEqual([i for i, c in enumerate(decals, 1) if c["label"].endswith("（动画车贴）")],
                         [1, 2, 4, 6, 8, 9])
        for pool in POOLS:
            for card in pool["candidates"]:
                self.assertIn(card["id"], CATALOG)
                self.assertEqual(card["grade"], CATALOG[card["id"]]["class"], card)

    def test_webp_inventory_decodes_within_budget(self):
        expected = {THUMBS / f"{c['id']}_{p['kind']}.webp" for p in POOLS for c in p["candidates"]}
        self.assertEqual(set(THUMBS.glob("*.webp")), expected)
        self.assertLess(sum(path.stat().st_size for path in expected), 150 * 1024)
        for path in expected:
            data = path.read_bytes()
            self.assertEqual(data[8:12], b"WEBP", path)
            self.assertIsNotNone(cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR), path)

    def test_printed_pairs_hit_only_the_intended_id_and_priority(self):
        storage = SimpleNamespace(bundle_root=ROOT)
        # Single-ID pickers expose every collision, even one hidden by a lower priority.
        singles = {cid: CatalogPicker(ROOT, {"blueprint": cid, "decal": cid}) for cid in CATALOG}
        for pool in POOLS:
            kind = pool["kind"]
            ids = [c["id"] for c in pool["candidates"]]
            picker = CatalogPicker(ROOT, {kind: ids})
            pairs = BLUEPRINTS[pool["id"]] if kind == "blueprint" else [(m, n) for _, m, n in DECALS]
            self.assertEqual(len(ids), len(pairs))
            cases = list(enumerate(pairs))
            if pool["id"] == "bp_gold":
                cases.append((0, ("DS AUTOMOBILES", "DS E-TENSE PERFORMANCE")))
            elif kind == "decal":
                cases.extend([
                    (0, ("TECHRULES", "AT96 TRACK VERSION")),
                    (2, ("ASTON MARTIN", "VALHALLA CONCEPT CAR")),
                    (3, ("FORMULA E", "GEN 2 ASPHALT EDITION")),
                    (4, ("LAMBORGHINI", "HURACÁN STO")),
                    (6, ("MERCEDES-BENZ", "GT BLACK SERIES")),
                    (6, ("MERCEDES-BENZ", "MERCEDES-AMG GT BLACK SERIES")),
                    (8, ("RIMAC", "CONCEPT_ONE")),
                ])
            for index, (maker, model) in cases:
                with self.subTest(pool=pool["id"], maker=maker, model=model):
                    hits = [cid for cid, one in singles.items() if one.rank(model, maker, kind) == 0]
                    self.assertEqual(hits, [ids[index]])
                    self.assertEqual(picker.rank(model, maker, kind), index)
                    self.assertEqual(picker.rank(model, "OTHER", kind), len(ids))
                    self.assertEqual(verified_model(maker, model, storage), model)
