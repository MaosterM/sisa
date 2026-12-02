"""MLflow tracking & registry wrapper for Sisa forecasting models."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import lightgbm as lgb
import mlflow
from mlflow.exceptions import MlflowException

from sisa_features import FEATURE_SCHEMA_VERSION
from sisa_features.calendar import UTC_TZ
from sisa_ml.backtest.engine import BacktestReport
from sisa_ml.models.lgbm_quantile import QUANTILE_ALPHAS, LGBMQuantileBundle

logger = logging.getLogger("sisa_ml.mlflow_registry")


# --- Log Result Schema ---
@dataclass(frozen=True)
class MLflowLogResult:
    """Tracking metadata returned after logging a model run to MLflow."""

    run_id: str
    artifact_uri: str
    model_name: str
    registered_version: str | None = None


# --- MLflow Tracking & Registry Adapter ---
class SisaMLflowRegistry:
    """Safe MLflow tracking/registry adapter supporting http:// and file:/// URIs."""

    def __init__(
        self,
        tracking_uri: str,
        experiment_name: str = "sisa-forecasting",
        allow_local_fallback: bool = True,
        fallback_dir: Path | None = None,
    ) -> None:
        self.experiment_name = experiment_name
        self.allow_local_fallback = allow_local_fallback
        self.fallback_dir = fallback_dir or (Path.cwd() / ".mlruns")
        self.tracking_uri = self._resolve_tracking_uri(tracking_uri)

    def _resolve_tracking_uri(self, uri: str) -> str:
        """Guard against SQLAlchemy 2.1 sqlite:/// incompatibility in mlflow 2.22.5."""
        if uri.startswith("sqlite:///"):
            if not self.allow_local_fallback:
                raise ValueError(
                    "sqlite:/// MLflow backend is incompatible with sqlalchemy>=2.1; "
                    "use http:// or file:///"
                )
            self.fallback_dir.mkdir(parents=True, exist_ok=True)
            resolved = self.fallback_dir.resolve().as_uri()
            logger.warning("Replacing sqlite:/// tracking URI with file store %s", resolved)
            return resolved

        if uri.startswith(("http://", "https://")):
            try:
                mlflow.set_tracking_uri(uri)
                mlflow.get_experiment_by_name(self.experiment_name)
                return uri
            except Exception as exc:
                if not self.allow_local_fallback:
                    raise
                self.fallback_dir.mkdir(parents=True, exist_ok=True)
                resolved = self.fallback_dir.resolve().as_uri()
                logger.warning(
                    "MLflow server %s unreachable (%s); falling back to %s",
                    uri,
                    exc,
                    resolved,
                )
                return resolved

        return uri

    def log_model_run(
        self,
        algorithm: str,
        model_version_id: str,
        report: BacktestReport,
        chain_scope: str = "__global__",
        lgbm_bundle: LGBMQuantileBundle | None = None,
    ) -> MLflowLogResult:
        """Log params, backtest metrics, summary JSON, and quantile model artifacts."""
        mlflow.set_tracking_uri(self.tracking_uri)
        mlflow.set_experiment(self.experiment_name)

        summary = report.models[algorithm]
        metrics = summary.metrics
        run_name = f"{model_version_id}_{algorithm}"

        with mlflow.start_run(run_name=run_name) as run:
            mlflow.log_params(
                {
                    "model_version_id": model_version_id,
                    "algorithm": algorithm,
                    "feature_schema_version": FEATURE_SCHEMA_VERSION,
                    "folds": report.n_folds,
                    "horizon_hours": report.horizon_hours,
                    "chain_scope": chain_scope,
                    "backtest_start_date": report.start_date,
                    "backtest_end_date": report.end_date,
                }
            )
            mlflow.log_metrics(
                {
                    "wape": metrics.wape,
                    "bias": metrics.bias,
                    "pinball_loss": metrics.pinball_loss,
                    "pinball_p10": metrics.pinball_p10,
                    "pinball_p50": metrics.pinball_p50,
                    "pinball_p90": metrics.pinball_p90,
                    "coverage_80": metrics.coverage_80,
                }
            )
            mlflow.log_dict(
                {
                    "model_version_id": model_version_id,
                    "algorithm": algorithm,
                    "start_date": report.start_date,
                    "end_date": report.end_date,
                    "n_folds": report.n_folds,
                    "metrics": {
                        "wape": metrics.wape,
                        "bias": metrics.bias,
                        "pinball_loss": metrics.pinball_loss,
                        "pinball_p10": metrics.pinball_p10,
                        "pinball_p50": metrics.pinball_p50,
                        "pinball_p90": metrics.pinball_p90,
                        "coverage_80": metrics.coverage_80,
                    },
                    "promotion_eligible": report.promotion_decision.eligible,
                },
                "backtest_summary.json",
            )

            registered_version: str | None = None
            if algorithm == "lgbm_quantile" and lgbm_bundle is not None:
                req_spec = [f"lightgbm=={lgb.__version__}"]
                for alpha in QUANTILE_ALPHAS:
                    q_tag = int(round(alpha * 100))
                    # Explicit pip_requirements skips slow subprocess pip environment probing
                    mlflow.lightgbm.log_model(
                        lgbm_bundle.models[alpha],
                        artifact_path=f"model_p{q_tag}",
                        pip_requirements=req_spec,
                    )
                mlflow.log_dict(
                    {
                        "feature_columns": list(lgbm_bundle.feature_columns),
                        "categorical_columns": list(lgbm_bundle.categorical_columns),
                        "category_levels": lgbm_bundle.category_levels,
                        "feature_schema_version": lgbm_bundle.feature_schema_version,
                        "trained_at": lgbm_bundle.trained_at.isoformat(),
                    },
                    "bundle_meta.json",
                )
                try:
                    reg = mlflow.register_model(
                        f"runs:/{run.info.run_id}/model_p50",
                        "sisa-lgbm-quantile",
                    )
                    registered_version = str(reg.version)
                except MlflowException as exc:
                    logger.info("MLflow model registration skipped: %s", exc)
            else:
                mlflow.log_dict(
                    {
                        "algorithm": algorithm,
                        "season_length": 168 if algorithm == "seasonal_naive" else 24,
                        "horizon_hours": report.horizon_hours,
                    },
                    "model_config.json",
                )

            return MLflowLogResult(
                run_id=str(run.info.run_id),
                artifact_uri=str(run.info.artifact_uri),
                model_name=model_version_id,
                registered_version=registered_version,
            )

    def load_lgbm_bundle(self, run_id: str) -> LGBMQuantileBundle:
        """Reload P10/P50/P90 LightGBM regressors and category metadata from an MLflow run."""
        mlflow.set_tracking_uri(self.tracking_uri)
        client = mlflow.tracking.MlflowClient(tracking_uri=self.tracking_uri)
        artifact_paths = {a.path for a in client.list_artifacts(run_id)}
        if "bundle_meta.json" not in artifact_paths:
            raise FileNotFoundError(f"MLflow run '{run_id}' does not contain bundle_meta.json")
        meta_path = Path(
            mlflow.artifacts.download_artifacts(run_id=run_id, artifact_path="bundle_meta.json")
        )
        meta: dict[str, Any] = json.loads(meta_path.read_text(encoding="utf-8"))

        models: dict[float, Any] = {}
        for alpha in QUANTILE_ALPHAS:
            q_tag = int(round(alpha * 100))
            models[alpha] = mlflow.lightgbm.load_model(f"runs:/{run_id}/model_p{q_tag}")

        trained_raw = meta.get("trained_at")
        trained_at = (
            datetime.fromisoformat(trained_raw)
            if isinstance(trained_raw, str)
            else datetime.now(UTC_TZ)
        )
        return LGBMQuantileBundle(
            models=models,
            feature_columns=tuple(meta["feature_columns"]),
            categorical_columns=tuple(meta["categorical_columns"]),
            category_levels={str(k): list(v) for k, v in meta["category_levels"].items()},
            feature_schema_version=str(meta["feature_schema_version"]),
            trained_at=trained_at,
        )
