"""Bearer-token authentication.

- ``API_TOKEN`` is read from the environment at request time (never hardcoded).
- Comparison uses ``hmac.compare_digest`` (constant time).
- Missing/invalid credentials return 401 with ``WWW-Authenticate: Bearer``.
- If the server has no ``API_TOKEN`` configured, requests are rejected (503)
  rather than allowing unauthenticated access.
"""
from __future__ import annotations

import hashlib
import hmac
import os

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.security.utils import get_authorization_scheme_param
from dotenv import load_dotenv

load_dotenv()

security = HTTPBearer(auto_error=False)


def authorization_fingerprint(authorization: str | None) -> str:
    """Return a stable SHA-256 fingerprint for the bearer token in a header.

    The scheme is case-insensitive (``Bearer``/``bearer``/``BEARER``) and
    surrounding whitespace is ignored by HTTPBearer, so rate-limit buckets
    must key on the normalized credentials rather than the raw header value;
    otherwise trivial header variants multiply the per-token limit.
    """
    scheme, credentials = get_authorization_scheme_param(authorization or "")
    material = credentials if scheme.lower() == "bearer" and credentials else ""
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _unauthorized(detail: str = "Invalid or missing bearer token") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def verify_token(credentials: HTTPAuthorizationCredentials | None = Depends(security)) -> None:
    expected = os.getenv("API_TOKEN", "").strip()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="API_TOKEN is not configured on the server",
        )
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()
    if not hmac.compare_digest(credentials.credentials, expected):
        raise _unauthorized()
