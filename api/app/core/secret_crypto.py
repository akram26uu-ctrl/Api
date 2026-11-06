"""Encryption of secrets stored in the API database.

Encrypted fields and the key each one uses (all derived from SECRET_KEY):

* ``webhook_endpoints.signing_secret_encrypted``  -> ``fernet()``
* ``carrier_accounts.credentials_encrypted``      -> ``fernet()``
* ``store integration webhook secrets``           -> ``integration_fernet()``
  (SECRET_KEY + ":store-integrations:v1")

Key rotation: set the new value in SECRET_KEY and keep the old one in
SECRET_KEY_PREVIOUS (comma-separated, newest first). New values are encrypted
with the current key; decryption tries the current key, then every previous
key, so existing rows keep working. Once every row has been re-encrypted
(``MultiFernet.rotate``), the previous key can be removed. Removing it earlier
makes those rows undecryptable. See RELEASE_RUNBOOK.md.
"""
import base64
import hashlib

from cryptography.fernet import Fernet, MultiFernet

from app.core.config import settings

INTEGRATION_CONTEXT = ":store-integrations:v1"


def _derive(secret: str, context: str = "") -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256((secret + context).encode("utf-8")).digest()))


def _key_ring(context: str = "") -> MultiFernet:
    previous = [item.strip() for item in settings.secret_key_previous.split(",") if item.strip()]
    secrets_in_order = [settings.secret_key, *[p for p in previous if p != settings.secret_key]]
    return MultiFernet([_derive(secret, context) for secret in secrets_in_order])


def fernet() -> MultiFernet:
    """Webhook signing secrets and carrier credentials."""
    return _key_ring()


def integration_fernet() -> MultiFernet:
    """Store-integration webhook secrets (separate derivation context)."""
    return _key_ring(INTEGRATION_CONTEXT)
