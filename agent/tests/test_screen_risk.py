"""The wrapped trial description may explain exactly one OCR row."""
import json
from unittest import TestCase

from test_popup_marks import SAMPLE, VETOES, cv2, np, word
from ma9_agent.engine.screen_risk import wrapped_trial_row
from ma9_agent.engine.evidence import Risk, assess_risk
from ma9_agent.screen_risk import daily_loot_bg_risk_rows
from ma9_agent.viewport import bind_capture


class WrappedTrial(TestCase):
    def test_recorded_geometry_and_conflicts(self):
        frame = cv2.imdecode(np.fromfile(SAMPLE, np.uint8), 1)
        rows = json.loads(SAMPLE.with_suffix(".ocr.json").read_bytes())["lines"]
        head = next(r for r in rows if r["text"].endswith("购买准"))
        tail = next(r for r in rows if r["text"] == "备。")
        self.assertIs(wrapped_trial_row(rows, frame), head)
        filtered = daily_loot_bg_risk_rows(rows, frame)
        self.assertEqual(filtered, [r for r in rows if r is not head])
        self.assertIs(daily_loot_bg_risk_rows(rows, frame, bgr=False), rows)
        self.assertEqual(assess_risk(rows, frame, explained=(head,)).level, Risk.CLEAR)
        self.assertEqual(assess_risk(rows, frame).level, Risk.OFFER)
        rest = [r for r in rows if r is not tail]
        for altered in ([], [tail, tail], [dict(tail, confidence=.4)], [dict(tail, text="备。购买")],
                        [dict(tail, box=[tail["box"][0]+tail["box"][2], *tail["box"][1:]])]):
            self.assertIsNone(wrapped_trial_row(rest+altered, frame))
        for cue in VETOES:
            conflict = rows+[dict(word(cue, 780, 390), confidence=.05)]
            self.assertIsNone(wrapped_trial_row(conflict, frame), cue)
            self.assertIs(daily_loot_bg_risk_rows(conflict, frame), conflict, cue)
        x, y, w, h = head["box"]
        self.assertIsNone(wrapped_trial_row(rows, bind_capture(frame.copy(), overlay=(x, y, x+w, y+h))))
        for color in ((225, 135, 18), (0, 245, 199)):
            bad = frame.copy()
            bad[y:y+h, x+w-4*h:x+w] = color
            self.assertIsNone(wrapped_trial_row(rows, bad))
