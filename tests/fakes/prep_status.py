import uuid
from typing import Any

from app.integrations.prep_status import valid


class FakePrepStatus:
    def __init__(self) -> None:
        self.files: dict[tuple[str, uuid.UUID], dict[str, Any]] = {}

    def read(self, slug: str, session_id: uuid.UUID) -> dict[str, Any] | None:
        return valid(self.files.get((slug, session_id)))
