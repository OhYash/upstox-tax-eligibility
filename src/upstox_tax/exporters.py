"""Terminal table, JSON, CSV, and standalone HTML report formatters/exporters."""

from __future__ import annotations

import csv
import html
import io
import json
from pathlib import Path
from typing import Sequence

from .models import HoldingPeriodCategory, PortfolioReport, RealizedGain, ScripEligibilitySummary, TaxLot


def _fmt_num(val: float | None, decimals: int = 2) -> str:
    if val is None:
        return "-"
    if decimals == 0:
        return f"{val:,.0f}"
    return f"{val:,.{decimals}f}"


def _fmt_qty(val: float | None) -> str:
    if val is None:
        return "-"
    if abs(val - round(val)) < 1e-6:
        return f"{int(round(val)):,}"
    return f"{val:,.4f}".rstrip("0").rstrip(".")


def format_table(headers: Sequence[str], rows: Sequence[Sequence[str]], right_align: set[int] | None = None) -> str:
    right = right_align or set()
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def fmt_row(row: Sequence[str]) -> str:
        parts = []
        for i, cell in enumerate(row):
            if i in right:
                parts.append(cell.rjust(widths[i]))
            else:
                parts.append(cell.ljust(widths[i]))
        return " | ".join(parts)

    sep = "-+-".join("-" * w for w in widths)
    lines = [fmt_row(headers), sep]
    for row in rows:
        lines.append(fmt_row(row))
    return "\n".join(lines)


def render_summary_text(report: PortfolioReport, scrip_filter: str | None = None, include_lots: bool = False) -> str:
    """Render a human-readable CLI summary of the portfolio tax eligibility report."""
    lines: list[str] = []
    acc = report.account
    lines.append("Upstox Capital Gains Tax Eligibility Report")
    lines.append("=" * 43)
    if acc.name or acc.ucc:
        lines.append(f"Client       : {acc.name or '-'} (UCC: {acc.ucc or '-'}, PAN: {acc.pan or '-'})")
    lines.append(f"As-Of Date   : {report.as_of_date.isoformat()}")
    if report.holdings_files:
        lines.append(f"Holdings     : {', '.join(report.holdings_files)}")
    if report.trade_files:
        lines.append(f"Tradebooks   : {', '.join(report.trade_files)}")
    lines.append("")

    ltcg_pct = (
        (report.total_ltcg_market_value / report.total_valuation * 100.0)
        if report.total_valuation > 0
        else 0.0
    )
    lines.append("Portfolio Summary")
    lines.append("-" * 17)
    lines.append(f"Total Scrips         : {len(report.scrips)}")
    lines.append(
        f"Total Qty            : {_fmt_qty(report.total_holding_qty)} "
        f"(LTCG: {_fmt_qty(report.total_ltcg_qty)} | STCG: {_fmt_qty(report.total_stcg_qty)} | "
        f"Pre-period Opening: {_fmt_qty(report.total_opening_qty)})"
    )
    lines.append(
        f"Total Valuation      : Rs {_fmt_num(report.total_valuation)} "
        f"(LTCG Eligible: Rs {_fmt_num(report.total_ltcg_market_value)} [{ltcg_pct:.1f}%] | "
        f"STCG: Rs {_fmt_num(report.total_stcg_market_value)})"
    )

    realized_fy = report.realized_summary_by_fy()
    if realized_fy:
        lines.append("")
        lines.append("Realized Gains by Financial Year")
        lines.append("-" * 32)
        fy_rows = [
            [fy, _fmt_num(vals["LTCG"]), _fmt_num(vals["STCG"]), _fmt_num(vals["total"])]
            for fy, vals in realized_fy.items()
        ]
        lines.append(
            format_table(["Financial Year", "LTCG (Rs)", "STCG (Rs)", "Total (Rs)"], fy_rows, {1, 2, 3})
        )

    scrips = _filter_scrips(report.scrips, scrip_filter)
    lines.append("")
    lines.append("Holdings Tax-Eligibility Breakdown")
    lines.append("-" * 34)
    h_headers = [
        "Scrip Name",
        "ISIN",
        "Qty",
        "LTCG Qty",
        "STCG Qty",
        "Open Qty",
        "Valuation",
        "LTCG Value",
        "Next LTCG",
        "Status",
    ]
    h_rows = [
        [
            s.scrip_name[:24],
            s.isin or "-",
            _fmt_qty(s.ltcg_eligible_qty + s.stcg_qty),
            _fmt_qty(s.ltcg_eligible_qty),
            _fmt_qty(s.stcg_qty),
            _fmt_qty(s.opening_balance_qty),
            _fmt_num(s.current_valuation),
            _fmt_num(s.ltcg_market_value),
            s.next_ltcg_date.isoformat() if s.next_ltcg_date else "-",
            s.reconciliation_status.value,
        ]
        for s in scrips
    ]
    lines.append(format_table(h_headers, h_rows, {2, 3, 4, 5, 6, 7}))

    if include_lots:
        lots = [lot for s in scrips for lot in s.lots]
        lines.append("")
        lines.append(render_lots_text(lots))

    upcoming = report.upcoming_ltcg_lots()
    if scrip_filter:
        needle = scrip_filter.strip().lower()
        upcoming = [
            l for l in upcoming if needle in l.scrip_name.lower() or (l.isin and needle in l.isin.lower())
        ]
    if upcoming:
        lines.append("")
        lines.append("Upcoming STCG -> LTCG Eligibility Schedule")
        lines.append("-" * 42)
        lines.append(render_schedule_text(upcoming))

    if report.corporate_actions_detected:
        lines.append("")
        lines.append(
            f"Corporate Actions Detected: {len(report.corporate_actions_detected)} stock-split adjustment pair(s) preserved original acquisition dates."
        )

    if report.warnings:
        lines.append("")
        lines.append("Warnings")
        lines.append("-" * 8)
        for w in report.warnings:
            lines.append(f"  - {w}")

    return "\n".join(lines)


def render_lots_text(lots: Sequence[TaxLot]) -> str:
    headers = [
        "Scrip Name",
        "Acq Date",
        "Qty",
        "Cost/Unit",
        "Rate",
        "Unrealized",
        "Cat",
        "LTCG Date",
        "Days Left",
        "Source",
    ]
    rows = [
        [
            l.scrip_name[:22],
            l.acquisition_date.isoformat() if l.acquisition_date else "PRE-PERIOD",
            _fmt_qty(l.remaining_qty),
            _fmt_num(l.cost_per_unit),
            _fmt_num(l.current_rate),
            _fmt_num(l.unrealized_gain),
            l.category.value,
            l.ltcg_eligible_date.isoformat() if l.ltcg_eligible_date else "Eligible",
            str(l.days_to_ltcg) if l.category == HoldingPeriodCategory.STCG else "0",
            l.source.value,
        ]
        for l in lots
    ]
    return format_table(headers, rows, {2, 3, 4, 5, 8})


def render_schedule_text(lots: Sequence[TaxLot]) -> str:
    headers = [
        "LTCG Eligible Date",
        "Days Left",
        "Scrip Name",
        "ISIN",
        "Qty",
        "Acq Date",
        "Market Value",
        "Unrealized",
        "Source",
    ]
    rows = [
        [
            l.ltcg_eligible_date.isoformat() if l.ltcg_eligible_date else "-",
            str(l.days_to_ltcg),
            l.scrip_name[:24],
            l.isin or "-",
            _fmt_qty(l.remaining_qty),
            l.acquisition_date.isoformat() if l.acquisition_date else "-",
            _fmt_num(l.market_value),
            _fmt_num(l.unrealized_gain),
            l.source.value,
        ]
        for l in lots
    ]
    return format_table(headers, rows, {1, 4, 6, 7})


def render_realized_text(gains: Sequence[RealizedGain]) -> str:
    if not gains:
        return "No realized capital gains/losses in the supplied tradebooks."
    headers = [
        "FY",
        "Sell Date",
        "Scrip Name",
        "Qty",
        "Sell Price",
        "Buy Date",
        "Buy Price",
        "Gain/Loss",
        "Cat",
        "Days",
        "Source",
    ]
    rows = [
        [
            g.financial_year,
            g.sell_date.isoformat(),
            g.scrip_name[:22],
            _fmt_qty(g.quantity),
            _fmt_num(g.sell_price),
            g.buy_date.isoformat() if g.buy_date else "PRE-PERIOD",
            _fmt_num(g.buy_price),
            _fmt_num(g.gain),
            g.category.value,
            str(g.holding_days) if g.holding_days is not None else "-",
            g.source.value,
        ]
        for g in gains
    ]
    return format_table(headers, rows, {3, 4, 6, 7, 9})


def _filter_scrips(scrips: Sequence[ScripEligibilitySummary], scrip_filter: str | None) -> list[ScripEligibilitySummary]:
    if not scrip_filter:
        return list(scrips)
    needle = scrip_filter.strip().lower()
    return [
        s
        for s in scrips
        if needle in s.scrip_name.lower()
        or (s.isin and needle in s.isin.lower())
        or any(needle in c.lower() for c in s.scrip_codes)
    ]


def export_json(report: PortfolioReport) -> str:
    return json.dumps(report.to_dict(), indent=2)


def export_holdings_csv(report: PortfolioReport) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "isin",
            "scrip_name",
            "scrip_codes",
            "holding_qty",
            "tradebook_net_qty",
            "ltcg_eligible_qty",
            "stcg_qty",
            "opening_balance_qty",
            "current_rate",
            "current_valuation",
            "ltcg_market_value",
            "stcg_market_value",
            "known_cost_unrealized_gain",
            "next_ltcg_date",
            "reconciliation_status",
        ]
    )
    for s in report.scrips:
        writer.writerow(
            [
                s.isin or "",
                s.scrip_name,
                ";".join(s.scrip_codes),
                s.holding_qty if s.holding_qty is not None else "",
                s.tradebook_net_qty,
                s.ltcg_eligible_qty,
                s.stcg_qty,
                s.opening_balance_qty,
                s.current_rate if s.current_rate is not None else "",
                s.current_valuation if s.current_valuation is not None else "",
                s.ltcg_market_value if s.ltcg_market_value is not None else "",
                s.stcg_market_value if s.stcg_market_value is not None else "",
                s.known_cost_unrealized_gain if s.known_cost_unrealized_gain is not None else "",
                s.next_ltcg_date.isoformat() if s.next_ltcg_date else "",
                s.reconciliation_status.value,
            ]
        )
    return buf.getvalue()


def export_html(report: PortfolioReport) -> str:
    """Generate a self-contained HTML summary report viewable in any browser."""
    ltcg_pct = (
        (report.total_ltcg_market_value / report.total_valuation * 100.0)
        if report.total_valuation > 0
        else 0.0
    )
    holdings_rows_html = []
    for s in report.scrips:
        badge_cls = "badge-ok" if s.stcg_qty == 0 else ("badge-mix" if s.ltcg_eligible_qty > 0 else "badge-stcg")
        status_label = "100% LTCG" if s.stcg_qty == 0 else ("Mixed" if s.ltcg_eligible_qty > 0 else "100% STCG")
        holdings_rows_html.append(
            "<tr>"
            f"<td>{html.escape(s.scrip_name)}</td>"
            f"<td><code>{html.escape(s.isin or '-')}</code></td>"
            f"<td class='num'>{_fmt_qty(s.ltcg_eligible_qty + s.stcg_qty)}</td>"
            f"<td class='num'>{_fmt_qty(s.ltcg_eligible_qty)}</td>"
            f"<td class='num'>{_fmt_qty(s.stcg_qty)}</td>"
            f"<td class='num'>{_fmt_qty(s.opening_balance_qty)}</td>"
            f"<td class='num'>{_fmt_num(s.current_valuation)}</td>"
            f"<td class='num'>{_fmt_num(s.ltcg_market_value)}</td>"
            f"<td>{html.escape(s.next_ltcg_date.isoformat() if s.next_ltcg_date else '-')}</td>"
            f"<td><span class='badge {badge_cls}'>{status_label}</span></td>"
            "</tr>"
        )

    upcoming_rows_html = []
    for lot in report.upcoming_ltcg_lots():
        upcoming_rows_html.append(
            "<tr>"
            f"<td>{html.escape(lot.ltcg_eligible_date.isoformat() if lot.ltcg_eligible_date else '-')}</td>"
            f"<td class='num'>{lot.days_to_ltcg}</td>"
            f"<td>{html.escape(lot.scrip_name)}</td>"
            f"<td class='num'>{_fmt_qty(lot.remaining_qty)}</td>"
            f"<td>{html.escape(lot.acquisition_date.isoformat() if lot.acquisition_date else '-')}</td>"
            f"<td class='num'>{_fmt_num(lot.market_value)}</td>"
            f"<td class='num'>{_fmt_num(lot.unrealized_gain)}</td>"
            "</tr>"
        )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Upstox Tax Eligibility Report ({html.escape(report.as_of_date.isoformat())})</title>
<style>
  :root {{ --bg: #0f172a; --card: #1e293b; --text: #e2e8f0; --muted: #94a3b8; --border: #334155; --green: #22c55e; --amber: #f59e0b; --red: #ef4444; }}
  body {{ font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); margin: 0; padding: 24px; }}
  h1, h2 {{ margin: 0 0 12px; }}
  .meta {{ color: var(--muted); margin-bottom: 20px; font-size: 14px; }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; margin-bottom: 24px; }}
  .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }}
  .card .label {{ font-size: 12px; color: var(--muted); text-transform: uppercase; }}
  .card .value {{ font-size: 22px; font-weight: 700; margin-top: 6px; }}
  table {{ width: 100%; border-collapse: collapse; background: var(--card); border-radius: 10px; overflow: hidden; margin-bottom: 28px; font-size: 13px; }}
  th, td {{ padding: 10px 12px; border-bottom: 1px solid var(--border); text-align: left; }}
  th {{ background: #0b1220; color: var(--muted); font-weight: 600; }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .badge {{ padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; }}
  .badge-ok {{ background: rgba(34,197,94,0.18); color: #4ade80; }}
  .badge-mix {{ background: rgba(245,158,11,0.18); color: #fbbf24; }}
  .badge-stcg {{ background: rgba(239,68,68,0.18); color: #f87171; }}
</style>
</head>
<body>
  <h1>Upstox Tax Eligibility Report</h1>
  <div class="meta">Client: {html.escape(report.account.name or '-')} (UCC {html.escape(report.account.ucc or '-')}) &bull; As-Of: {html.escape(report.as_of_date.isoformat())}</div>
  <div class="cards">
    <div class="card"><div class="label">Total Valuation</div><div class="value">Rs {_fmt_num(report.total_valuation)}</div></div>
    <div class="card"><div class="label">LTCG Eligible Value</div><div class="value">Rs {_fmt_num(report.total_ltcg_market_value)} ({ltcg_pct:.1f}%)</div></div>
    <div class="card"><div class="label">STCG Value</div><div class="value">Rs {_fmt_num(report.total_stcg_market_value)}</div></div>
    <div class="card"><div class="label">Shares (LTCG / STCG)</div><div class="value">{_fmt_qty(report.total_ltcg_qty)} / {_fmt_qty(report.total_stcg_qty)}</div></div>
  </div>
  <h2>Holdings Eligibility</h2>
  <table>
    <thead><tr><th>Scrip</th><th>ISIN</th><th class="num">Total Qty</th><th class="num">LTCG Qty</th><th class="num">STCG Qty</th><th class="num">Opening Qty</th><th class="num">Valuation</th><th class="num">LTCG Value</th><th>Next LTCG</th><th>Status</th></tr></thead>
    <tbody>{''.join(holdings_rows_html)}</tbody>
  </table>
  <h2>Upcoming STCG &rarr; LTCG Schedule</h2>
  <table>
    <thead><tr><th>LTCG Eligible Date</th><th class="num">Days Left</th><th>Scrip</th><th class="num">Qty</th><th>Acq Date</th><th class="num">Market Value</th><th class="num">Unrealized Gain</th></tr></thead>
    <tbody>{''.join(upcoming_rows_html) or '<tr><td colspan="7">No STCG lots pending.</td></tr>'}</tbody>
  </table>
</body>
</html>"""


def write_output(content: str, out_path: str | Path | None) -> None:
    if out_path:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    else:
        print(content)
