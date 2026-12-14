from finsupplykg.source_check import check_inline_facts


def _context(key, start=None, member=False, company="0000000010"):
    segment = "<b:segment><dim:explicitMember dimension='test:Axis'>X</dim:explicitMember></b:segment>" if member else ""
    if start:
        period = f"<b:startDate>{start}</b:startDate><b:endDate>2024-06-30</b:endDate>"
    else:
        period = "<b:instant>2024-06-30</b:instant>"
    return f"""<b:context id="{key}"><b:entity><b:identifier scheme="http://www.sec.gov/CIK">
        {company}</b:identifier>{segment}</b:entity><b:period>{period}</b:period></b:context>"""


def _filing(tmp_path, facts, contexts=""):
    source = tmp_path / "filing.htm"
    source.write_text(f"""<html xmlns="http://www.w3.org/1999/xhtml"
          xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" xmlns:g="http://fasb.org/us-gaap/2024"
          xmlns:b="http://www.xbrl.org/2003/instance" xmlns:m="http://www.xbrl.org/2003/iso4217"
          xmlns:dim="http://xbrl.org/2006/xbrldi" xmlns:t="http://www.xbrl.org/inlineXBRL/transformation/2020-02-12">
        <ix:resources>{_context("current", "2024-04-01")}{_context("instant")}{contexts}
          <b:unit id="u1"><b:measure>m:USD</b:measure></b:unit>
          <b:unit id="u2"><b:divide><b:unitNumerator><b:measure>m:USD</b:measure></b:unitNumerator>
            <b:unitDenominator><b:measure>b:shares</b:measure></b:unitDenominator></b:divide></b:unit>
        </ix:resources>{facts}</html>""",encoding = "utf-8")
    return source


def _fact(name, value, context="current", unit="u1", attrs=""):
    return f'<ix:nonFraction name="g:{name}" contextRef="{context}" unitRef="{unit}" {attrs}>{value}</ix:nonFraction>'


def test_select_consolidated_quarter_and_resolve_units(tmp_path):
    source = _filing(tmp_path, "".join([
        _fact("Revenues", "98", "six_months"),
        _fact("Revenues", "11", "segment"),
        _fact("Revenues", "7", "annual"),
        _fact("Revenues", "1,234", attrs='format="t:num-dot-decimal" scale="6"'),
        _fact("EarningsPerShareDiluted", "1,33", unit="u2", attrs='format="t:num-comma-decimal" sign="-"'),
        _fact("Assets", "3", "instant"),
        _fact("NetIncomeLoss", "–", attrs='format="t:fixed-zero"'),
    ]), _context("six_months", "2024-01-01") + _context("segment", "2024-04-01", member=True)
       + _context("annual", "2023-07-01"))
    record = {
        "revenue": {"value": 1234000000, "unit": "USD", "period": "2024-06-30 (Q2)"},
        "eps": {"value": -1.33, "unit": "u2", "currency": "USD", "period": "2024-06-30"},
        "assets": {"value": 3, "unit": "u1", "period": "2024-06-30"},
        "net_income": {"value": 0, "unit": "u1", "period": "2024-06-30"},
    }
    report = check_inline_facts(source, "2024-06-30", "10-Q", record)
    assert all(report[key]["status"] == "match" for key in record)
    assert report["cash"]["status"] == "unavailable"
    assert report["revenue"]["source_start"] == "2024-04-01"
    annual = check_inline_facts(source, "2024-06-30", "10-K", None)
    assert annual["revenue"]["source_value"] == "7"
    assert annual["revenue"]["status"] == "mismatch"


def test_conflicts_unsupported_transforms_and_ambiguous_entities_abstain(tmp_path):
    source = _filing(tmp_path, _fact("Revenues", "10") + _fact("Revenues", "11")
                     + _fact("NetIncomeLoss", "two", attrs='format="t:numwordsen"'))
    report = check_inline_facts(source, "2024-06-30", "10-Q", None)
    assert report["revenue"]["status"] == "unavailable"
    assert report["net_income"]["status"] == "unavailable"
    source = _filing(tmp_path, _fact("Revenues", "12"), _context("co_registrant", company="0000000011"))
    assert check_inline_facts(source, "2024-06-30", "10-Q", None)["revenue"]["status"] == "unavailable"


def test_known_source_counts_wrong_value_units_period_and_missing_record(tmp_path):
    source = _filing(tmp_path, _fact("Revenues", "10") + _fact("Revenues", "10"))
    for actual in (None, {"value": 12}, {"value": 10, "unit": "EUR", "period": "2024-06-30"},
                   {"value": 10, "unit": "USD", "period": "2024-06-30 (YTD)"}):
        record = {"revenue": actual} if actual else None
        report = check_inline_facts(source, "2024-06-30", "10-Q", record)
        assert report["revenue"]["status"] == "mismatch"
        assert report["revenue"]["source_value"] == "10"


def test_missing_cache_invalid_xml_and_invalid_period(tmp_path):
    path = tmp_path / "absent.htm"
    assert all(v["status"] == "unavailable" for v in check_inline_facts(path, "2024-06-30", "10-Q", {}).values())
    path.write_text("<html>")
    assert check_inline_facts(path, "2024-06-30", "10-Q", {})["assets"]["status"] == "unavailable"
    source = _filing(tmp_path, _fact("Assets", "5", context="instant"))
    assert check_inline_facts(source, "unknown", "10-Q", {})["assets"]["status"] == "unavailable"


def test_filing_quarter_label_overrides_calendar_quarter(tmp_path):
    source = _filing(tmp_path, _fact("Revenues", "10") + '''
        <ix:nonNumeric name="dei:DocumentFiscalPeriodFocus" xmlns:dei="http://xbrl.sec.gov/dei/2024"
                       contextRef="current">Q3</ix:nonNumeric>''')
    fact = {"value": 10, "unit": "u1", "period": "2024-06-30 (Q2)"}
    assert check_inline_facts(source, "2024-06-30", "10-Q", {"revenue": fact})["revenue"]["status"] == "mismatch"
    fact["period"] = "2024-06-30 (Q3)"
    assert check_inline_facts(source, "2024-06-30", "10-Q", {"revenue": fact})["revenue"]["status"] == "match"
