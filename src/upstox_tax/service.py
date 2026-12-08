"""High-level orchestration API shared by the CLI and future GUI/Web frontends."""

from __future__ import annotations

from collections import Counter
from datetime import date
from pathlib import Path
from typing import Iterable

from .models import AccountMetadata, HoldingRecord, PortfolioReport, TradeRecord
from .parsers import ParsedReport, parse_upstox_file
from .scrip_mapper import ScripMapper, ScripResolution
from .tax_engine import evaluate_portfolio


def discover_excel_files(paths: Iterable[str | Path]) -> list[Path]:
    """Expand files and directories into a sorted list of unique .xlsx paths."""
    found: list[Path] = []
    seen: set[Path] = set()
    for raw in paths:
        p = Path(raw).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"Path not found: {p}")
        if p.is_dir():
            for child in sorted(p.glob("*.xlsx")):
                if child.name.startswith("~$"):
                    continue
                if child not in seen:
                    seen.add(child)
                    found.append(child)
        else:
            if p not in seen:
                seen.add(p)
                found.append(p)
    if not found:
        raise ValueError("No .xlsx files found in the provided path(s).")
    return found


def _trade_dedup_key(t: TradeRecord) -> tuple[object, ...]:
    return (
        t.trade_date,
        t.scrip_code,
        t.company.upper(),
        t.side,
        t.quantity,
        round(t.price, 4),
        t.trade_num,
        t.trade_time,
    )


def _merge_trades_across_files(trade_reports: list[ParsedReport]) -> list[TradeRecord]:
    """Combine tradebooks while deduplicating overlapping rows across different files."""
    merged: list[TradeRecord] = []
    seen_counts: Counter[tuple[object, ...]] = Counter()

    for report in trade_reports:
        file_counts: Counter[tuple[object, ...]] = Counter()
        for trade in report.trades:
            key = _trade_dedup_key(trade)
            file_counts[key] += 1
            if file_counts[key] > seen_counts[key]:
                merged.append(trade)
        for key, cnt in file_counts.items():
            if cnt > seen_counts[key]:
                seen_counts[key] = cnt
    return merged


def _pick_account_metadata(
    holding_reports: list[ParsedReport], trade_reports: list[ParsedReport]
) -> AccountMetadata:
    for r in holding_reports:
        if r.account.ucc or r.account.name or r.account.pan:
            return r.account
    for r in trade_reports:
        if r.account.ucc or r.account.name or r.account.pan:
            return r.account
    return AccountMetadata()


def build_report_from_paths(
    paths: Iterable[str | Path],
    as_of_date: date | None = None,
    ltcg_months: int = 12,
    mapping_file: str | Path | None = None,
    user_overrides: dict[str, str] | None = None,
) -> PortfolioReport:
    """Discover, parse, deduplicate, and evaluate Upstox Excel files from paths."""
    excel_files = discover_excel_files(paths)
    parsed = [parse_upstox_file(p) for p in excel_files]

    holding_reports = [r for r in parsed if r.report_type == "holding"]
    trade_reports = [r for r in parsed if r.report_type == "trade"]

    extra_warnings: list[str] = []
    holdings: list[HoldingRecord] = []
    chosen_holdings_files: list[str] = []
    if holding_reports:
        # If multiple holdings files are given, use the latest by report_date_till
        holding_reports.sort(
            key=lambda r: (r.account.report_date_till or date.min, r.source_file)
        )
        latest_holding = holding_reports[-1]
        holdings = latest_holding.holdings
        chosen_holdings_files = [latest_holding.source_file]
        if len(holding_reports) > 1:
            extra_warnings.append(
                f"Multiple holdings files found; using latest snapshot: {latest_holding.source_file}."
            )

    trades = _merge_trades_across_files(trade_reports)
    account = _pick_account_metadata(holding_reports, trade_reports)

    if mapping_file and not user_overrides:
        mapper = ScripMapper.from_mapping_file(holdings, mapping_file)
    else:
        mapper = ScripMapper(holdings, user_overrides=user_overrides)

    report = evaluate_portfolio(
        holdings=holdings,
        trades=trades,
        account=account,
        holdings_files=chosen_holdings_files,
        trade_files=[r.source_file for r in trade_reports],
        as_of_date=as_of_date,
        ltcg_months=ltcg_months,
        mapper=mapper,
    )
    report.warnings = extra_warnings + report.warnings
    return report


def analyze_files(
    holdings_paths: Iterable[str | Path] = (),
    trade_paths: Iterable[str | Path] = (),
    as_of_date: date | None = None,
    ltcg_months: int = 12,
    mapping_file: str | Path | None = None,
) -> PortfolioReport:
    """Explicit convenience entrypoint accepting separate holdings and trade paths."""
    all_paths = [*holdings_paths, *trade_paths]
    return build_report_from_paths(
        paths=all_paths,
        as_of_date=as_of_date,
        ltcg_months=ltcg_months,
        mapping_file=mapping_file,
    )


def inspect_mappings(
    paths: Iterable[str | Path],
    mapping_file: str | Path | None = None,
) -> list[dict[str, str | None]]:
    """Return resolved scrip-code -> ISIN mappings for all trades in the given paths."""
    excel_files = discover_excel_files(paths)
    parsed = [parse_upstox_file(p) for p in excel_files]
    holding_reports = [r for r in parsed if r.report_type == "holding"]
    trade_reports = [r for r in parsed if r.report_type == "trade"]

    holdings = holding_reports[-1].holdings if holding_reports else []
    mapper = ScripMapper.from_mapping_file(holdings, mapping_file)

    seen: dict[tuple[str, str], ScripResolution] = {}
    for tr in trade_reports:
        for t in tr.trades:
            key = (t.scrip_code, t.company)
            if key not in seen:
                seen[key] = mapper.resolve(t)

    rows: list[dict[str, str | None]] = []
    for (code, company), res in sorted(seen.items(), key=lambda x: (x[0][1].upper(), x[0][0])):
        rows.append(
            {
                "scrip_code": code,
                "trade_company": company,
                "isin": res.isin,
                "holding_scrip_name": res.scrip_name if res.isin else None,
                "matched_by": res.matched_by,
            }
        )
    return rows
