"""Choose the two timed cars of the daily qualifier, independently of TD attacks."""

from dataclasses import dataclass

from .duel_position import DuelPositionIndex
from .mea_strategy import MEAStrategyPlanner, ZONES, _track_tier_entries, zone_key_of


@dataclass(frozen=True)
class ExpertDefense:
    planner: MEAStrategyPlanner
    garage: DuelPositionIndex
    zone: str

    def plan(self, tracks, catalog, *, read_class=None):
        """Allocate tracks 4 and 5 jointly. A reference time is never a live rating."""
        if self.zone not in (*ZONES, "zone4", "zone5"):
            raise ValueError("未确认擂台赛区，未配置下防")
        zone = zone_key_of(self.zone)
        if not tracks.get("complete") or len(tracks.get("tracks", [])) != 5:
            raise ValueError("未能确认下防的五张赛道")
        order = [(t["big"], t["small"]) for t in tracks["tracks"]]
        if len(set(order)) != 5 or not all(big and small for big, small in order):
            raise ValueError("下防赛道不完整或重复")
        maps = order[-2:]
        vehicles = {v["id"]: v for v in catalog}
        eligible = set()
        for pair in maps:
            entries = _track_tier_entries(self.planner.tracks_by_pair.get(pair), zone, "高手")
            for entry in entries:
                vid = entry["vehicle_id"]
                meta = self.planner.cars_by_id.get(vid)
                car = vehicles.get(vid)
                if (car and meta and car["class"] != "D" and car["class"] == meta["class"]
                        and car["title"] == meta["title"]):
                    eligible.add(vid)
        confirmed = {vid: r for vid, r in self.garage.cars.items()
                     if vid in eligible and vehicles[vid]["class"] == r.grade}
        stars = {vid: r.estimate_stars for vid, r in confirmed.items() if r.estimate_stars}

        def allocate(ids):
            if len(ids) < 2:
                return None
            result = self.planner.plan_lineup(maps, zone, ids, tier="高手", stars_map=stars, limit=1)
            if not result["complete"]:
                return None
            pair = result["plans"][0]["slots"]
            if (len(pair) != 2 or len({s["vehicle_id"] for s in pair}) != 2
                    or any(s["vehicle_id"] not in ids or not s.get("time")
                           or (s["track"]["big"], s["track"]["small"]) != track
                           for s, track in zip(pair, maps))):
                return None
            return pair

        observed = {}
        pair = allocate(set(confirmed))
        if pair is None and read_class is not None:
            # No usable export. Survey only classes with actual expert entries
            # for these two tracks, without guessing ownership or saving a garage.
            for grade in sorted({vehicles[vid]["class"] for vid in eligible}):
                for card in read_class(grade):
                    v = card.get("vehicle") or {}
                    vid = v.get("id")
                    if (vid in eligible and grade == card.get("class") == vehicles[vid]["class"]
                            and v.get("title") == vehicles[vid]["title"] and not card.get("prefix_of_longer_title")
                            and card.get("performance") and card["performance"][0]):
                        observed[vid] = card
            stars = {vid: c["stars_lit"] for vid, c in observed.items() if c.get("stars_lit")}
            pair = allocate(set(observed))
        if pair is None:
            raise ValueError("下防第 4、5 场没有两辆可核实的高手档车辆，请核对本账号车库和赛区")

        slots = []
        for index, pick in enumerate(pair, 4):
            vid = pick["vehicle_id"]
            card = observed.get(vid, {})
            rating, cap = card.get("performance", (None, None))
            slots.append(dict(
                slot=index, track=pick["track"], vehicle_id=vid, vehicle=vehicles[vid]["title"],
                **{"class": vehicles[vid]["class"]}, tier="高手", zone=zone,
                reference_seconds=pick["time"], performance=rating, max_performance=cap,
                stars_lit=card.get("stars_lit") if card else confirmed[vid].stars,
                star_slots=card.get("star_slots"), planning_stars=stars.get(vid),
                strength={"tier_limit": cap}, requires_detail_verification=True,
            ))
        return slots
