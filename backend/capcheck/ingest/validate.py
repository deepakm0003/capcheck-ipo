"""Safety checks for uploaded documents (OWASP ASVS 5.0 chapter V5, file handling).

An upload is accepted only if it is a real, unencrypted PDF within the size and page
limits and passes the virus scan. Active content (JavaScript, auto-run actions, launch
actions, embedded files, rich media, XFA forms) is removed from a sanitised copy; the
original is kept, hashed and never shown to users.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass, field

import pikepdf

from capcheck.ingest.scan import ScanResult, VirusScanner

# Keys that make a PDF do something when opened or viewed.
ACTIVE_KEYS = ("/JavaScript", "/JS", "/OpenAction", "/AA", "/Launch", "/EmbeddedFiles",
               "/RichMedia", "/XFA", "/SubmitForm", "/ImportData", "/GoToR", "/URI")


class UploadRejected(ValueError):
    """The file must not enter the system. The message is safe to show to the user."""


@dataclass(frozen=True)
class CheckedUpload:
    sha256: str
    size_bytes: int
    page_count: int
    active_content: tuple[str, ...]
    scan: ScanResult
    sanitised_pdf: bytes
    warnings: tuple[str, ...] = field(default=())


def _strip_active(pdf: pikepdf.Pdf) -> list[str]:
    """Remove active-content keys everywhere in the object graph; return what was found."""
    found: set[str] = set()
    for obj in pdf.objects:
        if isinstance(obj, pikepdf.Dictionary):
            for key in ACTIVE_KEYS:
                if key in obj:
                    found.add(key)
                    del obj[key]
    root = pdf.Root
    for key in ("/OpenAction", "/AA"):
        if key in root:
            found.add(key)
            del root[key]
    if "/Names" in root:
        names = root.Names
        for key in ("/JavaScript", "/EmbeddedFiles"):
            if key in names:
                found.add(key)
                del names[key]
    if "/AcroForm" in root and "/XFA" in root.AcroForm:
        found.add("/XFA")
        del root.AcroForm["/XFA"]
    return sorted(found)


def check_pdf(data: bytes, *, max_bytes: int, max_pages: int, scanner: VirusScanner) -> CheckedUpload:
    if not data:
        raise UploadRejected("empty file")
    if len(data) > max_bytes:
        raise UploadRejected(f"file is larger than {max_bytes // (1024 * 1024)} MB")
    if b"%PDF-" not in data[:1024]:
        raise UploadRejected("not a PDF file (missing %PDF- header)")

    scan = scanner.scan(data)
    if scan.infected:
        raise UploadRejected(f"virus scan failed: {scan.detail}")

    try:
        pdf = pikepdf.open(io.BytesIO(data))
    except pikepdf.PasswordError as exc:
        raise UploadRejected("encrypted or password-protected PDFs are not accepted") from exc
    except pikepdf.PdfError as exc:
        raise UploadRejected("the PDF structure is damaged and cannot be read safely") from exc

    with pdf:
        if pdf.is_encrypted:
            raise UploadRejected("encrypted or password-protected PDFs are not accepted")
        pages = len(pdf.pages)
        if pages == 0:
            raise UploadRejected("the PDF has no pages")
        if pages > max_pages:
            raise UploadRejected(f"the PDF has {pages} pages; the limit is {max_pages}")
        active = _strip_active(pdf)
        out = io.BytesIO()
        pdf.save(out)

    warnings = []
    if not scan.performed:
        warnings.append("virus scanner not configured; file was not scanned")
    if active:
        warnings.append("active content removed from the viewer copy: " + ", ".join(active))

    return CheckedUpload(
        sha256=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
        page_count=pages,
        active_content=tuple(active),
        scan=scan,
        sanitised_pdf=out.getvalue(),
        warnings=tuple(warnings),
    )
