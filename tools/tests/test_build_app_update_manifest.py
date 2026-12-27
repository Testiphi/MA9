import hashlib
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

    @patch.object(manifest.subprocess, "run")
    def test_debug_package_is_rejected(self, run):
        run.return_value.stdout = (
            "package: name='com.ma9.host.debug' versionCode='103' versionName='0.2.0-beta'\n"
        )
        with self.assertRaisesRegex(ValueError, "APK package"):
            manifest.build_manifest(self.apk, self.aapt2, self.apksigner)
