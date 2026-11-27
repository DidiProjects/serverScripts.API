"""What a route needs from the caller, as FastAPI dependencies (docs/ARQUITETURA.md, section 4).

- current_person: a valid token of the people's provider, else 401;
- require_member: the project of the path, active, with the person in its group; a project that
  does not exist and one the person is not a member of are the same 404 (never confirm existence);
- require_admin: the admin group and a second factor at login, else 403.
"""

from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import TokenVerifier
from app.core.config import get_settings
from app.core.errors import Forbidden, NotFound, Unauthorized
from app.core.principal import Person
from app.infrastructure.database.models import ProjectRow
from app.infrastructure.database.session import get_db
from app.repositories.projects import ProjectRepository

Db = Annotated[AsyncSession, Depends(get_db)]


@lru_cache
def get_verifier() -> TokenVerifier:
    settings = get_settings()
    return TokenVerifier(settings.AUTHENTIK_ISSUER, settings.SCRIPTS_AUDIENCE, settings.ADMIN_GROUP)


def _bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise Unauthorized("Envie o token do authentik em Authorization: Bearer.")
    return token


async def current_person(
    request: Request, verifier: Annotated[TokenVerifier, Depends(get_verifier)]
) -> Person:
    person = await verifier.person(_bearer(request))
    # The access log names who asked (api/middleware/access_log.py).
    request.scope.setdefault("state", {})["principal"] = person
    return person


CurrentPerson = Annotated[Person, Depends(current_person)]


async def require_member(slug: str, person: CurrentPerson, db: Db) -> ProjectRow:
    if not person.is_member(slug):
        raise NotFound()
    project = await ProjectRepository(db).active_by_slug(slug)
    if project is None:
        raise NotFound()
    return project


async def require_admin(person: CurrentPerson) -> Person:
    if not person.is_admin:
        raise Forbidden("Só o admin.")
    if not person.mfa:
        raise Forbidden("Entre com o segundo fator para usar o admin.")
    return person


MemberProject = Annotated[ProjectRow, Depends(require_member)]
Admin = Annotated[Person, Depends(require_admin)]
