import os
import time

import httpx
import jwt
from fastapi import HTTPException, Request
from jwt import PyJWKClient

ISSUER = os.environ.get("JWT_ISSUER", "https://aria.us.auth0.com/")
AUDIENCE = os.environ.get("JWT_AUDIENCE", "https://api.aria.health")
JWKS_URL = os.environ.get("JWT_JWKS_URL", "https://aria.us.auth0.com/.well-known/jwks.json")

_jwks_client = PyJWKClient(JWKS_URL)


async def verify_jwt(request: Request) -> dict:
    """FastAPI dependency. Validates signature, issuer, audience, and expiry.
    Returns decoded claims. Raises 401 for any token problem — never silently
    returns empty claims."""
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="missing_bearer_token")

    token = auth_header.removeprefix("Bearer ").strip()

    try:
        signing_key = _jwks_client.get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            issuer=ISSUER,
            audience=AUDIENCE,
            options={"require": ["exp", "iat", "sub"]},
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="token_expired")
    except jwt.InvalidTokenError as e:
        raise HTTPException(status_code=401, detail=f"invalid_token: {e}")

    # Belt-and-suspenders: guards against clock-skew misconfigurations.
    if claims.get("exp", 0) < time.time():
        raise HTTPException(status_code=401, detail="token_expired")

    return claims
