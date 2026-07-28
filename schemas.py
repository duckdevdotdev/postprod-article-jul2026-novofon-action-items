from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Direction(str, Enum):
    incoming = "incoming"
    outgoing = "outgoing"


class ActionType(str, Enum):
    send_proposal = "send_proposal"
    send_calculation = "send_calculation"
    callback = "callback"
    send_contract = "send_contract"
    send_documents = "send_documents"
    clarify_details = "clarify_details"
    check_client_documents = "check_client_documents"
    schedule_meeting = "schedule_meeting"
    other = "other"


class Actor(str, Enum):
    manager = "manager"
    client = "client"
    other = "other"
    unknown = "unknown"


class Severity(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"


class RiskType(str, Enum):
    unanswered_objection = "unanswered_objection"
    competitor_mentioned = "competitor_mentioned"
    client_dissatisfied = "client_dissatisfied"


class MissedKeyPoint(str, Enum):
    need_not_identified = "need_not_identified"
    budget_not_discussed = "budget_not_discussed"
    decision_maker_not_identified = "decision_maker_not_identified"
    next_step_not_agreed = "next_step_not_agreed"
    deadline_not_agreed = "deadline_not_agreed"


class NovofonTranscriptWebhook(BaseModel):
    """Body configured in the Novofon HTTP notification template."""

    # Неожиданные поля отклоняются, чтобы изменение формата вебхука не прошло незаметно.
    model_config = ConfigDict(extra="forbid")

    call_id: str = Field(min_length=1, max_length=128)
    client_phone: str = Field(min_length=5, max_length=32)
    manager_extension: str = Field(min_length=1, max_length=32)
    call_datetime: datetime
    direction: Direction
    transcript: str = Field(min_length=1)

    @field_validator("call_id", "client_phone", "manager_extension", "transcript")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()


class ActionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: ActionType
    title: str
    actor: Actor
    deadline_text: str
    evidence: str
    confidence: float = Field(ge=0, le=1)


class ExtractionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    action_items: list[ActionItem]


class RiskSignal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: RiskType
    description: str
    evidence: str


class CallEvaluation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    missed_key_points: list[MissedKeyPoint]
    risk_signals: list[RiskSignal]
    severity: Severity
