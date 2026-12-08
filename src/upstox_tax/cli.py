"""Command-line interface for upstox-tax-eligibility."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Sequence

from .exporters import (
    export_holdings_csv,
    export_html,
    export_json,
    format_table,
    render_lots_text,
    render_realized_text,
    render_schedule_text,
    render_summary_text,
    write_output,
)
from .models import HoldingPeriodCategory
from .service import build_report_from_paths, inspect_mappings


def _parse_date(raw: str) -> date:
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid date '{raw}'; expected YYYY-MM-DD") from exc


def _add_common_input_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "paths",
        nargs="+",
        help="Upstox .xlsx files and/or directories containing holdings_*.xlsx and trade_*.xlsx",
    )
    parser.add_argument(
        "--as-of",
        type=_parse_date,
        default=None,
        help="Reference date (YYYY-MM-DD) for LTCG/STCG classification (default: holdings report date or today)",
    )
    parser.add_argument(
        "--ltcg-months",
        type=int,
        default=12,
        help="Holding period threshold in months for LTCG (default: 12)",
    )
    parser.add_argument(
        "--mapping",
        type=Path,
        default=None,
        help="Optional JSON file mapping trade scrip_code/company to ISIN",
    )
    parser.add_argument(
        "--format",
        choices=["table", "json", "csv", "html"],
        default="table",
        help="Output format (default: table)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Write output to file instead of stdout",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="upstox-tax",
        description="Process Upstox Holdings & Tradebook Excel exports for LTCG/STCG tax eligibility.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_analyze = sub.add_parser("analyze", help="Run full portfolio tax-eligibility & reconciliation report")
    _add_common_input_args(p_analyze)
    p_analyze.add_argument("--scrip", default=None, help="Filter output by scrip name, ISIN, or code")
    p_analyze.add_argument("--lots", action="store_true", help="Include lot-by-lot breakdown in table output")

    p_lots = sub.add_parser("lots", help="List open tax lots with LTCG eligibility dates")
    _add_common_input_args(p_lots)
    p_lots.add_argument("--scrip", default=None, help="Filter by scrip name, ISIN, or code")
    p_lots.add_argument("--category", choices=["LTCG", "STCG"], default=None, help="Filter by tax category")

    p_sched = sub.add_parser("schedule", help="Show upcoming STCG -> LTCG eligibility schedule")
    _add_common_input_args(p_sched)
    p_sched.add_argument("--within-days", type=int, default=None, help="Only show lots maturing within N days")

    p_real = sub.add_parser("realized", help="Show realized capital gains/losses from trades")
    _add_common_input_args(p_real)
    p_real.add_argument("--fy", default=None, help="Filter by Financial Year, e.g. 'FY 2026-27'")

    p_map = sub.add_parser("mappings", help="Inspect tradebook scrip-code -> ISIN resolution")
    p_map.add_argument("paths", nargs="+", help="Upstox .xlsx files and/or directories")
    p_map.add_argument("--mapping", type=Path, default=None, help="Optional existing JSON mapping file")
    p_map.add_argument("--write-template", type=Path, default=None, help="Write JSON template for overrides")
    p_map.add_argument("--format", choices=["table", "json"], default="table")
    p_map.add_argument("--out", type=Path, default=None)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "mappings":
            rows = inspect_mappings(args.paths, mapping_file=args.mapping)
            if args.write_template:
                template = {
                    r["scrip_code"] or r["trade_company"] or "": r["isin"] or ""
                    for r in rows
                }
                write_output(json.dumps(template, indent=2), args.write_template)
            if args.format == "json":
                write_output(json.dumps(rows, indent=2), args.out)
            else:
                table = format_table(
                    ["Scrip Code", "Trade Company", "ISIN", "Holdings Name", "Matched By"],
                    [
                        [
                            r["scrip_code"] or "-",
                            (r["trade_company"] or "-")[:30],
                            r["isin"] or "-",
                            (r["holding_scrip_name"] or "-")[:24],
                            r["matched_by"] or "-",
                        ]
                        for r in rows
                    ],
                )
                write_output(table, args.out)
            return 0

        report = build_report_from_paths(
            paths=args.paths,
            as_of_date=args.as_of,
            ltcg_months=args.ltcg_months,
            mapping_file=args.mapping,
        )

        if args.format == "json":
            write_output(export_json(report), args.out)
            return 0
        if args.format == "csv":
            write_output(export_holdings_csv(report), args.out)
            return 0
        if args.format == "html":
            write_output(export_html(report), args.out)
            return 0

        # table output per subcommand
        if args.command == "analyze":
            text = render_summary_text(
                report, scrip_filter=args.scrip, include_lots=args.lots
            )
            write_output(text, args.out)
        elif args.command == "lots":
            lots = [l for s in report.scrips for l in s.lots]
            if args.scrip:
                needle = args.scrip.strip().lower()
                lots = [
                    l
                    for l in lots
                    if needle in l.scrip_name.lower()
                    or (l.isin and needle in l.isin.lower())
                    or (l.scrip_code and needle in l.scrip_code.lower())
                ]
            if args.category:
                cat = HoldingPeriodCategory(args.category)
                lots = [l for l in lots if l.category == cat]
            write_output(render_lots_text(lots), args.out)
        elif args.command == "schedule":
            upcoming = report.upcoming_ltcg_lots(within_days=args.within_days)
            write_output(render_schedule_text(upcoming), args.out)
        elif args.command == "realized":
            gains = report.realized_gains
            if args.fy:
                gains = [g for g in gains if g.financial_year.lower() == args.fy.strip().lower()]
            write_output(render_realized_text(gains), args.out)

        return 0
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
