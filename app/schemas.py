from datetime import date, datetime
from typing import List, Literal, Optional, Set

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_serializer,
    model_validator,
)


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


class ImportRequest(BaseModel):
    texts: List[str] = Field(min_length=1, max_length=500)


class ImportResult(BaseModel):
    imported: int
    duplicates: int
    too_long: int
    empty: int


class TaskBulkRequest(BaseModel):
    ids: List[int] = Field(min_length=1, max_length=200)
    action: Literal["complete", "reopen", "dismiss"]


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
    pinned: bool = False
    is_parked: bool = False
    parked_at: Optional[str] = None
    owner_user_id: Optional[int] = None
    created_at: str
    updated_at: Optional[str]
    match_reasons: Optional[List[str]] = None
    outdated: Optional[dict] = None
    capture_meta: Optional[dict] = None
    content_hash: Optional[str] = None
    allow_duplicate: Optional[int] = 0
    updates: Optional[List["ItemUpdate"]] = None

    @model_serializer(mode="wrap")
    def _hide_unset_extras(self, handler):
        # Only search results carry a reason, only cancelled plans carry "outdated", and only
        # PDFs and images carry capture details; every other response keeps its original shape.
        data = handler(self)
        for key in ("match_reasons", "outdated", "capture_meta"):
            if data.get(key) is None:
                data.pop(key, None)
        if not data.get("is_parked"):
            data.pop("is_parked", None)
            data.pop("parked_at", None)
        if not data.get("updates"):
            data.pop("updates", None)
        return data


class ItemUpdate(BaseModel):
    id: int
    item_id: int
    owner_user_id: Optional[int] = None
    content: str
    update_type: str = "update"
    created_at: str
    updated_at: Optional[str] = None


class ItemUpdateCreate(BaseModel):
    content: str = Field(min_length=1, max_length=10000)
    update_type: str = "update"


class ItemUpdateUpdate(BaseModel):
    content: str = Field(min_length=1, max_length=10000)
    update_type: Optional[str] = None


class CaptureAnalysisRequest(BaseModel):
    text: str = Field(min_length=1, max_length=10000)


class CaptureAnalysisResponse(BaseModel):
    decision: str
    confidence: float
    is_invalid_date: bool = False
    date_error_message: Optional[str] = None
    extracted_date: Optional[str] = None
    suggested_parent_id: Optional[int] = None
    suggested_parent_title: Optional[str] = None
    suggested_parent_snippet: Optional[str] = None
    candidate_items: Optional[List[dict]] = None
    warning: Optional[str] = None
    explanation: Optional[str] = None


class UrlItemCreate(BaseModel):
    url: str = Field(min_length=8, max_length=2000)


class ExtractedTextUpdate(BaseModel):
    extracted_text: str = Field(min_length=0, max_length=20000)


Priority = Literal["High", "Medium", "Low"]
AnalysisMode = Literal[
    "openai",
    "gemini",
    "claude",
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
    saved_check: Optional[dict] = None


TaskStatus = Literal["open", "completed", "dismissed", "proposed", "declined"]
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
    timing_anchor: Optional[str] = None
    timing_timezone: Optional[str] = None
    snoozed_until: Optional[str] = None
    reminder_at: Optional[str] = None
    status: TaskStatus
    source_item_ids: List[int]
    sources: List[dict] = []
    created_at: str
    updated_at: str


class TaskTimingConfirm(BaseModel):
    timing_text: Optional[str] = Field(default=None, max_length=200)


class FocusSessionStart(BaseModel):
    duration_seconds: int = Field(ge=60, le=3600)
    task_id: Optional[int] = Field(default=None, gt=0)


def _require_iso_moment(value: str) -> str:
    """Accept an ISO date or date-time; anything else would break the attention board later."""
    cleaned = value.strip()
    try:
        datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Use an ISO date such as 2030-01-31 or 2030-01-31T09:30:00") from exc
    return cleaned


class TaskSnoozeRequest(BaseModel):
    until: str = Field(min_length=8, max_length=32)

    _check_until = field_validator("until")(_require_iso_moment)


class TaskReminderRequest(BaseModel):
    reminder_at: str = Field(min_length=8, max_length=32)

    _check_reminder = field_validator("reminder_at")(_require_iso_moment)


def _require_iso_day(value: Optional[str]) -> Optional[str]:
    if value is None or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip()[:10]).isoformat()
    except ValueError as exc:
        raise ValueError("Use a date such as 2030-01-31") from exc


class CaptureTaskRequest(BaseModel):
    """A task set up while saving a capture: what, how important, when due, when to remind."""

    text: Optional[str] = Field(default=None, max_length=200)
    priority: Priority = "Medium"
    due_on: Optional[str] = Field(default=None, max_length=32)
    reminder_at: Optional[str] = Field(default=None, max_length=32)

    _check_due = field_validator("due_on")(_require_iso_day)

    @field_validator("reminder_at")
    @classmethod
    def _check_reminder(cls, value: Optional[str]) -> Optional[str]:
        return _require_iso_moment(value) if value and value.strip() else None


class ProposalDecision(BaseModel):
    task_ids: List[int] = Field(min_length=1, max_length=50)


class ChatCreate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)


class ChatMessageIn(BaseModel):
    """One message to keep in a chat: the person's words, or the reply exactly as it was shown."""

    role: Literal["user", "assistant"]
    text: str = Field(min_length=1, max_length=4000)
    data: Optional[dict] = None


class ChatRename(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class ChatOutcome(BaseModel):
    outcome: str = Field(min_length=1, max_length=400)


class AlertsRead(BaseModel):
    """Mark notifications as read: these keys, or everything shown right now."""

    keys: List[str] = Field(default_factory=list, max_length=100)
    all: bool = False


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
    is_custom: bool = False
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


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    item_type: Optional[str] = Field(default=None, max_length=100)
    item_id: Optional[int] = None


class AskCitation(BaseModel):
    id: str
    item_id: int
    item_type: str
    title: str
    excerpt: str
    source_kind: str
    preview_url: Optional[str] = None
    created_at: Optional[str] = None
    page: Optional[int] = None
    score: float


class AskResponse(BaseModel):
    question: str
    answer: str
    confidence: Literal["high", "medium", "insufficient"]
    citations: List[AskCitation]
    answer_kind: Literal["grounded_summary", "model_generated"]
    mode: Literal["llm_grounded", "extractive_fallback"] = "extractive_fallback"
    time_window: Optional[dict] = None
    scoped_item_id: Optional[int] = None
    safety_notice: Optional[str] = None
    outdated_notice: Optional[str] = None


# ---- Assistant ---------------------------------------------------------------------------------

class AssistantTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    text: str = Field(max_length=600)
    ref: Optional[dict] = None

    @field_validator("ref")
    @classmethod
    def _ref_is_a_task_id(cls, value):
        if value is None:
            return None
        task_id = value.get("task_id")
        if set(value) != {"task_id"} or not isinstance(task_id, int):
            raise ValueError("ref may only hold a task_id")
        return value


class AssistantRequest(BaseModel):
    message: str = Field(min_length=2, max_length=500)
    history: List[AssistantTurn] = Field(default_factory=list, max_length=12)


class CopilotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=2, max_length=500)
    history: List[AssistantTurn] = Field(default_factory=list, max_length=12)
    tz: Optional[str] = Field(default=None, max_length=64, pattern=r"^[A-Za-z_]+(?:/[A-Za-z0-9_+-]+){0,2}$")
    request_id: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9_-]{8,64}$")


class CopilotUndo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: List[int] = Field(default_factory=list, max_length=5)
    tasks: List[int] = Field(default_factory=list, max_length=5)


ProposalType = Literal["create_task", "task_from_note", "reschedule", "complete", "save_preference", "save_note", "ack"]


class AssistantProposal(BaseModel):
    """What the person is confirming. Only these fields are ever read; nothing else is trusted."""

    model_config = ConfigDict(extra="ignore")

    type: ProposalType
    text: Optional[str] = Field(default=None, max_length=500)
    priority: Optional[Priority] = None
    timing_text: Optional[str] = Field(default=None, max_length=200)
    source_text: Optional[str] = Field(default=None, max_length=500)
    idempotency_key: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9_-]{8,64}$")
    task_id: Optional[int] = None
    item_id: Optional[int] = None
    due_on: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    # A new task may carry the reminder the person picked on the suggestion card.
    reminder_at: Optional[str] = Field(default=None, max_length=32)

    @field_validator("reminder_at")
    @classmethod
    def _check_reminder(cls, value: Optional[str]) -> Optional[str]:
        return _require_iso_moment(value) if value and value.strip() else None
    # Chat may only remember things about you, never change app settings (AI, notifications).
    key: Optional[str] = Field(default=None, max_length=80, pattern=r"^(daily_plan_max|note:[a-z0-9]{1,40})$")
    value: Optional[str] = Field(default=None, max_length=200)
    label: Optional[str] = Field(default=None, max_length=160)

    @model_validator(mode="after")
    def _needs_its_fields(self):
        need = {
            "create_task": ("text", "idempotency_key"),
            "task_from_note": ("item_id", "text"),
            "reschedule": ("task_id", "timing_text"),
            "complete": ("task_id",),
            "save_preference": ("key", "value", "label"),
            "save_note": ("text",),
            "ack": (),
        }[self.type]
        missing = [name for name in need if getattr(self, name) in (None, "")]
        if missing:
            raise ValueError(f"{self.type} needs: {', '.join(missing)}")
        return self


class AssistantConfirm(BaseModel):
    proposal: AssistantProposal


class PreferenceOut(BaseModel):
    key: str
    value: str
    label: str
    source: str
    updated_at: str


class PreferenceUpdate(BaseModel):
    value: str = Field(min_length=1, max_length=200)
    label: str = Field(min_length=1, max_length=120)


_HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"


class DisplayNameUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=60)

    @field_validator("display_name")
    @classmethod
    def _tidy(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("A name can't be empty.")
        return value


class WritingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suggest: Optional[bool] = None
    autocorrect: Optional[bool] = None
    keep: Optional[str] = Field(default=None, min_length=1, max_length=40, pattern=r"^[A-Za-z][A-Za-z']*$")
    clear_kept: bool = False


class NotificationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    heads_up: Optional[bool] = None
    heads_up_max: Optional[int] = Field(default=None, ge=1, le=10)
    quiet_start: Optional[str] = Field(default=None, pattern=_HHMM)
    quiet_end: Optional[str] = Field(default=None, pattern=_HHMM)
    browser: Optional[bool] = None
    email: Optional[bool] = None
    clear_quiet_hours: bool = False


class PrivacyUpdate(BaseModel):
    ai_enabled: bool


class GeminiConnectRequest(BaseModel):
    api_key: SecretStr
    model: Optional[str] = Field(default=None, min_length=1, max_length=128)


class GeminiModelUpdate(BaseModel):
    model: str = Field(min_length=1, max_length=128)

