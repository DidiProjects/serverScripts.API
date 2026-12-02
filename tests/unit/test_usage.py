"""Real usage of an ended job (roadmap 5.3): slurmdbd's answer and the "oversized" rule."""

import httpx
import pytest

from app.domain.usage import oversized
from app.integrations.slurm.client import SlurmClient
from app.integrations.slurm.port import JobUsage

GIB = 1024 * 1024 * 1024


def slurmdb_job(elapsed, cpu_seconds, step_peaks):
    return {
        "jobs": [
            {
                "job_id": 77,
                "time": {"elapsed": elapsed, "total": {"seconds": cpu_seconds, "microseconds": 500000}},
                # As slurmrestd 26.05 gives it: the usage under "requested" (TRESUsageIn), the disk
                # writes under "consumed" (TRESUsageOut), which has no memory.
                "steps": [
                    {
                        "tres": {
                            "requested": {
                                "max": [{"type": "cpu", "count": 88109}, {"type": "mem", "count": peak}]
                            },
                            "consumed": {"max": [{"type": "fs", "name": "disk", "count": 328974022}]},
                        }
                    }
                    for peak in step_peaks
                ],
            }
        ],
        "errors": [],
    }


async def ask(body) -> tuple[JobUsage | None, list[httpx.Request]]:
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=body)

    client = SlurmClient(
        "http://slurmrestd:6820", b"k" * 32, "scripts-api", transport=httpx.MockTransport(handler)
    )
    return await client.job_usage(77), seen


async def test_usage_comes_from_accounting_as_the_operator():
    usage, [request] = await ask(slurmdb_job(3600, 5760, [GIB // 2, 2 * GIB + 5]))
    assert usage == JobUsage(max_memory_mb=2048, avg_cpus=1.6)
    assert request.url.path == "/slurmdb/v0.0.45/job/77"
    assert request.headers["X-SLURM-USER-NAME"] == "scripts-api"


async def test_the_vm_s_session_3_reads_as_sacct_shows_it():
    # sacct on the VM: Elapsed 00:08:01, TotalCPU 01:27.020, MaxRSS 1970692K.
    usage, _ = await ask(slurmdb_job(481, 87, [2017988608]))
    assert usage == JobUsage(max_memory_mb=1924, avg_cpus=0.18)


@pytest.mark.parametrize(
    "body",
    [
        slurmdb_job(0, 0, [GIB]),
        slurmdb_job(60, 10, []),
        {"jobs": [], "errors": []},
        # Asked as the job ends: elapsed time and a step, but no CPU time nor memory accounted yet.
        {
            "jobs": [
                {
                    "time": {"elapsed": 300, "total": {"seconds": 0, "microseconds": 0}},
                    "steps": [{"tres": {}}],
                }
            ]
        },
    ],
)
async def test_a_job_not_accounted_yet_has_no_usage(body):
    assert (await ask(body))[0] is None


@pytest.mark.parametrize(
    ("cpus", "memory_mb", "avg_cpus", "max_memory_mb", "expected"),
    [
        (8, 19656, 1.6, 2150, True),  # asked 8 cores and 19 GB, used under a quarter of each
        (8, 19656, 1.6, 6000, False),  # the memory was needed
        (8, 19656, 3.0, 2150, False),  # the cores were needed
        (1, 2457, 0.01, 10, False),  # the smallest session is never oversized
    ],
)
def test_oversized(cpus, memory_mb, avg_cpus, max_memory_mb, expected):
    assert oversized(cpus, memory_mb, avg_cpus, max_memory_mb) is expected
