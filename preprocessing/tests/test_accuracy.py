import json
from unittest.mock import Mock

import pytest

import run_preprocessing
from finsupplykg import financial_pipeline, narrative_pipeline
from finsupplykg.accuracy import evaluate, load_reference
from finsupplykg.fetch import FilingRecord
from finsupplykg.xbrl import FINANCIAL_METRICS


KEY = ("ACME", "10-Q", "current")
PERIOD = "2025-06-30"


def filing(key=KEY, **fields):
    return dict(ticker=key[0], form=key[1], accession=key[2], period_of_report=PERIOD, **fields)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def test_reviewed_financial_score_counts_missing_values_and_wrong_units(tmp_path):
    expected = {m: {"value": 15, "unit": "USD"}
                for m in ("net_income", "assets", "revenue", "cash")}
    labels = load_reference(write_json(tmp_path / "labels.json", [filing(financials=expected)]))
    financial = filing(
        net_income={"value": "15.00", "unit": "USD", "period": PERIOD + " (Q2)"},
        assets={"value": 15, "unit": "EUR", "period": PERIOD},
        revenue={"value": 30, "unit": "USD", "period": PERIOD + " (Q2)"},
    )
    paths = {KEY: write_json(tmp_path / "output.json", financial)}
    report = evaluate({KEY: (PERIOD, tmp_path / "raw.htm")}, paths, {}, labels, scope="test")
    checks = report["filings"][0]["reviewed_financials"]
    assert {name: item["status"] for name, item in checks.items()} == {
        "net_income": "match", "assets": "mismatch", "revenue": "mismatch", "cash": "mismatch",
    }
    assert report["scores"]["reviewed_financials"]["percent"] == 25
    assert report["scores"]["reviewed_financials"]["checked"] == 4


@pytest.mark.parametrize("wrong_period_in", ["reference", "output", "fact"])
def test_identical_value_from_wrong_filing_period_fails(tmp_path, wrong_period_in):
    fact = {"value": 42, "unit": "USD", "period": PERIOD}
    output = filing(cash=fact)
    reference = filing(financials={"cash": {"value": 42, "unit": "USD"}})
    if wrong_period_in == "fact":
        fact["period"] = "2024-06-30"
    else:
        (output if wrong_period_in == "output" else reference)["period_of_report"] = "2024-06-30"
    report = evaluate({KEY: (PERIOD, tmp_path / "raw.htm")},
                      {KEY: write_json(tmp_path / "output.json", output)}, {},
                      {KEY: reference}, scope="test")
    assert report["filings"][0]["reviewed_financials"]["cash"]["status"] == "mismatch"
    assert report["scores"]["reviewed_financials"]["percent"] == 0


def test_unreviewed_filing_and_out_of_scope_labels_do_not_create_scores(tmp_path):
    old = ("ACME", "10-Q", "old")
    labels = {old: filing(old, sections={"mdna": ["A reviewed sentence."]})}
    report = evaluate({KEY: (PERIOD, tmp_path / "raw.htm")}, {}, {}, labels, scope="test")
    assert report["filings_checked"] == 1 and report["filings_with_reference"] == 0
    assert report["reference_filings_outside_scope"] == [list(old)]
    for score in report["scores"].values():
        assert score["percent"] is None and score["checked"] == 0
    assert report["scores"]["inline_financials"]["unavailable"] == len(FINANCIAL_METRICS)


def test_section_passages_must_occur_in_order_in_one_expected_section(tmp_path):
    phrases = ["First result.", "Second result."]
    labels = filing(sections={key: phrases for key in ("mdna", "risk_factors", "business")})
    sections = [
        {"section": "mdna", "text": "FIRST\nresult. SECOND\u00a0result."},
        {"section": "risk_factors", "text": "Second result. First result."},
        {"section": "business", "text": "First result."},
        {"section": "business", "text": "Second result."},
    ]
    narrative = write_json(tmp_path / "output.json", filing(sections=sections))
    report = evaluate({KEY: (PERIOD, tmp_path / "raw.htm")}, {}, {KEY: narrative},
                      {KEY: labels}, scope="test")
    checks = report["filings"][0]["reviewed_sections"]
    assert {name: item["status"] for name, item in checks.items()} == {
        "mdna": "match", "risk_factors": "mismatch", "business": "mismatch",
    }
    assert report["scores"]["reviewed_sections"]["checked"] == 3


def test_runner_scores_only_fresh_output_with_old_narrative_on_disk(tmp_path, monkeypatch, capsys):
    for module in (run_preprocessing, financial_pipeline, narrative_pipeline):
        monkeypatch.setattr(module, "DATA_DIR", tmp_path)
    raw = tmp_path / "raw"
    rec = FilingRecord(**filing(), filing_date="2025-08-01", primary_document="primary.htm",
                       html_path=str(raw / "primary.htm"), text_path=str(raw / "primary.txt"))
    monkeypatch.setattr(run_preprocessing, "fetch_filings", Mock(return_value=[(rec, object())]))
    old_file = tmp_path / "processed" / "narratives" / KEY[0] / KEY[1] / (KEY[2] + ".json")
    write_json(old_file, filing(sections=[{"section": "mdna", "text": "Revenue increased."}]))
    output = filing(status="partial", missing_metrics=[m for m in FINANCIAL_METRICS if m != "cash"],
                    cash={"value": 12, "unit": "USD", "period": PERIOD})
    monkeypatch.setattr(financial_pipeline, "extract_financial_record", Mock(return_value=output))
    monkeypatch.setattr(narrative_pipeline, "extract_sections", Mock(return_value=[]))
    write_json(tmp_path / "accuracy_reference.json",
               [filing(financials={"cash": {"value": 12, "unit": "USD"}},
                       sections={"mdna": ["Revenue increased."]})])
    run_preprocessing.main([])
    report_path = tmp_path / "processed" / "accuracy_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["scores"]["reviewed_financials"]["percent"] == 100
    assert report["scores"]["reviewed_sections"]["percent"] == 0
    assert report["filings"][0]["sections_extracted"] == []
    assert str(report_path) in capsys.readouterr().out


def test_reviewed_quarter_label_applies_even_without_inline_source(tmp_path):
    labels = filing(fiscal_period="Q3", financials={"revenue": {"value": 42, "unit": "USD"}})
    wrong = filing(revenue={"value": 42, "unit": "USD", "period": PERIOD + " (Q4)"})
    report = evaluate({KEY: (PERIOD, tmp_path / "absent.htm")},
                      {KEY: write_json(tmp_path / "output.json", wrong)}, {}, {KEY: labels}, scope="test")
    assert report["scores"]["reviewed_financials"]["matched"] == 0
