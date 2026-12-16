"""One guarded settings check after evidence of lost touch input."""
import json
import re

import cv2
import numpy as np

from .gauntlet_controls import center, credible
from .gauntlet_guard import Halt, compact, merged, require_clear
from .mp_event_screen import _back_arrow
from .mp_stats import atomic_json


_REVIEW = "debug/gauntlet-drive-review.json"
_CAUSES = {
    "missing_buttons": "刹车和氮气按钮持续缺失，喷气无响应",
    "silent_weak_loss": "对下防阵容异常落后，喷气无响应",
    "silent_inputs": "多次独立喷气指令均无响应",
}


def stop_message(reason):
    return (_CAUSES.get(reason, _CAUSES["silent_inputs"]) +
            "。已暂停续赛和用票。请保留本轮，检查手柄与触摸屏智能操作，再重试原任务")


def request_review(root, reason, *, resume=None):
    if reason not in _CAUSES:
        raise ValueError("unknown control failure")
    record = dict(schema_version=2, pending=True, reason=reason)
    if resume is not None:
        record["resume"] = resume
    atomic_json(root / _REVIEW, record)


def review_record(root):
    path = root / _REVIEW
    if not path.is_file():
        return None
    try:
        review = json.loads(path.read_bytes())
        if (isinstance(review, dict) and review.get("schema_version") in (1,2)
                and type(review.get("pending")) is bool and review.get("reason") in _CAUSES):
            if "resume" in review:
                resume = review["resume"]
                if (not isinstance(resume, dict) or not resume or not review["pending"]
                        or resume.get("kind") not in ("attack","qualification")
                        or type(resume.get("index")) is not int or not 1 <= resume["index"] <= 4
                        or not isinstance(resume.get("board"), dict) or not resume["board"]):
                    raise ValueError("invalid resume record")
            return review if review["pending"] else None
    except (ValueError, TypeError, OSError):
        pass
    raise Halt("操控复核记录异常，请检查 debug/gauntlet-drive-review.json")


def pending_review(root):
    return (review_record(root) or {}).get("reason")


def complete_review(io, root, reason, changed, *, resume=None):
    io.check()
    current = review_record(root)
    if not current or current["reason"] != reason or current.get("resume") != resume:
        raise Halt("操控复核记录变化")
    atomic_json(root / _REVIEW, dict(schema_version=2, pending=False, reason=reason, changed=changed))
    io.nitro_unresponsive = io.weak_losses = 0
    io.drive_blocked = None


def check_page(sample, balance=None):
    require_clear(sample)
    if re.search("确定|确认|是否|取消|放弃|退出挑战|重试|CONFIRM|CANCEL|AREYOUSURE", merged(sample.words)):
        raise Halt("操控复核遇到未确认的提示")
    if balance is not None and (None in balance or (sample.blue, sample.coins) != balance):
        raise Halt("操控复核时余额变化或不可读")


def reach_hub(io, root, classify, balance, *, initial=None):
    """From the Home button, allow only the free multiplayer tab en route to Settings."""
    from .navigation import navigation_template, route
    home = navigation_template(root)
    previous = None
    selected = False
    for n in range(14):
        if not n and initial is not None:
            sample = initial
        else:
            io.wait(.4)
            sample = io.read("drive_settings_home")
        check_page(sample)
        page = classify(sample)
        if page.screen.value == "home_duel_card" and not page.popup:
            check_page(sample, balance)
            return sample
        nav = route(sample.frame, sample.words, "gauntlet", home)
        if nav and nav[0] == "tab" and not selected:
            check_page(sample, balance)
            if previous and abs(nav[1][0]-previous[0]) <= 6 and abs(nav[1][1]-previous[1]) <= 6:
                io.tap(nav[1], "drive_settings_multiplayer")
                io.wait(.8)
                selected = True
            previous = nav[1]
        else:
            previous = None
    raise Halt("操控复核未能确认多人主页")


def _has(words, label, x, y):
    return sum(1 for r in words if compact(r.get("text", "")) == label and credible(r)
               and (p := center(r)) and abs(p[0]-x) <= 26 and abs(p[1]-y) <= 13) == 1


def _lime(frame, x, y, w, h):
    b,g,r = cv2.split(frame[y:y+h, x:x+w])
    return float(np.mean((b < 90) & (g > 188) & (r > 144)))


def _settings_page(sample):
    frame = sample.frame
    def has(*args):
        return _has(sample.words, *args)
    if (has("游戏选项",137,96) and has("连接",313,179)
            and has("游戏设置",639,179) and has("游戏信息",964,179)):
        if has("客户服务",357,338) and has("退出",785,338):
            return "connection"
        if has("声音和显示",411,345) and has("操作",412,431) and has("家长信息",867,431):
            return "options"
    if not (has("操作",83,106) and has("触摸屏",518,189) and has("键盘",760,189)):
        return None
    touch = _lime(frame,400,164,235,51)
    keyboard = _lime(frame,645,164,232,51)
    if (keyboard > .80 and touch < .08 and has("键盘",479,279) and has("智能操作",479,319)
            and has("QWERTY",793,658) and has("AZERTY",1079,659)
            and _lime(frame,326,588,304,15) > .5 and _lime(frame,403,256,132,83) > .35):
        return "keyboard_smart"
    if (touch > .80 and keyboard < .08 and has("智能操作",208,300)
            and has("点击",529,295) and has("倾斜",1171,294)
            and _lime(frame,53,588,307,15) > .5 and _lime(frame,122,270,144,51) > .35):
        return "touch_smart"
    return None


def review_controls(io, sample, obs, classify, root, *, commit=True, source="擂台"):
    """A verified keyboard preset permits one switch. Active series commit after re-entry."""
    from .navigation import navigation_template, _home_icon
    from .mp_runtime import _emit_mp_gui_log
    reason = pending_review(root)
    if not reason or obs.screen.value not in ("home_duel_card", "ranked_lobby", "challenge_opponents"):
        raise Halt("操控复核需要先确认多人主页")
    _emit_mp_gui_log(io.context, source + " · " + _CAUSES[reason] + "，复核游戏操作设置。")
    home = navigation_template(root)
    gear = None
    for folder in ("resource", "assets/resource"):
        path = root / folder / "image/navigation/settings.png"
        if path.is_file():
            gear = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), 1)
            break
    if home is None or gear is None or gear.shape != (46,47,3):
        raise Halt("操控复核缺少导航图标")
    balance = sample.blue, sample.coins

    def identify(current):
        check_page(current, balance)
        frame = current.frame
        if _home_icon(frame, gear) and _has(current.words,"多人",798,655):
            page = classify(current)
            if page.screen.value == "home_duel_card" and not page.popup:
                return "hub"
        if not (_home_icon(frame, home) and _back_arrow(frame)):
            return None
        settings = _settings_page(current)
        if settings:
            return settings
        page = classify(current)
        if (page.screen.value in ("ranked_lobby","challenge_opponents") and not page.popup
                and page.tickets_cur is not None and page.tickets_max == 5):
            return (page.screen.value,page.tickets_cur,page.gloves_cur)
        return None

    def stable(allowed, initial=None):
        previous = None
        for n in range(5):
            if n == 0 and initial is not None:
                current = initial
            else:
                io.wait(.25)
                current = io.read("drive_settings")
            key = identify(current)
            if key in allowed and key == previous:
                return key, current
            previous = key
        raise Halt("未能复核操作页面，请检查游戏设置→操作→触摸屏→智能操作")

    def enter(point, stage, *allowed):
        io.tap(point, "drive_settings_" + stage)
        io.wait(.65)
        return stable(allowed)

    if obs.screen.value != "home_duel_card":
        # Only the ordinary, uncommitted opponents page and lobby have a
        # verified back arrow. Never use the bottom Leave button on a receipt.
        key = obs.screen.value, obs.tickets_cur, obs.gloves_cur
        stable((key,), sample)
        if key[0] == "challenge_opponents":
            io.tap((38,30), "drive_settings_back_to_lobby")
            io.wait(.8)
            lobby = io.read("drive_settings_lobby")
            page = classify(lobby)
            if page.screen.value != "ranked_lobby" or page.tickets_cur != key[1]:
                raise Halt("操控复核返回大厅时票数或页面变化")
            stable((("ranked_lobby",key[1],page.gloves_cur),),lobby)
        enter((38,30), "back_to_hub", "hub")
    else:
        stable(("hub",),sample)
    menu, _ = enter((1250,30), "open", "connection", "options")
    if menu == "connection":
        enter((639,179), "options", "options")
    mode, _ = enter((412,431), "controls", "keyboard_smart", "touch_smart")
    changed = mode == "keyboard_smart"
    if changed:
        enter((518,189), "touch", "touch_smart")
    enter((38,30), "back", "options")
    if changed:
        enter((412,431), "verify", "touch_smart")
        enter((38,30), "back", "options")
    _, fresh = enter((38,30), "return", "hub")
    io.check()
    if commit:
        complete_review(io, root, reason, changed)
    _emit_mp_gui_log(io.context, source + " · " + ("已从键盘切换并复核" if changed else "已确认") + "触摸屏智能操作。")
    return fresh, changed
