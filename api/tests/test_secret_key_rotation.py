"""Old-key / new-key behaviour of the API secret key ring."""
import pytest
from cryptography.fernet import InvalidToken

from app.core import secret_crypto
from app.core.config import settings

OLD = "old-secret-key-that-is-long-enough-0123456789"
NEW = "new-secret-key-that-is-long-enough-9876543210"


@pytest.mark.parametrize("ring", [secret_crypto.fernet, secret_crypto.integration_fernet])
def test_rotated_key_still_decrypts_old_values_and_encrypts_with_new(monkeypatch, ring):
    monkeypatch.setattr(settings, "secret_key", OLD)
    monkeypatch.setattr(settings, "secret_key_previous", "")
    legacy = ring().encrypt(b"carrier-credential")

    monkeypatch.setattr(settings, "secret_key", NEW)
    with pytest.raises(InvalidToken):
        ring().decrypt(legacy)  # rotating without keeping the old key breaks data

    monkeypatch.setattr(settings, "secret_key_previous", OLD)
    assert ring().decrypt(legacy) == b"carrier-credential"
    fresh = ring().encrypt(b"new-value")
    monkeypatch.setattr(settings, "secret_key_previous", "")
    assert ring().decrypt(fresh) == b"new-value"  # new writes use the new key only
    # Re-encryption path documented in the runbook.
    monkeypatch.setattr(settings, "secret_key_previous", OLD)
    rotated = ring().rotate(legacy)
    monkeypatch.setattr(settings, "secret_key_previous", "")
    assert ring().decrypt(rotated) == b"carrier-credential"


def test_contexts_are_separate(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", NEW)
    token = secret_crypto.fernet().encrypt(b"x")
    with pytest.raises(InvalidToken):
        secret_crypto.integration_fernet().decrypt(token)


def test_integration_secret_compatible_with_previous_derivation(monkeypatch):
    """Values written before this change (plain Fernet, same derivation) still decrypt."""
    import base64
    import hashlib

    from cryptography.fernet import Fernet

    from app.api.v1.integration_connections import decrypt_webhook_secret

    legacy = Fernet(base64.urlsafe_b64encode(
        hashlib.sha256((settings.secret_key + ":store-integrations:v1").encode()).digest()
    )).encrypt(b"whsec").decode("ascii")
    assert decrypt_webhook_secret(legacy) == "whsec"
