"""AI batches (roadmap 8.2, plan 5.9): a service asks for items to be answered by the model; the
API writes them to the batch's folder and submits a job to partition `llm`, class `fundo`, under the
service's Slurm account, as the platform's AI user, with no project folder and no network (the
job's side is INFRA's). Sessions preempt it; Slurm requeues it and the job resumes from the items
not yet in results.jsonl. The service follows the batch and reads the answers here; it never
talks to the model.

The AI time a batch may use (max_ai_minutes, at most the service's llm_minutes_per_batch) counts
every run of the job: when it runs past it, the API cancels the job and the batch ends timed_out
with the answers it has."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select, update

from app.core.errors import InvalidRequest, LimitExceeded, NotFound, PlatformUnavailable
from app.core.logging import get_logger
from app.infrastructure.database.models import ClientRow, LlmBatchRow
from app.integrations.llm_files import BatchFiles
from app.integrations.slurm.port import JobSpec, Slurm, SlurmError
from app.services.audit import Actor, AuditService
from app.services.webhooks import enqueue

log = get_logger(__name__)
MAX_ITEMS = 5000
FINISHED = {"COMPLETED": "done", "TIMEOUT": "timed_out", "CANCELLED": "cancelled"}
FAILED = {"FAILED", "NODE_FAIL", "BOOT_FAIL", "OUT_OF_MEMORY", "DEADLINE"}
TERMINAL = {"done", "timed_out", "cancelled", "failed"}


class LlmBatches:
    def __init__(
        self,
        db,
        slurm: Slurm,
        files: BatchFiles,
        audit: AuditService,
        ai_user: str,
        cpus: int,
        default_minutes: int = 60,
    ) -> None:
        self.db = db
        self.slurm = slurm
        self.files = files
        self.audit = audit
        self.ai_user = ai_user
        self.cpus = cpus
        self.default_minutes = default_minutes

    async def create(
        self, client: ClientRow, items: list[dict[str, str]], max_ai_minutes: int, callback_url: str | None
    ) -> LlmBatchRow:
        ids = [item["id"] for item in items]
        if not items or len(items) > MAX_ITEMS or len(set(ids)) != len(ids):
            raise InvalidRequest(
                f"De 1 a {MAX_ITEMS} itens, cada um com um id único.", fields={"items": "count_or_ids"}
            )
        allowed = client.llm_minutes_per_batch or self.default_minutes
        if not 1 <= max_ai_minutes <= allowed:
            raise LimitExceeded(max_ai_minutes=[1, allowed])
        client_id, account = client.id, client.slurm_account
        row = LlmBatchRow(
            client_id=client_id,
            state="queued",
            items_total=len(items),
            max_ai_minutes=max_ai_minutes,
            callback_url=callback_url,
        )
        self.db.add(row)
        await self.db.flush()
        batch_id = row.id
        self.files.write_items(batch_id, items)
        job = JobSpec(
            name=f"llm-{batch_id.hex[:12]}",
            script="#!/bin/bash\nexec /usr/local/libexec/exec/llm-batch.sh",
            partition="llm",
            qos="fundo",
            account=account,
            cpus=self.cpus,
            time_limit_minutes=max_ai_minutes,
            working_directory="/tmp",  # noqa: S108  (the job's cwd on the node)
            standard_output=f"/srv/exec/llm/{batch_id}/job.log",
            environment={"LLM_BATCH": str(batch_id)},
        )
        try:
            job_id = await self.slurm.submit(job, self.ai_user)
        except SlurmError as error:
            await self.db.rollback()
            log.error("ai batch not submitted", extra={"error_type": type(error).__name__})
            raise PlatformUnavailable("A fila não aceitou o lote agora; tente de novo.") from None
        await self.db.execute(
            update(LlmBatchRow).where(LlmBatchRow.id == batch_id).values(slurm_job_id=job_id)
        )
        await self.audit.record(
            Actor("client", client_id),
            "llm.batch_created",
            target_kind="llm_batch",
            target_ref=str(batch_id),
            details={"items": len(items), "max_ai_minutes": max_ai_minutes},
        )
        await self.db.commit()
        return await self.get(client, batch_id)

    async def get(self, client: ClientRow, batch_id: uuid.UUID) -> LlmBatchRow:
        row = await self.db.scalar(
            select(LlmBatchRow)
            .where(LlmBatchRow.id == batch_id, LlmBatchRow.client_id == client.id)
            .execution_options(populate_existing=True)
        )
        if row is None:
            raise NotFound()
        return row

    async def recent(self, limit: int = 100) -> list[tuple[LlmBatchRow, str]]:
        """The admin's list (roadmap 6.x, TELAS 9): newest batches with their service's name."""
        rows = await self.db.execute(
            select(LlmBatchRow, ClientRow.name)
            .join(ClientRow, ClientRow.id == LlmBatchRow.client_id)
            .order_by(LlmBatchRow.created_at.desc())
            .limit(limit)
            .execution_options(populate_existing=True)
        )
        return [(batch, name) for batch, name in rows.tuples().all()]

    async def cancel(self, actor: Actor, batch_id: uuid.UUID, now: datetime | None = None) -> None:
        """The admin stops a batch: its job is cancelled (as the AI user) and the batch ends
        cancelled with the answers it has."""
        now = now or datetime.now(UTC)
        batch = await self.db.scalar(select(LlmBatchRow).where(LlmBatchRow.id == batch_id))
        if batch is None:
            raise NotFound()
        if batch.state in TERMINAL:
            return
        if batch.slurm_job_id:
            try:
                await self.slurm.cancel(batch.slurm_job_id, self.ai_user)
            except SlurmError as error:
                log.error("ai batch not cancelled", extra={"error_type": type(error).__name__})
                raise PlatformUnavailable("A fila não respondeu agora; tente de novo.") from None
        await self.db.execute(
            update(LlmBatchRow)
            .where(LlmBatchRow.id == batch_id)
            .values(state="cancelled", finished_at=now, run_started_at=None)
        )
        await self.audit.record(
            actor, "llm.batch_cancelled", target_kind="llm_batch", target_ref=str(batch_id)
        )
        await self.db.commit()

    async def results(self, client: ClientRow, batch_id: uuid.UUID) -> dict[str, str]:
        await self.get(client, batch_id)
        return self.files.results(batch_id)

    async def follow(self, now: datetime | None = None) -> int:
        """Moves the open batches by their jobs (the worker, every round): runs, requeues after a
        preemption, the AI time and the end. Returns how many changed."""
        now = now or datetime.now(UTC)
        changed = 0
        open_batches = await self.db.scalars(select(LlmBatchRow).where(LlmBatchRow.state.not_in(TERMINAL)))
        for batch in list(open_batches):
            try:
                changed += await self._follow(batch, now)
            except SlurmError as error:
                log.warning("ai batch not followed", extra={"error_type": type(error).__name__})
        await self.db.commit()
        return changed

    async def _follow(self, batch: LlmBatchRow, now: datetime) -> bool:
        job = await self.slurm.get_job(batch.slurm_job_id, self.ai_user) if batch.slurm_job_id else None
        done = len(self.files.results(batch.id))
        values: dict = {}
        if done != batch.items_done:
            values["items_done"] = done
        used = batch.ai_seconds_used
        running_since = batch.run_started_at
        if job is not None and job.state == "RUNNING":
            if running_since is None:
                running_since = job.start_time or now
                values["run_started_at"] = running_since
            values["state"] = "running"
            if used + (now - running_since).total_seconds() > batch.max_ai_minutes * 60:
                await self.slurm.cancel(batch.slurm_job_id, self.ai_user)
                values |= {
                    "state": "timed_out",
                    "finished_at": now,
                    "ai_seconds_used": batch.max_ai_minutes * 60,
                    "run_started_at": None,
                }
        else:
            if running_since is not None:
                values["ai_seconds_used"] = used + int((now - running_since).total_seconds())
                values["run_started_at"] = None
                if job is not None and job.state == "PENDING":
                    values |= {"state": "preempted", "preemptions": batch.preemptions + 1}
            if job is None or job.state in FINISHED or job.state in FAILED:
                if done >= batch.items_total:
                    final = "done"
                elif job is None or job.state in FAILED:
                    # A job slurmctld no longer keeps, with answers missing, is not known to be done.
                    final = "failed"
                else:
                    final = FINISHED[job.state]
                values |= {"state": final, "finished_at": now}
        values = {k: v for k, v in values.items() if getattr(batch, k) != v}
        if not values:
            return False
        await self.db.execute(update(LlmBatchRow).where(LlmBatchRow.id == batch.id).values(**values))
        if values.get("state") in TERMINAL:
            client = await self.db.scalar(select(ClientRow).where(ClientRow.id == batch.client_id))
            data = {
                "batch_id": str(batch.id),
                "state": values["state"],
                "items_done": values.get("items_done", batch.items_done),
                "items_total": batch.items_total,
            }
            await enqueue(
                self.db, batch.client_id, batch.callback_url or client.callback_url, "batch.finished", data
            )
        return True
