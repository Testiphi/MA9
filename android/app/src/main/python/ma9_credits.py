"""Chaquopy boundary for one credits attempt through the shared Android host."""
import json

from ma9_agent import android_host


def run_chaquopy_task(bundle, data, task, params, bridge, cycle):
    opts = json.loads(params)
    if (cycle is not None or task != "daily_events" or opts.get("event") != "credits"
            or opts.get("mode") != "race" or type(opts.get("rounds")) is not int or opts["rounds"] != 1):
        raise ValueError("每日金币赛仅限现有票油 1 局")
    # Preserve the full receipt, including interrupted starts, for the Android safety interlock.
    return android_host.run_chaquopy_task(bundle, data, task, params, bridge, cycle)
