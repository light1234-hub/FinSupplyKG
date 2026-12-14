"""Compare this run's outputs with the filing and optional reviewed references."""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import NamedTemporaryFile

from .financial_pipeline import STRUCTURED_FORMS
from .normalize import normalize_text
from .source_check import check_inline_facts, period_matches
from .xbrl import FINANCIAL_METRICS


def _number(value):
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return None
    try:
        n = Decimal(str(value))
    except InvalidOperation:
        return None
    return n if n.is_finite() else None


def _unit(value):
    return re.sub(r"(/shares?|pershares?)$", "/shares", str(value).casefold())


def _text(value):
    return " ".join(normalize_text(value).casefold().split())


def _key(row):
    return tuple(row.get(field) for field in ("ticker", "form", "accession"))


def load_reference(path: Path) -> dict:
    """Validate hand-reviewed facts and ordered text passages before extraction."""
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError("reference must be a JSON list of filings")
    references = {}
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError(f"reference filing {i} must be an object")
        key = _key(row)
        if any(not isinstance(k, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", k)
               for k in key):
            raise ValueError(f"invalid ticker, form or accession in reference filing {i}")
        if key in references:
            raise ValueError(f"duplicate reference filing {key}")
        try:
            date.fromisoformat(row["period_of_report"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{key} needs an ISO period_of_report") from exc
        if "fiscal_period" in row:
            allowed = ("Q1", "Q2", "Q3", "Q4") if row["form"] == "10-Q" else ("FY",)
            if row["fiscal_period"] not in allowed:
                raise ValueError(f"{key} has an invalid fiscal_period")
        facts, sections = row.get("financials", {}), row.get("sections", {})
        if not isinstance(facts, dict) or not isinstance(sections, dict) or not (facts or sections):
            raise ValueError(f"{key} needs reviewed financials or sections")
        for metric, expected in facts.items():
            if (metric not in FINANCIAL_METRICS or key[1] not in STRUCTURED_FORMS
                    or not isinstance(expected, dict) or _number(expected.get("value")) is None
                    or not isinstance(expected.get("unit"), str) or not expected["unit"].strip()):
                raise ValueError(f"invalid reference financial metric {key} {metric}")
        for section, phrases in sections.items():
            if (not section or not isinstance(phrases, list) or not phrases
                    or any(not isinstance(p, str) or not _text(p) for p in phrases)):
                raise ValueError(f"{key} {section} needs a list of reviewed passages")
        references[key] = row
    return references


def _read_output(path, key, period, issues, kind):
    if path is None:
        issues.append(f"No {kind} output saved.")
        return {}
    try:
        row = json.loads(path.read_text(encoding="utf-8"), parse_constant=str)
    except (OSError, ValueError) as exc:
        issues.append(f"Cannot read {kind} output: {exc}")
        return {}
    if not isinstance(row, dict) or _key(row) != key or row.get("period_of_report") != period:
        issues.append(f"{kind.capitalize()} output has the wrong filing identity or reporting period.")
        return {}
    return row


def _review_facts(record, expected, inline, period, form, fiscal_period):
    checks = {}
    for metric, label in expected.items():
        fact = record.get(metric)
        actual = None
        matches = False
        if isinstance(fact, dict):
            actual = {k: fact.get(k) for k in ("value", "unit", "currency", "period")}
            unit = inline.get(metric, {}).get("extracted_unit") or actual["unit"]
            currency = actual["currency"]
            matches = (
                    _number(actual["value"]) == _number(label["value"])
                    and _unit(unit) == _unit(label["unit"])
                    and (currency is None or str(currency).casefold() == _unit(label["unit"]).split("/")[0])
                    and period_matches(metric, actual["period"], period, form, fiscal_period)
            )
        checks[metric] = {"status": "match" if matches else "mismatch",
                          "expected": {"value": label["value"], "unit": label["unit"]}, "actual": actual}
    return checks


def _missing_passage(text, phrases):
    start = 0
    for phrase in phrases:
        needle = _text(phrase)
        pos = text.find(needle, start)
        if pos < 0:
            return phrase
        start = pos + len(needle)
    return None


def _review_sections(sections, labels):
    checks = {}
    for name, phrases in labels.items():
        candidates = [s for s in sections if s.get("section") == name]
        failures = [_missing_passage(_text(s["text"]), phrases) for s in candidates]
        if None in failures:
            checks[name] = {"status": "match"}
        elif failures:
            checks[name] = {"status": "mismatch", "missing_or_out_of_order": failures[0]}
        else:
            checks[name] = {"status": "mismatch", "reason": "Section missing"}
    return checks


def _score(counter):
    matched = counter["match"]
    tested = matched + counter["mismatch"]
    return {"matched": matched, "checked": tested, "unavailable": counter["unavailable"],
            "percent": round(100 * matched / tested, 2) if tested else None}


def evaluate(targets, financial_paths, narrative_paths, references, *, scope):
    """targets maps (ticker, form, accession) to (report end, primary HTML path)."""
    counts = {name: Counter() for name in ("inline_financials", "reviewed_financials", "reviewed_sections")}
    filings = []
    for key, (period, html_path) in targets.items():
        ticker, form, accession = key
        issues = []
        filing = dict(ticker=ticker, form=form, accession=accession, period_of_report=period, issues=issues)
        row = references.get(key, {})
        record = {}
        if form in STRUCTURED_FORMS:
            record = _read_output(financial_paths.get(key), key, period, issues, "financial")
            missing = [m for m in FINANCIAL_METRICS if not isinstance(record.get(m), dict)
                       or _number(record[m].get("value")) is None]
            if missing and record:
                issues.append("Missing financial values: " + ", ".join(missing))
            filing["inline_financials"] = check_inline_facts(html_path, period, form, record)
        narrative = _read_output(narrative_paths.get(key), key, period, issues, "narrative")
        sections = narrative.get("sections", [])
        if not isinstance(sections, list):
            sections = []
        sections = [s for s in sections if isinstance(s, dict) and isinstance(s.get("text"), str)
                    and s["text"].strip() and isinstance(s.get("section"), str)]
        if narrative and not sections:
            issues.append("No nonempty sections in narrative output.")
        filing["sections_extracted"] = [s["section"] for s in sections]
        if row:
            filing["reference_source"] = row.get("source")
            filing["reviewed_fiscal_period"] = row.get("fiscal_period")
            if row["period_of_report"] != period:
                issues.append("Reference and filing reporting periods differ.")
                record, sections = {}, []
            filing["reviewed_financials"] = _review_facts(
                record, row.get("financials", {}), filing.get("inline_financials", {}),
                period, form, row.get("fiscal_period")
            )
            filing["reviewed_sections"] = _review_sections(sections, row.get("sections", {}))
        for name, counter in counts.items():
            counter.update(c["status"] for c in filing.get(name, {}).values())
        filings.append(filing)
    return {
        "scope": scope, "filings_checked": len(targets),
        "filings_with_reference": len(references.keys() & targets.keys()),
        "reference_filings_outside_scope": [list(k) for k in sorted(references.keys() - targets.keys())],
        "scores": {name: _score(count) for name, count in counts.items()}, "filings": filings,
    }


def write_report(report, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            json.dump(report, f, indent=2, ensure_ascii=False, allow_nan=False)
            f.write("\n")
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    print("\nPOST-PROCESSING ACCURACY CHECK")
    print(f"{report['filings_checked']} filings in scope; {report['filings_with_reference']} with reviewed references")
    titles = {"inline_financials": "Financial agreement with inline XBRL",
              "reviewed_financials": "Reviewed financial accuracy",
              "reviewed_sections": "Reviewed section passage checks"}
    for name, score in report["scores"].items():
        pct = "N/A" if score["percent"] is None else f"{score['percent']:.2f}%"
        print(f"{titles[name]}: {pct} ({score['matched']}/{score['checked']} matched"
              f", {score['unavailable']} unavailable)")
    mismatches = sum(s["checked"] - s["matched"] for s in report["scores"].values())
    filings_with_issues = sum(bool(f["issues"]) for f in report["filings"])
    print(f"{mismatches} failed checks; {filings_with_issues} filings with output issues")
    print(f"Report and per-filing issues: {path}")