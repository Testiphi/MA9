"""Race budgets shared by the Android host and state-machine adapters."""
from collections.abc import Mapping
from typing import Any

_LIMITS = {1: "one", 5: "five", -1: "available"}


def android_round_limit(opts: Mapping[str, Any]) -> int | None:
    """One or five races, existing resources, or explicit custom_rounds (1..9999). Preview has zero starts."""
    mode, raw = opts.get("mode", "preview"), opts.get("rounds", 1)
    if mode not in ("preview", "race") or type(raw) is not int or raw not in _LIMITS:
        raise ValueError("请选择预演、1 局、5 局或用完现有票油")
    if mode == "preview" and raw != 1:
        raise ValueError("预演不会发车，请选择一个预演项目")
    run_limit = opts.get("run_limit")
    if run_limit is not None and (not isinstance(run_limit, str) or run_limit != _LIMITS[raw]):
        raise ValueError("局数和运行档位不一致")
    custom = opts.get("custom_rounds")
    if custom is not None:
        if mode != "race" or type(custom) is not int or not (1 <= custom <= 9999):
            raise ValueError("自定义局数需为 1~9999 的正整数")
        return custom
    return None if raw == -1 else raw
