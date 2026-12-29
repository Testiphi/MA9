"""Fresh OCR evidence for visually similar interruptions and domestic SDK panels."""
from __future__ import annotations

import re
from dataclasses import replace
import cv2
import numpy as np

from ..popup_vision import find_modal_pink_close_x, white_crosses
from ..screen_evidence import compact, confidence, only
from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND, spend_text, store_grid
from ..td_hud_reader import is_race_hud_alive
from ..viewport import action_layout
from .evidence import Control, Observation, PageRead, purchase_visual
from .menu_evidence import _button_face, _two_buttons, button_risk

_DEVICE = re.compile(r"(?:另(?:一台|一部|一)|其他|其它|别的|新)(?:设备|手机|终端)")
_CONFLICT = re.compile(r"异地登[录陆]|账号冲突|帐号冲突|顶号|被挤下线|被迫下线|LOGGEDINELSEWHERE")
_SDK = re.compile(r"灵犀互娱|九游|华为游戏中心|小米游戏中心|OPPO游戏中心|VIVO游戏中心|应用宝")
_LOGIN = re.compile(r"一键登录|重新登录|登录|进入游戏")
_SALE = re.compile(r"价格|售价|充值|付费|支付|现金|消费|商城|商店|礼包|代币|蓝币|金币|购买|订阅|开通|兑换|票券|特惠|"
                   r"不同意|拒绝|验证码|密码|切换账号|USD|CNY|RMB|EUR|PAY|[¥￥$€£₽₩]|[0-9０-９]")
_NETWORK = re.compile(r"(?:网络(?:连接)?(?:异常|错误|超时|波动|中断|不稳定)|连接(?:超时|失败|中断)|"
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
    if x < .6*obs.frame.shape[1] or button_risk(obs, point, label="X"):
        return None
    return Control("X", point, (44, 44))


def network_notice(obs):
    message = obs.once(system_message)
    if not message or message[2]:
        return None
    title, body, _ = message
    close = title_cross(obs, title)
    if close:
        return PageRead(("network", body, close.point), dict(kind="network"), {"关闭": close}, prefer_full_ocr=True)


def _corner(obs, ad):
    h, width = obs.frame.shape[:2]
    mark = only(w for w in obs.evidence.words if w.score >= .83 and w.x > .65*width and w.y < .35*h
                and w.text.upper() in {"X", "×", "✕", "关闭", "跳过"})
    if not mark or button_risk(obs, mark.point, label="关闭"):
        return None
    if mark.text in {"关闭", "跳过"}:
        if not ad or not _button_face(obs.frame, *mark.point):
            return None
        return Control("关闭", mark.point, (round(mark.width), round(mark.height)))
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
            and not re.search("支付|充值|确认|取消|是否|验证码|密码", joined(obs.rows))):
        ctrl = title_cross(obs) or _corner(obs, ad)
    return PageRead((kind, ctrl and ctrl.point), dict(reason=kind), {"X": ctrl} if ctrl else {}, prefer_full_ocr=True)


def _checkbox(frame, first):
    """Find a unique square outline just before the agreement and inspect its interior."""
    size = round(first.height)
    x, y = round(first.x-first.width/2), round(first.y)
    left, top = max(0, x-3*size), max(0, y-size)
    if size < 8 or x <= left:
        return None
    gray = cv2.cvtColor(frame[top:y+size, left:x], cv2.COLOR_BGR2GRAY)
    contours = cv2.findContours(cv2.Canny(gray, 45, 110), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    box = only((a, b, w, h) for a, b, w, h in map(cv2.boundingRect, contours)
               if .5*size <= w <= 1.6*size and .85 < w/h < 1.18 and abs(top+b+h/2-y) < .45*size)
    if not box:
        return None
    a, b, w, h = box
    crop = gray[b:b+h, a:a+w]
    inner = crop[h//4:3*h//4, w//4:3*w//4]
    if np.ptp(inner) < 18 and abs(float(inner.mean())-float(np.median(gray))) < 18:
        checked = False
    else:
        margin = max(2, round(.18*w))
        fill = crop[margin:h-margin, margin:w-margin].astype(float)
        yy, xx = np.where(abs(fill-np.median(fill)) > 55)
        if not xx.size or np.ptp(xx) < .4*w or np.ptp(yy) < .25*h:
            return None
        left_arm, bend, right_arm = np.array_split(np.arange(fill.shape[1]), 3)
        arms = [yy[np.isin(xx, part)] for part in (left_arm, bend, right_arm)]
        if not all(a.size for a in arms) or not (arms[2].mean() < arms[0].mean() < arms[1].mean()-.05*h):
            return None
        checked = True
    return (left+a+w//2, top+b+h//2), checked, w


def channel_login(obs):
    raw = joined(obs.rows)
    if not _SDK.search(raw) or not re.search("用户协议|隐私政策", raw):
        return None
    blocked = PageRead(("channel_blocked",), dict(kind="channel_blocked"), prefer_full_ocr=True)
    if not fresh(obs) or session_warning(obs.rows) or _unsafe(obs) or _SALE.search(raw):
        return blocked
    words = _lines(w for w in obs.evidence.words if w.score >= .8 and w.text != "M9"
                   and not re.fullmatch(r"[A-Z0-9 .-]+已恢复\d+个燃料槽", w.text.upper()))
    button = only(w for w in words if _LOGIN.fullmatch(w.text))
    if not button or not _SDK.search(joined(obs.rows, .8)):
        return blocked
    parts = [w for w in words if w is not button and abs(w.y-button.y) < .45*obs.frame.shape[0]]
    copy = "".join(w.text for w in parts)
    match = re.search(r"(?:我)?(?:已)?(?:阅读并)?同意.{0,16}(?:用户协议|隐私政策)", copy)
    if not match or _SALE.search(copy) or copy.count("同意") != 1:
        return blocked
    first = next(w for i, w in enumerate(parts) if sum(len(p.text) for p in parts[:i+1]) > match.start())
    box, face = _checkbox(obs.frame, first), _button_face(obs.frame, *button.point)
    if not box or not face or face[2] < button.width or face[3] < button.height:
        return blocked
    point, checked, width = box
    local = replace(obs, rows=tuple(r for r in obs.rows if compact(r.get("text")) != button.text))
    if (button_risk(obs, point, size=(width, width), compact_icon=True)
            or button_risk(local, button.point, button_rect=face)
            or abs(button.y-point[1]) < face[3]/2+width/2):
        return blocked
    action = button.text if checked else "同意协议"
    ctrl = Control(action, button.point if checked else point, (round(button.width), round(button.height)) if checked else (width, width))
    return PageRead(("channel_login", action, point, button.point), dict(kind="channel_login", action=action),
                    {action: ctrl}, prefer_full_ocr=True)


class ChannelReconnect:
    """Bounded DevicePort recovery. A fresh pair must agree before each distinct step."""

    def __init__(self):
        self.pending = None
        self.agreed = self.submitted = False

    def observe(self, port, frame, rows, cycle=None):
        from ..viewport import snapshot_canvas
        from ..vision import stable_control

        obs = Observation(0, 0., frame, tuple(rows))
        page = channel_login(obs)
        previous, self.pending = self.pending, None
        if page is None:
            return None
        if not page.controls or session_warning(rows):
            return "channel_unverified"
        action = page.facts["action"]
        if self.submitted or (action == "同意协议" and self.agreed):
            return "wait"
        self.pending = page.identity, snapshot_canvas(frame)
        if not previous or previous[0] != page.identity or previous[1].shape != frame.shape:
            return "wait"
        for x, y in page.identity[2:]:
            radius = min(x, y, frame.shape[1]-x, frame.shape[0]-y, round(frame.shape[0]*.025))
            if radius <= 0 or not stable_control((previous[1], frame), (y-radius, x-radius, radius*2, radius*2)):
                return "wait"
        if port.stopping() or cycle is not None and cycle.expired():
            return "stopped"
        self.pending = None
        if not port.tap(*page.controls[action].point):
            return "tap_failed"
        if action == "同意协议":
            self.agreed = True
        else:
            self.submitted = True
        return "wait"
