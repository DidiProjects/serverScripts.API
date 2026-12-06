from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Process configuration (docs/ARQUITETURA.md, section 11). Product limits are not here: they
    live in admin_settings and the admin edits them. Secrets come as *_FILE paths (Docker secrets),
    read on use, never as values in the environment."""

    model_config = SettingsConfigDict(env_file=".env", case_sensitive=True, extra="ignore")

    APP_NAME: str = "serverScripts.API"
    APP_VERSION: str = "0.1.0"
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    DATABASE_URL: str = "postgresql+asyncpg://scripts:dev@localhost:5433/scripts"

    # People's tokens (authentik OIDC provider "serverscripts"); services' tokens (client
    # credentials). Keys come from <issuer>jwks/.
    AUTHENTIK_ISSUER: str = ""
    SCRIPTS_AUDIENCE: str = "serverscripts"
    SERVICES_ISSUER: str = ""
    SCRIPTS_SERVICES_AUDIENCE: str = "serverscripts-services"
    AUTHENTIK_API_URL: str = ""
    AUTHENTIK_API_TOKEN_FILE: str = ""
    ADMIN_GROUP: str = "serverscripts:admin"
    # Who may use the Servidor at all (decided 2026-12-03): the only group the admin grants in
    # authentik. Projects and their members live here; authentik keeps only mirror groups
    # exec-proj-<slug>, which the API writes for the node's sssd.
    USER_GROUP: str = "serverscripts:user"
    # The Servidor in the shell (trem.FRONT), for the links e-mails carry: invitations.
    WEB_PUBLIC_URL: str = ""
    # The LDAP provider's uidStartNumber and gidStartNumber in authentik: people's uids and the
    # projects' gids are computed as it does (services/members.py). People start at 10000, the
    # range the node's session firewall applies to.
    AUTHENTIK_UID_START_NUMBER: int = 10000
    AUTHENTIK_GID_START_NUMBER: int = 20000

    SLURMRESTD_URL: str = "http://slurmrestd:6820"
    SLURM_JWT_KEY_FILE: str = "/run/secrets/jwt_key"
    SLURM_OPERATOR_USER: str = "scripts-api"

    JUPYTERHUB_API_URL: str = "http://jupyterhub:8081/hub/api"
    JUPYTERHUB_API_TOKEN_FILE: str = "/run/secrets/hub_api_token"  # noqa: S105  (a path)
    JUPYTERHUB_PUBLIC_URL: str = ""

    # Package preparations' status and logs, written by the platform (INFRA prep.sh), read-only here.
    PREP_LOGS_DIR: str = "/srv/exec/prep-logs"
    # The IDE images the platform runs, {"rstudio": "<registry>/serverscripts-ide-rstudio:<sha>"}:
    # the INFRA Compose sets it from the same tags it pulls, for the admin's GET /admin/images.
    IDE_IMAGES: dict[str, str] = {}
    ACTIVITY_DIR: str = "/srv/exec/activity"
    # AI batches (roadmap 8.2): their folders (items and answers), the Slurm user their jobs run as
    # (no project, no network: INFRA), and the cores a job takes, which carry the model's memory.
    LLM_DIR: str = "/srv/exec/llm"
    LLM_SLURM_USER: str = "scripts-llm"
    LLM_CPUS: int = 8
    # Service sessions (INFRA plan 5.10): the Slurm user their jobs run as, and the node the API
    # relays to (the node's firewall lets only this API reach the services' ports).
    SERVICE_SLURM_USER: str = "scripts-svc"
    SERVICE_NODE_HOST: str = "exec-node"

    STORAGE_GATEWAY_SOCKET: str = "/run/storage-gateway/gw.sock"

    OPENBAO_ADDR: str = ""
    OPENBAO_ROLE_ID: str = ""
    OPENBAO_SECRET_ID_FILE: str = ""

    GIT_GATEWAY_URL: str = "http://git-gateway:8083"
    GIT_GATEWAY_TOKEN_FILE: str = "/run/secrets/git_gateway_token"  # noqa: S105  (a path)

    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD_FILE: str = ""
    MAIL_FROM: str = ""

    INTERNAL_HMAC_KEY_FILE: str = "/run/secrets/internal_hmac_key"

    # Origins of the shell (trem.FRONT) that call this API from the browser, comma separated.
    CORS_ORIGINS: str = ""

    INTEGRATIONS_MODE: Literal["real", "fake"] = "real"

    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]


def read_secret(path: str) -> str:
    """The content of a Docker secret, without the trailing newline editors leave."""
    return Path(path).read_text().strip()


@lru_cache
def get_settings() -> Settings:
    return Settings()
