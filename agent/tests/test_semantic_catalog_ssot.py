"""Event vocabulary contracts across OCR readers, package layouts and live rule replacement."""
from dataclasses import FrozenInstanceError
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from ma9_agent import daily_condition_event as condition, daily_event_screen as daily, mp_hub
from ma9_agent.engine.resource_pack import (
    ResourceResolver, build_override_pack, install_override_pack, validate_resource_payload,
)
from ma9_agent.engine.semantic_catalog import (
    EVENT_SEMANTICS_REL as REL, catalog, event_resources, load_event_semantics, parse_event_semantics,
)
from ma9_agent.mp_event_pool import (
    Event, TRIAL_SUBTITLES, TRIAL_TITLES, UPPER_TITLES, canonical_goal, hub_title,
)

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "agent/ma9_agent" / REL
CAR = "Lotus Emira"


def encode(doc):
    return json.dumps(doc, ensure_ascii=False).encode()


def row(text, x=165, y=143, width=90):
    return dict(text=text, confidence=.98, box=[x - width // 2, y - 10, width, 20])


def heading(*labels):
    return daily.event_title([row(t, 120 + i * 125) for i, t in enumerate(labels)], [{"title": CAR}])


def install(root, doc):
    path = root / "weekly.ma9p"
    build_override_pack({REL: encode(doc)}, path, pack_version="weekly-1")
    return install_override_pack(path, root)


class EventSemanticsTests(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads(SOURCE.read_bytes())
        self.base = parse_event_semantics(self.doc)

    def test_immutable_and_legacy_exports(self):
        self.assertEqual(load_event_semantics(ROOT), self.base)
        self.assertEqual(daily.GRADES, "DCBAS")
        self.assertEqual(daily.HUNT_TITLES, ("寻车赛事", "史诗寻车"))
        self.assertEqual(daily.HUNT_PREFIX, "(?:寻车赛事|史诗寻车)")
        self.assertEqual(daily.ROTATIONS, self.base.rotations)
        self.assertEqual(len(daily.ROTATIONS), 4)
        with self.assertRaises(FrozenInstanceError):
            self.base.hunt_titles = ()
        with self.assertRaises(TypeError):
            self.base.rotations[0][0][0] = "tampered"
        self.assertEqual(TRIAL_TITLES - {"试驾挑战"}, {"新年挑战赛", "试驾挑战特殊多人赛", "特殊多人赛"})

    def test_six_title_dimensions(self):
        for grade in "DCBAS":
            self.assertEqual(heading(grade, "级杯"), grade)
            self.assertTrue(condition.is_excluded_daily_title(grade + " 级杯"))
        for title in ("寻车赛事", "史诗寻车"):
            for split in range(1, len(title)):
                self.assertEqual(heading(title[:split], title[split:] + "：", CAR), CAR)
            self.assertIsNone(heading(title, "Lotus"))
        for title in ("车辆战利品", "寻车暴动", "巅峰赛事", "周末爆冲", "狂飙寻宝", "新年登录礼", "新年巅峰赛"):
            self.assertTrue(condition.is_excluded_daily_title(title))
        self.assertFalse(condition.is_excluded_daily_title("本周计时挑战"))
        self.assertTrue(condition.is_excluded_daily_title("本周计时挑战", "专属排名赛事"))
        self.assertEqual(condition.identify_condition_car("Lotus Batista", [{"title": "Lotus Battista"}]),
                         "Lotus Battista")
        for name in ("多人中", "多人2", "大师系列赛", "试驾挑战", "特殊多人赛", "试驾挑战特殊多人赛", "新年挑战赛"):
            self.assertIs(canonical_goal(name), Event.TRIAL)
        self.assertEqual(canonical_goal("幽灵系列赛"), "classic")
        self.assertIs(canonical_goal("多人右"), Event.WEEKEND)
        self.assertEqual(mp_hub.home_neighbor_count({"赛季", "赛季赛事", "每日赛事", "我的俱乐部"}), 3)
        self.assertEqual(hub_title([row("经典系列赛", 300), row("试驾挑战", 600), row("对决", 900)],
                                   Event.TRIAL), (555, 133, 90, 20))

    def test_payment_veto_in_either_field_even_when_wrapped(self):
        for term in ("充值", "购买", "礼包商城", "特惠"):
            for i in range(1, len(term)):
                fragment = term[:i] + "\n　" + term[i:]
                for title, desc in (("周常" + fragment, ""), ("周常", fragment + "123,456")):
                    self.assertTrue(condition.is_excluded_daily_title(title, desc))

    def test_new_weekly_event_requires_only_data_and_reloads_existing_imports(self):
        with tempfile.TemporaryDirectory() as td, event_resources(ROOT, td):
            root = Path(td)
            self.assertIsNone(heading("周常寻车", CAR))
            self.assertNotIn("周常挑战", TRIAL_TITLES)
            self.doc["trial_titles"].append("周常挑战")
            self.doc["trial_subtitles"].append("周常系列赛")
            self.doc["upper_titles"].append("竞速联赛")
            self.doc["upper_aliases"].append("每周上路")
            self.doc["tabs"][3].append("日常活动")
            self.doc["hunt_titles"].append("周常寻车")
            self.doc["excluded_prefixes"].append("新春庆典")
            self.doc["brand_fixes"].append(["lotvs", "lotus"])
            self.assertTrue(install(root, self.doc)["valid"])
            self.assertIn("周常挑战", TRIAL_TITLES)
            self.assertIn("周常系列赛", TRIAL_SUBTITLES)
            self.assertIn("竞速联赛", UPPER_TITLES)
            self.assertIs(Event("周常挑战"), Event.TRIAL)
            self.assertEqual(canonical_goal("每周上路"), "classic")
            self.assertEqual(mp_hub.home_neighbor_count({"日常活动"}), 1)
            self.assertIsNotNone(mp_hub.read_hub([row("竞速联赛", 355, 410), row("对决", 925, 410)]))
            self.assertIn("周常寻车", daily.HUNT_TITLES)
            self.assertEqual(heading("周常寻车", CAR), CAR)
            self.assertTrue(condition.is_excluded_daily_title("新春庆典2027"))
            self.assertEqual(condition.identify_condition_car("Lotvs Emira", [{"title": CAR}]), CAR)
            self.assertTrue(install(root, json.loads(SOURCE.read_bytes()))["valid"])
            self.assertNotIn("周常挑战", TRIAL_TITLES)
            self.assertIsNone(heading("周常寻车", CAR))
            self.assertEqual(catalog(), self.base)

    def test_strict_schema_and_non_removable_vetoes(self):
        for field in self.doc:
            broken = self.doc.copy()
            del broken[field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_resource_payload(REL, encode(broken))
        for key, bad in (
            ("schema_version", True), ("extra", []), ("hunt_titles", "寻车赛事"),
            ("tabs", [["多人"]] * 6), ("rotations", [[["x"]] * 5]), ("brand_fixes", [["a", 1]]),
            ("paid_tokens", ["充值"]), ("excluded_prefixes", ["寻车暴动"]),
            ("trial_titles", list(reversed(self.doc["trial_titles"]))),
        ):
            with self.subTest(field=key), self.assertRaises(ValueError):
                validate_resource_payload(REL, encode({**self.doc, key: bad}))
        for token in ("周常.*", "蓝币", "购买", "99元", "充值礼包", "特惠周常", "试驾挑战", "世界系列赛"):
            with self.subTest(token=token), self.assertRaises(ValueError):
                validate_resource_payload(REL, encode({**self.doc, "trial_titles": [*self.doc["trial_titles"], token]}))

    def test_bad_payload_falls_back_to_hosts_builtin_even_with_matching_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle = root / "bundle"
            builtin = bundle / REL
            builtin.parent.mkdir(parents=True)
            self.doc["trial_titles"].append("内置周赛")
            builtin.write_bytes(encode(self.doc))
            expected = parse_event_semantics(self.doc)
            self.doc["trial_titles"].append("临时周赛")
            install(root, self.doc)
            resolver = ResourceResolver(bundle, root)
            manifest = root / "overrides/manifest.json"
            meta = json.loads(manifest.read_bytes())
            with event_resources(bundle, root):
                self.assertIn("临时周赛", TRIAL_TITLES)
                del self.doc["paid_tokens"]
                for raw in (b"{", encode(self.doc)):
                    (root / "overrides" / REL).write_bytes(raw)
                    meta["files"][REL].update(size=len(raw), sha256=sha256(raw).hexdigest())
                    manifest.write_bytes(encode(meta))
                    self.assertEqual(resolver.resolve_resource(REL), builtin)
                    self.assertIn("validation_failed", resolver.fallbacks[-1])
                    self.assertEqual(catalog(), expected)
                    self.assertNotIn("临时周赛", TRIAL_TITLES)
            with self.assertRaises(ValueError):
                install(root, self.doc)

    def test_shared_bundle_bytes_and_rule_pack(self):
        from tools.baseline_packager.constants import SHARED_DATA_FILES
        from tools.build_rule_pack import DEFAULT_RULE_FILES, collect_rule_payloads
        from tools.check_vision_bundle import BUNDLE, verify_racing_data
        from tools.prepare_android_bundle import PHASE2_DATA_FILES

        self.assertIn(SOURCE.relative_to(ROOT).as_posix(), SHARED_DATA_FILES)
        self.assertIn(REL, DEFAULT_RULE_FILES)
        self.assertEqual(collect_rule_payloads(ROOT, files=[REL])[REL], SOURCE.read_bytes())
        with ZipFile(BytesIO(), "w") as apk:
            size = 0
            for src, dest in PHASE2_DATA_FILES:
                raw = (ROOT / "data" / src).read_bytes()
                apk.writestr(BUNDLE + "data/" + dest, raw)
                size += len(raw)
            meta = dict(stage="phase2_full_data", data_files=len(PHASE2_DATA_FILES), data_bytes=size)
            report = verify_racing_data(apk, meta, ROOT, ROOT)
            self.assertEqual(apk.read(BUNDLE + REL), SOURCE.read_bytes())
            self.assertEqual(report["shared_files"], len(PHASE2_DATA_FILES))
