from io import BytesIO

import pytest


def test_scanned_pdf_page_count_is_bounded():
    from pypdf import PdfWriter

    from app.capture.pdf_extract import MAX_PDF_PAGES, extract_pdf_text

    writer = PdfWriter()
    for _ in range(MAX_PDF_PAGES + 1):
        writer.add_blank_page(width=72, height=72)
    data = BytesIO()
    writer.write(data)

    with pytest.raises(ValueError, match="page processing limit"):
        extract_pdf_text(data.getvalue(), original_filename="many-pages.pdf")


def test_image_thumbnail_rejects_extreme_pixel_dimensions(monkeypatch):
    from PIL import Image

    from app.capture.image_extract import MAX_IMAGE_PIXELS, make_thumbnail_bytes

    class OversizedImage:
        width = MAX_IMAGE_PIXELS + 1
        height = 1

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def convert(self, *_args):
            raise AssertionError("oversized image should be rejected before conversion")

    monkeypatch.setattr(Image, "open", lambda *_args, **_kwargs: OversizedImage())
    with pytest.raises(ValueError, match="processing limit"):
        make_thumbnail_bytes(b"image data")
