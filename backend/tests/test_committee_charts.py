"""The committee note's charts repeat the note's own tables: nothing drawn that the note does not state."""

import io

from PIL import Image

from capcheck.note.charts import peers, performance
from capcheck.note.model import ICNote, Para, Part, Row, Section, Table
from tests.test_committee import committee


def _note(*sections) -> ICNote:
    return committee().model_copy(update={"sections": list(sections)})


def _table(columns, *rows):
    return Table(columns=columns, rows=[Row(label=r[0], labels=[], cells=[Part(text=t) if t else None for t in r[1:]])
                                        for r in rows])


def test_performance_shows_full_years_and_the_same_figures_as_the_table():
    t = _table(["", "FY25", "FY26", "Jun 2026"], ["Revenue from operations (₹ crore)", "469.08", "362.65", "36.01"],
               ["Cash from operations (₹ crore)", "−136.12", "−63.22", "−14.68"])
    png, words = performance(_note(Section(id="financials", title="x", blocks=[t])))
    assert "Revenue: FY25 469.08, FY26 362.65" in words and "FY25 −136.12" in words
    assert "36.01" not in words  # three months beside a full year would look like a fall
    assert Image.open(io.BytesIO(png)).format == "PNG"


def test_peers_are_drawn_only_when_there_are_enough_to_compare():
    rows = [["Example Limited (this issue)", "1", "78.8"], ["A Limited", "1", "117.7"], ["B Limited", "1", None],
            ["Peer median", None, "83.9"]]
    cols = ["Listed peers", "Revenue (₹ crore)", "P/E (x)"]
    assert peers(_note(Section(id="valuation", title="x", blocks=[_table(cols, *rows)]))) is None
    rows.insert(3, ["C Limited", "1", "45.7"])
    _, words = peers(_note(Section(id="valuation", title="x", blocks=[_table(cols, *rows)])))
    assert "Example Limited (this issue) 78.8" in words and "B Limited" not in words


def test_a_note_without_tables_has_no_charts():
    empty = _note(Section(id="financials", title="x", blocks=[Para(labels=[], parts=[Part(text="None.")])]))
    assert performance(empty) is None and peers(empty) is None
