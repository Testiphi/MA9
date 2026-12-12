"""Deterministic challenge UI and controller. Only generated frames, no ADB."""
from types import SimpleNamespace

import numpy as np

from ma9_agent.duel_lineup_slot import SLOT_PITCH, PANEL_RIGHT_BASE, observe_lineup_slot
from ma9_agent.duel_vehicle_runtime import CLASS_X
from test_duel_slot_selection import SLOT_FRAMES, title_row


class Job:
    def __init__(self, ok=True):
        self.succeeded = ok

    def wait(self):
        return self


class AttackReplay:
    def __init__(self, catalog, *, slot=1):
        self.catalog = {row["id"]: row for row in catalog}
        self.tasker = SimpleNamespace(controller=self, stopping=False)
        self.slot = slot
        self.page = "lineup"
        self.assigned = {}
        self.clicks = []
        self.swipes = []
        self.unexpected = []
        self.scans = []
        self.frames = 0
        self.rows = []
        self.target = None
        self.hook = lambda event: None
        self.template_hit = True
        self.fail_click = None

    def run_recognition_direct(self, *args):
        self.hook("template")
        return SimpleNamespace(hit=self.template_hit)

    def post_click(self, x, y):
        self.clicks.append((x, y))
        if len(self.clicks) == self.fail_click:
            return Job(False)
        if self.page == "lineup":
            evidence = observe_lineup_slot(SLOT_FRAMES[self.slot])["evidence"]
            bx, by, w, h = evidence["button"]["box"]
            cell = next((c for c in evidence["cells"] if c["left"] <= x <= c["right"]), None)
            if y == 394 and cell and not cell["expanded"]:
                self.slot = cell["slot"]
            elif (x, y) == (bx + w // 2, by + h // 2):
                self.page = "garage"
            else:
                self.unexpected.append((x, y))
        elif self.page == "garage" and y == 103 and x in CLASS_X.values():
            self.page = "list"
        elif self.page == "list" and (x, y) == (285, 273):
            self.page = "detail"
        elif self.page == "detail" and (x, y) == (1139, 658):
            self.assigned[self.slot] = self.target
            self.page = "lineup"
        else:
            self.unexpected.append((x, y))
        self.hook("click")
        return Job()

    def post_swipe(self, *args):
        self.swipes.append(args)
        return Job()

    def capture(self, _context):
        self.frames += 1
        self.hook("capture")
        frame = np.zeros((720, 1280, 3), np.uint8)
        if self.page == "lineup":
            frame = SLOT_FRAMES[self.slot].copy()
            right = PANEL_RIGHT_BASE + SLOT_PITCH * (self.slot - 1)
            car = self.assigned.get(self.slot)
            self.rows = [title_row("挑战"), title_row(
                "更换车辆" if car else "选择车辆", box=(right - 240, 505, 110, 26))]
            if car:
                self.rows.append(title_row(self.catalog[car]["title"], box=(right - 305, 214, 230, 28)))
        elif self.page in ("garage", "list"):
            self.rows = [title_row("车辆选择", box=(62, 73, 140, 28))]
            if self.page == "list":
                make, model = self.catalog[self.target]["title"].split(" ", 1)
                self.rows += [title_row(make, box=(104, 325, 116, 22)),
                              title_row(model, box=(104, 354, 240, 22)),
                              title_row("3,900/4,000", box=(120, 206, 140, 25))]
                for i in range(5):
                    frame[183, 115 + 18 * i] = (30, 206, 209)
        elif self.page == "detail":
            frame[625:690, 1045:1235] = (20, 240, 180)
            for i in range(5):
                frame[95, 180 + 24 * i] = (30, 206, 209)
            self.rows = [title_row(self.catalog[self.target]["title"], box=(170, 105, 248, 30)),
                         title_row("3,900/4,000", box=(925, 113, 148, 28)),
                         title_row("选择", box=(1090, 632, 94, 29))]
        else:
            self.rows = [title_row("动画")]
        self.frame = frame
        self.hook("render")
        return self.frame

    def ocr(self, _context, _frame, roi):
        self.roi = roi
        self.hook("ocr")
        x, y, w, h = roi
        def inside(box):
            l, t, width, height = box
            return x <= l + width / 2 < x + w and y <= t + height / 2 < y + h
        return [r for r in self.rows if inside(r["box"])]

    def scan(self, _ctx, vehicle_class, _catalog, **options):
        assert self.page == "garage"
        vid = options["target_id"]
        self.scans.append(dict(options, vehicle_class=vehicle_class))
        self.assigned[self.slot] = vid
        self.page = "lineup"
        self.hook("scan")
        car = dict(id=vid)
        return dict(status="assigned", assignment_complete=True, detail_vehicle=car,
                    detail_rechecked=True, selected_card=dict(vehicle=car), lineup_identity=dict(vehicle=car))

    def options(self):
        return dict(capture_fn=self.capture, ocr_fn=self.ocr, scan_fn=self.scan,
                    sleep=lambda _: self.hook("wait"))
