from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class FileItem(BaseModel):
    name: str
    type: Literal["file", "dir"]
    size: int | None
    modified_at: datetime
    modified_by: str | None


class FileListing(BaseModel):
    path: str
    items: list[FileItem]


# Paths are relative to the project; the storage-gateway refuses anything that would leave it.
class FolderRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class RenameRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    new_name: str = Field(min_length=1, max_length=255)


class MoveRequest(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=1000)
    to: str = Field(max_length=4096)


class DeleteRequest(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=1000)


class Count(BaseModel):
    count: int
