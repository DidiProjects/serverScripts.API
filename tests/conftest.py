"""Shared fixtures: a migrated test database (TEST_DATABASE_URL), people's tokens signed by a test
key, and the app wired to both. Tests that need the database skip without TEST_DATABASE_URL, and a
skipped test is not a green one (CLAUDE.md)."""

import itertools
import os
import time
from collections.abc import AsyncIterator

import jwt
import pytest
from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.v1.dependencies import get_service_verifier, get_verifier
from app.api.v1.integrations import (
    get_batch_files,
    get_client_secrets,
    get_hub,
    get_key_store,
    get_mailer,
    get_prep_status,
    get_slurm,
    get_storage_gateway,
)
from app.core.auth import ServiceVerifier, TokenVerifier
from app.infrastructure.database.session import get_db
from app.main import create_app
from tests.fakes.jupyterhub import FakeHub
from tests.fakes.keys import FakeKeyStore
from tests.fakes.llm_files import FakeBatchFiles
from tests.fakes.mail import FakeMailer
from tests.fakes.prep_status import FakePrepStatus
from tests.fakes.slurm import FakeSlurm
from tests.fakes.storage_gateway import FakeStorageGateway

DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
ISSUER = "https://auth.test/application/o/serverscripts/"
SERVICES_ISSUER = "https://auth.test/application/o/serverscripts-services/"
AUDIENCE_SERVICES = "serverscripts-services"
AUDIENCE = "serverscripts"
ADMIN_GROUP = "serverscripts:admin"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)

needs_db = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL not set")
_uids = itertools.count(20000)
_gids = itertools.count(50000)


def token(username="marina", groups=(), mfa=False, key=KEY, **claims) -> str:
    now = int(time.time())
    payload = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": f"sub-{username}",
        "iat": now,
        # Long enough for tokens built at import time to outlive the whole suite (over 5 min).
        "exp": now + 3600,
        "preferred_username": username,
        "name": username.title(),
        "email": f"{username}@example.org",
        "groups": list(groups),
        "amr": ["pwd", "mfa"] if mfa else ["pwd"],
        **claims,
    }
    return jwt.encode(payload, key, algorithm="RS256")


def bearer(*args, **kwargs) -> dict[str, str]:
    return {"Authorization": f"Bearer {token(*args, **kwargs)}"}


@pytest.fixture(scope="session")
def database():
    if not DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL not set")
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", DATABASE_URL)
    config.attributes["configure_logger"] = False
    command.upgrade(config, "head")
    return DATABASE_URL


@pytest.fixture
async def db_sessions(database) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(database)
    async with engine.begin() as connection:
        # DELETE, not TRUNCATE ... CASCADE: that would empty admin_settings too (updated_by).
        for table in (
            "audit_events",
            "events_outbox",
            "egress_alerts",
            "egress_events",
            "uploads",
            "project_repos",
            "webhook_deliveries",
            "llm_batches",
            "reservations",
            "clients",
            "sessions",
            "package_lists",
            "project_members",
            "projects",
            "people",
        ):
            await connection.execute(text(f"DELETE FROM {table}"))  # noqa: S608
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
def app(db_sessions):
    app = create_app()
    verifier = TokenVerifier(ISSUER, AUDIENCE, ADMIN_GROUP, key_for=lambda _token: KEY.public_key())

    async def test_db() -> AsyncIterator[AsyncSession]:
        async with db_sessions() as session:
            yield session

    app.dependency_overrides[get_db] = test_db
    app.dependency_overrides[get_verifier] = lambda: verifier
    return app


@pytest.fixture
async def client(app) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def add_project(db_sessions, slug, name=None, kind="team", gid=None, state="active", members=0) -> None:
    async with db_sessions() as session:
        await session.execute(
            text(
                "INSERT INTO projects (slug, name, kind, gid, expires_at, state) "
                "VALUES (:slug, :name, :kind, :gid, now() + interval '30 days', :state)"
            ),
            {
                "slug": slug,
                "name": name or slug.title(),
                "kind": kind,
                "gid": gid or next(_gids),
                "state": state,
            },
        )
        for n in range(members):
            await session.execute(
                text(
                    "WITH p AS (INSERT INTO people (username, uid, gid) "
                    "VALUES (:u, :uid, :uid) RETURNING id) "
                    "INSERT INTO project_members (project_id, person_id) "
                    "SELECT (SELECT id FROM projects WHERE slug = :slug), id FROM p"
                ),
                {"u": f"{slug}-member-{n}", "uid": next(_uids), "slug": slug},
            )
        await session.commit()


@pytest.fixture
def key_store(app) -> FakeKeyStore:
    store = FakeKeyStore()
    app.dependency_overrides[get_key_store] = lambda: store
    return store


@pytest.fixture
def storage(app, key_store) -> FakeStorageGateway:
    gateway = FakeStorageGateway()
    app.dependency_overrides[get_storage_gateway] = lambda: gateway
    return gateway


@pytest.fixture
def prep_status(app) -> FakePrepStatus:
    status = FakePrepStatus()
    app.dependency_overrides[get_prep_status] = lambda: status
    return status


@pytest.fixture
def fakes(app, prep_status):
    slurm = FakeSlurm()
    hub = FakeHub(slurm)
    app.dependency_overrides[get_hub] = lambda: hub
    app.dependency_overrides[get_slurm] = lambda: slurm
    return hub, slurm


@pytest.fixture
async def project(db_sessions):
    await add_project(db_sessions, "painel", "Painel")
    async with db_sessions() as db:
        await db.execute(
            text(
                "INSERT INTO people (username, display_name, uid, gid) "
                "VALUES ('ana', 'Ana', 10001, 10001), ('bia', 'Bia', 10002, 10002)"
            )
        )
        await db.commit()


@pytest.fixture
def mailer(app) -> FakeMailer:
    sent = FakeMailer()
    app.dependency_overrides[get_mailer] = lambda: sent
    return sent


@pytest.fixture
def services(app) -> FakeKeyStore:
    """Service tokens checked against the test key; the services' callback secrets in memory."""
    verifier = ServiceVerifier(SERVICES_ISSUER, AUDIENCE_SERVICES, key_for=lambda _token: KEY.public_key())
    app.dependency_overrides[get_service_verifier] = lambda: verifier
    secrets = FakeKeyStore()
    app.dependency_overrides[get_client_secrets] = lambda: secrets
    return secrets


@pytest.fixture
def files(app) -> FakeBatchFiles:
    store = FakeBatchFiles()
    app.dependency_overrides[get_batch_files] = lambda: store
    return store
