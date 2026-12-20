from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import sys
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.config import Settings, settings as default_settings
from integrations.mercadolibre.client import (
    MLApiError,
    MercadoLibreReadClient,
    summarize_search_result,
)
from integrations.mercadolibre.oauth_service import (
    MLOAuthConfigError,
    MLOAuthRequestError,
    MercadoLibreOAuthService,
    generate_pkce_pair,
)


def extract_oauth_callback_code(user_input: str, expected_state: str) -> str:
    """Extrae el authorization_code desde la URL de callback (validando state) o código directo."""
    raw = user_input.strip()
    if not raw:
        raise ValueError("No se ingresó la URL de callback ni el código OAuth.")

    if raw.startswith(("http://", "https://")):
        parsed = urlparse(raw)
        qs = parse_qs(parsed.query)
        oauth_error = qs.get("error", [None])[0]
        if oauth_error:
            raise ValueError(f"Mercado Libre devolvió error OAuth: {oauth_error}")

        code = qs.get("code", [None])[0]
        if not code or not code.strip():
            raise ValueError("La URL de callback no contiene el parámetro 'code'.")

        returned_state = qs.get("state", [None])[0]
        if not returned_state or not secrets.compare_digest(returned_state, expected_state):
            raise ValueError("El parámetro 'state' no coincide con esta sesión PKCE.")
        return code.strip()

    if any(ch.isspace() for ch in raw):
        raise ValueError("El código OAuth no debe contener espacios.")
    return raw


async def run_live_smoke(
    oauth_service: MercadoLibreOAuthService,
    read_client: MercadoLibreReadClient,
    *,
    code: str,
    code_verifier: str,
    query: str,
    limit: int,
    price_conflict_ratio_threshold: Decimal,
) -> dict[str, Any]:
    """Ejecuta intercambio OAuth, /users/me y una búsqueda de solo lectura sin exponer secretos."""
    token = await oauth_service.exchange_code_for_token(code=code, code_verifier=code_verifier)
    user = await read_client.get_current_user(token.access_token)
    search_result = await read_client.search_listings(
        query,
        limit=limit,
        access_token=token.access_token,
    )
    snapshot = summarize_search_result(
        search_result,
        price_conflict_ratio_threshold=price_conflict_ratio_threshold,
    )
    return {
        "user": user.model_dump(mode="json"),
        "token_meta": {
            "token_type": token.token_type,
            "expires_in": token.expires_in,
            "scope": token.scope,
            "has_refresh_token": token.refresh_token is not None,
        },
        "snapshot": snapshot.model_dump(mode="json"),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Smoke test local OAuth2 + PKCE y lectura de Mercado Libre Ecuador (sin tocar SQLite)."
    )
    parser.add_argument("--query", default="consola retro", help="Término de prueba para /sites/MEC/search.")
    parser.add_argument("--limit", type=int, default=10, help="Cantidad de ítems a consultar (1-50).")
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Solo verifica si las variables DROPI_INTEL_ML_* están listas sin hacer llamadas de red.",
    )
    return parser


def main(argv: list[str] | None = None, cfg: Settings | None = None) -> int:
    args = _build_parser().parse_args(argv)
    active_cfg = cfg or default_settings

    if args.check_only:
        status = {
            "ml_oauth_ready": active_cfg.ml_oauth_ready,
            "ml_site_id": active_cfg.ml_site_id,
            "ml_redirect_uri": str(active_cfg.ml_redirect_uri),
            "ml_client_id_configured": bool(active_cfg.ml_client_id),
        }
        print(json.dumps(status, indent=2, ensure_ascii=False))
        return 0 if active_cfg.ml_oauth_ready else 2

    if not active_cfg.ml_oauth_ready:
        print(
            "Credenciales de Mercado Libre aún no listas. "
            "Actualiza DROPI_INTEL_ML_CLIENT_SECRET en .env cuando Mercado Libre apruebe la app.",
            file=sys.stderr,
        )
        return 2

    oauth_service = MercadoLibreOAuthService(cfg=active_cfg)
    read_client = MercadoLibreReadClient(cfg=active_cfg)
    pkce = generate_pkce_pair()

    try:
        auth_url = oauth_service.build_authorization_url(pkce)
        print("1. Abre esta URL en tu navegador y autoriza la aplicación:\n")
        print(auth_url)
        print("\n2. Pega aquí la URL completa a la que fuiste redirigido (recomendado para validar state):")
        callback_input = input("> ")
        code = extract_oauth_callback_code(callback_input, expected_state=pkce.state)
        report = asyncio.run(
            run_live_smoke(
                oauth_service,
                read_client,
                code=code,
                code_verifier=pkce.code_verifier,
                query=args.query,
                limit=args.limit,
                price_conflict_ratio_threshold=active_cfg.price_conflict_ratio_threshold,
            )
        )
    except (ValueError, MLOAuthConfigError, MLOAuthRequestError, MLApiError) as exc:
        print(f"Error en smoke test de Mercado Libre: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())