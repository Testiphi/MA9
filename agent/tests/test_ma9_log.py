import sys
import shlex
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ma9_agent.ma9_log import make_logger, format_line


class LogTests(unittest.TestCase):
    def test_format(self):
        text = format_line("MPR", 1, "", dict(x="a b=c", y=True, z=1, empty="", url="PRIVATE"))
        self.assertEqual(shlex.split(text), ["[MA9][MPR-001]", "x=a b=c", "y=true",
                                            "z=1", "empty=", "url=redacted"])

    def test_codes(self):
        a, b = make_logger("TRK"), make_logger("PUP")
        with self.assertLogs("ma9") as out:
            a("a")
            b("b")
            a("again")
        self.assertIn("TRK-100", out.output[0])
        self.assertIn("PUP-100", out.output[1])
        self.assertIn("TRK-101", out.output[2])
