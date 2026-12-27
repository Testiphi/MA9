import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools import build_app_update_manifest as manifest


class AppUpdateManifestTest(unittest.TestCase):
    page_url = "https://github.com/example/project/releases#latest"
    apk_url = "https://downloads.example:8443/object?signature=signed%2Bvalue"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.apk = Path(self.temp.name, "ma9-103.apk")
        self.apk.write_bytes(b"example APK")
        self.aapt2 = Path("aapt2")
        self.apksigner = Path("apksigner")

    @patch.object(manifest.subprocess, "run")
    def test_manifest_uses_signer_and_actual_apk_identity(self, run):
        run.return_value.stdout = (
            "package: name='com.ma9.host' versionCode='103' versionName='0.2.0-beta'\n"
        )
        result = manifest.build_manifest(self.apk, self.aapt2, self.apksigner, apk_url=self.apk_url)
        run.assert_any_call([str(self.apksigner), "verify", str(self.apk.resolve())], check=True)
        self.assertEqual(result, {
            "schema_version": 1,
            "package_name": "com.ma9.host",
            "version_code": 103,
            "version_name": "0.2.0-beta",
            "apk_url": self.apk_url,
            "apk_bytes": len(b"example APK"),
            "sha256": hashlib.sha256(b"example APK").hexdigest(),
        })

    @patch.object(manifest.subprocess, "run")
    def test_invalid_signature_stops_before_reading_apk_identity(self, run):
        run.side_effect = subprocess.CalledProcessError(1, "apksigner verify")
        with self.assertRaises(subprocess.CalledProcessError):
            manifest.build_manifest(self.apk, self.aapt2, self.apksigner, apk_url=self.apk_url)
        self.assertEqual(run.call_count, 1)

    def test_manifest_verification_detects_wrong_bytes_and_coerced_types(self):
        output = self.apk.with_name("app_latest.json")
        expected = {"schema_version": 1, "apk_bytes": 11, "sha256": "abc"}
        manifest._write_manifest(output, expected)
        manifest.verify_manifest(output, expected)
        for modified in (dict(expected, apk_bytes=12), dict(expected, schema_version=True),
                         dict(expected, sha256="old"), dict(expected, unknown_field="private")):
            output.write_text(json.dumps(modified), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Manifest"):
                manifest.verify_manifest(output, expected)

    @patch.object(manifest.subprocess, "run")
    def test_baseline_compares_current_signers_and_requires_version_increment(self, run):
        older = self.apk.with_name("ma9-102.apk")
        older.write_bytes(b"previous apk")
        for old_version, old_signer, error in (
            (102, "a", None), (103, "a", "strictly larger"), (102, "b", "signing certificates differ"),
        ):
            with self.subTest(version=old_version, signer=old_signer):
                def sdk(arguments, **_):
                    prior = Path(arguments[-1]) == older.resolve()
                    if "--print-certs" in arguments:
                        cert = (old_signer if prior else "a") * 64
                        return subprocess.CompletedProcess(arguments, 0, stdout=f"Signer #1 certificate SHA-256 digest: {cert}\n")
                    version = old_version if prior else 103
                    identity = f"package: name='com.ma9.host' versionCode='{version}' versionName='0.1.0-beta'\n"
                    return subprocess.CompletedProcess(arguments, 0, stdout=identity)

                run.side_effect = sdk
                if error:
                    with self.assertRaisesRegex(ValueError, error):
                        manifest.build_manifest(self.apk, self.aapt2, self.apksigner, baseline_apk=older, page_url=self.page_url)
                else:
                    result = manifest.build_manifest(self.apk, self.aapt2, self.apksigner, baseline_apk=older, page_url=self.page_url)
                    self.assertEqual(result["version_code"], 103)

    @patch.object(manifest.subprocess, "run")
    def test_build_requires_explicit_destinations_and_omits_absent_direct_apk_url(self, run):
        run.return_value.stdout = "package: name='com.ma9.host' versionCode='103' versionName='0.2.0-beta'\n"
        with self.assertRaisesRegex(ValueError, "Set a published"):
            manifest.build_manifest(self.apk, self.aapt2, self.apksigner)
        run.assert_not_called()
        for distribution in ({"page_url": self.page_url}, {"group_number": "123456"},
                             {"page_url": self.page_url, "group_number": "123456"}):
            with self.subTest(distribution=distribution):
                result = manifest.build_manifest(self.apk, self.aapt2, self.apksigner, **distribution)
                self.assertNotIn("apk_url", result)
                self.assertEqual(result["apk_bytes"], self.apk.stat().st_size)
                for field, value in distribution.items():
                    self.assertEqual(result[field], value)

    def test_rejects_invalid_distribution_fields_and_urls(self):
        for field, value in (
            ("apk_url", "http://download.example/file"),
            ("apk_url", "https://user@download.example/file"),
            ("apk_url", "https://download.example/file#fragment"),
            ("apk_url", "https://download.example:65536/file"),
            ("apk_url", "https://download.example/invalid%path"),
            ("page_url", "https:/missing-host"),
            ("page_url", "https://not_a_host/file"),
            ("group_number", "01"),
            ("group_number", 123456),
        ):
            with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, field):
                manifest.build_manifest(self.apk, self.aapt2, self.apksigner, **{field: value})

    @patch.object(manifest.subprocess, "run")
    def test_cli_builds_with_filled_template_and_verifies_actual_local_apk(self, run):
        run.return_value.stdout = "package: name='com.ma9.host' versionCode='103' versionName='0.2.0-beta'\n"
        template = Path(manifest.__file__).with_name("app_update_distribution.template.json")
        with self.assertRaisesRegex(ValueError, "Set a published"):
            manifest._validate_distribution(manifest._read_json(template))
        distribution = self.apk.with_name("distribution.json")
        distribution.write_text(json.dumps(dict(manifest._read_json(template), page_url=self.page_url)),
                                encoding="utf-8")
        output = self.apk.with_name("app_latest.json")
        aapt2, apksigner = (self.apk.with_name(name) for name in ("aapt2", "apksigner"))
        aapt2.touch()
        apksigner.touch()
        args = ["build_app_update_manifest.py", str(self.apk), "--aapt2", str(aapt2), "--apksigner", str(apksigner)]
        with patch.object(sys, "argv", [*args, "--output", str(output), "--distribution", str(distribution)]):
            manifest.main()
        self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["page_url"], self.page_url)
        with patch.object(sys, "argv", [*args, "--verify", str(output)]):
            manifest.main()
            self.apk.write_bytes(b"changed APK")
            with patch.object(sys, "stderr") as stderr, self.assertRaises(SystemExit) as exit:
                manifest.main()
            self.assertEqual(exit.exception.code, 1)
            self.assertIn("sha256", stderr.write.call_args.args[0])

    @patch.object(manifest.subprocess, "run")
    def test_debug_package_is_rejected(self, run):
        run.return_value.stdout = (
            "package: name='com.ma9.host.debug' versionCode='103' versionName='0.2.0-beta'\n"
        )
        with self.assertRaisesRegex(ValueError, "APK package"):
            manifest.build_manifest(self.apk, self.aapt2, self.apksigner, apk_url=self.apk_url)
