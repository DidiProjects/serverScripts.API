"""The internal routes' signature: X-Internal-Signature = "sha256=" + HMAC-SHA256 of the raw body
with internal_hmac.key (hex), the key slurmctld and egress-log sign with (docs/API.md, section 9).
Anything else is 401, before the body is parsed."""

import hashlib
import hmac
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Request

from app.core.config import get_settings, read_secret
from app.core.errors import Unauthorized
from app.core.principal import Internal


@lru_cache
def get_internal_key() -> bytes:
    return bytes.fromhex(read_secret(get_settings().INTERNAL_HMAC_KEY_FILE))


async def internal_caller(request: Request, key: Annotated[bytes, Depends(get_internal_key)]) -> Internal:
    body = await request.body()
    expected = "sha256=" + hmac.new(key, body, hashlib.sha256).hexdigest()
    given = request.headers.get("X-Internal-Signature", "")
    if not hmac.compare_digest(expected.encode(), given.lower().encode()):
        raise Unauthorized("Assinatura interna inválida.")
    caller = Internal(source=request.url.path.split("/")[2])
    request.scope.setdefault("state", {})["principal"] = caller
    return caller


InternalCaller = Annotated[Internal, Depends(internal_caller)]
