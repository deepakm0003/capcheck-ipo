"""Local OCR of scanned pages: the engine's words become page words, a value read that way is
held at AMBER until a document with a text layer agrees, and nothing read from a scan reaches
a model. The scanned pages here are synthetic; the Tonbo newspaper scans are used when present."""

import os
from decimal import Decimal
from uuid import uuid4

import pytest

from capcheck.domain.numbers import Unit
from capcheck.domain.records import Confidence, ExtractedField, SourceRef, ValidationStatus
from capcheck.extract.candidates import Candidate, FieldSpec, load_specs
from capcheck.extract.verify import OCR_ONLY, FieldResult, mark_ocr, to_records, verify
from capcheck.llm.background import material_for
from capcheck.llm.label_check import label_map_for
from capcheck.pdf.model import Page, Word
from capcheck.pdf.ocr import (
    OCRUnavailable,
    ocr_clean,
    ocr_dpi,
    parse_tsv,
    tesseract_version,
    words_from_ocr,
)
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
from capcheck.pipeline.extraction import analyse_pdf, cross_check_documents, default_ocr
from capcheck.store.repo import DocumentRecord, InMemoryRepository, IPORecord
from tests.scan_pdf import HEIGHT as HEIGHT_PT
from tests.scan_pdf import FakeOCR, scan_pdf, text_pdf, words_of

PUBLIC = "../../data_pack/public"
SCANS = [f"{PUBLIC}/Tonbo_Price_Band_Ad_FE_scan.pdf", f"{PUBLIC}/Tonbo_Price_Band_Ad_Jansatta_scan.pdf"]
HAVE_SCANS = all(os.path.exists(p) for p in SCANS)
HAVE_TESSERACT = tesseract_version() is not None

# The headline of a price band advertisement as Tesseract reads it: the rupee sign comes out
# as "%" or "~". Every figure is the Tonbo one as printed in the public advertisement.
AD = [["PRICE BAND: %665.00 TO ~700.00 PER EQUITY SHARE BEARING FACE VALUE OF %2 EACH.",
       "THE FLOOR PRICE IS 332.50 TIMES OF THE FACE VALUE OF THE EQUITY SHARES AND THE CAP PRICE IS",
       "350.00 TIMES OF THE FACE VALUE OF THE EQUITY SHARES.",
       "BIDS CAN BE MADE FOR A MINIMUM OF 21 EQUITY SHARES OF FACE VALUE OF % 2 EACH AND IN MULTIPLES",
       "BID/OFFER OPENS ON : THURSDAY, OCTOBER 15, 2026",
       "BID/OFFER CLOSES ON : MONDAY, OCTOBER 19, 2026"]]

TSV = "\n".join([
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
    "1\t1\t0\t0\t0\t0\t0\t0\t2480\t3508\t-1\t",
    "4\t1\t1\t1\t1\t0\t100\t200\t900\t40\t-1\t",
    "5\t1\t1\t1\t1\t1\t100\t200\t180\t40\t96.5\tPRICE",
    "5\t1\t1\t1\t1\t2\t300\t200\t170\t40\t95.0\tBAND:",
    "5\t1\t1\t1\t1\t3\t500\t200\t220\t44\t41.2\t%665.00",
    "5\t1\t1\t1\t1\t4\t740\t200\t60\t40\t90.0\tTO",
    "5\t1\t1\t1\t1\t5\t820\t200\t220\t44\t63.0\t~700.00",
    "5\t1\t1\t1\t2\t1\t100\t260\t40\t40\t88.0\t~",
    "5\t1\t1\t1\t2\t2\t160\t260\t30\t40\t92.0\t2",
    "5\t1\t1\t1\t2\t3\t200\t260\t60\t40\t92.0\tEACH",
    "5\t1\t1\t1\t2\t4\t300\t260\t40\t40\t92.0\t(=",
    "5\t1\t1\t1\t2\t5\t350\t260\t40\t40\t92.0\tin",
    "5\t1\t1\t1\t2\t6\t400\t260\t90\t40\t92.0\tmillion)",
    "5\t1\t1\t1\t2\t7\t500\t260\t90\t40\t92.0\t$700.00",
    "5\t1\t1\t1\t2\t8\t600\t260\t90\t40\t92.0\t35%",
    "5\t1\t1\t1\t2\t9\t700\t260\t10\t40\t95.0\t ",
    "5\t1\t1\t1\t2\t10\t720\t260\t10\t40\t-1\tnoise",
])


# --- the engine's output -------------------------------------------------------------------

def test_tsv_words_carry_boxes_lines_and_confidence():
    words = parse_tsv(TSV)
    assert [w.text for w in words][:5] == ["PRICE", "BAND:", "%665.00", "TO", "~700.00"]
    assert words[2].bbox == (500, 200, 720, 244) and words[2].conf == 41.2 and words[2].line == (1, 1, 1)
    assert words[5].line == (1, 1, 2)
    assert all(w.text.strip() and w.conf >= 0 for w in words)  # blank and unscored rows are dropped


def test_tsv_with_other_columns_is_refused():
    with pytest.raises(OCRUnavailable):
        parse_tsv("a\tb\n1\t2")


def test_words_are_scaled_to_points_and_the_rupee_glyph_is_restored():
    words = words_from_ocr(parse_tsv(TSV), 72 / 300)
    texts = [w.text for w in words]
    assert texts == ["PRICE", "BAND:", "₹665.00", "TO", "₹700.00", "₹", "2", "EACH", "(₹", "in", "million)",
                     "$700.00", "35%"]
    assert [round(v, 2) for v in words[2].bbox] == [120.0, 48.0, 172.8, 58.56] and words[2].conf == 41.2
    assert [w.line_no for w in words] == [0] * 5 + [1] * 8
    assert ocr_clean("¢700.00") == "₹700.00" and ocr_clean("(%665,00)") == "(₹665,00)"
    assert ocr_clean("$700.00") == "$700.00" and ocr_clean("£5") == "£5"  # a real currency sign stays


def test_render_resolution_suits_the_page_size():
    assert ocr_dpi(595) == 363  # A4: about 3000 px wide
    assert ocr_dpi(1500) == 150  # a full newspaper page, already large
    assert ocr_dpi(300) == 400 and ocr_dpi(0) == 300


# --- the PDF backend -----------------------------------------------------------------------

def test_a_scan_is_read_by_the_engine_and_marked():
    engine = FakeOCR(words_of(text_pdf(AD)), misread={"BAND:": "BAND;"})
    with PyMuPDFBackend(scan_pdf(AD), ocr=engine) as backend:
        page = backend.read_page(0)
    assert page.ocr and page.ocr_engine == "fake-ocr 1.0" and page.ocr_confidence == 91.0
    assert not page.needs_ocr and engine.calls == 1
    assert "PRICE BAND; ₹665.00 TO ₹700.00" in page.text  # the misread stays; the glyph is restored
    assert all(w.conf == 91.0 for w in page.words)
    first = page.words[0]
    assert 55 < first.bbox[0] < 65 and 75 < first.bbox[1] < 95  # where the text layer put it, in points


def test_without_an_engine_a_scan_stays_unread():
    with PyMuPDFBackend(scan_pdf(AD)) as backend:
        page = backend.read_page(0)
    assert page.needs_ocr and not page.ocr and page.words == []


def test_an_engine_failure_leaves_the_page_unread(caplog):
    class Broken:
        name = "broken"

        def read(self, png):
            raise OCRUnavailable("no language data")

    with PyMuPDFBackend(scan_pdf(AD), ocr=Broken()) as backend:
        page = backend.read_page(0)
    assert page.needs_ocr and not page.ocr and "no language data" in caplog.text


def test_a_scan_drawn_smaller_than_the_sheet_is_still_read():
    """A filing that draws each scanned page at about 70% of the sheet: the picture covers a
    little under half of it, and the page has no text at all."""
    engine = FakeOCR(words_of(text_pdf(AD)))
    with PyMuPDFBackend(scan_pdf(AD, frame=0.68), ocr=engine) as backend:
        page = backend.read_page(0)
    assert 0.45 < page.image_coverage < 0.5
    assert page.ocr and engine.calls == 1 and "PRICE BAND" in page.text


def test_the_printed_number_is_found_in_the_footer_of_a_smaller_picture():
    """The picture ends at 68% of the sheet, so its footer is well above the sheet's own footer
    band. A number in the middle of the page is not a page number."""
    bottom = HEIGHT_PT * 0.68
    words = [("Offer", (60.0, 200.0, 90.0, 210.0)), ("2026", (100.0, 300.0, 125.0, 310.0)),
             ("31", (190.0, bottom - 18, 200.0, bottom - 10))]
    with PyMuPDFBackend(scan_pdf(AD, frame=0.68), ocr=FakeOCR([words])) as backend:
        page = backend.read_page(0)
    assert page.ocr and page.printed_number == 31


def test_a_full_sheet_scan_keeps_its_footer_band():
    words = [("2026", (100.0, 300.0, 125.0, 310.0)), ("7", (295.0, 815.0, 300.0, 825.0))]
    with PyMuPDFBackend(scan_pdf(AD), ocr=FakeOCR([words])) as backend:
        assert backend.read_page(0).printed_number == 7


def test_a_page_with_a_text_layer_is_never_sent_to_the_engine():
    class Never:
        name = "never"

        def read(self, png):
            raise AssertionError("a text layer page must not be rendered for OCR")

    with PyMuPDFBackend(text_pdf(AD), ocr=Never()) as backend:
        page = backend.read_page(0)
    assert not page.ocr and "PRICE BAND" in page.text


# --- verification: never GREEN on its own ----------------------------------------------------

def _page(number: int, printed: str, *, ocr: bool, conf: float | None = 90.0) -> tuple[Page, Candidate]:
    word = Word(printed, (100.0, 100.0, 160.0, 112.0), 0, conf=conf if ocr else None)
    page = Page(index=number - 1, width=595, height=842, words=[word], ocr=ocr, ocr_engine="fake-ocr 1.0" if ocr
                else None)
    cand = Candidate(id=f"c{number}", field="min_bid_lot", period=None, value=Decimal(printed), placeholder=False,
                     unit=Unit.COUNT, printed=printed, page=number, bbox=word.bbox, quote=f"lot {printed}",
                     section="S", label="lot")
    return page, cand


def test_two_printings_on_scanned_pages_stay_amber_with_the_engines_confidence():
    spec = FieldSpec(id="min_bid_lot", kind="text", unit="count", criticality="critical", sections=())
    (p1, c1), (p2, c2) = _page(1, "21", ocr=True, conf=96.0), _page(2, "21", ocr=True, conf=88.0)
    results = verify([spec], {"min_bid_lot": [c1, c2]}, [p1, p2])
    assert results[0].confidence is Confidence.GREEN  # two locations agree, as for any document
    mark_ocr(results, [p1, p2])
    r = results[0]
    assert r.ocr and r.confidence is Confidence.AMBER and r.status is ValidationStatus.NEEDS_REVIEW
    assert r.checks_failed == [OCR_ONLY]
    assert "ocr: fake-ocr 1.0, word confidence 92%" in r.checks_passed
    [rec] = to_records(results, [spec], uuid4(), uuid4(), "scan.pdf")
    assert rec.extractors == ("rules", "ocr") and rec.value == Decimal(21)


def test_a_text_layer_page_in_the_same_document_is_not_held():
    spec = FieldSpec(id="min_bid_lot", kind="text", unit="count", criticality="critical", sections=())
    (p1, c1), (p2, c2) = _page(1, "21", ocr=True), _page(2, "21", ocr=False)
    results = verify([spec], {"min_bid_lot": [c1, c2]}, [p1, p2])
    mark_ocr(results, [p1, p2])
    assert not results[0].ocr and results[0].confidence is Confidence.GREEN


def _repo():
    repo = InMemoryRepository()
    ipo = repo.create_ipo(IPORecord(issuer_name="Example Imaging Limited", board="mainboard", created_by="maker.1"))
    return repo, ipo.id


def _doc(repo, ipo_id, name, doc_type, sha):
    return repo.add_document(DocumentRecord(ipo_id=ipo_id, file_name=name, doc_type=doc_type,
                                            confidentiality="public", sha256=sha * 64, size_bytes=10, page_count=6,
                                            original_key="k", sanitised_key=None, uploaded_by="maker.1"))


def _rec(ipo_id, doc, value, *, ocr: bool, failed=("agreement: single location only",), field="min_bid_lot"):
    failed = (*failed, OCR_ONLY) if ocr else failed
    return ExtractedField(ipo_id=ipo_id, field=field, value=value, unit="count", confidence=Confidence.AMBER,
                          status=ValidationStatus.NEEDS_REVIEW, checks_failed=failed,
                          extractors=("rules", "ocr") if ocr else ("rules",),
                          source=SourceRef(document_id=doc.id, file_name=doc.file_name, page=1, quote=f"lot {value}"))


def test_an_ocr_reading_is_lifted_to_green_only_by_a_text_layer_document():
    repo, ipo_id = _repo()
    rhp = _doc(repo, ipo_id, "RHP.pdf", "rhp", "a")
    fe = _doc(repo, ipo_id, "FE_scan.pdf", "price_band_ad", "b")
    jansatta = _doc(repo, ipo_id, "Jansatta_scan.pdf", "price_band_ad", "c")
    # Two scans agree: noted, still AMBER.
    repo.add_fields([_rec(ipo_id, fe, Decimal(21), ocr=True)], reason="scan 1")
    [second] = cross_check_documents(repo, ipo_id, [_rec(ipo_id, jansatta, Decimal(21), ocr=True)])
    assert second.confidence is Confidence.AMBER and OCR_ONLY in second.checks_failed
    assert "agreement: matches FE_scan.pdf p1 (also OCR)" in second.checks_passed
    repo.add_fields([second], reason="scan 2")
    # The RHP, a text layer, agrees: the RHP's own single printing becomes GREEN.
    [lifted] = cross_check_documents(repo, ipo_id, [_rec(ipo_id, rhp, Decimal(21), ocr=False)])
    assert lifted.confidence is Confidence.GREEN and lifted.checks_failed == ()
    repo.add_fields([lifted], reason="rhp")
    # And a scan read after the RHP is lifted by it, with the hold removed.
    [after] = cross_check_documents(repo, ipo_id, [_rec(ipo_id, fe, Decimal(21), ocr=True)])
    assert after.confidence is Confidence.GREEN and after.status is ValidationStatus.VERIFIED
    assert after.checks_failed == () and "agreement: matches RHP.pdf p1 (text layer)" in after.checks_passed
    assert after.extractors == ("rules", "ocr")


def test_an_ocr_reading_that_disagrees_ranks_below_the_text_layer_in_the_conflict():
    repo, ipo_id = _repo()
    rhp = _doc(repo, ipo_id, "RHP.pdf", "rhp", "a")
    fe = _doc(repo, ipo_id, "FE_scan.pdf", "price_band_ad", "b")
    repo.add_fields([_rec(ipo_id, rhp, Decimal(21), ocr=False)], reason="rhp")
    [conflict] = cross_check_documents(repo, ipo_id, [_rec(ipo_id, fe, Decimal(27), ocr=True)])
    assert conflict.status is ValidationStatus.CONFLICT and conflict.value is None
    assert [(x.source.file_name, x.rank, x.suggested) for x in conflict.readings] == [("RHP.pdf", 2, True),
                                                                                       ("FE_scan.pdf", 4, False)]
    assert conflict.readings[1].authority == "offer document, read by OCR"


# --- nothing from a scan reaches a model ----------------------------------------------------

def test_ocr_results_are_left_out_of_the_ai_label_check():
    spec = FieldSpec(id="pat", kind="table", unit="money", criticality="critical", sections=())
    cand = Candidate(id="c", field="pat", period="FY26", value=Decimal(1), placeholder=False, unit=Unit.MILLION,
                     printed="1", page=1, bbox=(0, 0, 1, 1), quote="q", section="S", label="Profit for the year")
    result = FieldResult("pat", "FY26", Decimal(1), Unit.MILLION, Confidence.AMBER, ValidationStatus.NEEDS_REVIEW,
                         [cand], ocr=True)
    assert label_map_for([result], [spec]) == []
    result.ocr = False
    assert label_map_for([result], [spec]) == [["pat", "FY26", ["Profit for the year"]]]


def test_ocr_passages_are_not_material_for_ai_text():
    doc = uuid4()
    passage = ExtractedField(ipo_id=uuid4(), field="passage_overview", value="We make imaging systems.", unit="text",
                             confidence=Confidence.GREEN, status=ValidationStatus.VERIFIED,
                             extractors=("rules", "ocr"),
                             source=SourceRef(document_id=doc, file_name="scan.pdf", page=1, quote="We make"))
    assert material_for([passage], "overview") == []
    assert len(material_for([passage.model_copy(update={"extractors": ("rules",)})], "overview")) == 1


# --- the price band advertisement, scanned --------------------------------------------------

def test_the_spec_reads_a_scanned_advertisement_through_the_engine():
    engine = FakeOCR(words_of(text_pdf(AD)))
    analysis = analyse_pdf(scan_pdf(AD), "price_band_ad", ocr=engine)
    r = {x.field: x for x in analysis.results}
    assert (r["price_band_lower"].value, r["price_band_upper"].value) == (Decimal("665.00"), Decimal("700.00"))
    assert r["min_bid_lot"].value == Decimal(21) and r["cap_price_times_face_value"].value == Decimal("350.00")
    assert (r["offer_open_date"].value, r["offer_close_date"].value) == ("2026-10-15", "2026-10-19")
    held = [x for x in analysis.results if x.value is not None]
    assert held and all(x.ocr and x.confidence is Confidence.AMBER and OCR_ONLY in x.checks_failed for x in held)
    summary = analysis.summary()
    assert summary["pages_read_by_ocr"] == [1] and summary["ocr_engine"] == "fake-ocr 1.0"
    assert summary["pages_needing_ocr"] == [] and summary["GREEN"] == 0
    assert all("ocr" in x.extractors for x in to_records(held, load_specs("price_band_ad")[1], uuid4(), uuid4(), "s"))


def test_without_an_engine_the_scan_is_listed_as_needing_ocr():
    analysis = analyse_pdf(scan_pdf(AD), "price_band_ad", ocr=None)
    assert analysis.summary()["pages_needing_ocr"] == [1] and analysis.summary()["pages_read_by_ocr"] == []
    assert all(x.value is None for x in analysis.results)


@pytest.mark.skipif(not HAVE_TESSERACT, reason="Tesseract is not installed")
def test_tesseract_reads_the_synthetic_scan():
    engine = default_ocr()
    assert engine is not None and engine.name.startswith("tesseract")
    analysis = analyse_pdf(scan_pdf(AD), "price_band_ad", ocr=engine)
    r = {x.field: x for x in analysis.results}
    assert (r["price_band_lower"].value, r["price_band_upper"].value) == (Decimal("665.00"), Decimal("700.00"))
    assert r["min_bid_lot"].value == Decimal(21) and r["offer_open_date"].value == "2026-10-15"
    assert r["min_bid_lot"].confidence is Confidence.AMBER and r["min_bid_lot"].ocr


@pytest.mark.skipif(not (HAVE_SCANS and HAVE_TESSERACT), reason="Tonbo newspaper scans or Tesseract not present")
def test_real_newspaper_scans():
    """Both scans give the headline figures; the small-print table is not read from them."""
    for path in SCANS:
        with open(path, "rb") as fh:
            analysis = analyse_pdf(fh.read(), "price_band_ad")
        r = {x.field: x for x in analysis.results}
        assert analysis.summary()["pages_read_by_ocr"] == [1, 2, 3, 4, 5, 6], path
        assert (r["price_band_lower"].value, r["price_band_upper"].value) == (Decimal("665.00"), Decimal("700.00"))
        assert r["min_bid_lot"].value == Decimal(21)
        assert (r["floor_price_times_face_value"].value, r["cap_price_times_face_value"].value) == (
            Decimal("332.50"), Decimal("350.00"))
        assert (r["pe_diluted_at_floor"].value, r["pe_diluted_at_cap"].value) == (Decimal("74.89"), Decimal("78.83"))
        assert r["peer_average_pe"].value == Decimal("81.62") and r["weighted_average_ronw"].value == Decimal("20.40")
        assert (r["anchor_bidding_date"].value, r["offer_open_date"].value, r["offer_close_date"].value) == (
            "2026-10-14", "2026-10-15", "2026-10-19")
        assert analysis.summary()["GREEN"] == 0  # never GREEN on their own
        assert all(x.ocr and OCR_ONLY in x.checks_failed for x in analysis.results if x.value is not None)
