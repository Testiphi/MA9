"""Daily loot KTM route for Railroad Bustle, in 1280x720 controller coordinates."""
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


def matches(strategy, car):
    return (strategy.get("event_id")==2 and strategy.get("track")=="喧闹铁路"
            and strategy.get("city")=="大桥海湾" and strategy.get("status")=="verified_live"
            and car.get("grade")=="D" and type(car.get("rating")) is int and car["rating"]>0
            and car.get("vehicle_title") in ("KTM X BOW GTX","NISSAN LEAF NISMO RC",
                                             "CHEVROLET CAMARO ZL1 50TH EDITION","DS AUTOMOBILES DS E TENSE"))


class LootReplay:
    def __init__(self):
        self.gestures=deepcopy(ACTIONS)
        self.index=0
        self.fired=0
        self.offset=None
        self.release=None
        self.log=[]
        self.plan=dict(city="大桥海湾",track="喧闹铁路",event_id=2,status=ROUTE,
                       actions=self.gestures,
                       viewport=[1280,720])

    def step(self,ms,p,valid,act):
        cmd=TDControlCommand(source=ROUTE)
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
        cmd.reasons=[f"rail_{i+1}"]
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
