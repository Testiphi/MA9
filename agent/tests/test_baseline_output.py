import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ma9_baseline_main import configure_output


class PackagedOutput(unittest.TestCase):
    def test_redirected_windows_streams_handle_ocr_and_car_names(self):
        raw = [io.BytesIO(), io.BytesIO()]
        streams = [io.TextIOWrapper(file, encoding="gbk") for file in raw]
        message = "赛事 · Á · Citroën · ⚑"
        with patch.object(sys, "stdout", streams[0]), patch.object(sys, "stderr", streams[1]):
            configure_output()
            for stream in streams:
                print(message, file=stream, flush=True)
        self.assertEqual([file.getvalue().decode("utf8").strip() for file in raw], [message, message])
        with patch.object(sys, "stdout", None), patch.object(sys, "stderr", io.StringIO()):
            configure_output()
