from datetime import date, datetime, time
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


class LessonFields(Input):
    day: date
    title: Title
    kind: Identifier
    start_time: time
    end_time: time
    room: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] = ""

    @model_validator(mode="after")
    def validate_time(self):
        if self.start_time.tzinfo or self.end_time.tzinfo or self.end_time <= self.start_time:
            raise ValueError("Укажите местное время. Окончание должно быть позже начала.")
        return self


class NewLesson(LessonFields):
    scope: Scope


class Retrieval(Input):
    action: Literal["retrieval"]
    scope: Scope
    query: Text
    instructions: Text | None = None
    lesson_id: Identifier | None = None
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
    parent_id: int | None = None
    parent_context: str | None = None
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
    lesson_id: Identifier | None = None
    submission_name: Title | None = None


DraftKind = Literal["lecture", "assignment", "announcement", "presentation"]
PlanMinutes = Annotated[int, Field(strict=True, ge=1, le=1_440)]
Section = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2_500)]


class LessonStage(Input):
    title: Title
    minutes: PlanMinutes
    body: Section


class LessonPlan(Input):
    goals: Section
    stages: Annotated[list[LessonStage], Field(min_length=1, max_length=18)]
    homework: Section | None = None

    @model_validator(mode="after")
    def validate_duration(self):
        if sum(stage.minutes for stage in self.stages) > 1_440:
            raise ValueError("Суммарная длительность занятия не может превышать 1440 минут")
        return self


class Slide(Input):
    title: Title
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=800)]


class SlideDeck(Input):
    slides: Annotated[list[Slide], Field(min_length=1, max_length=15)]


class PreviewRevision(Input):
    title: Title | None = None
    body: Text | None = None
    due_at: AwareDatetime | None = None
    instructions: Text | None = None
    event_date: date | None = None
    rubric: Rubric | None = None
    lesson_plan: LessonPlan | None = None
    slides: list[Slide] | None = Field(default=None, min_length=1, max_length=15)

    @model_validator(mode="after")
    def require_change(self):
        fields = self.model_fields_set
        required_fields = fields.intersection({"title", "body", "instructions", "lesson_plan", "slides"})
        if not fields or any(getattr(self, name) is None for name in required_fields):
            raise ValueError("Введите изменения черновика")
        if len(fields.intersection({"body", "instructions", "lesson_plan", "slides"})) > 1:
            raise ValueError("За один раз можно изменить только один вид содержимого")
        return self


class Draft(Input):
    action: Literal["draft"]
    scope: Scope
    kind: DraftKind
    title: Title
    instructions: Text
    lesson_id: Identifier | None = None
    plan_minutes: PlanMinutes | None = None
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
        if self.plan_minutes is not None and self.kind != "lecture":
            raise ValueError("Длительность относится к плану занятия")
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
