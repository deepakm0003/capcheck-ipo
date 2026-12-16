"""A synthetic market data snapshot for the demonstration of the conflict register.

The public Tonbo documents agree with one another, so a demonstration would never show a
conflict. This makes a one-page PDF, labelled as synthetic on its face, that states the price
band and face value as the offer documents do but a lot size one share off. Uploaded with the
price band advertisement or the NSE sheet, it shows the register: the field is left blank, the
better-ranked source is suggested (exchange and offer documents outrank a market data site), and
a person chooses with a reason.

It names no real website and claims no source. Never present it as a real document.

    python -m capcheck.demo.snapshot OUT.pdf [--issuer NAME] [--lot 20]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import fitz  # PyMuPDF

LABEL = "SYNTHETIC DEMO DOCUMENT - CapCheck test data, not from any website, exchange or the company"


def snapshot_pdf(issuer: str = "Tonbo Imaging India Limited", lower: str = "665", upper: str = "700",
                 lot: int = 20, face_value: str = "2") -> bytes:
    lines = [
        (LABEL, 9, (0.75, 0.1, 0.1)),
        ("", 9, (0, 0, 0)),
        ("Market data snapshot (synthetic)", 16, (0, 0, 0)),
        (f"Issuer: {issuer}", 11, (0, 0, 0)),
        ("", 9, (0, 0, 0)),
        (f"Price Band: Rs. {lower} to Rs. {upper} per share", 11, (0, 0, 0)),
        (f"Lot Size: {lot} Shares", 11, (0, 0, 0)),
        (f"Face Value: Rs. {face_value} per equity share", 11, (0, 0, 0)),
        ("", 9, (0, 0, 0)),
        ("Made by CapCheck's demonstration kit to show how a disagreement between sources is handled.", 9,
         (0.3, 0.3, 0.3)),
        ("The lot size differs from the offer documents on purpose. Do not rely on any figure here.", 9,
         (0.3, 0.3, 0.3)),
    ]
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    y = 72.0
    for text, size, colour in lines:
        if text:
            page.insert_text((56, y), text, fontsize=size, fontname="helv", color=colour)
        y += size * 1.7
    page.insert_text((56, 810), LABEL, fontsize=8, fontname="helv", color=(0.75, 0.1, 0.1))
    doc.set_metadata({"title": "Synthetic market data snapshot (CapCheck demo)", "author": "CapCheck demo kit"})
    data = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return data


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Write the synthetic market data snapshot for the conflict demo.")
    p.add_argument("out", type=Path)
    p.add_argument("--issuer", default="Tonbo Imaging India Limited")
    p.add_argument("--lot", type=int, default=20)
    a = p.parse_args(argv)
    a.out.write_bytes(snapshot_pdf(issuer=a.issuer, lot=a.lot))
    print(f"wrote {a.out} (synthetic; lot size {a.lot})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
