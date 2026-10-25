"""Safe OpenAI connection diagnostics; never serialize SDK request/response objects."""
import logging
import re
import traceback
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)


def redact(value, secret, limit=600):
    if value is None:
        return None
    text = str(value)
    if secret:
        text = text.replace(secret, "[REDACTED]")
    text = re.sub(r"\b(?:sk-|xkeysib-)[A-Za-z0-9_*.-]+", "[REDACTED]", text)
    text = re.sub(r"(?i)\bBearer\s+[^\s\"',}]+", "Bearer [REDACTED]", text)
    text = re.sub(r"(?i)(authorization\s*[:=]\s*)[^\r\n]+", r"\1[REDACTED]", text)
    return " ".join(text.split())[:limit]


def connection_error_response(error, secret, stage="connection_test", provider="openai"):
    import openai
    from app.assistant_ai import ConnectionTestFailure, ProbeResponseError
    if isinstance(error, ConnectionTestFailure):
        stage, error = error.stage, error.original
    provider_status = getattr(error, "status_code", None)
    body = getattr(error, "body", None)
    if not isinstance(body, dict):
        body = {}
    if isinstance(body.get("error"), dict):
        body = body["error"]
    code = redact(getattr(error, "code", None) or body.get("code"), secret, 120)
    error_type = redact(getattr(error, "type", None) or body.get("type"), secret, 120)
    message = None
    unexpected = False
    if isinstance(error, openai.APIStatusError):
        status = error.status_code
        message = redact(body.get("message") or getattr(error, "message", None), secret)
        if code in {"insufficient_quota", "billing_hard_limit_reached", "billing_not_active", "organization_usage_limit_exceeded", "quota_exhausted"}:
            category, hint = "quota", "OpenAI API quota or billing limit reached. Check API billing and project spending limits."
        elif status == 401 or code in {"api_key_invalid", "unauthenticated"}:
            category, hint = "authentication", "OpenAI rejected the API credentials. Check the OpenAI key and its project."
        elif code == "model_not_found" or status == 404:
            category, hint = "model_access", "The selected model is unavailable to this API project. Check its name and model access."
        elif status == 403:
            category, hint = "permission", "OpenAI denied permission for this request. Check project permissions and model access."
        elif status == 429:
            category, hint = "rate_limit", "OpenAI rate limit reached. Wait before retrying."
        elif status in {400, 422}:
            category, hint = "invalid_request", "OpenAI rejected the request parameters. Check the provider details below."
        else:
            category, hint = "provider_error", "OpenAI could not process the connection test. Try again later."
    elif isinstance(error, openai.APITimeoutError):
        status, category, hint = 504, "timeout", "The OpenAI request timed out. Check the connection and retry."
    elif isinstance(error, openai.APIConnectionError):
        status, category, hint = 502, "network", "Could not reach OpenAI. Check network, proxy and TLS configuration."
    elif isinstance(error, (ProbeResponseError, openai.APIResponseValidationError)):
        status, category, hint = 502, "response_validation", "OpenAI responded, but the test response could not be used."
        message = redact(getattr(error, "message", None), secret)
    else:
        status, category, hint = 500, "internal", "An internal error interrupted the AI connection test. Use the diagnostic ID to check the server log."
        unexpected = True
    diagnostic_id = uuid4().hex[:16]
    info = {"category": category, "stage": stage, "status_code": provider_status,
            "code": code, "type": error_type, "message": message,
            "exception_class": redact(type(error).__name__, secret, 100),
            "diagnostic_id": diagnostic_id, "sdk_version": version("openai")}
    # Do not log str(error), error.body, request headers, URLs, or local variables.
    logger.warning("OpenAI connection diagnostic=%s stage=%s category=%s status=%s code=%s type=%s exception=%s",
        diagnostic_id, stage, category, provider_status, code, error_type, info["exception_class"])
    if unexpected:
        frames = "\n".join(redact(f'  File "{Path(frame.filename).name}", line {frame.lineno}, in {frame.name}', secret, 500)
                           for frame in traceback.extract_tb(error.__traceback__))
        logger.error("OpenAI internal diagnostic=%s\nTraceback (most recent call last):\n%s\n%s: exception details redacted",
                     diagnostic_id, frames[:6000], info["exception_class"])
    if provider == "gemini":
        hint = hint.replace("OpenAI", "Gemini")
    detail = hint + (" Provider: " + message if message else "") + " The new key was not saved."
    return JSONResponse(status_code=status, content={"detail": detail, "ai_error": info},
                        headers={"Cache-Control": "no-store"})
