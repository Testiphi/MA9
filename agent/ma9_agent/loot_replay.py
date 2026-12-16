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


PARIS_ROUTE = "daily_ktm_paris_v1"


def paris_gestures():
    """Game clock and progress from the 33.574 s KTM run, coordinates for MA9.

    The video shows contact highlights, not touch coordinates. TD selection
    animations trail the input, so issue the swipe inside the visible fork.
    """
    gestures = []

    def add(op, p, ms, duration=None, anchor=None):
        xy = [1070, 539] if op == "nitro" else [219, 540]
        item = dict(op=op, progress=p, ms=ms, xy=xy)
        if op.startswith("swipe"):
            item.update(xy=[640, 334], end=[899 if op == "swipe_right" else 381, 315])
        if duration is not None:
            item["duration_ms"] = duration
        if anchor is not None:
            item["anchor_ms"] = anchor
        gestures.append(item)

    add("nitro", 2, 2191, anchor=1941)
    add("nitro", 2, 2391)
    add("hold", 15, 6891, 5217, 6741)
    add("swipe_right", 27, 11291, 105, 11091)
    add("nitro", 29, 12241)
    add("nitro", 30, 12391)
    add("nitro", 30, 12592)
    add("hold", 33, 13499, 117, 13399)
    add("nitro", 33, 13603)
    add("swipe_left", 35, 14249, 100, 14049)
    add("nitro", 36, 14399)
    add("hold", 39, 15349, 83, 15299)
    for p, ms in ((39, 15399), (39, 15549), (40, 15699), (40, 15799), (41, 15949)):
        add("nitro", p, ms)
    add("hold", 45, 16949, 167, 16949)
    add("nitro", 45, 17149)
    add("hold", 47, 17549, 100)
    add("nitro", 47, 17649)
    add("hold", 48, 17949, 83)
    add("nitro", 49, 18049)
    add("nitro", 51, 18799)
    add("hold", 56, 20549, 183, 20249)
    add("nitro", 57, 20699)
    add("nitro", 57, 20799)
    add("swipe_left", 58, 20949, 110)
    add("hold", 72, 24999, 2400, 24849)
    add("nitro", 79, 27599)
    add("nitro", 80, 27799)
    add("hold", 85, 29449, 183, 29249)
    add("nitro", 86, 29599)
    add("nitro", 89, 30499)
    return gestures


def matches(strategy, car):
    if strategy.get("event_id") == 50:
        return (strategy.get("city") == "明珠港口" and strategy.get("track") == "东方巴黎"
                and strategy.get("status") == "verified_live"
                and car.get("vehicle_title") == "KTM X BOW GTX" and car.get("grade") == "D"
                and type(car.get("rating")) is int and car["rating"] > 0)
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
    if (dedicated or strategy["event_id"] == 50) and map_source not in ("loading_ocr", "loading_ocr_weekly"):
        return None
    return LootReplay(strategy["event_id"], ktm_1738=dedicated)


class LootReplay:
    def __init__(self, event_id=2, *, ktm_1738=False):
        if event_id not in (2,45,50):
            raise ValueError("unknown loot route")
        leap = event_id == 45
        if ktm_1738 and not leap:
            raise ValueError("KTM 1738 route requires Leap of Faith")
        city, track, status = {
            2: ("大桥海湾", "喧闹铁路", ROUTE),
            45: ("神山垭口", "信仰之跃", LEAP_ROUTE),
            50: ("明珠港口", "东方巴黎", PARIS_ROUTE),
        }[event_id]
        self.route = LEAP_1738_ROUTE if ktm_1738 else status
        if event_id == 50:
            self.gestures = paris_gestures()
        else:
            self.gestures=deepcopy(LEAP_1738_ACTIONS if ktm_1738 else LEAP_SHARED_ACTIONS if leap else ACTIONS)
        self.index=0
        self.fired=0
        self.offset=None
        self.release=None
        self.log=[]
        self.plan=dict(city=city,track=track,event_id=event_id,status=status,
                       actions=self.gestures,
                       viewport=[1280,720])

    def step(self,ms,p,valid,act):
        cmd=TDControlCommand(source=self.plan["status"])
        if self.release is not None:
            if act.drift_held and ms<self.release and valid:
                cmd.drift_cmd="hold"
                # Paris uses independent brake, TD and nitro contacts.
                if self.route != PARIS_ROUTE:
                    return cmd
            else:
                self.release=None
                if self.route != PARIS_ROUTE:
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
        cmd.reasons=[{2:"rail",45:"leap",50:"paris"}[self.plan["event_id"]]+f"_{i+1}"]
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
