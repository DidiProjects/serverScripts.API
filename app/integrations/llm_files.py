"""The files of an AI batch in LLM_DIR/<batch>/ (plan 5.9; INFRA layout llm/<lote>/), outside every
project: the API writes items.jsonl, one {"id", "prompt"} per line, before submitting the job; the
job (no network, no project folder) appends results.jsonl, one {"id", "response"} per line, and on a
requeue after preemption skips the ids already there. A results line that is half written or not
that shape is ignored, so a reader never fails on a job that was cut mid-write."""

import json
import os
import uuid
from pathlib import Path
from typing import Any, Protocol


class BatchFiles(Protocol):
    def write_items(self, batch_id: uuid.UUID, items: list[dict[str, str]]) -> None: ...

    def results(self, batch_id: uuid.UUID) -> dict[str, str]: ...


def parse_results(lines: list[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in lines:
        try:
            row: Any = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("id"), str) and isinstance(row.get("response"), str):
            found.setdefault(row["id"], row["response"])
    return found


class BatchFilesOnDisk:
    def __init__(self, root: str) -> None:
        self.root = Path(root)

    def write_items(self, batch_id: uuid.UUID, items: list[dict[str, str]]) -> None:
        folder = self.root / str(batch_id)
        folder.mkdir(mode=0o2770, parents=False, exist_ok=False)
        temporary = folder / ".items.jsonl"
        with temporary.open("w", encoding="utf-8") as out:
            for item in items:
                out.write(json.dumps({"id": item["id"], "prompt": item["prompt"]}, ensure_ascii=False) + "\n")
        os.replace(temporary, folder / "items.jsonl")

    def results(self, batch_id: uuid.UUID) -> dict[str, str]:
        try:
            text = (self.root / str(batch_id) / "results.jsonl").read_text(encoding="utf-8")
        except OSError:
            return {}
        return parse_results(text.splitlines())
