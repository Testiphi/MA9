"""Unit and security tests for ``tools/verify_runtime_bundle.py`` and ``deps/runtime_bundle_manifest.json``."""
from __future__ import annotations

from hashlib import sha256
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import verify_runtime_bundle as vrb


def _make_mini_manifest_and_bundle(base: Path) -> tuple[Path, Path, dict[str, bytes]]:
    """Create a miniature synthetic runtime-bundle + manifest for fast, isolated unit tests."""
    payloads = {
        "native-cohort/MaaFramework.dll": b"MZ-fake-maaframework-dll-payload",
        "native-cohort/host_witness_1600.dll": b"MZ-fake-host-witness-1600-payload",
        "native-cohort/fullreceipt.json": b'{"tag":"v5.13.0"}\n',
        "mfa-skeleton/MFAAvalonia.exe": b"MZ-fake-mfa-avalonia-exe",
        "mfa-skeleton/resource/model/ocr/english_v4/keys.txt": b"A\r\nB\r\nC\r\n",
    }
    bundle_dir = base / "runtime-bundle"
    files_meta: dict[str, dict[str, object]] = {}
    total_bytes = 0
    for rel, raw in sorted(payloads.items()):
        dst = bundle_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw)
        files_meta[rel] = {
            "size": len(raw),
            "sha256": sha256(raw).hexdigest(),
            "purpose": vrb.describe_bundle_file(rel),
        }
        total_bytes += len(raw)

    manifest_doc = {
        "schema_version": 1,
        "bundle_name": vrb.BUNDLE_NAME,
        "default_bundle_dir": "deps/runtime-bundle",
        "framework_version": "v5.13.0+ma9-focus-atomic",
        "file_count": len(files_meta),
        "total_bytes": total_bytes,
        "files": files_meta,
    }
    manifest_path = base / "runtime_bundle_manifest.json"
    manifest_path.write_text(json.dumps(manifest_doc, indent=2) + "\n", encoding="utf-8")
    return manifest_path, bundle_dir, payloads


class VerifyRuntimeBundleTests(unittest.TestCase):
    def test_tracked_manifest_contract_matches_repo_pins_and_has_no_leaks(self):
        manifest_path = ROOT / "deps/runtime_bundle_manifest.json"
        self.assertTrue(manifest_path.is_file(), f"Missing tracked lockfile: {manifest_path}")
        raw_text = manifest_path.read_text(encoding="utf-8")
        for forbidden in ("E:\\", "E:/", "C:\\Users\\", "C:/Users/", "user_garage_catalog_overlay"):
            self.assertNotIn(forbidden.lower(), raw_text.lower())

        res = vrb.check_manifest_contract(manifest_path=manifest_path, repo_root=ROOT)
        self.assertTrue(res["ok"])
        self.assertTrue(res["repo_pins_verified"])
        self.assertGreaterEqual(res["file_count"], 250)
        self.assertGreater(res["total_bytes"], 100 * 1024 * 1024)
        self.assertEqual(res["framework_version"], "v5.13.0+ma9-focus-atomic")

    def test_contract_validation_rejects_pin_drift_and_malformed_entries(self):
        doc = json.loads((ROOT / "deps/runtime_bundle_manifest.json").read_text(encoding="utf-8"))

        # 1. Drift against WITNESS_SHA in build_baseline_package.py must fail closed.
        drifted = json.loads(json.dumps(doc))
        drifted["files"]["native-cohort/host_witness_1600.dll"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "WITNESS_SHA"):
            vrb.validate_manifest_dict(drifted, repo_root=ROOT)

        # 2. Drift against ENGLISH_OCR_PINS in ocr_models.py must fail closed.
        drifted_ocr = json.loads(json.dumps(doc))
        drifted_ocr["files"]["mfa-skeleton/resource/model/ocr/english_v4/rec.onnx"]["sha256"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "ENGLISH_OCR_PINS"):
            vrb.validate_manifest_dict(drifted_ocr, repo_root=ROOT)

        # 3. Path traversal, empty purpose, or wrong total_bytes must fail closed.
        bad_total = json.loads(json.dumps(doc))
        bad_total["total_bytes"] += 1
        with self.assertRaisesRegex(ValueError, "total_bytes"):
            vrb.validate_manifest_dict(bad_total, repo_root=None)

        bad_purpose = json.loads(json.dumps(doc))
        bad_purpose["files"]["native-cohort/MaaFramework.dll"]["purpose"] = "   "
        with self.assertRaisesRegex(ValueError, "purpose"):
            vrb.validate_manifest_dict(bad_purpose, repo_root=None)

        for bad_path in (
            "../evil.dll",
            "/etc/passwd",
            "C:/Windows/System32/cmd.exe",
            "unknown-top/file.dll",
            "mfa-skeleton/config/garage.json",
        ):
            with self.subTest(bad_path=bad_path):
                with self.assertRaises(ValueError):
                    vrb.normalize_bundle_rel_path(bad_path)

    def test_check_detects_missing_dir_missing_file_size_sha_and_extra_with_actionable_errors(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            manifest_path, bundle_dir, payloads = _make_mini_manifest_and_bundle(tmp)

            # Valid bundle passes --check.
            ok_res = vrb.check_runtime_bundle(
                manifest_path=manifest_path,
                bundle_dir=bundle_dir,
                repo_root=None,
            )
            self.assertTrue(ok_res["ok"], ok_res)
            self.assertEqual(ok_res["verified_files"], len(payloads))

            # Missing bundle directory gives actionable --fetch-url instructions.
            missing_dir_res = vrb.check_runtime_bundle(
                manifest_path=manifest_path,
                bundle_dir=tmp / "nonexistent-bundle",
                repo_root=None,
            )
            self.assertFalse(missing_dir_res["ok"])
            self.assertTrue(missing_dir_res["bundle_missing"])
            joined_msg = "\n".join(missing_dir_res["remediation"])
            self.assertIn("--fetch-url", joined_msg)

            # Missing required file.
            target_dll = bundle_dir / "native-cohort/host_witness_1600.dll"
            orig_bytes = target_dll.read_bytes()
            target_dll.unlink()
            miss_res = vrb.check_runtime_bundle(
                manifest_path=manifest_path,
                bundle_dir=bundle_dir,
                repo_root=None,
            )
            self.assertFalse(miss_res["ok"])
            self.assertEqual([m["path"] for m in miss_res["missing"]], ["native-cohort/host_witness_1600.dll"])
            self.assertIn("host_witness_1600.dll", "\n".join(miss_res["remediation"]))

            # Same byte length but 1-byte bit flip -> SHA-256 mismatch.
            corrupted = bytearray(orig_bytes)
            corrupted[4] ^= 0xFF
            target_dll.write_bytes(bytes(corrupted))
            sha_res = vrb.check_runtime_bundle(
                manifest_path=manifest_path,
                bundle_dir=bundle_dir,
                repo_root=None,
            )
            self.assertFalse(sha_res["ok"])
            self.assertEqual(len(sha_res["sha256_mismatches"]), 1)
            self.assertEqual(sha_res["sha256_mismatches"][0]["path"], "native-cohort/host_witness_1600.dll")

            # Truncated file -> size mismatch.
            target_dll.write_bytes(orig_bytes[:-3])
            sz_res = vrb.check_runtime_bundle(
                manifest_path=manifest_path,
                bundle_dir=bundle_dir,
                repo_root=None,
            )
            self.assertFalse(sz_res["ok"])
            self.assertEqual(len(sz_res["size_mismatches"]), 1)

            # Restore file and test --strict-extra handling.
            target_dll.write_bytes(orig_bytes)
            extra = bundle_dir / "mfa-skeleton/unlisted.dll"
            extra.write_bytes(b"extra")
            non_strict = vrb.check_runtime_bundle(
                manifest_path=manifest_path,
                bundle_dir=bundle_dir,
                repo_root=None,
                strict_extra=False,
            )
            self.assertTrue(non_strict["ok"])
            self.assertEqual(non_strict["extra_files"], ["mfa-skeleton/unlisted.dll"])

            strict = vrb.check_runtime_bundle(
                manifest_path=manifest_path,
                bundle_dir=bundle_dir,
                repo_root=None,
                strict_extra=True,
            )
            self.assertFalse(strict["ok"])

    def test_fetch_url_zip_and_wrapped_targz_with_auth_and_atomic_rollback(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            manifest_path, src_bundle, payloads = _make_mini_manifest_and_bundle(tmp)

            # 1. Build a flat .zip archive (including harmless legacy bundle_manifest.json).
            zip_path = tmp / "bundle_flat.zip"
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for rel, raw in payloads.items():
                    zf.writestr(rel, raw)
                zf.writestr("bundle_manifest.json", b'{"legacy": true}')
            zip_sha = vrb.compute_sha256(zip_path)

            dest_zip = tmp / "installed_from_zip"
            res_zip = vrb.fetch_and_verify_runtime_bundle(
                zip_path.as_uri(),
                manifest_path=manifest_path,
                bundle_dir=dest_zip,
                repo_root=None,
                archive_sha256=zip_sha,
            )
            self.assertTrue(res_zip["ok"])
            self.assertEqual(res_zip["verified_files"], len(payloads))
            self.assertFalse((dest_zip / "bundle_manifest.json").exists())

            # 2. Build a single-wrapper-directory .tar.gz archive & verify HTTPS Bearer token header.
            tgz_path = tmp / "bundle_wrapped.tar.gz"
            with tarfile.open(tgz_path, "w:gz") as tf:
                for rel, raw in payloads.items():
                    ti = tarfile.TarInfo(name=f"ma9-runtime-bundle-v1/{rel}")
                    ti.size = len(raw)
                    tf.addfile(ti, io.BytesIO(raw))

            captured_headers: dict[str, str] = {}

            def fake_https_download(url, dest_file, *, headers, timeout, max_download_bytes):
                captured_headers.update(headers)
                data = tgz_path.read_bytes()
                dest_file.write_bytes(data)
                return len(data)

            dest_tgz = tmp / "installed_from_tgz"
            with mock.patch.dict(os.environ, {"TEST_BUNDLE_TOKEN": "secret-token-123"}):
                res_tgz = vrb.fetch_and_verify_runtime_bundle(
                    "https://artifacts.example.internal/ma9/runtime-bundle.tar.gz",
                    manifest_path=manifest_path,
                    bundle_dir=dest_tgz,
                    repo_root=None,
                    token_env="TEST_BUNDLE_TOKEN",
                    download_fn=fake_https_download,
                )
            self.assertTrue(res_tgz["ok"])
            self.assertEqual(captured_headers.get("Authorization"), "Bearer secret-token-123")
            self.assertEqual(res_tgz["verified_files"], len(payloads))

            # 3. Corrupted archive download MUST NOT damage an already-installed valid bundle!
            bad_zip = tmp / "corrupted.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                for rel, raw in payloads.items():
                    zf.writestr(rel, raw + (b"X" if rel.endswith("MaaFramework.dll") else b""))

            with self.assertRaisesRegex(ValueError, "failed manifest SHA-256/size verification"):
                vrb.fetch_and_verify_runtime_bundle(
                    bad_zip.as_uri(),
                    manifest_path=manifest_path,
                    bundle_dir=dest_tgz,
                    repo_root=None,
                )
            still_valid = vrb.check_runtime_bundle(
                manifest_path=manifest_path,
                bundle_dir=dest_tgz,
                repo_root=None,
                strict_extra=True,
            )
            self.assertTrue(still_valid["ok"], "Existing valid bundle must remain intact on failed fetch")

    def test_fetch_url_rejects_plaintext_http_zip_slip_symlinks_and_smuggled_files(self):
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            manifest_path, _, payloads = _make_mini_manifest_and_bundle(tmp)
            dest = tmp / "target"

            # 1. Plaintext HTTP rejected unless --allow-http is explicit.
            with self.assertRaisesRegex(ValueError, "Plaintext HTTP URL rejected"):
                vrb.validate_fetch_url("http://mirror.local/bundle.zip", allow_http=False)
            self.assertEqual(
                vrb.validate_fetch_url("http://mirror.local/bundle.zip", allow_http=True),
                "http://mirror.local/bundle.zip",
            )

            # 2. Zip Slip traversal entry rejected before touching disk outside staging.
            slip_zip = tmp / "slip.zip"
            with zipfile.ZipFile(slip_zip, "w") as zf:
                for rel, raw in payloads.items():
                    zf.writestr(rel, raw)
                zf.writestr("../../escaped.dll", b"pwn")
            with self.assertRaisesRegex(ValueError, "traversal"):
                vrb.fetch_and_verify_runtime_bundle(
                    slip_zip.as_uri(),
                    manifest_path=manifest_path,
                    bundle_dir=dest,
                    repo_root=None,
                )
            self.assertFalse((tmp / "escaped.dll").exists())

            # 3. TAR symlink entry rejected fail-closed.
            sym_tar = tmp / "symlink.tar"
            with tarfile.open(sym_tar, "w") as tf:
                sym = tarfile.TarInfo(name="native-cohort/link.dll")
                sym.type = tarfile.SYMTYPE
                sym.linkname = "/etc/passwd"
                tf.addfile(sym)
            with self.assertRaisesRegex(ValueError, "symlink"):
                vrb.fetch_and_verify_runtime_bundle(
                    sym_tar.as_uri(),
                    manifest_path=manifest_path,
                    bundle_dir=dest,
                    repo_root=None,
                )

            # 4. Smuggled unlisted binary inside valid directory prefix rejected fail-closed.
            smuggled_zip = tmp / "smuggled.zip"
            with zipfile.ZipFile(smuggled_zip, "w") as zf:
                for rel, raw in payloads.items():
                    zf.writestr(rel, raw)
                zf.writestr("native-cohort/extra_trojan.dll", b"MZ-trojan")
            with self.assertRaisesRegex(ValueError, "unlisted/unexpected"):
                vrb.fetch_and_verify_runtime_bundle(
                    smuggled_zip.as_uri(),
                    manifest_path=manifest_path,
                    bundle_dir=dest,
                    repo_root=None,
                )

    def test_cli_exit_codes_and_json_contract(self):
        cmd_contract = [
            sys.executable,
            "-X",
            "utf8",
            "-B",
            str(ROOT / "tools/verify_runtime_bundle.py"),
            "--check-contract",
            "--json",
        ]
        proc = subprocess.run(cmd_contract, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertTrue(doc["ok"] and doc["repo_pins_verified"])

        with tempfile.TemporaryDirectory() as tmp_str:
            missing_dir = Path(tmp_str) / "missing-bundle"
            cmd_fail = [
                sys.executable,
                "-X",
                "utf8",
                "-B",
                str(ROOT / "tools/verify_runtime_bundle.py"),
                "--check",
                "--bundle-dir",
                str(missing_dir),
            ]
            fail_proc = subprocess.run(cmd_fail, capture_output=True, text=True, timeout=30)
            self.assertEqual(fail_proc.returncode, 1)
            self.assertIn("--fetch-url", fail_proc.stderr)


if __name__ == "__main__":
    unittest.main()
