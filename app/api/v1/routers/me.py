from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.v1.dependencies import CurrentPerson, Db
from app.api.v1.integrations import get_slurm
from app.domain.ides import CATALOG
from app.domain.schemas.me import IdeOption, Me
from app.integrations.slurm.port import Slurm
from app.repositories.projects import ProjectRepository
from app.repositories.settings import SettingsRepository
from app.services.me import MeService

router = APIRouter(prefix="/v1", tags=["me"])


@router.get("/me")
async def me(person: CurrentPerson, db: Db, slurm: Annotated[Slurm, Depends(get_slurm)]) -> Me:
    service = MeService(ProjectRepository(db), SettingsRepository(db), slurm)
    return await service.describe(person)


@router.get("/ides")
async def ides(person: CurrentPerson) -> list[IdeOption]:
    return list(CATALOG)
