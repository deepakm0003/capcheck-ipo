"""The one-step flow: upload everything (files or links), CapCheck tells the documents apart,
reads them in order, and returns the results with what a person still has to do."""

import os

import httpx
import pymupdf
import pytest

from capcheck.api import main
from capcheck.pipeline.classify import classify
from capcheck.pipeline.links import Downloaded, LinkRefused, check_link, fetch_pdf
from tests.anchor_pdf import letter_pdf, nse_pdf
from tests.helpers import new_ipo

PUBLIC = "../../data_pack/public"
PUBLIC_IP = lambda host: ["93.184.216.34"]  # noqa: E731 - a stand-in resolver: no DNS in tests


def _pdf(*lines: str, pages: int = 1) -> bytes:
    doc = pymupdf.open()
    for _ in range(pages):
        page = doc.new_page(width=595, height=842)
        y = 60
        for line in lines:
            page.insert_text((60, y), line, fontsize=9)
            y += 14
    return doc.tobytes()


# --- telling documents apart -----------------------------------------------------------

def test_classifies_from_the_documents_own_words():
    assert classify(letter_pdf()).doc_type == "anchor_letter"
    assert classify(nse_pdf()).doc_type == "nse_post_anchor"
    ad = _pdf("THIS IS A PUBLIC ANNOUNCEMENT FOR INFORMATION PURPOSES ONLY",
              "Price band of Rs 665 to Rs 700 per equity share")
    assert classify(ad).doc_type == "price_band_ad"
    rhp = _pdf("RED HERRING PROSPECTUS Dated October 10, 2026", "100% Book Built Offer", pages=120)
    assert classify(rhp).doc_type == "rhp"
    abridged = _pdf("IN THE NATURE OF ABRIDGED PROSPECTUS", "see page 21 of the Red Herring Prospectus", pages=13)
    assert classify(abridged).doc_type == "abridged_prospectus"  # not the RHP it cites
    pre = _pdf("National Stock Exchange of India Limited", "Security Parameters (Pre Anchor) - Example Limited")
    assert classify(pre).doc_type == "nse_pre_anchor"


def test_an_unknown_file_is_a_guess_the_person_confirms():
    blank = _pdf("Minutes of a meeting")
    c = classify(blank, "Tonbo price band.pdf")
    assert (c.doc_type, c.sure) == ("price_band_ad", False) and "file name" in c.reason
    assert classify(blank, "notes.pdf").doc_type == "other"


@pytest.mark.skipif(not os.path.isdir(PUBLIC), reason="Tonbo public documents not downloaded")
def test_classifies_the_real_tonbo_documents():
    expected = {"Tonbo_RHP.pdf": "rhp", "Tonbo_Price_Band_Ad.pdf": "price_band_ad",
                "Tonbo_Abridged_Prospectus.pdf": "abridged_prospectus",
                "Anchor_Intimation_Letter.pdf": "anchor_letter",
                "POSTANCHOR_PARAMETERS_TONBO.pdf": "nse_post_anchor",
                "Issue_Information_NSE_India.pdf": "nse_post_anchor"}
    for name, kind in expected.items():
        path = os.path.join(PUBLIC, name)
        if os.path.exists(path):
            c = classify(open(path, "rb").read(), name)
            assert (name, c.doc_type, c.sure) == (name, kind, True)
            assert c.issuer == ("Tonbo Imaging India Limited" if kind in ("rhp", "price_band_ad",
                                                                         "abridged_prospectus") else None)


def test_the_company_is_named_from_the_offer_documents_cover():
    rhp = _pdf("RED HERRING PROSPECTUS Dated October 10, 2026", "EXAMPLE PRECISION (INDIA) LIMITED",
               "Our Company was incorporated as Example Precision Private Limited", pages=120)
    assert classify(rhp).issuer == "Example Precision (India) Limited"
    numbered = _pdf("RED HERRING PROSPECTUS", "1. SOME FUND MANAGEMENT LIMITED", pages=120)
    assert classify(numbered).issuer is None  # a numbered list entry is not the issuer
    assert classify(letter_pdf()).issuer is None  # only offer documents name the IPO


# --- links -------------------------------------------------------------------------------

def test_links_are_checked_before_any_request():
    assert check_link("https://www.sebi.gov.in/filings/rhp.pdf", PUBLIC_IP) == "www.sebi.gov.in"
    for url, words in [("http://www.sebi.gov.in/x.pdf", "https"),
                       ("https://user:pw@example.com/x.pdf", "user name"),
                       ("https://example.com:8443/x.pdf", "port")]:
        with pytest.raises(LinkRefused, match=words):
            check_link(url, PUBLIC_IP)
    with pytest.raises(LinkRefused, match="private or internal"):
        check_link("https://intranet.example.com/x.pdf", lambda h: ["10.0.0.5"])
    with pytest.raises(LinkRefused, match="private or internal"):
        check_link("https://metadata.example.com/", lambda h: ["169.254.169.254"])
    with pytest.raises(LinkRefused) as nse:
        check_link("https://nsearchives.nseindia.com/content/ipo/x.pdf", PUBLIC_IP)
    assert nse.value.manual and "browser" in str(nse.value)


def test_download_follows_checked_redirects_and_only_takes_a_pdf():
    pdf = _pdf("RED HERRING PROSPECTUS")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/moved":
            return httpx.Response(302, headers={"location": "https://cdn.example.com/files/Tonbo_RHP.pdf"})
        if request.url.path == "/inside":
            return httpx.Response(302, headers={"location": "https://internal.example.com/secret.pdf"})
        if request.url.path == "/page":
            return httpx.Response(200, content=b"<html>please enable javascript</html>")
        return httpx.Response(200, content=pdf)

    def resolve(host):
        return ["10.1.2.3"] if host.startswith("internal") else ["93.184.216.34"]

    t = httpx.MockTransport(handler)
    got = fetch_pdf("https://www.example.com/moved", max_bytes=10_000_000, transport=t, resolve=resolve)
    assert got.data == pdf and got.file_name == "Tonbo_RHP.pdf" and got.url == "https://www.example.com/moved"
    assert got.final_url == "https://cdn.example.com/files/Tonbo_RHP.pdf"
    with pytest.raises(LinkRefused, match="private or internal"):
        fetch_pdf("https://www.example.com/inside", max_bytes=10_000_000, transport=t, resolve=resolve)
    with pytest.raises(LinkRefused, match="did not return a PDF"):
        fetch_pdf("https://www.example.com/page", max_bytes=10_000_000, transport=t, resolve=resolve)
    with pytest.raises(LinkRefused, match="larger than"):
        fetch_pdf("https://www.example.com/big.pdf", max_bytes=100, transport=t, resolve=resolve)



def test_download_retries_once_when_the_site_does_not_answer():
    pdf, calls = _pdf("RED HERRING PROSPECTUS"), []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if len(calls) == 1:
            raise httpx.ConnectError("connection reset", request=request)
        return httpx.Response(200, content=pdf)

    t = httpx.MockTransport(handler)
    got = fetch_pdf("https://www.sebi.gov.in/a.pdf", max_bytes=10_000_000, transport=t,
                    resolve=lambda h: ["93.184.216.34"], retry_after_s=0)
    assert got.data == pdf and len(calls) == 2

    def always_down(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(httpx.TransportError):
        fetch_pdf("https://www.sebi.gov.in/a.pdf", max_bytes=10_000_000, transport=httpx.MockTransport(always_down),
                  resolve=lambda h: ["93.184.216.34"], retry_after_s=0)


# --- the API -------------------------------------------------------------------------------

def _upload(client, ipo_id, data, name, **form):
    return client.post(f"/api/ipos/{ipo_id}/documents", files={"file": (name, data, "application/pdf")},
                       data={"confidentiality": "public", **form})


def test_upload_without_a_type_is_classified_and_keeps_its_source(env):
    client, *_ = env
    ipo_id = new_ipo(client)
    r = _upload(client, ipo_id, nse_pdf(), "parameters.pdf", source_url="https://www.nseindia.com/issue/x")
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["doc_type"] == "nse_post_anchor" and doc["classified"]["sure"] is True
    assert doc["source_url"] == "https://www.nseindia.com/issue/x" and doc["retrieved_at"]
    typed = _upload(client, ipo_id, letter_pdf(), "letter.pdf", doc_type="other").json()
    assert typed["doc_type"] == "other" and typed["classified"] is None  # a type the person chose is kept
    bad = _upload(client, ipo_id, _pdf("x"), "x.pdf", source_url="file:///etc/passwd")
    assert bad.status_code == 422


def test_link_download(env, monkeypatch):
    client, _, audit, _ = env
    ipo_id = new_ipo(client)
    # NSE is refused before any request is made.
    nse = client.post(f"/api/ipos/{ipo_id}/documents/from-link", json={"url": "https://www.nseindia.com/x.pdf"})
    assert nse.status_code == 422 and nse.json()["detail"]["manual"] is True
    assert audit.store.all()[-1].action == "link_refused"
    monkeypatch.setattr(main, "fetch_pdf", lambda url, max_bytes: Downloaded(
        data=letter_pdf(), url=url, final_url=url, file_name="Anchor Letter.pdf"))
    r = client.post(f"/api/ipos/{ipo_id}/documents/from-link", json={"url": "https://www.bseindia.com/x.pdf"})
    assert r.status_code == 201, r.text
    assert r.json()["doc_type"] == "anchor_letter" and r.json()["source_url"] == "https://www.bseindia.com/x.pdf"


def test_run_everything_reads_in_order_and_returns_results(env):
    client, repo, *_ = env
    ipo_id = new_ipo(client)
    nse = _upload(client, ipo_id, nse_pdf(), "nse.pdf").json()  # uploaded first, read last
    letter = _upload(client, ipo_id, letter_pdf(), "letter.pdf").json()
    _upload(client, ipo_id, _pdf("Minutes of a meeting"), "minutes.pdf", doc_type="other")
    r = client.post(f"/api/ipos/{ipo_id}/run")
    assert r.status_code == 202, r.text
    run = r.json()
    assert [j["document_id"] for j in run["jobs"]] == [letter["id"], nse["id"]]  # anchor letter before NSE
    assert [s["file_name"] for s in run["skipped"]] == ["minutes.pdf"]
    assert all(client.get(f"/api/jobs/{j['id']}").json()["status"] == "done" for j in run["jobs"])
    again = client.post(f"/api/ipos/{ipo_id}/run").json()
    assert again["jobs"] == [] and {s["why"] for s in again["skipped"]} >= {"already done"}

    res = client.get(f"/api/ipos/{ipo_id}/results").json()
    assert res["running"] == 0 and len(res["documents"]) == 3 and len(res["jobs"]) == 2
    needed = {n["doc_type"]: n for n in res["needed"]}
    assert needed["rhp"]["required"] and not needed["rhp"]["have"] and needed["anchor_letter"]["have"]
    assert "browser" in needed["nse_post_anchor"]["how"]
    assert sum(res["counts"].values()) == len(repo.latest_fields(repo.list_documents(main.UUID(ipo_id))[0].ipo_id))
    assert "Credit rating" in res["inputs_missing"] and res["conclusion"]
    assert res["approval"].startswith("Draft")


def test_classify_without_storing(env):
    client, repo, *_ = env
    ipo_id = new_ipo(client)
    r = client.post(f"/api/ipos/{ipo_id}/documents/classify",
                    files={"file": ("letter.pdf", letter_pdf(), "application/pdf")})
    assert r.status_code == 200 and r.json() == {"doc_type": "anchor_letter", "sure": True,
                                                 "reason": "reads as the issuer's letter to the exchanges on the "
                                                           "anchor allocation", "issuer": None}
    assert client.get(f"/api/ipos/{ipo_id}/documents").json() == []
    bad = client.post(f"/api/ipos/{ipo_id}/documents/classify", files={"file": ("x.pdf", b"hello", "application/pdf")})
    assert bad.status_code == 422


def test_quick_check_classifies_before_any_ipo_exists(env):
    client, repo, *_ = env
    before = len(repo.list_ipos())
    rhp = _pdf("RED HERRING PROSPECTUS Dated October 10, 2026", "EXAMPLE PRECISION LIMITED", pages=120)
    r = client.post("/api/documents/classify", files={"file": ("rhp.pdf", rhp, "application/pdf")})
    assert r.status_code == 200 and r.json()["doc_type"] == "rhp" and r.json()["issuer"] == "Example Precision Limited"
    assert len(repo.list_ipos()) == before  # nothing is created or stored until the maker asks for results
    bad = client.post("/api/documents/classify", files={"file": ("x.pdf", b"hello", "application/pdf")})
    assert bad.status_code == 422
