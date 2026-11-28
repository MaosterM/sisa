"""Smoke tests for sisa_features, sisa_ml, and core ML/DB dependencies."""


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


# --- Bootstrap CLI Entrypoint ---
def test_bootstrap_stub_runs_cleanly() -> None:
    """Verify M1 bootstrap entrypoint returns a valid summary and exits with code 0."""
    from sisa_ml.bootstrap import main, run_bootstrap

    summary = run_bootstrap(
        mongo_uri="mongodb://127.0.0.1:27017",
        redis_url="redis://127.0.0.1:6379/0",
        mlflow_uri="http://127.0.0.1:5000",
        days=730,
        seed=42,
    )
    assert summary.status == "ok_m1_stub"
    assert summary.days == 730
    assert summary.seed == 42
    assert main(["--days", "730", "--seed", "42"]) == 0
