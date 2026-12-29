from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from ma9_agent.engine.car_picker import TrialCardReader
from test_engine_series import Table


class TrialLaunch(TestCase):
    def test_four_ready_cards(self):
        for dry, mismatch in ((0, False), (1, False), (3, False), (4, False), (4, True)):
            with self.subTest(dry=dry, mismatch=mismatch):
                self.run_pool(dry, mismatch)

    def run_pool(self, dry, mismatch):
        t = Table(self)
        base, = TrialCardReader(t.host.root, player_league="小白").read_visible(*t.boards["list"])
        (frame, rows), pool = t.boards["detail"], []
        for i in range(4):
            name = f"model{i}"
            point = (base.point[0] + i//2 * base.box[2], base.point[1] + i%2 * base.box[3])
            pool.append(replace(base, vehicle_id=name, title=name, score=base.score-i, point=point))
            t.after["list"][point] = name
            t.after[name] = {(40, 30): "list"} if i < dry else t.after["detail"]
            labels = {f"{base.score:,}": f"{base.score-i:,}", "4/4": "0/4" if dry == 3 and i == 1 else "4/4"}
            t.boards[name] = frame, [dict(r, text=labels.get(r["text"], r["text"])) for r in rows]

        def visible(reader, *args, **kwargs):
            reader.last_at_origin = reader.last_at_tail = True
            return pool

        def record(event, **fields):
            t.events.append((event, fields))
            if event == "choice" and fields["choice"] == "ready" and t.page in {c.title for c in pool[:dry]}:
                change = {"4,393": "4,392"} if mismatch and t.page == pool[0].title else {"4/4": "0/4"}
                t.boards[t.page] = frame, [dict(r, text=change.get(r["text"], r["text"])) for r in t.board()[1]]

        t.host.journal = record
        with patch.object(TrialCardReader, "read_visible", visible):
            outcome = t.run()
        expected = "choice:trial_exhaustion_unverified" if mismatch else "empty" if dry == 4 else "round"
        self.assertEqual(outcome.result, expected, t.events[-5:])
        self.assertEqual([pt for p, pt in t.taps if p == "list"], [c.point for c in pool[:dry+1]])
        self.assertEqual(len(t.phases), int(dry < 4))
        step = next(e for name, e in t.events if name == "picker_step")
        self.assertEqual((step["visible"], step["ready_count"], step["reason"]), (4, 4, "short_list_origin"))
