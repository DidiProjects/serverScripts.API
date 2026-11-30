from datetime import datetime

from app.domain.idle import Sample


class FakeJobActivity:
    """The activity agent's samples, set by the tests per job."""

    def __init__(self) -> None:
        self.samples: dict[int, Sample] = {}

    def read(self, job_id: int) -> Sample | None:
        return self.samples.get(job_id)

    def set(self, job_id: int, cpu_seconds: float, at: datetime) -> None:
        self.samples[job_id] = Sample(cpu_seconds, at)
