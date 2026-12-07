"""The admin's external services (roadmap 8.1): registering one (its authentik client id and the
Slurm account its jobs and reservations run under), its class, weekly hours of reservations,
cores per reservation and whether it is active. Audited as the admin."""

import uuid

from app.core.errors import NotFound, PlatformUnavailable
from app.core.principal import Person
from app.infrastructure.database.models import ClientRow
from app.integrations.openbao.client import KeyStore, KeyStoreError
from app.repositories.clients import ClientRepository
from app.repositories.people import PeopleRepository
from app.services.audit import Actor, AuditService
from app.services.files import AlreadyExists


class AdminClients:
    def __init__(
        self, clients: ClientRepository, people: PeopleRepository, audit: AuditService, secrets: KeyStore
    ) -> None:
        self.secrets = secrets
        self.clients = clients
        self.people = people
        self.audit = audit

    async def _actor(self, admin: Person) -> Actor:
        row = await self.people.by_username(admin.username)
        return Actor("admin", row.id if row else None)

    async def list(self) -> list[ClientRow]:
        return await self.clients.all()

    async def register(self, admin: Person, values: dict) -> tuple[ClientRow, str]:
        """The service and its webhook secret, which is shown only now (OpenBao keeps it)."""
        if await self.clients.by_authentik_id(values["authentik_client_id"]):
            raise AlreadyExists("Esse serviço já está cadastrado.")
        row = await self.clients.create(**values)
        client_id = row.id
        try:
            secret = await self.secrets.create(str(client_id))
        except KeyStoreError:
            await self.clients.db.rollback()
            raise PlatformUnavailable("O cofre de segredos não respondeu; tente de novo.") from None
        await self.audit.record(
            await self._actor(admin), "client.registered", target_kind="client", target_ref=str(client_id)
        )
        await self.clients.db.commit()
        return await self.clients.get(client_id), secret

    async def change(self, admin: Person, client_id: uuid.UUID, values: dict) -> ClientRow:
        if await self.clients.get(client_id) is None:
            raise NotFound()
        if values:
            await self.clients.update(client_id, **values)
            # The audit refuses a "name" key (file names); a new display name is recorded as relabeled.
            details = {k: v for k, v in values.items() if k != "name"}
            if "weekly_hours" in details and details["weekly_hours"] is not None:
                details["weekly_hours"] = float(details["weekly_hours"])
            if "name" in values:
                details["relabeled"] = True
            # A URL looks like a path to the audit's check, which refused it and failed the whole
            # change with a 500 (2026-12-07): only that it changed is kept.
            if "callback_url" in details:
                del details["callback_url"]
                details["callback_url_changed"] = True
            await self.audit.record(
                await self._actor(admin),
                "client.changed",
                target_kind="client",
                target_ref=str(client_id),
                details=details,
            )
            await self.clients.db.commit()
        return await self.clients.get(client_id)
