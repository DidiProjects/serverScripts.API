import uuid

from app.integrations.llm_files import parse_results


class FakeBatchFiles:
    def __init__(self) -> None:
        self.items: dict[uuid.UUID, list[dict[str, str]]] = {}
        self.lines: dict[uuid.UUID, list[str]] = {}

    def write_items(self, batch_id: uuid.UUID, items: list[dict[str, str]]) -> None:
        self.items[batch_id] = items

    def results(self, batch_id: uuid.UUID) -> dict[str, str]:
        return parse_results(self.lines.get(batch_id, []))
