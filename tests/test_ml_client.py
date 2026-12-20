from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from app.config import Settings
from integrations.mercadolibre.client import (
    MLApiError,
    MLListingItem,
    MLSearchResult,
    MercadoLibreReadClient,
    summarize_search_result,
)


def _cfg() -> Settings:
    return Settings(_env_file=None, ml_site_id="MEC")


def test_client_rejects_non_https_base_url() -> None:
    cfg = Settings(_env_file=None, ml_api_base_url="http://api.mercadolibre.com")
    with pytest.raises(ValueError, match="HTTPS"):
        MercadoLibreReadClient(cfg=cfg)


def test_search_listings_parses_payload_and_sends_bearer_token() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/sites/MEC/search"
        assert request.url.params["q"] == "consola retro"
        assert request.url.params["limit"] == "10"
        assert request.url.params["offset"] == "0"
        assert request.headers["Authorization"] == "Bearer APP_USR-test-token"
        return httpx.Response(
            200,
            json={
                "paging": {"total": 42, "limit": 10, "offset": 0},
                "results": [
                    {
                        "id": "MEC123456789",
                        "title": "Consola Retro 520",
                        "price": 24.99,
                        "currency_id": "USD",
                        "seller": {"id": 101},
                        "permalink": "https://articulo.mercadolibre.com.ec/MEC-123456789",
                        "condition": "new",
                        "available_quantity": 5,
                    },
                    {
                        "id": "MEC987654321",
                        "title": "Consola Retro Plus",
                        "price": "30.00",
                        "currency_id": "USD",
                        "seller_id": 202,
                    },
                ],
            },
        )

    client = MercadoLibreReadClient(cfg=_cfg(), transport=httpx.MockTransport(handler))
    result = asyncio.run(
        client.search_listings(
            "consola retro",
            limit=10,
            offset=0,
            access_token=SecretStr("APP_USR-test-token"),
        )
    )
    assert result.total_results == 42
    assert len(result.items) == 2
    assert result.items[0].price == Decimal("24.99")
    assert result.items[0].seller_id == 101
    assert result.items[1].seller_id == 202
    assert result.items[1].sold_quantity is None


@pytest.mark.parametrize(
    ("query", "limit", "offset"),
    [
        ("", 10, 0),
        ("   ", 10, 0),
        ("bad\nquery", 10, 0),
        ("ok", 0, 0),
        ("ok", 51, 0),
        ("ok", True, 0),
        ("ok", 10, -1),
        ("ok", 10, 1001),
    ],
)
def test_search_listings_validates_inputs(query: str, limit: int, offset: int) -> None:
    client = MercadoLibreReadClient(cfg=_cfg())
    with pytest.raises(ValueError):
        asyncio.run(client.search_listings(query, limit=limit, offset=offset))


@pytest.mark.parametrize("bad_id", ["../users/me", "MEC-123456", "mec12", "123456789"])
def test_get_item_rejects_invalid_id(bad_id: str) -> None:
    client = MercadoLibreReadClient(cfg=_cfg())
    with pytest.raises(ValueError):
        asyncio.run(client.get_item(bad_id))


def test_get_item_and_current_user_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/items/MEC123456789":
            return httpx.Response(
                200,
                json={"id": "MEC123456789", "title": "Item OK", "price": 19.5, "currency_id": "USD"},
            )
        if request.url.path == "/users/me":
            return httpx.Response(
                200,
                json={"id": 555001, "nickname": "DAVID_EC", "site_id": "MEC"},
            )
        return httpx.Response(404)

    client = MercadoLibreReadClient(cfg=_cfg(), transport=httpx.MockTransport(handler))
    item = asyncio.run(client.get_item("mec123456789"))
    user = asyncio.run(client.get_current_user(SecretStr("APP_USR-ok")))
    assert item.id == "MEC123456789"
    assert item.price == Decimal("19.5")
    assert user.id == 555001
    assert user.site_id == "MEC"


def test_rejects_whitespace_in_access_token() -> None:
    client = MercadoLibreReadClient(cfg=_cfg())
    with pytest.raises(ValueError, match="access_token"):
        asyncio.run(client.get_current_user(SecretStr("bad\r\ntoken")))


def test_rate_limit_and_redirect_not_followed_without_token_leak() -> None:
    calls = 0

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(302, headers={"Location": "https://evil.example/steal"})

    client_redir = MercadoLibreReadClient(cfg=_cfg(), transport=httpx.MockTransport(redirect_handler))
    with pytest.raises(MLApiError) as exc_redir:
        asyncio.run(client_redir.get_current_user(SecretStr("APP_USR-secret-123")))
    assert calls == 1
    assert exc_redir.value.status_code == 302
    assert "APP_USR-secret-123" not in str(exc_redir.value)

    def limit_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "30"})

    client_429 = MercadoLibreReadClient(cfg=_cfg(), transport=httpx.MockTransport(limit_handler))
    with pytest.raises(MLApiError) as exc_429:
        asyncio.run(client_429.search_listings("test", access_token=SecretStr("APP_USR-secret-123")))
    assert exc_429.value.status_code == 429
    assert exc_429.value.retry_after_seconds == 30
    assert "APP_USR-secret-123" not in str(exc_429.value)


def test_summarize_search_result_separates_currencies_and_flags_conflict() -> None:
    result = MLSearchResult(
        site_id="MEC",
        query="consola",
        total_results=3,
        offset=0,
        limit=20,
        items=[
            MLListingItem(id="MEC100001", price=Decimal("10.00"), currency_id="USD", seller_id=101),
            MLListingItem(id="MEC100002", price=Decimal("15.04"), currency_id="USD", seller_id=101),
            MLListingItem(id="MEC100003", price=Decimal("9999.00"), currency_id="ARS", seller_id=202),
        ],
    )
    snap = summarize_search_result(
        result,
        price_conflict_ratio_threshold=Decimal("1.50"),
        observed_at_utc=datetime(2026, 12, 20, 16, 0, tzinfo=timezone.utc),
    )
    assert snap.observed_at_utc == "2026-12-20T16:00:00Z"
    assert snap.unique_sellers_in_sample == 2
    assert snap.currency_ids_in_sample == ["ARS", "USD"]
    assert snap.usd_prices_count == 2
    assert snap.min_price_usd == Decimal("10.00")
    assert snap.median_price_usd == Decimal("12.52")
    assert snap.max_price_usd == Decimal("15.04")
    assert snap.price_dispersion_ratio == Decimal("1.5040")
    assert snap.price_conflict_flag is True


def test_summarize_empty_search_result() -> None:
    empty = MLSearchResult(site_id="MEC", query="nada", total_results=0, offset=0, limit=20, items=[])
    snap = summarize_search_result(empty)
    assert snap.sample_listings_count == 0
    assert snap.min_price_usd is None
    assert snap.median_price_usd is None
    assert snap.max_price_usd is None
    assert snap.price_dispersion_ratio is None
    assert snap.price_conflict_flag is False