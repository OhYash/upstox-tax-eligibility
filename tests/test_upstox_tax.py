"""Unit and integration tests for upstox_tax."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from upstox_tax.cli import main as cli_main
from upstox_tax.models import (
    AccountMetadata,
    HoldingPeriodCategory,
    HoldingRecord,
    LotSource,
    ReconciliationStatus,
    TradeRecord,
)
from upstox_tax.parsers import parse_upstox_file
from upstox_tax.tax_engine import (
    compute_ltcg_eligible_date,
    evaluate_portfolio,
    indian_financial_year,
)


def _col_letter(idx: int) -> str:
    res = ""
    idx += 1
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        res = chr(65 + rem) + res
    return res


def _write_minimal_xlsx(path: Path, sheet_name: str, rows: list[list[object]]) -> None:
    """Create a valid minimal .xlsx workbook with inline strings and numbers."""
    row_xml_parts = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, val in enumerate(row):
            if val is None or val == "":
                continue
            ref = f"{_col_letter(c_idx)}{r_idx}"
            if isinstance(val, (int, float)):
                cells.append(f'<c r="{ref}"><v>{val}</v></c>')
            else:
                cells.append(
                    f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(val))}</t></is></c>'
                )
        row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml_parts)}</sheetData>'
        "</worksheet>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{escape(sheet_name)}" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)


def _excel_serial(d: date) -> float:
    return float((d - date(1899, 12, 30)).days)


class HoldingPeriodTests(unittest.TestCase):
    def test_ltcg_boundary_exact_12_months_vs_plus_one_day(self) -> None:
        buy = date(2025, 12, 8)
        eligible = compute_ltcg_eligible_date(buy, 12)
        self.assertEqual(eligible, date(2026, 12, 9))

        leap_buy = date(2024, 2, 29)
        self.assertEqual(compute_ltcg_eligible_date(leap_buy, 12), date(2025, 3, 1))

    def test_indian_financial_year(self) -> None:
        self.assertEqual(indian_financial_year(date(2026, 3, 31)), "FY 2025-26")
        self.assertEqual(indian_financial_year(date(2026, 4, 1)), "FY 2026-27")


class TaxEngineTests(unittest.TestCase):
    def test_fifo_splits_bonus_opening_balance_and_realized_gain(self) -> None:
        holdings = [
            HoldingRecord(
                isin="INE001A01001",
                scrip_name="ALPHA TECH-EQ",
                current_qty=20.0,
                rate=100.0,
                valuation=2000.0,
            ),
            HoldingRecord(
                isin="INE002A01002",
                scrip_name="BETA BANK-EQ",
                current_qty=42.0,
                rate=400.0,
                valuation=16800.0,
            ),
        ]
        trades = [
            # ALPHA TECH: Buy 2 @ 1000 on 2025-10-01, then 1:5 split on 2025-12-01 -> 10 @ 200 (LTCG by 2026-12-08)
            # Plus 2 pre-period shares split 1:5 on 2025-12-01 -> 10 @ 150 (LTCG opening)
            TradeRecord(
                trade_date=date(2025, 10, 1),
                company="Alpha Tech Limited",
                amount=2000.0,
                exchange="NSE",
                segment="EQ",
                scrip_code="500001",
                instrument_type="Equity",
                strike_price=0.0,
                expiry="",
                trade_num="11111",
                trade_time="10:00:00",
                side="Buy",
                quantity=2.0,
                price=1000.0,
            ),
            TradeRecord(
                trade_date=date(2025, 12, 1),
                company="Alpha Tech Limited",
                amount=2000.0,
                exchange="NSE",
                segment="EQ",
                scrip_code="500001",
                instrument_type="Equity",
                strike_price=0.0,
                expiry="",
                trade_num="11111",
                trade_time="10:00:00",
                side="Sell",
                quantity=2.0,
                price=1000.0,
            ),
            TradeRecord(
                trade_date=date(2025, 12, 1),
                company="Alpha Tech Limited",
                amount=2000.0,
                exchange="NSE",
                segment="EQ",
                scrip_code="500001",
                instrument_type="Equity",
                strike_price=0.0,
                expiry="",
                trade_num="11111",
                trade_time="10:00:00",
                side="Buy",
                quantity=10.0,
                price=200.0,
            ),
            TradeRecord(
                trade_date=date(2025, 12, 1),
                company="Alpha Tech Limited",
                amount=1500.0,
                exchange="NSE",
                segment="EQ",
                scrip_code="500001",
                instrument_type="Equity",
                strike_price=0.0,
                expiry="",
                trade_num="",
                trade_time="",
                side="Sell",
                quantity=2.0,
                price=750.0,
            ),
            TradeRecord(
                trade_date=date(2025, 12, 1),
                company="Alpha Tech Limited",
                amount=1500.0,
                exchange="NSE",
                segment="EQ",
                scrip_code="500001",
                instrument_type="Equity",
                strike_price=0.0,
                expiry="",
                trade_num="",
                trade_time="",
                side="Buy",
                quantity=10.0,
                price=150.0,
            ),
            # BETA BANK: 21 bonus shares on 2026-05-29 (STCG on 2026-12-08) + 21 opening shares (LTCG)
            TradeRecord(
                trade_date=date(2026, 5, 29),
                company="BETA BANK",
                amount=0.0,
                exchange="NSE",
                segment="EQ",
                scrip_code="500002",
                instrument_type="Equity",
                strike_price=0.0,
                expiry="",
                trade_num="BONUS",
                trade_time="",
                side="Buy",
                quantity=21.0,
                price=0.0,
            ),
            # GAMMA: Bought 10 @ 100 on 2026-03-01, sold 10 @ 130 on 2026-04-15 -> realized STCG +300
            TradeRecord(
                trade_date=date(2026, 3, 1),
                company="GAMMA CORP",
                amount=1000.0,
                exchange="NSE",
                segment="EQ",
                scrip_code="500003",
                instrument_type="Equity",
                strike_price=0.0,
                expiry="",
                trade_num="3001",
                trade_time="11:00:00",
                side="Buy",
                quantity=10.0,
                price=100.0,
            ),
            TradeRecord(
                trade_date=date(2026, 4, 15),
                company="GAMMA CORP",
                amount=1300.0,
                exchange="NSE",
                segment="EQ",
                scrip_code="500003",
                instrument_type="Equity",
                strike_price=0.0,
                expiry="",
                trade_num="3002",
                trade_time="11:05:00",
                side="Sell",
                quantity=10.0,
                price=130.0,
            ),
        ]

        report = evaluate_portfolio(
            holdings=holdings,
            trades=trades,
            account=AccountMetadata(ucc="999", name="Test User"),
            as_of_date=date(2026, 12, 8),
        )

        # Alpha: both 10-share lots are LTCG as of 2026-12-08; split preserved 2025-10-01 date
        alpha = next(s for s in report.scrips if s.isin == "INE001A01001")
        self.assertEqual(alpha.ltcg_eligible_qty, 20.0)
        self.assertEqual(alpha.stcg_qty, 0.0)
        self.assertEqual(alpha.reconciliation_status, ReconciliationStatus.MATCHED)
        split_lot = next(l for l in alpha.lots if l.source == LotSource.SPLIT_ADJUSTED)
        self.assertEqual(split_lot.acquisition_date, date(2025, 10, 1))
        self.assertEqual(split_lot.cost_per_unit, 200.0)

        # Beta: 21 opening (LTCG) + 21 bonus (STCG until 2027-05-30)
        beta = next(s for s in report.scrips if s.isin == "INE002A01002")
        self.assertEqual(beta.ltcg_eligible_qty, 21.0)
        self.assertEqual(beta.stcg_qty, 21.0)
        self.assertEqual(beta.opening_balance_qty, 21.0)
        self.assertEqual(beta.next_ltcg_date, date(2027, 5, 30))
        self.assertEqual(beta.reconciliation_status, ReconciliationStatus.OPENING_ADDED)

        # Gamma: no open lots, 1 realized STCG gain of 300 in FY 2026-27
        self.assertEqual(len(report.realized_gains), 1)
        rg = report.realized_gains[0]
        self.assertEqual(rg.category, HoldingPeriodCategory.STCG)
        self.assertEqual(rg.gain, 300.0)
        self.assertEqual(rg.financial_year, "FY 2026-27")
        self.assertEqual(len(report.corporate_actions_detected), 2)


class EndToEndXlsxCliTests(unittest.TestCase):
    def test_xlsx_parse_dedup_and_cli_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            holdings_xlsx = tmp_dir / "holdings.xlsx"
            trade_a_xlsx = tmp_dir / "trade_a.xlsx"
            trade_b_xlsx = tmp_dir / "trade_b.xlsx"

            _write_minimal_xlsx(
                holdings_xlsx,
                "HOLDING",
                [
                    ["UPSTOX SECURITIES PRIVATE LIMITED"],
                    [],
                    ["UCC", "123456"],
                    ["Name", "SAMPLE USER"],
                    ["Report Date Till", "08-12-2026"],
                    [],
                    ["ISIN", "Scrip Name", "Current Qty", "Free Qty", "Value Date", "Rate", "Valuation"],
                    ["INE040A01034", "HDFC BANK-EQ1/-", 15, 15, _excel_serial(date(2026, 12, 7)), 900.0, 13500.0],
                ],
            )
            trade_rows_header = [
                ["UPSTOX SECURITIES PRIVATE LIMITED"],
                [],
                ["UCC", "123456"],
                ["Name", "SAMPLE USER"],
                [],
                ["Date", "Company", "Amount", "Exchange", "Segment", "Scrip Code", "Instrument Type", "Strike Price", "Expiry", "Trade Num", "Trade Time", "Side", "Quantity", "Price"],
            ]
            # Same Buy row in both files -> must be deduplicated across files
            buy_row = [_excel_serial(date(2026, 5, 10)), "HDFC BANK LT", 8000.0, "NSE", "EQ", "500180", "Equity", 0.0, "", "777001", "11:00:00", "Buy", 10, 800.0]
            _write_minimal_xlsx(trade_a_xlsx, "TRADE", [*trade_rows_header, buy_row])
            _write_minimal_xlsx(trade_b_xlsx, "TRADE", [*trade_rows_header, buy_row])

            parsed_h = parse_upstox_file(holdings_xlsx)
            self.assertEqual(parsed_h.report_type, "holding")
            self.assertEqual(len(parsed_h.holdings), 1)

            json_out = tmp_dir / "out.json"
            html_out = tmp_dir / "out.html"
            rc = cli_main(["analyze", str(tmp_dir), "--format", "json", "--out", str(json_out)])
            self.assertEqual(rc, 0)
            payload = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertEqual(payload["summary"]["total_holding_qty"], 15.0)
            self.assertEqual(payload["summary"]["total_ltcg_qty"], 5.0)
            self.assertEqual(payload["summary"]["total_stcg_qty"], 10.0)

            rc_html = cli_main(["analyze", str(tmp_dir), "--format", "html", "--out", str(html_out)])
            self.assertEqual(rc_html, 0)
            self.assertIn("HDFC BANK-EQ1/-", html_out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
