from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from tools.package_notices import FILES, stage, verify


class PackagedNotices(unittest.TestCase):
    def test_identical_verbatim_subset_on_both_hosts(self):
        root = Path(__file__).resolve().parents[2]
        with TemporaryDirectory() as temp:
            out = Path(temp)
            hashes, total = stage(root, out)
            self.assertEqual(set(hashes), set(FILES))
            self.assertEqual(total, sum((root / name).stat().st_size for name in FILES))
            self.assertEqual(len([f for f in out.rglob("*") if f.is_file()]), len(FILES))
            with ZipFile(BytesIO(), "w") as apk:
                for key in FILES:
                    apk.writestr("assets/ma9_bundle/" + key, (root / key).read_bytes())
                self.assertEqual(verify(root, out, apk, {"notice_sha256": hashes}), hashes)
                with self.assertRaises(ValueError):
                    verify(root, out, apk, {"notice_sha256": {}})
                (out / FILES[-1]).write_bytes(b"changed")
                with self.assertRaises(ValueError):
                    verify(root, out, apk, {"notice_sha256": hashes})
            with ZipFile(BytesIO(), "w") as apk:
                apk.writestr("assets/ma9_bundle/" + FILES[0], b"changed")
                with self.assertRaises(ValueError):
                    verify(root, archive=apk, metadata={"notice_sha256": hashes})
