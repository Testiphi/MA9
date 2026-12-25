"""CLI entrypoint for exporting a privacy-safe, sanitized MA9 diagnostic report."""
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "agent") not in sys.path:
    sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.issue_report import (  # noqa: E402,F401
    build_issue_report,
    format_markdown,
    run_cli,
    sanitize_obj,
    sanitize_text,
)


def main(argv: list[str] | None = None) -> int:
    return run_cli(argv, default_root=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
