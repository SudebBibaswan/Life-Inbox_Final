"""Life Inbox modular service layer."""

from app.services.idempotency import IdempotencyService, IdempotencyConflictError
from app.services.jobs import (
    JobService,
    BackgroundJobWorker,
    register_job_handler,
    JOB_STATUS_PENDING,
    JOB_STATUS_PROCESSING,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_FAILED,
    JOB_STATUS_DEAD_LETTER,
)
from app.services.verification import VerificationService, VerificationError
from app.services.ai_service import AIService
from app.services.search import HybridSearchService
from app.services.observability import (
    set_request_id,
    get_request_id,
    log_structured,
    check_system_health,
)
from app.services.duplicate import (
    DuplicateDetectionService,
    compute_normalized_hash,
    calculate_jaccard_similarity,
)
from app.services.facts import PersonalFactService
from app.services.citations import CitationValidationService
from app.services.approvals import ActionApprovalService
from app.services.injection import PromptInjectionService
from app.services.date_validation import DateValidationService
from app.services.intelligent_capture import IntelligentCaptureService

__all__ = [
    "DateValidationService",
    "IntelligentCaptureService",
    "IdempotencyService",
    "IdempotencyConflictError",
    "JobService",
    "BackgroundJobWorker",
    "register_job_handler",
    "JOB_STATUS_PENDING",
    "JOB_STATUS_PROCESSING",
    "JOB_STATUS_COMPLETED",
    "JOB_STATUS_FAILED",
    "JOB_STATUS_DEAD_LETTER",
    "VerificationService",
    "VerificationError",
    "AIService",
    "HybridSearchService",
    "set_request_id",
    "get_request_id",
    "log_structured",
    "check_system_health",
    "DuplicateDetectionService",
    "compute_normalized_hash",
    "calculate_jaccard_similarity",
    "PersonalFactService",
    "CitationValidationService",
    "ActionApprovalService",
    "PromptInjectionService",
]
