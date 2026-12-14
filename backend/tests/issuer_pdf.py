"""A twelve-page RHP-like document carrying the issuer, offer and share-capital facts and the
prose chapters the IC note reads: cover, contents, definitions, general information, capital
structure, objects, business (overview, strengths, strategies, products), history, management,
promoters and the offer timetable. Headings are set in Helvetica-Bold, as the passage reader
tells sub-headings from body text by weight. Every name and figure is invented."""

import pymupdf

FONT = 8
W, H = 595, 842

TOC = [
    ("DEFINITIONS AND ABBREVIATIONS", 3), ("GENERAL INFORMATION", 4), ("CAPITAL STRUCTURE", 5),
    ("OBJECTS OF THE OFFER", 6), ("OUR BUSINESS", 7), ("HISTORY AND CERTAIN CORPORATE MATTERS", 8),
    ("OUR MANAGEMENT", 9), ("OUR PROMOTERS AND PROMOTER GROUP", 10), ("OTHER REGULATORY AND STATUTORY DISCLOSURES", 11),
    ("TERMS OF THE OFFER", 12),
]


class _Writer:
    def __init__(self, doc: pymupdf.Document, number: int):
        self.page = doc.new_page(width=W, height=H)
        self.page.insert_text((290, 805), str(number), fontsize=9)
        self.y = 50.0

    def line(self, text: str, *, bold: bool = False, size: float = FONT, gap: float = 12.0) -> None:
        self.page.insert_text((60, self.y), text, fontsize=size, fontname="hebo" if bold else "helv")
        self.y += gap

    def lines(self, *texts: str) -> None:
        for t in texts:
            self.line(t)


def issuer_pdf() -> bytes:
    doc = pymupdf.open()

    cover = _Writer(doc, 1)
    cover.line("EXAMPLE IMAGING LIMITED", bold=True, size=11)
    cover.lines(
        "Our Company was originally incorporated as \"Example Imaging Private Limited\" at Bengaluru, Karnataka, India",
        "pursuant to a certificate of incorporation dated December 18, 2003 issued by the Registrar of Companies.",
        "Registered Office: No. 12, Industrial Area, Bengaluru 560 100, Karnataka, India",
        "Corporate Office: Unit 4, Tech Park, Bengaluru 560 100, Karnataka, India",
        "Contact Person: Asha Rao, Company Secretary and Compliance Officer",
        "Corporate Identity Number: U12345KA2003PLC012345",
        "OUR PROMOTERS: ANIL KUMAR AND BINA SHAH",
        "The Equity Shares are proposed to be listed on the Stock Exchanges, being BSE Limited and",
        "National Stock Exchange of India Limited. NSE is the Designated Stock Exchange.",
    )

    toc = _Writer(doc, 2)
    toc.line("TABLE OF CONTENTS", bold=True, size=11)
    for title, number in TOC:
        toc.line(f"{title} {'.' * (70 - len(title))} {number}")

    defs = _Writer(doc, 3)
    defs.line("DEFINITIONS AND ABBREVIATIONS", bold=True, size=11)
    defs.lines(
        "BRLMs or Book Running Lead Managers The book running lead managers to the Offer, being Alpha Capital Limited",
        "and Beta Securities Limited",
        "Registrar to the Offer or Registrar KFin Technologies Limited",
        "Underwriters [●] Underwriting Agreement The agreement to be entered into among the Underwriters",
    )

    general = _Writer(doc, 4)
    general.line("GENERAL INFORMATION", bold=True, size=11)
    general.lines(
        "Registered Office: No. 12, Industrial Area, Bengaluru 560 100, Karnataka, India",
        "Corporate Office: Unit 4, Tech Park, Bengaluru 560 100, Karnataka, India",
        "Corporate Identity Number: U12345KA2003PLC012345",
        "Board of Directors",
        "Name Designation DIN Address",
        "Anil Kumar Managing Director 01234567 Bengaluru, Karnataka",
        "Bina Shah Non-Executive Director 07654321 Mumbai, Maharashtra",
        "Book Running Lead Managers Alpha Capital Limited Beta Securities Limited",
        "Registrar to the Offer KFin Technologies Limited",
    )

    capital = _Writer(doc, 5)
    capital.line("CAPITAL STRUCTURE", bold=True, size=11)
    capital.lines(
        "ISSUED, SUBSCRIBED AND PAID-UP SHARE CAPITAL BEFORE THE OFFER",
        "1. 1,000,000 Equity Shares of face value of Rs. 2 each 2,000,000.00",
        "ISSUED, SUBSCRIBED AND PAID-UP SHARE CAPITAL AFTER THE OFFER",
        "1. 1,250,000 Equity Shares of face value of Rs. 2 each 2,500,000.00",
        "Shareholding pattern of our Company",
        "(A) Promoters and Promoter Group 2 200,000 - - 200,000 20.00",
        "(B) Public 50 790,000 - - 790,000 79.00",
        "(C2) Shares held by Employee Trust 1 10,000 - - 10,000 1.00",
        "Total 53 1,000,000 - - 1,000,000 100.00",
        "Shareholding of our Promoters",
        "Anil Kumar 100,000 10.00",
        "Bina Shah 50,000 5.00",
        "Total (A) 150,000 15.00",
    )

    objects = _Writer(doc, 6)
    objects.line("OBJECTS OF THE OFFER", bold=True, size=11)
    objects.lines(
        "The Offer comprises a Fresh Issue and an Offer for Sale. Our Company proposes to utilise the Net Proceeds",
        "towards repayment of certain borrowings, purchase of equipment and general corporate purposes.",
    )

    business = _Writer(doc, 7)
    business.line("OUR BUSINESS", bold=True, size=11)
    business.line("Overview", bold=True)
    business.lines(
        "We design and build thermal imaging systems for defence and industrial customers. Our products are sold",
        "in India and abroad, and we operate from two facilities in Bengaluru. We believe our engineering depth",
        "sets us apart from other suppliers, and we have served customers for two decades.",
    )
    business.line("OUR STRENGTHS", bold=True)
    business.line("Leading position in a growing market", bold=True)
    business.lines("We hold a leading position in our segment and expect the market to keep growing.")
    business.line("Experienced management team with a track record", bold=True)
    business.lines("Our management team has worked together for many years.")
    business.line("Figure 1: Revenue by segment", bold=True)  # a caption with a digit: not a strength
    business.line("OUR STRATEGIES", bold=True)
    business.line("Expand our presence in export markets", bold=True)
    business.lines("We intend to grow sales outside India through partners.")
    business.line("Invest in research and development", bold=True)
    business.lines("We will keep investing in our engineering teams.")
    business.line("OUR PRODUCTS", bold=True)
    business.lines("Our products include thermal cameras, sights and sensors for vehicles and aircraft.")

    history = _Writer(doc, 8)
    history.line("HISTORY AND CERTAIN CORPORATE MATTERS", bold=True, size=11)
    history.line("Brief history of our Company", bold=True)
    history.lines(
        "Our Company was originally incorporated as \"Example Imaging Private Limited\" at Bengaluru, Karnataka, India",
        "as a private limited company under the Companies Act, 1956, pursuant to a certificate of incorporation dated",
        "December 18, 2003 issued by the Registrar of Companies, Karnataka at Bengaluru. The name was changed on",
        "conversion to a public limited company.",
    )

    management = _Writer(doc, 9)
    management.line("OUR MANAGEMENT", bold=True, size=11)
    management.lines(
        "Board of Directors",
        "Anil Kumar Managing Director Date of birth: May 5, 1976",
        "DIN: 01234567 Address: Bengaluru, Karnataka",
        "Bina Shah Non-Executive Director Date of birth: June 6, 1978",
        "DIN: 07654321 Address: Mumbai, Maharashtra.",
        "Asha Rao is the Company Secretary and Compliance Officer of our Company.",
    )
    management.line("Brief profiles of our Directors", bold=True)
    management.lines(
        "Anil Kumar is the Managing Director of our Company. He holds a degree in engineering and has over twenty",
        "years of experience in imaging systems.",
        "Bina Shah is a Non-Executive Director of our Company. She holds a degree in commerce and has served on",
        "the boards of several companies.",
    )

    promoters = _Writer(doc, 10)
    promoters.line("OUR PROMOTERS AND PROMOTER GROUP", bold=True, size=11)
    promoters.lines(
        "Our Promoters hold in aggregate 150,000 Equity Shares, which constitutes 15.00% of the pre-Offer paid-up",
        "Equity Share capital of our Company.",
    )
    promoters.line("Details of our Promoters", bold=True)
    promoters.line("Anil Kumar", bold=True)
    promoters.lines(
        "Anil Kumar, aged 50 years, is the Managing Director of our Company. He has been on the board since",
        "incorporation and holds a degree in engineering.",
        "For the complete profile of Anil Kumar, see \"Our Management\" on page 9.",
    )
    promoters.line("Bina Shah", bold=True)
    promoters.lines(
        "Bina Shah, aged 48 years, is a Non-Executive Director of our Company. She holds a degree in commerce.",
        "For the complete profile of Bina Shah, see \"Our Management\" on page 9.",
    )

    other = _Writer(doc, 11)
    other.line("OTHER REGULATORY AND STATUTORY DISCLOSURES", bold=True, size=11)
    other.lines("The Equity Shares will be listed on BSE and NSE. NSE shall be the Designated Stock Exchange.")

    terms = _Writer(doc, 12)
    terms.line("TERMS OF THE OFFER", bold=True, size=11)
    terms.lines(
        "Indicative timetable",
        "Commencement of trading of the Equity Shares on the Stock Exchanges On or about Monday, January 12, 2027",
    )
    return doc.tobytes()
