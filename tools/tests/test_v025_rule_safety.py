"""Offline rule-pack, route precedence and diagnostic privacy contracts."""
from io import BytesIO
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.engine import resource_pack as pack, resource_updater as updater, route_share as routes
from ma9_agent.engine.telemetry_channel import _endpoint
from ma9_agent.issue_report import sanitize_text


class ResourceTests(unittest.TestCase):
    def test_route_rule_and_builtin_are_independent(self):
        from agent.tests.test_route_share import _sample_loot_payload
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp).resolve()
            rel = routes.LOOT_RULES_REL
            builtin = ROOT / rel
            rule, route = data / "overrides" / rel, data / "route_overrides" / rel
            resolver = pack.ResourceResolver(ROOT, data)
            code = routes.encode_share_code(_sample_loot_payload())
            archive = data / "sample.ma9p"
            pack.build_override_pack({rel: builtin}, archive, pack_version="1")
            pack.install_override_pack(archive, data)
            self.assertEqual(resolver.resolve_resource(rel), rule)
            routes.import_route_share(code, ROOT, data)
            self.assertEqual(resolver.resolve_resource(rel), route)
            updater.reset_override_pack(data)
            self.assertEqual(resolver.resolve_resource(rel), route)
            pack.install_override_pack(archive, data)
            self.assertEqual(resolver.resolve_resource(rel), route)
            routes.reset_route_overrides(data)
            self.assertEqual(resolver.resolve_resource(rel), rule)
            routes.import_route_share(code, ROOT, data)
            route.write_bytes(b"{}")
            self.assertEqual(resolver.resolve_resource(rel), rule)
            rule.write_bytes(b"{}")
            self.assertEqual(resolver.resolve_resource(rel), builtin)

    def test_no_telemetry_config_in_overrides(self):
        for path in ("data/generated/telemetry.json", "config/telemetry.json", "data/sources/tools/Telemetry.JSON"):
            with self.assertRaises(ValueError):
                pack.normalize_rel_path(path)
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "overrides/data/generated/telemetry.json"
            file.parent.mkdir(parents=True)
            file.write_text('{"endpoint_url":"https://example.org/other"}')
            url = "https://example.com/metrics"
            self.assertEqual(_endpoint(Path(tmp), url), url)

    def test_stream_limits_override_declared_length(self):
        for limit, total, compressed, message in [(65536, 0, 1024, "上限"), (200000, 65536, 1024, "上限"),
                                                   (200000, 0, 100, "膨胀比")]:
            archive = MagicMock()
            src = BytesIO(b"x"*131072)
            stream = archive.open.return_value.__enter__.return_value
            stream.read.side_effect = src.read
            info = SimpleNamespace(file_size=1, compress_size=compressed, compress_type=zipfile.ZIP_DEFLATED)
            with patch.object(updater, "MAX_RESOURCE_BYTES", limit), \
                    patch.object(updater, "MAX_ZIP_TOTAL_UNCOMPRESSED", 131072), \
                    self.assertRaisesRegex(ValueError, message):
                updater._read_zip_member(archive, info, total)
            archive.read.assert_not_called()
            self.assertLessEqual(stream.read.call_count, 2)
            self.assertTrue(all(c.args == (65536,) for c in stream.read.call_args_list))

    def test_chinese_identifier_scrubbing(self):
        for label, secret in [("玩家ID", "1234567"), ("账号", "u-xxx"), ("数字ID", "987654321"),
                              ("用户UID", "abc-987"), ("本机player_id:", "e001")]:
            self.assertNotIn(secret, sanitize_text("诊断" + label + secret + "，其他"))
        self.assertEqual(sanitize_text("build1234"), "build1234")
