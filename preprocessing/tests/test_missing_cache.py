from types import SimpleNamespace

from finsupplykg.config import PipelineConfig
from finsupplykg.fetch import FilingRecord
from finsupplykg.parse import extract_sections


def annual_filing(tmp_path):
    return FilingRecord(
        ticker="ACME", form="10-K", accession="example", filing_date="2025-02-01",
        period_of_report="2024-12-31", primary_document="report.htm",
        html_path=str(tmp_path / "report.htm"), text_path=str(tmp_path / "report.txt"),
    )


def test_missing_text_and_html_still_uses_edgartools(tmp_path):
    record = annual_filing(tmp_path)
    business = "We make precision instruments."
    filing = SimpleNamespace(obj=lambda: SimpleNamespace(business=business))
    sections = extract_sections(record, filing, PipelineConfig(min_section_chars=10))
    assert [(s.section, s.method, s.text) for s in sections] == [
        ("business", "edgartools", business)
    ]


def test_missing_html_still_uses_cached_text(tmp_path):
    record = annual_filing(tmp_path)
    text = "Item 1. Business\nWe make precision instruments."
    (tmp_path / "report.txt").write_text(text, encoding="utf-8")
    filing = SimpleNamespace(obj=lambda: None)
    sections = extract_sections(record, filing, PipelineConfig(min_section_chars=10))
    assert [(s.section, s.method, s.text) for s in sections] == [
        ("business", "regex", text)
    ]
