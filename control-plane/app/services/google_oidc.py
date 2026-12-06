"""Sign in with Google: OpenID Connect authorization code flow with PKCE.

Talks to Google directly (no broker). The ID token is verified locally against Google's
published signing keys (RS256), and its issuer, audience, expiry and nonce are checked.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from threading import Lock
from urllib.parse import urlencode

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.core.config import settings

AUTHORIZATION_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
JWKS_URI = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = {"https://accounts.google.com", "accounts.google.com"}
CLOCK_SKEW_SECONDS = 120
_JWKS_TTL_SECONDS = 3600


class GoogleAuthError(Exception):
    """The Google response could not be trusted (bad token, wrong audience, ...)."""


class GoogleUnavailableError(Exception):
    """Google could not be reached or refused the exchange for a transient reason."""


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def new_flow() -> dict:
    """Fresh state, nonce and PKCE verifier for one sign-in attempt."""
    return {"state": secrets.token_urlsafe(32), "nonce": secrets.token_urlsafe(32), "verifier": secrets.token_urlsafe(64)}


def code_challenge(verifier: str) -> str:
    return _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def authorization_url(flow: dict) -> str:
    query = {
        "client_id": settings.google_client_id.strip(),
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": flow["state"],
        "nonce": flow["nonce"],
        "code_challenge": code_challenge(flow["verifier"]),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{AUTHORIZATION_ENDPOINT}?{urlencode(query)}"


def exchange_code(code: str, verifier: str) -> dict:
    """Swap the authorization code for tokens at Google's token endpoint."""
    try:
        response = httpx.post(
            TOKEN_ENDPOINT,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "client_id": settings.google_client_id.strip(),
                "client_secret": settings.google_client_secret.strip(),
                "redirect_uri": settings.google_redirect_uri,
            },
            headers={"Accept": "application/json"},
            timeout=10,
        )
    except httpx.HTTPError as exc:
        raise GoogleUnavailableError("Google token endpoint unreachable") from exc
    if response.status_code >= 500:
        raise GoogleUnavailableError(f"Google token endpoint returned {response.status_code}")
    if response.status_code != 200:
        # invalid_grant (code reused/expired), mismatched verifier, wrong redirect, ...
        raise GoogleAuthError(f"Google rejected the authorization code ({response.status_code})")
    try:
        return response.json()
    except ValueError as exc:
        raise GoogleAuthError("Google token response is not JSON") from exc


_jwks_cache: dict = {"keys": None, "fetched": 0.0}
_jwks_lock = Lock()


def fetch_jwks() -> dict:
    try:
        response = httpx.get(JWKS_URI, timeout=10)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise GoogleUnavailableError("Google signing keys unavailable") from exc


def _signing_key(kid: str) -> dict:
    with _jwks_lock:
        fresh = _jwks_cache["keys"] is not None and time.time() - _jwks_cache["fetched"] < _JWKS_TTL_SECONDS
        keys = _jwks_cache["keys"] if fresh else None
    for attempt in range(2):
        if keys is None:
            keys = fetch_jwks().get("keys", [])
            with _jwks_lock:
                _jwks_cache.update(keys=keys, fetched=time.time())
        for key in keys:
            if key.get("kid") == kid and key.get("kty") == "RSA":
                return key
        keys = None  # Google rotated its keys: refetch once.
    raise GoogleAuthError("ID token signed with an unknown key")


def verify_id_token(id_token: str, nonce: str) -> dict:
    """Return the verified claims of a Google ID token, or raise GoogleAuthError."""
    try:
        header_b64, payload_b64, signature_b64 = id_token.split(".")
        header = json.loads(_b64url_decode(header_b64))
        claims = json.loads(_b64url_decode(payload_b64))
        signature = _b64url_decode(signature_b64)
    except (ValueError, TypeError) as exc:
        raise GoogleAuthError("Malformed ID token") from exc
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise GoogleAuthError("Malformed ID token")
    if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
        raise GoogleAuthError("Unexpected ID token algorithm")

    jwk = _signing_key(header["kid"])
    public_key = rsa.RSAPublicNumbers(
        int.from_bytes(_b64url_decode(jwk["e"]), "big"),
        int.from_bytes(_b64url_decode(jwk["n"]), "big"),
    ).public_key()
    try:
        public_key.verify(signature, f"{header_b64}.{payload_b64}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature as exc:
        raise GoogleAuthError("ID token signature is invalid") from exc

    now = time.time()
    if claims.get("iss") not in ISSUERS:
        raise GoogleAuthError("ID token issuer is not Google")
    aud = claims.get("aud")
    client_id = settings.google_client_id.strip()
    if not (aud == client_id or (isinstance(aud, list) and client_id in aud)):
        raise GoogleAuthError("ID token audience mismatch")
    if isinstance(aud, list) and claims.get("azp") != client_id:
        raise GoogleAuthError("ID token authorized party mismatch")
    exp, iat = claims.get("exp"), claims.get("iat")
    if not isinstance(exp, (int, float)) or exp < now - CLOCK_SKEW_SECONDS:
        raise GoogleAuthError("ID token expired")
    if not isinstance(iat, (int, float)) or iat > now + CLOCK_SKEW_SECONDS:
        raise GoogleAuthError("ID token issued in the future")
    if not isinstance(claims.get("nonce"), str) or not secrets.compare_digest(claims["nonce"], nonce):
        raise GoogleAuthError("ID token nonce mismatch")
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise GoogleAuthError("ID token has no subject")
    return claims
