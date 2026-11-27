"""The Slurm JWT the API signs per call (docs/INTEGRACOES.md, section 1): HS256 with slurmctld's
key, `sun` the person (or the operator identity), valid 60 s. slurmctld verifies it
(AuthAltTypes=auth/jwt); the API never holds a longer-lived token."""

import time

import jwt

LIFETIME_SECONDS = 60


def slurm_token(key: bytes, username: str, now: float | None = None) -> str:
    issued = int(now if now is not None else time.time())
    return jwt.encode(
        {"iat": issued, "exp": issued + LIFETIME_SECONDS, "sun": username}, key, algorithm="HS256"
    )
