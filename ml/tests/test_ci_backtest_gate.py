"""Tests for CI backtest WAPE regression gate against champion_baseline.json."""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

from sisa_ml.backtest.ci_gate import (
    DEFAULT_BASELINE_PATH,
    evaluate_wape_regression_gate,
    load_champion_baseline,
    run_ci_gate,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


# --- Live Champion Gate Check ---
def test_live_lgbm_model_passes_ci_backtest_gate() -> None:
    """Verify current deterministic LightGBM model passes against champion_baseline.json."""
    assert DEFAULT_BASELINE_PATH.exists()
    result = run_ci_gate(baseline_path=DEFAULT_BASELINE_PATH)
    assert result.passed is True
    assert math.isclose(result.delta_wape, 0.0, abs_tol=1e-6)


# --- Synthetic Threshold & Boundary Checks ---
def test_ci_gate_passes_within_2pp_and_fails_above_2pp() -> None:
    """Verify +0.019 regression passes while +0.021 regression fails."""
    baseline = load_champion_baseline(DEFAULT_BASELINE_PATH)
    baseline_wape = float(baseline["champion_wape"])

    pass_res = evaluate_wape_regression_gate(
        candidate_wape=baseline_wape + 0.019,
        baseline_wape=baseline_wape,
        max_regression=0.02,
    )
    assert pass_res.passed is True
    assert pass_res.delta_wape <= 0.02

    # Exact +0.020 boundary should pass thanks to IEEE-754 epsilon tolerance
    exact_res = evaluate_wape_regression_gate(
        candidate_wape=baseline_wape + 0.020,
        baseline_wape=baseline_wape,
        max_regression=0.02,
    )
    assert exact_res.passed is True

    fail_res = evaluate_wape_regression_gate(
        candidate_wape=baseline_wape + 0.021,
        baseline_wape=baseline_wape,
        max_regression=0.02,
    )
    assert fail_res.passed is False
    assert fail_res.delta_wape > 0.02

    invalid_res = evaluate_wape_regression_gate(
        candidate_wape=math.nan,
        baseline_wape=baseline_wape,
        max_regression=0.02,
    )
    assert invalid_res.passed is False


# --- Subprocess CLI Verification ---
def test_ci_gate_cli_exit_codes() -> None:
    """Verify python -m sisa_ml.backtest.ci_gate exits 0 on pass and 1 on >2pp regression."""
    baseline = load_champion_baseline(DEFAULT_BASELINE_PATH)
    baseline_wape = float(baseline["champion_wape"])

    pass_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "sisa_ml.backtest.ci_gate",
            "--candidate-wape",
            f"{baseline_wape + 0.019:.6f}",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert pass_proc.returncode == 0
    pass_payload = json.loads(pass_proc.stdout)
    assert pass_payload["passed"] is True

    fail_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "sisa_ml.backtest.ci_gate",
            "--candidate-wape",
            f"{baseline_wape + 0.021:.6f}",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert fail_proc.returncode == 1
    fail_payload = json.loads(fail_proc.stdout)
    assert fail_payload["passed"] is False
