# Opaque-box HTTP client wrapper for Sisa /v1/* and /healthz endpoints with JWT & HMAC auth.

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Self

import httpx

# --- Credential Resolution & Response Types ---

# Resolved context tuple: (email, password, access_token, webhook_key_id, webhook_secret).
ResolvedCredentials = tuple[str | None, str | None, str | None, str | None, str | None]
AuthResolver = Callable[[str, str | None, str | None], ResolvedCredentials]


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


# --- Pure Cryptographic & JWT Inspection Helpers (Stdlib Only) ---


def sign_webhook_body(secret: str, raw_body: bytes) -> str:
    """Compute canonical X-Sisa-Signature HMAC-SHA256 header over exact raw UTF-8 body bytes."""
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def decode_jwt_claims_unverified(token: str) -> dict[str, Any]:
    """Decode JWT payload claims without signature verification (opaque-box claim audit only)."""
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError(f"Expected 3-segment JWT, got {len(parts)} segments")
    payload_b64 = parts[1]
    padding = "=" * (-len(payload_b64) % 4)
    raw = base64.urlsafe_b64decode(f"{payload_b64}{padding}".encode("ascii"))
    parsed = json.loads(raw.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("Decoded JWT payload is not a JSON object")
    return parsed


# --- Opaque-Box Sisa API Client ---


class SisaApiClient:
    """Thin opaque-box HTTP client using JWT Bearer login and per-chain HMAC webhook signing."""

    def __init__(
        self,
        base_url: str,
        *,
        chain_id: str | None = None,
        role: str | None = "hq_ops",
        user_id: str | None = None,
        email: str | None = None,
        password: str | None = None,
        access_token: str | None = None,
        refresh_token: str | None = None,
        csrf_token: str | None = None,
        webhook_key_id: str | None = None,
        webhook_secret: str | None = None,
        legacy_headers: bool = False,
        use_bearer: bool = False,
        timeout: float = 15.0,
        client: httpx.Client | None = None,
        auth_resolver: AuthResolver | None = None,
        _token_cache: dict[tuple[str, str | None], dict[str, str | None]] | None = None,
        _lock: threading.Lock | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.chain_id = chain_id
        self.role = role
        self.user_id = user_id
        self.email = email
        self.password = password
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.csrf_token = csrf_token
        self.webhook_key_id = webhook_key_id
        self.webhook_secret = webhook_secret
        # Legacy Phase 4 header/sisa-demo opt-in strictly for negative 401 security tests.
        self.legacy_headers = legacy_headers
        self.use_bearer = use_bearer
        self._timeout = timeout
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            trust_env=False,
        )
        self._auth_resolver = auth_resolver
        self._token_cache: dict[tuple[str, str | None], dict[str, str | None]] = (
            _token_cache if _token_cache is not None else {}
        )
        self._lock = _lock if _lock is not None else threading.Lock()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _ensure_resolved_credentials_unlocked(self) -> None:
        """Resolve lazy credentials/tokens via auth_resolver (caller must hold self._lock)."""
        if (
            self.access_token is None
            and self.email is None
            and self._auth_resolver is not None
            and self.chain_id is not None
        ):
            email, password, access_token, wh_key_id, wh_secret = self._auth_resolver(
                self.chain_id,
                self.role,
                self.user_id,
            )
            self.email = email
            self.password = password
            if access_token is not None:
                self.access_token = access_token
            if self.webhook_key_id is None and wh_key_id is not None:
                self.webhook_key_id = wh_key_id
            if self.webhook_secret is None and wh_secret is not None:
                self.webhook_secret = wh_secret

    def _ensure_resolved_credentials(self) -> None:
        """Thread-safe wrapper resolving lazy credentials/tokens via auth_resolver."""
        with self._lock:
            self._ensure_resolved_credentials_unlocked()

    def ensure_authenticated(self) -> str | None:
        """Return a valid cached or freshly logged-in Bearer access token, if configured."""
        if self.legacy_headers:
            return None
        with self._lock:
            if self.access_token is not None:
                return self.access_token
            self._ensure_resolved_credentials_unlocked()
            if self.access_token is not None:
                return self.access_token
            if self.email is None or self.password is None:
                return None

            cache_key = (self.email, self.chain_id)
            cached = self._token_cache.get(cache_key)
            # Normalize chain_id=None lookups so subsequent clients reuse the resolved-chain token.
            if cached is None and self.chain_id is None:
                for (k_email, k_chain), entry in self._token_cache.items():
                    if k_email == self.email and entry.get("access_token"):
                        cached = entry
                        if k_chain is not None:
                            self.chain_id = k_chain
                        break
            if cached and cached.get("access_token"):
                self.access_token = cached["access_token"]
                self.refresh_token = cached.get("refresh_token")
                self.csrf_token = cached.get("csrf_token")
                return self.access_token
            # Perform lazy login while holding lock to avoid stampeding /v1/auth/login.
            res = self._perform_login_unlocked(self.email, self.password)
            if res.status_code != 200:
                raise RuntimeError(
                    f"Lazy login failed for {self.email} ({self.chain_id}): "
                    f"{res.status_code} {res.response.text}"
                )
            return self.access_token

    def _perform_login_unlocked(
        self,
        email: str,
        password: str,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> ApiCallResult:
        """Execute POST /v1/auth/login and cache tokens on 200 OK."""
        req_headers = dict(extra_headers) if extra_headers else {}
        t0 = time.perf_counter()
        resp = self._client.request(
            "POST",
            "/v1/auth/login",
            json={"email": email, "password": password},
            headers=req_headers,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        result = ApiCallResult(response=resp, elapsed_ms=elapsed_ms)
        if resp.status_code == 200:
            data = resp.json()
            self.email = email
            self.password = password
            self.access_token = data.get("accessToken")
            self.refresh_token = data.get("refreshToken")
            self.csrf_token = data.get("csrfToken")
            user_obj = data.get("user") or {}
            if isinstance(user_obj, dict):
                if self.chain_id is None:
                    self.chain_id = user_obj.get("chainId")
                if self.user_id is None:
                    self.user_id = user_obj.get("userId")
                if user_obj.get("role"):
                    self.role = user_obj.get("role")
            self._token_cache[(email, self.chain_id)] = {
                "access_token": self.access_token,
                "refresh_token": self.refresh_token,
                "csrf_token": self.csrf_token,
            }
        return result

    def build_headers(
        self,
        *,
        chain_id: str | None = None,
        role: str | None = None,
        user_id: str | None = None,
        use_bearer: bool | None = None,
        include_auth: bool = True,
        legacy_headers: bool | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """Build Authorization Bearer JWT headers (or explicit legacy headers for negative tests)."""
        headers: dict[str, str] = {}
        use_legacy = self.legacy_headers if legacy_headers is None else legacy_headers
        if include_auth:
            if use_legacy:
                # Reserved exclusively for negative security tests proving Phase 4 bypasses return 401.
                eff_chain = chain_id if chain_id is not None else self.chain_id
                eff_role = role if role is not None else self.role
                eff_user = user_id if user_id is not None else self.user_id
                bearer = use_bearer if use_bearer is not None else self.use_bearer
                if eff_chain:
                    if bearer:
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
            else:
                token = self.ensure_authenticated()
                if token:
                    headers["Authorization"] = f"Bearer {token}"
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
        legacy_headers: bool | None = None,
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
            legacy_headers=legacy_headers,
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
        user_id: str | None = None,
        email: str | None = None,
        password: str | None = None,
        access_token: str | None = None,
        webhook_key_id: str | None = None,
        webhook_secret: str | None = None,
        legacy_headers: bool = False,
        use_bearer: bool = False,
    ) -> SisaApiClient:
        """Create a scoped client with an isolated httpx.Client cookie jar and shared token cache."""
        eff_chain = chain_id if chain_id is not None else self.chain_id
        return SisaApiClient(
            self.base_url,
            chain_id=eff_chain,
            role=role,
            user_id=user_id,
            email=email,
            password=password,
            access_token=access_token,
            webhook_key_id=webhook_key_id,
            webhook_secret=webhook_secret,
            legacy_headers=legacy_headers,
            use_bearer=use_bearer,
            timeout=self._timeout,
            auth_resolver=self._auth_resolver,
            _token_cache=self._token_cache,
            _lock=self._lock,
        )

    # --- Phase 5 Authentication & Admin User Endpoints ---

    def get_auth_config(self) -> ApiCallResult:
        return self.request("GET", "/v1/auth/config", include_auth=False)

    def login(
        self,
        email: str | None = None,
        password: str | None = None,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> ApiCallResult:
        with self._lock:
            eff_email = email if email is not None else self.email
            eff_password = password if password is not None else self.password
            if eff_email is None or eff_password is None:
                raise ValueError("email and password are required for login()")
            return self._perform_login_unlocked(
                eff_email,
                eff_password,
                extra_headers=extra_headers,
            )

    def refresh(
        self,
        refresh_token: str | None = None,
        *,
        use_cookie: bool = False,
        csrf_token: str | None = None,
        include_csrf: bool = True,
        extra_headers: dict[str, str] | None = None,
    ) -> ApiCallResult:
        """Rotate refresh token using either HttpOnly cookie + X-Sisa-CSRF or JSON body."""
        headers: dict[str, str] = {}
        kwargs: dict[str, Any] = {}
        with self._lock:
            if use_cookie:
                if include_csrf:
                    eff_csrf = (
                        csrf_token or self.csrf_token or self._client.cookies.get("sisa_csrf_token")
                    )
                    if eff_csrf is not None:
                        headers["X-Sisa-CSRF"] = eff_csrf
            else:
                eff_refresh = refresh_token if refresh_token is not None else self.refresh_token
                if eff_refresh is not None:
                    kwargs["json"] = {"refreshToken": eff_refresh}
        if extra_headers:
            headers.update(extra_headers)
        res = self.request(
            "POST",
            "/v1/auth/refresh",
            include_auth=False,
            headers=headers,
            **kwargs,
        )
        if res.status_code == 200:
            data = res.json()
            with self._lock:
                self.access_token = data.get("accessToken")
                self.refresh_token = data.get("refreshToken")
                self.csrf_token = data.get("csrfToken")
                user_obj = data.get("user") or {}
                if isinstance(user_obj, dict) and self.chain_id is None:
                    self.chain_id = user_obj.get("chainId")
                if self.email is not None:
                    self._token_cache[(self.email, self.chain_id)] = {
                        "access_token": self.access_token,
                        "refresh_token": self.refresh_token,
                        "csrf_token": self.csrf_token,
                    }
        return res

    def logout(
        self,
        *,
        refresh_token: str | None = None,
        use_cookie: bool = False,
        csrf_token: str | None = None,
        include_csrf: bool = True,
        include_bearer: bool = True,
        extra_headers: dict[str, str] | None = None,
    ) -> ApiCallResult:
        """Revoke active session/token family and clear local cached tokens."""
        headers: dict[str, str] = {}
        kwargs: dict[str, Any] = {}
        with self._lock:
            if use_cookie and include_csrf:
                eff_csrf = (
                    csrf_token or self.csrf_token or self._client.cookies.get("sisa_csrf_token")
                )
                if eff_csrf is not None:
                    headers["X-Sisa-CSRF"] = eff_csrf
            if not use_cookie:
                eff_refresh = refresh_token if refresh_token is not None else self.refresh_token
                if eff_refresh is not None:
                    kwargs["json"] = {"refreshToken": eff_refresh}
        if extra_headers:
            headers.update(extra_headers)
        res = self.request(
            "POST",
            "/v1/auth/logout",
            include_auth=include_bearer,
            headers=headers,
            **kwargs,
        )
        with self._lock:
            if self.email is not None:
                self._token_cache.pop((self.email, self.chain_id), None)
                if self.chain_id is None:
                    for key in [k for k in self._token_cache if k[0] == self.email]:
                        self._token_cache.pop(key, None)
            self.access_token = None
            self.refresh_token = None
            self.csrf_token = None
        return res

    def get_auth_me(self, *, extra_headers: dict[str, str] | None = None) -> ApiCallResult:
        return self.request("GET", "/v1/auth/me", extra_headers=extra_headers)

    def list_users(self, *, extra_headers: dict[str, str] | None = None) -> ApiCallResult:
        return self.request("GET", "/v1/users", extra_headers=extra_headers)

    def create_user(
        self,
        payload: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> ApiCallResult:
        return self.request("POST", "/v1/users", json=payload, extra_headers=extra_headers)

    def patch_user(
        self,
        user_id: str,
        payload: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> ApiCallResult:
        return self.request(
            "PATCH",
            f"/v1/users/{user_id}",
            json=payload,
            extra_headers=extra_headers,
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
        key_id: str | None = None,
        secret: str | None = None,
        include_signature: bool = True,
        include_auth: bool = False,
        raw_body_override: bytes | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> ApiCallResult:
        """Send POS webhook signed with per-chain HMAC-SHA256 over exact raw JSON bytes."""
        with self._lock:
            self._ensure_resolved_credentials_unlocked()
            eff_key_id = key_id if key_id is not None else self.webhook_key_id
            eff_secret = secret if secret is not None else self.webhook_secret
        raw_body = (
            raw_body_override
            if raw_body_override is not None
            else json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        )
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if include_signature and eff_key_id is not None and eff_secret is not None:
            headers["X-Sisa-Key-Id"] = eff_key_id
            headers["X-Sisa-Signature"] = sign_webhook_body(eff_secret, raw_body)
        path = (
            f"/v1/ingest/pos-webhook/{chain_path_id}" if chain_path_id else "/v1/ingest/pos-webhook"
        )
        return self.request(
            "POST",
            path,
            content=raw_body,
            headers=headers,
            include_auth=include_auth,
            extra_headers=extra_headers,
        )

    def get_prep_today(
        self,
        outlet_id: str | None = None,
        business_date: str | None = None,
    ) -> ApiCallResult:
        params: dict[str, str] = {}
        if outlet_id is not None:
            params["outletId"] = outlet_id
        if business_date is not None:
            params["businessDate"] = business_date
        return self.request("GET", "/v1/prep/today", params=params or None)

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

    def trigger_backtest(self, body: dict[str, Any] | None = None) -> ApiCallResult:
        return self.request("POST", "/v1/models/backtest", json=body or {}, timeout=60.0)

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

    def create_item(self, payload: dict[str, Any]) -> ApiCallResult:
        return self.request("POST", "/v1/items", json=payload)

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
