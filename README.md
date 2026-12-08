# upstox-tax-eligibility

Core Python library and CLI for processing **Upstox Holdings** (`holdings_*.xlsx`) and **Upstox Tradebook** (`trade_*.xlsx`) Excel exports to determine Indian capital-gains holding-period eligibility (**LTCG > 12 months** vs **STCG <= 12 months**).

## Key Features

- **Zero runtime dependencies** (Python 3.11+ standard library) for `.xlsx` parsing, FIFO lot matching, and CLI reporting.
- **Auto-detects Upstox exports** (`HOLDING` and `TRADE` sheets) from files or folders, deduplicating overlapping tradebooks across files.
- **Corporate action handling**:
  - **Stock splits**: Pairs synthetic Upstox Sell/Buy split rows and scales quantities/cost basis while **preserving original acquisition dates**.
  - **Bonus shares**: Recognizes `BONUS` allotments with ₹0 cost basis and holding period starting from the bonus allotment date.
- **Opening-balance reconciliation**: Compares tradebook-derived FIFO quantities against the holdings report; pre-period unmatched holding quantities are automatically treated as **LTCG-eligible**.
- **Multiple output formats**: Terminal tables (`table`), structured `json` (for GUI/Web frontends), `csv`, and standalone `html` dashboard reports.

## Installation

```bash
pip install -e .
```

Or run directly with `PYTHONPATH=src python3 -m upstox_tax.cli ...`.

## CLI Usage

```bash
# Full portfolio tax-eligibility report from a folder of Upstox .xlsx exports
upstox-tax analyze /path/to/upstox_exports/

# Include lot-by-lot breakdown or filter to a specific scrip
upstox-tax analyze /path/to/exports/ --lots --scrip CAMS

# Override reference date for what-if eligibility checks
upstox-tax analyze /path/to/exports/ --as-of 2027-04-01

# View upcoming STCG -> LTCG eligibility schedule (e.g. next 90 days)
upstox-tax schedule /path/to/exports/ --within-days 90

# View realized gains by Indian Financial Year
upstox-tax realized /path/to/exports/

# Inspect scrip-code -> ISIN resolution and optionally write an override template
upstox-tax mappings /path/to/exports/ --write-template mappings.json

# Export JSON, CSV, or standalone HTML dashboard
upstox-tax analyze /path/to/exports/ --format json --out report.json
upstox-tax analyze /path/to/exports/ --format csv  --out holdings_eligibility.csv
upstox-tax analyze /path/to/exports/ --format html --out report.html
```

## Architecture for Future Graphics Applications

All core logic is decoupled from the CLI behind `upstox_tax.service`:

- `build_report_from_paths(...) -> PortfolioReport`
- `analyze_files(...) -> PortfolioReport`
- `inspect_mappings(...) -> list[dict]`
- `PortfolioReport.to_dict()` returns a complete JSON-serializable snapshot suitable for a FastAPI web UI, PySide6 desktop app, or Textual TUI.
