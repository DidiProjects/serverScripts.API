from fastapi import APIRouter

from app.api.v1.dependencies import CurrentPerson, Db, MemberProject
from app.core.errors import InvalidRequest
from app.domain.packages import invalid_names, normalized
from app.domain.schemas.packages import PackageLists, PackageListUpdate, Runtime
from app.repositories.packages import PackageListRepository
from app.repositories.people import PeopleRepository

router = APIRouter(prefix="/v1", tags=["packages"])


@router.get("/package-defaults")
async def defaults(person: CurrentPerson, db: Db) -> PackageLists:
    return PackageLists(**await PackageListRepository(db).lists(None))


@router.get("/projects/{slug}/packages")
async def project_lists(project: MemberProject, db: Db) -> PackageLists:
    return PackageLists(**await PackageListRepository(db).lists(project.id))


@router.put("/projects/{slug}/packages/{runtime}")
async def replace_list(
    runtime: Runtime, body: PackageListUpdate, project: MemberProject, person: CurrentPerson, db: Db
) -> PackageLists:
    """Any member may change the project's list (decision 12.14)."""
    packages = normalized(body.packages)
    bad = invalid_names(runtime, packages)
    if bad:
        raise InvalidRequest("Nomes de pacote inválidos.", packages={runtime: bad})
    row = await PeopleRepository(db).by_username(person.username)
    repository = PackageListRepository(db)
    await repository.replace(project.id, runtime, packages, row.id if row else None)
    await db.commit()
    return PackageLists(**await repository.lists(project.id))
