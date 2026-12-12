from decimal import Decimal

import pytest

from capcheck.domain.numbers import (
    NumberParseError,
    Unit,
    convert,
    detect_unit,
    parse_number,
    same_amount,
    to_crore,
)


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("1,21,74,046", Decimal("12174046")),  # Indian grouping
        ("5,72,82,100", Decimal("57282100")),
        ("12,174,046", Decimal("12174046")),  # Western grouping
        ("(63.22)", Decimal("-63.22")),  # brackets mean negative
        ("(136.12)", Decimal("-136.12")),
        ("−17.74", Decimal("-17.74")),  # unicode minus
        ("₹ 700", Decimal("700")),
        ("Rs. 665", Decimal("665")),
        ("52.72%", Decimal("52.72")),
        ("78.8x", Decimal("78.8")),
        ("852.18*", Decimal("852.18")),  # footnote marker
        ("0", Decimal("0")),
    ],
)
def test_parse_number(token, expected):
    assert parse_number(token) == expected


@pytest.mark.parametrize("token", ["", "-", "1,2,3", "12,34", "1,234,56", "abc", "1.2.3", "(", "1,00,0"])
def test_parse_number_rejects_ambiguous(token):
    with pytest.raises(NumberParseError):
        parse_number(token)


@pytest.mark.parametrize(
    ("caption", "unit"),
    [
        ("(₹ in million, except per share data)", Unit.MILLION),
        ("(Rs. in lakhs)", Unit.LAKH),
        ("(₹ in crore)", Unit.CRORE),
        ("Amount in ₹ Cr.", Unit.CRORE),
        ("(in ₹ '000)", Unit.THOUSAND),
        ("Restated Statement of Profit and Loss", None),  # no unit stated: never assume
        ("₹ in million and ₹ in lakh", None),  # conflicting: never guess
    ],
)
def test_detect_unit(caption, unit):
    assert detect_unit(caption) == unit


def test_conversions_are_exact():
    assert to_crore(Decimal("3626.5"), Unit.MILLION) == Decimal("362.65")
    assert to_crore(Decimal("36265"), Unit.LAKH) == Decimal("362.65")
    assert convert(Decimal("852.18"), Unit.CRORE, Unit.MILLION) == Decimal("8521.8")


def test_same_amount_across_units():
    assert same_amount(Decimal("3626.5"), Unit.MILLION, Decimal("362.65"), Unit.CRORE)
    assert not same_amount(Decimal("852.09"), Unit.CRORE, Decimal("852.18"), Unit.CRORE)
