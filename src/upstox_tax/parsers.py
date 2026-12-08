"""Parsers for Upstox Holdings and Tradebook Excel exports."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .excel_reader import WorksheetData, read_xlsx_sheets
from .models import AccountMetadata, HoldingRecord, TradeRecord

EXCEL_EPOCH = date(1899, 12, 30)


@dataclass
class ParsedReport:
    """Result of auto-detecting and parsing an Upstox Excel file."""

    report_type: str  # "holding" or "trade"
    source_file: str
    account: AccountMetadata
    holdings: list[HoldingRecord]
    trades: list[TradeRecord]


def parse_excel_date(raw: str) -> date | None:
    """Parse an Excel serial number or common Upstox string date."""
    text = raw.strip()
    if not text:
        return None

    # Try Excel serial date (e.g. "46363.0" or "46363")
    try:
        serial = float(text)
        if 20000 <= serial <= 80000:
            return EXCEL_EPOCH + timedelta(days=int(serial))
    except ValueError:
        pass

    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y"):
        try:
            from datetime import datetime

            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _parse_float(raw: str, default: float = 0.0) -> float:
    text = raw.strip().replace(",", "")
    if not text:
        return default
    return float(text)


def _clean_code(raw: str) -> str:
    text = raw.strip()
    if text.endswith(".0") and text[:-2].isdigit():
        return text[:-2]
    return text


def _normalize_header(cell: str) -> str:
    return " ".join(cell.strip().lower().split())


def _extract_metadata(rows: list[list[str]], header_idx: int) -> AccountMetadata:
    kv: dict[str, str] = {}
    for row in rows[:header_idx]:
        if len(row) >= 2:
            key = _normalize_header(row[0])
            val = row[1].strip()
            if key:
                kv[key] = val

    return AccountMetadata(
        ucc=_clean_code(kv.get("ucc", "")),
        name=kv.get("name", ""),
        pan=kv.get("pan", ""),
        boid=_clean_code(kv.get("boid", "")),
        report_date_till=parse_excel_date(kv.get("report date till", "")),
        report_period=kv.get("report time period", ""),
        generated_on=kv.get("generated on", "") or kv.get("report generation date", ""),
    )


def _find_header_row(rows: list[list[str]], required_cols: set[str]) -> int | None:
    for idx, row in enumerate(rows):
        normalized = {_normalize_header(c) for c in row if c.strip()}
        if required_cols.issubset(normalized):
            return idx
    return None


def _parse_holding_sheet(sheet: WorksheetData, source_file: str) -> ParsedReport:
    header_idx = _find_header_row(sheet.rows, {"isin", "scrip name", "current qty"})
    if header_idx is None:
        raise ValueError(f"Could not find HOLDING header row in {source_file}")

    account = _extract_metadata(sheet.rows, header_idx)
    headers = [_normalize_header(c) for c in sheet.rows[header_idx]]
    col_map = {h: i for i, h in enumerate(headers) if h}

    def get(row: list[str], col: str) -> str:
        idx = col_map.get(col)
        if idx is None or idx >= len(row):
            return ""
        return row[idx].strip()

    holdings: list[HoldingRecord] = []
    for offset, row in enumerate(sheet.rows[header_idx + 1 :], start=header_idx + 2):
        if not any(c.strip() for c in row):
            continue
        isin = get(row, "isin").upper()
        scrip_name = get(row, "scrip name")
        # Skip footer/disclaimer rows like "From 19-Jul-2025..."
        if not isin or not scrip_name or not (isin.startswith("IN") and len(isin) == 12):
            continue
        holdings.append(
            HoldingRecord(
                isin=isin,
                scrip_name=scrip_name,
                current_qty=_parse_float(get(row, "current qty")),
                free_qty=_parse_float(get(row, "free qty")),
                freeze_qty=_parse_float(get(row, "freeze qty")),
                locked_qty=_parse_float(get(row, "locked qty")),
                pledge_qty=_parse_float(get(row, "pledge qty")),
                remat_qty=_parse_float(get(row, "remat qty")),
                value_date=parse_excel_date(get(row, "value date")),
                rate=_parse_float(get(row, "rate")),
                valuation=_parse_float(get(row, "valuation")),
                source_file=source_file,
                row_number=offset,
            )
        )

    return ParsedReport(
        report_type="holding",
        source_file=source_file,
        account=account,
        holdings=holdings,
        trades=[],
    )


def _parse_trade_sheet(sheet: WorksheetData, source_file: str) -> ParsedReport:
    header_idx = _find_header_row(sheet.rows, {"date", "company", "side", "quantity"})
    if header_idx is None:
        raise ValueError(f"Could not find TRADE header row in {source_file}")

    account = _extract_metadata(sheet.rows, header_idx)
    headers = [_normalize_header(c) for c in sheet.rows[header_idx]]
    col_map = {h: i for i, h in enumerate(headers) if h}

    def get(row: list[str], col: str) -> str:
        idx = col_map.get(col)
        if idx is None or idx >= len(row):
            return ""
        return row[idx].strip()

    trades: list[TradeRecord] = []
    for offset, row in enumerate(sheet.rows[header_idx + 1 :], start=header_idx + 2):
        if not any(c.strip() for c in row):
            continue
        trade_date = parse_excel_date(get(row, "date"))
        company = get(row, "company")
        side = get(row, "side").capitalize()
        if trade_date is None or not company or side not in {"Buy", "Sell"}:
            continue

        trades.append(
            TradeRecord(
                trade_date=trade_date,
                company=company,
                amount=_parse_float(get(row, "amount")),
                exchange=get(row, "exchange").upper(),
                segment=get(row, "segment").upper(),
                scrip_code=_clean_code(get(row, "scrip code")).upper(),
                instrument_type=get(row, "instrument type"),
                strike_price=_parse_float(get(row, "strike price")),
                expiry=get(row, "expiry"),
                trade_num=_clean_code(get(row, "trade num")),
                trade_time=get(row, "trade time"),
                side=side,
                quantity=_parse_float(get(row, "quantity")),
                price=_parse_float(get(row, "price")),
                source_file=source_file,
                row_number=offset,
            )
        )

    return ParsedReport(
        report_type="trade",
        source_file=source_file,
        account=account,
        holdings=[],
        trades=trades,
    )


def parse_upstox_file(path: str | Path) -> ParsedReport:
    """Auto-detect and parse an Upstox Holdings or Tradebook .xlsx file."""
    file_path = Path(path)
    sheets = read_xlsx_sheets(file_path)
    source_name = file_path.name

    for sheet in sheets:
        sname = sheet.name.strip().upper()
        if sname == "HOLDING" or _find_header_row(sheet.rows, {"isin", "scrip name", "current qty"}) is not None:
            return _parse_holding_sheet(sheet, source_name)
        if sname == "TRADE" or _find_header_row(sheet.rows, {"date", "company", "side", "quantity"}) is not None:
            return _parse_trade_sheet(sheet, source_name)

    raise ValueError(f"Unrecognized Upstox report format in file: {file_path}")
