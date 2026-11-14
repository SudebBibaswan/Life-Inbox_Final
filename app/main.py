import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import List, Literal, Optional

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles

from app.capture.image_extract import process_image_bytes, validate_image_upload
from app.capture.pdf_extract import extract_pdf_text, validate_pdf_upload
from app.capture.storage import (
    read_stored_bytes,
    resolve_storage_path,
    store_audio_bytes,
    store_image_bytes,
    store_pdf_bytes,
    store_thumbnail_bytes,
    thumbnail_relative_path,
)
from app.capture.url_fetch import fetch_url, validate_public_http_url
from app.capture.voice_extract import process_voice_bytes, validate_audio_upload
from app.database import (
    item_day_counts,
    import_text_items,
    clear_task_reminder,
    export_inbox,
    export_markdown,
    keep_item,
    list_dormant_items,
    set_item_pinned,
    set_item_parked,
    list_parked_items,
    parking_overview,
    focus_overview,
    focus_transition,
    set_item_summary,
    suggest_topics,
    weekly_summary,
    add_image_item_to_db,
    add_item_to_db,
    add_note_to_db,
    add_pdf_item_to_db,
    add_url_item_to_db,
    add_voice_item_to_db,
    DuplicateItemError,
    DuplicateTaskError,
    find_item_by_file_sha256,
    find_item_by_normalized_url,
    list_recent_assessments,
    record_capture_assessment,
    set_item_file_sha256,
    complete_image_item_processing,
    complete_pdf_item_processing,
    complete_voice_item_processing,
    complete_analysis_run,
    complete_url_item_processing,
    confirm_task_timing,
    create_topic_in_db,
    delete_item_from_db,
    delete_note_from_db,
    delete_all_tasks_from_db,
    dismiss_relation_in_db,
    fail_analysis_run,
    fail_item_processing,
    get_attention_board,
    get_daily_briefing,
    get_appearance_settings,
    get_item_from_db,
    get_item_insight,
    delete_preference,
    find_calendar_receipt,
    list_preferences,
    get_latest_successful_analysis,
    get_organization_dashboard,
    home_dashboard_summary,
    list_home_heads_up_items,
    list_home_tasks,
    init_db,
    schema_problem,
    OwnerRequiredError,
    require_owner_id,
    list_items_from_db,
    list_writing_texts_from_db,
    list_notes_from_db,
    list_relations_from_db,
    list_tasks_from_db,
    list_calendar_tasks,
    create_scheduled_task,
    update_scheduled_task,
    delete_task_from_db,
    CALENDAR_MAX_DAYS,
    list_topics_from_db,
    mark_item_processing,
    save_calendar_receipt,
    set_task_reminder_in_db,
    create_task_for_item,
    list_task_proposals,
    add_chat_message,
    create_chat,
    delete_chat,
    get_chat,
    list_chats,
    rename_chat,
    set_chat_message_outcome,
    resolve_task_proposals,
    set_task_status,
    set_preference,
    snooze_task_in_db,
    start_analysis_run,
    update_item_extracted_text,
    update_item_in_db,
    update_item_insight_overrides,
    update_note_in_db,
    update_topic_in_db,
)
from app.integrations.calendar import (
    CalendarWriteBlockedError,
    get_calendar_adapter,
    get_draft,
    store_draft,
)
from app.organizer import MIN_SUMMARY_CHARS, analyze_inbox_with_openai, suggest_topics_with_openai, summarize_text, validate_analysis_result
from app.retrieval.ask import build_grounded_answer
from app.retrieval.search import search_passages
from app.demo_workspace import WALKTHROUGH, authorize_demo_user, load as load_demo_workspace, remove as remove_demo_workspace, status as demo_workspace_status
from app.schemas import (
    CaptureClassification,
    ClassificationCorrection,
    InformationExtraction,
    ExtractionCorrection,
    CopilotRequest,
    CopilotUndo,
    GeminiConnectRequest,
    GeminiModelUpdate,
    DisplayNameUpdate,
    NotificationSettings,
    WritingSettings,
    PrivacyUpdate,
    AssistantConfirm,
    AssistantRequest,
    PreferenceOut,
    PreferenceUpdate,
    AppearanceThemeUpdate,
    ImportRequest,
    ImportResult,
    TaskBulkRequest,
    AskRequest,
    AskResponse,
    CalendarConfirmRequest,
    CalendarPreviewRequest,
    ExtractedTextUpdate,
    InboxItem,
    FocusSessionStart,
    InboxItemCreate,
    InboxItemUpdate,
    InsightOverrideUpdate,
    ItemInsight,
    ItemRelation,
    SemanticRelationshipUpdate,
    SavedPlaceUpsert,
    Note,
    NoteCreate,
    NoteUpdate,
    PersistedAnalysis,
    Priority,
    SearchHit,
    Task,
    TaskListStatus,
    TaskReminderRequest,
    TaskCreateRequest,
    TaskUpdateRequest,
    CaptureTaskRequest,
    ProposalDecision,
    AlertsRead,
    ChatCreate,
    ChatMessageIn,
    ChatOutcome,
    ChatRename,
    TaskSnoozeRequest,
    TaskTimingConfirm,
    Topic,
    TopicCreate,
    TopicUpdate,
    UrlItemCreate,
    ItemUpdate,
    ItemUpdateCreate,
    ItemUpdateUpdate,
    AiBatchCreateRequest,
    AiQuotaPolicyUpdate,
    CaptureAnalysisRequest,
    CaptureAnalysisResponse,
    TaskDuplicateCheckRequest,
)


APP_DIR = Path(__file__).resolve().parent
logger = logging.getLogger(__name__)

@asynccontextmanager
async def _lifespan(_app):
    """Start the reminder worker and background job worker with the app and stop them cleanly."""
    from app.reminders import ReminderWorker
    from app.services.jobs import BackgroundJobWorker, register_job_handler

    def _run_ai_analysis_job(payload: dict, owner_user_id: Optional[int]):
        from app.database import set_current_owner_id
        if owner_user_id is not None:
            set_current_owner_id(owner_user_id)
        from app.main import _do_analyze_inbox
        _do_analyze_inbox(only_new=payload.get("only_new", False))

    register_job_handler("ai_analysis", _run_ai_analysis_job)
    from app.services.classification import JOB_TYPE, process as classify_capture
    register_job_handler(JOB_TYPE, classify_capture)
    from app.services.batch_jobs import BATCH_JOB_TYPE, handle_batch_item_job
    register_job_handler(BATCH_JOB_TYPE, handle_batch_item_job)

    from app.engineering import telemetry
    from app import database as db
    collector = telemetry.start(db.engine)

    reminder_worker = ReminderWorker().start()
    job_worker = BackgroundJobWorker().start()
    try:
        yield
    finally:
        telemetry.stop(telemetry._collector)
        job_worker.stop()
        reminder_worker.stop()


app = FastAPI(title="Life Inbox", lifespan=_lifespan)


@app.middleware("http")
async def observability_and_request_id_middleware(request: Request, call_next):
    import time
    import uuid
    from app.services import get_request_id, log_structured, set_request_id

    from app.engineering.telemetry import trace_context
    # Keep the pre-existing caller ID behavior when the console is disabled.
    # With collection enabled, the outer collector generates trusted correlation IDs.
    req_id = (trace_context.get() or {}).get("request_id") or request.headers.get("X-Request-ID") or f"req-{uuid.uuid4().hex[:12]}"
    set_request_id(req_id)
    t0 = time.time()
    try:
        response = await call_next(request)
        duration_ms = round((time.time() - t0) * 1000, 2)
        response.headers["X-Request-ID"] = req_id
        response.headers["X-Response-Time"] = f"{duration_ms}ms"
        if not request.url.path.startswith("/static"):
            log_structured(
                logging.INFO,
                "http_request",
                method=request.method,
                path=getattr(request.scope.get("route"), "path", "unmatched"),
                status=response.status_code,
                duration_ms=duration_ms,
            )
        return response
    except Exception as exc:
        duration_ms = round((time.time() - t0) * 1000, 2)
        log_structured(
            logging.ERROR,
            "http_request_error",
            method=request.method,
            path=getattr(request.scope.get("route"), "path", "unmatched"),
            error=type(exc).__name__,
            duration_ms=duration_ms,
        )
        raise
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")

init_db()
SCHEMA_PROBLEM = schema_problem()
if SCHEMA_PROBLEM:
    logger.error("%s", SCHEMA_PROBLEM)

_OPEN_API_PATHS = ("/api/health", "/api/auth/")


def _is_protected_api_path(path: str) -> bool:
    if not path.startswith("/api/"):
        return False
    return not any(
        path == open_path or path.startswith(open_path)
        for open_path in _OPEN_API_PATHS
    )


def _session_owner_id(request) -> Optional[int]:
    """Owner id from a valid signed session whose user still exists."""
    from app.auth import SESSION_COOKIE, parse_session_token
    from app.database import get_user_by_id

    token = request.cookies.get(SESSION_COOKIE)
    user_id = parse_session_token(token) if token else None
    if user_id is None or get_user_by_id(user_id) is None:
        return None
    return user_id


def _is_local_environment() -> bool:
    from app.config import load_config

    return load_config(strict=False).environment == "local"


@app.exception_handler(OwnerRequiredError)
async def owner_required_handler(request, exc):
    return JSONResponse(status_code=401, content={"detail": "Authentication required."})


@app.middleware("http")
async def bind_owner_from_session(request, call_next):
    from app.database import (
        get_or_create_default_owner_id,
        set_current_owner_id,
    )

    owner_id = _session_owner_id(request)
    if owner_id is None and _is_local_environment():
        # Single-user local mode: anonymous requests act as Local Owner.
        owner_id = get_or_create_default_owner_id()
    if owner_id is None and _is_protected_api_path(request.url.path):
        return JSONResponse(
            status_code=401,
            content={"detail": "Authentication required."},
        )
    set_current_owner_id(owner_id)
    try:
        response = await call_next(request)
    finally:
        set_current_owner_id(None)
    return response


_CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        # The page uses inline onclick/onsubmit handlers, so inline scripts stay allowed.
        "script-src 'self' 'unsafe-inline'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "media-src 'self' blob:",
        "connect-src 'self'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
)


@app.middleware("http")
async def add_security_headers(request, call_next):
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = _CONTENT_SECURITY_POLICY
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Permissions-Policy"] = "camera=(), geolocation=(), microphone=(self)"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    elif request.url.path.startswith("/static/") or request.url.path == "/":
        # Always ask the server whether the file changed (it answers 304 when it did not), so a
        # new release never shows up as old styles with new scripts.
        response.headers["Cache-Control"] = "no-cache"
    if not _is_local_environment():
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


@app.middleware("http")
async def explain_outdated_database(request, call_next):
    """Instead of an opaque 500 on every page, say what to do."""
    global SCHEMA_PROBLEM
    if SCHEMA_PROBLEM:
        # Looked up again while broken, so running the upgrade fixes the app without a restart.
        SCHEMA_PROBLEM = schema_problem()
    if SCHEMA_PROBLEM:
        if request.url.path.startswith("/api/"):
            return JSONResponse(status_code=503, content={"detail": SCHEMA_PROBLEM})
        page = (
            "<!doctype html><meta charset=utf-8><title>Database needs an update</title>"
            "<body style=\"font:16px/1.6 system-ui;max-width:640px;margin:15vh auto;padding:0 20px;"
            "background:#101014;color:#eee\"><h1 style=\"font-weight:600\">Database needs an update</h1>"
            f"<p>{SCHEMA_PROBLEM}</p></body>"
        )
        return HTMLResponse(page, status_code=503)
    return await call_next(request)


def cost_limit(bucket: str):
    def _check() -> None:
        from app.auth import enforce_cost_limit

        enforce_cost_limit(bucket)

    return _check


@app.get("/healthz", include_in_schema=False)
def healthz():
    """Readiness for a load balancer: 200 only when the database answers."""
    from sqlalchemy import text as sa_text

    from app.database import engine

    try:
        with engine.connect() as connection:
            connection.execute(sa_text("SELECT 1"))
    except Exception:
        logger.exception("Readiness check failed")
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return {"status": "ok"}


@app.get("/api/health")
def health():
    from app.config import config_warnings, load_config
    from app.services import check_system_health

    try:
        config = load_config(strict=False)
        deep = check_system_health()
        return {
            "status": "ok" if deep["status"] == "healthy" else deep["status"],
            "environment": config.environment,
            "database": "postgres" if config.is_postgres else "sqlite",
            "database_probe": deep["database"],
            "schema": deep["schema"],
            "background_jobs": deep["background_jobs"],
            "auth_mode": config.auth_mode,
            "dev_login_enabled": config.allow_dev_login,
            "google_login_enabled": config.google_enabled,
            "warnings": config_warnings(config),
            "version": _asset_version(),
        }
    except Exception as exc:
        logger.exception("Health config check failed")
        return {"status": "degraded", "error": str(exc)}


@app.get("/api/auth/me")
def auth_me(request: Request):
    from app.database import get_or_create_default_owner_id, get_user_by_id

    user_id = _session_owner_id(request)
    if user_id is not None:
        from app.engineering.api import permitted
        user = get_user_by_id(user_id)
        return {**user, "engineering_console": permitted(user)}
    if not _is_local_environment():
        raise HTTPException(status_code=401, detail="Authentication required.")
    return get_user_by_id(get_or_create_default_owner_id())


def _demo_user(request: Request) -> dict:
    """Use the same owner resolution as the rest of the app, then enforce demo access."""
    from app.database import get_or_create_default_owner_id, get_user_by_id

    owner_id = _session_owner_id(request)
    if owner_id is None and _is_local_environment():
        owner_id = get_or_create_default_owner_id()
    if owner_id is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    user = get_user_by_id(owner_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return user


@app.get("/api/demo-workspace")
def demo_workspace_state(request: Request):
    user = _demo_user(request)
    authorize_demo_user(user, request)
    return demo_workspace_status(user["id"])


@app.get("/api/demo-workspace/walkthrough")
def demo_workspace_walkthrough(request: Request):
    user = _demo_user(request)
    authorize_demo_user(user, request)
    return {"steps": WALKTHROUGH}


@app.post("/api/demo-workspace/load")
def load_demo_workspace_route(request: Request, size: Literal["full", "lite"] = Query("full")):
    user = _demo_user(request)
    authorize_demo_user(user, request, mutate=True)
    return load_demo_workspace(user["id"], lite=size == "lite")


@app.post("/api/demo-workspace/refresh")
def refresh_demo_workspace_route(request: Request, size: Literal["full", "lite"] = Query("full")):
    user = _demo_user(request)
    authorize_demo_user(user, request, mutate=True)
    return load_demo_workspace(user["id"], refresh=True, lite=size == "lite")


@app.delete("/api/demo-workspace")
def remove_demo_workspace_route(request: Request):
    user = _demo_user(request)
    authorize_demo_user(user, request, mutate=True)
    return remove_demo_workspace(user["id"])


@app.put("/api/auth/me")
def update_me(payload: DisplayNameUpdate, request: Request):
    """Change the name you go by (shown in the Ask greeting)."""
    from app.database import get_or_create_default_owner_id, set_display_name

    user_id = _session_owner_id(request)
    if user_id is None:
        if not _is_local_environment():
            raise HTTPException(status_code=401, detail="Authentication required.")
        user_id = get_or_create_default_owner_id()
    return set_display_name(user_id, payload.display_name)


@app.post("/api/auth/dev-login")
def auth_dev_login(payload: dict, response: Response):
    from app.auth import dev_login_user, set_session_cookie

    email = str(payload.get("email", "")).strip()
    display_name = payload.get("display_name")
    user = dev_login_user(email, display_name=display_name)
    set_session_cookie(response, user["id"])
    return user


@app.post("/api/auth/register")
def auth_register(payload: dict, request: Request, response: Response):
    from app.auth import enforce_auth_rate_limit, note_auth_result, register_user, set_session_cookie

    email = str(payload.get("email", ""))
    enforce_auth_rate_limit(request, email)
    try:
        user = register_user(
            email,
            str(payload.get("password", "")),
            payload.get("display_name") if isinstance(payload.get("display_name"), str) else None,
        )
    except HTTPException:
        note_auth_result(request, email, succeeded=False)
        raise
    note_auth_result(request, email, succeeded=True)
    set_session_cookie(response, user["id"])
    return user


@app.post("/api/auth/login")
def auth_login(payload: dict, request: Request, response: Response):
    from app.auth import enforce_auth_rate_limit, login_user, note_auth_result, set_session_cookie

    email = str(payload.get("email", ""))
    enforce_auth_rate_limit(request, email)
    try:
        user = login_user(email, str(payload.get("password", "")))
    except HTTPException:
        note_auth_result(request, email, succeeded=False)
        raise
    note_auth_result(request, email, succeeded=True)
    set_session_cookie(response, user["id"])
    return user


@app.post("/api/auth/logout")
def auth_logout(response: Response):
    from app.auth import clear_session_cookie

    clear_session_cookie(response)
    return {"status": "logged_out"}


@app.get("/api/auth/google/start")
def auth_google_start(request: Request):
    from app.auth import (
        build_google_login_url,
        enforce_auth_rate_limit,
        google_enabled,
        set_oauth_state_cookie,
    )

    if not google_enabled():
        raise HTTPException(
            status_code=501,
            detail=(
                "Google sign-in is not set up. Set LIFE_INBOX_GOOGLE_CLIENT_ID and "
                "LIFE_INBOX_GOOGLE_CLIENT_SECRET to turn on OAuth."
            ),
        )
    enforce_auth_rate_limit(request, "google")
    url, state = build_google_login_url(request)
    response = RedirectResponse(url, status_code=302)
    set_oauth_state_cookie(response, state)
    return response


@app.get("/api/auth/google/callback")
def auth_google_callback(
    request: Request, code: str = "", state: str = "", error: str = ""
):
    from app.auth import (
        GoogleAuthError,
        clear_oauth_state_cookie,
        fetch_google_profile,
        google_enabled,
        google_redirect_uri,
        login_google_user,
        set_session_cookie,
        state_matches,
    )

    def back(reason: str):
        response = RedirectResponse(f"/?auth_error={reason}", status_code=302)
        clear_oauth_state_cookie(response)
        return response

    if not google_enabled():
        return back("google_off")
    if error:
        return back("google_denied")
    if not code or not state_matches(request, state):
        return back("google_state")
    try:
        profile = fetch_google_profile(code, google_redirect_uri(request))
        user = login_google_user(profile)
    except GoogleAuthError as exc:
        return back(exc.reason)
    response = RedirectResponse("/", status_code=302)
    clear_oauth_state_cookie(response)
    set_session_cookie(response, user["id"])
    return response


def _process_url_item(item_id: int) -> dict:
    mark_item_processing(item_id)
    item = get_item_from_db(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    try:
        fetched = fetch_url(item["source_url"])
        processed = complete_url_item_processing(
            item_id,
            title=fetched["title"],
            raw_text=fetched["raw_text"],
            mime_type=fetched.get("mime_type"),
            final_url=fetched.get("final_url"),
        )
        if processed is None:
            raise HTTPException(status_code=404, detail="Item not found.")
        return processed
    except ValueError as exc:
        failed = fail_item_processing(item_id, str(exc))
        if failed is None:
            raise HTTPException(status_code=404, detail="Item not found.") from exc
        return failed
    except Exception as exc:
        logger.exception("URL processing failed")
        failed = fail_item_processing(
            item_id,
            "Unable to fetch or extract this URL.",
        )
        if failed is None:
            raise HTTPException(status_code=404, detail="Item not found.") from exc
        return failed


def _process_pdf_item(item_id: int) -> dict:
    mark_item_processing(item_id)
    item = get_item_from_db(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    storage_path = item.get("storage_path")
    if not storage_path:
        failed = fail_item_processing(
            item_id,
            "Stored PDF file is missing.",
        )
        if failed is None:
            raise HTTPException(status_code=404, detail="Item not found.")
        return failed
    try:
        data = read_stored_bytes(storage_path)
        extracted = extract_pdf_text(
            data,
            original_filename=item.get("original_filename"),
        )
        processed = complete_pdf_item_processing(
            item_id,
            title=extracted["title"],
            raw_text=extracted["raw_text"],
            extracted_text=extracted["extracted_text"],
            mime_type=extracted.get("mime_type"),
            capture_meta=extracted.get("capture_meta"),
        )
        if processed is None:
            raise HTTPException(status_code=404, detail="Item not found.")
        return processed
    except FileNotFoundError:
        failed = fail_item_processing(
            item_id,
            "Stored PDF file is missing.",
        )
        if failed is None:
            raise HTTPException(status_code=404, detail="Item not found.")
        return failed
    except ValueError as exc:
        failed = fail_item_processing(item_id, str(exc))
        if failed is None:
            raise HTTPException(status_code=404, detail="Item not found.") from exc
        return failed
    except Exception as exc:
        logger.exception("PDF processing failed")
        failed = fail_item_processing(
            item_id,
            "Unable to extract text from this PDF.",
        )
        if failed is None:
            raise HTTPException(status_code=404, detail="Item not found.") from exc
        return failed


def _process_image_item(item_id: int) -> dict:
    mark_item_processing(item_id)
    item = get_item_from_db(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    storage_path = item.get("storage_path")
    if not storage_path:
        failed = fail_item_processing(item_id, "Stored image file is missing.")
        if failed is None:
            raise HTTPException(status_code=404, detail="Item not found.")
        return failed
    try:
        data = read_stored_bytes(storage_path)
        processed_payload = process_image_bytes(
            data,
            original_filename=item.get("original_filename") or "image.png",
            mime_type=item.get("mime_type") or "image/png",
        )
        store_thumbnail_bytes(storage_path, processed_payload["thumbnail_bytes"])
        processed = complete_image_item_processing(
            item_id,
            title=processed_payload["title"],
            raw_text=processed_payload["raw_text"],
            extracted_text=processed_payload["extracted_text"],
            ai_description=processed_payload["ai_description"],
            mime_type=processed_payload.get("mime_type"),
            capture_meta=processed_payload.get("capture_meta"),
        )
        if processed is None:
            raise HTTPException(status_code=404, detail="Item not found.")
        return processed
    except FileNotFoundError:
        failed = fail_item_processing(item_id, "Stored image file is missing.")
        if failed is None:
            raise HTTPException(status_code=404, detail="Item not found.")
        return failed
    except ValueError as exc:
        failed = fail_item_processing(item_id, str(exc))
        if failed is None:
            raise HTTPException(status_code=404, detail="Item not found.") from exc
        return failed
    except Exception as exc:
        logger.exception("Image processing failed")
        failed = fail_item_processing(
            item_id,
            "Unable to process this image.",
        )
        if failed is None:
            raise HTTPException(status_code=404, detail="Item not found.") from exc
        return failed


def _process_voice_item(item_id: int) -> dict:
    mark_item_processing(item_id)
    item = get_item_from_db(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    storage_path = item.get("storage_path")
    if not storage_path:
        failed = fail_item_processing(item_id, "Stored audio file is missing.")
        if failed is None:
            raise HTTPException(status_code=404, detail="Item not found.")
        return failed
    try:
        data = read_stored_bytes(storage_path)
        processed_payload = process_voice_bytes(
            data,
            original_filename=item.get("original_filename") or "voice-note.webm",
            mime_type=item.get("mime_type") or "audio/webm",
        )
        processed = complete_voice_item_processing(
            item_id,
            title=processed_payload["title"],
            raw_text=processed_payload["raw_text"],
            extracted_text=processed_payload["extracted_text"],
            mime_type=processed_payload.get("mime_type"),
        )
        if processed is None:
            raise HTTPException(status_code=404, detail="Item not found.")
        return processed
    except FileNotFoundError:
        failed = fail_item_processing(item_id, "Stored audio file is missing.")
        if failed is None:
            raise HTTPException(status_code=404, detail="Item not found.")
        return failed
    except ValueError as exc:
        failed = fail_item_processing(item_id, str(exc))
        if failed is None:
            raise HTTPException(status_code=404, detail="Item not found.") from exc
        return failed
    except Exception as exc:
        logger.exception("Voice processing failed")
        failed = fail_item_processing(
            item_id,
            "Unable to process this voice note.",
        )
        if failed is None:
            raise HTTPException(status_code=404, detail="Item not found.") from exc
        return failed


@app.post("/api/items")
def create_item(
    payload: InboxItemCreate,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    warn_on_duplicate: bool = Query(False),
    save_anyway: bool = Query(False),
    as_update_to: Optional[int] = Query(None),
    as_correction_to: Optional[int] = Query(None),
    update_type: Optional[str] = Query(None),
):
    from fastapi.params import Header as HeaderParam, Query as QueryParam
    from app.database import add_item_update, get_item_from_db
    from app.services import (
        IdempotencyConflictError,
        IdempotencyService,
        IntelligentCaptureService,
        VerificationService,
    )
    from app.services.duplicate import compute_normalized_hash

    # Unwrap FastAPI Query/Header defaults when invoked directly in unit tests
    real_as_update_to = None if isinstance(as_update_to, (QueryParam, type(Query(None)))) else as_update_to
    real_as_correction_to = None if isinstance(as_correction_to, (QueryParam, type(Query(None)))) else as_correction_to
    real_update_type = None if isinstance(update_type, (QueryParam, type(Query(None)))) else update_type
    real_save_anyway = False if isinstance(save_anyway, (QueryParam, type(Query(False)))) else bool(save_anyway)
    real_warn = False if isinstance(warn_on_duplicate, (QueryParam, type(Query(False)))) else bool(warn_on_duplicate)
    real_key = None if isinstance(idempotency_key, (HeaderParam, type(Header(None)))) else idempotency_key

    owner_id = require_owner_id()

    # Contextual note update or correction (never silently overwrite original note text)
    target_parent_id = real_as_correction_to if real_as_correction_to is not None else real_as_update_to
    if target_parent_id is not None:
        effective_upd_type = real_update_type or ("correction" if real_as_correction_to is not None else "update")
        upd = add_item_update(target_parent_id, payload.raw_text, update_type=effective_upd_type)
        if upd is None:
            raise HTTPException(status_code=404, detail="Target note not found or invalid.")
        record_capture_assessment(
            "EXISTING_INFORMATION_CORRECTION" if real_as_correction_to is not None else "EXISTING_INFORMATION_UPDATE",
            confidence=0.95,
            similarity_score=0.95,
            target_item_id=target_parent_id,
            update_id=upd["id"],
            input_hash=compute_normalized_hash(payload.raw_text) or None,
            chosen_action="apply_correction" if real_as_correction_to is not None else "append_update",
        )
        return get_item_from_db(target_parent_id)

    key = real_key or getattr(payload, "idempotency_key", None)
    req_hash = IdempotencyService.hash_request("POST", "/api/items", payload.model_dump())

    if key:
        try:
            cached = IdempotencyService.get_cached_response(owner_id, key, "/api/items", req_hash)
            if cached:
                return cached[1]
        except IdempotencyConflictError as err:
            raise HTTPException(status_code=422, detail=str(err))

    # Capture Intelligence: Date Validation, Exact/Near/Semantic Duplicates, Updates, Corrections & Conflicts
    analysis = None
    if not real_save_anyway:
        analysis = IntelligentCaptureService.analyze_capture(payload.raw_text, owner_id)
        if analysis.get("is_invalid_date"):
            return JSONResponse(
                status_code=400,
                content={
                    "status": "invalid_date",
                    "decision": "TASK_OR_REMINDER",
                    "message": analysis.get("date_error_message"),
                    "extracted_date": analysis.get("extracted_date"),
                },
            )
        cat = analysis.get("assessment_category") or analysis.get("decision") or "NEW_INFORMATION"
        interactive_categories = {
            "EXACT_DUPLICATE",
            "NEAR_DUPLICATE",
            "SEMANTIC_DUPLICATE",
            "EXISTING_INFORMATION_UPDATE",
            "EXISTING_INFORMATION_CORRECTION",
            "CONFLICTING_INFORMATION",
            "AMBIGUOUS_INTENT",
            "POSSIBLE_TASK_DUPLICATE",
        }
        should_block = (cat == "EXACT_DUPLICATE") or (real_warn and cat in interactive_categories)
        if should_block:
            cand_items = analysis.get("candidate_items") or []
            cand_tasks = analysis.get("candidate_tasks") or []
            cand = cand_items[0] if cand_items else {}
            match_id = analysis.get("matching_item_id") or analysis.get("suggested_parent_id") or cand.get("id")
            match_title = (
                analysis.get("matching_item_title")
                or analysis.get("suggested_parent_title")
                or cand.get("title")
                or cand.get("snippet")
                or (f"Item {match_id}" if match_id else None)
            )
            match_item = analysis.get("matching_item") or cand or None
            dup_type = analysis.get("duplicate_type") or (
                "exact" if cat == "EXACT_DUPLICATE" else ("semantic" if cat == "SEMANTIC_DUPLICATE" else ("near" if cat == "NEAR_DUPLICATE" else cat.lower()))
            )
            msg = (
                analysis.get("warning")
                or analysis.get("explanation")
                or "This capture matches existing information in your Life Inbox."
            )
            record_capture_assessment(
                cat,
                confidence=float(analysis.get("confidence") or 0.0),
                similarity_score=float(analysis.get("similarity_score") or analysis.get("similarity") or 0.0),
                target_item_id=match_id,
                target_task_id=cand_tasks[0].get("id") if cand_tasks else None,
                input_hash=compute_normalized_hash(payload.raw_text) or None,
                details={
                    "evidence": analysis.get("evidence") or [],
                    "matching_entities": analysis.get("matching_entities") or [],
                    "conflict_details": analysis.get("conflict_details"),
                },
                chosen_action="prompted_user",
            )
            return JSONResponse(
                status_code=409,
                content={
                    "status": "duplicate_detected",
                    "assessment_category": cat,
                    "decision": analysis.get("decision") or cat,
                    "duplicate_type": dup_type,
                    "similarity": float(analysis.get("similarity_score") or analysis.get("similarity") or analysis.get("confidence") or 1.0),
                    "confidence": float(analysis.get("confidence") or 1.0),
                    "confidence_label": analysis.get("confidence_label") or "medium",
                    "message": msg,
                    "warning": analysis.get("warning") or msg,
                    "explanation": analysis.get("explanation") or msg,
                    "recommended_action": analysis.get("recommended_action") or "review_duplicate",
                    "suggested_update_type": analysis.get("suggested_update_type"),
                    "conflict_details": analysis.get("conflict_details"),
                    "matching_item_id": match_id,
                    "matching_item_title": match_title,
                    "matching_item": match_item,
                    "candidate_items": cand_items,
                    "candidate_tasks": cand_tasks,
                    "matching_entities": analysis.get("matching_entities") or [],
                    "matching_dates": analysis.get("matching_dates") or [],
                    "matching_activities": analysis.get("matching_activities") or [],
                    "evidence": analysis.get("evidence") or [],
                },
            )

    try:
        item = add_item_to_db(payload.raw_text, allow_duplicate=real_save_anyway)
        VerificationService.verify_item(item["id"], owner_id)
        if analysis is not None:
            cat = analysis.get("assessment_category") or analysis.get("decision") or "NEW_INFORMATION"
            if cat != "NEW_INFORMATION":
                record_capture_assessment(
                    cat,
                    confidence=float(analysis.get("confidence") or 0.0),
                    similarity_score=float(analysis.get("similarity_score") or 0.0),
                    source_item_id=item["id"],
                    target_item_id=analysis.get("suggested_parent_id"),
                    input_hash=compute_normalized_hash(payload.raw_text) or None,
                    chosen_action="saved_as_new",
                )
        elif real_save_anyway:
            record_capture_assessment(
                "SAVE_ANYWAY_OVERRIDE",
                confidence=1.0,
                similarity_score=1.0,
                source_item_id=item["id"],
                input_hash=compute_normalized_hash(payload.raw_text) or None,
                chosen_action="save_anyway",
            )
        if key:
            IdempotencyService.save_response(owner_id, key, "/api/items", req_hash, 200, item)
        return item
    except DuplicateItemError as exc:
        return JSONResponse(
            status_code=409,
            content={
                "status": "duplicate_detected",
                "assessment_category": exc.assessment_category,
                "decision": exc.assessment_category,
                "duplicate_type": exc.duplicate_type,
                "similarity": exc.similarity,
                "message": str(exc),
                "warning": str(exc),
                "explanation": exc.explanation,
                "matching_item_id": exc.existing_item.get("id"),
                "matching_item_title": exc.existing_item.get("title") or f"Item {exc.existing_item.get('id')}",
                "matching_item": exc.existing_item,
                "candidate_items": exc.candidate_items,
                "matching_entities": exc.matching_entities,
            },
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Failed to save inbox item")
        raise HTTPException(
            status_code=500,
            detail="Unable to save item. Please try again.",
        ) from exc


@app.post("/api/items/url", response_model=InboxItem, dependencies=[Depends(cost_limit("url"))])
def create_url_item(
    payload: UrlItemCreate,
    warn_on_duplicate: bool = Query(False),
    save_anyway: bool = Query(False),
):
    from fastapi.params import Query as QueryParam

    real_warn = False if isinstance(warn_on_duplicate, (QueryParam, type(Query(False)))) else bool(warn_on_duplicate)
    real_save_anyway = False if isinstance(save_anyway, (QueryParam, type(Query(False)))) else bool(save_anyway)
    try:
        url = validate_public_http_url(payload.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if real_warn and not real_save_anyway:
        dup_item = find_item_by_normalized_url(url)
        if dup_item is not None:
            record_capture_assessment(
                "EXACT_DUPLICATE",
                confidence=1.0,
                similarity_score=1.0,
                target_item_id=dup_item["id"],
                chosen_action="prompted_user",
            )
            return JSONResponse(
                status_code=409,
                content={
                    "status": "duplicate_detected",
                    "assessment_category": "EXACT_DUPLICATE",
                    "decision": "EXACT_DUPLICATE",
                    "duplicate_type": "exact",
                    "similarity": 1.0,
                    "confidence": 1.0,
                    "confidence_label": "high",
                    "message": "This URL has already been saved to your Life Inbox.",
                    "warning": "This URL has already been saved to your Life Inbox.",
                    "explanation": "Matches an existing saved URL (ignoring tracking query parameters).",
                    "recommended_action": "review_duplicate",
                    "matching_item_id": dup_item["id"],
                    "matching_item_title": dup_item.get("title") or dup_item.get("source_url"),
                    "matching_item": dup_item,
                    "candidate_items": [dup_item],
                },
            )

    try:
        item = add_url_item_to_db(url)
    except Exception as exc:
        logger.exception("Failed to save URL item")
        raise HTTPException(
            status_code=500,
            detail="Unable to save URL. Please try again.",
        ) from exc

    return _process_url_item(item["id"])


@app.post("/api/items/pdf", response_model=InboxItem, dependencies=[Depends(cost_limit("upload"))])
async def create_pdf_item(
    file: UploadFile = File(...),
    warn_on_duplicate: bool = Query(False),
    save_anyway: bool = Query(False),
):
    from fastapi.params import Query as QueryParam
    from app.services.duplicate import compute_file_sha256

    real_warn = False if isinstance(warn_on_duplicate, (QueryParam, type(Query(False)))) else bool(warn_on_duplicate)
    real_save_anyway = False if isinstance(save_anyway, (QueryParam, type(Query(False)))) else bool(save_anyway)
    data = await file.read()
    try:
        safe_filename = validate_pdf_upload(
            file.filename or "document.pdf",
            file.content_type,
            data,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    file_sha = compute_file_sha256(data)
    if real_warn and not real_save_anyway:
        dup_item = find_item_by_file_sha256(file_sha)
        if dup_item is not None:
            record_capture_assessment(
                "EXACT_DUPLICATE",
                confidence=1.0,
                similarity_score=1.0,
                target_item_id=dup_item["id"],
                input_hash=file_sha,
                chosen_action="prompted_user",
            )
            return JSONResponse(
                status_code=409,
                content={
                    "status": "duplicate_detected",
                    "assessment_category": "EXACT_DUPLICATE",
                    "decision": "EXACT_DUPLICATE",
                    "duplicate_type": "exact",
                    "similarity": 1.0,
                    "confidence": 1.0,
                    "confidence_label": "high",
                    "message": "This PDF file was already uploaded to your Life Inbox.",
                    "warning": "This PDF file was already uploaded to your Life Inbox.",
                    "explanation": "Identical file contents (SHA-256 fingerprint match).",
                    "recommended_action": "review_duplicate",
                    "matching_item_id": dup_item["id"],
                    "matching_item_title": dup_item.get("title") or dup_item.get("original_filename"),
                    "matching_item": dup_item,
                    "candidate_items": [dup_item],
                },
            )

    try:
        storage_path = store_pdf_bytes(data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Failed to store PDF upload")
        raise HTTPException(
            status_code=500,
            detail="Unable to store PDF. Please try again.",
        ) from exc

    mime_type = (file.content_type or "application/pdf").split(";", 1)[0].strip()
    try:
        item = add_pdf_item_to_db(safe_filename, storage_path, mime_type)
        set_item_file_sha256(item["id"], file_sha)
    except Exception as exc:
        logger.exception("Failed to save PDF item")
        raise HTTPException(
            status_code=500,
            detail="Unable to save PDF. Please try again.",
        ) from exc

    return _process_pdf_item(item["id"])


@app.post("/api/items/image", response_model=InboxItem, dependencies=[Depends(cost_limit("upload"))])
async def create_image_item(
    file: UploadFile = File(...),
    warn_on_duplicate: bool = Query(False),
    save_anyway: bool = Query(False),
):
    from fastapi.params import Query as QueryParam
    from app.services.duplicate import compute_file_sha256

    real_warn = False if isinstance(warn_on_duplicate, (QueryParam, type(Query(False)))) else bool(warn_on_duplicate)
    real_save_anyway = False if isinstance(save_anyway, (QueryParam, type(Query(False)))) else bool(save_anyway)
    data = await file.read()
    try:
        safe_filename, detected_mime, extension = validate_image_upload(
            file.filename or "image.png",
            file.content_type,
            data,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    file_sha = compute_file_sha256(data)
    if real_warn and not real_save_anyway:
        dup_item = find_item_by_file_sha256(file_sha)
        if dup_item is not None:
            return JSONResponse(
                status_code=409,
                content={
                    "status": "duplicate_detected",
                    "assessment_category": "EXACT_DUPLICATE",
                    "decision": "EXACT_DUPLICATE",
                    "duplicate_type": "exact",
                    "similarity": 1.0,
                    "confidence": 1.0,
                    "confidence_label": "high",
                    "message": "This image file was already uploaded to your Life Inbox.",
                    "warning": "This image file was already uploaded to your Life Inbox.",
                    "explanation": "Identical image file fingerprint (SHA-256 match).",
                    "recommended_action": "review_duplicate",
                    "matching_item_id": dup_item["id"],
                    "matching_item_title": dup_item.get("title") or dup_item.get("original_filename"),
                    "matching_item": dup_item,
                    "candidate_items": [dup_item],
                },
            )

    try:
        storage_path = store_image_bytes(data, extension)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Failed to store image upload")
        raise HTTPException(
            status_code=500,
            detail="Unable to store image. Please try again.",
        ) from exc

    mime_type = detected_mime
    if file.content_type:
        declared = file.content_type.split(";", 1)[0].strip().lower()
        if declared in {
            "image/png",
            "image/jpeg",
            "image/jpg",
            "image/webp",
            "image/gif",
        }:
            mime_type = declared
    try:
        item = add_image_item_to_db(safe_filename, storage_path, mime_type)
        set_item_file_sha256(item["id"], file_sha)
    except Exception as exc:
        logger.exception("Failed to save image item")
        raise HTTPException(
            status_code=500,
            detail="Unable to save image. Please try again.",
        ) from exc

    return _process_image_item(item["id"])


@app.post("/api/items/voice", response_model=InboxItem, dependencies=[Depends(cost_limit("voice"))])
async def create_voice_item(
    file: UploadFile = File(...),
    warn_on_duplicate: bool = Query(False),
    save_anyway: bool = Query(False),
):
    from fastapi.params import Query as QueryParam
    from app.services.duplicate import compute_file_sha256

    real_warn = False if isinstance(warn_on_duplicate, (QueryParam, type(Query(False)))) else bool(warn_on_duplicate)
    real_save_anyway = False if isinstance(save_anyway, (QueryParam, type(Query(False)))) else bool(save_anyway)
    data = await file.read()
    try:
        safe_filename, detected_mime, extension = validate_audio_upload(
            file.filename or "voice-note.webm",
            file.content_type,
            data,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    file_sha = compute_file_sha256(data)
    if real_warn and not real_save_anyway:
        dup_item = find_item_by_file_sha256(file_sha)
        if dup_item is not None:
            return JSONResponse(
                status_code=409,
                content={
                    "status": "duplicate_detected",
                    "assessment_category": "EXACT_DUPLICATE",
                    "decision": "EXACT_DUPLICATE",
                    "duplicate_type": "exact",
                    "similarity": 1.0,
                    "confidence": 1.0,
                    "confidence_label": "high",
                    "message": "This voice recording was already uploaded to your Life Inbox.",
                    "warning": "This voice recording was already uploaded to your Life Inbox.",
                    "explanation": "Identical audio file fingerprint (SHA-256 match).",
                    "recommended_action": "review_duplicate",
                    "matching_item_id": dup_item["id"],
                    "matching_item_title": dup_item.get("title") or dup_item.get("original_filename"),
                    "matching_item": dup_item,
                    "candidate_items": [dup_item],
                },
            )

    try:
        storage_path = store_audio_bytes(data, extension)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Failed to store voice upload")
        raise HTTPException(
            status_code=500,
            detail="Unable to store voice note. Please try again.",
        ) from exc

    mime_type = detected_mime
    if file.content_type:
        declared = file.content_type.split(";", 1)[0].strip().lower()
        if declared in {
            "audio/webm",
            "audio/wav",
            "audio/x-wav",
            "audio/wave",
            "audio/mpeg",
            "audio/mp3",
            "audio/mp4",
            "audio/m4a",
            "audio/x-m4a",
            "audio/ogg",
            "video/webm",
        }:
            mime_type = declared if declared != "video/webm" else "audio/webm"
    try:
        item = add_voice_item_to_db(safe_filename, storage_path, mime_type)
        set_item_file_sha256(item["id"], file_sha)
    except Exception as exc:
        logger.exception("Failed to save voice item")
        raise HTTPException(
            status_code=500,
            detail="Unable to save voice note. Please try again.",
        ) from exc

    return _process_voice_item(item["id"])


@app.get("/api/items/{item_id}/file")
def get_item_source_file(
    item_id: int,
    variant: Optional[str] = Query(None, max_length=20),
):
    item = get_item_from_db(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    if item["item_type"] not in {"pdf", "image", "voice"} or not item.get(
        "storage_path"
    ):
        raise HTTPException(
            status_code=404,
            detail="No stored file for this item.",
        )
    relative = item["storage_path"]
    media_type = item.get("mime_type") or "application/octet-stream"
    filename = item.get("original_filename") or "download"
    if variant == "thumb" and item["item_type"] == "image":
        relative = thumbnail_relative_path(item["storage_path"])
        media_type = "image/jpeg"
        filename = f"thumb_{Path(filename).stem}.jpg"
    try:
        path = resolve_storage_path(relative)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="Stored file not found.") from exc
    if item["item_type"] == "pdf" and not media_type:
        media_type = "application/pdf"
    return FileResponse(
        path,
        media_type=media_type,
        filename=filename,
    )


@app.patch("/api/items/{item_id}/extracted-text", response_model=InboxItem)
def patch_extracted_text(item_id: int, payload: ExtractedTextUpdate):
    item = get_item_from_db(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    if item["item_type"] not in {"image", "voice", "pdf"}:
        raise HTTPException(
            status_code=400,
            detail="Extracted text can only be edited for image, voice, or PDF items.",
        )
    updated = update_item_extracted_text(item_id, payload.extracted_text)
    if updated is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return updated


@app.post("/api/items/{item_id}/retry", response_model=InboxItem)
def retry_item_processing(item_id: int):
    item = get_item_from_db(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    if item["item_type"] not in {"url", "pdf", "image", "voice"}:
        raise HTTPException(
            status_code=400,
            detail="Only capture items (URL/PDF/image/voice) can be retried here.",
        )
    if item["processing_status"] == "ready":
        return item
    if item["item_type"] == "url":
        return _process_url_item(item_id)
    if item["item_type"] == "pdf":
        return _process_pdf_item(item_id)
    if item["item_type"] == "image":
        return _process_image_item(item_id)
    return _process_voice_item(item_id)


@app.post(
    "/api/items/{item_id}/transcribe",
    response_model=InboxItem,
    dependencies=[Depends(cost_limit("voice"))],
)
def retranscribe_voice_item(item_id: int):
    """Run speech-to-text again on the stored audio, which is never changed.

    The old transcript is kept in the note's history. If no new transcript
    comes back, nothing is overwritten.
    """
    item = get_item_from_db(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    if item["item_type"] != "voice":
        raise HTTPException(status_code=400, detail="Only voice notes can be transcribed.")
    storage_path = item.get("storage_path")
    if not storage_path:
        raise HTTPException(status_code=409, detail="The original audio is missing, so it can't be transcribed again.")
    try:
        payload = process_voice_bytes(
            read_stored_bytes(storage_path),
            original_filename=item.get("original_filename") or "voice-note.webm",
            mime_type=item.get("mime_type") or "audio/webm",
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=409, detail="The original audio is missing, so it can't be transcribed again.") from exc
    except Exception as exc:
        logger.exception("Voice re-transcription failed")
        raise HTTPException(status_code=502, detail="Couldn't transcribe it right now. Your note is unchanged.") from exc
    if not (payload.get("extracted_text") or "").strip():
        raise HTTPException(
            status_code=502,
            detail=payload.get("transcription_note") or "Couldn't transcribe it right now. Your note is unchanged.",
        )
    updated = complete_voice_item_processing(
        item_id,
        title=item.get("title") or payload["title"],
        raw_text=payload["raw_text"],
        extracted_text=payload["extracted_text"],
        mime_type=payload.get("mime_type"),
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return updated


def _bound_or_422(label: str, value: Optional[str]) -> Optional[str]:
    """A date (YYYY-MM-DD, compared as a UTC day) or a moment with a time zone, normalised to UTC."""
    if value is None:
        return None
    try:
        if "T" not in value:
            date.fromisoformat(value)
            return value
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).isoformat()
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{label} is not a real date.")


@app.get("/api/items", response_model=List[InboxItem])
def get_items(
    search: Optional[str] = Query(None, alias="q", max_length=200),
    item_type: Optional[str] = Query(None, max_length=100),
    category: Optional[str] = Query(None, max_length=100),
    priority: Optional[Priority] = Query(None),
    processing_status: Optional[str] = Query(None, max_length=100),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    pinned: Optional[bool] = Query(None),
    parked: Optional[bool] = Query(None),
    created_after: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?)?$"),
    created_before: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?)?$"),
    sort: Literal["newest", "oldest", "edited"] = Query("oldest"),
):
    created_after = _bound_or_422("created_after", created_after)
    created_before = _bound_or_422("created_before", created_before)
    try:
        return list_items_from_db(
            search=search,
            item_type=item_type,
            category=category,
            priority=priority,
            processing_status=processing_status,
            limit=limit,
            offset=offset,
            pinned=pinned,
            parked=parked,
            created_after=created_after,
            created_before=created_before,
            sort=sort,
        )
    except Exception as exc:
        logger.exception("Failed to load inbox items")
        raise HTTPException(
            status_code=500,
            detail="Unable to load items. Please try again.",
        ) from exc


@app.get("/api/parking-lot", response_model=List[InboxItem])
def get_parking_lot(q: Optional[str] = Query(None, max_length=200), limit: int = Query(100, ge=1, le=500)):
    return list_parked_items(q, limit)


@app.get("/api/parking-lot/summary")
def parking_lot_summary():
    return parking_overview()


@app.post("/api/items/{item_id}/park", response_model=InboxItem)
def park_item(item_id: int):
    item = set_item_parked(item_id, True)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return item


@app.post("/api/items/{item_id}/unpark", response_model=InboxItem)
def unpark_item(item_id: int):
    item = set_item_parked(item_id, False)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return item


@app.get("/api/items/calendar")
def item_calendar(
    month: str = Query(..., pattern=r"^\d{4}-\d{2}$"),
    tz_offset: int = Query(0, ge=-840, le=840),
):
    """How many items were saved on each day of a month, in the viewer's own time zone (minutes, as JS reports)."""
    try:
        year, mon = (int(part) for part in month.split("-"))
        date(year, mon, 1)
    except ValueError:
        raise HTTPException(status_code=422, detail="month is not a real month.")
    return {"month": month, "days": item_day_counts(year, mon, tz_offset)}


@app.get("/api/items/{item_id}/extraction", response_model=Optional[InformationExtraction])
def item_extraction(item_id: int):
    """Read owner-scoped, source-versioned extraction; null means not processed."""
    item = get_item_from_db(item_id)
    if item is None:
        raise HTTPException(404, "Item not found.")
    return item.get("extraction")


@app.post("/api/items/{item_id}/extraction", response_model=Optional[InformationExtraction], dependencies=[Depends(cost_limit("analyze"))])
def retry_item_extraction(item_id: int):
    """Reuse current classification and queue extraction in the existing worker."""
    if get_item_from_db(item_id) is None:
        raise HTTPException(404, "Item not found.")
    from app.services.classification import schedule
    from app.services.extraction import get
    schedule(item_id, require_owner_id(), retry=True, extract=True)
    return get(item_id)


@app.patch("/api/items/{item_id}/extraction", response_model=InformationExtraction)
def correct_item_extraction(item_id: int, payload: ExtractionCorrection):
    """Save an evidence-validated user correction without changing the original note."""
    from app.services.extraction import correct, SourceConflict
    try:
        result = correct(item_id, payload)
    except SourceConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError:
        raise HTTPException(422, "Extraction correction must use supported source evidence and fields.") from None
    if result is None:
        raise HTTPException(404, "Item not found.")
    return result


@app.delete("/api/items/{item_id}/extraction/correction", response_model=Optional[InformationExtraction])
def clear_item_extraction_correction(item_id: int, source_version: str = Query(..., pattern=r"^[a-f0-9]{64}$")):
    """Discard this user's extraction override and reveal retained AI suggestions."""
    from app.services.extraction import clear_correction, SourceConflict
    try:
        result = clear_correction(item_id, source_version)
    except SourceConflict as exc:
        raise HTTPException(409, str(exc)) from None
    if result is None:
        raise HTTPException(404, "Extraction not found.")
    return result


@app.get("/api/entities/mentions")
def entity_mentions(name: str = Query(..., min_length=1, max_length=160),
                    kind: Optional[Literal["people", "organisations", "places", "projects", "products", "events"]] = None,
                    limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=100000)):
    """Indexed name lookup for the current owner's non-stale source mentions; not person identity resolution."""
    from app.services.extraction import find_mentions
    return find_mentions(name, kind, limit=limit, offset=offset)


@app.get("/api/entities")
def entity_index(kind: Literal["people", "organisations", "places", "projects", "products", "events"] = Query("people"),
                 limit: int = Query(100, ge=1, le=200)):
    """Browsable, owner-scoped structured entity index; no model call."""
    from app.services.extraction import list_entity_index
    return {"kind": kind, "entities": list_entity_index(kind, limit=limit)}


@app.get("/api/entities/diagnostics")
def entity_index_diagnostics_api():
    from app.services.classification import entity_index_diagnostics
    return entity_index_diagnostics(require_owner_id())


@app.post("/api/entities/backfill")
def entity_index_backfill(limit: int = Query(200, ge=1, le=1000)):
    """Queue a resumable, idempotent structured-index refresh for this owner."""
    from app.services.classification import schedule_entity_backfill
    return schedule_entity_backfill(require_owner_id(), limit=limit)


@app.get("/api/intelligence/status")
def intelligence_status():
    """Owner-scoped progress for classification and structured-note backfill."""
    from app.services.classification import entity_index_diagnostics
    return entity_index_diagnostics(require_owner_id())


@app.post("/api/intelligence/backfill")
def intelligence_backfill(limit: int = Query(200, ge=1, le=1000)):
    """Queue missing, failed, and stale note intelligence without changing source notes."""
    from app.services.classification import schedule_entity_backfill
    return schedule_entity_backfill(require_owner_id(), limit=limit)


@app.get("/api/items/{item_id}/classification", response_model=Optional[CaptureClassification])
def item_classification(item_id: int):
    """Read current owner-scoped classification. A null response means not processed yet."""
    item = get_item_from_db(item_id)
    if item is None:
        raise HTTPException(404, "Item not found.")
    return item.get("classification")


@app.post("/api/items/{item_id}/classification", response_model=Optional[CaptureClassification], dependencies=[Depends(cost_limit("analyze"))])
def retry_item_classification(item_id: int):
    """Queue classification/retry for one saved source; unchanged ready results are reused."""
    if get_item_from_db(item_id) is None:
        raise HTTPException(404, "Item not found.")
    from app.services.classification import schedule, get_classification
    schedule(item_id, require_owner_id(), retry=True)
    return get_classification(item_id)


@app.patch("/api/items/{item_id}/classification", response_model=CaptureClassification)
def correct_item_classification(item_id: int, payload: ClassificationCorrection):
    """Correct the meaning label; never changes note text, tags, tasks or reminders."""
    from app.services.classification import correct
    try:
        result = correct(item_id, payload)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    if result is None:
        raise HTTPException(404, "Item not found.")
    return result


@app.get("/api/items/{item_id}", response_model=InboxItem)
def read_item(item_id: int):
    item = get_item_from_db(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return item


def _pin_item(item_id: int, pinned: bool) -> dict:
    try:
        item = set_item_pinned(item_id, pinned)
    except Exception as exc:
        logger.exception("Failed to change pin")
        raise HTTPException(
            status_code=500,
            detail="Unable to update this item. Please try again.",
        ) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return item


@app.post("/api/items/{item_id}/back-on", response_model=InboxItem)
def item_back_on(item_id: int):
    """Undo an "outdated" mark: the person says the plan is still on."""
    from app.database import clear_item_outdated

    item = clear_item_outdated(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return item


@app.post("/api/items/{item_id}/keep", response_model=InboxItem)
def keep_dormant_item(item_id: int):
    item = keep_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return item


@app.get("/api/revisit", response_model=List[InboxItem])
def revisit_items(days: int = Query(30, ge=0, le=3650), limit: int = Query(20, ge=1, le=100)):
    """Notes nobody has touched for a while, so they can be kept or let go."""
    return list_dormant_items(days=days, limit=limit)


@app.get("/api/weekly")
def weekly(days: int = Query(7, ge=1, le=90)):
    return weekly_summary(days)


@app.get("/api/topics/suggestions")
def topic_suggestions():
    """With an OpenAI key the model proposes themes; otherwise (or if it fails) the local word count does."""
    local = suggest_topics()
    try:
        ai = suggest_topics_with_openai(
            list_notes_from_db(),
            [t["name"] for t in list_topics_from_db(include_archived=True)],
        )
    except Exception:
        logger.exception("Topic suggestions failed")
        ai = None
    if ai is None:
        return local
    return [{"name": s["name"], "item_count": len(s["item_ids"]), "item_ids": s["item_ids"][:6]} for s in ai]


@app.get("/api/export")
def export_my_data(fmt: str = Query("json", alias="format", pattern="^(json|markdown)$")):
    data = export_inbox()
    stamp = data["exported_at"][:10].replace("-", "")
    if fmt == "markdown":
        return Response(
            export_markdown(data),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="life-inbox-{stamp}.md"'},
        )
    return Response(
        json.dumps(data, indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="life-inbox-{stamp}.json"'},
    )


@app.post("/api/import", response_model=ImportResult)
def import_notes(payload: ImportRequest):
    try:
        return import_text_items(payload.texts)
    except Exception as exc:
        logger.exception("Failed to import notes")
        raise HTTPException(
            status_code=500, detail="Unable to import. Nothing was added."
        ) from exc


@app.post(
    "/api/items/{item_id}/summary",
    response_model=InboxItem,
    dependencies=[Depends(cost_limit("analyze"))],
)
def summarize_item(item_id: int):
    """A few plain bullets for a long link, PDF, voice note or text. The original is never changed."""
    item = get_item_from_db(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    if item["item_type"] == "image":
        raise HTTPException(status_code=422, detail="Images already have their own description.")
    if item["processing_status"] != "ready":
        raise HTTPException(status_code=409, detail="This item is still being processed.")
    text = (item.get("extracted_text") or item.get("raw_text") or "").strip()
    if len(text) < MIN_SUMMARY_CHARS:
        raise HTTPException(status_code=422, detail="This is already short enough to read.")
    summary = summarize_text(text, item.get("title"))
    if not summary:
        raise HTTPException(status_code=422, detail="There was not enough to summarize.")
    updated = set_item_summary(item_id, summary)
    if updated is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return updated


@app.delete("/api/items/{item_id}/summary", response_model=InboxItem)
def remove_item_summary(item_id: int):
    updated = set_item_summary(item_id, None)
    if updated is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return updated


@app.post("/api/items/{item_id}/pin", response_model=InboxItem)
def pin_item(item_id: int):
    return _pin_item(item_id, True)


@app.post("/api/items/{item_id}/unpin", response_model=InboxItem)
def unpin_item(item_id: int):
    return _pin_item(item_id, False)


@app.put("/api/items/{item_id}", response_model=InboxItem)
def update_item(
    item_id: int,
    payload: InboxItemUpdate,
    save_anyway: bool = Query(False),
):
    from fastapi.params import Query as QueryParam

    real_save_anyway = False if isinstance(save_anyway, (QueryParam, type(Query(False)))) else bool(save_anyway)
    try:
        item = update_item_in_db(item_id, payload.raw_text, allow_duplicate=real_save_anyway)
    except DuplicateItemError as exc:
        return JSONResponse(
            status_code=409,
            content={
                "status": "duplicate_detected",
                "assessment_category": exc.assessment_category,
                "duplicate_type": exc.duplicate_type,
                "similarity": exc.similarity,
                "message": str(exc),
                "warning": str(exc),
                "matching_item_id": exc.existing_item.get("id"),
                "matching_item_title": exc.existing_item.get("title") or f"Item {exc.existing_item.get('id')}",
                "matching_item": exc.existing_item,
            },
        )
    except Exception as exc:
        logger.exception("Failed to update inbox item")
        raise HTTPException(
            status_code=500,
            detail="Unable to update item. Please try again.",
        ) from exc

    if item is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return item


@app.get("/api/items/{item_id}/history")
def item_history(item_id: int):
    from app.database import list_item_versions

    versions = list_item_versions(item_id)
    if versions is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return versions


@app.post("/api/items/{item_id}/restore/{version_id}", response_model=InboxItem)
def restore_item(item_id: int, version_id: int):
    from app.database import restore_item_version

    item = restore_item_version(item_id, version_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Version not found.")
    return item


@app.post("/api/items/{item_id}/updates", response_model=ItemUpdate)
def create_item_update(item_id: int, payload: ItemUpdateCreate):
    from app.database import add_item_update
    from app.services.duplicate import compute_normalized_hash

    upd = add_item_update(
        item_id,
        payload.content,
        payload.update_type,
        supersedes_update_id=payload.supersedes_update_id,
        metadata=payload.metadata,
    )
    if upd is None:
        raise HTTPException(status_code=404, detail="Item not found or empty update content.")
    if upd["update_type"] in {"correction", "conflict_resolution", "status_update"}:
        cat = (
            "EXISTING_INFORMATION_CORRECTION"
            if upd["update_type"] == "correction"
            else ("CONFLICTING_INFORMATION" if upd["update_type"] == "conflict_resolution" else "EXISTING_INFORMATION_UPDATE")
        )
        record_capture_assessment(
            cat,
            confidence=0.95,
            similarity_score=0.95,
            target_item_id=item_id,
            update_id=upd["id"],
            input_hash=compute_normalized_hash(payload.content) or None,
            chosen_action=f"update_{upd['update_type']}",
        )
    return upd


@app.get("/api/items/{item_id}/updates", response_model=List[ItemUpdate])
def get_item_updates(item_id: int):
    from app.database import list_item_updates

    updates = list_item_updates(item_id)
    if updates is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return updates


@app.put("/api/items/{item_id}/updates/{update_id}", response_model=ItemUpdate)
def edit_item_update(item_id: int, update_id: int, payload: ItemUpdateUpdate):
    from app.database import get_item_update, update_item_update

    existing = get_item_update(update_id)
    if existing is None or existing["item_id"] != item_id:
        raise HTTPException(status_code=404, detail="Update not found.")
    upd = update_item_update(
        update_id,
        payload.content,
        payload.update_type,
        metadata=payload.metadata,
    )
    if upd is None:
        raise HTTPException(status_code=400, detail="Failed to update note update.")
    return upd


@app.delete("/api/items/{item_id}/updates/{update_id}")
def remove_item_update(item_id: int, update_id: int):
    from app.database import delete_item_update, get_item_update

    existing = get_item_update(update_id)
    if existing is None or existing["item_id"] != item_id:
        raise HTTPException(status_code=404, detail="Update not found.")
    success = delete_item_update(update_id)
    if not success:
        raise HTTPException(status_code=404, detail="Update not found.")
    return {"ok": True}


@app.post("/api/capture/analyze", response_model=CaptureAnalysisResponse)
def analyze_capture_input(payload: CaptureAnalysisRequest):
    from app.services.intelligent_capture import IntelligentCaptureService

    owner_id = require_owner_id()
    result = IntelligentCaptureService.analyze_capture(
        payload.text,
        owner_id,
        exclude_item_id=payload.exclude_item_id,
        include_tasks=payload.include_tasks,
        use_llm=bool(payload.use_llm and not payload.is_typing),
    )
    return result


@app.delete(
    "/api/items/{item_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def delete_item(item_id: int):
    from app.database import InboxItemRecord
    from app.services import VerificationService

    try:
        deleted = delete_item_from_db(item_id)
    except Exception as exc:
        logger.exception("Failed to delete inbox item")
        raise HTTPException(
            status_code=500,
            detail="Unable to delete item. Please try again.",
        ) from exc

    if not deleted:
        raise HTTPException(status_code=404, detail="Item not found.")
    VerificationService.verify_deleted(InboxItemRecord, item_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/api/notes", response_model=Note, deprecated=True)
def create_note(payload: NoteCreate, save_anyway: bool = Query(False)):
    from app.database import DuplicateItemError
    try:
        return add_note_to_db(payload.text, allow_duplicate=save_anyway)
    except DuplicateItemError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "status": "duplicate_detected",
                "message": str(exc),
                "matching_item_id": exc.existing_item.get("id"),
                "matching_item": exc.existing_item,
            },
        )
    except Exception as exc:
        logger.exception("Failed to save note")
        raise HTTPException(
            status_code=500,
            detail="Unable to save note. Please try again.",
        ) from exc


@app.get("/api/notes", response_model=List[Note], deprecated=True)
def get_notes():
    try:
        return list_notes_from_db()
    except Exception as exc:
        logger.exception("Failed to load notes")
        raise HTTPException(
            status_code=500,
            detail="Unable to load notes. Please try again.",
        ) from exc


@app.put("/api/notes/{note_id}", response_model=Note, deprecated=True)
def update_note(note_id: int, payload: NoteUpdate):
    try:
        note = update_note_in_db(note_id, payload.text)
    except Exception as exc:
        logger.exception("Failed to update note")
        raise HTTPException(
            status_code=500,
            detail="Unable to update note. Please try again.",
        ) from exc

    if note is None:
        raise HTTPException(status_code=404, detail="Note not found.")
    return note


@app.delete(
    "/api/notes/{note_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    deprecated=True,
)
def delete_note(note_id: int):
    try:
        deleted = delete_note_from_db(note_id)
    except Exception as exc:
        logger.exception("Failed to delete note")
        raise HTTPException(
            status_code=500,
            detail="Unable to delete note. Please try again.",
        ) from exc

    if not deleted:
        raise HTTPException(status_code=404, detail="Note not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/tasks", response_model=List[Task])
def get_tasks(
    task_status: TaskListStatus = Query("open", alias="status"),
    due_date: Optional[str] = Query(None, alias="due_date"),
):
    try:
        return list_tasks_from_db(task_status, due_date=due_date)
    except Exception as exc:
        logger.exception("Failed to load tasks")
        raise HTTPException(
            status_code=500,
            detail="Unable to load tasks. Please try again.",
        ) from exc


@app.get("/api/tasks/calendar")
def get_calendar_tasks(start: str = Query(...), end: str = Query(...)):
    """The owner's dated tasks that touch [start, end]: the same rows as /api/tasks, for the Calendar."""
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        raise HTTPException(status_code=422, detail="Use dates such as 2030-01-31.")
    if last < first:
        raise HTTPException(status_code=422, detail="The end of the range is before its start.")
    if (last - first).days > CALENDAR_MAX_DAYS:
        raise HTTPException(status_code=422, detail=f"Ask for at most {CALENDAR_MAX_DAYS} days at a time.")
    return list_calendar_tasks(first.isoformat(), last.isoformat())


@app.post("/api/tasks", response_model=Task, status_code=status.HTTP_201_CREATED)
def create_task(payload: TaskCreateRequest):
    return create_scheduled_task(**payload.model_dump())


@app.patch("/api/tasks/{task_id}", response_model=Task)
def update_task(task_id: int, payload: TaskUpdateRequest):
    try:
        task = update_scheduled_task(task_id, payload.changes())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found.")
    return task


@app.delete("/api/tasks/{task_id}")
def delete_one_task(task_id: int):
    if not delete_task_from_db(task_id):
        raise HTTPException(status_code=404, detail="Task not found.")
    return {"deleted": task_id}


@app.delete("/api/tasks")
def delete_all_tasks():
    """Permanently remove every task owned by the current person."""
    try:
        return {"deleted": delete_all_tasks_from_db()}
    except Exception as exc:
        logger.exception("Failed to delete tasks")
        raise HTTPException(
            status_code=500,
            detail="Unable to delete tasks. Please try again.",
        ) from exc


@app.delete("/api/account/data")
def clear_account_data(confirm: Literal["DELETE MY DATA"] = Query(...)):
    """Deliberate account-scoped reset. The login remains; product data is removed."""
    from app.database import clear_current_owner_data
    return clear_current_owner_data()


@app.post("/api/demo-profiles/compact")
def load_compact_demo_profile(confirm: Literal["LOAD COMPACT DEMO"] = Query(...)):
    """Replace only this owner's data with the quick Ask demonstration set."""
    from app.database import clear_current_owner_data, require_owner_id
    from scripts.seed_compact_demo import load
    owner_id = require_owner_id()
    clear_current_owner_data()
    return {"profile": "compact", **load(owner_id)}


@app.post("/api/demo-profiles/showcase")
def load_showcase_demo_profile(
    confirm: Literal["LOAD FEATURE SHOWCASE"] = Query(...),
    size: Literal["full", "lite"] = Query("full"),
):
    """Replace only this owner's data with the no-LLM feature showcase (lite: a smaller set that still shows every feature)."""
    from app.database import clear_current_owner_data, require_owner_id
    owner_id = require_owner_id()
    clear_current_owner_data()
    result = load_demo_workspace(owner_id, refresh=True, lite=size == "lite")
    return {"profile": "showcase", **result}


@app.get("/api/focus")
def get_focus_overview(date: Optional[str] = Query(None, alias="date")):
    result = focus_overview(date)
    if result["active"] and result["active"]["status"] == "running" and result["active"]["remaining_seconds"] == 0:
        focus_transition("finish", session_id=result["active"]["id"])
        result = focus_overview(date)
    return result


@app.post("/api/focus/sessions")
def start_focus_session(payload: FocusSessionStart):
    code, data = focus_transition("start", duration_seconds=payload.duration_seconds, task_id=payload.task_id)
    if code == "active_exists":
        raise HTTPException(status_code=409, detail={"message": "A focus session is already active.", "active": data})
    if code == "invalid_task":
        raise HTTPException(status_code=404, detail="Open task not found.")
    return data


@app.post("/api/focus/sessions/{session_id}/{action}")
def update_focus_session(session_id: int, action: Literal["pause", "resume", "finish", "cancel"]):
    code, data = focus_transition(action, session_id=session_id)
    if code == "not_found":
        raise HTTPException(status_code=404, detail="Focus session not found.")
    if code == "invalid_state":
        raise HTTPException(status_code=409, detail={"message": "This focus session cannot perform that action.", "session": data})
    return data


def _transition_task(task_id: int, task_status: str, idempotency_key: Optional[str] = None):
    from app.services import IdempotencyConflictError, IdempotencyService, VerificationService

    owner_id = require_owner_id()
    path = f"/api/tasks/{task_id}/{task_status}"
    req_hash = IdempotencyService.hash_request("POST", path)

    if idempotency_key:
        try:
            cached = IdempotencyService.get_cached_response(owner_id, idempotency_key, path, req_hash)
            if cached:
                return cached[1]
        except IdempotencyConflictError as err:
            raise HTTPException(status_code=422, detail=str(err))

    try:
        task = set_task_status(task_id, task_status)
    except Exception as exc:
        logger.exception("Failed to update task status")
        raise HTTPException(
            status_code=500,
            detail="Unable to update task. Please try again.",
        ) from exc

    if task is None:
        raise HTTPException(status_code=404, detail="Task not found.")

    VerificationService.verify_task(task_id, owner_id, expected_status=task_status)

    if idempotency_key:
        IdempotencyService.save_response(owner_id, idempotency_key, path, req_hash, 200, task)
    return task


@app.post("/api/tasks/bulk", response_model=List[Task])
def bulk_tasks(
    payload: TaskBulkRequest,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
):
    """Apply one status change to several tasks. Ids that are not the caller's are skipped."""
    from app.services import IdempotencyConflictError, IdempotencyService

    owner_id = require_owner_id()
    req_hash = IdempotencyService.hash_request("POST", "/api/tasks/bulk", payload.model_dump())

    if idempotency_key:
        try:
            cached = IdempotencyService.get_cached_response(owner_id, idempotency_key, "/api/tasks/bulk", req_hash)
            if cached:
                return cached[1]
        except IdempotencyConflictError as err:
            raise HTTPException(status_code=422, detail=str(err))

    target = {"complete": "completed", "reopen": "open", "dismiss": "dismissed"}[payload.action]
    updated = []
    for task_id in dict.fromkeys(payload.ids):
        task = _transition_task_or_none(task_id, target)
        if task is not None:
            updated.append(task)

    if idempotency_key:
        IdempotencyService.save_response(owner_id, idempotency_key, "/api/tasks/bulk", req_hash, 200, updated)
    return updated


def _transition_task_or_none(task_id: int, task_status: str):
    try:
        return set_task_status(task_id, task_status)
    except Exception as exc:
        logger.exception("Failed to update task status")
        raise HTTPException(
            status_code=500,
            detail="Unable to update tasks. Please try again.",
        ) from exc


@app.post("/api/tasks/{task_id}/complete", response_model=Task)
def complete_task(
    task_id: int,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
):
    return _transition_task(task_id, "completed", idempotency_key=idempotency_key)


@app.post("/api/tasks/{task_id}/reopen", response_model=Task)
def reopen_task(
    task_id: int,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
):
    return _transition_task(task_id, "open", idempotency_key=idempotency_key)


@app.post("/api/tasks/{task_id}/dismiss", response_model=Task)
def dismiss_task(
    task_id: int,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
):
    return _transition_task(task_id, "dismissed", idempotency_key=idempotency_key)


@app.post("/api/tasks/{task_id}/confirm-timing", response_model=Task)
def confirm_timing(task_id: int, payload: TaskTimingConfirm):
    try:
        task = confirm_task_timing(task_id, payload.timing_text)
    except Exception as exc:
        logger.exception("Failed to confirm task timing")
        raise HTTPException(
            status_code=500,
            detail="Unable to confirm task timing. Please try again.",
        ) from exc
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found.")
    return task


@app.post("/api/tasks/{task_id}/snooze", response_model=Task)
def snooze_task(task_id: int, payload: TaskSnoozeRequest):
    try:
        task = snooze_task_in_db(task_id, payload.until.strip())
    except Exception as exc:
        logger.exception("Failed to snooze task")
        raise HTTPException(
            status_code=500,
            detail="Unable to snooze task. Please try again.",
        ) from exc
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found.")
    return task


# ---- The copilot: say what you want ("make a note and task", "open my Goa notes", "remind me at 5pm") ----
@app.post("/api/copilot", dependencies=[Depends(cost_limit("ask"))])
def copilot(payload: CopilotRequest):
    from app.copilot import run

    try:
        return run(
            payload.message, history=[t.model_dump() for t in payload.history], tz_name=payload.tz,
            request_id=payload.request_id, preferences=list_preferences(), open_tasks=list_tasks_from_db("open"),
        )
    except OwnerRequiredError:
        raise
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=f"{exc} Nothing was changed.") from exc


@app.get("/api/copilot/voice")
def copilot_voice():
    """Which engine turns speech into text here ("local", "openai" or None: use the browser). Opening the
    copilot asks this, which also starts loading the local model so the first command is quick."""
    from app import speech

    which = speech.engine()
    if which == "local":
        speech.warm_up()
    return {"engine": which}


@app.post("/api/copilot/listen", dependencies=[Depends(cost_limit("ask"))])
async def copilot_listen(file: UploadFile = File(...)):
    """Speech in, text out, for one copilot command. The audio is not kept."""
    from app import speech
    from app.capture.voice_extract import validate_audio_upload

    data = await file.read(speech.MAX_COMMAND_BYTES + 1)
    if len(data) > speech.MAX_COMMAND_BYTES:
        raise HTTPException(status_code=413, detail="That was too long. Say one thing at a time.")
    try:
        name, mime, _ext = validate_audio_upload(file.filename or "command.webm", file.content_type, data)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        return speech.transcribe(data, filename=name, mime=mime)
    except LookupError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Copilot speech to text failed")
        raise HTTPException(status_code=502, detail="I couldn't make out the words. Try again, or type it.") from exc


@app.post("/api/copilot/undo")
def copilot_undo(payload: CopilotUndo):
    """Take back what the copilot just made: its tasks first, then its notes. Only your own."""
    from app.database import delete_item_from_db, delete_task_from_db

    tasks = sum(1 for t in payload.tasks if delete_task_from_db(t))
    items = sum(1 for i in payload.items if delete_item_from_db(i))
    return {"tasks": tasks, "items": items}


# ---- Help while writing a note: the next word from your own notes, and autocorrect for clear typos ----
WRITING_KEY = "writing"
WRITING_KEPT_MAX = 300


def _writing_settings() -> dict:
    from app.database import get_preference_value

    try:
        saved = json.loads(get_preference_value(WRITING_KEY) or "{}")
    except ValueError:
        saved = {}
    kept = [w for w in saved.get("kept", []) if isinstance(w, str)]
    return {"suggest": saved.get("suggest", True) is not False, "autocorrect": saved.get("autocorrect", True) is not False,
            "kept": kept[-WRITING_KEPT_MAX:]}


@app.get("/api/writing")
def writing_help():
    from app.writing import build_word_model

    model = build_word_model(list_writing_texts_from_db())
    settings = _writing_settings()
    # the words they put back after a correction are never corrected again
    return {**model, **settings, "keep": model["keep"] + settings["kept"]}


@app.put("/api/writing")
def put_writing_settings(payload: WritingSettings):
    from app.database import set_preference

    values = _writing_settings()
    values.update(payload.model_dump(exclude_none=True, include={"suggest", "autocorrect"}))
    if payload.clear_kept:
        values["kept"] = []
    if payload.keep and payload.keep.lower() not in values["kept"]:
        values["kept"] = (values["kept"] + [payload.keep.lower()])[-WRITING_KEPT_MAX:]
    set_preference(WRITING_KEY, json.dumps(values), "Writing help", "settings")
    return values


# ---- Inbox analysis screen: what is in your inbox and what to do first, from your own notes and tasks ----
@app.get("/api/overview")
def inbox_overview():
    from app.attention.dates import today_in_configured_tz
    from app.attention.headsup import build_heads_up
    from app.attention.overview import build_overview

    today = today_in_configured_tz()
    items, tasks = list_items_from_db(limit=None), list_tasks_from_db("all")
    latest = get_latest_successful_analysis()
    organized_by = None
    if latest:
        organized_by = "AI" if latest.get("mode") == "openai" else "built-in rules"
    return build_overview(
        items=items, tasks=tasks, buckets=(latest or {}).get("buckets", []),
        heads_up=build_heads_up(items, tasks, today=today)["heads_up"],
        today=today, organized_by=organized_by,
    )


# ---- Notifications (the navbar bell): what needs you now, built from your own tasks and notes ----
ALERTS_READ_KEY = "alerts_read"
ALERTS_READ_KEEP = 400


def _read_alert_keys() -> list[str]:
    from app.database import get_preference_value

    try:
        keys = json.loads(get_preference_value(ALERTS_READ_KEY) or "[]")
    except ValueError:
        keys = []
    return [str(k) for k in keys if isinstance(k, str)]


def _current_alerts() -> list[dict]:
    from datetime import datetime as _dt, timezone as _tz

    from app.attention.alerts import build_alerts
    from app.attention.dates import today_in_configured_tz
    from app.attention.headsup import build_heads_up
    from app.notifications import current_settings
    from app.reminders import reminder_log

    today = today_in_configured_tz()
    tasks = list_tasks_from_db("all")
    settings = current_settings()
    heads = []
    if settings["heads_up"]:
        heads = build_heads_up(list_items_from_db(limit=None), tasks, today=today)["heads_up"][: settings["heads_up_max"]]
    return build_alerts(
        tasks=tasks, reminders=reminder_log(), proposals=list_task_proposals(), heads_up=heads,
        now=_dt.now(_tz.utc), today=today,
    )


@app.get("/api/alerts")
def alerts_feed():
    from app.attention.alerts import with_read_state

    return with_read_state(_current_alerts(), set(_read_alert_keys()))


@app.post("/api/alerts/read")
def mark_alerts_read(payload: AlertsRead):
    from app.attention.alerts import with_read_state
    from app.database import set_preference

    alerts = _current_alerts()
    shown = {a["key"] for a in alerts}
    newly = shown if payload.all else {k for k in payload.keys if k in shown}
    kept = [k for k in _read_alert_keys() if k not in newly] + sorted(newly)
    set_preference(ALERTS_READ_KEY, json.dumps(kept[-ALERTS_READ_KEEP:]), "Read notifications", "settings")
    return with_read_state(alerts, set(kept))


# ---- Ask conversations: kept per person, opened again from the sidebar, renamed or deleted ----
@app.get("/api/chats")
def chats(q: Optional[str] = Query(None, max_length=120)):
    return list_chats(q)


@app.post("/api/chats")
def new_chat(payload: ChatCreate):
    return create_chat(payload.title)


@app.get("/api/chats/{chat_id}")
def open_chat(chat_id: int):
    chat = get_chat(chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found.")
    return chat


@app.post("/api/chats/{chat_id}/messages")
def keep_chat_message(chat_id: int, payload: ChatMessageIn):
    message = add_chat_message(chat_id, role=payload.role, text=payload.text.strip(), data=payload.data)
    if message is None:
        raise HTTPException(status_code=404, detail="Chat not found.")
    return message


@app.put("/api/chats/{chat_id}/messages/{message_id}/outcome", status_code=204)
def keep_chat_outcome(chat_id: int, message_id: int, payload: ChatOutcome):
    if not set_chat_message_outcome(chat_id, message_id, payload.outcome.strip()):
        raise HTTPException(status_code=404, detail="Message not found.")
    return Response(status_code=204)


@app.patch("/api/chats/{chat_id}")
def rename_a_chat(chat_id: int, payload: ChatRename):
    chat = rename_chat(chat_id, payload.title)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found.")
    return chat


@app.delete("/api/chats/{chat_id}", status_code=204)
def delete_a_chat(chat_id: int):
    if not delete_chat(chat_id):
        raise HTTPException(status_code=404, detail="Chat not found.")
    return Response(status_code=204)


@app.get("/api/proposals")
def task_proposals():
    """Tasks Organize found in your notes, waiting for you to add them or say no."""
    return list_task_proposals()


@app.post("/api/proposals/accept", response_model=List[Task])
def accept_task_proposals(payload: ProposalDecision):
    return resolve_task_proposals(payload.task_ids, accept=True)


@app.post("/api/proposals/decline", response_model=List[Task])
def decline_task_proposals(payload: ProposalDecision):
    return resolve_task_proposals(payload.task_ids, accept=False)


@app.post("/api/items/{item_id}/task", response_model=Task)
def add_task_for_item(
    item_id: int,
    payload: CaptureTaskRequest,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    warn_on_duplicate: bool = Query(False),
    save_anyway: bool = Query(False),
):
    """Make this capture a task, with the person's own priority, due date and reminder."""
    from fastapi.params import Header as HeaderParam, Query as QueryParam
    from app.services import IdempotencyConflictError, IdempotencyService, VerificationService

    real_key = None if isinstance(idempotency_key, (HeaderParam, type(Header(None)))) else idempotency_key
    real_warn = False if isinstance(warn_on_duplicate, (QueryParam, type(Query(False)))) else bool(warn_on_duplicate)
    real_save_anyway = False if isinstance(save_anyway, (QueryParam, type(Query(False)))) else bool(save_anyway)

    owner_id = require_owner_id()
    from app.services.date_validation import DateValidationService
    if payload.due_on:
        due_val = DateValidationService.validate_date_time_expression(payload.due_on)
        if not due_val.is_valid and due_val.error_message:
            raise HTTPException(status_code=400, detail=due_val.error_message)
    if payload.reminder_at:
        rem_val = DateValidationService.validate_date_time_expression(payload.reminder_at)
        if not rem_val.is_valid and rem_val.error_message:
            raise HTTPException(status_code=400, detail=rem_val.error_message)

    key = real_key or getattr(payload, "idempotency_key", None)
    req_hash = IdempotencyService.hash_request("POST", f"/api/items/{item_id}/task", payload.model_dump())

    if key:
        try:
            cached = IdempotencyService.get_cached_response(owner_id, key, f"/api/items/{item_id}/task", req_hash)
            if cached:
                return cached[1]
        except IdempotencyConflictError as err:
            raise HTTPException(status_code=422, detail=str(err))

    try:
        task = create_task_for_item(
            item_id,
            text=payload.text,
            priority=payload.priority,
            due_on=payload.due_on,
            reminder_at=payload.reminder_at,
            warn_on_duplicate=real_warn,
            save_anyway=real_save_anyway,
        )
    except DuplicateTaskError as exc:
        record_capture_assessment(
            exc.assessment_category,
            confidence=exc.similarity,
            similarity_score=exc.similarity,
            source_item_id=item_id,
            target_task_id=exc.matching_task.get("id"),
            chosen_action="prompted_user",
        )
        return JSONResponse(
            status_code=409,
            content={
                "status": "task_duplicate_detected",
                "assessment_category": exc.assessment_category,
                "similarity": exc.similarity,
                "message": exc.explanation,
                "matching_task_id": exc.matching_task.get("id"),
                "matching_task": exc.matching_task,
            },
        )
    if task is None:
        raise HTTPException(status_code=404, detail="Item not found.")

    VerificationService.verify_task(task["id"], owner_id, expected_source_item_id=item_id)

    if key:
        IdempotencyService.save_response(owner_id, key, f"/api/items/{item_id}/task", req_hash, 200, task)
    return task


@app.delete("/api/tasks/{task_id}/reminder", response_model=Task)
def remove_task_reminder(task_id: int):
    task = clear_task_reminder(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found.")
    return task


@app.post("/api/tasks/{task_id}/reminder", response_model=Task)
def set_task_reminder(task_id: int, payload: TaskReminderRequest):
    try:
        task = set_task_reminder_in_db(task_id, payload.reminder_at.strip())
    except Exception as exc:
        logger.exception("Failed to set reminder")
        raise HTTPException(
            status_code=500,
            detail="Unable to set reminder. Please try again.",
        ) from exc
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found.")
    return task


@app.get("/api/attention")
def attention_board():
    try:
        from app.services.relationships import get_attention_relationships

        board = get_attention_board()
        board["relationships"] = get_attention_relationships()
        return board
    except Exception as exc:
        logger.exception("Failed to load attention board")
        raise HTTPException(
            status_code=500,
            detail="Unable to load attention board. Please try again.",
        ) from exc


@app.get("/api/home/summary")
def home_summary(date: Optional[str] = Query(None, alias="date")):
    """Lean Home-only payload; avoids serializing the full inbox and derived data."""
    try:
        return home_dashboard_summary(date)
    except Exception as exc:
        logger.exception("Failed to load Home summary")
        raise HTTPException(status_code=500, detail="Unable to load Home summary. Please try again.") from exc


@app.get("/api/home/workload")
def home_workload():
    """Load Home task fields once and derive attention and briefing from that same snapshot."""
    try:
        from app.services.relationships import get_attention_relationships

        tasks = list_home_tasks()
        board = get_attention_board(task_records=tasks)
        relationships = get_attention_relationships()
        return {"tasks": tasks, "attention": board, "briefing": get_daily_briefing(board, relationships=relationships)}
    except Exception as exc:
        logger.exception("Failed to load Home task workload")
        raise HTTPException(status_code=500, detail="Unable to load Home tasks. Please try again.") from exc


@app.get("/api/home/heads-up")
def home_heads_up():
    """Same heads-up rules as the general endpoint, using minimal database projections."""
    from app.attention.dates import today_in_configured_tz
    from app.attention.headsup import build_heads_up
    from app.notifications import current_settings

    prefs = {p["key"]: p["value"] for p in list_preferences()}
    try:
        daily_max = int(prefs.get("daily_plan_max", "0")) or None
    except ValueError:
        daily_max = None
    result = build_heads_up(
        list_home_heads_up_items(), list_home_tasks(),
        today=today_in_configured_tz(), daily_max=daily_max,
    )
    settings = current_settings()
    result["paused"] = not settings["heads_up"]
    result["heads_up"] = [] if result["paused"] else result["heads_up"][: settings["heads_up_max"]]
    return result


@app.get("/api/briefing")
def daily_briefing():
    try:
        from app.services.relationships import get_attention_relationships

        return get_daily_briefing(relationships=get_attention_relationships())
    except Exception as exc:
        logger.exception("Failed to load daily briefing")
        raise HTTPException(
            status_code=500,
            detail="Unable to load daily briefing. Please try again.",
        ) from exc


@app.get("/api/calendar/status")
def calendar_status():
    adapter = get_calendar_adapter()
    status = adapter.status()
    return {
        "provider": status.provider,
        "configured": status.configured,
        "oauth_connected": status.oauth_connected,
        "writes_enabled": status.writes_enabled,
        "mode": status.mode,
        "message": status.message,
    }


@app.post("/api/calendar/preview")
def calendar_preview(payload: CalendarPreviewRequest):
    from datetime import date as date_cls

    from app.attention.dates import configured_timezone, parse_timing_phrase

    task = None
    for candidate in list_tasks_from_db(status_filter="all"):
        if candidate["id"] == payload.task_id:
            task = candidate
            break
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found.")

    title = (payload.title or task["text"]).strip()
    if payload.start_date:
        try:
            start = date_cls.fromisoformat(payload.start_date.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="start_date must be YYYY-MM-DD.",
            ) from exc
    elif task.get("due_on"):
        start = date_cls.fromisoformat(task["due_on"])
    else:
        parsed = parse_timing_phrase(task.get("timing_text"))
        if parsed.due_date is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Task has no normalized date. Confirm timing before "
                    "previewing a calendar event."
                ),
            )
        start = parsed.due_date

    if not task.get("timing_confirmed"):
        parsed = parse_timing_phrase(task.get("timing_text"))
        if parsed.needs_confirmation:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Confirm the task date before creating a calendar preview. "
                    "Ambiguous timing requires explicit confirmation."
                ),
            )

    adapter = get_calendar_adapter()
    draft = adapter.preview_event(
        task_id=task["id"],
        title=title,
        start_date=start,
        description=payload.description or "",
        timezone_name=str(configured_timezone()),
    )
    store_draft(draft, require_owner_id())
    return {
        "draft_id": draft.draft_id,
        "task_id": draft.task_id,
        "title": draft.title,
        "start_date": draft.start_date,
        "end_date": draft.end_date,
        "description": draft.description,
        "timezone": draft.timezone_name,
        "provider": draft.provider,
        "status": draft.status,
        "confirmation_required": draft.confirmation_required,
        "notes": draft.notes,
    }


@app.post("/api/calendar/confirm")
def calendar_confirm(payload: CalendarConfirmRequest):
    owner_id = require_owner_id()
    draft = get_draft(payload.draft_id, owner_id)
    if draft is None:
        raise HTTPException(
            status_code=404,
            detail="Calendar draft not found. Create a preview first.",
        )
    earlier = find_calendar_receipt(payload.draft_id)
    if earlier is not None:
        # A retry after a timeout finds the first save instead of acting a second time.
        return {
            "draft_id": earlier["draft_id"],
            "task_id": earlier["task_id"],
            "status": earlier["status"],
            "provider": earlier["provider"],
            "notes": "Already confirmed. Nothing was added again.",
            "receipt": earlier,
            "already_confirmed": True,
            "saved_check": {"ok": True},
        }
    adapter = get_calendar_adapter()
    try:
        confirmed = adapter.confirm_event(draft)
    except CalendarWriteBlockedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Calendar confirm failed")
        raise HTTPException(
            status_code=500,
            detail="Unable to confirm calendar action.",
        ) from exc

    try:
        receipt = save_calendar_receipt(
            draft_id=confirmed.draft_id,
            task_id=confirmed.task_id,
            provider=confirmed.provider,
            status=confirmed.status,
            payload={
                "title": confirmed.title,
                "start_date": confirmed.start_date,
                "end_date": confirmed.end_date,
                "timezone": confirmed.timezone_name,
                "notes": confirmed.notes,
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Task not found.") from exc
    store_draft(confirmed, owner_id)
    read_back = find_calendar_receipt(confirmed.draft_id)
    return {
        "already_confirmed": False,
        "saved_check": {"ok": read_back is not None and read_back["id"] == receipt["id"]},
        "draft_id": confirmed.draft_id,
        "task_id": confirmed.task_id,
        "status": confirmed.status,
        "provider": confirmed.provider,
        "notes": confirmed.notes,
        "receipt": receipt,
    }


@app.get("/api/topics", response_model=List[Topic])
def get_topics(include_archived: bool = Query(False)):
    try:
        return list_topics_from_db(include_archived=include_archived)
    except Exception as exc:
        logger.exception("Failed to load topics")
        raise HTTPException(
            status_code=500,
            detail="Unable to load topics. Please try again.",
        ) from exc


@app.post("/api/topics", response_model=Topic)
def create_topic(payload: TopicCreate):
    try:
        return create_topic_in_db(payload.name.strip(), payload.description)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Failed to create topic")
        raise HTTPException(
            status_code=500,
            detail="Unable to create topic. Please try again.",
        ) from exc


@app.patch("/api/topics/{topic_id}", response_model=Topic)
def patch_topic(topic_id: int, payload: TopicUpdate):
    try:
        topic = update_topic_in_db(
            topic_id,
            name=payload.name.strip() if payload.name else None,
            description=payload.description,
            archived=payload.archived,
        )
    except Exception as exc:
        logger.exception("Failed to update topic")
        raise HTTPException(
            status_code=500,
            detail="Unable to update topic. Please try again.",
        ) from exc
    if topic is None:
        raise HTTPException(status_code=404, detail="Topic not found.")
    return topic


@app.get("/api/items/{item_id}/insight", response_model=ItemInsight)
def read_item_insight(item_id: int):
    try:
        insight = get_item_insight(item_id)
    except Exception as exc:
        logger.exception("Failed to load item insight")
        raise HTTPException(
            status_code=500,
            detail="Unable to load insight. Please try again.",
        ) from exc
    if insight is None:
        raise HTTPException(status_code=404, detail="Insight not found.")
    return insight


@app.patch("/api/items/{item_id}/insight", response_model=ItemInsight)
def patch_item_insight(item_id: int, payload: InsightOverrideUpdate):
    try:
        insight = update_item_insight_overrides(
            item_id,
            user_title=payload.user_title,
            user_topic_id=payload.user_topic_id,
            user_priority=payload.user_priority,
            user_tags=payload.user_tags,
            clear_overrides=payload.clear_overrides,
            needs_review=payload.needs_review,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Failed to update item insight")
        raise HTTPException(
            status_code=500,
            detail="Unable to update insight. Please try again.",
        ) from exc
    if insight is None:
        raise HTTPException(status_code=404, detail="Insight not found.")
    return insight


@app.get("/api/relations", response_model=List[ItemRelation])
def get_relations(include_dismissed: bool = Query(False)):
    try:
        return list_relations_from_db(include_dismissed=include_dismissed)
    except Exception as exc:
        logger.exception("Failed to load relations")
        raise HTTPException(
            status_code=500,
            detail="Unable to load related items. Please try again.",
        ) from exc


@app.post("/api/relations/{relation_id}/dismiss", response_model=ItemRelation)
def dismiss_relation(relation_id: int):
    try:
        relation = dismiss_relation_in_db(relation_id)
    except Exception as exc:
        logger.exception("Failed to dismiss relation")
        raise HTTPException(
            status_code=500,
            detail="Unable to dismiss relation. Please try again.",
        ) from exc
    if relation is None:
        raise HTTPException(status_code=404, detail="Relation not found.")
    return relation


@app.get("/api/items/{item_id}/relationships")
def get_item_relationships(item_id: int, include_inactive: bool = Query(False)):
    from app.services.relationships import get_item_relationships_from_db

    rows = get_item_relationships_from_db(item_id, include_inactive=include_inactive)
    if rows is None:
        raise HTTPException(status_code=404, detail="Item not found.")
    return {"item_id": item_id, "relationships": rows}


@app.get("/api/relationships")
def list_semantic_relationships(
    relation_type: Optional[str] = Query(None, max_length=80),
    status: Optional[str] = Query(None, max_length=40),
    person: Optional[str] = Query(None, max_length=120),
    project: Optional[str] = Query(None, max_length=120),
    include_stale: bool = Query(False),
    include_dismissed: bool = Query(False),
    limit: int = Query(100, ge=1, le=200),
):
    from app.services.relationships import list_relationships_from_db

    return list_relationships_from_db(
        relation_type=relation_type,
        status=status,
        person=person,
        project=project,
        include_stale=include_stale,
        include_dismissed=include_dismissed,
        limit=limit,
    )


@app.get("/api/relationships/catch-me-up")
def relationships_catch_me_up():
    from app.services.relationships import get_catch_me_up_summary

    return get_catch_me_up_summary()


@app.get("/api/projects/{project_name}/state")
def project_state(project_name: str):
    """Return a source-linked, read-only state card for one project."""
    from app.services.relationships import get_project_state

    return get_project_state(project_name)


@app.get("/api/saved-places")
def list_saved_places_api():
    from app.database import list_saved_places
    return {"saved_places": list_saved_places()}


@app.post("/api/saved-places")
def save_place_api(payload: SavedPlaceUpsert):
    from app.database import save_place_in_db
    try:
        return save_place_in_db(payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.delete("/api/saved-places/{place_id}", status_code=204)
def delete_saved_place_api(place_id: str):
    from app.database import delete_saved_place
    if not delete_saved_place(place_id):
        raise HTTPException(status_code=404, detail="Saved place not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/relationships/decisions")
def relationships_decisions():
    from app.services.relationships import get_decisions_summary

    return {"decisions": get_decisions_summary()}


@app.patch("/api/relationships/{relationship_id}")
def update_semantic_relationship(relationship_id: int, payload: SemanticRelationshipUpdate):
    from app.services.relationships import update_relationship_in_db

    updated = update_relationship_in_db(relationship_id, payload.model_dump(exclude_unset=True))
    if updated is None:
        raise HTTPException(status_code=404, detail="Relationship not found.")
    return updated


@app.post("/api/relationships/{relationship_id}/dismiss")
def dismiss_semantic_relationship(relationship_id: int):
    from app.services.relationships import dismiss_relationship_in_db

    dismissed = dismiss_relationship_in_db(relationship_id)
    if dismissed is None:
        raise HTTPException(status_code=404, detail="Relationship not found.")
    return dismissed


@app.get("/api/search", response_model=list[SearchHit])
def search_inbox(
    q: str = Query(..., min_length=1, max_length=200),
    item_type: Optional[str] = Query(None, max_length=100),
    limit: int = Query(8, ge=1, le=25),
):
    try:
        ranked = search_passages(
            q,
            limit=limit,
            item_type=item_type,
        )
    except Exception as exc:
        logger.exception("Search failed")
        raise HTTPException(
            status_code=500,
            detail="Unable to search inbox. Please try again.",
        ) from exc
    return [
        SearchHit(
            item_id=row.passage.item_id,
            item_type=row.passage.item_type,
            title=row.passage.title,
            excerpt=row.passage.passage[:320],
            source_kind=row.passage.source_kind,
            preview_url=row.passage.preview_url,
            score=round(row.score, 4),
            keyword_score=round(row.keyword_score, 4),
            semantic_score=round(row.semantic_score, 4),
            classification=row.passage.classification,
            extraction=row.passage.extraction,
        )
        for row in ranked
    ]


@app.get("/api/search/hybrid")
def search_hybrid(
    q: str = Query(..., min_length=1, max_length=200),
    item_type: Optional[str] = Query(None, max_length=100),
    limit: int = Query(10, ge=1, le=50),
    offset: int = Query(0, ge=0),
):
    """Deep hybrid search combining SQL pre-filtering, exact match boost, lexical TF-IDF, recency decay, and relational scoring."""
    from app.services import HybridSearchService

    owner_id = require_owner_id()
    try:
        return HybridSearchService.search(
            q,
            owner_user_id=owner_id,
            limit=limit,
            offset=offset,
            item_type=item_type,
        )
    except Exception as exc:
        logger.exception("Hybrid search failed")
        raise HTTPException(
            status_code=500,
            detail="Unable to perform hybrid search. Please try again.",
        ) from exc


@app.post("/api/assistant", dependencies=[Depends(cost_limit("ask"))])
def assistant_message(payload: AssistantRequest):
    """Understand one message in the conversation. Never changes anything; it only proposes."""
    from app.assistant import handle_message

    try:
        return handle_message(
            payload.message,
            [turn.model_dump() for turn in payload.history],
            preferences=list_preferences(),
            open_tasks=list_tasks_from_db("open"),
            chat_id=payload.chat_id,
        )
    except OwnerRequiredError:
        raise
    except Exception as exc:
        logger.exception("Assistant failed")
        raise HTTPException(
            status_code=500, detail="Unable to answer that. Please try again."
        ) from exc


@app.post("/api/assistant/confirm")
def assistant_confirm(payload: AssistantConfirm):
    """Carry out one proposal the person confirmed, then read it back before saying it worked."""
    from app.assistant import ActionNotVerified, apply_proposal

    try:
        return apply_proposal(payload.proposal.model_dump())
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="That task wasn't found.") from exc
    except OwnerRequiredError:
        raise
    except ActionNotVerified as exc:
        logger.error("Assistant action could not be verified after its write")
        raise HTTPException(
            status_code=503,
            detail="Couldn't verify that action. Check Tasks or Library before retrying.",
        ) from exc
    except Exception as exc:
        logger.exception("Assistant action failed")
        raise HTTPException(
            status_code=500, detail="Couldn't complete that action. Check Tasks or Library before retrying."
        ) from exc


@app.get("/api/preferences", response_model=List[PreferenceOut])
def get_preferences():
    return list_preferences()


@app.put("/api/preferences/{key}", response_model=PreferenceOut)
def edit_preference(key: str, payload: PreferenceUpdate):
    from app.database import set_preference

    existing = next((row for row in list_preferences() if row["key"] == key), None)
    if existing is None or existing["source"] != "chat":
        raise HTTPException(status_code=404, detail="Remembered preference not found.")
    value = payload.value.strip()
    label = payload.label.strip()
    if key == "daily_plan_max":
        try:
            count = int(value)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Use a whole number from 1 to 10.") from exc
        if not 1 <= count <= 10:
            raise HTTPException(status_code=422, detail="Use a whole number from 1 to 10.")
        value = str(count)
    if not value or not label:
        raise HTTPException(status_code=422, detail="Enter both a value and a label.")
    return set_preference(key, value, label, existing["source"])


@app.delete("/api/preferences/{key}", status_code=204)
def forget_preference(key: str):
    if not delete_preference(key):
        raise HTTPException(status_code=404, detail="Preference not found.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/theme")
def appearance_theme():
    return get_appearance_settings()


@app.put("/api/theme")
def update_appearance_theme(payload: AppearanceThemeUpdate):
    theme = payload.theme
    mode = "dark" if theme == "cosmic" else "light" if theme == "cutie" else payload.mode
    appearance = {"theme": theme, "mode": mode}
    set_preference("appearance_theme", json.dumps(appearance), "Appearance & Themes", "settings")
    return appearance


@app.post("/api/ask", response_model=AskResponse, dependencies=[Depends(cost_limit("ask"))])
def ask_my_inbox(payload: AskRequest):
    import time as _time

    from app.database import log_route
    from app.privacy import estimate_cost, take_sent_chars

    started = _time.perf_counter()
    take_sent_chars()
    try:
        answer = build_grounded_answer(
            payload.question.strip(),
            item_type=payload.item_type,
            item_id=payload.item_id,
            history=payload.history,
            active_tasks=list_tasks_from_db("all"),
            chat_id=payload.chat_id,
        )
        tokens, cost = estimate_cost(take_sent_chars())
        try:
            log_route(
                route="main_model" if answer.get("mode") == "llm_grounded" else "rules", intent="memory_question",
                ms=round((_time.perf_counter() - started) * 1000), tokens=tokens, cost_usd=round(cost, 6),
            )
        except Exception:
            logger.warning("Could not record the route log.", exc_info=True)
        return answer
    except OwnerRequiredError:
        raise
    except Exception as exc:
        logger.exception("Ask My Inbox failed")
        raise HTTPException(
            status_code=500,
            detail="Unable to answer from your inbox. Please try again.",
        ) from exc


@app.get("/api/heads-up")
def heads_up():
    """Today's heads-ups and plan. Every heads-up lists the notes and tasks it came from."""
    from app.attention.dates import today_in_configured_tz
    from app.attention.headsup import build_heads_up

    prefs = {p["key"]: p["value"] for p in list_preferences()}
    try:
        daily_max = int(prefs.get("daily_plan_max", "0")) or None
    except ValueError:
        daily_max = None
    from app.notifications import current_settings
    from app.services.relationships import get_attention_relationships

    result = build_heads_up(
        list_items_from_db(limit=None),
        list_tasks_from_db("all"),
        today=today_in_configured_tz(),
        daily_max=daily_max,
        attention_relationships=get_attention_relationships(),
    )
    settings = current_settings()
    # The person decides whether heads-ups show at all, and how many.
    result["paused"] = not settings["heads_up"]
    result["heads_up"] = [] if result["paused"] else result["heads_up"][: settings["heads_up_max"]]
    return result


@app.get("/api/graph")
def knowledge_graph(focus: Optional[str] = Query(None, max_length=80)):
    """People, places, notes and tasks linked from what you wrote. Every link names its notes."""
    from app.attention.graph import build_graph

    return build_graph(list_items_from_db(limit=None), list_tasks_from_db("all"), focus=focus)


@app.get("/api/privacy")
def privacy_overview():
    """Is AI on, what was last sent to it (already redacted), and what is never sent."""
    from app.database import get_preference_value, list_ai_payloads
    from app.privacy import NEVER_SENT, sent_when_used

    from app import llm

    key_set = bool(os.getenv("OPENAI_API_KEY", "").strip())  # files (voice, images) go only to OpenAI
    vision_on = os.getenv("LIFE_INBOX_ENABLE_VISION", "").strip().lower() in {"1", "true", "yes"}
    return {
        "ai_enabled": get_preference_value("ai_enabled", "1") != "0",
        "ai_configured": llm.provider() is not None,
        "ai_provider": llm.provider(),
        "ai_provider_source": llm.provider_source(),
        "gemini_model": llm.model_name("gemini"),
        "vision_enabled": vision_on,
        "last_sent": list_ai_payloads(),
        "never_sent": NEVER_SENT,
        "files_sent_when_used": sent_when_used(key_set=key_set, vision_on=vision_on),
    }


@app.post("/api/ai/gemini/connect", dependencies=[Depends(cost_limit("ask"))])
def connect_gemini(payload: GeminiConnectRequest):
    """Check a Gemini key, then keep it for this owner: in memory and saved encrypted, so it survives restarts."""
    from app import llm

    owner_id = require_owner_id()
    key = payload.api_key.get_secret_value().strip()
    # People often paste the quoted value from a .env example. Quotes are syntax
    # there, but are not part of the API key sent to Google.
    if len(key) >= 2 and key[0] == key[-1] and key[0] in {"'", '"'}:
        key = key[1:-1].strip()
    if not 20 <= len(key) <= 512:
        raise HTTPException(status_code=422, detail="Enter a valid Gemini API key.")
    try:
        model = llm.normalize_gemini_model(payload.model)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        llm.test_gemini_key(key, model=model)
    except Exception as exc:
        # Do not log the provider exception: SDK errors may contain request details.
        status_code = getattr(exc, "status_code", getattr(exc, "code", None))
        safe_detail = (
            exc.public_message if isinstance(exc, llm.GeminiAPIError)
            else "Gemini connection failed before a response was received."
        )
        logger.warning(
            "Gemini connection check failed (%s, status=%s): %s",
            type(exc).__name__, status_code if isinstance(status_code, int) else "unknown",
            safe_detail,
        )
        if isinstance(exc, llm.GeminiAPIError):
            detail = exc.public_message
        elif isinstance(exc, ModuleNotFoundError):
            detail = "Gemini support is missing from this environment. Install requirements.txt and restart the app."
        elif status_code in {401, 403}:
            detail = "Gemini rejected the key or this key does not have Gemini API access."
        elif status_code == 429:
            detail = "Gemini quota is unavailable right now. Check your Google AI Studio usage and try again."
        elif isinstance(exc, llm.GeminiNoTextError):
            detail = str(exc)
        else:
            detail = "Gemini could not connect. Check the key, network, and model access, then try again."
        raise HTTPException(
            status_code=502,
            detail=detail,
        ) from None
    from app.database import save_ai_key

    save_ai_key("gemini", key, model)
    llm.set_gemini_key(owner_id, key)
    llm.set_gemini_model(owner_id, model)
    return {
        "connected": True,
        "provider": "gemini",
        "model": model,
        "key_persists": True,
    }


@app.put("/api/ai/gemini/model", dependencies=[Depends(cost_limit("ask"))])
def update_gemini_model(payload: GeminiModelUpdate):
    """Check a different Gemini model using this owner's already-connected key."""
    from app import llm

    owner_id = require_owner_id()
    key = llm.gemini_key(owner_id)
    if not key:
        raise HTTPException(status_code=409, detail="Connect a Gemini API key first.")
    try:
        model = llm.normalize_gemini_model(payload.model)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        llm.test_gemini_key(key, model=model)
    except llm.GeminiAPIError as exc:
        logger.warning("Gemini model check failed (status=%s): %s", exc.status_code, exc.public_message)
        raise HTTPException(status_code=502, detail=exc.public_message) from None
    except llm.GeminiNoTextError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    from app.database import set_ai_key_model

    set_ai_key_model("gemini", model)
    llm.set_gemini_model(owner_id, model)
    return {"provider": "gemini", "model": model}


@app.delete("/api/ai/gemini/connect")
def disconnect_gemini():
    """Forget the signed-in owner's Gemini key: from memory and from the saved copy."""
    from app import llm
    from app.database import delete_ai_key

    delete_ai_key("gemini")
    llm.clear_gemini_key(require_owner_id())
    return {"connected": False, "provider": llm.provider()}


@app.put("/api/privacy")
def update_privacy(payload: PrivacyUpdate):
    from app.database import set_preference

    set_preference(
        "ai_enabled", "1" if payload.ai_enabled else "0",
        "Use AI: on" if payload.ai_enabled else "Use AI: off", "settings",
    )
    return privacy_overview()


@app.get("/api/notifications")
def get_notification_settings():
    from app.notifications import current_settings

    return current_settings()


@app.put("/api/notifications")
def put_notification_settings(payload: NotificationSettings):
    from app.notifications import save_settings

    values = payload.model_dump(exclude_none=True, exclude={"clear_quiet_hours"})
    if ("quiet_start" in values) != ("quiet_end" in values):
        raise HTTPException(status_code=422, detail="Set both a start and an end for quiet hours.")
    if payload.clear_quiet_hours:
        values.update(quiet_start=None, quiet_end=None)
    return save_settings(values)


@app.get("/api/quality")
def quality_overview():
    """For the team: last benchmark run, which model answers what, and the prompt versions."""
    from app import llm
    from app.database import route_summary
    from app.evals import RESULTS_PATH
    from app.prompts import _TEMPLATES

    try:
        results = json.loads(RESULTS_PATH.read_text())
        results.pop("scenarios", None)
    except (FileNotFoundError, ValueError):
        results = None
    active_model = llm.model_name() if llm.provider() else None
    return {
        "benchmark": results,
        "routes": [
            {"route": "rules", "used_for": "Intent, dates, lookups, filters, safety checks", "model": None},
            {"route": "small_model", "used_for": "Wording the rules can't place", "model": active_model},
            {"route": "main_model", "used_for": "Answers drawn from several notes, organizing", "model": active_model},
        ],
        "budget": {"history_turns": 6, "chars_per_turn": 300, "evidence_passages": 5, "evidence_chars": 6000},
        "route_stats": route_summary(),
        "route_stats_note": "Per route, from your own requests. Tokens and cost are estimates (about 4 characters a token).",
        "templates": [{"name": name, "version": version} for name, (version, _) in sorted(_TEMPLATES.items())],
    }


@app.get("/api/reminders")
def reminders_log():
    """Reminders and what the server did with each: scheduled, delivered, retrying or failed."""
    from app.reminders import reminder_log

    return reminder_log()


@app.get("/api/dashboard")
def organization_dashboard(date: Optional[str] = Query(None, alias="date")):
    try:
        return get_organization_dashboard(date)
    except Exception as exc:
        logger.exception("Failed to load organization dashboard")
        raise HTTPException(
            status_code=500,
            detail="Unable to load dashboard. Please try again.",
        ) from exc


@app.get(
    "/api/analyze/latest",
    response_model=PersistedAnalysis,
)
def get_latest_analysis():
    try:
        result = get_latest_successful_analysis()
    except Exception as exc:
        logger.exception("Failed to load latest analysis")
        raise HTTPException(
            status_code=500,
            detail="Unable to load the latest analysis. Please try again.",
        ) from exc

    if result is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return result


def _do_analyze_inbox(only_new: bool = False):
    from app import llm
    from app.organizer import merge_with_previous, notes_to_send

    run_id = None
    try:
        notes = list_notes_from_db()
        previous = get_latest_successful_analysis() if only_new and llm.available() else None
        to_send = notes_to_send(notes, previous)
        if previous and not to_send and not previous.get("is_stale"):
            return previous
        run_id = start_analysis_run()
        from app.database import DEFAULT_TOPIC_NAMES

        custom_topics = tuple(
            t["name"] for t in list_topics_from_db() if t["name"] not in DEFAULT_TOPIC_NAMES
        )
        raw_result = analyze_inbox_with_openai(to_send, custom_topics)
        if previous:
            raw_result = merge_with_previous(previous, raw_result, notes)
        result = validate_analysis_result(raw_result, notes)
        return complete_analysis_run(run_id, result)
    except Exception as exc:
        if run_id is not None:
            try:
                fail_analysis_run(run_id)
            except Exception:
                logger.exception("Failed to mark analysis run as failed")
        logger.exception("Failed to analyze inbox")
        raise


@app.post("/api/analyze", dependencies=[Depends(cost_limit("analyze"))])
def analyze_inbox(
    only_new: bool = False,
    async_job: bool = False,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
):
    """Organize the inbox. With only_new and a model set up, only new or edited notes go to the model.
    With async_job=True, enqueues to the durable relational job queue."""
    from app.services import IdempotencyConflictError, IdempotencyService, JobService

    owner_id = require_owner_id()
    if idempotency_key:
        req_hash = IdempotencyService.hash_request("POST", "/api/analyze", {"only_new": only_new, "async_job": async_job})
        try:
            cached = IdempotencyService.get_cached_response(owner_id, idempotency_key, "/api/analyze", req_hash)
            if cached:
                return cached[1]
        except IdempotencyConflictError as err:
            raise HTTPException(status_code=422, detail=str(err))

    if async_job:
        job = JobService.enqueue(
            job_type="ai_analysis",
            payload={"only_new": only_new},
            owner_user_id=owner_id,
            idempotency_key=idempotency_key,
        )
        res = {"status": "enqueued", "job_id": job["id"], "run_at": job["run_at"]}
        if idempotency_key:
            IdempotencyService.save_response(owner_id, idempotency_key, "/api/analyze", req_hash, 200, res)
        return res

    try:
        result = _do_analyze_inbox(only_new=only_new)
        if idempotency_key:
            IdempotencyService.save_response(owner_id, idempotency_key, "/api/analyze", req_hash, 200, result)
        return result
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail="Unable to analyze inbox. Please try again.",
        ) from exc


@app.get("/api/jobs")
def list_background_jobs(
    status: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=100),
):
    from app.services import JobService

    owner_id = require_owner_id()
    return JobService.list_jobs(owner_user_id=owner_id, status=status, limit=limit)


@app.post("/api/jobs/{job_id}/retry")
def retry_background_job(job_id: int):
    from app.services import JobService

    owner_id = require_owner_id()
    job = JobService.retry_job(job_id, owner_user_id=owner_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job


@app.get("/api/telemetry/ai")
def ai_usage_telemetry():
    from app.services import AIService

    owner_id = require_owner_id()
    return AIService.get_usage_summary(owner_user_id=owner_id)


@app.post("/api/items/check-duplicate")
def check_item_duplicate(payload: InboxItemCreate):
    from app.services import DuplicateDetectionService

    owner_id = require_owner_id()
    return DuplicateDetectionService.analyze_against_library(
        payload.raw_text,
        owner_id,
        include_tasks=True,
        use_llm=True,
    )


@app.post("/api/tasks/check-duplicate")
def check_task_duplicate(payload: TaskDuplicateCheckRequest):
    from app.services import DuplicateDetectionService

    owner_id = require_owner_id()
    return DuplicateDetectionService.check_task_duplicate(
        payload.text,
        owner_id,
        due_on=payload.due_on,
        exclude_task_id=payload.exclude_task_id,
    )


@app.get("/api/assessments")
def recent_capture_assessments(limit: int = Query(20, ge=1, le=100)):
    return {"assessments": list_recent_assessments(limit=limit)}


@app.get("/api/facts")
def list_personal_facts(
    fact_key: Optional[str] = Query(None),
    source_item_id: Optional[int] = Query(None),
):
    from app.services import PersonalFactService
    owner_id = require_owner_id()
    return PersonalFactService.list_facts(
        owner_id,
        fact_key=fact_key,
        source_item_id=source_item_id,
    )


@app.post("/api/facts")
def record_personal_fact(payload: dict):
    from app.services import PersonalFactService
    owner_id = require_owner_id()
    if "source_item_id" not in payload or "fact_key" not in payload or "fact_value" not in payload:
        raise HTTPException(status_code=400, detail="source_item_id, fact_key, and fact_value are required.")
    return PersonalFactService.record_fact(
        owner_user_id=owner_id,
        source_item_id=payload["source_item_id"],
        fact_key=payload["fact_key"],
        fact_value=payload["fact_value"],
        source_excerpt=payload.get("source_excerpt"),
        source_version=payload.get("source_version", 1),
        confidence=payload.get("confidence", "medium"),
        verification_status=payload.get("verification_status", "inferred"),
    )


@app.post("/api/facts/{fact_id}/confirm")
def confirm_personal_fact(fact_id: int):
    from app.services import PersonalFactService
    owner_id = require_owner_id()
    fact = PersonalFactService.confirm_fact(owner_id, fact_id)
    if fact is None:
        raise HTTPException(status_code=404, detail="Fact not found.")
    return fact


@app.post("/api/approvals/request")
def request_action_approval(payload: dict):
    from app.services import ActionApprovalService
    owner_id = require_owner_id()
    action_type = payload.get("action_type")
    if not action_type:
        raise HTTPException(status_code=400, detail="action_type is required.")
    return ActionApprovalService.request_approval(
        owner_user_id=owner_id,
        action_type=action_type,
        action_payload=payload.get("action_payload", {}),
        ttl_minutes=payload.get("ttl_minutes", 15),
    )


@app.post("/api/approvals/confirm")
def confirm_action_approval(payload: dict):
    from app.services import ActionApprovalService
    owner_id = require_owner_id()
    token = payload.get("approval_token")
    if not token:
        raise HTTPException(status_code=400, detail="Missing approval_token.")
    try:
        return ActionApprovalService.verify_and_consume_approval(
            owner_user_id=owner_id,
            approval_token=token,
            expected_action_type=payload.get("action_type"),
        )
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))


@app.post("/api/dates/parse")
def parse_date_phrase(payload: dict):
    from app.attention.dates import parse_timing_phrase
    phrase = payload.get("phrase", "")
    parsed = parse_timing_phrase(phrase)
    return {
        "original_phrase": parsed.original_phrase,
        "due_date": parsed.due_date.isoformat() if parsed.due_date else None,
        "confidence": parsed.confidence,
        "needs_confirmation": parsed.needs_confirmation,
        "normalized_iso": parsed.normalized_iso,
        "note": parsed.note,
        "clarification_prompt": parsed.clarification_prompt,
        "is_ambiguous": parsed.is_ambiguous,
    }


@app.get("/share", response_class=HTMLResponse)
def share_target():
    """Where a browser bookmarklet or the phone's Share sheet lands."""
    return (APP_DIR / "templates" / "share.html").read_text(encoding="utf-8")


@app.get("/api/ai/quota")
def get_ai_quota_status():
    from app.services.ai_quotas import AIQuotaService

    owner_id = require_owner_id()
    return AIQuotaService.get_status(owner_id)


@app.put("/api/ai/quota/policy")
def update_ai_quota_policy(payload: AiQuotaPolicyUpdate):
    from app.services.ai_quotas import AIQuotaService

    owner_id = require_owner_id()
    AIQuotaService.set_policy(
        owner_id,
        daily_call_limit=payload.daily_call_limit,
        daily_input_token_limit=payload.daily_input_token_limit,
        daily_output_token_limit=payload.daily_output_token_limit,
        monthly_token_limit=payload.monthly_token_limit,
        monthly_cost_limit_usd=payload.monthly_cost_limit_usd,
        per_feature_limits=payload.per_feature_limits,
        enabled=payload.enabled,
    )
    return AIQuotaService.get_status(owner_id)


@app.get("/api/ai/cache/stats")
def get_ai_cache_stats():
    from app.services.ai_cache import AICacheService

    owner_id = require_owner_id()
    return {"owner_user_id": owner_id, **AICacheService.stats(owner_id)}


@app.post("/api/ai/cache/invalidate")
def invalidate_ai_cache(payload: Optional[dict] = None):
    from app.services.ai_cache import AICacheService

    owner_id = require_owner_id()
    raw_features = payload.get("features") if isinstance(payload, dict) else None
    features = tuple(str(f) for f in raw_features if f) if isinstance(raw_features, list) and raw_features else None
    invalidated = AICacheService.invalidate_owner(owner_id, features=features)
    return {"owner_user_id": owner_id, "invalidated": invalidated}


@app.post("/api/ai/batches")
def create_ai_batch(payload: AiBatchCreateRequest):
    from app.services.batch_jobs import BatchJobService

    owner_id = require_owner_id()
    try:
        return BatchJobService.create_batch(
            owner_id,
            batch_type=payload.batch_type,
            item_ids=payload.item_ids,
            limit=payload.limit,
            skip_unchanged=payload.skip_unchanged,
        )
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))


@app.get("/api/ai/batches")
def list_ai_batches(limit: int = Query(default=25, ge=1, le=100)):
    from app.services.batch_jobs import BatchJobService

    owner_id = require_owner_id()
    return {"batches": BatchJobService.list_batches(owner_id, limit=limit)}


@app.get("/api/ai/batches/{batch_id}")
def get_ai_batch(batch_id: str):
    from app.services.batch_jobs import BatchJobService

    owner_id = require_owner_id()
    batch = BatchJobService.get_batch(batch_id, owner_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Batch job not found.")
    return batch


@app.post("/api/ai/batches/{batch_id}/cancel")
def cancel_ai_batch(batch_id: str):
    from app.services.batch_jobs import BatchJobService

    owner_id = require_owner_id()
    batch = BatchJobService.cancel_batch(batch_id, owner_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Batch job not found.")
    return batch


@app.post("/api/ai/batches/{batch_id}/resume")
def resume_ai_batch(batch_id: str):
    from app.services.batch_jobs import BatchJobService

    owner_id = require_owner_id()
    batch = BatchJobService.resume_batch(batch_id, owner_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Batch job not found.")
    return batch


@app.get("/manifest.webmanifest")
def web_manifest():
    return Response(
        (APP_DIR / "static" / "manifest.webmanifest").read_text(encoding="utf-8"),
        media_type="application/manifest+json",
    )


def _asset_version() -> str:
    """Changes whenever any static file or the page itself changes, so a browser can never keep old assets."""
    newest = max(
        [p.stat().st_mtime_ns for p in (APP_DIR / "static").rglob("*") if p.is_file()]
        + [(APP_DIR / "templates" / "index.html").stat().st_mtime_ns]
    )
    return format(newest // 1000, "x")


@app.get("/", response_class=HTMLResponse)
def index():
    import re

    html = (APP_DIR / "templates" / "index.html").read_text(encoding="utf-8")
    try:
        appearance = get_appearance_settings()
    except OwnerRequiredError:
        appearance = {"theme": "classic", "mode": "dark"}
    theme = appearance["theme"]
    mode = appearance["mode"]
    try:
        appearance_owner_id = require_owner_id()
    except OwnerRequiredError:
        appearance_owner_id = ""
    theme_attr = ' data-theme="light"' if theme == "cutie" or (theme == "classic" and mode == "light") else ""
    html = html.replace(
        '<html lang="en">',
        f'<html lang="en" data-workspace-theme="{theme}" data-color-mode="{mode}" data-appearance-owner-id="{appearance_owner_id}"{theme_attr}>',
    )
    version = _asset_version()
    return re.sub(
        r'(?P<attr>(?:href|src)=")(?P<url>/static/[^"?#]+\.(?:css|js))"',
        lambda m: f'{m.group("attr")}{m.group("url")}?v={version}"',
        html,
    )


# Register last so collection surrounds owner, security and schema middleware.
from app.engineering.api import router as engineering_router
from app.engineering.telemetry import RequestTelemetry
app.include_router(engineering_router)
app.add_middleware(RequestTelemetry)
