"""Offline Classic settlement screens. Only public game controls are read from assets."""
from pathlib import Path

import cv2
import numpy as np


def label(text, x, y, confidence=.99):
    return dict(text=text, box=[x-18, y-10, 36, 20], confidence=confidence)


def result():
    f = np.zeros((720, 1280, 3), np.uint8)
    f[610:682,910:1180] = (20,245,190)
    rows = [label(text, x, y) for text, x, y in (
        ("第1", 110, 649), ("你的排名", 96, 581), ("你的用时", 326, 632),
        ("01:15.498", 368, 659), ("继续", 1060, 648))]
    return f, rows, (1060, 648)


def chest(tier):
    f = np.zeros((720, 1280, 3), np.uint8)
    f[616:687,1018:1240] = (0,210,255)
    rows = [label(t, x, y) for t,x,y in (
        (tier,118,100), ("联赛",117,131), (tier+"联赛",294,91), ("晋级奖励",292,53),
        ("在系列赛中晋级新联赛的奖励",379,156), (tier,626,353), ("联赛",620,387),
        ("晋级宝箱",640,472), ("领取",1129,652))]
    return f, rows, (1129,652)


def receipt(*, cards=False):
    f = np.zeros((720, 1280, 3), np.uint8)
    f[616:700,1060:1250] = 255
    folder = Path(__file__).resolve().parents[2]/"assets/resource/image/daily_loot"
    for name, x, y in (("prize", 535, 24), ("prize_next", 1093, 632)):
        art = cv2.imdecode(np.frombuffer((folder/(name+".png")).read_bytes(), np.uint8), 1)
        f[y:y+art.shape[0],x:x+art.shape[1]] = art
    rows = [label("恭喜!", 628, 50), label("你获得了这些奖励", 639, 92), label("继续", 1153, 658)]
    if cards:
        rows.extend([label("稀有卡牌", 640, 192), label("图纸", 724, 224), label("x1", 711, 250),
                     label("交易价格:", 640, 504), label("20", 640, 528)])
        stamp = f[521:536,620:635]
        stamp[:] = (55, 30, 240)
        stamp[2:5,3:13] = stamp[5:13,7:9] = 0
    else:
        rows.extend([label("金币", 716, 243), label("50,000", 640, 475)])
    return f, rows, (1153, 658)


def placement():
    blank = np.zeros((720,1280,3), np.uint8)
    animation = [label("恭喜!", 628, 50), label("你获得了这些奖励", 639, 92), label("点击任意位置跳过", 640, 663)]
    return ([result()] + [(blank, [], None)] * 33
            + [chest(league) for league in ("黄金", "白银", "青铜")]
            + [(blank, animation, None)] * 46 + [receipt(cards=True), receipt()])
