"""Typed domain models for Upstox tax-eligibility processing."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any


class HoldingPeriodCategory(str, Enum):
    """Indian capital-gains holding period classification."""

    LTCG = "LTCG"
    STCG = "STCG"


class LotSource(str, Enum):
    """Origin of an open or consumed tax lot."""

    TRADE = "trade"
    BONUS = "bonus"
    SPLIT_ADJUSTED = "split_adjusted"
    OPENING_BALANCE = "opening_balance"


class ReconciliationStatus(str, Enum):
    """Comparison between tradebook-derived quantity and holdings report quantity."""

    MATCHED = "matched"
    OPENING_ADDED = "opening_added"
    SURPLUS_IN_TRADES = "surplus_in_trades"
    NO_HOLDINGS_FILE = "no_holdings_file"


@dataclass(frozen=True)
class AccountMetadata:
    """Client metadata extracted from an Upstox report header."""

    ucc: str = ""
    name: str = ""
    pan: str = ""
    boid: str = ""
    report_date_till: date | None = None
    report_period: str = ""
    generated_on: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["report_date_till"] = (
            self.report_date_till.isoformat() if self.report_date_till else None
        )
        return data


@dataclass(frozen=True)
class HoldingRecord:
    """Single row from an Upstox HOLDING sheet."""

    isin: str
    scrip_name: str
    current_qty: float
    free_qty: float = 0.0
    freeze_qty: float = 0.0
    locked_qty: float = 0.0
    pledge_qty: float = 0.0
    remat_qty: float = 0.0
    value_date: date | None = None
    rate: float = 0.0
    valuation: float = 0.0
    source_file: str = ""
    row_number: int = 0

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["value_date"] = self.value_date.isoformat() if self.value_date else None
        return data


@dataclass(frozen=True)
class TradeRecord:
    """Single row from an Upstox TRADE sheet."""

    trade_date: date
    company: str
    amount: float
    exchange: str
    segment: str
    scrip_code: str
    instrument_type: str
    strike_price: float
    expiry: str
    trade_num: str
    trade_time: str
    side: str  # "Buy" or "Sell"
    quantity: float
    price: float
    source_file: str = ""
    row_number: int = 0

    @property
    def is_bonus(self) -> bool:
        return self.trade_num.strip().upper() == "BONUS"

    def sort_key(self) -> tuple[date, str, int, int]:
        # Process Buy before Sell when timestamp is missing on the same date,
        # otherwise respect trade_time order.
        side_order = 0 if self.side.lower() == "buy" else 1
        return (self.trade_date, self.trade_time or "99:99:99", side_order, self.row_number)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["trade_date"] = self.trade_date.isoformat()
        data["is_bonus"] = self.is_bonus
        return data


@dataclass
class TaxLot:
    """An open tax lot (remaining unsold quantity) with LTCG eligibility metadata."""

    lot_id: str
    canonical_key: str
    isin: str | None
    scrip_name: str
    scrip_code: str | None
    acquisition_date: date | None
    original_qty: float
    remaining_qty: float
    cost_per_unit: float | None
    source: LotSource
    category: HoldingPeriodCategory
    ltcg_eligible_date: date | None
    days_held: int | None
    days_to_ltcg: int
    current_rate: float | None = None
    notes: str = ""

    @property
    def market_value(self) -> float | None:
        if self.current_rate is None:
            return None
        return round(self.remaining_qty * self.current_rate, 2)

    @property
    def cost_basis(self) -> float | None:
        if self.cost_per_unit is None:
            return None
        return round(self.remaining_qty * self.cost_per_unit, 2)

    @property
    def unrealized_gain(self) -> float | None:
        mv = self.market_value
        cb = self.cost_basis
        if mv is None or cb is None:
            return None
        return round(mv - cb, 2)

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "canonical_key": self.canonical_key,
            "isin": self.isin,
            "scrip_name": self.scrip_name,
            "scrip_code": self.scrip_code,
            "acquisition_date": (
                self.acquisition_date.isoformat() if self.acquisition_date else None
            ),
            "original_qty": self.original_qty,
            "remaining_qty": self.remaining_qty,
            "cost_per_unit": self.cost_per_unit,
            "cost_basis": self.cost_basis,
            "current_rate": self.current_rate,
            "market_value": self.market_value,
            "unrealized_gain": self.unrealized_gain,
            "source": self.source.value,
            "category": self.category.value,
            "ltcg_eligible_date": (
                self.ltcg_eligible_date.isoformat() if self.ltcg_eligible_date else None
            ),
            "days_held": self.days_held,
            "days_to_ltcg": self.days_to_ltcg,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class RealizedGain:
    """Realized gain/loss event produced when a Sell consumes a FIFO lot."""

    canonical_key: str
    isin: str | None
    scrip_name: str
    sell_date: date
    financial_year: str
    quantity: float
    sell_price: float
    buy_date: date | None
    buy_price: float | None
    gain: float | None
    category: HoldingPeriodCategory
    holding_days: int | None
    source: LotSource
    trade_num: str = ""
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "canonical_key": self.canonical_key,
            "isin": self.isin,
            "scrip_name": self.scrip_name,
            "sell_date": self.sell_date.isoformat(),
            "financial_year": self.financial_year,
            "quantity": self.quantity,
            "sell_price": self.sell_price,
            "buy_date": self.buy_date.isoformat() if self.buy_date else None,
            "buy_price": self.buy_price,
            "gain": self.gain,
            "category": self.category.value,
            "holding_days": self.holding_days,
            "source": self.source.value,
            "trade_num": self.trade_num,
            "notes": self.notes,
        }


@dataclass
class ScripEligibilitySummary:
    """Aggregated eligibility and reconciliation summary for one scrip."""

    canonical_key: str
    isin: str | None
    scrip_name: str
    scrip_codes: list[str]
    holding_qty: float | None
    tradebook_net_qty: float
    ltcg_eligible_qty: float
    stcg_qty: float
    opening_balance_qty: float
    current_rate: float | None
    current_valuation: float | None
    ltcg_market_value: float | None
    stcg_market_value: float | None
    known_cost_unrealized_gain: float | None
    next_ltcg_date: date | None
    reconciliation_status: ReconciliationStatus
    lots: list[TaxLot] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "canonical_key": self.canonical_key,
            "isin": self.isin,
            "scrip_name": self.scrip_name,
            "scrip_codes": self.scrip_codes,
            "holding_qty": self.holding_qty,
            "tradebook_net_qty": self.tradebook_net_qty,
            "ltcg_eligible_qty": self.ltcg_eligible_qty,
            "stcg_qty": self.stcg_qty,
            "opening_balance_qty": self.opening_balance_qty,
            "current_rate": self.current_rate,
            "current_valuation": self.current_valuation,
            "ltcg_market_value": self.ltcg_market_value,
            "stcg_market_value": self.stcg_market_value,
            "known_cost_unrealized_gain": self.known_cost_unrealized_gain,
            "next_ltcg_date": (
                self.next_ltcg_date.isoformat() if self.next_ltcg_date else None
            ),
            "reconciliation_status": self.reconciliation_status.value,
            "lots": [lot.to_dict() for lot in self.lots],
            "warnings": self.warnings,
        }


@dataclass
class PortfolioReport:
    """Top-level report returned by the core engine for CLI and GUI consumers."""

    as_of_date: date
    generated_at: datetime
    account: AccountMetadata
    holdings_files: list[str]
    trade_files: list[str]
    scrips: list[ScripEligibilitySummary]
    realized_gains: list[RealizedGain]
    unmatched_trade_scrips: list[dict[str, str]]
    corporate_actions_detected: list[dict[str, Any]]
    warnings: list[str]

    @property
    def total_valuation(self) -> float:
        return round(
            sum(s.current_valuation for s in self.scrips if s.current_valuation is not None),
            2,
        )

    @property
    def total_ltcg_market_value(self) -> float:
        return round(
            sum(s.ltcg_market_value for s in self.scrips if s.ltcg_market_value is not None),
            2,
        )

    @property
    def total_stcg_market_value(self) -> float:
        return round(
            sum(s.stcg_market_value for s in self.scrips if s.stcg_market_value is not None),
            2,
        )

    @property
    def total_holding_qty(self) -> float:
        return round(
            sum(s.ltcg_eligible_qty + s.stcg_qty for s in self.scrips),
            4,
        )

    @property
    def total_ltcg_qty(self) -> float:
        return round(sum(s.ltcg_eligible_qty for s in self.scrips), 4)

    @property
    def total_stcg_qty(self) -> float:
        return round(sum(s.stcg_qty for s in self.scrips), 4)

    @property
    def total_opening_qty(self) -> float:
        return round(sum(s.opening_balance_qty for s in self.scrips), 4)

    def upcoming_ltcg_lots(self, within_days: int | None = None) -> list[TaxLot]:
        lots = [
            lot
            for s in self.scrips
            for lot in s.lots
            if lot.category == HoldingPeriodCategory.STCG and lot.ltcg_eligible_date is not None
        ]
        if within_days is not None:
            lots = [lot for lot in lots if lot.days_to_ltcg <= within_days]
        lots.sort(key=lambda l: (l.ltcg_eligible_date or date.max, l.scrip_name))
        return lots

    def realized_summary_by_fy(self) -> dict[str, dict[str, float]]:
        summary: dict[str, dict[str, float]] = {}
        for rg in self.realized_gains:
            bucket = summary.setdefault(
                rg.financial_year, {"LTCG": 0.0, "STCG": 0.0, "total": 0.0}
            )
            if rg.gain is not None:
                bucket[rg.category.value] = round(bucket[rg.category.value] + rg.gain, 2)
                bucket["total"] = round(bucket["total"] + rg.gain, 2)
        return dict(sorted(summary.items()))

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of_date": self.as_of_date.isoformat(),
            "generated_at": self.generated_at.isoformat(),
            "account": self.account.to_dict(),
            "holdings_files": self.holdings_files,
            "trade_files": self.trade_files,
            "summary": {
                "scrip_count": len(self.scrips),
                "total_holding_qty": self.total_holding_qty,
                "total_ltcg_qty": self.total_ltcg_qty,
                "total_stcg_qty": self.total_stcg_qty,
                "total_opening_balance_qty": self.total_opening_qty,
                "total_valuation": self.total_valuation,
                "total_ltcg_market_value": self.total_ltcg_market_value,
                "total_stcg_market_value": self.total_stcg_market_value,
                "realized_by_fy": self.realized_summary_by_fy(),
            },
            "scrips": [s.to_dict() for s in self.scrips],
            "realized_gains": [rg.to_dict() for rg in self.realized_gains],
            "upcoming_ltcg_lots": [lot.to_dict() for lot in self.upcoming_ltcg_lots()],
            "unmatched_trade_scrips": self.unmatched_trade_scrips,
            "corporate_actions_detected": self.corporate_actions_detected,
            "warnings": self.warnings,
        }
