from fastapi import APIRouter

from app.api.v1.dependencies import Db, MemberProject
from app.domain.schemas.projects import Disk, Member, ProjectDetail
from app.repositories.projects import ProjectRepository

router = APIRouter(prefix="/v1/projects", tags=["projects"])


@router.get("/{slug}")
async def project(project: MemberProject, db: Db) -> ProjectDetail:
    members = await ProjectRepository(db).members(project.id)
    return ProjectDetail(
        slug=project.slug,
        name=project.name,
        kind=project.kind,
        members=[Member(username=m.username, display_name=m.display_name) for m in members],
        disk=Disk(used=project.used_bytes, quota=project.quota_bytes),
        last_used_at=project.last_used_at,
        expires_at=project.expires_at,
        project_class=project.project_class,
    )
