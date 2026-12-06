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
from app.core.principal import Person, ServiceClient

ALGORITHMS = ["RS256", "ES256"]
LEEWAY_SECONDS = 30

KeyResolver = Callable[[str], Any]


JWKS_USER_AGENT = "serverScripts.API"


class TokenVerifier:
    def __init__(
        self,
        issuer: str,
        audience: str,
        admin_group: str,
        key_for: KeyResolver | None = None,
        user_group: str = "",
    ):
        self.issuer = issuer
        self.audience = audience
        self.admin_group = admin_group
        self.user_group = user_group
        if key_for is None:
            # authentik sits behind Cloudflare, which answers 403 to urllib's default User-Agent
            # (measured 2026-12-02 on auth.didilv93.com; same cause as trem.API #63).
            client = jwt.PyJWKClient(
                f"{issuer.rstrip('/')}/jwks/",
                cache_keys=True,
                lifespan=3600,
                headers={"User-Agent": JWKS_USER_AGENT},
            )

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
            is_user=bool(self.user_group) and self.user_group in groups_set,
        )


def applications_url(issuer: str) -> str:
    """https://auth.example/application/o/ from any application's issuer under it."""
    return issuer.rstrip("/").rsplit("/", 1)[0] + "/"


class ServiceVerifier:
    """Client-credentials tokens of authentik (docs/ARQUITETURA.md, 4.1).

    authentik signs each one with the issuer of the service's own application and sets
    aud = azp = that provider's client id (measured 2026-12-06 on a real token). There is no shared
    issuer or audience to check against, so each registered client pins its application: the
    token's unverified azp only picks which client's issuer it must match, and nothing is fetched
    for an azp that is not registered.
    """

    INVALID = "Token de serviço inválido ou expirado."

    def __init__(self, applications: str, key_for: Callable[[str, str], Any] | None = None):
        self.applications = applications.rstrip("/") + "/"
        self._jwks: dict[str, jwt.PyJWKClient] = {}
        self._key_for = key_for or self._jwks_key

    def issuer(self, application: str) -> str:
        return f"{self.applications}{application}/"

    def _jwks_key(self, issuer: str, token: str) -> Any:
        client = self._jwks.get(issuer)
        if client is None:
            client = self._jwks[issuer] = jwt.PyJWKClient(
                f"{issuer}jwks/", cache_keys=True, lifespan=3600, headers={"User-Agent": JWKS_USER_AGENT}
            )
        return client.get_signing_key_from_jwt(token).key

    def claimed_client(self, token: str) -> str:
        try:
            claims = jwt.decode(token, options={"verify_signature": False})
        except jwt.PyJWTError as error:
            raise Unauthorized(self.INVALID) from error
        client_id = claims.get("azp")
        if not isinstance(client_id, str) or not client_id:
            raise Unauthorized("Token de serviço sem azp.")
        return client_id

    async def client(self, token: str, application: str) -> ServiceClient:
        issuer = self.issuer(application)
        try:
            key = await asyncio.to_thread(self._key_for, issuer, token)
            claims = jwt.decode(
                token,
                key,
                algorithms=ALGORITHMS,
                issuer=issuer,
                leeway=LEEWAY_SECONDS,
                options={"require": ["exp", "iat", "iss", "aud", "azp"], "verify_aud": False},
            )
        except (jwt.PyJWTError, OSError) as error:
            raise Unauthorized(self.INVALID) from error
        if claims["aud"] != claims["azp"]:
            raise Unauthorized(self.INVALID)
        return ServiceClient(client_id=claims["azp"])
