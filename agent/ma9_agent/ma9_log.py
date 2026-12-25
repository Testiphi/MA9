"""Flat local event codes. Stable semantics do not depend on event order.

MPR-001 session checkpoint, MPR-002 recovery
PUP-001 popup classified, CGD-001 guarded operation
RCR-001 race exit, CFG-001 remote unavailable, CFG-002 discarded field
SRV-001 status listener, PKG-001 verified archive
TDH, TRK, GGR, GTL reserved. All prefixes 100..999 local diagnostic sequence.
"""
from itertools import count
import logging
import re
import shlex

PREFIXES = {
    "mp_runtime": "MPR", "mp_control": "MPR", "mp_stats": "MPR",
    "race_controller": "RCR", "td_race_adapter": "RCR",
    "common_popups": "PUP", "currency_guard": "CGD", "td_hud_reader": "TDH",
    "track_recognizer": "TRK", "vehicle_recognizer": "TRK", "vehicle_screen": "TRK",
    "global_garage_screen": "GGR", "user_garage_processing": "GGR", "user_garage_mfa": "GGR",
    "gauntlet_daily_fsm": "GTL", "mea_strategy": "GTL", "ma9_pack": "PKG", "resource_pack": "PKG",
    "remote_config": "CFG", "status_server": "SRV",
}


def _value(value):
    text = str(value).lower() if isinstance(value, bool) else str(value)
    text = text.replace("\r", "\\r").replace("\n", "\\n")
    if "=" in text:
        return "'" + text.replace("'", "'\"'\"'") + "'"
    return shlex.quote(text)


def format_line(prefix, code, msg, fields):
    if prefix not in PREFIXES.values() or not 1 <= code <= 999:
        raise ValueError("invalid log tag")
    parts = [f"[MA9][{prefix}-{code:03d}]"]
    if msg:
        parts.append(_value(msg))
    for name, value in fields.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name):
            raise ValueError("invalid field")
        if re.search("url|secret|password|token|authorization|account|endpoint", name, re.I):
            value = "redacted"
        parts.append(f"{name}={_value(value)}")
    return " ".join(parts)


def log(prefix, code, msg, **fields):
    logging.getLogger("ma9." + prefix).info(format_line(prefix, code, msg, fields))


def make_logger(prefix):
    numbers = count(100)

    def emit(msg, **fields):
        log(prefix, 100 + (next(numbers) - 100) % 900, msg, **fields)
    return emit
