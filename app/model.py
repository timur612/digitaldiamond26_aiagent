from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16_000)]
Password = Annotated[str, StringConstraints(min_length=1, max_length=256)]
Rubric = Annotated[dict[Title, Annotated[int, Field(strict=True, ge=1, le=100)]], Field(min_length=1, max_length=20)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Input):
    username: Identifier
    password: Password


class IntentRequest(Input):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2_000)]


class PreviewRevision(Input):
    due_at: AwareDatetime | None = None
    instructions: Text | None = None

    @model_validator(mode="after")
    def require_change(self):
        if self.due_at is None and self.instructions is None:
            raise ValueError("Укажите новый срок или опишите изменение текста")
        return self


class Scope(Input):
    course_id: Identifier
    group_id: Identifier


class Schedule(Input):
    action: Literal["schedule"]
    start: date
    end: date
    scope: Scope | None = None

    @model_validator(mode="after")
    def validate_range(self):
        if not 0 <= (self.end - self.start).days <= 90:
            raise ValueError("Укажите период от 1 до 91 дня")
        return self


class Retrieval(Input):
    action: Literal["retrieval"]
    scope: Scope
    query: Title
    kind: Literal["lecture", "assignment"] | None = None
    limit: int = Field(default=5, ge=1, le=20)


class CourseSource(Input):
    id: str
    citation_id: str
    title: str
    kind: Literal["lecture", "assignment"]
    body: str
    fragment: str | None = None
    course_id: str | None = None
    group_id: str | None = None
    document_id: str | None = None
    document_version: int | None = None
    chunk_id: int | None = None
    pages: list[int] = Field(default_factory=list)
    headings: list[str] = Field(default_factory=list)
    relative_path: str | None = None
    format: str | None = None
    due_at: str | None = None
    rubric: str | None = None
    score: float | None = None


class RetrievalResult(Input):
    status: Literal["ok", "no_evidence", "unavailable"]
    sources: list[CourseSource]


class Review(Input):
    action: Literal["review"]
    scope: Scope
    assignment_id: Identifier
    submission_ref: Identifier
    submission: Text


class Draft(Input):
    action: Literal["draft"]
    scope: Scope
    kind: Literal["lecture", "assignment", "announcement"]
    title: Title
    instructions: Text
    lesson_id: Identifier | None = None
    due_at: datetime | None = None
    rubric: Rubric | None = None
    event_date: date | None = None

    @model_validator(mode="after")
    def validate_due_at(self):
        if self.kind == "assignment":
            if self.due_at is not None and self.due_at.utcoffset() is None:
                raise ValueError("Срок сдачи должен содержать смещение часового пояса")
        elif self.due_at is not None or self.rubric is not None:
            raise ValueError("Срок сдачи и критерии относятся к заданию")
        if self.event_date is not None and self.kind != "announcement":
            raise ValueError("Дата события относится к объявлению")
        return self


AgentRequest = Annotated[Schedule | Retrieval | Review | Draft, Field(discriminator="action")]


class ConversationStart(Input):
    approval_id: UUID | None = None


class ConversationTurn(IntentRequest):
    request: AgentRequest | None = None
    intent_only: bool = False


Workflow = Literal[
    "information", "lesson_preparation", "presentation", "submission_review",
    "draft_management", "publication", "analytics", "direct_response",
]


class ConversationResponse(Input):
    action: Literal["schedule", "retrieval", "courses", "draft", "review", "clarify", "chat"]
    workflow: Workflow
    intent: str | None = None
    answer: str | None = None
    question: str | None = None
    note: str | None = None
    used_context: bool | None = None
    request: AgentRequest | None = None
    result: dict | None = None
