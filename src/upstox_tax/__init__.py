"""Core library for processing Upstox Holdings and Tradebook Excel exports."""

from .models import (
    AccountMetadata,
    HoldingPeriodCategory,
    HoldingRecord,
    LotSource,
    PortfolioReport,
    RealizedGain,
    ReconciliationStatus,
    ScripEligibilitySummary,
    TaxLot,
    TradeRecord,
)
from .service import analyze_files, build_report_from_paths

__all__ = [
    "AccountMetadata",
    "HoldingPeriodCategory",
    "HoldingRecord",
    "LotSource",
    "PortfolioReport",
    "RealizedGain",
    "ReconciliationStatus",
    "ScripEligibilitySummary",
    "TaxLot",
    "TradeRecord",
    "analyze_files",
    "build_report_from_paths",
]
