"""Synthetic garage cards built from the stored label pictures. No personal scans."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT)]

from ma9_agent import garage_label_data, garage_labels

CATALOG = json.loads((ROOT / "data/generated/vehicle_catalog.json").read_text("utf-8-sig"))["vehicles"]
CARD = [440, 441, 399, 199]
_PANEL = (CARD[0] + CARD[2] - 124, CARD[1] + 112)
#: key: (stored picture, OCR rows as a reader really damages them)
LABELS = {
    "saleen": ("saleen_s1_photo", ["SALEEN", "5I"]),
    "r1": ("praga_r1_photo", ["FRACA", "R1"]),
    "amg": ("amg_black_series_photo", ["MERCEDES-BENZ", "MERGEOES ANG GTBLACX SERES"]),
    "halloween": ("corvette_halloween_label", ["CHEVROLET CORVETTE", "GRANO SPQRT MALOWEN EOTN"]),
    "ford_gt": ("ford_logo", ["FORO", "GT"]),
    "mkii": ("ford_gt_mkii_label", ["FORD", "GT MKII"]),
    "ds": ("ds_etense_label", ["DS AUTOMOBILES", "DS E-Tonse Performance"]),
    "arash": ("arash_af8_label", ["ARA5H", "AF8 FALCON EDITION"]),
    "countach": ("countach_25th_label", ["LAMBORGHINI", "COUNTACH 2STN ANNWRSRY"]),
    "rtr": ("mustang_rtr_label", ["FORD", "MUSTANG RIR SPEO S TUTH SNS"]),
    "rtr_saved": ("mustang_rtr_saved_label", ["FORD", "MUSTANG RTRSPEC S TBTHANSTY"]),
    "charger": ("charger_redeye_1_outer", ["DODGE", "CMAROER SR", "HELLCAT REDEVEWIOEBODY"]),
    "formula_1": ("formula_e_gen3_evo_1_outer", ["FORMULA E", "GEN 3 EVO CNAMFIOMSNP EOITOM"]),
    "formula_2": ("formula_e_gen3_evo_2_outer", ["FORMULA E", "GEN 3EW CNAMPIOMSNIP EOITOM"]),
}
_IDS = {"ford_gt": "car_f987889fb39b4ae4", "mkii": "car_114f5f6bcdbf2ae1", "rtr_saved": "car_034bc4bec211f3f7"}


def car_of(key):
    picture = LABELS[key][0]
    source = garage_label_data.PICTURES[picture]["source"]
    wanted = _IDS.get(key) or source.get("source_model_id") or source.get("view_of")
    return next(car for car in CATALOG if car["id"] == wanted)


def paste(frame, picture, x, y):
    pixels = garage_labels.picture(picture) if isinstance(picture, str) else picture
    h, w = pixels.shape[:2]
    frame[y:y + h, x:x + w] = pixels
    return [x, y, w, h]


def blank():
    frame = np.full((720, 1280, 3), (92, 52, 70), np.uint8)
    x, y = _PANEL
    frame[y:y + 38, x:x + 106] = 236
    return frame


def printed(frame, text, x, y):
    """Dark separated letters, for the checks that count glyphs instead of comparing pictures."""
    for letter in text:
        cv2.putText(frame, letter, (x, y + 10), cv2.FONT_HERSHEY_SIMPLEX, .42, (20, 20, 20), 1, cv2.LINE_AA)
        x += 12
    return [x - 12 * len(text) - 1, y, 12 * len(text) + 2, 13]


def word(text, box, confidence=.96):
    return dict(text=text, confidence=confidence, box=list(box))


def card(key):
    """``(frame, OCR rows)`` of one card whose label or photo is the stored picture."""
    picture, texts = LABELS[key]
    frame = blank()
    x, y = _PANEL
    if picture.endswith("_photo"):
        paste(frame, picture, CARD[0] + CARD[2] - 118, CARD[1] + 36)
        rows = [word(texts[0], [x + 6, y + 4, 40, 10]), word(texts[1], [x + 6, y + 19, 92, 11])]
        if len(texts[1]) == 2:
            rows[1]["box"] = printed(frame, texts[1], x + 6, y + 19)
    elif picture.endswith("_logo"):
        paste(frame, picture, CARD[0] + CARD[2] - 118, CARD[1] + 20)
        rows = [word(texts[0], [x + 6, y + 4, 26, 10]), word(texts[1], printed(frame, texts[1], x + 6, y + 19))]
    elif key == "mkii":
        bx, by, bw, bh = paste(frame, picture, x + 5, y + 5)
        rows = [word(texts[0], [bx, by, 26, 11]), word(texts[1], [bx + 5, by + 13, bw - 5, bh - 13])]
    elif key == "charger":
        ox, oy, _, _ = paste(frame, picture, x + 5, y + 13)
        bx, by, bw, bh = paste(frame, "charger_redeye_1_brand", ox, oy - 10)
        rows = [word(texts[0], [bx, by, bw, bh]), word(texts[1], [ox + 2, oy + 2, 46, 9]),
                word(texts[2], [ox + 2, oy + 8, 91, 12])]
    elif key.startswith("formula"):
        ox, oy, ow, oh = paste(frame, picture, x + 4, y + 18)
        rows = [word(texts[0], [x + 5, y + 4, 50, 11]), word(texts[1], [ox + 2, oy + 2, ow - 4, oh - 4])]
    else:
        lx, ly, lw, lh = paste(frame, picture, x + 6, y + 19)
        rows = [word(texts[0], [x + 6, y + 4, 60, 10]), word(texts[1], [lx, ly, lw, lh])]
    return frame, rows


def badge(grade, confidence=.96):
    return word(grade, [CARD[0] + CARD[2] - 112, CARD[1] + 86, 18, 20], confidence)


def observed_grade(grade, **changes):
    return {**dict(value=grade, source="ocr_badge", confidence=.96), **changes}
