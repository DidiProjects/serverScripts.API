"""Tokens of the authentik provider "serverscripts" (people), checked against its JWKS.

Signature, issuer, audience and expiry are checked by PyJWT; the keys are fetched from
<issuer>jwks/ and cached (PyJWKClient), off the event loop. The token's groups say which projects
the person is a member of (exec-proj-<slug>) and whether they are an admin; `amr` says whether
the login had a second factor, which admin routes require (decision 12.18).
"""

import asyncio
from collections.abc import Callable
from typing import Any

import jwt

from app.core.errors import Unauthorized
from app.core.principal import Person

ALGORITHMS = ["RS256", "ES256"]
LEEWAY_SECONDS = 30

KeyResolver = Callable[[str], Any]


class TokenVerifier:
    def __init__(self, issuer: str, audience: str, admin_group: str, key_for: KeyResolver | None = None):
        self.issuer = issuer
        self.audience = audience
        self.admin_group = admin_group
        if key_for is None:
            client = jwt.PyJWKClient(f"{issuer.rstrip('/')}/jwks/", cache_keys=True, lifespan=3600)

            def key_for(token: str) -> Any:
                return client.get_signing_key_from_jwt(token).key

        self._key_for = key_for

    async def person(self, token: str) -> Person:
        try:
            key = await asyncio.to_thread(self._key_for, token)
            claims = jwt.decode(
                token,
                key,
                algorithms=ALGORITHMS,
                audience=self.audience,
                issuer=self.issuer,
                leeway=LEEWAY_SECONDS,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except (jwt.PyJWTError, OSError) as error:
            raise Unauthorized("Token inválido ou expirado.") from error
        username = claims.get("preferred_username")
        if not isinstance(username, str) or not username:
            raise Unauthorized("Token sem preferred_username.")
        groups = claims.get("groups") or []
        if not isinstance(groups, list):
            groups = []
        amr = claims.get("amr") or []
        groups_set = frozenset(g for g in groups if isinstance(g, str))
        return Person(
            username=username,
            display_name=claims.get("name"),
            email=claims.get("email"),
            groups=groups_set,
            mfa="mfa" in amr if isinstance(amr, list) else False,
            is_admin=self.admin_group in groups_set,
        )
