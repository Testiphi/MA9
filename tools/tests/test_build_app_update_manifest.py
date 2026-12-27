import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools import build_app_update_manifest as manifest


class AppUpdateManifestTest(unittest.TestCase):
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
        result = manifest.build_manifest(self.apk, self.aapt2, self.apksigner)
        run.assert_any_call([str(self.apksigner), "verify", str(self.apk.resolve())], check=True)
        self.assertEqual(result, {
            "schema_version": 1,
            "package_name": "com.ma9.host",
            "version_code": 103,
            "version_name": "0.2.0-beta",
            "apk_url": "https://racepick.cn/ma9-rules/ma9-103.apk",
            "apk_bytes": len(b"example APK"),
            "sha256": hashlib.sha256(b"example APK").hexdigest(),
        })

    @patch.object(manifest.subprocess, "run")
    def test_invalid_signature_stops_before_reading_apk_identity(self, run):
        run.side_effect = subprocess.CalledProcessError(1, "apksigner verify")
        with self.assertRaises(subprocess.CalledProcessError):
            manifest.build_manifest(self.apk, self.aapt2, self.apksigner)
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
                        manifest.build_manifest(self.apk, self.aapt2, self.apksigner, baseline_apk=older)
                else:
                    result = manifest.build_manifest(self.apk, self.aapt2, self.apksigner, baseline_apk=older)
                    self.assertEqual(result["version_code"], 103)

    @patch.object(manifest.subprocess, "run")
    def test_debug_package_is_rejected(self, run):
        run.return_value.stdout = (
            "package: name='com.ma9.host.debug' versionCode='103' versionName='0.2.0-beta'\n"
        )
        with self.assertRaisesRegex(ValueError, "APK package"):
            manifest.build_manifest(self.apk, self.aapt2, self.apksigner)
