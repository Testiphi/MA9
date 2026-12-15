"""Local win receipts, scoped to one exact version of a scouted route."""
import json
from pathlib import Path

from .gauntlet_trial import fingerprint


def _folder(root):
    return Path(root) / "config" / "gauntlet-route-wins"


def record_win(root, doc, evidence, race):
    from .td_race_adapter import compute_strategy_fingerprint
    if not doc or doc.get("status") != "scouted" or not doc.get("actions"):
        return False
    pre = evidence.get("pre_race") or {}
    pair = (doc["city"], doc["track"])
    digest = fingerprint(doc)
    if not (evidence.get("series") == "attack" and evidence.get("won") is True
            and pre.get("slot") == evidence.get("slot") in range(1,6)
            and pre.get("binding") == "matched" and pre.get("status") == "scouted"
            and pre.get("track") == "/".join(pair) and pre.get("event_id") == doc["event_id"]
            and pre.get("strategy_hash") == digest[:12]
            and race.get("strategy_sha256_12") == compute_strategy_fingerprint(doc)
            and race.get("fired_actions",0) > 0 and race.get("fallback_takeover_triggered") is False):
        return False
    for field in ("city", "track"):
        value = evidence.get(field)
        if field == "city" and evidence.get("track") == doc["track"]:
            value = {"櫻花港":"樱花港", "神山亚口":"神山垭口"}.get(value,value)
        if value and value.rstrip("！!") != doc[field].rstrip("！!"):
            return False
    folder = _folder(root)
    folder.mkdir(parents=True, exist_ok=True)
    receipt = dict(sha256=digest, city=pair[0], track=pair[1], event_id=doc["event_id"],
                   status="verified_live", won=True, slot=pre["slot"], actions=race["fired_actions"])
    try:
        with (folder / (digest+".json")).open("x",encoding="utf8") as out:
            json.dump(receipt,out,ensure_ascii=False)
    except FileExistsError:
        return False
    return True


def apply_wins(root, catalog):
    folder = _folder(root)
    if not folder.is_dir():
        return catalog
    for tracks in catalog.bundle["tracks"].values():
        for doc in tracks.values():
            if doc.get("status") != "scouted":
                continue
            digest = fingerprint(doc)
            try:
                r = json.loads((folder/(digest+".json")).read_bytes())
                if (r["sha256"] == digest and r["won"] is True and r["status"] == "verified_live"
                        and r["actions"] > 0 and r["slot"] in range(1,6)
                        and all(r[k] == doc[k] for k in ("city","track","event_id"))):
                    doc["status"] = "verified_live"
            except (OSError, ValueError, KeyError, TypeError):
                continue
    catalog.bundle["status_counts"] = catalog.status_counts()
    return catalog
