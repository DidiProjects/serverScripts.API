"""The external services each request uses, as dependencies, so tests swap in the fakes
(tests/fakes) and the routes never build a client themselves."""

from functools import lru_cache

from app.core.config import get_settings, read_secret
from app.infrastructure.events import EventBroker
from app.integrations.authentik.client import AuthentikClient
from app.integrations.authentik.port import Authentik
from app.integrations.git_gateway.client import GitGatewayClient
from app.integrations.git_gateway.port import GitGateway
from app.integrations.job_activity import JobActivity, JobActivityFiles
from app.integrations.jupyterhub.client import HubClient
from app.integrations.jupyterhub.port import Hub
from app.integrations.llm_files import BatchFiles, BatchFilesOnDisk
from app.integrations.mail.client import LogMailer, SmtpMailer
from app.integrations.mail.port import Mailer
from app.integrations.openbao.client import KeyStore, OpenBaoKeyStore
from app.integrations.prep_status import PrepStatus, PrepStatusFiles
from app.integrations.service_relay import HttpServiceRelay, ServiceRelay
from app.integrations.slurm.client import SlurmClient
from app.integrations.slurm.port import Slurm
from app.integrations.storage_gateway.client import StorageGatewayClient
from app.integrations.storage_gateway.port import StorageGateway
from app.integrations.webhook_sender import HttpSender, Sender


@lru_cache
def get_authentik() -> Authentik:
    settings = get_settings()
    return AuthentikClient(settings.AUTHENTIK_API_URL, read_secret(settings.AUTHENTIK_API_TOKEN_FILE))


@lru_cache
def get_hub() -> Hub:
    settings = get_settings()
    return HubClient(settings.JUPYTERHUB_API_URL, read_secret(settings.JUPYTERHUB_API_TOKEN_FILE))


@lru_cache
def get_slurm() -> Slurm:
    settings = get_settings()
    key = open(settings.SLURM_JWT_KEY_FILE, "rb").read()  # noqa: SIM115  (read once, binary)
    return SlurmClient(settings.SLURMRESTD_URL, key, settings.SLURM_OPERATOR_USER)


@lru_cache
def get_job_activity() -> JobActivity:
    return JobActivityFiles(get_settings().ACTIVITY_DIR)


@lru_cache
def get_prep_status() -> PrepStatus:
    return PrepStatusFiles(get_settings().PREP_LOGS_DIR)


@lru_cache
def get_storage_gateway() -> StorageGateway:
    return StorageGatewayClient(get_settings().STORAGE_GATEWAY_SOCKET)


@lru_cache
def get_key_store() -> KeyStore:
    settings = get_settings()
    return OpenBaoKeyStore(
        settings.OPENBAO_ADDR, settings.OPENBAO_ROLE_ID, read_secret(settings.OPENBAO_SECRET_ID_FILE)
    )


@lru_cache
def get_mailer() -> Mailer:
    settings = get_settings()
    if not settings.SMTP_HOST:
        return LogMailer()
    password = read_secret(settings.SMTP_PASSWORD_FILE) if settings.SMTP_PASSWORD_FILE else ""
    return SmtpMailer(
        settings.SMTP_HOST, settings.SMTP_PORT, settings.SMTP_USER, password, settings.MAIL_FROM
    )


@lru_cache
def get_event_broker() -> EventBroker:
    return EventBroker(get_settings().DATABASE_URL)


@lru_cache
def get_git_gateway() -> GitGateway:
    settings = get_settings()
    return GitGatewayClient(settings.GIT_GATEWAY_URL, read_secret(settings.GIT_GATEWAY_TOKEN_FILE))


@lru_cache
def get_batch_files() -> BatchFiles:
    return BatchFilesOnDisk(get_settings().LLM_DIR)


@lru_cache
def get_client_secrets() -> KeyStore:
    """The services' callback secrets, kv/clients/<id> (roadmap 8.3)."""
    settings = get_settings()
    return OpenBaoKeyStore(
        settings.OPENBAO_ADDR,
        settings.OPENBAO_ROLE_ID,
        read_secret(settings.OPENBAO_SECRET_ID_FILE),
        prefix="clients",
    )


@lru_cache
def get_service_relay() -> ServiceRelay:
    """Into service sessions, on the node (INFRA plan 5.10)."""
    return HttpServiceRelay(get_settings().SERVICE_NODE_HOST)


@lru_cache
def get_webhook_sender() -> Sender:
    return HttpSender()
