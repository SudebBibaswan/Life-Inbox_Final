"""PDF upload validation and text extraction."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Optional

from pypdf import PdfReader

from app.capture.storage import MAX_PDF_BYTES

MAX_PDF_PAGES = 250

PDF_MAGIC = b"%PDF"
ALLOWED_PDF_MIMES = {
    "application/pdf",
    "application/x-pdf",
}


def _normalize_filename(filename: str) -> str:
    name = Path(filename or "document.pdf").name
    if not name or name in {".", ".."}:
        return "document.pdf"
    return name


def validate_pdf_upload(
    filename: str,
    content_type: Optional[str],
    data: bytes,
) -> str:
    """Validate upload bytes; return sanitized original filename."""
    safe_name = _normalize_filename(filename)
    if not safe_name.lower().endswith(".pdf"):
        raise ValueError("Only .pdf files are allowed.")

    if not data:
        raise ValueError("Uploaded file is empty.")

    if len(data) > MAX_PDF_BYTES:
        raise ValueError(
            f"PDF exceeds the {MAX_PDF_BYTES // (1024 * 1024)} MB upload limit."
        )

    if not data.startswith(PDF_MAGIC):
        raise ValueError("File does not look like a valid PDF.")

    if content_type:
        mime = content_type.split(";", 1)[0].strip().lower()
        if mime and mime not in ALLOWED_PDF_MIMES:
            raise ValueError(
                "Unsupported content type. Upload a PDF (application/pdf)."
            )

    return safe_name


def _title_from_filename(filename: str) -> str:
    stem = Path(filename).stem.strip()
    return stem or "PDF document"


def _page_images(page) -> list[bytes]:
    """The pictures on a page. A scanned page is usually one big picture of the paper."""
    try:
        return [image.data for image in page.images]
    except Exception:
        return []


def extract_pdf_text(
    data: bytes,
    *,
    original_filename: Optional[str] = None,
) -> dict:
    """Extract text and metadata from PDF bytes, page by page.

    Pages with real text are read directly. A page that is only a picture (a scan) is read by
    OCR when it is set up. Each page keeps its own text and where it came from, so an answer
    can say "page 2".
    """
    from app.capture.image_extract import run_ocr

    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted:
        raise ValueError(
            "This PDF is password-protected or encrypted and cannot be read."
        )
    if len(reader.pages) > MAX_PDF_PAGES:
        raise ValueError(f"PDF exceeds the {MAX_PDF_PAGES}-page processing limit.")

    meta_title = None
    if reader.metadata and reader.metadata.title:
        meta_title = str(reader.metadata.title).strip() or None

    pages: list[dict] = []
    unreadable: list[int] = []
    ocr_note: Optional[str] = None
    for number, page in enumerate(reader.pages, start=1):
        try:
            page_text = page.extract_text() or ""
        except Exception as exc:
            raise ValueError("Unable to read text from this PDF.") from exc
        cleaned = " ".join(page_text.split())
        source = "text"
        if not cleaned:
            texts = []
            for image in _page_images(page):
                result = run_ocr(image)
                ocr_note = ocr_note or result.get("note")
                if result["text"]:
                    texts.append(" ".join(result["text"].split()))
            cleaned = " ".join(texts)
            source = "ocr"
        if cleaned:
            pages.append({"page": number, "text": cleaned, "source": source})
        else:
            unreadable.append(number)

    if not pages:
        scanned = bool(unreadable) and any(_page_images(p) for p in reader.pages)
        if scanned:
            raise ValueError(
                "This PDF is a scan (pictures of pages) and OCR isn't set up, so it can't be read yet. "
                f"{ocr_note or 'Install Tesseract and pytesseract, then retry.'}"
            )
        raise ValueError(
            "No extractable text found. This PDF may be scanned or image-only."
        )

    extracted = "\n\n".join(p["text"] for p in pages).strip()
    doubts = []
    read_by_ocr = [p["page"] for p in pages if p["source"] == "ocr"]
    if read_by_ocr:
        doubts.append(f"Page{'s' if len(read_by_ocr) > 1 else ''} {', '.join(map(str, read_by_ocr))} read by OCR: check names and numbers.")
    if unreadable:
        doubts.append(f"Page{'s' if len(unreadable) > 1 else ''} {', '.join(map(str, unreadable))} had nothing readable.")

    title = meta_title or _title_from_filename(original_filename or "document.pdf")
    return {
        "title": title,
        "raw_text": extracted,
        "extracted_text": extracted,
        "mime_type": "application/pdf",
        "capture_meta": {"kind": "pdf", "page_count": len(reader.pages), "pages": pages, "doubts": doubts},
    }
