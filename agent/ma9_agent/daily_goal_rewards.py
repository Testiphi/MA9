"""Read free Daily Goals controls and settlement evidence from the same canvas."""
from __future__ import annotations

from dataclasses import dataclass
import re

import cv2
import numpy as np

from .currency_guard import has_blue_token_pixels
from .milestone_archive import record_session_event
from .nav_index import NavEdge
from .popup_vision import find_modal_pink_close_x
from .reward_controls import Control, checked, reward_control
from .screen_evidence import Evidence, only
from .screen_risk import SPEND
from .viewport import action_layout


_PAGE = "missions.daily_goals"
_OTHER_TABS = frozenset(("成就", "赛季任务", "狂飙寻宝"))
_PROGRESS = re.compile(r"(\d{1,4})/(\d{1,4})")
_REMAINING = re.compile(r"还需完成(\d{1,2})个目标")
_LABEL = re.compile(r"[\u4e00-\u9fff]")
_NOT_OBJECTIVE = re.compile(r"^(?:完成每日目标$|还需完成|领取$|已领取$|前往$|跳过|观看广告$|重置还需|确认$)")
_CLIPBOARD_BODY = np.array([[pixel == "#" for pixel in line] for line in (
    ".#.........#.", "##.........##", "#############", "#############", "#############",
    "#############", "#########..##", "########..###", "###.####.####", "###..##..####",
    "###..#..#####", "####....#####", "#####..######", "######.######", "#############",
    "#############", ".###########.",
)], dtype=np.uint8)


@dataclass(frozen=True, slots=True)
class Goal:
    title: str
    progress: tuple[int, int]
    control: Control


@dataclass(frozen=True, slots=True)
class GoalPanel:
    close: Control
    goals: tuple[Goal, ...]
    bad_claim: bool
    remaining: int | None
    claimed_titles: tuple[str, ...]

    def stable_with(self, before):
        return (before is not None and self.close.stable_with(before.close)
                and self.remaining == before.remaining and self.bad_claim == before.bad_claim
                and self.claimed_titles == before.claimed_titles and len(self.goals) == len(before.goals)
                and all(now.progress == old.progress and now.control.stable_with(old.control)
                        for now, old in zip(self.goals, before.goals)))


def daily_goals_entry(frame, rows, obs):
    """Identify the clipboard body and its check mark, rather than a nearby badge or tile."""
    layout = action_layout(frame)
    if layout is None or not obs.is_home or not obs.has_top_bar:
        return None
    left = round(layout.x_to_canvas(230, "left"))
    right = round(layout.x_to_canvas(680, "left"))
    strip = frame[3:70, left:right]
    gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
    points = []
    for mask in (gray < 76, gray > 188):
        _, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
        for i, (x, y, width, height, area) in enumerate(stats[1:], 1):
            if not (22 <= height <= 55 and .78 <= width/height <= 1.12 and .59 <= area/(width*height) <= .86):
                continue
            glyph = (labels[y:y+height, x:x+width] == i).astype(np.uint8)
            normalized = cv2.resize(glyph, (13, 17), interpolation=cv2.INTER_AREA)
            # The filled rectangular body is shared with other icons. Its angled
            # check cutout carries an independent distinction in the lower half.
            check = np.s_[6:14, 2:11]
            if ((normalized == _CLIPBOARD_BODY).mean() < .88
                    or (normalized[check] == _CLIPBOARD_BODY[check]).mean() < .84):
                continue
            points.append((left + int(x+width/2), 3 + int(y+height/2)))
    point = only(points)
    return checked(frame, rows, obs, "daily_goals_entry", point, radius=(35, 21))


def _panel_anchors(frame, evidence, obs):
    layout = action_layout(frame)
    if layout is None or obs.node_id != _PAGE:
        return None
    names = sorted((word for word in evidence.words if word.score >= .88 and word.text == "每日目标"),
                   key=lambda word: word.y)
    if len(names) != 2:
        return None
    tab, heading = names
    cross = find_modal_pink_close_x(frame)
    if (not cross or not 50 <= tab.y <= 192 + layout.extra_height/2
            or not 50 <= heading.y - tab.y <= 131 or abs(cross[1]-tab.y) > 29
            or cross[0]-tab.x < 400):
        return None
    if not any(w.text in _OTHER_TABS and w.score >= .82 and abs(w.y-tab.y) <= 17
               for w in evidence.words):
        return None
    chain = only(w for w in evidence.words if w.text == "连环目标" and w.score >= .86
                 and abs(w.y-heading.y) <= 43 and 160 <= w.x-heading.x <= 620)
    if chain is None:
        return None
    return cross, chain


def _completion_row(words, button, column):
    x = column.x - column.width/2
    left = tuple(w for w in words if x-22 <= w.x-w.width/2 <= x+36 and abs(w.y-button.y) < 53)
    progress = only(w for w in left if _PROGRESS.fullmatch(w.text))
    title = only(w for w in left if w.score >= .86 and len(_LABEL.findall(w.text)) >= 4
                 and w.y <= button.y+5 and not _NOT_OBJECTIVE.search(w.text) and not SPEND.search(w.text))
    if progress is None or title is None or progress.score < .86 or not 8 <= progress.y-title.y <= 71:
        return None
    fraction = tuple(map(int, _PROGRESS.fullmatch(progress.text).groups()))
    return (title.text, fraction) if 0 < fraction[1] <= fraction[0] else None


def _gold_button(frame, point):
    abs_x, abs_y = point
    patch = frame[abs_y-20:abs_y+20, abs_x-49:abs_x+41]
    if patch.shape != (40, 90, 3):
        return False
    blue, green, red = patch.astype(np.int16).transpose(2, 0, 1)
    gold = (red >= 170) & (green >= 130) & (red-green >= -2) & (red-blue >= 67) & (green-blue >= 40)
    return min(gold[:10].mean(), gold[-10:].mean()) >= .74 and gold.mean() >= .70


def read_daily_goals(frame, rows, obs):
    evidence = Evidence.for_frame(rows, frame)
    anchors = _panel_anchors(frame, evidence, obs)
    if anchors is None:
        return None
    cross, column = anchors
    close = checked(frame, rows, obs, "daily_goal_close", cross, radius=(35, 29))
    if close is None:
        return None
    remaining = evidence.value((column.x-column.width, column.y+11, column.x+270, column.y+96),
                               lambda text: int(match[1]) if (match := _REMAINING.fullmatch(text)) else None,
                               threshold=.90)
    area = (cross[0]-190, column.y+51, cross[0]+24, frame.shape[0]-9)
    buttons = sorted((w for w in evidence.region(area, .75) if w.text in ("领取", "已领取")), key=lambda w: w.y)
    goals, claimed_titles, bad_claim = [], [], False
    for button in buttons:
        identity = _completion_row(evidence.words, button, column)
        if button.text == "已领取":
            if identity and button.score >= .90:
                claimed_titles.append(identity[0])
            continue
        x, y = button.point
        label_area = (x-72, y-25, x+58, y+25)
        target = checked(frame, rows, obs, "daily_goal_claim", button.point,
                         identity=identity, radius=(72, 25)) if identity else None
        if (not target or button.score < .90 or tuple(evidence.region(label_area, 0)) != (button,)
                or not _gold_button(frame, button.point)
                or has_blue_token_pixels(frame, (x-72, y-25, 130, 50), min_hits=2)[0]):
            bad_claim = True
            continue
        title, progress = identity
        goals.append(Goal(title, progress, target))
    if len({goal.title for goal in goals}) != len(goals):
        bad_claim = True
    return GoalPanel(close, tuple(goals), bad_claim, remaining, tuple(claimed_titles))


def confirmed_claim(before, after, goal, *, reward_seen=False, balance_rose=False):
    """A vanished action alone is also consistent with scrolling or account sync."""
    if (not after or not after.close.stable_with(before.close) or after.bad_claim
            or any(candidate.title == goal.title for candidate in after.goals)):
        return False
    if goal.title in after.claimed_titles:
        return True
    advanced = (before.remaining is not None and after.remaining is not None
                and before.remaining == after.remaining+1)
    return advanced and (reward_seen or balance_rose)


def _enter(explorer):
    frame, rows, obs = explorer.observe(reuse_if_unchanged=True)
    if not obs.is_home and not obs.node_id.startswith("missions."):
        explorer.navigate_to("home.*")
        frame, rows, obs = explorer.observe(reuse_if_unchanged=True)
    if obs.is_home:
        first = daily_goals_entry(frame, rows, obs)
        if first is None:
            return obs
        explorer.sleep(.35)
        current_frame, current_rows, obs = explorer.observe()
        second = daily_goals_entry(current_frame, current_rows, obs)
        if second is None or not second.stable_with(first):
            return obs
        explorer.tap_canvas(*second.point)
        for _ in range(5):
            explorer.sleep(.38)
            _, _, obs = explorer.observe()
            if obs.node_id.startswith("missions."):
                break
    if obs.node_id.startswith("missions.") and obs.node_id != _PAGE:
        obs = explorer.execute_edge(NavEdge(
            "missions_tab:daily_goals", "missions.*", _PAGE, "tap", (311, 110), "center", "center"))
    return obs


def _stable_panel(explorer):
    previous = None
    for attempt in range(7):
        if explorer.stop_check():
            raise RuntimeError("stopped")
        if attempt:
            explorer.sleep(.50)
        frame, rows, obs = explorer.observe()
        panel = read_daily_goals(frame, rows, obs)
        if panel is not None and panel.stable_with(previous):
            return panel, obs
        if obs.node_id not in ("unknown", _PAGE):
            break
        previous = panel
    return None, obs


def _receipt(session, before, before_wallet, goal):
    explorer = session.explorer
    previous = None
    reward_seen = False
    for _ in range(8):
        if explorer.stop_check():
            raise RuntimeError("stopped")
        explorer.sleep(.55)
        frame, rows, obs = explorer.observe()
        if obs.node_id == "reward.reveal" and not reward_seen and reward_control(frame, rows, obs):
            reward_seen = True
            previous = None
            session._settle_pack_opening("missions.", source="每日目标礼包")
            continue
        panel = read_daily_goals(frame, rows, obs)
        balance_rose = (before_wallet is not None and obs.balances is not None
                        and all(after >= prior for prior, after in zip(before_wallet, obs.balances))
                        and obs.balances != before_wallet)
        if not confirmed_claim(before, panel, goal, reward_seen=reward_seen, balance_rose=balance_rose):
            previous = None
            continue
        marker = goal.title in panel.claimed_titles, balance_rose
        if previous is not None and panel.stable_with(previous[0]) and marker == previous[1]:
            return True
        previous = panel, marker
    return False


def _close(explorer, panel):
    if panel is None:
        return False
    explorer.sleep(.35)
    frame, rows, obs = explorer.observe()
    if obs.is_home:
        return True
    current = read_daily_goals(frame, rows, obs)
    if current is None or not current.close.stable_with(panel.close):
        return False
    explorer.tap_canvas(*current.close.point)
    for _ in range(5):
        explorer.sleep(.35)
        _, _, obs = explorer.observe()
        if obs.is_home:
            return True
        if obs.node_id not in (_PAGE, "unknown"):
            break
    return False


def run_daily_goals(session):
    explorer, report = session.explorer, session.report
    explorer.emit_log("每日目标 · 核对当前页面")
    entry = _enter(explorer)
    if entry.node_id != _PAGE:
        report.skipped_targets.append("daily_goals")
        explorer.emit_log("每日目标 · 未确认任务入口")
        if not entry.is_home:
            report.status = "nav_stalled"
        return

    panel = None
    for _ in range(7):
        panel, obs = _stable_panel(explorer)
        if panel is None or panel.bad_claim:
            report.skipped_targets.append("daily_goals")
            explorer.emit_log("每日目标 · 可领任务或页面尚未核验")
            break
        if not panel.goals:
            break
        if not session.claiming:
            report.inspected_available["daily_goals"] = [goal.title for goal in panel.goals]
            break
        goal = panel.goals[0]
        before_wallet = obs.balances or explorer.floor_balances
        explorer.emit_log(f"每日目标 · 领取「{goal.title}」")
        explorer.tap_canvas(*goal.control.point)
        if not _receipt(session, panel, before_wallet, goal):
            report.status = "nav_stalled"
            explorer.emit_log("每日目标 · 未确认领取结果，已保留当前画面")
            return
        report.daily_goals_claimed.append(goal.title)
        record_session_event(explorer.root, "daily_goal", "领取每日目标", goal=goal.title)
    if not _close(explorer, panel):
        report.status = "nav_stalled"
        explorer.emit_log("每日目标 · 未确认关闭按钮或回到游戏首页")
