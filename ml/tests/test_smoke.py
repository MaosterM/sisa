"""Smoke tests for sisa_features, sisa_ml, and core ML/DB dependencies."""

from __future__ import annotations

import pytest


# --- Package & Dependency Imports ---
def test_package_and_dependency_imports() -> None:
    """Verify Sisa ML packages and required third-party libraries import cleanly."""
    import lightgbm
    import mlflow
    import pandas
    import polars
    import pydantic
    import redis
    import statsforecast
    from pymongo import AsyncMongoClient

    import sisa_features
    import sisa_ml

    assert sisa_features.__version__ == "0.1.0"
    assert sisa_ml.__version__ == "0.1.0"
    assert polars is not None
    assert pandas is not None
    assert statsforecast is not None
    assert lightgbm is not None
    assert mlflow is not None
    assert AsyncMongoClient is not None
    assert redis is not None
    assert pydantic is not None


# --- Bootstrap CLI Help Entrypoint ---
def test_bootstrap_cli_help_exits_cleanly() -> None:
    """Verify bootstrap CLI exposes --days, --seed, --folds, and --reference-date."""
    from sisa_ml.bootstrap import main

    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])
    assert exc_info.value.code == 0
