from typing import Literal

from pydantic import BaseModel, Field

Runtime = Literal["r", "python", "node"]


class PackageLists(BaseModel):
    r: list[str]
    python: list[str]
    node: list[str]


class PackageListUpdate(BaseModel):
    packages: list[str] = Field(max_length=200)
