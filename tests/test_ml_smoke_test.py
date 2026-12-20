from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import httpx
import pytest

from app.config import Settings
from integrations.mercadolibre.client import MercadoLibreReadClient
from integrations.mercadolibre.oauth_service import MercadoLibreOAuthService
from scripts.ml_smoke_test import extract_oauth_callback_code, main, run_live_smoke


def _ready_settings() -> Settings:
    return Settings(
        _env_file=None,
        ml_client_id="7809614633639613",
        ml_client_secret="super_secret_ml_value",
    )


def test_extract_oauth_callback_code_from_valid_url() -> None:
    url = "https://github.com/davidpaez22710-gif/dropi-intelligence?code=TG-abc-123&state=state_ok"
    assert extract_oauth_callback_code(url, expected_state="state_ok") == "TG-abc-123"


def test_extract_oauth_callback_code_rejects_state_mismatch() -> None:
    url = "https://github.com/davidpaez22710-gif/dropi-intelligence?code=TG-abc-123&state=wrong"
    with pytest.raises(ValueError, match="state"):
        extract_oauth_callback_code(url, expected_state="state_ok")


def test_extract_oauth_callback_code_rejects_missing_code_or_oauth_error() -> None:
    with pytest.raises(ValueError, match="error OAuth"):
        extract_oauth_callback_code(
            "https://github.com/davidpaez22710-gif/dropi-intelligence?error=access_denied",
            expected_state="state_ok",
        )
    with pytest.raises(ValueError, match="code"):
        extract_oauth_callback_code(
            "https://github.com/davidpaez22710-gif/dropi-intelligence?state=state_ok",
            expected_state="state_ok",
        )


def test_check_only_returns_exit_code_2_when_placeholder(capsys: pytest.CaptureFixture[str]) -> None:
    cfg = Settings(
        _env_file=None,
        ml_client_id="7809614633639613",
        ml_client_secret="PENDIENTE_APROBACION_ML",
    )
    code = main(["--check-only"], cfg=cfg)
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 2
    assert payload["ml_oauth_ready"] is False
    assert "PENDIENTE_APROBACION_ML" not in captured.out


def test_run_live_smoke_end_to_end_mocked_without_leaking_secrets() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "APP_USR-secret-access-token",
                    "token_type": "Bearer",
                    "expires_in": 21600,
                    "scope": "read offline_access",
                    "user_id": 777001,
                    "refresh_token": "TG-secret-refresh-token",
                },
            )
        if request.url.path == "/users/me":
            assert request.headers["Authorization"] == "Bearer APP_USR-secret-access-token"
            return httpx.Response(200, json={"id": 777001, "nickname": "DROPI_EC", "site_id": "MEC"})
        if request.url.path == "/sites/MEC/search":
            return httpx.Response(
                200,
                json={
                    "paging": {"total": 2},
                    "results": [
                        {"id": "MEC100001", "title": "Item A", "price": 20.0, "currency_id": "USD", "seller": {"id": 1}},
                        {"id": "MEC100002", "title": "Item B", "price": 25.0, "currency_id": "USD", "seller": {"id": 2}},
                    ],
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    cfg = _ready_settings()
    oauth_service = MercadoLibreOAuthService(cfg=cfg, transport=transport)
    read_client = MercadoLibreReadClient(cfg=cfg, transport=transport)

    report = asyncio.run(
        run_live_smoke(
            oauth_service,
            read_client,
            code="TG-test-code",
            code_verifier="secret_verifier_value",
            query="consola",
            limit=10,
            price_conflict_ratio_threshold=Decimal("1.50"),
        )
    )
    serialized = json.dumps(report)
    assert report["user"]["id"] == 777001
    assert report["token_meta"]["has_refresh_token"] is True
    assert report["snapshot"]["median_price_usd"] == "22.50"
    assert report["snapshot"]["price_conflict_flag"] is False
    for secret in (
        "super_secret_ml_value",
        "APP_USR-secret-access-token",
        "TG-secret-refresh-token",
        "secret_verifier_value",
    ):
        assert secret not in serialized