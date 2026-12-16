"""Source ranking for conflicts: the exchange outranks the offer documents, which outrank
aggregator sites. CapCheck suggests the best-ranked reading; a person chooses, with a reason."""

from decimal import Decimal

import fitz
import pytest

from capcheck.domain.records import Confidence, ExtractedField, SourceRef, ValidationStatus
from capcheck.domain.sources import rank, suggested
from capcheck.pipeline.extraction import cross_check_documents
from capcheck.review import ReviewError, review_field
from capcheck.store.repo import DocumentRecord, InMemoryRepository, IPORecord


def _setup():
    repo = InMemoryRepository()
    ipo = repo.create_ipo(IPORecord(issuer_name="Example Imaging Limited", board="mainboard", created_by="maker.1"))
    return repo, ipo.id


def _doc(repo, ipo_id, name, doc_type, sha):
    return repo.add_document(DocumentRecord(ipo_id=ipo_id, file_name=name, doc_type=doc_type,
                                            confidentiality="public", sha256=sha * 64, size_bytes=10, page_count=9,
                                            original_key="k", sanitised_key=None, uploaded_by="maker.1"))


def _rec(ipo_id, doc, value, page=1, field="min_bid_lot", unit="count"):
    return ExtractedField(ipo_id=ipo_id, field=field, value=value, unit=unit, confidence=Confidence.AMBER,
                          status=ValidationStatus.NEEDS_REVIEW, checks_failed=("agreement: single location only",),
                          source=SourceRef(document_id=doc.id, file_name=doc.file_name, page=page, quote=f"x {value}"))


def test_ranks_follow_the_bank_order():
    assert rank("nse_post_anchor") < rank("rhp") < rank("drhp") < rank("market_snapshot") < rank("other")
    assert rank("rhp")[0] == rank("price_band_ad")[0]


def test_exchange_reading_is_suggested_but_not_applied():
    repo, ipo_id = _setup()
    rhp = _doc(repo, ipo_id, "RHP.pdf", "rhp", "a")
    nse = _doc(repo, ipo_id, "NSE.pdf", "nse_post_anchor", "b")
    repo.add_fields([_rec(ipo_id, rhp, Decimal(21), page=94)], reason="seed")
    [lot] = cross_check_documents(repo, ipo_id, [_rec(ipo_id, nse, Decimal(20))])
    assert lot.value is None and lot.status is ValidationStatus.CONFLICT and lot.confidence is Confidence.RED
    assert [x.source.file_name for x in lot.readings] == ["NSE.pdf", "RHP.pdf"]  # best ranked first
    assert [x.authority for x in lot.readings] == ["stock exchange", "offer document"]
    assert suggested(lot.readings) == 0 and [x.suggested for x in lot.readings] == [True, False]
    assert lot.note.startswith("Suggested: 20 count from NSE.pdf page 1 (stock exchange, which ranks above "
                               "offer document)")
    assert "agreement: sources disagree (NSE.pdf p1: 20 count; RHP.pdf p94: 21 count)" in lot.checks_failed


def test_equal_ranks_get_no_suggestion():
    repo, ipo_id = _setup()
    rhp = _doc(repo, ipo_id, "RHP.pdf", "rhp", "a")
    ad = _doc(repo, ipo_id, "Ad.pdf", "price_band_ad", "b")
    repo.add_fields([_rec(ipo_id, rhp, Decimal(21))], reason="seed")
    [lot] = cross_check_documents(repo, ipo_id, [_rec(ipo_id, ad, Decimal(20))])
    assert lot.status is ValidationStatus.CONFLICT and suggested(lot.readings) is None
    assert lot.note.startswith("No suggestion")


def test_money_in_different_units_is_one_value():
    repo, ipo_id = _setup()
    rhp = _doc(repo, ipo_id, "RHP.pdf", "rhp", "a")
    ad = _doc(repo, ipo_id, "Ad.pdf", "price_band_ad", "b")
    site = _doc(repo, ipo_id, "Site.pdf", "market_snapshot", "c")
    repo.add_fields([_rec(ipo_id, rhp, Decimal("8094.83"), field="offer_size", unit="INR million")], reason="seed")
    [x] = cross_check_documents(repo, ipo_id, [_rec(ipo_id, site, Decimal("800"), field="offer_size",
                                                    unit="INR crore")])
    repo.add_fields([x], reason="conflict")
    # A second offer document printing the same amount in crore agrees with the RHP, so the
    # offer documents still outrank the site together.
    [y] = cross_check_documents(repo, ipo_id, [_rec(ipo_id, ad, Decimal("809.483"), field="offer_size",
                                                    unit="INR crore")])
    assert [r.source.file_name for r in y.readings] == ["RHP.pdf", "Ad.pdf", "Site.pdf"]
    assert suggested(y.readings) == 0  # 8,094.83 million and 809.483 crore are the same amount
    assert "ranks above market data site" in y.note


def test_a_third_document_joins_the_conflict_instead_of_replacing_it():
    repo, ipo_id = _setup()
    rhp = _doc(repo, ipo_id, "RHP.pdf", "rhp", "a")
    nse = _doc(repo, ipo_id, "NSE.pdf", "nse_post_anchor", "b")
    site = _doc(repo, ipo_id, "Site.pdf", "market_snapshot", "c")
    repo.add_fields([_rec(ipo_id, rhp, Decimal(21))], reason="seed")
    [first] = cross_check_documents(repo, ipo_id, [_rec(ipo_id, site, Decimal(22))])
    assert suggested(first.readings) == 0 and first.readings[0].source.file_name == "RHP.pdf"
    repo.add_fields([first], reason="conflict")
    [now] = cross_check_documents(repo, ipo_id, [_rec(ipo_id, nse, Decimal(20))])
    assert now.value is None and now.status is ValidationStatus.CONFLICT
    assert [x.source.file_name for x in now.readings] == ["NSE.pdf", "RHP.pdf", "Site.pdf"]
    assert now.note.startswith("Suggested: 20 count from NSE.pdf")
    # The same file read again replaces its own reading rather than adding a fourth.
    repo.add_fields([now], reason="conflict")
    [again] = cross_check_documents(repo, ipo_id, [_rec(ipo_id, site, Decimal(23))])
    assert [str(x.value) for x in again.readings] == ["20", "21", "23"]


def test_resolving_records_the_chosen_source_and_the_reason():
    repo, ipo_id = _setup()
    rhp = _doc(repo, ipo_id, "RHP.pdf", "rhp", "a")
    nse = _doc(repo, ipo_id, "NSE.pdf", "nse_post_anchor", "b")
    repo.add_fields([_rec(ipo_id, rhp, Decimal(21), page=94)], reason="seed")
    [lot] = cross_check_documents(repo, ipo_id, [_rec(ipo_id, nse, Decimal(20))])
    [lot] = repo.add_fields([lot], reason="conflict")
    with pytest.raises(ReviewError, match="reason"):
        review_field(lot, user="maker.1", action="resolve", expected_version=lot.version, value=None,
                     reason="ok", reading=0)
    with pytest.raises(ReviewError, match="choose one"):
        review_field(lot, user="maker.1", action="resolve", expected_version=lot.version, value=None,
                     reason="exchange data takes precedence", reading=5)
    # The person may also choose against the suggestion; the choice and reason are what count.
    out = review_field(lot, user="maker.1", action="resolve", expected_version=lot.version, value=None,
                       reason="RHP page 94 is the final lot size", reading=1)
    assert out.value == Decimal(21) and out.source.page == 94 and out.status is ValidationStatus.VERIFIED
    assert out.created_by == "maker.1" and out.reason == "RHP page 94 is the final lot size"
    assert out.checks_passed[-1] == "conflict resolved by maker.1: chose RHP.pdf p94 (offer document)"
    assert out.note == "resolved by maker.1; set aside NSE.pdf p1: 20"
    assert len(out.readings) == 2  # the readings set aside stay on record
    with pytest.raises(ReviewError, match="only a conflict"):
        review_field(out, user="maker.1", action="resolve", expected_version=out.version, value=None,
                     reason="exchange data takes precedence", reading=0)


# --- the demonstration's synthetic market data snapshot -----------------------------------

def test_the_synthetic_snapshot_is_labelled_classified_and_read():
    from capcheck.demo.snapshot import LABEL, snapshot_pdf
    from capcheck.pipeline.classify import classify
    from capcheck.pipeline.extraction import analyse_pdf

    data = snapshot_pdf(lot=20)
    text = fitz.open(stream=data, filetype="pdf")[0].get_text()
    assert text.count(LABEL) == 2  # at the top and the foot of the page
    assert classify(data, "snapshot.pdf").doc_type == "market_snapshot"
    got = {r.field: r.value for r in analyse_pdf(data, "market_snapshot", ocr=None).results}
    assert got == {"price_band_lower": Decimal("665"), "price_band_upper": Decimal("700"),
                   "min_bid_lot": Decimal("20"), "face_value": Decimal("2")}


def test_a_market_data_site_disagreeing_goes_to_the_register_with_the_filing_suggested():
    repo, ipo_id = _setup()
    ad = _doc(repo, ipo_id, "ad.pdf", "price_band_ad", "a")
    site = _doc(repo, ipo_id, "snapshot.pdf", "market_snapshot", "b")
    repo.add_fields(cross_check_documents(repo, ipo_id, [_rec(ipo_id, ad, Decimal("21"))]), "test")
    out = cross_check_documents(repo, ipo_id, [_rec(ipo_id, site, Decimal("20"))])
    assert out[0].status is ValidationStatus.CONFLICT and out[0].value is None
    best = next(x for x in out[0].readings if x.suggested)
    assert best.value == Decimal("21") and best.doc_type == "price_band_ad"


def test_a_market_data_site_agreeing_neither_confirms_nor_becomes_the_citation():
    repo, ipo_id = _setup()
    ad = _doc(repo, ipo_id, "ad.pdf", "price_band_ad", "a")
    site = _doc(repo, ipo_id, "snapshot.pdf", "market_snapshot", "b")
    repo.add_fields(cross_check_documents(repo, ipo_id, [_rec(ipo_id, ad, Decimal("21"))]), "test")
    assert cross_check_documents(repo, ipo_id, [_rec(ipo_id, site, Decimal("21"))]) == []
    latest = next(f for f in repo.latest_fields(ipo_id) if f.field == "min_bid_lot")
    assert latest.source.file_name == "ad.pdf" and latest.confidence is Confidence.AMBER


def test_a_later_document_never_replaces_a_value_a_person_confirmed():
    from capcheck.review import review_field
    repo, ipo_id = _setup()
    ad = _doc(repo, ipo_id, "ad.pdf", "price_band_ad", "a")
    site = _doc(repo, ipo_id, "snapshot.pdf", "market_snapshot", "b")
    nse = _doc(repo, ipo_id, "nse.pdf", "nse_post_anchor", "c")
    first = repo.add_fields(cross_check_documents(repo, ipo_id, [_rec(ipo_id, ad, Decimal("21"))]), "test")[0]
    repo.add_fields([review_field(first, user="maker.1", action="accept", expected_version=first.version,
                                  value=None, reason=None)], "accept")
    assert cross_check_documents(repo, ipo_id, [_rec(ipo_id, nse, Decimal("21"))]) == []  # agrees: kept as is
    from capcheck.pipeline.extraction import respect_reviews
    out = respect_reviews(repo, ipo_id, cross_check_documents(repo, ipo_id, [_rec(ipo_id, site, Decimal("20"))]))
    assert out[0].status is ValidationStatus.CONFLICT and out[0].value is None
    person = next(x for x in out[0].readings if x.doc_type == "price_band_ad")
    assert person.value == Decimal("21") and person.suggested and "confirmed by maker.1" in person.authority
