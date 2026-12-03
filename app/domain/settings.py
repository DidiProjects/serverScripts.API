"""What the admin may set in admin_settings (roadmap 6.2), and the shape of each value. Pure.

`server.paused` has its own routes (6.1) and memory per core comes from the platform (decision
12.22): neither is edited here. A change is checked whole, with the stored values it relates to,
so the platform never holds a minimum above its maximum or a warning after its end.
"""

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class IntRange(_Strict):
    min: int = Field(ge=1)
    max: int = Field(ge=1)

    @model_validator(mode="after")
    def ordered(self):
        if self.min > self.max:
            raise ValueError("min above max")
        return self


class DefaultRange(IntRange):
    default: int = Field(ge=1)

    @model_validator(mode="after")
    def inside(self):
        if not self.min <= self.default <= self.max:
            raise ValueError("default outside min and max")
        return self


class Cpus(_Strict):
    cpus: int = Field(ge=0, le=256)


class PrepLimits(_Strict):
    cpus: int = Field(ge=1, le=64)
    minutes: int = Field(ge=5, le=240)


class LlmWindow(_Strict):
    """The AI batches' daily window (phase 8): `hours` from `start` (HH:MM, UTC) every day."""

    start: str
    hours: int = Field(ge=1, le=23)
    cpus: int = Field(ge=1, le=256)

    @model_validator(mode="after")
    def clock(self):
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", self.start):
            raise ValueError("start must be HH:MM")
        return self


def _int(low: int, high: int):
    return TypeAdapter(int, config=ConfigDict(strict=True)), (low, high)


SHAPES: dict[str, Any] = {
    "session.cpus": DefaultRange,
    "session.hours": DefaultRange,
    "session.extend_step_hours": _int(1, 12),
    "session.max_concurrent_per_person": _int(1, 20),
    "schedule.weekly_hours_per_person": _int(1, 168),
    "schedule.lead_minutes": IntRange,
    "schedule.slot_minutes": _int(15, 60),
    "schedule.asap_slack": Cpus,
    "schedule.reserve_slack": Cpus,
    "idle.warn_minutes": _int(5, 240),
    "idle.end_minutes": _int(10, 480),
    "idle.cpu_threshold": (TypeAdapter(float), (0.001, 1.0)),
    "prep.limits": PrepLimits,
    "estimate.notify_earlier_minutes": _int(5, 1440),
    "project.default_quota_bytes": _int(1024**3, 10 * 1024**4),
    "project.max_per_person": _int(1, 50),
    "retention.days": _int(7, 3650),
    "retention.warn_days": _int(1, 365),
    "egress.alert_bytes_per_day": _int(1024**2, 1024**4),
    "llm.window": LlmWindow,
}
EDITABLE = frozenset(SHAPES)


class InvalidSetting(ValueError):
    def __init__(self, fields: dict[str, str]) -> None:
        super().__init__("invalid settings")
        self.fields = fields


def _check(key: str, value: Any) -> Any:
    shape = SHAPES[key]
    if key == "llm.window" and value is None:
        return None
    if isinstance(shape, tuple):
        adapter, (low, high) = shape
        if isinstance(value, bool):
            raise ValueError("not a number")
        checked = adapter.validate_python(value)
        if not low <= checked <= high:
            raise ValueError(f"between {low} and {high}")
        return checked
    return shape.model_validate(value).model_dump()


def merged(current: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """The settings after `changes`, checked one by one and together; InvalidSetting names the
    keys that are wrong and why (never echoing the value)."""
    errors: dict[str, str] = {}
    result = dict(current)
    for key, value in changes.items():
        if key not in EDITABLE:
            errors[key] = "not editable"
            continue
        try:
            result[key] = _check(key, value)
        except (ValidationError, ValueError) as error:
            errors[key] = "invalid" if isinstance(error, ValidationError) else str(error)
    if not errors:
        if result["idle.warn_minutes"] >= result["idle.end_minutes"]:
            errors["idle.warn_minutes"] = "must come before idle.end_minutes"
        if result["retention.warn_days"] >= result["retention.days"]:
            errors["retention.warn_days"] = "must come before retention.days"
        if result["schedule.lead_minutes"]["min"] < result["schedule.slot_minutes"]:
            errors["schedule.lead_minutes"] = "minimum below one slot"
    if errors:
        raise InvalidSetting(errors)
    return result
