import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ma9_agent.remote_config import load_patch, resolve_patch


class RemoteTests(unittest.TestCase):
    def test_merge(self):
        local = dict(race=dict(max_retry=1, other=True), keep=42)
        merged = resolve_patch(local, {"race": {"max_retry": 2, "command": "ignored"}, "keep": 0})
        self.assertEqual(merged["race"], dict(max_retry=2, other=True))
        self.assertEqual(resolve_patch(local, {"race.max_retry": True}), local)
        self.assertEqual(local["race"]["max_retry"], 1)

    def test_off_cache_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cfg = root / "config"
            cfg.mkdir()
            fetch = Mock(return_value=(200, "test", {"race.max_retry": 2, "race.command": "ignored"}))
            self.assertFalse(load_patch(root, fetch=fetch))
            fetch.assert_not_called()
            (cfg/"remote_config.json").write_text('{"enabled":true,"url":"https://example.invalid"}')
            with self.assertLogs("ma9.CFG") as logs:
                result = load_patch(root, fetch=fetch, now=lambda: 10, dry_run=True)
            self.assertIn("CFG-002", logs.output[0])
            self.assertFalse((cfg/"remote_patch.json").exists())
            self.assertEqual(load_patch(root, fetch=fetch, now=lambda: 11), result)
            fetch.return_value = (304, None, None)
            self.assertEqual(load_patch(root, fetch=fetch, now=lambda: 30), result)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(load_patch(root, fetch=fetch, now=lambda: 4000), result)
            fetch.assert_called_with("https://example.invalid", etag="test")
            fetch.side_effect = TimeoutError
            self.assertFalse(load_patch(root, fetch=fetch, now=lambda: 8000))
