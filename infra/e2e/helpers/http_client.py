# Opaque-box HTTP client wrapper for Sisa /v1/* and /healthz endpoints with latency timing.

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Self

import httpx


@dataclass
class ApiCallResult:
    """HTTP response wrapper capturing parsed JSON and wall-clock latency in ms."""

    response: httpx.Response
    elapsed_ms: float

    @property
    def status_code(self) -> int:
        return self.response.status_code

    def json(self) -> Any:
        return self.response.json()


class SisaApiClient:
    """Thin opaque-box HTTP client supporting Sisa header & Bearer caller contexts."""

    def __init__(
        self,
        base_url: str,
        *,
        chain_id: str | None = None,
        role: str | None = "hq_ops",
        user_id: str | None = "usr_e2e_tester",
        use_bearer: bool = False,
        timeout: float = 15.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.chain_id = chain_id
        self.role = role
        self.user_id = user_id
        self.use_bearer = use_bearer
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            trust_env=False,
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def build_headers(
        self,
        *,
        chain_id: str | None = None,
        role: str | None = None,
        user_id: str | None = None,
        use_bearer: bool | None = None,
        include_auth: bool = True,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """Build lightweight Phase 4 caller context headers or Bearer demo token."""
        headers: dict[str, str] = {}
        if include_auth:
            eff_chain = chain_id if chain_id is not None else self.chain_id
            eff_role = role if role is not None else self.role
            eff_user = user_id if user_id is not None else self.user_id
            bearer = use_bearer if use_bearer is not None else self.use_bearer
            if eff_chain:
                if bearer:
                    # Format: Bearer sisa-demo:<chainId>:<role>:<userId>
                    token_role = eff_role or "hq_ops"
                    token_user = eff_user or "usr_e2e"
                    headers["Authorization"] = (
                        f"Bearer sisa-demo:{eff_chain}:{token_role}:{token_user}"
                    )
                else:
                    headers["X-Sisa-Chain-Id"] = eff_chain
            if eff_role and not bearer:
                headers["X-Sisa-Role"] = eff_role
            if eff_user and not bearer:
                headers["X-Sisa-User-Id"] = eff_user
        if extra_headers:
            headers.update(extra_headers)
        return headers

    def request(
        self,
        method: str,
        path: str,
        *,
        include_auth: bool = True,
        chain_id: str | None = None,
        role: str | None = None,
        user_id: str | None = None,
        use_bearer: bool | None = None,
        extra_headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> ApiCallResult:
        """Execute an HTTP request and measure wall-clock latency in milliseconds."""
        headers = self.build_headers(
            chain_id=chain_id,
            role=role,
            user_id=user_id,
            use_bearer=use_bearer,
            include_auth=include_auth,
            extra_headers=extra_headers,
        )
        req_headers = {**headers, **kwargs.pop("headers", {})}
        t0 = time.perf_counter()
        resp = self._client.request(method, path, headers=req_headers, **kwargs)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return ApiCallResult(response=resp, elapsed_ms=elapsed_ms)

    def with_context(
        self,
        *,
        chain_id: str | None = None,
        role: str | None = "hq_ops",
        user_id: str | None = "usr_e2e_tester",
        use_bearer: bool = False,
    ) -> SisaApiClient:
        """Create a lightweight scoped client sharing the underlying connection pool."""
        return SisaApiClient(
            self.base_url,
            chain_id=chain_id,
            role=role,
            user_id=user_id,
            use_bearer=use_bearer,
            client=self._client,
        )

    # --- Convenience Endpoint Methods ---

    def healthz(self) -> ApiCallResult:
        return self.request("GET", "/healthz", include_auth=False)

    def ingest_csv(
        self,
        csv_content: str | bytes,
        *,
        filename: str = "sales_upload.csv",
        column_mapping: dict[str, str] | None = None,
        pos_provider: str | None = None,
    ) -> ApiCallResult:
        raw_bytes = csv_content.encode("utf-8") if isinstance(csv_content, str) else csv_content
        data: dict[str, str] = {}
        if column_mapping is not None:
            data["columnMapping"] = json.dumps(column_mapping)
        if pos_provider is not None:
            data["posProvider"] = pos_provider
        return self.request(
            "POST",
            "/v1/ingest/csv",
            files={"file": (filename, raw_bytes, "text/csv")},
            data=data or None,
            timeout=60.0,
        )

    def ingest_pos_webhook(
        self,
        payload: dict[str, Any],
        *,
        chain_path_id: str | None = None,
        include_auth: bool = True,
        extra_headers: dict[str, str] | None = None,
    ) -> ApiCallResult:
        path = (
            f"/v1/ingest/pos-webhook/{chain_path_id}" if chain_path_id else "/v1/ingest/pos-webhook"
        )
        return self.request(
            "POST",
            path,
            json=payload,
            include_auth=include_auth,
            extra_headers=extra_headers,
        )

    def get_prep_today(
        self,
        outlet_id: str,
        business_date: str | None = None,
    ) -> ApiCallResult:
        params: dict[str, str] = {"outletId": outlet_id}
        if business_date is not None:
            params["businessDate"] = business_date
        return self.request("GET", "/v1/prep/today", params=params)

    def patch_prep_task(
        self,
        task_id: str,
        payload: dict[str, Any],
        *,
        outlet_id: str | None = None,
        business_date: str | None = None,
    ) -> ApiCallResult:
        params: dict[str, str] = {}
        if outlet_id is not None:
            params["outletId"] = outlet_id
        if business_date is not None:
            params["businessDate"] = business_date
        return self.request(
            "PATCH",
            f"/v1/prep/tasks/{task_id}",
            json=payload,
            params=params or None,
        )

    def get_forecasts(
        self,
        outlet_id: str,
        item_id: str,
        *,
        start_date: str | None = None,
        days: int = 7,
    ) -> ApiCallResult:
        params: dict[str, Any] = {
            "outletId": outlet_id,
            "itemId": item_id,
            "days": days,
        }
        if start_date is not None:
            params["startDate"] = start_date
        return self.request("GET", "/v1/forecasts", params=params)

    def get_forecasts_grid(
        self,
        outlet_id: str,
        *,
        business_date: str | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> ApiCallResult:
        params: dict[str, Any] = {"outletId": outlet_id, "limit": limit}
        if business_date is not None:
            params["businessDate"] = business_date
        if cursor is not None:
            params["cursor"] = cursor
        return self.request("GET", "/v1/forecasts/grid", params=params)

    def get_models(self) -> ApiCallResult:
        return self.request("GET", "/v1/models")

    def get_model_backtests(self, model_version_id: str) -> ApiCallResult:
        return self.request("GET", f"/v1/models/{model_version_id}/backtests")

    def promote_model(
        self,
        model_version_id: str,
        *,
        promoted_by: str | None = "usr_ds_admin",
        body: dict[str, Any] | None = None,
    ) -> ApiCallResult:
        payload = body if body is not None else ({"promotedBy": promoted_by} if promoted_by else {})
        return self.request(
            "POST",
            f"/v1/models/{model_version_id}/promote",
            json=payload,
            timeout=60.0,
        )

    def create_waste_log(self, payload: dict[str, Any]) -> ApiCallResult:
        return self.request("POST", "/v1/waste-logs", json=payload)

    def get_waste_logs(
        self,
        *,
        outlet_id: str | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> ApiCallResult:
        params: dict[str, Any] = {"limit": limit}
        if outlet_id is not None:
            params["outletId"] = outlet_id
        if cursor is not None:
            params["cursor"] = cursor
        return self.request("GET", "/v1/waste-logs", params=params)

    def get_waste_summary(
        self,
        *,
        outlet_id: str | None = None,
        days: int = 7,
    ) -> ApiCallResult:
        params: dict[str, Any] = {"days": days}
        if outlet_id is not None:
            params["outletId"] = outlet_id
        return self.request("GET", "/v1/waste-logs/summary", params=params)

    def get_outlets(self) -> ApiCallResult:
        return self.request("GET", "/v1/outlets")

    def create_outlet(self, payload: dict[str, Any]) -> ApiCallResult:
        return self.request("POST", "/v1/outlets", json=payload)

    def patch_outlet(self, outlet_id: str, payload: dict[str, Any]) -> ApiCallResult:
        return self.request("PATCH", f"/v1/outlets/{outlet_id}", json=payload)

    def get_items(
        self,
        *,
        cursor: str | None = None,
        limit: int = 50,
    ) -> ApiCallResult:
        params: dict[str, Any] = {"limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        return self.request("GET", "/v1/items", params=params)

    def patch_item(self, item_id: str, payload: dict[str, Any]) -> ApiCallResult:
        return self.request("PATCH", f"/v1/items/{item_id}", json=payload)

    def get_public_sample_forecast(
        self,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> ApiCallResult:
        return self.request(
            "GET",
            "/v1/public/sample-forecast",
            include_auth=False,
            extra_headers=extra_headers,
        )

    def get_public_model_card(
        self,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> ApiCallResult:
        return self.request(
            "GET",
            "/v1/public/model-card",
            include_auth=False,
            extra_headers=extra_headers,
        )
