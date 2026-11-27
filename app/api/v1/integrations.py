"""The external services each request uses, as dependencies, so tests swap in the fakes
(tests/fakes) and the routes never build a client themselves."""

from functools import lru_cache

from app.core.config import get_settings, read_secret
from app.integrations.jupyterhub.client import HubClient
from app.integrations.jupyterhub.port import Hub
from app.integrations.prep_status import PrepStatus, PrepStatusFiles
from app.integrations.slurm.client import SlurmClient
from app.integrations.slurm.port import Slurm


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
def get_prep_status() -> PrepStatus:
    return PrepStatusFiles(get_settings().PREP_LOGS_DIR)
