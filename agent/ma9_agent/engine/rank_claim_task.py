"""Closed daily ranking claims. The only input effects are navigation and passive awards."""
from __future__ import annotations

from datetime import datetime
import json
import time

import cv2

from .. import daily_event_screen as screen
from ..device_port import capture_page
from ..event_refill_budget import pending_event_refill
from ..mp_control import click, stopping
from ..screen_evidence import back_arrow_point
from ..screen_risk import CRITICAL, receipt_control_veto, spend_text
from ..selection_runtime import frame_of, ocr_roi, read_ocr_region
from ..viewport import action_layout, capture_overlay, full_frame_roi
from .common_pages import _wallet, home
from .evidence import Control, PageCatalog, PageRead, PageSpec, Risk, assess_risk
from .gallery_navigation import _gallery_strip
from .gateway import Effect, Gateway, Verdict, _LastCheck
from .input_guard import make_host_clock
from .ledger import CLOSED, NEXT, Entry
from .loot_wallet import page_wallet
from .observer import Observer, Stopped
from .purse import balance_of
from .rank_claim_gallery import _clean_gallery, gold_claim_surface, read_rank_claim_gallery
from .rank_claim_hub import read_rank_claim_hub
from .rank_claim_receipt import rank_claim_receipt


MAX_CLAIMS = 12


class RankClaimBlocked(RuntimeError):
    pass


def rank_claim_request(task, opts):
    return (task == "daily_events" and set(opts) == {"event", "mode", "rounds"}
            and opts["event"] == "rank_rewards" and opts["mode"] == "claim"
            and type(opts["rounds"]) is int and opts["rounds"] == 0)


def _required(condition, message):
    if not condition:
        raise RankClaimBlocked(message)


def _start_snapshot(path):
    """Read the existing ledger without repairing torn rows or advancing any phase."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return b""
    _required(not raw or raw.endswith(b"\n"), "发车记录待核对")
    phases = {}
    for i, line in enumerate(raw.splitlines()):
        row = json.loads(line)
        if i == 0 and set(row) in ({"carried"}, {"carried", "carried_unknown"}):
            continue
        entry = Entry(**row)
        _required(type(entry.id) is int and entry.phase in {*NEXT, *CLOSED}, "发车记录待核对")
        phases[entry.id] = entry.phase
    _required(all(phase in CLOSED for phase in phases.values()), "有待核对的发车记录")
    return raw


def _standing(hub):
    return hub.kind, hub.title, hub.place, hub.time, hub.prize


class RankClaimTask:
    def __init__(self, context, storage):
        self.context, self.storage = context, storage
        self.root = storage.bundle_root
        self.images = screen.image_folder(self.root)
        self.clock = make_host_clock(context, lambda: stopping(context))
        self.starts = storage.debug_dir / "engine" / "starts.jsonl"
        self.snapshot = _start_snapshot(self.starts)
        self.vehicles = screen.catalog(self.root)
        self.opened = None
        self.before = None
        self.paid = set()
        self.permitted = None
        self.previewing = False
        self.stage = "entry"
        self.catalog = PageCatalog((
            PageSpec("rank_home", self._home), PageSpec("rank_gallery", self._gallery),
            PageSpec("rank_hub", self._hub), PageSpec("rank_receipt", self._receipt),
        ))
        self.observer = Observer(lambda: capture_page(frame_of, context),
                                 lambda frame: ocr_roi(context, frame, full_frame_roi(frame)),
                                 self.catalog, self.clock, lambda: stopping(context))
        # Without a ledger or a start permit this gateway can only send the named non-race effects.
        self.gateway = Gateway(self.observer, self._tap, None)

    def _guard(self):
        self.observer.check()
        try:
            live = self.starts.read_bytes()
        except FileNotFoundError:
            live = b""
        _required(live == self.snapshot and not getattr(self.context, "event_start_attempted", False),
                  "发车状态变化，请核对现场")
        _required(not pending_event_refill(self.storage.data_root), "有待核对的补票记录")

    def _tap(self, x, y):
        self._guard()
        return click(self.context, x, y)

    def _read_part(self, frame, roi):
        return ocr_roi(self.context, frame, roi)

    def _read_line(self, frame, roi):
        return read_ocr_region(self.context, frame, roi, only_rec=True)

    def _page(self, key, facts, controls, explained=()):
        return PageRead(key, facts, controls if self.permitted in (None, key) else {}, explained)

    def _home(self, obs):
        if self.stage != "entry" or obs.frame is None or receipt_control_veto(obs.rows, obs.frame):
            return None
        page = home(obs, self.root, read_line=self._read_line)
        if not page:
            return None
        controls = {}
        name = "探索赛事" if page.facts.get("active_tab") == "home.daily" else "每日"
        control = page.controls.get(name)
        if control and not _covered(obs.frame, control) and self._home_target(obs, control):
            controls["rank_open"] = control
        return self._page(page.identity + (control and control.point, balance_of(page.facts)), page.facts, controls)

    def _home_target(self, obs, control):
        if control.label in {"每日", "每日赛事", "探索赛事"}:
            return True
        if control.label not in {"领取", "领奖", "领取奖励"}:
            return False
        layout = action_layout(obs.frame)
        if layout:
            for anchor in ("center", "right"):
                area = layout.bounds_ltrb_to_canvas((920, 460, 1245, 610), anchor, v_anchor="bottom")
                point = screen.match(obs.frame, self.images / "navigation", "daily_claim", area, .93)
                if point and max(abs(a-b) for a, b in zip(point, control.point)) <= 18:
                    return True
        return False

    def _gallery(self, obs):
        if self.stage not in ("entry", "browse", "return") or obs.frame is None or not obs.rows:
            return None
        directory = self.images / "daily_events"
        layout = action_layout(obs.frame)
        if not layout:
            return None
        explained = _clean_gallery(obs, layout, directory, self._read_line, browsing=True)
        if explained is None:
            return None
        wallet = balance_of(page_wallet(obs, obs.once(_wallet), self._read_line))
        tile = self._tile(obs, leftmost=not self.previewing)
        target = tile and (tile.entry or tile.preview)
        controls = {"rank_entry" if tile.entry else "rank_preview": target} if target else {}
        key = (wallet, tile and tile.kind, tile and tile.title, target and target.point, bool(tile and tile.entry))
        return self._page(key, dict(wallet=wallet, tile=tile), controls, explained)

    def _tile(self, obs, *, leftmost):
        return read_rank_claim_gallery(obs, root=self.root, vehicles=self.vehicles, read_line=self._read_line,
                                       read_part=self._read_part, leftmost=leftmost)

    def _hub(self, obs):
        if self.stage not in ("claim", "verify") or not self.opened:
            return None
        kind, title = self.opened
        hub = read_rank_claim_hub(obs, directory=self.images / "daily_events", expected_title=title,
                                  vehicles=self.vehicles, read_line=self._read_line, read_part=self._read_part)
        if not hub or hub.kind != kind:
            return None
        controls = {}
        if self.stage == "claim" and hub.point and not hub.claimed:
            controls["rank_claim"] = Control("领取", hub.point)
        elif self.stage == "verify" and hub.claimed:
            point = back_arrow_point(obs.frame)
            if point and not _covered(obs.frame, Control("返回", point, (35, 35))):
                controls["rank_back"] = Control("返回", point)
        key = (*_standing(hub), hub.balance, hub.tickets, hub.claimed, hub.point)
        return self._page(key, dict(hub=hub), controls, hub.explained)

    def _receipt(self, obs):
        if self.stage != "receipt" or not self.before:
            return None
        page = rank_claim_receipt(obs, images=self.images, prize=self.before.prize)
        if page:
            return self._page(page.identity, page.facts, page.controls, page.explained)
        return None

    def _stable(self, allow, message, attempts=10):
        previous = None
        for attempt in range(attempts):
            if attempt:
                self.clock.sleep(.35)
            seen = self.gateway.look(force_full=True)
            if not seen.complete or seen.obs.ocr_reused or seen.obs.reused_from is not None:
                previous = None
                continue
            if (CRITICAL.search(spend_text(seen.obs.rows, frame=seen.obs.frame))
                    or seen.note.startswith("reader_error:")
                    or seen.page is None and _unexplained_risk(seen.obs)):
                break
            if seen.risk.level != Risk.CLEAR or not allow(seen):
                previous = None
                continue
            if (previous and seen.key == previous.key and seen.obs.seq > previous.obs.seq
                    and seen.obs.frame is not previous.obs.frame and not seen.obs.apart(previous.obs)):
                return seen
            previous = seen
        raise RankClaimBlocked(message)

    def _press(self, seen, name, effect):
        self._guard()
        self.permitted = seen.read.identity
        try:
            result = self.gateway.press(name, effect)
        finally:
            self.permitted = None
        _required(result.verdict is Verdict.SENT, "排名奖励触控未确认，请核对当前页面")
        self.clock.sleep(.72)

    def _seek_gallery(self):
        for _ in range(3):
            seen = self._stable(lambda s: s.page == "rank_gallery" and s.facts["wallet"] is not None
                                or s.page == "rank_home" and "rank_open" in s.read.controls,
                                "请从游戏主页或每日赛事画廊启动领取")
            if seen.page == "rank_gallery":
                self.stage = "browse"
                return seen
            self._press(seen, "rank_open", Effect.OPEN)
        raise RankClaimBlocked("未进入每日赛事画廊")

    def _gallery_wait(self, wallet):
        return self._stable(lambda s: s.page == "rank_gallery" and s.facts["wallet"] == wallet,
                            "每日赛事画廊或余额未连续确认")

    def _swipe(self, seen, direction, wallet):
        self._guard()

        points = _swipe_points(seen.obs.frame)
        _required(points is not None, "画廊滑动区域未确认或被遮挡")
        a, b = points
        start, end = (a, b) if direction < 0 else (b, a)
        before = None

        def verify():
            nonlocal before
            fresh = self.gateway.look(force_full=True)
            _required(fresh.key == seen.key and fresh.risk.level == Risk.CLEAR
                      and _swipe_points(fresh.obs.frame) == points, "画廊滑动前页面变化")
            before = _gallery_strip(fresh.obs.frame)
            _required(before is not None, "画廊滑动区域未确认")
            self._guard()

        try:
            with _LastCheck(verify):
                sent = self.context.port.swipe(*start, *end, 620)
            _required(sent and before is not None, "画廊滑动未确认")
        finally:
            self.gateway.foreign_input()
        self.clock.sleep(1.05)
        after = self._gallery_wait(wallet)
        strip = _gallery_strip(after.obs.frame)
        _required(strip is not None and strip.shape == before.shape, "画廊位置无法复核")
        return after, float(cv2.absdiff(before, strip).mean()) < 2.2 and seen.key == after.key

    def _claim(self, seen, wallet):
        tile = seen.facts["tile"]
        self.opened = tile.kind, tile.title
        self._press(seen, "rank_entry", Effect.OPEN)
        self.stage = "claim"
        page = self._stable(lambda s: s.page == "rank_hub" and "rank_claim" in s.read.controls
                            and s.facts["hub"].balance == wallet,
                            "活动标题、个人名次、票数或领取按钮未核实")
        before = self.before = page.facts["hub"]
        _required(_standing(before) not in self.paid, "同一排名奖励已核实领取")
        self._press(page, "rank_claim", Effect.CONTINUE)
        self.stage = "receipt"
        prize = self._stable(lambda s: s.page == "rank_receipt", "未核实排名奖品明细，请检查领取现场", 20)
        self._press(prize, "rank_continue", Effect.CONTINUE)
        self.stage = "verify"
        balance = wallet[0]+before.prize.tokens, wallet[1]+before.prize.coins
        verified = self._stable(lambda s: s.page == "rank_hub" and "rank_back" in s.read.controls,
                                "未核实已领取状态，请检查余额和排名奖励")
        after = verified.facts["hub"]
        _required(_standing(before) == _standing(after) and after.balance == balance
                  and before.tickets <= after.tickets <= min(10, before.tickets+1),
                  "排名奖品、票数或到账余额不一致")
        self.paid.add(_standing(before))
        self._press(verified, "rank_back", Effect.BACK)
        self.previewing = False
        self.stage = "return"
        seen = self._gallery_wait(balance)
        self.stage = "browse"
        self.opened = self.before = None
        return seen

    def collect(self):
        self._guard()
        seen = self._seek_gallery()
        direction, edge = -1, 0
        for _ in range(70):
            wallet, tile = seen.facts["wallet"], seen.facts["tile"]
            if direction > 0 and tile:
                if tile.entry:
                    _required(len(self.paid) < MAX_CLAIMS, "已到单次领奖上限，请核对剩余活动")
                    seen = self._claim(seen, wallet)
                    direction, edge = -1, 0
                    continue
                _required(not self.previewing and tile.preview, "未能核实左侧待领奖活动标题")
                previous = self._tile(seen.obs, leftmost=False)
                self._press(seen, "rank_preview", Effect.OPEN)
                self.previewing = True
                seen = self._gallery_wait(wallet)
                selected = seen.facts["tile"]
                _required(selected and selected.entry and (not previous or not previous.entry
                          or (selected.kind, selected.title) != (previous.kind, previous.title)),
                          "左侧待领奖卡片未选中")
                continue
            if direction > 0:
                _required(not self.previewing and "领取" not in {w.text for w in seen.obs.evidence.words}
                          and not gold_claim_surface(seen.obs.frame),
                          "画廊仍有未经核实的领取标记")
            seen, stationary = self._swipe(seen, direction, wallet)
            edge = edge+1 if stationary else 0
            if edge >= 2:
                if direction > 0:
                    self._guard()
                    return
                direction, edge = 1, 0
        raise RankClaimBlocked("每日赛事扫描达到上限，请核对剩余活动")


def _covered(frame, control):
    overlay = capture_overlay(frame)
    l, t, w, h = control.box
    r, b = l+w, t+h
    return bool(overlay and l < overlay[2] and r > overlay[0] and t < overlay[3] and b > overlay[1])


def _unexplained_risk(obs):
    risk = assess_risk(obs.rows, obs.frame)
    return risk.level == Risk.ASK or risk.level >= Risk.OFFER or "广告" in obs.text


def _swipe_points(frame):
    layout = action_layout(frame)
    if layout is None:
        return None
    a = layout.point_to_canvas((280, 585), "center", v_anchor="bottom")
    b = layout.point_to_canvas((1000, 585), "center", v_anchor="bottom")
    overlay = capture_overlay(frame)
    if overlay and a[0]-30 < overlay[2] and b[0]+30 > overlay[0] and a[1]-30 < overlay[3] and a[1]+30 > overlay[1]:
        return None
    return a, b


def run_rank_claim(session, opts, started, result_cls):
    context, storage = session.context, session.storage
    task = None
    name = datetime.now().strftime("rank-claim-%Y%m%d-%H%M%S-%f")
    if (not rank_claim_request("daily_events", opts) or session.desktop
            or getattr(context, "basic_cycle", None) is not None):
        return result_cls(False, "daily_events", "safety_stopped", "排名领奖参数无效",
                          "rank_claim_invalid_request", time.monotonic()-started)
    status, detail = "skipped", None
    try:
        task = RankClaimTask(context, storage)
        task.collect()
        if task.paid:
            status = "completed"
    except Stopped:
        status, detail = "stopped", "已收到停止指令，请检查当前排名奖励页面"
    except RankClaimBlocked as exc:
        status, detail = "safety_stopped", str(exc)
    except Exception:
        if stopping(context):
            status, detail = "stopped", "已收到停止指令，请检查当前排名奖励页面"
        else:
            status, detail = "safety_stopped", "排名奖励证据未能核实"
    count = len(task.paid) if task else 0
    report = dict(event="rank_rewards", mode="claim", session=name, claimed=count, starts_sent=0, rounds_settled=0)
    if status in ("completed", "skipped"):
        report["race_in_flight"] = False
    if detail:
        report["stage"] = task.stage if task else "entry"
    summaries = {"completed": f"已核实领取 {count} 份每日排名奖励", "skipped": "未发现可领取的每日排名奖励"}
    summary = summaries.get(status) or f"{detail}（本次已核实 {count} 份）"
    return result_cls(status != "safety_stopped", "daily_events", status, summary, detail,
                      time.monotonic()-started, report)
