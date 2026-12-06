"""Services' tokens as authentik makes them (client credentials, measured 2026-12-06): the issuer of
the service's own application and aud = azp = its provider's client id."""

import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core.auth import ServiceVerifier, applications_url
from app.core.errors import Unauthorized

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
CLIENT = "6T20eSpgob0Aw98pnrh8FZmFNnmQ752AQWLG9ZMg"
APPLICATIONS = "https://auth.test/application/o/"


def token(key=KEY, **changes) -> str:
    now = int(time.time())
    claims = {
        "iss": f"{APPLICATIONS}serverscripts-trem/",
        "aud": CLIENT,
        "azp": CLIENT,
        "sub": "a1b2",
        "scope": "openid",
        "iat": now,
        "exp": now + 300,
        **changes,
    }
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm="RS256")


@pytest.fixture
def fetched() -> list[str]:
    return []


@pytest.fixture
def verifier(fetched) -> ServiceVerifier:
    def key_for(issuer: str, _token: str):
        fetched.append(issuer)
        return KEY.public_key()

    return ServiceVerifier(APPLICATIONS, key_for=key_for)


async def test_authentik_s_token_checks_against_its_application(verifier, fetched):
    caller = await verifier.client(token(), "serverscripts-trem")

    assert caller.client_id == CLIENT
    assert fetched == [f"{APPLICATIONS}serverscripts-trem/"]


@pytest.mark.parametrize(
    ("changes", "application"),
    [
        ({}, "trem"),  # another application of the same authentik
        ({"iss": "https://evil.test/application/o/serverscripts-trem/"}, "serverscripts-trem"),
        ({"aud": "serverscripts"}, "serverscripts-trem"),
        ({"aud": [CLIENT, "serverscripts"]}, "serverscripts-trem"),
        ({"azp": None}, "serverscripts-trem"),
        ({"exp": int(time.time()) - 3600}, "serverscripts-trem"),
    ],
)
async def test_anything_else_is_refused(verifier, changes, application):
    with pytest.raises(Unauthorized):
        await verifier.client(token(**changes), application)


async def test_another_key_is_refused(verifier):
    with pytest.raises(Unauthorized):
        await verifier.client(token(key=rsa.generate_private_key(65537, 2048)), "serverscripts-trem")


def test_the_claimed_client_is_read_without_fetching_keys(verifier, fetched):
    assert verifier.claimed_client(token()) == CLIENT
    assert fetched == []
    with pytest.raises(Unauthorized):
        verifier.claimed_client(token(azp=None))
    with pytest.raises(Unauthorized):
        verifier.claimed_client("not-a-token")


def test_applications_url_comes_from_the_people_s_issuer():
    assert applications_url("https://auth.didilv93.com/application/o/trem/") == (
        "https://auth.didilv93.com/application/o/"
    )
