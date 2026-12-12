import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ma9_agent import ma9_pack as pack


class PackTests(unittest.TestCase):
    def test_roundtrip_collision_and_tamper(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(pack, "_key", return_value=7):
            root = Path(tmp) / "source"
            (root / "子目录").mkdir(parents=True)
            (root / "a").write_bytes(b"alpha")
            (root / "子目录/b").write_bytes(bytes(range(256)))
            dst = Path(tmp) / "test.ma9p"
            for mode in (False, True):
                meta = pack.build_pack(root, dst, compress=mode)
                self.assertEqual(meta, pack.read_meta(dst))
                self.assertEqual(len(pack.list_entries(dst)), 4)
                for file in root.rglob("*"):
                    if file.is_file():
                        self.assertEqual(pack.read_entry(dst, file.relative_to(root)), file.read_bytes())
                self.assertEqual(pack.verify_pack(dst), (True, []))
                with self.assertRaises(FileNotFoundError):
                    pack.read_entry(dst, "absent")
                raw = bytearray(dst.read_bytes())
                raw[-6] ^= 1
                dst.write_bytes(raw)
                self.assertIn("子目录/b", str(pack.verify_pack(dst)[1]))
                raw[35] ^= 1
                dst.write_bytes(raw)
                self.assertIn("CRC", str(pack.verify_pack(dst)[1]))

    def test_atomic_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "old"
            root = Path(tmp) / "src"
            root.mkdir()
            dst.write_bytes(b"original")
            with patch.object(pack.os, "replace", side_effect=OSError):
                with self.assertRaises(OSError):
                    pack.build_pack(root, dst)
            self.assertEqual(dst.read_bytes(), b"original")
            self.assertFalse(list(dst.parent.glob("*.tmp")))
