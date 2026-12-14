
from lxml import etree

from .source_check import (
    _contexts,
    _unit,
    _value,
    _qname,
    _IX,
    _XBRLI,
)


def derive_operating_income(rec) -> dict | None:
    """
    Derive KLA operating income using verified
    financial components from inline XBRL.
    """

    # Only support the verified KLA calculation.
    if rec.ticker != "KLAC":
        return None

    if rec.form not in {"10-K", "10-Q"}:
        return None

    end = str(rec.period_of_report)

    try:
        parser = etree.XMLParser(
            no_network=True,
            resolve_entities=False,
        )

        root = etree.parse(
            str(rec.html_path), parser
        ).getroot()

        contexts = _contexts(root, end, rec.form)

    except (
            OSError,
            ValueError,
            TypeError,
            etree.XMLSyntaxError,
    ):
        return None

    units = {
        unit.get("id"): _unit(unit)
        for unit in root.iter(f"{_XBRLI}unit")
    }

    concepts = {
        "revenue":
            "RevenueFromContractWithCustomerExcludingAssessedTax",

        "costs":
            "CostOfRevenueAndOperatingExpense",

        "pretax":
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",

        "interest":
            "InterestExpenseNonoperating",

        "other_income":
            "OtherNonoperatingIncomeExpense",
    }

    candidates = {
        key: {} for key in concepts
    }

    # Collect eligible financial facts.
    for fact in root.iter(f"{_IX}nonFraction"):

        namespace, name = _qname(
            fact, fact.get("name")
        )

        for key, concept in concepts.items():

            if name != concept:
                continue

            # Validate the company-specific namespace.
            if key == "costs":

                date_suffix = end.replace("-", "")

                allowed_namespaces = {
                    f"http://ir.kla-tencor.com/{date_suffix}",
                    f"http://www.kla-tencor.com/{date_suffix}",
                }

                if namespace not in allowed_namespaces:
                    continue

            elif not (namespace or "").startswith(
                    "http://fasb.org/us-gaap/"
            ):
                continue

            context = contexts.get(
                fact.get("contextRef")
            )

            # Require a valid duration context.
            if not context or not context[2]:
                continue

            # Require KLA's entity identifier.
            if context[1].lstrip("0") != "319201":
                continue

            unit = units.get(fact.get("unitRef"))
            value = _value(fact)

            candidate = (context, unit, value)

            candidates[key].setdefault(
                candidate, []
            ).append(fact.get("id"))

    # Reject missing or conflicting financial facts.
    if any(
            len(group) != 1
            for group in candidates.values()
    ):
        return None

    selected = {
        key: next(iter(group))
        for key, group in candidates.items()
    }

    # Validate currency and numerical values.
    if any(
            unit != "USD"
            or value is None
            or not value.is_finite()
            for context, unit, value in selected.values()
    ):
        return None

    # All facts must share the same reporting context.
    if len({
        context
        for context, unit, value in selected.values()
    }) != 1:
        return None

    values = {
        key: candidate[2]
        for key, candidate in selected.items()
    }

    # Primary calculation.
    operating_income = (
            values["revenue"] - values["costs"]
    )

    # Reconcile using a second accounting relationship.
    reconciled_income = (
            values["pretax"]
            + values["interest"]
            - values["other_income"]
    )

    if operating_income != reconciled_income:
        return None

    # Avoid truncating fractional monetary values.
    if any(
            value != value.to_integral_value()
            for value in values.values()
    ):
        return None

    return {
        "value": int(operating_income),
        "concept": None,
        "standard_concept": "OperatingIncomeLoss",
        "label": "Derived operating income",
        "period": end,
        "unit": "USD",
        "currency": "USD",
        "method": "derived",
        "formula": "revenue - costs",
        "reconciliation":
            "pretax + interest - other_income",

        "components": {
            key: {
                "value": int(values[key]),
                "concept": concepts[key],
                "fact_ids":
                    candidates[key][selected[key]],
                "start": selected[key][0][2],
                "end": end,
                "unit": "USD",
            }
            for key in concepts
        },
    }
