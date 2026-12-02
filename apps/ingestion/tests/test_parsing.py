"""Parsers separate text, tables and images (Markdown, Word, PDF), keep sections and contexts, and stay local."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from miva_ingestion.parsing import parse_file
from PIL import Image


def png(w: int = 200, h: int = 120, colour: str = "navy") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(buf, format="PNG")
    return buf.getvalue()


def test_markdown_front_matter_sections_tables_and_local_images_only(tmp_path: Path):
    (tmp_path / "img").mkdir()
    (tmp_path / "img" / "chain.png").write_bytes(png())
    (tmp_path / "img" / "icon.png").write_bytes(png(16, 16))
    md = tmp_path / "guide.md"
    md.write_text(
        "---\nid: RB-TEST-1\ntitle: Test runbook\nkind: runbook\ntags: [lipsync]\n---\n"
        "# Test runbook\n\nIntro text about CH-04.\n\n## Thresholds\n\nThe table below.\n\n"
        "| Alarm | After |\n|---|---|\n| Black | 10 s |\n| Freeze | 15 s |\n\n"
        "![Signal chain](img/chain.png)\n![icon](img/icon.png)\n![remote](https://example.test/x.png)\n"
        "![escape](../../etc/passwd)\n"
    )
    doc = parse_file(md, tmp_path)
    assert (doc.doc_id, doc.title, doc.doc_type, doc.tags) == ("RB-TEST-1", "Test runbook", "runbook", ["lipsync"])
    assert [t.rows for t in doc.tables] == [[["Alarm", "After"], ["Black", "10 s"], ["Freeze", "15 s"]]]
    assert doc.tables[0].section == "Test runbook > Thresholds" and "The table below." in doc.tables[0].context
    assert (
        len(doc.images) == 1 and doc.images[0].width == 200 and "Signal chain" in doc.images[0].context
    )  # icon dropped
    assert not any("| Black |" in b.text for b in doc.text)  # the table is not also text
    assert any("only local files" in w for w in doc.warnings)


def test_word_documents_keep_order_headings_tables_images_and_captions(tmp_path: Path):
    import docx

    d = docx.Document()
    d.add_heading("Handbook", 0)
    d.add_heading("Escalation", 1)
    d.add_paragraph("Page the playout SRE for black on air.")
    t = d.add_table(rows=2, cols=2)
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "Role", "Owns"
    t.rows[1].cells[0].text, t.rows[1].cells[1].text = "Operator", "The wall"
    d.add_paragraph("Table 1: roles.")
    d.add_picture(io.BytesIO(png(300, 150)))
    d.add_paragraph("Figure 1: the signal chain.")
    path = tmp_path / "handbook.docx"
    d.save(path)
    doc = parse_file(path, tmp_path)
    assert doc.doc_id == "DOC-handbook" and doc.title == "Handbook"
    assert doc.tables[0].rows == [["Role", "Owns"], ["Operator", "The wall"]]
    assert doc.tables[0].context.startswith("Table 1: roles.")
    assert len(doc.images) == 1 and doc.images[0].context.startswith("Figure 1: the signal chain.")
    assert doc.text[0].section == "Handbook > Escalation"


def test_pdf_tables_are_not_repeated_as_text_and_images_are_extracted(tmp_path: Path):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Image as RLImage
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

    path = tmp_path / "notes.pdf"
    ss = getSampleStyleSheet()
    t = Table([["Code", "Meaning"], ["E-101", "Continuity errors"], ["E-311", "Process exited"]])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.8, colors.black)]))
    SimpleDocTemplate(str(path), pagesize=A4, title="Encoder notes").build(
        [
            Paragraph("Encoder notes", ss["Title"]),
            Paragraph("Continuity errors mean a starved encoder.", ss["BodyText"]),
            t,
            RLImage(io.BytesIO(png(400, 200, "darkred")), width=200, height=100),
        ]  # fmt: skip
    )
    doc = parse_file(path, tmp_path)
    assert doc.title == "Encoder notes"
    assert doc.tables[0].rows == [["Code", "Meaning"], ["E-101", "Continuity errors"], ["E-311", "Process exited"]]
    text = "\n".join(b.text for b in doc.text)
    assert "starved encoder" in text and "E-101" not in text
    assert len(doc.images) == 1 and doc.images[0].mime == "image/png" and doc.images[0].page == 1


def test_unsupported_files_are_refused(tmp_path: Path):
    f = tmp_path / "x.xlsx"
    f.write_bytes(b"")
    with pytest.raises(ValueError, match="unsupported"):
        parse_file(f, tmp_path)
