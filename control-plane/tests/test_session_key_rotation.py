import pytest
from cryptography.fernet import InvalidToken

from app import auth
from app.core.config import settings

OLD = "old-session-encryption-key-long-enough-0123456789"
NEW = "new-session-encryption-key-long-enough-9876543210"


def test_session_key_rotation_keeps_existing_sessions_decryptable(monkeypatch):
    monkeypatch.setattr(settings, "session_encryption_key", OLD)
    monkeypatch.setattr(settings, "session_encryption_key_previous", "")
    stored = auth._encrypt_dashboard_key("ordium_live_dashboard")
    monkeypatch.setattr(settings, "session_encryption_key", NEW)
    with pytest.raises(InvalidToken):
        auth._decrypt_dashboard_key(stored)
    monkeypatch.setattr(settings, "session_encryption_key_previous", OLD)
    assert auth._decrypt_dashboard_key(stored) == "ordium_live_dashboard"
    fresh = auth._encrypt_dashboard_key("ordium_test_dashboard")
    monkeypatch.setattr(settings, "session_encryption_key_previous", "")
    assert auth._decrypt_dashboard_key(fresh) == "ordium_test_dashboard"
