"""PDF se text nikalna, page number ke saath.

Scanned PDF (sirf photo) mein text nahi hota. OCR abhi nahi hai, to aisi
file "no_text" status ke saath dikhegi.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

from pypdf import PdfReader
from pypdf.errors import PdfReadError


class NotAPdf(Exception):
    """File PDF nahi hai ya kharab hai."""


@dataclass(frozen=True)
class Page:
    number: int  # 1 se shuru, jaise PDF viewer mein
    text: str


def looks_like_pdf(data: bytes) -> bool:
    # Har PDF "%PDF-" se shuru hoti hai (pehle 1 KB mein kahin).
    return b"%PDF-" in data[:1024]


def extract_pages(data: bytes) -> list[Page]:
    if not looks_like_pdf(data):
        raise NotAPdf("Ye PDF file nahi lagti.")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            # Bina password wali "encrypted" PDFs khul jaati hain; baaki nahi.
            if not reader.decrypt(""):
                raise NotAPdf("PDF password se band hai.")
        pages = []
        for i, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            pages.append(Page(number=i, text=text))
        return pages
    except NotAPdf:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError) as exc:
        raise NotAPdf("PDF padhi nahi ja saki (file kharab ho sakti hai).") from exc
