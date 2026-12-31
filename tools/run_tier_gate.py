"""Deterministic offline gates. Run with the project interpreter."""
import argparse
import gc
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[1]
# Keep expensive live-capture corpus sweeps in all-offline. No file is
# excluded wholesale, and the adversarial tests on these frames still run.
SWEEPS = (
    "test_v0312_mumu130.py::test_live_journey",
    "test_v7_mumu_solo_regressions.py::SoloLive::test_every_receipt_frame_independently",
)

CORE = (
    "action_scope_111", "architecture_guard", "v0312_arch_guard_expansion", "v0313_golden_trace",
    "engine_kernel", "engine_chart::EngineTests", "engine_chart::LintTests",
    "engine_chart::RecoveryTests", "engine_start::PermitTests", "engine_start::DeliveryTests",
    "p0_guard3_dark_screen", "p0_guard_defense_risk", "vehicle_risk",
    "v026_track2_risk_overlay::RiskTests", "settlement_authority",
    "event_refill_delivery", "pass_free_refill_whitelist",
    "v037_receipt_trade_and_purchase_guard::test_verified_badge_cannot_explain_another_price",
    "v037_receipt_trade_and_purchase_guard::test_purchase_retains_ownership",
)
FUNDS = ("wallet", "currency", "ledger", "refill_budget", "money", "fiat", "purse", "debit", "spending", "payment")


def main():
    started = time.perf_counter()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tier", required=True, choices=("0", "1", "all-offline"))
    tier = parser.parse_args().tier
    os.chdir(ROOT)
    sys.path[:0] = [str(ROOT), str(ROOT / "agent"), str(ROOT / "agent/tests")]
    os.environ.update(PYTHONNOUSERSITE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", MA9_TIER=tier)
    import cv2
    import pytest
    cv2.setNumThreads(4 if tier == "0" else 1)
    paths = ["agent/tests", "tools/tests"]
    if tier == "0":
        # Avoid frequent whole-suite collections during the short contract pass.
        gc.set_threshold(50000, 20, 0)
        paths = sorted(str(p) for d in paths for p in Path(d).glob("test_*.py")
                       if any(k in p.stem for k in FUNDS))
        for spec in CORE:
            name, sep, node = spec.partition("::")
            paths.append(f"agent/tests/test_{name}.py{sep}{node}")
        # Move the full multi-layout overlay matrix and ONNX sweep to Tier 1.
        # Keep price and ad splits, refill vetoes, delivery and budget contracts.
        for integration in ("test_variant_matrices", "test_nine_purchase_replays"):
            paths.append("--deselect=agent/tests/test_pass_free_refill_whitelist.py::PassTests::" + integration)
        paths.extend(("--capture=no", "-p", "no:logging"))
    elif tier == "1":
        paths.extend("--deselect=agent/tests/" + node for node in SWEEPS)
    # Prevent a previous run or a developer account from changing simulated balances.
    with TemporaryDirectory(prefix="ma9-tier-") as work:
        os.environ["MA9_ACCOUNT_MEMO_PATH"] = str(Path(work) / "memo.json")
        result = pytest.main(["-q", "--tb=short", "-p", "no:cacheprovider", *paths])
    elapsed = time.perf_counter() - started
    print(f"Tier {tier} took {elapsed:.2f}s")
    return int(result) or int(tier == "0" and elapsed >= 25)


if __name__ == "__main__":
    sys.exit(main())
