from __future__ import annotations

import asyncio
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.config import Settings
from integrations.mercadolibre.oauth_service import (
    MLOAuthConfigError,
    MLOAuthRequestError,
    MercadoLibreOAuthService,
    generate_pkce_pair,
)


def _ready_settings() -> Settings:
    return Settings(
        _env_file=None,
        ml_client_id="7809614633639613",
        ml_client_secret="real_secret_value_123",
    )


def test_generate_pkce_pair_is_unique_and_valid() -> None:
    p1 = generate_pkce_pair()
    p2 = generate_pkce_pair()
    assert p1.code_verifier != p2.code_verifier
    assert p1.state != p2.state
    assert "=" not in p1.code_challenge
    assert len(p1.code_verifier) >= 43


def test_build_authorization_url_contains_pkce_params() -> None:
    service = MercadoLibreOAuthService(cfg=_ready_settings())
    pkce = generate_pkce_pair()
    url = service.build_authorization_url(pkce)

    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.netloc == "auth.mercadolibre.com.ec"
    assert parsed.path == "/authorization"
    assert qs["client_id"] == ["7809614633639613"]
    assert qs["code_challenge"] == [pkce.code_challenge]
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["state"] == [pkce.state]


def test_oauth_blocks_when_credentials_not_ready() -> None:
    cfg = Settings(
        _env_file=None,
        ml_client_id="7809614633639613",
        ml_client_secret="PENDIENTE_APROBACION_ML",
    )
    service = MercadoLibreOAuthService(cfg=cfg)
    with pytest.raises(MLOAuthConfigError):
        service.build_authorization_url(generate_pkce_pair())


def test_exchange_code_for_token_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == "https://api.mercadolibre.com/oauth/token"
        body = request.content.decode("utf-8")
        assert "grant_type=authorization_code" in body
        assert "code=TG-test-code" in body
        assert "code_verifier=test-verifier" in body
        return httpx.Response(
            200,
            json={
                "access_token": "APP_USR-secret-access",
                "token_type": "Bearer",
                "expires_in": 21600,
                "scope": "read offline_access",
                "user_id": 123456,
                "refresh_token": "TG-secret-refresh",
            },
        )

    service = MercadoLibreOAuthService(
        cfg=_ready_settings(),
        transport=httpx.MockTransport(handler),
    )
    token = asyncio.run(service.exchange_code_for_token("TG-test-code", "test-verifier"))
    assert token.access_token.get_secret_value() == "APP_USR-secret-access"
    assert token.refresh_token is not None
    assert token.refresh_token.get_secret_value() == "TG-secret-refresh"
    assert "APP_USR-secret-access" not in repr(token)


def test_refresh_token_handles_http_error_without_leaking_secret() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant"})

    service = MercadoLibreOAuthService(
        cfg=_ready_settings(),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(MLOAuthRequestError) as exc_info:
        asyncio.run(service.refresh_access_token("TG-expired"))
    assert exc_info.value.status_code == 400
    assert "real_secret_value_123" not in str(exc_info.value)
