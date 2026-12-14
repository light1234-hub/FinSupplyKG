"""Cross-check financial output against consolidated facts in the cached inline filing."""

from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re

from lxml import etree


_XBRLI = "{http://www.xbrl.org/2003/instance}"
_IX = "{http://www.xbrl.org/2013/inlineXBRL}"
_ISO = "http://www.xbrl.org/2003/iso4217"
_XSI = "{http://www.w3.org/2001/XMLSchema-instance}"
_INSTANT = {"assets", "cash", "inventory"}
# Keep source definitions independent of statement labels and extraction fallbacks.
_TAGS = {
    "revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
                "SalesRevenueNet", "RevenueFromContractsWithCustomers"),
    "net_income": ("NetIncomeLoss", "ProfitLossAttributableToOwnersOfParent"),
    "operating_income": ("OperatingIncomeLoss", "ProfitLossFromOperatingActivities"),
    "eps": ("EarningsPerShareDiluted", "DilutedEarningsLossPerShare"),
    "cash": ("CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents"),
    "assets": ("Assets",),
    "inventory": ("InventoryNet", "Inventories"),
}
_METRIC = {name: metric for metric, names in _TAGS.items() for name in names}


def _qname(element, value):
    prefix, _, name = (value or "").strip().partition(":")
    return element.nsmap.get(prefix), name


def _unit(unit):
    numerator = unit.find(f"{_XBRLI}measure")
    if numerator is None:
        numerator = unit.find(f"{_XBRLI}divide/{_XBRLI}unitNumerator/{_XBRLI}measure")
    measures = list(unit.iter(f"{_XBRLI}measure"))
    if numerator is None:
        return None
    namespace, currency = _qname(numerator, numerator.text)
    if namespace != _ISO or not re.fullmatch(r"[A-Z]{3}", currency):
        return None
    if len(measures) == 1 and numerator.getparent() is unit:
        return currency
    denominator = unit.find(f"{_XBRLI}divide/{_XBRLI}unitDenominator/{_XBRLI}measure")
    if (len(measures) == 2 and denominator is not None and
            _qname(denominator, denominator.text) == (_XBRLI[1:-1], "shares")):
        return f"{currency}/shares"
    return None


def _contexts(root, end, form):
    """Index only whole-entity contexts of the expected fiscal duration or instant."""
    contexts = {}
    end_day = date.fromisoformat(end)
    for context in root.iter(f"{_XBRLI}context"):
        if (context.find(f".//{_XBRLI}segment") is not None or
                context.find(f".//{_XBRLI}scenario") is not None):
            continue
        entity = context.find(f"{_XBRLI}entity/{_XBRLI}identifier")
        period = context.find(f"{_XBRLI}period")
        if entity is None or not entity.text or period is None:
            continue
        start = ""
        if period.findtext(f"{_XBRLI}instant") != end:
            if period.findtext(f"{_XBRLI}endDate") != end:
                continue
            start = period.findtext(f"{_XBRLI}startDate", "")
            try:
                days = (end_day - date.fromisoformat(start)).days
            except ValueError:
                continue
            minimum, maximum = (80, 100) if form == "10-Q" else (350, 380)
            if not minimum <= days <= maximum:
                continue
        contexts[context.get("id")] = (entity.get("scheme"), entity.text.strip(), start)
    return contexts


def _value(fact):
    """Apply supported iXBRL transforms, sign and scale without binary rounding."""
    if fact.get(f"{_XSI}nil") in {"true", "1"} or fact.get("continuedAt"):
        return None
    if fact.find(f".//{_IX}exclude") is not None:
        return None
    raw = "".join(fact.itertext()).strip()
    namespace, transform = _qname(fact, fact.get("format"))
    if fact.get("format"):
        if not (namespace or "").startswith("http://www.xbrl.org/inlineXBRL/transformation/"):
            return None
        if transform in {"fixed-zero", "zerodash"}:
            if transform == "zerodash" and raw not in {"-", "–", "—"}:
                return None
            raw = "0"
        elif transform in {"num-dot-decimal", "numdotdecimal", "num-comma-decimal", "numcommadecimal"}:
            if "comma" in transform:
                raw = raw.translate(str.maketrans(".,", ",."))
            raw = raw.replace("\u00a0", " ")
            if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,3}(?: [0-9]{3})+)(?:\.[0-9]+)?", raw):
                return None
            raw = raw.replace(",", "").replace(" ", "")
        else:
            return None
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?|\.[0-9]+", raw):
        return None
    scale = fact.get("scale", "0")
    sign = fact.get("sign")
    if not re.fullmatch(r"[+-]?[0-9]{1,2}", scale) or sign not in {None, "-"}:
        return None
    _, digits, exponent = Decimal(raw).as_tuple()
    return Decimal((int(sign == "-"), digits, exponent + int(scale)))


def period_matches(metric, actual_period, period, form, fiscal_period=None):
    allowed_periods = {period}
    if metric not in _INSTANT:
        labels = ("Q1", "Q2", "Q3", "Q4") if form == "10-Q" else ("FY",)
        if fiscal_period in labels:
            labels = (fiscal_period,)
        allowed_periods.update(f"{period} ({label})" for label in labels)
    return isinstance(actual_period, str) and actual_period in allowed_periods


def _compare(metric, candidates, units, record, period, form, fiscal_period):
    if not candidates:
        return {"status": "unavailable", "reason": "No comparable consolidated tagged fact for this period."}
    # Entity and start date must also agree, even if the numeric values coincide.
    if len(candidates) != 1:
        return {"status": "unavailable", "reason": "Conflicting values, units, entities or start dates."}
    (context, unit, value), source = next(iter(candidates.items()))
    if value is None or unit is None:
        return {"status": "unavailable", "reason": "Unsupported source value or unit."}
    actual = (record or {}).get(metric)
    details = {
        "source_value": format(value, "f"), "source_unit": unit, "source_concept": source,
        "source_start": context[2] or None, "source_end": period, "fiscal_period": fiscal_period,
    }
    if not isinstance(actual, dict) or actual.get("value") is None:
        return {**details, "status": "mismatch", "reason": "Missing extracted value."}
    actual_unit = actual.get("unit")
    resolved = units.get(actual_unit, actual_unit) if isinstance(actual_unit, str) else None
    details.update(extracted_value=str(actual["value"]), extracted_unit=resolved, extracted_period=actual.get("period"))
    try:
        amount = Decimal(str(actual["value"]))
    except InvalidOperation:
        amount = None
    if amount is None or not amount.is_finite() or amount != value:
        return {**details, "status": "mismatch", "reason": "Extracted value differs."}
    if resolved != unit or (actual.get("currency") and actual["currency"] != unit.split("/")[0]):
        return {**details, "status": "mismatch", "reason": "Extracted unit or currency differs."}
    if not period_matches(metric, actual.get("period"), period, form, fiscal_period):
        return {**details, "status": "mismatch", "reason": "Missing or incorrect extracted period."}
    return {**details, "status": "match", "reason": "Value, unit and reporting period agree."}


def check_inline_facts(html_path: Path, period_of_report: str, form: str, record: dict | None) -> dict:
    """Read the local primary filing and compare each supported metric against its tagged facts."""
    def unavailable(reason):
        return {metric: {"status": "unavailable", "reason": reason} for metric in _TAGS}

    if form not in {"10-K", "10-Q", "20-F"}:
        return unavailable("Form has no structured financial extraction.")
    try:
        parser = etree.XMLParser(no_network=True, resolve_entities=False)
        root = etree.parse(str(html_path), parser).getroot()
        contexts = _contexts(root, period_of_report, form)
    except (OSError, etree.XMLSyntaxError, TypeError, ValueError):
        return unavailable("Primary filing unavailable, invalid inline XML, or invalid reporting date.")
    if len({context[:2] for context in contexts.values()}) > 1:
        return unavailable("Multiple reporting entities in the primary filing.")
    units = {unit.get("id"): _unit(unit) for unit in root.iter(f"{_XBRLI}unit")}
    period_labels = set()
    for fact in root.iter(f"{_IX}nonNumeric"):
        namespace, name = _qname(fact, fact.get("name"))
        if name == "DocumentFiscalPeriodFocus" and re.fullmatch(r"https?://xbrl\.sec\.gov/dei/[^/]+", namespace or ""):
            period_labels.add("".join(fact.itertext()).strip())
    if len(period_labels) > 1:
        return unavailable("Filing has conflicting fiscal period labels.")
    fiscal_period = next(iter(period_labels), None)
    candidates = {metric: {} for metric in _TAGS}
    for fact in root.iter(f"{_IX}nonFraction"):
        namespace, name = _qname(fact, fact.get("name"))
        metric = _METRIC.get(name)
        if not metric or not re.match(r"https?://(?:fasb\.org/us-gaap/|xbrl\.ifrs\.org/taxonomy/[^/]+/ifrs-full$)", namespace or ""):
            continue
        context = contexts.get(fact.get("contextRef"))
        if context is None or (metric in _INSTANT) != (context[2] == ""):
            continue
        unit = units.get(fact.get("unitRef"))
        if unit and (metric == "eps") != unit.endswith("/shares"):
            continue
        candidates[metric][context, unit, _value(fact)] = fact.get("name")
    return {metric: _compare(metric, facts, units, record, period_of_report, form, fiscal_period)
            for metric, facts in candidates.items()}