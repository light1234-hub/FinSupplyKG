"""Run SEC extraction followed by source and reviewed-reference checks.
It initializes the configuration, retrieves the SEC filings once and distributes
them to the narrative and financial extraction pipelines.
"""
import argparse
from pathlib import Path

from finsupplykg.accuracy import evaluate, load_reference, write_report
from finsupplykg.config import DATA_DIR, PipelineConfig
from finsupplykg.fetch import _slug, fetch_filings
from finsupplykg.financial_pipeline import run_financial_pipeline
from finsupplykg.narrative_pipeline import run_narrative_pipeline


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, help="JSON with reviewed values and narrative passages")
    parser.add_argument("--check-saved", action="store_true",
                        help="score saved outputs for the exact filings listed in the reference, without fetching")
    args = parser.parse_args(argv)
    reference_path = args.reference or DATA_DIR / "accuracy_reference.json"
    references = {}
    if args.reference or reference_path.exists() or args.check_saved:
        try:
            references = load_reference(reference_path)
        except (OSError, ValueError) as exc:
            parser.error(f"cannot load accuracy reference {reference_path}: {exc}")

    processed = DATA_DIR / "processed"
    if args.check_saved:
        if not references:
            parser.error("--check-saved requires at least one reviewed filing")
        targets, financial_paths, narrative_paths = {}, {}, {}
        for key, reference in references.items():
            ticker, form, accession = key
            relative = Path(ticker) / form / f"{accession}.json"
            targets[key] = (reference["period_of_report"], DATA_DIR / "raw" / f"{_slug(ticker, accession)}.htm")
            financial_paths[key] = processed / "financials" / relative
            narrative_paths[key] = processed / "narratives" / relative
        scope = "saved files for all reference accessions"
        report_path = processed / "saved_accuracy_report.json"
    else:
        cfg = PipelineConfig()
        cfg.filings_per_ticker = 1
        print("FETCHING SEC FILINGS")
        filings = fetch_filings(cfg, DATA_DIR / "raw", cache_documents=True)
        print(f"Fetched {len(filings)} filing records.")
        print("RUNNING FINANCIAL EXTRACTION")
        financial_paths = {}
        run_financial_pipeline(filings, cfg, written=financial_paths)
        print("RUNNING NARRATIVE EXTRACTION")
        narrative_paths = {}
        run_narrative_pipeline(filings, cfg, written=narrative_paths)
        targets = {(r.ticker, r.form, r.accession): (r.period_of_report, Path(r.html_path))
                   for r, _ in filings}
        scope = "filings fetched and outputs written in this run"
        report_path = processed / "accuracy_report.json"

    report = evaluate(targets, financial_paths, narrative_paths, references, scope=scope)
    write_report(report, report_path)
    if not report["filings_with_reference"]:
        print("For reviewed checks, supply labels for these accessions with --reference FILE.")


if __name__ == "__main__":
    main()