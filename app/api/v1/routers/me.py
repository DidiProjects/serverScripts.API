from fastapi import APIRouter

from app.api.v1.dependencies import CurrentPerson, Db
from app.core.config import get_settings
from app.domain.ides import CATALOG
from app.domain.schemas.me import IdeOption, Me
from app.repositories.projects import ProjectRepository
from app.repositories.settings import SettingsRepository
from app.services.me import MeService

router = APIRouter(prefix="/v1", tags=["me"])


@router.get("/me")
async def me(person: CurrentPerson, db: Db) -> Me:
    service = MeService(
        ProjectRepository(db), SettingsRepository(db), get_settings().SESSION_MEMORY_MB_PER_CPU
    )
    return await service.describe(person)


@router.get("/ides")
async def ides(person: CurrentPerson) -> list[IdeOption]:
    return list(CATALOG)
