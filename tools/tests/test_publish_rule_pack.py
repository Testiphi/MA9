"""Hermetic publisher tests. SSH and SCP are intercepted at the process boundary."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import publish_rule_pack as pub

ROOT = Path(__file__).resolve().parents[2]
STRATEGIES = "data/generated/gauntlet_strategies_v2.json"
ART = "assets/resource/image/daily_loot/hub_zero.png"


class RulePublication(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for rel in (STRATEGIES, ART):
            dest = self.root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, dest)
        baseline = self.root / "dist/ma9-rules-deploy"
        prior = pub.rules.build_rule_pack(repo_root=self.root, pack_version="2026.12.27-r1",
                                          out_dir=baseline, include_images=True)
        self.previous = Path(prior["pack_path"])
        self.latest = Path(prior["manifest_path"])
        self.before = self.latest.read_bytes()
        self.requests = []
        self.failure = None
        transport = patch.object(pub.subprocess, "run", side_effect=self.simulated_peer)
        self.runner = transport.start()
        self.addCleanup(transport.stop)

    def change(self):
        path = self.root / STRATEGIES
        doc = json.loads(path.read_bytes())
        doc["tracks"]["高地穿梭"]["高原峡谷"]["status"] = "verified_live"
        path.write_text(json.dumps(doc), encoding="utf-8")

    def simulated_peer(self, argv, *, check, timeout, input=None, stdout=None):
        self.assertIn("-oStrictHostKeyChecking=yes", argv)
        self.assertIn("-oBatchMode=yes", argv)
        self.assertIn(str(pub.DEFAULT_KEY.expanduser()), argv)
        self.assertTrue(check)
        self.assertGreater(timeout, 0)
        if argv[0] == "scp":
            src, dest = argv[-2:]
            if src.startswith("user@example.org:"):
                self.requests.append("download")
                Path(dest).write_bytes(self.previous.read_bytes() if self.failure != "baseline" else b"corrupt")
            else:
                self.assertTrue(dest.startswith("user@example.org:/srv/rules/.ma9-staging-"))
                what = "manifest" if dest.endswith("/.latest.json.tmp") else "pack"
                self.requests.append(what)
                self.assertNotEqual(dest, "user@example.org:/srv/rules/latest.json")
                if self.failure == what:
                    raise subprocess.CalledProcessError(1, argv)
                setattr(self, what, Path(src).read_bytes())
            return subprocess.CompletedProcess(argv, 0)
        self.assertEqual(argv[0], "ssh")
        i = argv.index("user@example.org")
        self.assertEqual(argv[i+1:i+5], ["sh", "-s", "--", "/srv/rules"])
        script = input.decode()
        if "cat latest.json" in script:
            self.requests.append("read")
            return subprocess.CompletedProcess(argv, 0, self.before)
        if "mkdir -m" in script:
            self.requests.append("stage")
            self.stage = argv[-1]
        elif "mv -f " in script:
            self.requests.append("switch")
            stage, name, pack_hash, latest_hash, prior_hash = argv[-5:]
            self.assertEqual(stage, self.stage)
            self.assertEqual(name, json.loads(self.manifest)["pack_filename"])
            self.assertEqual(pack_hash, sha256(self.pack).hexdigest())
            self.assertEqual(latest_hash, sha256(self.manifest).hexdigest())
            self.assertEqual(prior_hash, sha256(self.before).hexdigest())
            self.assertLess(script.index("flock -x"), script.index('sha256sum latest.json'))
            self.assertLess(script.index("sha256sum -c -"), script.index("mv -f"))
            self.assertLess(script.index("ln "), script.index("mv -f"))
            self.assertIn('mv -f "$stage/.latest.json.tmp" latest.json', script)
            if self.failure == "switch":
                raise subprocess.CalledProcessError(10, argv)
        else:
            self.assertIn("rmdir", script)
            self.assertEqual(argv[-2], self.stage)
            self.requests.append("cleanup")
        return subprocess.CompletedProcess(argv, 0, b"")

    def run_server(self, **kwargs):
        return pub.publish(root=self.root, deploy=True, version="2026.12.28-r1",
                           destination="user@example.org:/srv/rules/", **kwargs)

    def test_default_cli_no_remote_and_real_semantic_diff_with_images(self):
        self.change()
        stream = io.StringIO()
        with redirect_stdout(stream):
            self.assertEqual(pub.main(["--root", str(self.root), "--json"]), 0)
        self.runner.assert_not_called()
        result = json.loads(stream.getvalue())
        self.assertEqual(result["mode"], "dry-run")
        self.assertFalse(result["published"])
        self.assertTrue(result["sandbox_verified"])
        diff = result["diff"]
        self.assertEqual(diff["old_version"], "2026.12.27-r1")
        self.assertIn("高地穿梭/高原峡谷", diff["modified"][0]["semantic"]["promoted_to_verified_live"])
        self.assertEqual(diff["unchanged_count"], 1)
        self.assertIn(ART.removeprefix("assets/"), json.loads(Path(result["manifest"]).read_bytes())["files"])
        self.assertEqual(self.latest.read_bytes(), self.before)
        self.assertEqual(json.loads(Path(result["pack"]).with_name("diff.json").read_bytes()), diff)

    def test_only_verified_payload_is_uploaded_and_pointer_is_switched_last(self):
        self.change()
        result = self.run_server(baseline=self.previous)
        self.assertTrue(result["published"])
        self.assertEqual(self.requests, ["read", "download", "stage", "pack", "manifest", "switch", "cleanup"])
        self.assertEqual(self.latest.read_bytes(), self.before)

    def test_repeated_deploy_without_source_changes_has_no_remote_write(self):
        result = self.run_server()
        self.assertFalse(result["published"])
        self.assertEqual(self.requests, ["read", "download"])

    def test_failed_upload_changed_baseline_or_checksum_never_reports_success(self):
        self.change()
        for where in ("baseline", "pack", "manifest", "switch"):
            with self.subTest(where=where):
                self.failure = where
                self.requests.clear()
                with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                    self.run_server()
                if where != "switch":
                    self.assertNotIn("switch", self.requests)
                if where == "baseline":
                    self.assertNotIn("stage", self.requests)
                else:
                    self.assertEqual(self.requests[-1], "cleanup")

    def test_unverified_sandbox_and_stale_version_never_create_remote_files(self):
        self.change()
        original = pub.rules.verify_rule_pack

        def refuse(*a, **kw):
            result = original(*a, **kw)
            result["sandbox_verified"] = False
            return result

        with patch.object(pub.rules, "verify_rule_pack", side_effect=refuse), self.assertRaises(ValueError):
            self.run_server()
        for ver in ("2026.12.27-r1", "2026.12.26-r1"):
            with self.assertRaises(ValueError):
                pub.publish(root=self.root, version=ver, deploy=True, destination="user@example.org:/srv/rules")
        self.assertNotIn("stage", self.requests)

    def test_invalid_input_and_partial_cli_flags_cannot_deploy(self):
        for dest in ("-oFlag:/tmp", "user@host:/staging/../final", "host:/tmp;echo", "host:/", "bad"):
            with self.assertRaises(ValueError):
                pub.Remote(dest, pub.DEFAULT_KEY)
        with redirect_stderr(io.StringIO()):
            for args in (["--dep"], ["--deploy", "--dry-run"]):
                with self.assertRaises(SystemExit):
                    pub.main(args)
        self.runner.assert_not_called()

    def test_live_events_rotation_pack_diffs_and_sandbox_verifies(self):
        live_rel = "data/sources/live_events.json"
        dest = self.root / live_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / live_rel, dest)
        base_out = self.root / "dist/live-baseline"
        prior = pub.rules.build_rule_pack(
            repo_root=self.root, pack_version="2026.12.28-r1", out_dir=base_out, include_images=True
        )
        doc = json.loads(dest.read_text(encoding="utf-8"))
        doc["condition_events"].append({
            "id": "winter_trial",
            "identity": "WINTERCONCEPT:试驾赛事",
            "prefix": "WINTERCONCEPT",
            "require_token": "WINTERCONCEPT",
            "suffix": "试驾赛事",
            "pair_group": "winter_s1",
            "direct_prescribed_car": "Winter Concept",
            "enabled": True,
        })
        dest.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")

        report = pub.publish(
            root=self.root, version="2026.12.28-r2", baseline=Path(prior["pack_path"]),
            out_dir=self.root / "dist/live-out", deploy=False,
        )
        self.assertTrue(report["sandbox_verified"])
        self.assertFalse(report["published"])
        mod = {m["path"]: m for m in report["diff"]["modified"]}
        self.assertEqual(mod[live_rel]["semantic"]["kind"], "live_events")
        self.assertEqual(mod[live_rel]["semantic"]["added_events"], ["winter_trial"])
        self.runner.assert_not_called()


if __name__ == "__main__":
    unittest.main()
