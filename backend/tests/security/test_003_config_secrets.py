import pytest
from src.core.config import Settings


def test_settings_exposes_export_storage_dir() -> None:
    s = Settings(ENVIRONMENT="development")
    assert hasattr(s, "EXPORT_STORAGE_DIR")
    assert isinstance(s.EXPORT_STORAGE_DIR, str)
    assert len(s.EXPORT_STORAGE_DIR) > 0


def test_production_rejects_default_jwt_and_secret_key() -> None:
    with pytest.raises(ValueError):
        Settings(
            ENVIRONMENT="production",
            ENVELOPE_MASTER_KEK="a" * 64,
            CATALOG_MASTER_KEK="a" * 64,
        )


def test_production_rejects_default_envelope_master_kek() -> None:
    with pytest.raises(ValueError):
        Settings(
            ENVIRONMENT="production",
            SECRET_KEY="super-strong-prod-secret-key-at-least-32-chars",
            JWT_SECRET_KEY="super-strong-prod-jwt-key-at-least-32-chars",
            ENVELOPE_MASTER_KEK="0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        )


def test_production_accepts_strong_secrets_and_kek() -> None:
    s = Settings(
        ENVIRONMENT="production",
        SECRET_KEY="super-strong-prod-secret-key-at-least-32-chars",
        JWT_SECRET_KEY="super-strong-prod-jwt-key-at-least-32-chars",
        ENVELOPE_MASTER_KEK="f" * 64,
    )
    assert s.CATALOG_MASTER_KEK == "f" * 64
    assert s.ENVELOPE_MASTER_KEK == "f" * 64
