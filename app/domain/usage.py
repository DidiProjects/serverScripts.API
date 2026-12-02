"""What a session used against what it asked (roadmap 5.3), for the history's "asked 16 GB, used 2".

Oversized: more than one core asked, and both the average cores and the peak memory stayed under
a quarter of what was asked, so a session a quarter the size would have done. Memory comes with
the cores (decision 12.22), so one smaller request shrinks both.
"""

OVERSIZED_SHARE = 0.25


def oversized(cpus: int, memory_mb: int, avg_cpus: float, max_memory_mb: int) -> bool:
    if cpus <= 1:
        return False
    return avg_cpus < cpus * OVERSIZED_SHARE and max_memory_mb < memory_mb * OVERSIZED_SHARE
