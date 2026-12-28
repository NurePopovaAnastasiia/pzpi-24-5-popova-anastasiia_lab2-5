from datetime import UTC, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AwareDatetime,
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
)

from . import texts

Metric = Literal["pulse", "surface_temp"]
MeasurementSource = Literal["esp32_sim", "esp32_physical"]
Name = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\x00]+$"
    ),
]
Text = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=1500, pattern=r"^[^\x00]+$"
    ),
]


def parse_time(value):
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise ValueError(texts.TIME_WITH_ZONE)
    return datetime.fromisoformat(value)


def utc_time(value):
    try:
        return value.astimezone(UTC)
    except OverflowError as exc:
        raise ValueError(texts.UTC_OUT_OF_RANGE) from exc


ZonedTime = Annotated[AwareDatetime, BeforeValidator(parse_time), AfterValidator(utc_time)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Profile(Input):
    name: Name
    timezone: str = "Europe/Kyiv"

    @field_validator("timezone")
    @classmethod
    def zone(cls, t):
        try:
            ZoneInfo(t)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(texts.UNKNOWN_ZONE)
        return t


class Credentials(Input):
    email: EmailStr
    password: SecretStr = Field(min_length=8, max_length=128)


class Registration(Credentials, Profile):
    pass


class Account(Profile):
    id: int
    email: str
    role: str


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class Timed(Input):
    observed_at: ZonedTime

    @field_validator("observed_at")
    @classmethod
    def time(cls, t):
        if t > datetime.now(UTC):
            raise ValueError(texts.FUTURE_TIME)
        return t


class Entry(Timed):
    source: Literal["android", "web"] = "android"
    text: Text


class EntryOut(Entry):
    id: int


class Reading(Timed):
    session_id: Name
    source: MeasurementSource
    metric: Metric
    value: float | None = Field(None, strict=True)
    quality: Literal["ok", "signal_error", "contact_error", "missing"] = "ok"


class ReadingOut(Reading):
    id: int
    quality: Literal["ok", "signal_error", "contact_error", "missing", "invalid"]


class RuleIn(Input):
    metric: Metric
    margin: float = Field(ge=0, le=100, strict=True)


class RuleOut(RuleIn):
    id: int
    version: int
    created_at: datetime


class Event(BaseModel):
    kind: str
    note: str | None
    created_at: datetime


class EvaluationOut(BaseModel):
    id: int
    measurement: ReadingOut
    rule: RuleOut
    history_count: int
    low: float | None
    high: float | None
    lower_bound: float | None
    upper_bound: float | None
    direction: Literal["below", "above", "within"] | None
    deviation: float | None
    outcome: Literal["alert", "within", "insufficient", "unreliable"]
    reason: str
    created_at: datetime
    responses: list[Event]


class Decision(Input):
    note: Text


class Consent(Input):
    consent: bool = Field(strict=True)


class Stats(BaseModel):
    metric: Metric
    start: datetime
    end: datetime
    count: int
    excluded: int
    minimum: float | None
    maximum: float | None
    average: float | None


class TimelineItem(BaseModel):
    observed_at: datetime
    source: str
    reference: str
    description: str
    fragments: list[str] | None = None


class Export(BaseModel):
    symptoms: list[EntryOut]
    observations: list[EvaluationOut]


class Check(BaseModel):
    case: str
    expected: str
    actual: str


class ControlScore(BaseModel):
    passed: int
    total: int
    match_percent: float | None


class Control(ControlScore):
    version: int
    cases: list[Check]


class CandidateScore(ControlScore):
    margin: float


class ActiveScore(CandidateScore):
    version: int


class CaseComparison(BaseModel):
    case: str
    expected: str
    active_actual: str
    candidate_actual: str


class RulePreview(BaseModel):
    metric: Metric
    active: ActiveScore
    candidate: CandidateScore
    cases: list[CaseComparison]


class Log(BaseModel):
    actor_id: int | None
    action: str
    object_id: int | None
    created_at: datetime


class Error(BaseModel):
    detail: str
    fields: list[list[str | int]] | None = None
