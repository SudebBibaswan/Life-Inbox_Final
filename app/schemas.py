from datetime import date, datetime
from typing import List, Literal, Optional, Set

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


class AssistantMessageCreate(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    intent: Literal["capture", "ask", "command"] = "capture"
    request_key: str = Field(min_length=8, max_length=80)
    commitment_id: Optional[int] = None
    capture_category: Optional[Literal["work", "study", "personal", "ideas", "admin"]] = None

    @field_validator("text")
    @classmethod
    def clean_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Please enter a message")
        return value.strip()


class CommitmentUpdate(BaseModel):
    expected_version: Optional[str] = Field(default=None, max_length=80)
    title: str = Field(min_length=1, max_length=500)
    context: str = Field(default="", max_length=120)
    kind: Literal["commitment", "waiting", "follow_up"]
    status: Literal["proposed", "open", "completed", "cancelled"]
    due_on: Optional[date] = None
    dependency: Optional[str] = Field(default=None, max_length=700)

    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Please enter a commitment")
        return value.strip()


class AssistantAISettings(BaseModel):
    provider: Literal["openai", "gemini"] = "openai"
    api_key: str = Field(min_length=15, max_length=300)
    model: str = Field(default="gpt-5-mini", min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9._-]+$")
    consent: bool

    @model_validator(mode="before")
    @classmethod
    def default_provider_model(cls, value):
        if isinstance(value, dict) and value.get("provider") == "gemini" and "model" not in value:
            value = {**value, "model": "gemini-3.5-flash-lite"}
        return value

    @field_validator("api_key", "model", mode="before")
    @classmethod
    def strip_ai_settings(cls, value):
        if isinstance(value, str):
            value = value.strip()
            if any(character.isspace() or ord(character) < 32 for character in value):
                raise ValueError("Key and model must not contain whitespace or control characters.")
        return value


class AssistantDraftRequest(BaseModel):
    instruction: str = Field(default="Write a short, polite follow-up.", min_length=1, max_length=500)
    previous_draft: str = Field(default="", max_length=3000)


class EmailAlertsSetup(BaseModel):
    address: str = Field(min_length=6, max_length=200, pattern=r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")
    provider: Literal["gmail", "brevo"] = "gmail"
    app_password: str = Field(default="", max_length=80)
    timezone_name: str = Field(default="UTC", min_length=1, max_length=80)
    daily_hour: int = Field(default=9, ge=8, le=19)
    include_titles: bool = False
    consent: bool


class EmailAlertTestRequest(BaseModel):
    request_key: str = Field(min_length=8, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")
    confirm: bool


class PasswordAccountRequest(BaseModel):
    email: str = Field(min_length=5, max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=12, max_length=128)
    display_name: str = Field(default="", max_length=80)


class NoteText(BaseModel):
    text: str = Field(min_length=1, max_length=2000)

    @field_validator("text")
    @classmethod
    def reject_whitespace_only_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Note text must contain non-whitespace characters")
        return value


class NoteCreate(NoteText):
    pass


class NoteUpdate(NoteText):
    pass


class Note(BaseModel):
    id: int
    text: str
    created_at: str
    updated_at: Optional[str] = None


class InboxItemText(BaseModel):
    raw_text: str = Field(min_length=1, max_length=2000)

    @field_validator("raw_text")
    @classmethod
    def reject_whitespace_only_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Item text must contain non-whitespace characters")
        return value


class InboxItemCreate(InboxItemText):
    pass


class InboxItemUpdate(InboxItemText):
    pass


class InboxItem(BaseModel):
    id: int
    item_type: str
    title: Optional[str]
    raw_text: Optional[str]
    source_url: Optional[str]
    original_filename: Optional[str]
    mime_type: Optional[str]
    processing_status: str
    error_message: Optional[str] = None
    storage_path: Optional[str] = None
    extracted_text: Optional[str] = None
    ai_description: Optional[str] = None
    owner_user_id: Optional[int] = None
    created_at: str
    updated_at: Optional[str]


class UrlItemCreate(BaseModel):
    url: str = Field(min_length=8, max_length=2000)


class ExtractedTextUpdate(BaseModel):
    extracted_text: str = Field(min_length=0, max_length=20000)


Priority = Literal["High", "Medium", "Low"]
AnalysisMode = Literal[
    "openai",
    "gemini",
    "fallback_no_api_call",
    "fallback_after_api_error",
    "empty_inbox",
]


class StrictAnalysisModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AnalysisNote(StrictAnalysisModel):
    id: int
    title: str = Field(min_length=1)
    priority: Priority
    tags: List[str] = Field(default_factory=list)
    rationale: Optional[str] = None


class AnalysisBucket(StrictAnalysisModel):
    name: str = Field(min_length=1)
    notes: List[AnalysisNote]


class AnalysisTodo(StrictAnalysisModel):
    task: str = Field(min_length=1)
    priority: Priority
    source_note_ids: List[int] = Field(min_length=1)
    when: Optional[str] = None


class AnalysisPriorityItem(StrictAnalysisModel):
    id: int
    title: str = Field(min_length=1)


class AnalysisPriorityView(StrictAnalysisModel):
    High: List[AnalysisPriorityItem]
    Medium: List[AnalysisPriorityItem]
    Low: List[AnalysisPriorityItem]


class AnalysisResult(StrictAnalysisModel):
    buckets: List[AnalysisBucket]
    todos: List[AnalysisTodo]
    priority_view: AnalysisPriorityView
    mode: AnalysisMode

    @model_validator(mode="after")
    def validate_consistent_item_views(self):
        bucket_ids = [
            note.id
            for bucket in self.buckets
            for note in bucket.notes
        ]
        priority_ids = [
            item.id
            for level in ("High", "Medium", "Low")
            for item in getattr(self.priority_view, level)
        ]
        if len(bucket_ids) != len(set(bucket_ids)):
            raise ValueError("Each item must appear in exactly one bucket")
        if len(priority_ids) != len(set(priority_ids)):
            raise ValueError(
                "Each item must appear once in the priority view"
            )
        if set(bucket_ids) != set(priority_ids):
            raise ValueError(
                "Bucket and priority views must contain the same items"
            )
        return self

    def validate_for_item_ids(self, expected_ids: Set[int]) -> None:
        bucket_ids = {
            note.id
            for bucket in self.buckets
            for note in bucket.notes
        }
        if bucket_ids != expected_ids:
            raise ValueError(
                "Analysis item IDs must match the current inbox"
            )
        todo_source_ids = {
            item_id
            for todo in self.todos
            for item_id in todo.source_note_ids
        }
        if not todo_source_ids <= expected_ids:
            raise ValueError("ToDos reference unknown inbox items")


class PersistedAnalysis(AnalysisResult):
    analysis_run_id: int
    generated_at: str
    is_stale: bool = False
    inbox_fingerprint: Optional[str] = None


TaskStatus = Literal["open", "completed", "dismissed"]
TaskListStatus = Literal["open", "completed", "dismissed", "all"]


class Task(BaseModel):
    id: int
    text: str
    priority: Priority
    timing_text: Optional[str]
    ai_timing_text: Optional[str] = None
    timing_confirmed: bool = False
    due_on: Optional[str] = None
    due_confidence: Optional[str] = None
    snoozed_until: Optional[str] = None
    reminder_at: Optional[str] = None
    status: TaskStatus
    source_item_ids: List[int]
    created_at: str
    updated_at: str


class TaskTimingConfirm(BaseModel):
    timing_text: Optional[str] = Field(default=None, max_length=200)


class TaskSnoozeRequest(BaseModel):
    until: str = Field(min_length=8, max_length=32)


class TaskReminderRequest(BaseModel):
    reminder_at: str = Field(min_length=8, max_length=32)

    @field_validator("reminder_at")
    @classmethod
    def valid_reminder_time(cls, value):
        from datetime import date, datetime, timezone
        if len(value) == 10:
            date.fromisoformat(value)  # Preserve existing date-only in-app reminders.
        else:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError("Include a timezone offset with the reminder time")
            return parsed.astimezone(timezone.utc).isoformat()
        return value


class CalendarPreviewRequest(BaseModel):
    task_id: int
    title: Optional[str] = Field(default=None, max_length=200)
    start_date: Optional[str] = Field(default=None, max_length=32)
    description: Optional[str] = Field(default=None, max_length=2000)


class CalendarConfirmRequest(BaseModel):
    draft_id: str = Field(min_length=4, max_length=80)


class TopicCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: Optional[str] = Field(default=None, max_length=400)


class TopicUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    description: Optional[str] = Field(default=None, max_length=400)
    archived: Optional[bool] = None


class Topic(BaseModel):
    id: int
    name: str
    description: Optional[str]
    archived: bool
    item_count: int = 0
    created_at: str
    updated_at: str


class InsightOverrideUpdate(BaseModel):
    user_title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    user_topic_id: Optional[int] = None
    user_priority: Optional[Priority] = None
    user_tags: Optional[List[str]] = None
    clear_overrides: bool = False
    needs_review: Optional[bool] = None


class ItemInsight(BaseModel):
    item_id: int
    analysis_run_id: int
    category: str
    concise_title: str
    priority: Priority
    topic_id: Optional[int]
    tags: List[str]
    rationale: Optional[str]
    user_title: Optional[str]
    user_topic_id: Optional[int]
    user_priority: Optional[Priority]
    user_tags: Optional[List[str]]
    effective_title: str
    effective_priority: Priority
    effective_topic_id: Optional[int]
    effective_tags: List[str]
    needs_review: bool
    updated_at: str
    has_user_overrides: bool


class ItemRelation(BaseModel):
    id: int
    item_id_a: int
    item_id_b: int
    relation_type: str
    score: float
    dismissed: bool
    created_at: str


class SearchHit(BaseModel):
    item_id: int
    item_type: str
    title: str
    excerpt: str
    source_kind: str
    preview_url: Optional[str] = None
    score: float
    keyword_score: float
    semantic_score: float
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    item_type: Optional[str] = Field(default=None, max_length=100)


class AskCitation(BaseModel):
    id: str
    item_id: int
    item_type: str
    title: str
    excerpt: str
    source_kind: str
    preview_url: Optional[str] = None
    score: float


class AskResponse(BaseModel):
    question: str
    answer: str
    confidence: Literal["high", "medium", "insufficient"]
    citations: List[AskCitation]
    answer_kind: Literal["grounded_summary", "model_generated"]
    mode: Literal["llm_grounded", "extractive_fallback"] = "extractive_fallback"


class DayPlanRequest(BaseModel):
    day: date
    start_time: str = Field(pattern=r"^\d{2}:\d{2}$")
    timezone_name: str = Field(min_length=1, max_length=80)
    available_minutes: int = Field(ge=10, le=180)
    energy: Literal["low", "steady", "high"] = "steady"
    context: str = Field(default="", max_length=700)


class WorkBlockInput(BaseModel):
    commitment_id: int = Field(gt=0)
    starts_at: datetime
    minutes: int = Field(ge=5, le=90)
    first_step: str = Field(min_length=1, max_length=500)
    email_reminder: bool = False
    resource_url: str = Field(default="", max_length=2000)


class DayPlanConfirm(BaseModel):
    window_start: datetime
    timezone_name: str = Field(min_length=1, max_length=80)
    available_minutes: int = Field(ge=10, le=180)
    blocks: List[WorkBlockInput] = Field(min_length=1, max_length=3)


class WorkProgressInput(BaseModel):
    stopped_after: str = Field(default="", max_length=1000)
    next_step: str = Field(default="", max_length=500)
    resource_url: str = Field(default="", max_length=2000)


class WorkSessionChange(BaseModel):
    action: Literal["start", "pause", "done", "move", "skip"]
    expected_version: str = Field(min_length=1, max_length=80)
    progress: Optional[WorkProgressInput] = None
    starts_at: Optional[datetime] = None
    minutes: Optional[int] = Field(default=None, ge=5, le=90)


class PlanStepSuggestion(BaseModel):
    commitment_id: int
    steps: List[str] = Field(min_length=1, max_length=3)


class DayPlanSuggestions(BaseModel):
    suggestions: List[PlanStepSuggestion] = Field(max_length=10)


NoteCategory = Literal["work", "study", "personal", "ideas", "admin"]


class PersonalPreferences(BaseModel):
    default_minutes: int = Field(default=30, ge=10, le=180)
    default_energy: Literal["low", "steady", "high"] = "steady"
    writing_style: Literal["plain", "concise", "warm"] = "plain"
    priority_note: str = Field(default="", max_length=500)
    learn_categories: bool = True
    display_timezone: Optional[str] = Field(default=None, max_length=80)

    @field_validator("display_timezone")
    @classmethod
    def valid_display_timezone(cls, value):
        if not value:
            return None
        from zoneinfo import ZoneInfo
        try:
            ZoneInfo(value)
        except Exception:
            raise ValueError("Choose a valid IANA timezone") from None
        return value


class WritingCheck(BaseModel):
    text: str = Field(min_length=3, max_length=2000)
    live: bool = False
    consent: bool = False


class WritingIssue(BaseModel):
    original: str = Field(min_length=1, max_length=150)
    replacement: str = Field(max_length=200)
    explanation: str = Field(min_length=1, max_length=200)


class WritingResult(BaseModel):
    issues: List[WritingIssue] = Field(max_length=5)
    continuation: str = Field(max_length=180)
    category: NoteCategory
    question: str = Field(max_length=200)
    rewrite: str = Field(default="", max_length=2000)


class NoteCategoryChoice(BaseModel):
    category: NoteCategory
