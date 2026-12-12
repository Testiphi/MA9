"""Clean baseline portable Agent entry for MA9.

Registers only production/baseline actions:
- ``runtime_action``: multiplayer loop, duel 5-car weak defense setup,
  runtime self-check, and account-conflict recovery.
- ``ma9_agent.user_garage_mfa``: user garage auto-scan/export, saved-scan
  processing, and cumulative garage merge.

Historical one-off test/evidence/probing entries (05LE arena fresh validation,
05LN 21C detail evidence, 05KZ personal selection preview, and 16/32/96-segment
global coverage / 300-swipe raw-evidence probes) are intentionally excluded.
"""
from __future__ import annotations

import sys
from pathlib import Path

from maa.agent.agent_server import AgentServer
from maa.tasker import Tasker

import runtime_action  # noqa: F401 - multiplayer, duel defense, self-check, account conflict
from ma9_agent import user_garage_mfa  # noqa: F401 - user garage scan, export, accumulate


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("Agent socket id required")
    root = Path(sys.executable).resolve().parents[2]
    debug = root / "debug"
    debug.mkdir(exist_ok=True)
    import logging
    from logging.handlers import RotatingFileHandler
    engine = logging.getLogger("ma9")
    engine.setLevel(logging.INFO)
    engine.propagate = False
    engine.addHandler(RotatingFileHandler(debug / "ma9-events.log", maxBytes=2097152,
                                        backupCount=3, encoding="utf8", delay=True))
    Tasker.set_log_dir(str(debug))
    from ma9_agent.status_server import start_local
    dashboard = start_local(root)
    AgentServer.start_up(sys.argv[-1])
    try:
        AgentServer.join()
    finally:
        AgentServer.shut_down()
        if dashboard:
            dashboard.shutdown()
            dashboard.server_close()


if __name__ == "__main__":
    main()
