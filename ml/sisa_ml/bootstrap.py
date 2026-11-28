"""Bootstrap CLI entrypoint for Sisa seed data and initial model training."""

from __future__ import annotations

import argparse
import logging
import os
from dataclasses import dataclass

# --- Logger Configuration ---
logger = logging.getLogger("sisa_ml.bootstrap")


# --- Bootstrap Result Schema ---
@dataclass(frozen=True)
class BootstrapSummary:
    """Summary returned by run_bootstrap for verification and CLI reporting."""

    status: str
    days: int
    seed: int
    mongo_uri: str
    redis_url: str
    mlflow_uri: str


# --- Core Bootstrap Function ---
def run_bootstrap(
    mongo_uri: str | None = None,
    redis_url: str | None = None,
    mlflow_uri: str | None = None,
    days: int = 730,
    seed: int = 42,
) -> BootstrapSummary:
    """Run M1 bootstrap entrypoint stub (M2 populates full 730-day seed/train pipeline)."""
    resolved_mongo = mongo_uri or os.environ.get("MONGO_URI") or "mongodb://mongo:27017"
    resolved_redis = redis_url or os.environ.get("REDIS_URL") or "redis://redis:6379/0"
    resolved_mlflow = mlflow_uri or os.environ.get("MLFLOW_TRACKING_URI") or "http://mlflow:5000"

    logger.info(
        "M1 bootstrap skeleton ready (days=%d, seed=%d, mongo=%s, redis=%s, mlflow=%s)",
        days,
        seed,
        resolved_mongo,
        resolved_redis,
        resolved_mlflow,
    )
    return BootstrapSummary(
        status="ok_m1_stub",
        days=days,
        seed=seed,
        mongo_uri=resolved_mongo,
        redis_url=resolved_redis,
        mlflow_uri=resolved_mlflow,
    )


# --- CLI Argument Parsing & Entrypoint ---
def main(argv: list[str] | None = None) -> int:
    """Parse CLI options and invoke run_bootstrap."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    parser = argparse.ArgumentParser(description="Sisa ML seed and training bootstrap")
    parser.add_argument(
        "--days",
        type=int,
        default=int(os.getenv("SISA_BOOTSTRAP_DAYS", "730")),
        help="Number of historical synthetic sales days to seed",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=int(os.getenv("SISA_BOOTSTRAP_SEED", "42")),
        help="Deterministic random seed for synthetic generator",
    )
    args = parser.parse_args(argv)

    summary = run_bootstrap(days=args.days, seed=args.seed)
    logger.info("Bootstrap finished with status=%s", summary.status)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
