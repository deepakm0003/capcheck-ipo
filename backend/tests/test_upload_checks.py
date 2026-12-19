import io

import pikepdf
import pytest

from capcheck.ingest.scan import ClamdScanner, NoScanner, ScanResult
from capcheck.ingest.validate import UploadRejected, check_pdf

LIMITS = dict(max_bytes=5 * 1024 * 1024, max_pages=10, scanner=NoScanner())


def make_pdf(pages: int = 1, *, javascript: bool = False, attachment: bool = False,
             encrypt: bool = False) -> bytes:
    pdf = pikepdf.new()
    for _ in range(pages):
        pdf.add_blank_page()
    if javascript:
        action = pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert(1)")))
        pdf.Root.OpenAction = action
        pdf.pages[0].obj.AA = pikepdf.Dictionary(O=action)
    if attachment:
        pdf.attachments["payload.exe"] = pikepdf.AttachedFileSpec(pdf, b"MZ fake")
    out = io.BytesIO()
    if encrypt:
        pdf.save(out, encryption=pikepdf.Encryption(owner="o", user="u"))
    else:
        pdf.save(out)
    return out.getvalue()


def test_clean_pdf_accepted():
    data = make_pdf(3)
    result = check_pdf(data, **LIMITS)
    assert result.page_count == 3
    assert result.active_content == ()
    assert len(result.sha256) == 64
    assert "virus scanner not configured" in result.warnings[0]


def test_javascript_and_auto_actions_removed():
    result = check_pdf(make_pdf(javascript=True), **LIMITS)
    assert "/OpenAction" in result.active_content
    with pikepdf.open(io.BytesIO(result.sanitised_pdf)) as clean:
        assert "/OpenAction" not in clean.Root
        assert "/AA" not in clean.pages[0].obj


def test_inline_link_actions_removed():
    """An annotation whose action is written inline (a direct object) is cleaned too."""
    pdf = pikepdf.new()
    pdf.add_blank_page()
    js = pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Link, Rect=[0, 0, 100, 100],
                            A=pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert(1)")))
    uri = pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Link, Rect=[0, 100, 100, 200],
                             A=pikepdf.Dictionary(S=pikepdf.Name.URI, URI=pikepdf.String("https://evil.example")))
    launch = pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Link, Rect=[0, 200, 100, 300],
                                A=pikepdf.Dictionary(S=pikepdf.Name.Launch, F=pikepdf.String("cmd.exe")))
    pdf.pages[0].Annots = pdf.make_indirect(pikepdf.Array([js, uri, launch]))
    out = io.BytesIO()
    pdf.save(out)
    result = check_pdf(out.getvalue(), **LIMITS)
    assert {"/A /JavaScript", "/A /URI", "/A /Launch"} <= set(result.active_content)
    for needle in (b"app.alert", b"evil.example", b"cmd.exe"):
        assert needle not in result.sanitised_pdf
    with pikepdf.open(io.BytesIO(result.sanitised_pdf)) as clean:
        assert all("/A" not in a for a in clean.pages[0].Annots)


def test_embedded_files_removed():
    result = check_pdf(make_pdf(attachment=True), **LIMITS)
    assert "/EmbeddedFiles" in result.active_content
    with pikepdf.open(io.BytesIO(result.sanitised_pdf)) as clean:
        assert len(clean.attachments) == 0


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "empty"),
        (b"MZ\x90\x00 this is an exe renamed to .pdf", "not a PDF"),
        (b"%PDF-1.7\nthis is not a real pdf\n%%EOF", "damaged"),
        (make_pdf(3)[:-40], "incomplete"),  # a download cut off before the end
    ],
)
def test_bad_files_rejected(data, message):
    with pytest.raises(UploadRejected, match=message):
        check_pdf(data, **LIMITS)


def test_padding_after_the_end_is_accepted():
    assert check_pdf(make_pdf(2) + b"\r\n" + b"\x00" * 8192, **LIMITS).page_count == 2


def test_encrypted_pdf_rejected():
    with pytest.raises(UploadRejected, match="encrypted"):
        check_pdf(make_pdf(encrypt=True), **LIMITS)


def test_page_limit():
    with pytest.raises(UploadRejected, match="limit is 10"):
        check_pdf(make_pdf(11), **LIMITS)


def test_size_limit():
    with pytest.raises(UploadRejected, match="larger than"):
        check_pdf(make_pdf(1), max_bytes=100, max_pages=10, scanner=NoScanner())


def test_infected_file_rejected():
    class Infected:
        def scan(self, data):
            return ScanResult(True, True, "Eicar-Test-Signature")

    with pytest.raises(UploadRejected, match="Eicar"):
        check_pdf(make_pdf(), max_bytes=5 * 1024 * 1024, max_pages=10, scanner=Infected())


def test_a_scanner_that_does_not_answer_refuses_the_file():
    """Too slow or unreachable: the file is refused with a reason, never accepted and never a crash."""
    import socket

    with socket.create_server(("127.0.0.1", 0)) as silent:
        port = silent.getsockname()[1]
        slow = ClamdScanner("127.0.0.1", port, timeout=0.2).scan(b"%PDF-1.7")
    gone = ClamdScanner("127.0.0.1", port, timeout=0.2).scan(b"%PDF-1.7")
    for result in (slow, gone):
        assert result.infected and "did not answer" in result.detail
