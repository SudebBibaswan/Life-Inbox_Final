"""Build searchable documents from inbox items."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

TOKEN_RE = re.compile(r"[a-z0-9']+")


@dataclass(frozen=True)
class TextPassage:
    item_id: int
    item_type: str
    title: str
    passage: str
    source_kind: str
    preview_url: Optional[str] = None
    created_at: Optional[str] = None
    page: Optional[int] = None
    classification: Optional[dict] = None
    extraction: Optional[dict] = None
    source_text: Optional[str] = None


def _tokenize(text: str) -> list[str]:
    return TOKEN_RE.findall(text.lower())


def _split_passages(text: str, *, max_len: int = 400) -> list[str]:
    chunks: list[str] = []
    for paragraph in re.split(r"\n\s*\n", text):
        cleaned = " ".join(paragraph.split())
        if not cleaned:
            continue
        if len(cleaned) <= max_len:
            chunks.append(cleaned)
            continue
        start = 0
        while start < len(cleaned):
            chunks.append(cleaned[start : start + max_len].strip())
            start += max_len
    return chunks


def load_passages(
    *,
    item_type: Optional[str] = None,
    processing_status: Optional[str] = None,
    item_id: Optional[int] = None,
    created_after: Optional[str] = None,
    created_before: Optional[str] = None,
) -> list[TextPassage]:
    from app.database import list_items_from_db

    items = list_items_from_db(
        item_type=item_type,
        processing_status=processing_status,
        limit=None,
        offset=0,
        item_id=item_id,
        created_after=created_after,
        created_before=created_before,
    )
    passages: list[TextPassage] = []
    for item in items:
        if item.get("processing_status") not in {None, "ready"}:
            continue
        title = item.get("title") or item.get("original_filename") or f"Item {item['id']}"
        preview_url = None
        if item.get("item_type") == "pdf" and item.get("storage_path"):
            preview_url = f"/api/items/{item['id']}/file"
        elif item.get("item_type") == "url" and item.get("source_url"):
            preview_url = item["source_url"]

        pages = (item.get("capture_meta") or {}).get("pages") if item.get("item_type") == "pdf" else None
        if pages:
            # A PDF is searched page by page, so an answer can point at the page it came from.
            for page in pages:
                label = "scanned page (OCR)" if page.get("source") == "ocr" else "page text"
                for chunk in _split_passages(page["text"]):
                    passages.append(
                        TextPassage(
                            item_id=item["id"],
                            item_type="pdf",
                            title=title,
                            passage=chunk,
                            source_kind=f"{label}, page {page['page']}",
                            preview_url=f"/api/items/{item['id']}/file#page={page['page']}",
                            created_at=item.get("created_at"),
                            page=page["page"],
                            classification=item.get("classification"),
                            extraction=item.get("extraction"),
                            source_text=page["text"],
                        )
                    )
            continue

        fields: list[tuple[str, str, str]] = []
        if item.get("raw_text"):
            fields.append(("original", item["raw_text"], "original text"))
        if item.get("extracted_text") and item.get("extracted_text") != item.get(
            "raw_text"
        ):
            fields.append(("extracted", item["extracted_text"], "extracted text"))
        if not fields and item.get("raw_text"):
            fields.append(("original", item["raw_text"], "original text"))

        for kind, body, label in fields:
            for chunk in _split_passages(body):
                passages.append(
                    TextPassage(
                        item_id=item["id"],
                        item_type=item["item_type"],
                        title=title,
                        passage=chunk,
                        source_kind=label,
                        preview_url=preview_url,
                        created_at=item.get("created_at"),
                        classification=item.get("classification"),
                        extraction=item.get("extraction"),
                        source_text=body,
                    )
                )

        for upd in item.get("updates") or []:
            upd_text = (upd.get("content") or "").strip()
            if upd_text:
                created_date = (upd.get("created_at") or "")[:10]
                utype = (upd.get("update_type") or "update").lower()
                if utype == "correction":
                    base_kind = "note correction"
                    title_suffix = "Correction"
                elif utype == "conflict_resolution":
                    base_kind = "conflict resolution"
                    title_suffix = "Resolution"
                elif utype == "status_update":
                    base_kind = "status update"
                    title_suffix = "Status Update"
                else:
                    base_kind = "note update"
                    title_suffix = "Update"
                upd_label = f"{base_kind} ({created_date})" if created_date else base_kind
                for chunk in _split_passages(upd_text):
                    passages.append(
                        TextPassage(
                            item_id=item["id"],
                            item_type=item["item_type"],
                            title=f"{title} ({title_suffix})",
                            passage=chunk,
                            source_kind=upd_label,
                            preview_url=preview_url,
                            created_at=upd.get("created_at") or item.get("created_at"),
                            classification=item.get("classification"),
                            extraction=item.get("extraction"),
                            source_text=upd_text,
                        )
                    )
    return passages


def passages_to_dict(passage: TextPassage) -> dict:
    return {
        "item_id": passage.item_id,
        "item_type": passage.item_type,
        "title": passage.title,
        "passage": passage.passage,
        "source_kind": passage.source_kind,
        "preview_url": passage.preview_url,
        "created_at": passage.created_at,
        "page": passage.page,
    }
