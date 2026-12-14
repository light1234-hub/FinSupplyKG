from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest

from finsupplykg import xbrl


def filing_record(form="10-Q"):
    return SimpleNamespace(ticker="EX", accession="example", form=form,
                           period_of_report="2024-09-28")


def test_quarterly_statements_require_a_quarter_column():
    rec = filing_record()
    ytd = "2024-09-28 (YTD)"
    quarter = "2024-09-28 (Q3)"
    columns = [ytd, "2024-09-28"]
    assert xbrl.select_statement_period_column(pd.DataFrame(columns=columns), rec) is None
    assert xbrl.select_statement_period_column(pd.DataFrame(columns=columns + [quarter]), rec) == quarter
    assert xbrl.select_statement_period_column(pd.DataFrame(columns=columns), rec, "instant") == "2024-09-28"


@pytest.mark.parametrize("form", ["10-K", "20-F"])
def test_annual_statements_require_an_annual_column(form):
    rec = filing_record(form)
    columns = ["2024-09-28 (Q4)", "2023-09-28 (FY)"]
    assert xbrl.select_statement_period_column(pd.DataFrame(columns=columns), rec) is None
    columns.append("2024-09-28 (FY)")
    assert xbrl.select_statement_period_column(pd.DataFrame(columns=columns), rec) == columns[-1]


def test_companyfacts_rejects_wrong_lengths_and_accepts_53_week_year():
    rec = filing_record()
    wrong_dates = [
        {"start": start, "end": rec.period_of_report}
        for start in ("2024-04-01", "2024-09-01", "invalid")
    ]
    quarter = {"start": "2024-06-30", "end": rec.period_of_report}
    year = {"start": "2023-09-24", "end": rec.period_of_report}
    assert xbrl.select_quarter_fact(wrong_dates + [year], rec) is None
    assert xbrl.select_quarter_fact(wrong_dates + [year, quarter], rec) == quarter
    assert xbrl.select_annual_fact(wrong_dates + [quarter], rec) is None
    assert xbrl.select_annual_fact(wrong_dates + [quarter, year], rec) == year


def test_filing_fallback_checks_actual_dates_even_if_fiscal_period_is_fy():
    rec = filing_record()
    common = {"period_end": rec.period_of_report, "period_type": "duration",
              "fiscal_period": "FY", "unit_ref": "usd", "currency": "USD"}
    facts = pd.DataFrame([
        {**common, "period_start": "2024-01-01", "numeric_value": 800},
        {**common, "period_start": "2024-06-30", "numeric_value": 300},
    ])
    filing = Mock()
    query = filing.xbrl.return_value.facts.query.return_value
    to_dataframe = query.by_concept.return_value.by_dimension.return_value.to_dataframe
    to_dataframe.return_value = facts
    assert xbrl.fallback_filing_metric({}, rec, filing, "revenue")["value"] == 300
    to_dataframe.return_value = facts.iloc[:1]
    assert xbrl.fallback_filing_metric({}, rec, filing, "revenue") is None


def test_companyfacts_error_still_attempts_filing_fallback(monkeypatch):
    monkeypatch.setattr(xbrl, "fallback_companyfacts_metric", Mock(side_effect=OSError("offline")))
    fact = {"value": 300}
    monkeypatch.setattr(xbrl, "fallback_filing_metric", Mock(return_value=fact))
    record = xbrl.apply_financial_fallbacks({}, filing_record(), object(), "test identity", ["revenue"])
    assert record["revenue"] == fact


def test_display_quarter_corrected_from_filing_after_date_and_value_match():
    rec = filing_record()
    source = Mock()
    source.entity_info = {"fiscal_period": "Q3"}
    query = source.facts.query.return_value.by_concept.return_value.by_dimension.return_value
    query.to_dataframe.return_value = pd.DataFrame([{
        "period_end": rec.period_of_report, "period_start": "2024-06-30", "period_type": "duration",
        "numeric_value": 42, "currency": "USD", "unit_ref": "USD"
    }])
    fact = {"value": 42, "concept": "us-gaap:Revenues", "period": f"{rec.period_of_report} (Q4)"}
    assert xbrl.add_fact_metadata(source, rec, fact, "duration")["period"] == f"{rec.period_of_report} (Q3)"
    fact["value"] = 126
    assert xbrl.add_fact_metadata(source, rec, fact, "duration") is None
