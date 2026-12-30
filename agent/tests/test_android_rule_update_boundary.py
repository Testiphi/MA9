"""Offline tests for app-version constraints and reloading data rule packs."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ma9_agent.android_host_ext import import_local_rule_pack_json, pull_online_rule_pack_json, reset_rule_pack_json
from ma9_agent.engine.classic_selection import build_classic_strategy_and_ranks
from ma9_agent.engine.resource_pack import build_override_pack
from ma9_agent.engine.resource_updater import BACKUP_RULE_MANIFEST_URL, DEFAULT_RULE_MANIFEST_URL
from ma9_agent.loot_replay import default_loot_rules, load_loot_rules


LOOT = "data/sources/daily_loot_rules.json"
CARS = "data/sources/mp_car_selection_strategy.json"
PACK_URL = "https://racepick.cn/ma9-rules/fixture.ma9p"


class AndroidRuleUpdateBoundaryTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bundle = self.root / "no_backup/ma9_bundle"
        self.data = self.root / "files/ma9_data"
        self.archive = self.root / "future.ma9p"
        self.bundle.joinpath("data/sources").mkdir(parents=True)
        self.data.mkdir(parents=True)
        self.default = default_loot_rules()
        self.new = default_loot_rules()
        self.new["week"][0][0] = "new fixture city"
        (self.bundle / LOOT).write_text(json.dumps(self.default), encoding="utf-8")
        (self.bundle / CARS).write_text(json.dumps({"leagues": {"青铜": ["E1400"]}}), encoding="utf-8")
        (self.bundle / "data/sources/cn_max_rank_catalog.csv").write_text(
            "title,score,rank_base,stars_symbol\nE1400,3000,1800,★★★\n", encoding="utf-8",
        )
        build_override_pack(
            {LOOT: json.dumps(self.new).encode(), CARS: json.dumps({"leagues": {"青铜": ["004C"]}}).encode()},
            self.archive, pack_version="2", min_app_version="0.2.0",
        )

    def test_local_import_enforces_client_version_and_reset_reloads_builtin_without_restart(self):
        loaded_before = load_loot_rules(self.bundle, self.data)
        rejected = json.loads(import_local_rule_pack_json(self.data, str(self.archive), "0.1.0-beta"))
        self.assertFalse(rejected["ok"])
        self.assertFalse((self.data / "overrides").exists())
        accepted = json.loads(import_local_rule_pack_json(self.data, str(self.archive), "0.2.0-beta"))
        self.assertTrue(accepted["ok"])
        self.assertEqual(loaded_before, self.default)
        self.assertEqual(load_loot_rules(self.bundle, self.data), self.new)
        self.assertTrue(json.loads(reset_rule_pack_json(self.data))["ok"])
        self.assertEqual(load_loot_rules(self.bundle, self.data), self.default)

    def test_online_index_rejects_old_app_before_fetching_archive(self):
        archive = self.archive.read_bytes()
        index = json.dumps({
            "schema_version": 1, "pack_version": "2", "pack_url": PACK_URL,
            "pack_sha256": sha256(archive).hexdigest(), "pack_size": len(archive), "min_app_version": "0.2.0",
        }).encode()

        def fetch(url, **_):
            return (200, None, index if url in (DEFAULT_RULE_MANIFEST_URL, BACKUP_RULE_MANIFEST_URL) else archive)

        with patch("ma9_agent.engine.resource_updater._default_https_fetch", side_effect=fetch) as fake:
            rejected = json.loads(pull_online_rule_pack_json(self.data, "", "0.1.0-beta", self.bundle))
            self.assertFalse(rejected["ok"])
            self.assertEqual([c.args[0] for c in fake.call_args_list], [DEFAULT_RULE_MANIFEST_URL, BACKUP_RULE_MANIFEST_URL])
            accepted = json.loads(pull_online_rule_pack_json(self.data, "", "0.2.0-beta", self.bundle))
            self.assertTrue(accepted["ok"])
            self.assertEqual(fake.call_count, 4)
        self.assertEqual(load_loot_rules(self.bundle, self.data), self.new)

    def _online_fixture(self, files):
        pack = self.root / "fixture.ma9p"
        manifest = build_override_pack(files, pack, pack_version="1", min_app_version="0.1.0")
        archive = pack.read_bytes()
        return {**manifest, "pack_url": PACK_URL, "pack_sha256": sha256(archive).hexdigest(),
                "pack_size": len(archive)}, archive

    def _pull_fixture(self, manifest, archive):
        index = json.dumps(manifest).encode()

        def fetch(url, **_):
            return 200, None, index if url == DEFAULT_RULE_MANIFEST_URL else archive

        with patch("ma9_agent.engine.resource_updater._default_https_fetch", side_effect=fetch) as fake:
            result = json.loads(pull_online_rule_pack_json(self.data, "", "0.2.0-beta", self.bundle))
        return result, [call.args[0] for call in fake.call_args_list]

    def test_matching_online_rules_skip_download_and_keep_local_overrides(self):
        manifest, archive = self._online_fixture({LOOT: self.bundle / LOOT, CARS: self.bundle / CARS})
        res, urls = self._pull_fixture(manifest, archive)
        self.assertTrue(res["ok"])
        self.assertFalse(res["updated"])
        self.assertEqual(res["message_zh"], "当前内置规则已是最新")
        self.assertEqual(urls, [DEFAULT_RULE_MANIFEST_URL])
        self.assertFalse((self.data / "overrides").exists())
        self.assertFalse((self.data / "config/rule_update.json").exists())

        installed = json.loads(import_local_rule_pack_json(self.data, str(self.archive)))
        self.assertTrue(installed["ok"])
        res, urls = self._pull_fixture(manifest, archive)
        self.assertTrue(res["ok"])
        self.assertFalse(res["updated"])
        self.assertEqual(urls, [DEFAULT_RULE_MANIFEST_URL])
        self.assertEqual(res["status"], installed["status"])
        self.assertEqual(load_loot_rules(self.bundle, self.data), self.new)

    def test_older_online_baseline_with_changed_hash_still_installs(self):
        builtin_cars = (self.bundle / CARS).read_bytes()
        custom_cars = builtin_cars.replace(b"E1400", b"E1500")
        self.assertEqual(len(custom_cars), len(builtin_cars))
        manifest, archive = self._online_fixture({LOOT: self.bundle / LOOT, CARS: custom_cars})
        res, urls = self._pull_fixture(manifest, archive)
        self.assertTrue(res["ok"] and res["updated"])
        self.assertEqual(urls, [DEFAULT_RULE_MANIFEST_URL, PACK_URL])
        self.assertEqual((self.data / "overrides" / CARS).read_bytes(), custom_cars)

    def test_line_endings_only_never_install_and_real_online_downgrades_are_skipped(self):
        original = json.dumps(self.default, indent=2).encode()
        (self.bundle / LOOT).write_bytes(original)
        manifest, archive = self._online_fixture({LOOT: original.replace(b"\n", b"\r\n")})
        res, urls = self._pull_fixture(manifest, archive)
        self.assertTrue(res["ok"])
        self.assertFalse(res["updated"])
        self.assertEqual(urls, [DEFAULT_RULE_MANIFEST_URL])
        self.assertFalse((self.data / "overrides").exists())
        self.assertTrue(json.loads(import_local_rule_pack_json(self.data, str(self.archive)))["ok"])
        manifest, archive = self._online_fixture({CARS: json.dumps({"leagues": {"D": ["DS"]}}).encode()})
        res, urls = self._pull_fixture(manifest, archive)
        self.assertTrue(res["ok"])
        self.assertFalse(res["updated"])
        self.assertEqual(urls, [DEFAULT_RULE_MANIFEST_URL])
        self.assertEqual(load_loot_rules(self.bundle, self.data), self.new)

    def test_legacy_index_uses_verified_archive_to_compare_with_builtins(self):
        manifest, archive = self._online_fixture({LOOT: self.bundle / LOOT})
        del manifest["files"]
        bad_archive = bytes([archive[0] ^ 1]) + archive[1:]
        rejected, urls = self._pull_fixture(manifest, bad_archive)
        self.assertFalse(rejected["ok"])
        self.assertEqual(urls, [DEFAULT_RULE_MANIFEST_URL, PACK_URL, BACKUP_RULE_MANIFEST_URL])
        self.assertFalse((self.data / "overrides").exists())

        res, urls = self._pull_fixture(manifest, archive)
        self.assertTrue(res["ok"])
        self.assertFalse(res["updated"])
        self.assertEqual(res["message_zh"], "当前内置规则已是最新")
        self.assertEqual(urls, [DEFAULT_RULE_MANIFEST_URL, PACK_URL])
        self.assertFalse((self.data / "overrides").exists())

    def test_matching_builtins_do_not_bypass_index_validation(self):
        manifest, archive = self._online_fixture({LOOT: self.bundle / LOOT})
        for invalid in ({"min_app_version": "9.0"}, {"pack_url": "http://example.com/rules.ma9p"},
                        {"files": {"data/sources/../bad.json": manifest["files"][LOOT]}}):
            with self.subTest(invalid=invalid):
                res, urls = self._pull_fixture({**manifest, **invalid}, archive)
                self.assertFalse(res["ok"])
                self.assertEqual(urls, [DEFAULT_RULE_MANIFEST_URL, BACKUP_RULE_MANIFEST_URL])
                self.assertFalse((self.data / "overrides").exists())

    def test_classic_uses_valid_rule_override_below_explicit_and_user_strategy(self):
        host = SimpleNamespace(root=self.bundle, data_root=self.data, context=SimpleNamespace())
        self.assertEqual(build_classic_strategy_and_ranks(host, None, {})[0]["leagues"]["青铜"], ["E1400"])
        # Prior local callers that lack app version continue to accept the pack.
        self.assertTrue(json.loads(import_local_rule_pack_json(self.data, str(self.archive)))["ok"])
        self.assertEqual(build_classic_strategy_and_ranks(host, None, {})[0]["leagues"]["青铜"], ["004C"])
        user = self.data / "config/mp_car_selection_strategy.json"
        user.parent.mkdir(exist_ok=True)
        user.write_text(json.dumps({"leagues": {"青铜": ["GR SUPRA RACING"]}}), encoding="utf-8")
        self.assertEqual(build_classic_strategy_and_ranks(host, None, {})[0]["leagues"]["青铜"], ["GR SUPRA RACING"])
        explicit = {"leagues": {"青铜": ["EVO37"]}}
        self.assertEqual(build_classic_strategy_and_ranks(host, explicit, {})[0]["leagues"]["青铜"], ["EVO37"])
