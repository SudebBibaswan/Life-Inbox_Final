"""Image / screenshot validation, OCR, and description adapters."""

from __future__ import annotations

import io
import re
import logging
import os
from pathlib import Path
from typing import Optional

from app.capture.storage import MAX_IMAGE_BYTES

logger = logging.getLogger(__name__)

ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
ALLOWED_IMAGE_MIMES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/webp",
    "image/gif",
}
MAX_IMAGE_PIXELS = 40_000_000

# Magic / signature sniffing for common image types.
_SIGNATURES: list[tuple[bytes, str, str]] = [
    (b"\x89PNG\r\n\x1a\n", "image/png", ".png"),
    (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
    (b"GIF87a", "image/gif", ".gif"),
    (b"GIF89a", "image/gif", ".gif"),
    (b"RIFF", "image/webp", ".webp"),  # refined below
]


def _normalize_filename(filename: str) -> str:
    name = Path(filename or "image.png").name
    if not name or name in {".", ".."}:
        return "image.png"
    return name


def _sniff_image(data: bytes) -> tuple[str, str]:
    if data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    for magic, mime, ext in _SIGNATURES:
        if magic != b"RIFF" and data.startswith(magic):
            return mime, ext
    raise ValueError("File does not look like a supported image (PNG/JPEG/WebP/GIF).")


def validate_image_upload(
    filename: str,
    content_type: Optional[str],
    data: bytes,
) -> tuple[str, str, str]:
    """Validate upload; return (safe_filename, detected_mime, storage_extension)."""
    safe_name = _normalize_filename(filename)
    suffix = Path(safe_name).suffix.lower()
    if suffix and suffix not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValueError(
            "Only PNG, JPEG, WebP, or GIF images are allowed."
        )

    if not data:
        raise ValueError("Uploaded file is empty.")

    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(
            f"Image exceeds the {MAX_IMAGE_BYTES // (1024 * 1024)} MB upload limit."
        )

    detected_mime, detected_ext = _sniff_image(data)

    if content_type:
        mime = content_type.split(";", 1)[0].strip().lower()
        if mime and mime not in ALLOWED_IMAGE_MIMES:
            raise ValueError(
                "Unsupported content type. Upload a PNG, JPEG, WebP, or GIF image."
            )

    if suffix and suffix != detected_ext:
        # Prefer sniffed type; keep original filename for display.
        pass

    return safe_name, detected_mime, detected_ext


def _title_from_filename(filename: str) -> str:
    stem = Path(filename).stem.strip()
    return stem or "Image capture"


def make_thumbnail_bytes(data: bytes, *, max_size: int = 640) -> bytes:
    """Create a JPEG thumbnail; raises ValueError if the image cannot be opened."""
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError(
            "Image processing is unavailable (Pillow not installed)."
        ) from exc

    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError(
                    f"Image exceeds the {MAX_IMAGE_PIXELS // 1_000_000}-megapixel processing limit."
                )
            image = image.convert("RGB")
            image.thumbnail((max_size, max_size))
            out = io.BytesIO()
            image.save(out, format="JPEG", quality=85)
            return out.getvalue()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Unable to read this image for preview.") from exc


def run_ocr(data: bytes) -> dict:
    """OCR adapter. Graceful when Tesseract/pytesseract is unconfigured.

    Returns:
        {"text": str, "provider": str, "available": bool, "note": str | None}
    """
    if os.getenv("LIFE_INBOX_DISABLE_OCR", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }:
        return {
            "text": "",
            "provider": "disabled",
            "available": False,
            "note": "OCR disabled via LIFE_INBOX_DISABLE_OCR.",
        }

    try:
        from PIL import Image
        import pytesseract
    except ImportError:
        return {
            "text": "",
            "provider": "none",
            "available": False,
            "note": "OCR not configured (install Pillow + pytesseract + Tesseract).",
        }

    try:
        with Image.open(io.BytesIO(data)) as image:
            text = pytesseract.image_to_string(image) or ""
        cleaned = "\n".join(
            line.rstrip() for line in text.splitlines()
        ).strip()
        return {
            "text": cleaned,
            "provider": "tesseract",
            "available": True,
            "note": None if cleaned else "OCR ran but found no text.",
        }
    except Exception as exc:
        logger.info("OCR failed gracefully: %s", exc)
        return {
            "text": "",
            "provider": "tesseract",
            "available": False,
            "note": f"OCR unavailable: {exc}",
        }


def describe_image(
    *,
    original_filename: str,
    mime_type: str,
    ocr_text: str,
    ocr_note: Optional[str],
) -> dict:
    """Factual-ish description adapter. Distinguishes inferred content.

    Live vision APIs are optional; default is a deterministic local summary so
    automated tests never call paid services.
    """
    if os.getenv("LIFE_INBOX_DISABLE_VISION", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }:
        return _fallback_description(
            original_filename, mime_type, ocr_text, ocr_note
        )

    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return _fallback_description(
            original_filename, mime_type, ocr_text, ocr_note
        )

    # Live vision is intentionally not invoked from the default path so tests
    # and local runs stay free of paid calls. Operators can extend this adapter.
    return _fallback_description(
        original_filename, mime_type, ocr_text, ocr_note
    )


def _fallback_description(
    original_filename: str,
    mime_type: str,
    ocr_text: str,
    ocr_note: Optional[str],
) -> dict:
    kind = "screenshot or photo"
    if mime_type == "image/png":
        kind = "PNG image (often a screenshot)"
    elif mime_type in {"image/jpeg", "image/jpg"}:
        kind = "JPEG photo/image"
    elif mime_type == "image/webp":
        kind = "WebP image"
    elif mime_type == "image/gif":
        kind = "GIF image"

    parts = [
        f"Uploaded {kind} named “{original_filename}”.",
    ]
    if ocr_text:
        preview = ocr_text.replace("\n", " ").strip()
        if len(preview) > 160:
            preview = preview[:157] + "…"
        parts.append(f"OCR found readable text starting with: {preview}")
    elif ocr_note:
        parts.append(f"OCR note: {ocr_note}")
    else:
        parts.append("No OCR text was extracted.")

    parts.append(
        "Suggested category: Media / Screenshots. "
        "Possible actions: review text, file under a topic, or create a follow-up task."
    )
    return {
        "description": " ".join(parts),
        "provider": "local_fallback",
        "inferred": True,
    }


_DATE = re.compile(
    r"\b(?:\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?(?:\s+\d{4})?"
    r"|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(?:,?\s+\d{4})?"
    r"|\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\b",
    re.I,
)
_TIME = re.compile(r"\b\d{1,2}(?::\d{2})?\s?(?:am|pm)\b|\b(?:[01]\d|2[0-3]):[0-5]\d\b", re.I)
_MONEY = re.compile(r"(?:₹|Rs\.?|\$|€|INR)\s?\d[\d,]*(?:\.\d+)?", re.I)


def image_facts(ocr_text: str) -> dict:
    """Dates, times and amounts read from the text, exactly as written (nothing is guessed)."""
    return {
        "dates": list(dict.fromkeys(m.group(0).strip() for m in _DATE.finditer(ocr_text or "")))[:5],
        "times": list(dict.fromkeys(m.group(0).strip() for m in _TIME.finditer(ocr_text or "")))[:5],
        "amounts": list(dict.fromkeys(m.group(0).strip() for m in _MONEY.finditer(ocr_text or "")))[:5],
    }


def understand_image(
    data: bytes,
    *,
    original_filename: str,
    mime_type: str,
    ocr: dict,
    fallback: dict,
) -> dict:
    """What the image shows, and what is uncertain, kept apart from the text read from it.

    The picture is only sent to a vision model when someone has turned that on
    (LIFE_INBOX_ENABLE_VISION=1) and a key is set. Otherwise it is described locally.
    """
    facts = image_facts(ocr["text"])
    doubts: list[str] = []
    if not ocr["text"]:
        doubts.append(
            "No text could be read from this image."
            + (" OCR isn't set up." if not ocr["available"] else "")
        )
    for date_text in facts["dates"]:
        if not re.search(r"\d{4}|\d{1,2}[/-]\d{1,2}[/-]\d{2}", date_text):
            doubts.append(f"“{date_text}” has no year, so the date is left unconfirmed.")
            break

    shows, source = fallback["description"], "local"
    vision_on = os.getenv("LIFE_INBOX_ENABLE_VISION", "").strip().lower() in {"1", "true", "yes"}
    from app.privacy import ai_enabled, prepare

    if vision_on and os.getenv("OPENAI_API_KEY", "").strip() and ai_enabled():
        try:
            import base64

            from app.organizer import extract_json_object
            from app.prompts import render

            prompt, template = render("image_describe", ocr_text=(ocr["text"] or "(none)")[:1500])
            prompt = prepare("image", prompt, template=template, items=1, preview=f"1 image: {original_filename}")
            from openai import OpenAI

            image_url = f"data:{mime_type};base64,{base64.b64encode(data).decode()}"
            response = OpenAI().responses.create(
                model=os.getenv("OPENAI_VISION_MODEL", os.getenv("OPENAI_MODEL", "gpt-5-mini")),
                input=[{"role": "user", "content": [
                    {"type": "input_text", "text": prompt},
                    {"type": "input_image", "image_url": image_url},
                ]}],
            )
            parsed = extract_json_object(getattr(response, "output_text", "") or "")
            if isinstance(parsed, dict) and isinstance(parsed.get("shows"), str) and parsed["shows"].strip():
                shows, source = parsed["shows"].strip()[:400], "vision"
                for item in (parsed.get("uncertain") or [])[:4]:
                    if isinstance(item, str) and item.strip():
                        doubts.append(item.strip()[:160])
        except Exception:
            logger.info("Vision description unavailable; using the local description.")
    elif ocr["text"]:
        bits = [f"date {d}" for d in facts["dates"][:2]] + [f"time {t}" for t in facts["times"][:2]]
        shows = "An image with readable text" + (f" mentioning {', '.join(bits)}." if bits else ".")
    return {"shows": shows, "source": source, "doubts": doubts, "facts": facts}


def process_image_bytes(
    data: bytes,
    *,
    original_filename: str,
    mime_type: str,
) -> dict:
    """Run thumbnail + OCR + description. Always returns a processable result."""
    # Thumbnail generation validates the image is readable.
    thumbnail = make_thumbnail_bytes(data)
    ocr = run_ocr(data)
    description = describe_image(
        original_filename=original_filename,
        mime_type=mime_type,
        ocr_text=ocr["text"],
        ocr_note=ocr.get("note"),
    )
    title = _title_from_filename(original_filename)
    ocr_text = ocr["text"]
    understood = understand_image(
        data, original_filename=original_filename, mime_type=mime_type, ocr=ocr, fallback=description
    )
    ai_description = understood["shows"] if understood["source"] == "vision" else description["description"]

    # Searchable combined body: facts first, then clearly labeled inference.
    raw_parts = []
    if ocr_text:
        raw_parts.append(ocr_text)
    raw_parts.append(f"[AI description — inferred]\n{ai_description}")
    raw_text = "\n\n".join(raw_parts)

    return {
        "title": title,
        "raw_text": raw_text,
        "extracted_text": ocr_text,
        "ai_description": ai_description,
        "mime_type": mime_type,
        "thumbnail_bytes": thumbnail,
        "ocr_provider": ocr["provider"],
        "ocr_available": ocr["available"],
        "ocr_note": ocr.get("note"),
        "description_inferred": True,
        "capture_meta": {
            "kind": "image",
            "text_found": ocr_text,
            "shows": understood["shows"],
            "shows_source": understood["source"],
            "doubts": understood["doubts"],
            "facts": understood["facts"],
        },
    }
