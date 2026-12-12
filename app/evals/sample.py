"""Eval ke liye ek chhoti nakli (fictional) PDF: "eval-sample.pdf".

Isme 4 pages hain, har page par alag fact, taaki test check kar sake ki
agent ne sahi page ka naam liya. Project Mango kaalpanik hai.
"""

from __future__ import annotations

SAMPLE_FILENAME = "eval-sample.pdf"

SAMPLE_PAGES = [
    "Project Mango Plan (eval sample, kaalpanik)\n"
    "Page 1: Budget\n"
    "Project Mango ka total budget 12 lakh rupaye hai.\n"
    "Isme 7 lakh shooting ke liye aur 5 lakh editing ke liye rakhe gaye hain.",
    "Page 2: Timeline\n"
    "Project Mango ki launch date 15 March 2027 hai.\n"
    "Pehla teaser 1 February 2027 ko aayega.",
    "Page 3: Team\n"
    "Project Mango ka team lead Imran hai.\n"
    "Camera team mein 4 log hain. Editor ka naam Sana hai.",
    "Page 4: Risk\n"
    "Sabse bada risk barish hai, kyunki shooting July mein outdoor hogi.\n"
    "Backup plan: Lucknow ke ek indoor studio mein shooting.",
]


def make_pdf(pages: list[str]) -> bytes:
    """Har string ek page. Asli PDF banata hai jo pypdf padh sake (sirf ASCII text)."""
    objs: list[bytes] = []
    n = len(pages)
    page_ids = [3 + i * 2 for i in range(n)]
    font_id = 3 + n * 2
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{p} 0 R" for p in page_ids)
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode())
    for i, text in enumerate(pages):
        content_id = page_ids[i] + 1
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>".encode()
        )
        lines = []
        y = 740
        for line in text.split("\n"):
            safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            lines.append(f"BT /F1 11 Tf 40 {y} Td ({safe}) Tj ET")
            y -= 14
        stream = "\n".join(lines).encode("latin-1")
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def sample_pdf_bytes() -> bytes:
    return make_pdf(SAMPLE_PAGES)
