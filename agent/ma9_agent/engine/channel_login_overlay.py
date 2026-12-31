"""Fresh OCR evidence for visually similar interruptions and domestic SDK panels."""
from __future__ import annotations

import re

from ..popup_vision import find_modal_pink_close_x, white_crosses
from ..screen_evidence import compact, confidence, only
from ..screen_risk import (CHANNEL_CONSENT_PAUSE_PROMPT, PRICE_OR_CONFIRMATION, SPEND,
                           detect_channel_or_consent_gate, spend_text, store_grid)
from ..td_hud_reader import is_race_hud_alive
from ..viewport import action_layout
from .evidence import Control, PageRead, purchase_visual
from .menu_evidence import _two_buttons, button_risk

_DEVICE = re.compile(r"(?:另(?:一台|一部|一)|其他|其它|别的|新)(?:设备|手机|终端)")
_CONFLICT = re.compile(r"异地登[录陆]|账号冲突|帐号冲突|顶号|被挤下线|被迫下线|LOGGEDINELSEWHERE")
_LENOVO_BADGES = frozenset({"联想", "LENOVO", "联想游戏中心", "LENOVO游戏中心", "乐商店"})
_SDK = re.compile(r"灵犀互娱|九游|华为游戏中心|小米游戏中心|联想|LENOVO|乐商店|OPPO游戏中心|VIVO游戏中心|应用宝")
_NETWORK = re.compile(r"(?:网络(?:连接)?(?:异常|错误|超时|波动|中断|不稳定|失败)|连接(?:超时|失败|中断)|"
                      r"服务器(?:错误|异常|繁忙|连接超时)|无法连接服务器)(?:[,，。!！]?请(?:稍后)?(?:重试|重新连接))?[。.!！]?")
_TITLES = {"提示", "系统提示", "系统错误", "网络错误", "连接错误", "服务器错误", "连接失败", "网络异常"}


def joined(rows, threshold=0):
    """Keep unlocated risk evidence. Ignore only standalone floating chrome and a fuel toast."""
    return "".join(t for r in rows if (threshold == 0 or confidence(r) >= threshold)
                   and (t := compact(r.get("text")).upper()) != "M9"
                   and not re.fullmatch(r"[A-Z0-9 .-]+已恢复\d+个燃料槽", t))


def other_device(text):
    return any(re.match(r"(?:上)?(?:登录|登陆|上线|登入)", text[m.end():]) for m in _DEVICE.finditer(text))


def session_warning(rows):
    text = joined(rows)
    return bool(_CONFLICT.search(text) or _DEVICE.search(text) or "并行存取" in text.replace("並", "并"))


def fresh(obs):
    return obs.complete and not obs.ocr_reused and obs.reused_from is None and action_layout(obs.frame)


def system_title(obs):
    return min((w for w in obs.evidence.words if w.text in _TITLES and w.score >= .8
                and obs.frame is not None and w.y < obs.frame.shape[0]/2), key=lambda w: w.y, default=None)


def _lines(words):
    """Read line fragments in visual order, independent of OCR enumeration."""
    lines = []
    for w in sorted(words, key=lambda t: t.y):
        if not lines or abs(w.y-lines[-1][0].y) > .55*min(w.height, lines[-1][0].height):
            lines.append([])
        lines[-1].append(w)
    return [w for line in lines for w in sorted(line, key=lambda t: t.x)]


def _body(obs, title):
    h, width = obs.frame.shape[:2]
    words = _lines(w for w in obs.evidence.words if title.y+title.height < w.y < .73*h
                   and .15*width < w.x < .85*width and w.text not in {"M9", "关闭", "重试"} and "已恢复" not in w.text)
    return "".join(w.text for w in words) if all(w.score >= .75 for w in words) else ""


def _unsafe(obs):
    raw = obs.text + "|" + spend_text(obs.rows, frame=obs.frame) + "|" + joined(obs.rows)
    return (SPEND.search(raw) or PRICE_OR_CONFIRMATION.search(raw) or store_grid(obs.rows, frame=obs.frame)
            or purchase_visual(obs.frame) or is_race_hud_alive(obs.frame, bgr=True).alive)


def system_message(obs):
    """A heading alone never authorizes a dismissal. Re-read the body below the title."""
    if not fresh(obs) or session_warning(obs.rows):
        return None
    title = obs.once(system_title)
    if not title:
        return None
    body = _body(obs, title)
    if not body:
        return None
    from ..mp_interruptions import server_error_code

    code = server_error_code([body])
    if not code and not _NETWORK.fullmatch(body):
        return None
    if (_unsafe(obs) or _two_buttons(obs.frame, action_layout(obs.frame))
            or re.search("验证码|密码|付费|消费|商城|特惠|价格|[0-9]+[.,][0-9]+", joined(obs.rows))):
        return None
    return title, body, code


def title_cross(obs, title=None):
    point = find_modal_pink_close_x(obs.frame, bgr=True)
    if point is None:
        return None
    x, y = point
    if title and (x <= title.x+title.width/2 or abs(y-title.y) > title.height):
        return None
    if (x < .6*obs.frame.shape[1] or button_risk(obs, point, label="X")
            or any(w.text in {"跳过", "关闭"} and abs(w.x-x) <= 22+w.width/2 and abs(w.y-y) <= 22+w.height/2
                   for w in obs.evidence.words)):
        return None
    return Control("X", point, (44, 44))


def pure_network_retry(obs):
    """Only explain the interruption words for an independently verified retry button."""
    title = obs.once(system_title)
    body = joined(r for r in obs.rows if compact(r.get("text")) not in {"重试", "重新连接"})
    if title:
        body = body.removeprefix(title.text)
    return bool(_NETWORK.fullmatch(body) and not _unsafe(obs))


def network_notice(obs):
    message = obs.once(system_message)
    if not message or message[2]:
        return None
    title, body, _ = message
    close = title_cross(obs, title)
    if close:
        return PageRead(("network", body, close.point), dict(kind="network"), {"关闭": close}, prefer_full_ocr=True)


def spend_veto(obs):
    raw = "|".join((obs.text.upper(), joined(obs.rows), spend_text(obs.rows, frame=obs.frame)))
    # A channel splash may name itself 广告. No other spending cue is explained by that label.
    return (PRICE_OR_CONFIRMATION.search(raw) or re.search(r"付费|消费|特惠|验证码|密码|观看广告", raw)
            or any(hit.group() != "广告" for hit in SPEND.finditer(raw))
            or store_grid(obs.rows, frame=obs.frame))


def _corner(obs):
    h, width = obs.frame.shape[:2]
    mark = only(w for w in obs.evidence.words if w.score >= .83 and w.x > .65*width and w.y < .35*h
                and w.text.upper() in {"X", "×", "✕"})
    if not mark or button_risk(obs, mark.point, label="X"):
        return None
    x, y = mark.point
    d = round(max(mark.width, mark.height))
    if not 0 < d < .15*h:
        return None
    l, t = max(0, x-d), max(0, y-d)
    glyph = only(white_crosses(obs.frame[t:y+d, l:x+d]))
    if glyph and abs(l+glyph[0]+glyph[2]/2-x)+abs(t+glyph[1]+glyph[3]/2-y) < d/2:
        return Control("X", mark.point, (d, d))


def close_only(obs):
    """Route blueprint sources and SDK splash ads through the hazard-only X interrupt."""
    text = joined(obs.rows, .8)
    blueprint = "图纸获取途径" in text or any(w.text == "获取图纸" and w.score >= .85 and obs.frame is not None
                                      and w.y < obs.frame.shape[0]*.4 for w in obs.evidence.words)
    ad = _SDK.search(text) and re.search("广告|开屏|推广|宣传", text)
    if not (blueprint or ad) or session_warning(obs.rows):
        return None
    kind = "blueprint_sources" if blueprint else "channel_ad"
    ctrl = None
    if (fresh(obs) and not purchase_visual(obs.frame) and not is_race_hud_alive(obs.frame, bgr=True).alive
            and not spend_veto(obs)):
        ctrl = title_cross(obs) or _corner(obs)
    return PageRead((kind, ctrl and ctrl.point), dict(reason=kind), {"X": ctrl} if ctrl else {}, prefer_full_ocr=True)


def needs_consent(rows):
    if detect_channel_or_consent_gate(rows):
        return True
    # Some SDK panels expose only the provider and legal links to OCR.
    raw = joined(rows)
    if raw in _LENOVO_BADGES:
        return False  # Provider badge alone. Never discard other rows or suppress a gate.
    return bool(_SDK.search(raw) and re.search("用户协议|隐私政策", raw))


def channel_login(obs):
    if needs_consent(obs.rows):
        return PageRead(("channel_blocked",), dict(kind="channel_blocked"), prefer_full_ocr=True)
