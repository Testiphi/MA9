"""Opt-in diagnostics. Only allowlisted values enter a bounded, best-effort transport."""
from __future__ import annotations

from collections import deque
import gzip
import json
from pathlib import Path
import queue
import re
import threading
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from .resource_updater import _NoRedirect, validate_https_rule_url

DEFAULT_URL = "https://racepick.cn/ma9-rules/telemetry/v1/report"
SCHEMA = "ma9-telemetry-envelope-v1"
LIMIT = 512 * 1024
_MODES = {"off": (), "abnormal": ("abnormal_snapshot",), "both": ("abnormal_snapshot", "race_tape")}
_LOCK = threading.Lock()
_QUEUE = queue.Queue(maxsize=32)
_worker = None

def _read(path):
    try:
        doc = json.loads(path.read_bytes())
        return doc if isinstance(doc, dict) else {}
    except Exception:
        return {}

def settings(root):
    cfg = _read(Path(root) / "config/telemetry.json")
    mode = cfg.get("mode")
    if cfg.get("enabled") is not True or not isinstance(mode, str) or mode not in _MODES:
        mode = "off"
    return dict(enabled=mode != "off", mode=mode, endpoint_url=cfg.get("endpoint_url", DEFAULT_URL))

def _replace(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)

def configure(root, mode, endpoint_url=None):
    root = Path(root)
    with _LOCK:
        url = validate_https_rule_url(endpoint_url) if endpoint_url is not None else settings(root)["endpoint_url"]
        mode = mode if mode in _MODES else "off"
        cfg = dict(enabled=mode != "off", mode=mode, endpoint_url=url)
        _replace(root / "config/telemetry.json", json.dumps(cfg).encode())
        return cfg

def _endpoint(root, url):
    # The rule pack can only supply a destination. Consent belongs to this device.
    if url == DEFAULT_URL and (root / "overrides/data/generated/telemetry.json").is_file():
        from .resource_pack import resolve_resource
        path = resolve_resource("data/generated/telemetry.json", bundle_root=root, data_root=root)
        if path.resolve() == (root / "overrides/data/generated/telemetry.json").resolve():
            url = _read(path).get("endpoint_url", url)
    return validate_https_rule_url(url)

def _deliver(root, envelope):
    cfg = settings(root)
    if envelope["kind"] not in _MODES[cfg["mode"]]:
        return
    raw = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) >= LIMIT:
        return
    path = root / "telemetry/outbox.jsonl"
    old = b""
    if path.is_file():
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - LIMIT))
            old = stream.read(LIMIT)
    data = old + raw + b"\n"
    if len(data) > LIMIT:
        data = data[-LIMIT-1:].partition(b"\n")[2]
    _replace(path, data)
    url = _endpoint(root, cfg["endpoint_url"])
    if settings(root) != cfg:
        return
    post = Request(url, gzip.compress(raw, mtime=0), {"Content-Type": "application/json", "Content-Encoding": "gzip"})
    try:
        with build_opener(_NoRedirect()).open(post, timeout=5):
            pass
    except HTTPError as error:
        error.close()

def _drain():
    while True:
        root, build, kwargs = _QUEUE.get()
        try:
            _deliver(root, build(**kwargs))
        except Exception:
            pass
        finally:
            del kwargs
            _QUEUE.task_done()

def _enqueue(root, build, **kwargs):
    global _worker
    try:
        root = Path(root)
        if build.__name__ not in _MODES[settings(root)["mode"]]:
            return False
        with _LOCK:
            if not _worker or not _worker.is_alive():
                _worker = threading.Thread(target=_drain, name="ma9-reports", daemon=True)
                _worker.start()
        _QUEUE.put_nowait((root, build, kwargs))
        return True
    except Exception:
        return False

_TASKS = set("daily.loot daily.hunt daily.hunt_native daily.cups daily.condition classic upper middle series "
             "series.trial series.weekend mp.classic".split())
_PAGES = set("home menu daily_gallery loot_hub loot_garage detail loading matching race solo_result rewards receipt mp_hub lobby unknown".split())
_STAGES = set("capture viewport page input transition business approach gallery_seek hub choose launch drive settle reconcile".split())
_EVENTS = set("job state page dispatch veto recover stage_result gallery_blocked choice route_bound track race end job_end campaign_end".split())
_LABELS = set("每日赛事 每日车辆战利品 比赛 开始 选择 车辆选择 继续 下一步 进入 领取 可领取 加载中 取消 关闭 车辆战利品 精选奖励".split())

def _number(n, limit=16384):
    return n if type(n) is int and 0 <= n <= limit else None

def _tag(value, allowed):
    return value if isinstance(value, str) and value in allowed else "unknown"

def abnormal_snapshot(*, task, stage, reason, geometry=None, journal=(), rows=()):
    geo = {k: _number((geometry or {}).get(k)) for k in ("canvas_width", "canvas_height", "safe_inset_left", "safe_inset_right")}
    trace = [dict(event=e["event"], page=_tag(e.get("page"), _PAGES), stage=_tag(e.get("stage"), _STAGES),
                  elapsed_ms=_number(e.get("elapsed_ms"), 600000)) for e in journal if e.get("event") in _EVENTS][-20:]
    boxes = []
    w, h = geo["canvas_width"] or 0, geo["canvas_height"] or 0
    for row in rows:
        box = row.get("box") or ()
        if row.get("text") not in _LABELS or len(box) != 4 or any(_number(n) is None for n in box):
            continue
        x, y, bw, bh = box
        if y >= h/5 and x+bw <= w and y+bh <= h:
            boxes.append(dict(text=row["text"], box=list(box)))
    category = next((v for v in ("unknown_page", "gallery_uncertain", "gallery_risk", "timeout", "unreadable",
                     "input_disconnected", "spending", "host", "stopped") if v in str(reason).lower()), "safety_stop")
    payload = dict(task=_tag(task, _TASKS), stage=_tag(stage, _STAGES), reason=category, geometry=geo,
                   engine_journal=trace, ocr_boxes=boxes[:40], screenshot=None, blackout=[0, 0, w, (h+4)//5])
    return dict(schema=SCHEMA, kind="abnormal_snapshot", payload=payload)

def race_tape(record, *, vehicle_id=None, catalog=None):
    """Project a v2 tape, never its raw OCR, names, account, id, timestamp or free-form tags."""
    tape = record.to_compact_packet() if hasattr(record, "to_compact_packet") else record
    if tape.get("schema") != "ma9-race-tape-v2":
        raise ValueError("tape schema")
    car, result, strategy = (tape.get(key, {}) for key in ("car", "result", "strategy"))
    vid = vehicle_id or car.get("vehicle_id") or tape.get("vehicle_id")
    if catalog is None and car.get("name") and not vid:
        catalog = Path(__file__).resolve().parents[3] / "data/generated/vehicle_catalog.json"
    if catalog:
        vid = next((v["id"] for v in _read(Path(catalog)).get("vehicles", ())
                    if v.get("id") == vid or v.get("title") == car.get("name")), None)
    vehicle = {"vehicle_id": vid} if re.fullmatch("car_[a-f0-9]{16}", str(vid)) else {}
    counts = {key: _number(strategy.get(key)) for key in ("planned", "fired", "missed")}
    counts["takeover"] = strategy.get("takeover") is True
    payload = dict(schema=tape["schema"], v=2, mode=_tag(tape.get("mode"), _TASKS), car=vehicle,
                   track={"event_id": _number(tape.get("track", {}).get("event_id"), 999999)},
                   strategy=counts, result={k: _number(result.get(k), m) for k, m in
                                            (("time_ms", 1800000), ("rank", 32), ("progress", 100))})
    return dict(schema=SCHEMA, kind="race_tape", payload=payload)

def enqueue_race_tape(root, record, **kwargs):
    return _enqueue(root, race_tape, record=record, **kwargs)

def enqueue_abnormal(root, **kwargs):
    return _enqueue(root, abnormal_snapshot, **kwargs)

def settled(host, mode, facts):
    try:
        if settings(host.data_root)["mode"] != "both":
            return
        sel, drive = facts.get("selection") or {}, host.journal.trace.drive
        digits = re.fullmatch(r"(\d{1,2})[:.](\d{2})[:.](\d{3})", str(facts.get("race_time")))
        ms = (int(digits[1])*60+int(digits[2]))*1000+int(digits[3]) if digits else None
        record = dict(schema="ma9-race-tape-v2", mode=mode, strategy=drive, track={"event_id": host.journal.trace.track},
                      car=dict(name=sel.get("vehicle_title"), vehicle_id=sel.get("vehicle_id")),
                      result=dict(time_ms=ms, rank=facts.get("finish_rank"), progress=drive.get("progress")))
        enqueue_race_tape(host.data_root, record, catalog=host.root / "data/generated/vehicle_catalog.json")
    except Exception:
        pass

def stopped(host, mode, report):
    try:
        if not settings(host.data_root)["enabled"]:
            return
        seen = host.gateway.tracker.last
        trace = host.journal.trace
        enqueue_abnormal(host.data_root, task=mode, reason=report.reason, stage=trace.stage,
                         journal=list(trace.recent), geometry=trace.geo, rows=seen.obs.rows if seen else ())
    except Exception:
        pass

class Trace:
    def __init__(self):
        self.recent, self.geo, self.drive, self.track, self.stage = deque(maxlen=20), {}, {}, None, None

    def note(self, event, f):
        if event in _EVENTS:
            self.recent.append(dict(event=event, page=f.get("page"), stage=f.get("stage"), elapsed_ms=f.get("elapsed_ms")))
        if event == "state":
            self.stage = f.get("name")
        if event == "stage_result" and f.get("stage") == "viewport":
            self.geo = dict(canvas_width=f.get("canvas_width"), canvas_height=f.get("canvas_height"),
                            safe_inset_left=f.get("safe_left"), safe_inset_right=f.get("safe_right"))
        if event in ("track", "route_bound"):
            self.track, self.drive = f.get("event_id"), {}
        if event == "race":
            self.drive = {k: f.get(k) for k in ("progress", "fired", "missed", "planned", "takeover")}
