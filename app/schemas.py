import re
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


# Semantic meanings are distinct from processing state. A capture may carry one
# primary meaning and several supported secondary meanings.
CaptureType = Literal["THOUGHT", "IDEA", "GOAL", "TASK", "COMMITMENT", "DECISION",
    "OBSERVATION", "BLOCKER", "INFORMATION", "MEETING_NOTE", "QUESTION", "ASPIRATION", "REFERENCE",
    "PROJECT_UPDATE", "COMPLETED_ACTION", "FOLLOW_UP", "DEPENDENCY", "PREFERENCE", "EVENT", "REMINDER",
    "GENERAL_NOTE", "OTHER"]


class ClassificationEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str = Field(min_length=1, max_length=300)
    supports: CaptureType


class CaptureClassificationOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    primary_type: CaptureType
    secondary_types: List[CaptureType] = Field(max_length=4)
    intent_summary: str = Field(min_length=1, max_length=300)
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)
    requires_action: bool
    requires_follow_up: bool
    has_deadline: bool
    reminder_intent: bool
    explanation: str = Field(min_length=1, max_length=240)
    evidence: List[ClassificationEvidence] = Field(max_length=8)

    @model_validator(mode="after")
    def distinct_types(self):
        if self.primary_type in self.secondary_types or len(set(self.secondary_types)) != len(self.secondary_types):
            raise ValueError("Intent types must be distinct")
        return self


class ClassificationCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    primary_type: CaptureType
    secondary_types: List[CaptureType] = Field(default_factory=list, max_length=4)
    source_version: str = Field(pattern=r"^[a-f0-9]{64}$")


class ExtractedEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    evidence: str = Field(min_length=1, max_length=1000)
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)
    basis: Literal["explicit", "inferred"] = "explicit"


class ExtractedEntity(ExtractedEvidence):
    name: str = Field(min_length=1, max_length=160)
    role: Literal["mentioned", "responsible", "recipient", "waiting", "collaborator", "decision_maker"] = "mentioned"
    workstream: Optional[str] = Field(default=None, max_length=160)


class ExtractedFact(ExtractedEvidence):
    description: str = Field(min_length=1, max_length=400)
    status: Literal["explicit", "tentative", "suggested", "confirmed", "rejected", "waiting", "unresolved", "completed", "in_progress", "cancelled", "uncertain"] = "explicit"
    responsible_person: Optional[str] = Field(default=None, max_length=160)
    recipient: Optional[str] = Field(default=None, max_length=160)
    deadline: Optional[str] = Field(default=None, max_length=160)
    related_project: Optional[str] = Field(default=None, max_length=160)


class ExtractedDecision(ExtractedEvidence):
    description: str = Field(min_length=1, max_length=400)
    status: Literal["confirmed", "tentative", "suggested", "rejected", "unresolved", "uncertain"]
    reason: Optional[str] = Field(default=None, max_length=400)
    context: Optional[str] = Field(default=None, max_length=160)


class ExtractedDate(ExtractedEvidence):
    original_expression: str = Field(min_length=1, max_length=160)
    kind: Literal["date", "deadline", "event_date", "start_date", "end_date", "time", "time_range", "recurrence"]


class ExtractedQuantity(ExtractedEvidence):
    value: str = Field(min_length=1, max_length=160)
    unit: Optional[str] = Field(default=None, max_length=80)


RelationshipTypeLiteral = Literal[
    "USER_PROMISED_TO_PERSON",
    "PERSON_PROMISED_TO_USER",
    "USER_WAITING_FOR_PERSON",
    "PERSON_WAITING_FOR_USER",
    "PERSON_RESPONSIBLE_FOR_ACTION",
    "USER_ASSIGNED_ACTION_TO_PERSON",
    "USER_NEED_TO_FOLLOW_UP_WITH_PERSON",
    "USER_MET_PERSON",
    "USER_WORKING_ON_PROJECT",
    "PERSON_ASSOCIATED_WITH_PROJECT",
    "USER_COLLABORATING_WITH_PERSON",
    "TASK_BELONGS_TO_PROJECT",
    "TASK_DERIVED_FROM_NOTE",
    "TASK_DEPENDS_ON",
    "TASK_BLOCKED_BY_PERSON",
    "DECISION_BELONGS_TO_PROJECT",
    "DECISION_HAS_REASON",
    "DECISION_REJECTED_ALTERNATIVE",
    "DECISION_MADE_BY_PERSON",
    "USER_ATTENDED_EVENT",
    "PERSON_ATTENDED_EVENT",
    "PERSON_INVITED_USER",
    "USER_ACCEPTED_INVITATION",
    "USER_PROPOSED_EVENT",
    "EVENT_RELATED_TO_PROJECT",
    "NOTE_RELATED_TO_PROJECT",
]
RelationshipStatusLiteral = Literal[
    "ACTIVE",
    "COMPLETED",
    "RESOLVED",
    "SUPERSEDED",
    "CANCELLED",
    "UNCERTAIN",
    "INVALIDATED",
]


class ExtractedRelationship(ExtractedEvidence):
    relation_type: RelationshipTypeLiteral
    source_type: Literal["user", "person", "organisation", "project", "topic", "task", "decision", "event", "action", "note", "resource"]
    source_label: str = Field(min_length=1, max_length=200)
    target_type: Literal["user", "person", "organisation", "project", "topic", "task", "decision", "event", "action", "reason", "alternative", "note", "resource"]
    target_label: str = Field(min_length=1, max_length=240)
    role: Optional[str] = Field(default=None, max_length=120)
    status: Literal["ACTIVE", "COMPLETED", "RESOLVED", "SUPERSEDED", "CANCELLED", "UNCERTAIN"] = "ACTIVE"


class InformationExtractionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    people: List[ExtractedEntity] = Field(default_factory=list, max_length=30)
    organisations: List[ExtractedEntity] = Field(default_factory=list, max_length=20)
    places: List[ExtractedEntity] = Field(default_factory=list, max_length=20)
    projects: List[ExtractedEntity] = Field(default_factory=list, max_length=20)
    products: List[ExtractedEntity] = Field(default_factory=list, max_length=20)
    events: List[ExtractedEntity] = Field(default_factory=list, max_length=20)
    dates: List[ExtractedDate] = Field(default_factory=list, max_length=30)
    actions: List[ExtractedFact] = Field(default_factory=list, max_length=30)
    commitments: List[ExtractedFact] = Field(default_factory=list, max_length=20)
    decisions: List[ExtractedDecision] = Field(default_factory=list, max_length=20)
    reasons: List[ExtractedFact] = Field(default_factory=list, max_length=20)
    alternatives: List[ExtractedFact] = Field(default_factory=list, max_length=20)
    blockers: List[ExtractedFact] = Field(default_factory=list, max_length=20)
    dependencies: List[ExtractedFact] = Field(default_factory=list, max_length=20)
    questions: List[ExtractedFact] = Field(default_factory=list, max_length=20)
    goals: List[ExtractedFact] = Field(default_factory=list, max_length=20)
    pending_responses: List[ExtractedFact] = Field(default_factory=list, max_length=20)
    quantities: List[ExtractedQuantity] = Field(default_factory=list, max_length=20)
    relationships: List[ExtractedRelationship] = Field(default_factory=list, max_length=30)


class CaptureUnderstandingOutput(CaptureClassificationOutput):
    extraction: InformationExtractionOutput


class ExtractionCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    extraction: InformationExtractionOutput


class InformationExtraction(BaseModel):
    source_record_id: int
    source_version: str
    extraction_version: int = 1
    status: Literal["queued", "processing", "ready", "uncertain", "unavailable", "failed"]
    extracted_at: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    is_stale: bool = False
    user_corrected: bool = False
    corrected_at: Optional[str] = None
    error_code: Optional[str] = None
    data: dict = Field(default_factory=dict)


class CaptureClassification(BaseModel):
    status: Literal["queued", "processing", "ready", "uncertain", "unresolved", "unavailable", "failed"]
    primary_type: Optional[CaptureType] = None
    secondary_types: List[CaptureType] = Field(default_factory=list)
    confidence: Optional[float] = None
    intent_summary: Optional[str] = None
    explanation: Optional[str] = None
    requires_action: bool = False
    requires_follow_up: bool = False
    has_deadline: bool = False
    reminder_intent: bool = False
    evidence: List[ClassificationEvidence] = Field(default_factory=list)
    source_version: str
    classification_version: int = 1
    provider: Optional[str] = None
    model: Optional[str] = None
    classified_at: Optional[str] = None
    corrected_at: Optional[str] = None
    is_stale: bool = False
    user_corrected: bool = False
    error_code: Optional[str] = None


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
    classification: Optional[CaptureClassification] = None
    extraction: Optional[InformationExtraction] = None
    relationships: Optional[dict] = None

    @model_serializer(mode="wrap")
    def _hide_unset_extras(self, handler):
        # Only search results carry a reason, only cancelled plans carry "outdated", and only
        # PDFs and images carry capture details; every other response keeps its original shape.
        data = handler(self)
        for key in ("match_reasons", "outdated", "capture_meta", "relationships"):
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
    supersedes_update_id: Optional[int] = None
    metadata: Optional[dict] = None
    created_at: str
    updated_at: Optional[str] = None


class ItemUpdateCreate(BaseModel):
    content: str = Field(min_length=1, max_length=10000)
    update_type: str = "update"
    supersedes_update_id: Optional[int] = None
    metadata: Optional[dict] = None


class ItemUpdateUpdate(BaseModel):
    content: str = Field(min_length=1, max_length=10000)
    update_type: Optional[str] = None
    metadata: Optional[dict] = None


class CaptureAnalysisRequest(BaseModel):
    text: str = Field(min_length=1, max_length=10000)
    exclude_item_id: Optional[int] = None
    include_tasks: bool = True
    use_llm: bool = True
    is_typing: bool = False


class CaptureAnalysisResponse(BaseModel):
    decision: str
    assessment_category: str = "NEW_INFORMATION"
    confidence: float
    confidence_label: str = "medium"
    similarity_score: float = 0.0
    is_invalid_date: bool = False
    date_error_message: Optional[str] = None
    extracted_date: Optional[str] = None
    suggested_parent_id: Optional[int] = None
    suggested_parent_title: Optional[str] = None
    suggested_parent_snippet: Optional[str] = None
    suggested_update_type: Optional[str] = None
    candidate_items: Optional[List[dict]] = None
    candidate_tasks: Optional[List[dict]] = None
    matching_entities: List[str] = Field(default_factory=list)
    matching_dates: List[dict] = Field(default_factory=list)
    matching_activities: List[str] = Field(default_factory=list)
    evidence: List[str] = Field(default_factory=list)
    recommended_action: str = "save_new"
    conflict_details: Optional[dict] = None
    llm_used: bool = False
    llm_provider: Optional[str] = None
    warning: Optional[str] = None
    explanation: Optional[str] = None


class TaskDuplicateCheckRequest(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    due_on: Optional[str] = Field(default=None, max_length=32)
    exclude_task_id: Optional[int] = None


class CaptureSimilarityLLMOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assessment_category: Literal[
        "SEMANTIC_DUPLICATE",
        "EXISTING_INFORMATION_UPDATE",
        "EXISTING_INFORMATION_CORRECTION",
        "CONFLICTING_INFORMATION",
        "RELATED_BUT_DISTINCT",
        "NEW_INFORMATION",
    ]
    target_item_id: Optional[int] = None
    confidence: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    reason: str = Field(min_length=1, max_length=240)
    evidence: List[str] = Field(default_factory=list, max_length=4)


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
    due_end_on: Optional[str] = None
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    category: Optional[str] = None
    description: Optional[str] = None
    status: TaskStatus
    source_item_ids: List[int]
    sources: List[dict] = []
    relationship_context: Optional[dict] = None
    created_at: str
    updated_at: str

    @model_serializer(mode="wrap")
    def _hide_unset_task_extras(self, handler):
        data = handler(self)
        if data.get("relationship_context") is None:
            data.pop("relationship_context", None)
        return data


class RelationshipHistoryEntry(BaseModel):
    id: int
    previous_status: Optional[str] = None
    new_status: str
    reason: str
    triggered_by_item_id: Optional[int] = None
    triggered_by_update_id: Optional[int] = None
    evidence_excerpt: Optional[str] = None
    created_at: str


class SemanticRelationshipOut(BaseModel):
    id: int
    relation_type: str
    source_entity_id: Optional[int] = None
    source_entity_type: str
    source_label: str
    target_entity_id: Optional[int] = None
    target_entity_type: str
    target_label: str
    role: Optional[str] = None
    context_project_entity_id: Optional[int] = None
    context_project_name: Optional[str] = None
    source_item_id: Optional[int] = None
    source_item_title: Optional[str] = None
    source_update_id: Optional[int] = None
    target_item_id: Optional[int] = None
    source_task_id: Optional[int] = None
    target_task_id: Optional[int] = None
    evidence_excerpt: str = ""
    confidence: float
    basis: Literal["explicit", "inferred"] = "explicit"
    extraction_method: str = "rules"
    status: str
    is_stale: bool = False
    user_corrected: bool = False
    user_confirmed: bool = False
    dismissed: bool = False
    superseded_by_id: Optional[int] = None
    resolved_by_item_id: Optional[int] = None
    source_ambiguity: Optional[str] = None
    target_ambiguity: Optional[str] = None
    created_at: str
    updated_at: str
    history: List[RelationshipHistoryEntry] = []


class SemanticRelationshipUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Optional[Literal["ACTIVE", "COMPLETED", "RESOLVED", "SUPERSEDED", "CANCELLED", "UNCERTAIN"]] = None
    user_confirmed: Optional[bool] = None
    relation_type: Optional[RelationshipTypeLiteral] = None
    role: Optional[str] = Field(default=None, max_length=120)
    source_label: Optional[str] = Field(default=None, min_length=1, max_length=200)
    target_label: Optional[str] = Field(default=None, min_length=1, max_length=240)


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


def _blank_to_none(value):
    return None if isinstance(value, str) and not value.strip() else value


def _calendar_day(value: Optional[str]) -> Optional[str]:
    value = _blank_to_none(value)
    if value is None:
        return None
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        raise ValueError("Use a date such as 2030-01-31")
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError as exc:
        raise ValueError("That is not a real calendar date") from exc


def _calendar_time(value: Optional[str]) -> Optional[str]:
    value = _blank_to_none(value)
    if value is None:
        return None
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value.strip()):
        raise ValueError("Use a 24-hour time such as 09:30")
    return value.strip()


def _calendar_text(value: Optional[str]) -> Optional[str]:
    value = _blank_to_none(value)
    return value.strip() if isinstance(value, str) else value


def _calendar_title(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("A task needs a title")
    return cleaned


def _calendar_reminder(value: Optional[str]) -> Optional[str]:
    value = _blank_to_none(value)
    return None if value is None else _require_iso_moment(value)


class TaskCreateRequest(BaseModel):
    """A task made from the Calendar (or any form): the same task the Tasks page lists."""

    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=500)
    priority: Priority = "Medium"
    due_on: Optional[str] = None
    due_end_on: Optional[str] = None
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    category: Optional[str] = Field(default=None, max_length=60)
    description: Optional[str] = Field(default=None, max_length=4000)
    reminder_at: Optional[str] = Field(default=None, max_length=32)

    _title = field_validator("text")(_calendar_title)
    _days = field_validator("due_on", "due_end_on")(_calendar_day)
    _times = field_validator("start_time", "end_time")(_calendar_time)
    _texts = field_validator("category", "description")(_calendar_text)
    _remind = field_validator("reminder_at")(_calendar_reminder)

    @model_validator(mode="after")
    def _schedule_makes_sense(self):
        from app.database import _check_schedule

        _check_schedule(self.due_on, self.due_end_on, self.start_time, self.end_time)
        return self


class TaskUpdateRequest(BaseModel):
    """Only the fields that are sent change; sending due_on as null takes the task off the calendar."""

    model_config = ConfigDict(extra="forbid")
    text: Optional[str] = Field(default=None, max_length=500)
    priority: Optional[Priority] = None
    due_on: Optional[str] = None
    due_end_on: Optional[str] = None
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    category: Optional[str] = Field(default=None, max_length=60)
    description: Optional[str] = Field(default=None, max_length=4000)
    reminder_at: Optional[str] = Field(default=None, max_length=32)

    @field_validator("text")
    @classmethod
    def _title(cls, value):
        return None if value is None else _calendar_title(value)

    _days = field_validator("due_on", "due_end_on")(_calendar_day)
    _times = field_validator("start_time", "end_time")(_calendar_time)
    _texts = field_validator("category", "description")(_calendar_text)
    _remind = field_validator("reminder_at")(_calendar_reminder)

    @model_validator(mode="after")
    def _something_to_change(self):
        sent = self.model_fields_set
        if not sent:
            raise ValueError("Nothing to change")
        if ("text" in sent and self.text is None) or ("priority" in sent and self.priority is None):
            raise ValueError("A task needs a title and a priority")
        return self

    def changes(self) -> dict:
        return {name: getattr(self, name) for name in self.model_fields_set}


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
    extraction_links: Optional[dict[str, str]] = None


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
    classification: Optional[CaptureClassification] = None
    extraction: Optional[InformationExtraction] = None


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    item_type: Optional[str] = Field(default=None, max_length=100)
    item_id: Optional[int] = None
    chat_id: Optional[int] = None
    history: Optional[List[dict]] = None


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
    classification: Optional[CaptureClassification] = None
    extraction: Optional[InformationExtraction] = None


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
    engine: Optional[dict] = None
    relationships: List[SemanticRelationshipOut] = []
    saved_places: List[dict] = []
    cache_hit: Optional[bool] = None
    decision_route: Optional[str] = None
    budget_trimmed: Optional[int] = None


class SavedPlaceUpsert(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Optional[str] = Field(default=None, max_length=64)
    project: str = Field(min_length=1, max_length=120)
    current_objective: Optional[str] = Field(default=None, max_length=1000)
    last_completed_step: Optional[str] = Field(default=None, max_length=1000)
    unfinished_work: Optional[str] = Field(default=None, max_length=2000)
    decisions: Optional[str] = Field(default=None, max_length=2000)
    blockers: Optional[str] = Field(default=None, max_length=1000)
    people: List[str] = Field(default_factory=list, max_length=20)
    next_action: Optional[str] = Field(default=None, max_length=1000)
    item_ids: List[int] = Field(default_factory=list, max_length=30)
    task_ids: List[int] = Field(default_factory=list, max_length=30)
    relationships: List[dict] = Field(default_factory=list)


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
    chat_id: Optional[int] = None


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


class AppearanceThemeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    theme: Literal["classic", "cosmic", "cutie"]
    mode: Literal["dark", "light"] = "dark"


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


class AiQuotaPolicyUpdate(BaseModel):
    enabled: bool = True
    daily_call_limit: Optional[int] = Field(default=None, ge=1, le=100000)
    daily_input_token_limit: Optional[int] = Field(default=None, ge=100, le=50000000)
    daily_output_token_limit: Optional[int] = Field(default=None, ge=50, le=20000000)
    monthly_token_limit: Optional[int] = Field(default=None, ge=500, le=500000000)
    monthly_cost_limit_usd: Optional[float] = Field(default=None, ge=0.01, le=10000.0)
    per_feature_limits: Optional[dict[str, int]] = None


class AiBatchCreateRequest(BaseModel):
    batch_type: Literal[
        "batch_classification_extraction",
        "batch_relationship_sync",
        "batch_note_summaries",
        "stale_reprocess",
    ]
    item_ids: Optional[List[int]] = None
    limit: int = Field(default=50, ge=1, le=500)
    skip_unchanged: bool = True

