"""Only matched trial narrative rows can explain spending cues."""
import json
from unittest import TestCase

from test_popup_marks import SAMPLE, VETOES, cv2, np, read, word
from ma9_agent.engine.gallery_ticket import _TRIAL_INTRO
from ma9_agent.engine.screen_risk import wrapped_trial_row
from ma9_agent.engine.evidence import Risk, assess_risk
from ma9_agent.screen_risk import daily_loot_bg_risk_rows
from ma9_agent.viewport import bind_capture


class WrappedTrial(TestCase):
    def test_gallery_line_breaks_and_moving_overlay(self):
        frame = cv2.imdecode(np.fromfile(SAMPLE, np.uint8), 1)
        h, width = frame.shape[:2]
        rows = json.loads(SAMPLE.with_suffix(".ocr.json").read_bytes())["lines"]
        head = next(r for r in rows if r["text"].startswith("试驾免费试驾"))
        tail = next(r for r in rows if r["text"] == "备。")
        base = [r for r in rows if r not in (head, tail) and r["text"] != "M9"]
        for suffix in ("备", "购买准备", "做好购买准备", "时卡包做好购买准备"):
            prefix = _TRIAL_INTRO.removesuffix(suffix)
            lines = []
            for row, text in ((head, prefix), (tail, suffix+"。")):
                x, y, _, height = row["box"]
                lines.append(dict(row, text=text, confidence=.86, box=[x, y, round(.77*height*len(text)), height]))
            for pos in (.08, .50, .88):
                extra = [word("M9", width-38, round(h*pos)), word("已完成", width//2, h//5),
                         dict(text="同步中", confidence=.7)]
                variant = base + [lines[1], *extra, lines[0]]
                seen = read(frame, variant)
                self.assertEqual((seen.page, seen.risk.level), ("daily_gallery", Risk.CLEAR), (suffix, pos))
                self.assertTrue(all(r in lines for r in seen.read.explained))
                self.assertEqual(seen.raw.level, Risk.OFFER)
            for cue in (*VETOES, "进入", "领取"):
                conflict = variant + [dict(word(cue, width//2, round(.54*h)), confidence=.05)]
                self.assertIs(daily_loot_bg_risk_rows(conflict, frame), conflict, (suffix, cue))
            for control in ("进入", "领取"):
                target = next(r for r in base if r["text"] == control)
                moved = [*base, lines[0], dict(lines[1], box=target["box"])]
                self.assertIs(daily_loot_bg_risk_rows(moved, frame), moved)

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
