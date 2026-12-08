"""Corporate action detection (stock splits / consolidations) on Upstox tradebooks."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from .models import TradeRecord


@dataclass(frozen=True)
class SplitAdjustmentEvent:
    """Paired synthetic Sell + Buy rows representing a stock split or consolidation."""

    canonical_key: str
    event_date: date
    sell_trade: TradeRecord
    buy_trade: TradeRecord

    @property
    def ratio(self) -> float:
        if self.sell_trade.quantity <= 0:
            return 1.0
        return self.buy_trade.quantity / self.sell_trade.quantity

    def to_dict(self) -> dict[str, object]:
        return {
            "type": "stock_split",
            "canonical_key": self.canonical_key,
            "company": self.buy_trade.company,
            "date": self.event_date.isoformat(),
            "old_qty": self.sell_trade.quantity,
            "old_price": self.sell_trade.price,
            "new_qty": self.buy_trade.quantity,
            "new_price": self.buy_trade.price,
            "ratio": round(self.ratio, 6),
            "trade_num": self.sell_trade.trade_num or None,
        }


def extract_split_adjustments(
    resolved_trades: list[tuple[str, TradeRecord]],
) -> tuple[list[tuple[str, TradeRecord]], list[SplitAdjustmentEvent]]:
    """Separate synthetic stock-split Sell+Buy pairs from normal market trades.

    In Upstox tradebook exports, a stock split appears on the split date as pairs of
    Sell (old qty @ old cost) and Buy (new qty @ adjusted cost) with identical Amount
    (within rounding tolerance) and either blank Trade Num or identical Trade Num.
    """
    grouped: dict[tuple[str, date], list[tuple[int, str, TradeRecord]]] = defaultdict(list)
    for idx, (canonical_key, trade) in enumerate(resolved_trades):
        grouped[(canonical_key, trade.trade_date)].append((idx, canonical_key, trade))

    consumed_indices: set[int] = set()
    split_events: list[SplitAdjustmentEvent] = []

    for (canonical_key, event_date), items in grouped.items():
        sells = [item for item in items if item[2].side == "Sell"]
        buys = [item for item in items if item[2].side == "Buy" and not item[2].is_bonus]
        if not sells or not buys:
            continue

        used_buy_indices: set[int] = set()
        for s_idx, _, sell in sells:
            if sell.amount <= 0 or sell.quantity <= 0:
                continue

            best_match: tuple[int, TradeRecord] | None = None
            for b_idx, _, buy in buys:
                if b_idx in used_buy_indices:
                    continue
                if buy.quantity <= 0 or buy.quantity == sell.quantity:
                    continue
                # Must share blank trade_num or identical non-empty trade_num
                if sell.trade_num != buy.trade_num:
                    continue
                # Total cost amount must match (allow minor rounding tolerance)
                if abs(sell.amount - buy.amount) <= max(0.5, 0.001 * sell.amount):
                    best_match = (b_idx, buy)
                    break

            if best_match is not None:
                b_idx, buy = best_match
                used_buy_indices.add(b_idx)
                consumed_indices.add(s_idx)
                consumed_indices.add(b_idx)
                split_events.append(
                    SplitAdjustmentEvent(
                        canonical_key=canonical_key,
                        event_date=event_date,
                        sell_trade=sell,
                        buy_trade=buy,
                    )
                )

    remaining = [
        item for idx, item in enumerate(resolved_trades) if idx not in consumed_indices
    ]
    return remaining, split_events
