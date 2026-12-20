from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_ml_settings_optional_by_default() -> None:
    cfg = Settings(_env_file=None)
    assert cfg.ml_client_id is None
    assert cfg.ml_client_secret is None
    assert cfg.ml_site_id == "MEC"
    assert cfg.ml_oauth_ready is False


def test_ml_settings_placeholder_not_ready() -> None:
    cfg = Settings(
        _env_file=None,
        ml_client_id="7809614633639613",
        ml_client_secret="PENDIENTE_APROBACION_ML",
    )
    assert cfg.ml_oauth_ready is False


def test_ml_settings_valid_and_masked() -> None:
    cfg = Settings(
        _env_file=None,
        ml_client_id="7809614633639613",
        ml_client_secret="real_secret_value_123",
    )
    assert cfg.ml_oauth_ready is True
    assert "real_secret_value_123" not in repr(cfg)
    assert cfg.ml_client_secret.get_secret_value() == "real_secret_value_123"


def test_ml_settings_rejects_invalid_site_id() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ml_site_id="ecuador")
