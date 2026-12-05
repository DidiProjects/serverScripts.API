"""A project's storage (roadmap 7.1): key in OpenBao, encrypted folder under its quota, usage."""

from datetime import UTC, datetime

from sqlalchemy import text

from app.core.principal import Person
from app.integrations.authentik.port import AuthentikUser
from app.integrations.openbao.client import KeyStoreError
from app.repositories.projects import ProjectRepository
from app.services.notifications import Notifier
from app.services.storage import ProjectStorage
from app.services.usage import ProjectUsage
from tests.conftest import project_service
from tests.fakes.authentik import FakeAuthentik
from tests.fakes.keys import FakeKeyStore
from tests.fakes.mail import FakeMailer
from tests.fakes.storage_gateway import FakeStorageGateway

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
MARINA = AuthentikUser(pk=1, username="marina", name="Marina", email="marina@example.org")


async def sync(db_sessions, *slugs):
    """Projects created as a person creates them (services/projects.py)."""
    authentik = FakeAuthentik([MARINA])
    marina = Person("marina", "Marina", "marina@example.org", is_user=True)
    for slug in slugs:
        async with db_sessions() as db:
            await project_service(db, authentik).create(marina, slug, NOW)


async def provision(db_sessions, keys, gateway):
    async with db_sessions() as db:
        projects = ProjectRepository(db)
        usage = ProjectUsage(projects, gateway, Notifier(db, FakeMailer()))
        result = await ProjectStorage(projects, keys, gateway, usage).run(NOW)
        await db.commit()
    return result


async def ready(db_sessions):
    async with db_sessions() as db:
        rows = await db.execute(text("SELECT slug, storage_ready_at, used_bytes FROM projects ORDER BY slug"))
        return {slug: (at, used) for slug, at, used in rows.all()}


class FlakyKeys(FakeKeyStore):
    def __init__(self) -> None:
        super().__init__()
        self.down = True

    async def create(self, slug: str) -> str:
        if self.down:
            raise KeyStoreError("openbao write answered 503")
        return await super().create(slug)


async def test_a_new_project_gets_its_key_and_its_folder_under_the_default_quota(db_sessions):
    await sync(db_sessions, "painel", "tese")
    keys, gateway = FakeKeyStore(), FakeStorageGateway()

    result = await provision(db_sessions, keys, gateway)

    assert (result.made, result.pending) == (2, 0)
    assert set(gateway.created) == {"painel", "tese"}
    assert gateway.created["painel"] == {"key": keys.keys["painel"], "limit": 21474836480}
    assert all(at == NOW for at, _ in (await ready(db_sessions)).values())
    # A second run makes nothing again and only measures.
    again = await provision(db_sessions, keys, gateway)
    assert (again.made, again.measured) == (0, 2)
    assert [op for op, *_ in gateway.calls].count("create") == 2


async def test_failures_are_retried_with_the_same_key(db_sessions):
    await sync(db_sessions, "painel")
    keys, gateway = FlakyKeys(), FakeStorageGateway()

    assert (await provision(db_sessions, keys, gateway)).pending == 1
    assert gateway.created == {} and (await ready(db_sessions))["painel"][0] is None

    keys.down = False
    gateway.fail_next = "io_error"
    assert (await provision(db_sessions, keys, gateway)).pending == 1
    first_key = keys.keys["painel"]

    # The folder was made by a run whose commit was lost: exists counts as made, same key.
    gateway.created["painel"] = {"key": first_key, "limit": 21474836480}
    assert (await provision(db_sessions, keys, gateway)).made == 1
    assert keys.keys["painel"] == first_key
    assert gateway.keys_seen[-2] == first_key
    assert (await ready(db_sessions))["painel"][0] == NOW


async def test_usage_comes_from_what_the_gateway_counts(db_sessions):
    await sync(db_sessions, "painel")
    keys, gateway = FakeKeyStore(), FakeStorageGateway()
    await provision(db_sessions, keys, gateway)
    gateway.files["painel"]["dados.csv"] = {"type": "file", "size": 4096, "mtime": 0, "uid": 10001}

    await provision(db_sessions, keys, gateway)

    assert (await ready(db_sessions))["painel"][1] == 4096
    gateway.fail_next = "io_error"
    assert (await provision(db_sessions, keys, gateway)).measured == 0
    assert (await ready(db_sessions))["painel"][1] == 4096


async def test_a_change_in_usage_is_announced_once(db_sessions):
    await sync(db_sessions, "painel")
    keys, gateway = FakeKeyStore(), FakeStorageGateway()
    await provision(db_sessions, keys, gateway)
    gateway.files["painel"]["dados.csv"] = {"type": "file", "size": 4096, "mtime": 0, "uid": 10001}

    await provision(db_sessions, keys, gateway)
    await provision(db_sessions, keys, gateway)

    async with db_sessions() as db:
        events = (
            await db.execute(
                text("SELECT audience, payload FROM events_outbox WHERE type = 'project.usage_changed'")
            )
        ).all()
    assert [(e.audience, e.payload) for e in events] == [
        ({"project": "painel", "admin": True}, {"project": "painel", "used": 4096, "quota": 21474836480})
    ]
