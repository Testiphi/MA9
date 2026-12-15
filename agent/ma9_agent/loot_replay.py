"""Daily loot human routes in 1280x720 controller coordinates."""
from copy import deepcopy

from .race_controller import TDControlCommand

ROUTE = "daily_ktm_rail_v1"
ACTIONS = [
    {"op": "swipe_right", "progress": 7, "ms": 2647.548, "xy": [687, 346], "duration_ms": 135.705, "end": [842, 324], "anchor_ms": 2655},
    {"op": "nitro", "progress": 10, "ms": 3611.687, "xy": [1004, 528]},
    {"op": "nitro", "progress": 13, "ms": 4563.812, "xy": [1013, 518]},
    {"op": "hold", "progress": 30, "ms": 8023.877, "xy": [276, 473], "duration_ms": 1539.645, "anchor_ms": 7889},
    {"op": "nitro", "progress": 38, "ms": 9803.27, "xy": [1074, 458]},
    {"op": "nitro", "progress": 39, "ms": 9955.243, "xy": [1078, 458]},
    {"op": "nitro", "progress": 40, "ms": 10079.264, "xy": [1078, 458]},
    {"op": "hold", "progress": 41, "ms": 10687.426, "xy": [265, 448], "duration_ms": 1936.296},
    {"op": "nitro", "progress": 51, "ms": 12855.307, "xy": [943, 442]},
    {"op": "nitro", "progress": 51, "ms": 12991.752, "xy": [942, 442]},
    {"op": "tap_cut", "progress": 70, "ms": 16875.38, "xy": [314, 438], "duration_ms": 120.077, "anchor_ms": 16767},
    {"op": "nitro", "progress": 74, "ms": 17528.0, "xy": [1054, 425]},
    {"op": "swipe_left", "progress": 77, "ms": 17979.542, "xy": [690, 325], "duration_ms": 95.951, "end": [329, 270]},
    {"op": "nitro", "progress": 80, "ms": 18583.378, "xy": [1021, 385]},
]


LEAP_ROUTE = "daily_ktm_leap_v1"
LEAP_1738_ROUTE = "daily_ktm_leap_1738_jump19shift"
LEAP_SHARED_ACTIONS = [
    {"op": "nitro", "progress": 9, "ms": 3401.161, "xy": [1090, 538], "anchor_ms": 3344},
    {"op": "nitro", "progress": 9, "ms": 3573.043, "xy": [1090, 538]},
    {"op": "swipe_right", "progress": 20, "ms": 5920.853, "xy": [701, 317], "duration_ms": 199.928, "end": [970, 246], "anchor_ms": 5903},
    {"op": "tap_cut", "progress": 31, "ms": 8412.945, "xy": [278, 476], "duration_ms": 160.13, "anchor_ms": 8300},
    {"op": "nitro", "progress": 33, "ms": 8800.832, "xy": [1131, 475]},
    {"op": "nitro", "progress": 37, "ms": 9632.734, "xy": [1131, 474]},
    {"op": "tap_cut", "progress": 45, "ms": 11346.323, "xy": [216, 510], "duration_ms": 74.795, "anchor_ms": 11196},
    {"op": "nitro", "progress": 47, "ms": 11601.433, "xy": [1066, 469]},
    {"op": "nitro", "progress": 47, "ms": 11732.774, "xy": [1068, 466]},
    {"op": "nitro", "progress": 48, "ms": 11860.637, "xy": [1069, 466]},
    {"op": "tap_cut", "progress": 55, "ms": 13464.645, "xy": [221, 529], "duration_ms": 100.037, "anchor_ms": 13309},
    {"op": "nitro", "progress": 57, "ms": 13832.669, "xy": [1075, 458]},
    {"op": "nitro", "progress": 62, "ms": 14725.076, "xy": [1213, 458]},
]


# Only the middle five actions differ from the shared D-class route.
LEAP_1738_ACTIONS = [
    *LEAP_SHARED_ACTIONS[:2],
    {**LEAP_SHARED_ACTIONS[2], "progress": 19},
    {**LEAP_SHARED_ACTIONS[3], "ms": 8812.945},
    {**LEAP_SHARED_ACTIONS[4], "ms": 9200.832},
    {**LEAP_SHARED_ACTIONS[5], "ms": 10032.734},
    {**LEAP_SHARED_ACTIONS[6], "duration_ms": 90},
    *LEAP_SHARED_ACTIONS[7:],
]


def matches(strategy, car):
    return ((strategy.get("event_id"), strategy.get("city"), strategy.get("track"))
            in ((2,"大桥海湾","喧闹铁路"),(45,"神山垭口","信仰之跃"))
            and strategy.get("status")=="verified_live"
            and car.get("grade")=="D"
            and ((type(car.get("rating")) is int and car["rating"]>0)
                 or (strategy["event_id"]==45 and car.get("rating") is None
                     and car.get("vehicle_title")=="DS AUTOMOBILES DS E TENSE"
                     and car.get("verified_ds_detail") is True))
            and car.get("vehicle_title") in ("KTM X BOW GTX","NISSAN LEAF NISMO RC",
                                             "CHEVROLET CAMARO ZL1 50TH EDITION","DS AUTOMOBILES DS E TENSE"))


def daily_replay(strategy, car, map_source):
    if not strategy or not matches(strategy, car):
        return None
    dedicated = (strategy["event_id"] == 45 and car["vehicle_title"] == "KTM X BOW GTX"
                 and car["rating"] == 1738)
    if dedicated and map_source not in ("loading_ocr", "loading_ocr_weekly"):
        return None
    return LootReplay(strategy["event_id"], ktm_1738=dedicated)


class LootReplay:
    def __init__(self, event_id=2, *, ktm_1738=False):
        if event_id not in (2,45):
            raise ValueError("unknown loot route")
        leap = event_id == 45
        if ktm_1738 and not leap:
            raise ValueError("KTM 1738 route requires Leap of Faith")
        self.route = LEAP_1738_ROUTE if ktm_1738 else LEAP_ROUTE if leap else ROUTE
        self.gestures=deepcopy(LEAP_1738_ACTIONS if ktm_1738 else LEAP_SHARED_ACTIONS if leap else ACTIONS)
        self.index=0
        self.fired=0
        self.offset=None
        self.release=None
        self.log=[]
        self.plan=dict(city="神山垭口" if leap else "大桥海湾",track="信仰之跃" if leap else "喧闹铁路",
                       event_id=event_id,status=LEAP_ROUTE if leap else ROUTE,
                       actions=self.gestures,
                       viewport=[1280,720])

    def step(self,ms,p,valid,act):
        cmd=TDControlCommand(source=self.plan["status"])
        if self.release is not None:
            if act.drift_held and ms<self.release and valid:
                cmd.drift_cmd="hold"
                return cmd
            self.release=None
            return cmd
        if not valid or self.index>=len(self.gestures):
            return cmd
        i=self.index
        g=self.gestures[i]
        start=g
        if "anchor_ms" in g and self.offset is None:
            anchor,reference=g["progress"],g["anchor_ms"]
            if p<anchor:
                return cmd
            self.offset=ms-reference
        if ms<start["ms"]+self.offset:
            return cmd
        self.index+=1
        if self.index<len(self.gestures) and "anchor_ms" in self.gestures[self.index]:
            self.offset=None
        if abs(p-start["progress"])>5:
            self.log.append([i,ms,p,"skipped"])
            return cmd
        self.fired+=1
        cmd.reasons=[("leap" if self.plan["event_id"]==45 else "rail")+f"_{i+1}"]
        self.log.append([i,ms,p,"fired"])
        a=tuple(g["xy"])
        if g["op"].startswith("swipe"):
            cmd.route_cmd=g["op"]
            b=tuple(g["end"])
            act.coords[cmd.route_cmd+"_from"]=a
            act.coords[cmd.route_cmd+"_to"]=b
            act.swipe_duration_ms=round(g["duration_ms"])
        elif g["op"]=="hold":
            act.coords["brake_drift"]=a
            cmd.drift_cmd="hold"
            self.release=ms+g["duration_ms"]
        elif g["op"]=="tap_cut":
            act.coords["brake_drift"]=a
            act.nitro_cut_hold_s=g["duration_ms"]/1000
            cmd.drift_cmd="tap_cut"
        else:
            act.coords["nitro"]=a
            cmd.nitro_cmd="tap_1"
        return cmd
