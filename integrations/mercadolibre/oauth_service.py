from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, Field, SecretStr

from app.config import Settings, settings as default_settings


class MLOAuthConfigError(RuntimeError):
    """Se lanza cuando las credenciales de Mercado Libre no están listas."""


class MLOAuthRequestError(RuntimeError):
    """Error controlado al comunicarse con el servidor OAuth de Mercado Libre."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class PKCEPair:
    code_verifier: str
    code_challenge: str
    state: str


class MLTokenResponse(BaseModel):
    access_token: SecretStr
    token_type: str = "Bearer"
    expires_in: int = Field(..., gt=0)
    scope: str = ""
    user_id: int | None = None
    refresh_token: SecretStr | None = None


def generate_pkce_pair() -> PKCEPair:
    """Genera code_verifier, code_challenge (S256) y state anti-CSRF."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    state = secrets.token_urlsafe(32)
    return PKCEPair(
        code_verifier=verifier,
        code_challenge=challenge,
        state=state,
    )


class MercadoLibreOAuthService:
    """Cliente OAuth2 + PKCE para Mercado Libre Ecuador."""

    def __init__(
        self,
        cfg: Settings | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._cfg = cfg or default_settings
        self._transport = transport

    def _require_ready(self) -> tuple[str, str]:
        if not self._cfg.ml_oauth_ready or not self._cfg.ml_client_id or self._cfg.ml_client_secret is None:
            raise MLOAuthConfigError(
                "Credenciales de Mercado Libre incompletas o pendientes de aprobación."
            )
        return self._cfg.ml_client_id, self._cfg.ml_client_secret.get_secret_value()

    def build_authorization_url(self, pkce: PKCEPair) -> str:
        """Construye la URL a la que se redirige al usuario para autorizar la app."""
        client_id, _ = self._require_ready()
        base = str(self._cfg.ml_auth_base_url).rstrip("/")
        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": str(self._cfg.ml_redirect_uri),
            "code_challenge": pkce.code_challenge,
            "code_challenge_method": "S256",
            "state": pkce.state,
        }
        return f"{base}/authorization?{urlencode(params)}"

    async def exchange_code_for_token(
        self,
        code: str,
        code_verifier: str,
    ) -> MLTokenResponse:
        """Intercambia el authorization_code + code_verifier por tokens OAuth."""
        if not code.strip() or not code_verifier.strip():
            raise ValueError("code y code_verifier son obligatorios.")

        client_id, client_secret = self._require_ready()
        payload = {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code.strip(),
            "redirect_uri": str(self._cfg.ml_redirect_uri),
            "code_verifier": code_verifier.strip(),
        }
        return await self._post_token(payload)

    async def refresh_access_token(self, refresh_token: str) -> MLTokenResponse:
        """Renueva el access_token usando un refresh_token válido."""
        if not refresh_token.strip():
            raise ValueError("refresh_token es obligatorio.")

        client_id, client_secret = self._require_ready()
        payload = {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token.strip(),
        }
        return await self._post_token(payload)

    async def _post_token(self, payload: dict[str, str]) -> MLTokenResponse:
        token_url = f"{str(self._cfg.ml_api_base_url).rstrip('/')}/oauth/token"
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        try:
            async with httpx.AsyncClient(
                timeout=self._cfg.ml_api_timeout_seconds,
                transport=self._transport,
            ) as client:
                response = await client.post(token_url, data=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise MLOAuthRequestError(f"Error de red al contactar Mercado Libre: {type(exc).__name__}") from exc

        if response.status_code != 200:
            raise MLOAuthRequestError(
                f"Mercado Libre rechazó la solicitud OAuth (HTTP {response.status_code}).",
                status_code=response.status_code,
            )

        try:
            return MLTokenResponse.model_validate(response.json())
        except Exception as exc:
            raise MLOAuthRequestError("Respuesta OAuth inválida desde Mercado Libre.") from exc
