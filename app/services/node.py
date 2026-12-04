"""The session node's size as Slurm has it (slurm.conf, from the VM's .env): the cores a session may
ask for and the memory each core carries (decision 12.22). Read from Slurm instead of a setting of
its own: SESSION_MEMORY_MB_PER_CPU, kept by hand next to NODE_CPUS and NODE_MEMORY_MB, could drift
from what the cgroups enforce, and nothing told the admin how many cores the node had."""

import time

import httpx

from app.core.errors import PlatformUnavailable
from app.core.logging import get_logger
from app.integrations.slurm.port import NodeSize, Slurm, SlurmError
from app.services.availability import SESSION_PARTITION

log = get_logger(__name__)

# /v1/me asks on every page: Slurm is read at most once a minute per process.
TTL_SECONDS = 60.0

_cached: tuple[float, NodeSize] | None = None


async def session_node(slurm: Slurm) -> NodeSize:
    """The last reading within TTL_SECONDS; with Slurm silent, the last reading at all."""
    global _cached
    if _cached is not None and time.monotonic() - _cached[0] < TTL_SECONDS:
        return _cached[1]
    try:
        size = await slurm.partition_size(SESSION_PARTITION)
    except (SlurmError, httpx.HTTPError, OSError) as error:
        # OSError: slurmrestd unreachable or its JWT key missing; /v1/me must not answer 500.
        if _cached is not None:
            return _cached[1]
        log.warning("node size not read", extra={"error_type": type(error).__name__})
        raise PlatformUnavailable("A fila não respondeu agora; tente de novo.") from None
    if size.cpus > 0:
        _cached = (time.monotonic(), size)
    return size


def forget() -> None:
    """Tests: the next call reads Slurm again."""
    global _cached
    _cached = None
