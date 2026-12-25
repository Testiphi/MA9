"""Dedicated Agent for the state machine engine. It registers one action and none of the production ones."""
import json
import sys

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.tasker import Tasker

from ma9_agent.engine.host import run_campaign
from ma9_agent.engine.ledger import LedgerError, StartBlocked
from ma9_agent.mp_continuation import Refused, exclusive
from runtime_action import find_project_root

ACTION = "ma9_engine_run"


@AgentServer.custom_action(ACTION)
class EngineRun(CustomAction):
    def run(self, context, argv):
        root = find_project_root()
        try:
            with exclusive(root / "debug"):  # The same lock as the existing multiplayer loops.
                report = run_campaign(context, root, json.loads(argv.custom_action_param or "{}"),
                                      log=lambda line: print(line, flush=True))
        except (Refused, ValueError, LedgerError, StartBlocked) as error:
            print(f"engine_refused: {error}", flush=True)
            return False
        print(json.dumps(dict(event="report", status=report.status, reason=report.reason, rounds=report.rounds),
                         ensure_ascii=False), flush=True)
        return report.status in ("finished", "deadline", "stopped")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("This Agent is started by tools/run_engine.py.")
        sys.exit(2)
    logs = find_project_root() / "debug/maafw/engine"
    logs.mkdir(parents=True, exist_ok=True)
    Tasker.set_log_dir(str(logs))
    AgentServer.start_up(sys.argv[-1])
    try:
        AgentServer.join()
    finally:
        AgentServer.shut_down()
