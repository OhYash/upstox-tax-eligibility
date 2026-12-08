"""FIFO lot-matching and Indian capital-gains holding-period eligibility engine."""

from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .corporate_actions import SplitAdjustmentEvent, extract_split_adjustments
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
from .scrip_mapper import ScripMapper, ScripResolution

QTY_EPS = 1e-6


def add_months(d: date, months: int) -> date:
    """Add calendar months to a date, clamping day to month end (e.g. Feb 29 -> Feb 28)."""
    month_index = d.month - 1 + months
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(d.day, last_day))


def compute_ltcg_eligible_date(acquisition_date: date, ltcg_months: int = 12) -> date:
    """Return the first date on which holding period strictly exceeds `ltcg_months`."""
    return add_months(acquisition_date, ltcg_months) + timedelta(days=1)


def classify_holding_period(
    acquisition_date: date | None,
    reference_date: date,
    ltcg_months: int = 12,
) -> HoldingPeriodCategory:
    """Classify a lot as LTCG or STCG as of `reference_date`.

    Pre-period lots (`acquisition_date is None`) are treated as LTCG-eligible.
    """
    if acquisition_date is None:
        return HoldingPeriodCategory.LTCG
    eligible_date = compute_ltcg_eligible_date(acquisition_date, ltcg_months)
    if reference_date >= eligible_date:
        return HoldingPeriodCategory.LTCG
    return HoldingPeriodCategory.STCG


def indian_financial_year(d: date) -> str:
    """Return Indian Financial Year string (Apr 1 - Mar 31), e.g. 'FY 2026-27'."""
    if d.month >= 4:
        return f"FY {d.year}-{(d.year + 1) % 100:02d}"
    return f"FY {d.year - 1}-{d.year % 100:02d}"


@dataclass
class _WorkingLot:
    lot_id: str
    acquisition_date: date | None
    original_qty: float
    remaining_qty: float
    cost_per_unit: float | None
    source: LotSource
    trade_num: str = ""
    scrip_code: str = ""
    notes: str = ""
    split_on_date: date | None = None


def _apply_split_to_lots(
    open_lots: list[_WorkingLot],
    split: SplitAdjustmentEvent,
    lot_counter: list[int],
) -> None:
    """Apply a split adjustment in-place to open FIFO lots, or create an opening split lot."""
    sell = split.sell_trade
    buy = split.buy_trade

    target_idx: int | None = None
    # 1. Exact Trade Num match (Upstox copies original Trade Num on some split rows)
    if sell.trade_num:
        for idx, lot in enumerate(open_lots):
            if (
                lot.split_on_date != split.event_date
                and lot.remaining_qty + QTY_EPS >= sell.quantity
                and lot.trade_num == sell.trade_num
            ):
                target_idx = idx
                break

    # 2. Pre-split cost/price match (excludes lots already split on this same date)
    if target_idx is None:
        price_tol = max(0.5, 0.01 * sell.price)
        for idx, lot in enumerate(open_lots):
            if (
                lot.split_on_date != split.event_date
                and lot.remaining_qty + QTY_EPS >= sell.quantity
                and lot.cost_per_unit is not None
                and abs(lot.cost_per_unit - sell.price) <= price_tol
            ):
                target_idx = idx
                break

    if target_idx is not None:
        lot = open_lots[target_idx]
        lot_counter[0] += 1
        new_lot = _WorkingLot(
            lot_id=f"{split.canonical_key}#L{lot_counter[0]}",
            acquisition_date=lot.acquisition_date,
            original_qty=buy.quantity,
            remaining_qty=buy.quantity,
            cost_per_unit=buy.price,
            source=LotSource.SPLIT_ADJUSTED,
            trade_num=lot.trade_num,
            scrip_code=buy.scrip_code or lot.scrip_code,
            notes=(
                f"Split {sell.quantity:g}->{buy.quantity:g} on {split.event_date.isoformat()} "
                f"(original acq {lot.acquisition_date.isoformat() if lot.acquisition_date else 'pre-period'})"
            ),
            split_on_date=split.event_date,
        )
        if abs(lot.remaining_qty - sell.quantity) <= QTY_EPS:
            open_lots[target_idx] = new_lot
        else:
            lot.remaining_qty = round(lot.remaining_qty - sell.quantity, 6)
            open_lots.insert(target_idx, new_lot)
        return

    # No matching open lot in tradebooks -> pre-period holding split on event_date
    lot_counter[0] += 1
    open_lots.insert(
        0,
        _WorkingLot(
            lot_id=f"{split.canonical_key}#L{lot_counter[0]}",
            acquisition_date=None,
            original_qty=buy.quantity,
            remaining_qty=buy.quantity,
            cost_per_unit=buy.price,
            source=LotSource.OPENING_BALANCE,
            trade_num=buy.trade_num,
            scrip_code=buy.scrip_code,
            notes=(
                f"Pre-period opening lot split {sell.quantity:g}->{buy.quantity:g} "
                f"on {split.event_date.isoformat()} (treated as LTCG)"
            ),
            split_on_date=split.event_date,
        ),
    )


def evaluate_portfolio(
    holdings: list[HoldingRecord],
    trades: list[TradeRecord],
    account: AccountMetadata,
    holdings_files: list[str] | None = None,
    trade_files: list[str] | None = None,
    as_of_date: date | None = None,
    ltcg_months: int = 12,
    mapper: ScripMapper | None = None,
) -> PortfolioReport:
    """Run FIFO lot matching, split/bonus adjustments, and LTCG eligibility analysis."""
    effective_date = as_of_date or account.report_date_till or date.today()
    scrip_mapper = mapper or ScripMapper(holdings)
    warnings: list[str] = []

    holdings_by_isin: dict[str, HoldingRecord] = {}
    for h in holdings:
        if h.isin in holdings_by_isin:
            warnings.append(f"Duplicate holding row for ISIN {h.isin}; using latest entry.")
        holdings_by_isin[h.isin] = h

    # Filter trades beyond effective_date if user passed --as-of
    active_trades: list[TradeRecord] = []
    future_count = 0
    for t in trades:
        if t.trade_date > effective_date:
            future_count += 1
        else:
            active_trades.append(t)
    if future_count:
        warnings.append(
            f"Excluded {future_count} trade row(s) dated after as-of date {effective_date.isoformat()}."
        )

    # Resolve scrips
    resolutions_by_key: dict[str, ScripResolution] = {}
    scrip_codes_by_key: dict[str, set[str]] = defaultdict(set)
    resolved_pairs: list[tuple[str, TradeRecord]] = []
    unmatched_seen: dict[tuple[str, str], dict[str, str]] = {}

    for t in active_trades:
        res = scrip_mapper.resolve(t)
        resolutions_by_key.setdefault(res.canonical_key, res)
        if res.scrip_code:
            scrip_codes_by_key[res.canonical_key].add(res.scrip_code)
        resolved_pairs.append((res.canonical_key, t))
        if res.matched_by == "unmatched_trade_only":
            unmatched_seen[(res.scrip_code, t.company)] = {
                "scrip_code": res.scrip_code,
                "company": t.company,
                "canonical_key": res.canonical_key,
            }

    # Extract corporate-action split pairs
    normal_pairs, split_events = extract_split_adjustments(resolved_pairs)

    # Group events by canonical_key
    trades_by_key: dict[str, list[TradeRecord]] = defaultdict(list)
    for key, t in normal_pairs:
        trades_by_key[key].append(t)

    splits_by_key: dict[str, list[SplitAdjustmentEvent]] = defaultdict(list)
    for sp in split_events:
        splits_by_key[sp.canonical_key].append(sp)

    all_keys = sorted(
        set(holdings_by_isin.keys()) | set(trades_by_key.keys()) | set(splits_by_key.keys())
    )

    realized_gains: list[RealizedGain] = []
    scrip_summaries: list[ScripEligibilitySummary] = []

    for key in all_keys:
        holding = holdings_by_isin.get(key)
        res = resolutions_by_key.get(key)
        isin = holding.isin if holding else (res.isin if res else None)
        scrip_name = (
            holding.scrip_name
            if holding
            else (res.scrip_name if res else key)
        )
        scrip_codes = sorted(scrip_codes_by_key.get(key, set()))
        scrip_trades = trades_by_key.get(key, [])
        scrip_splits = splits_by_key.get(key, [])

        # Build chronological timeline: (date, priority, time, row_num, kind, payload)
        # Priority: 0 = Split adjustment, 1 = Buy, 2 = Sell
        timeline: list[tuple[date, int, str, int, str, object]] = []
        for sp in scrip_splits:
            timeline.append((sp.event_date, 0, "", sp.buy_trade.row_number, "split", sp))
        for t in scrip_trades:
            prio = 1 if t.side == "Buy" else 2
            timeline.append((t.trade_date, prio, t.trade_time or "99:99:99", t.row_number, "trade", t))
        timeline.sort(key=lambda item: (item[0], item[1], item[2], item[3]))

        open_lots: list[_WorkingLot] = []
        lot_counter = [0]
        net_trade_qty = 0.0
        scrip_warnings: list[str] = []

        for _, _, _, _, kind, payload in timeline:
            if kind == "split":
                sp = payload  # type: ignore[assignment]
                assert isinstance(sp, SplitAdjustmentEvent)
                _apply_split_to_lots(open_lots, sp, lot_counter)
                net_trade_qty = round(net_trade_qty + sp.buy_trade.quantity - sp.sell_trade.quantity, 6)
                continue

            t = payload  # type: ignore[assignment]
            assert isinstance(t, TradeRecord)
            if t.side == "Buy":
                net_trade_qty = round(net_trade_qty + t.quantity, 6)
                lot_counter[0] += 1
                source = LotSource.BONUS if t.is_bonus else LotSource.TRADE
                cost = 0.0 if t.is_bonus else t.price
                note = "Bonus allotment (cost basis Rs 0; holding period from bonus date)" if t.is_bonus else ""
                open_lots.append(
                    _WorkingLot(
                        lot_id=f"{key}#L{lot_counter[0]}",
                        acquisition_date=t.trade_date,
                        original_qty=t.quantity,
                        remaining_qty=t.quantity,
                        cost_per_unit=cost,
                        source=source,
                        trade_num=t.trade_num,
                        scrip_code=t.scrip_code,
                        notes=note,
                    )
                )
            else:
                net_trade_qty = round(net_trade_qty - t.quantity, 6)
                qty_to_sell = t.quantity
                while qty_to_sell > QTY_EPS and open_lots:
                    front = open_lots[0]
                    matched = min(qty_to_sell, front.remaining_qty)
                    front.remaining_qty = round(front.remaining_qty - matched, 6)
                    qty_to_sell = round(qty_to_sell - matched, 6)

                    cat = classify_holding_period(front.acquisition_date, t.trade_date, ltcg_months)
                    holding_days = (
                        (t.trade_date - front.acquisition_date).days
                        if front.acquisition_date is not None
                        else None
                    )
                    gain = (
                        round((t.price - front.cost_per_unit) * matched, 2)
                        if front.cost_per_unit is not None
                        else None
                    )
                    realized_gains.append(
                        RealizedGain(
                            canonical_key=key,
                            isin=isin,
                            scrip_name=scrip_name,
                            sell_date=t.trade_date,
                            financial_year=indian_financial_year(t.trade_date),
                            quantity=matched,
                            sell_price=t.price,
                            buy_date=front.acquisition_date,
                            buy_price=front.cost_per_unit,
                            gain=gain,
                            category=cat,
                            holding_days=holding_days,
                            source=front.source,
                            trade_num=t.trade_num,
                            notes=front.notes,
                        )
                    )
                    if front.remaining_qty <= QTY_EPS:
                        open_lots.pop(0)

                if qty_to_sell > QTY_EPS:
                    # Sold shares acquired prior to earliest tradebook
                    realized_gains.append(
                        RealizedGain(
                            canonical_key=key,
                            isin=isin,
                            scrip_name=scrip_name,
                            sell_date=t.trade_date,
                            financial_year=indian_financial_year(t.trade_date),
                            quantity=qty_to_sell,
                            sell_price=t.price,
                            buy_date=None,
                            buy_price=None,
                            gain=None,
                            category=HoldingPeriodCategory.LTCG,
                            holding_days=None,
                            source=LotSource.OPENING_BALANCE,
                            trade_num=t.trade_num,
                            notes="Sold from pre-period opening balance (treated as LTCG; cost unknown)",
                        )
                    )

        # Reconcile open lots against holdings snapshot
        open_qty = round(sum(l.remaining_qty for l in open_lots), 6)
        opening_added_qty = 0.0
        if holding is not None:
            if holding.current_qty > open_qty + QTY_EPS:
                opening_added_qty = round(holding.current_qty - open_qty, 6)
                lot_counter[0] += 1
                open_lots.insert(
                    0,
                    _WorkingLot(
                        lot_id=f"{key}#OPEN",
                        acquisition_date=None,
                        original_qty=opening_added_qty,
                        remaining_qty=opening_added_qty,
                        cost_per_unit=None,
                        source=LotSource.OPENING_BALANCE,
                        scrip_code=scrip_codes[0] if scrip_codes else "",
                        notes="Pre-period opening balance (treated as LTCG automatically)",
                    ),
                )
                status = ReconciliationStatus.OPENING_ADDED
            elif abs(holding.current_qty - open_qty) <= QTY_EPS:
                status = ReconciliationStatus.MATCHED
            else:
                status = ReconciliationStatus.SURPLUS_IN_TRADES
                msg = (
                    f"{scrip_name} ({key}): tradebook open qty ({open_qty:g}) exceeds "
                    f"holdings qty ({holding.current_qty:g})."
                )
                scrip_warnings.append(msg)
                warnings.append(msg)
        else:
            if open_qty <= QTY_EPS:
                continue
            if holdings_by_isin:
                status = ReconciliationStatus.SURPLUS_IN_TRADES
                msg = (
                    f"{scrip_name} ({key}): open tradebook qty ({open_qty:g}) has no "
                    f"matching row in holdings report."
                )
                scrip_warnings.append(msg)
                warnings.append(msg)
            else:
                status = ReconciliationStatus.NO_HOLDINGS_FILE

        # Build final TaxLot list
        current_rate = holding.rate if holding else None
        final_lots: list[TaxLot] = []
        ltcg_qty = 0.0
        stcg_qty = 0.0
        opening_total_qty = 0.0
        next_ltcg_date: date | None = None
        known_cost_gain_sum = 0.0
        has_known_cost_lot = False

        for wlot in open_lots:
            cat = classify_holding_period(wlot.acquisition_date, effective_date, ltcg_months)
            if wlot.acquisition_date is not None:
                elig_date = compute_ltcg_eligible_date(wlot.acquisition_date, ltcg_months)
                days_held = (effective_date - wlot.acquisition_date).days
                days_to_ltcg = max((elig_date - effective_date).days, 0)
            else:
                elig_date = None
                days_held = None
                days_to_ltcg = 0

            tax_lot = TaxLot(
                lot_id=wlot.lot_id,
                canonical_key=key,
                isin=isin,
                scrip_name=scrip_name,
                scrip_code=wlot.scrip_code or (scrip_codes[0] if scrip_codes else None),
                acquisition_date=wlot.acquisition_date,
                original_qty=wlot.original_qty,
                remaining_qty=wlot.remaining_qty,
                cost_per_unit=wlot.cost_per_unit,
                source=wlot.source,
                category=cat,
                ltcg_eligible_date=elig_date,
                days_held=days_held,
                days_to_ltcg=days_to_ltcg,
                current_rate=current_rate,
                notes=wlot.notes,
            )
            final_lots.append(tax_lot)

            if cat == HoldingPeriodCategory.LTCG:
                ltcg_qty = round(ltcg_qty + tax_lot.remaining_qty, 6)
            else:
                stcg_qty = round(stcg_qty + tax_lot.remaining_qty, 6)
                if elig_date is not None and (next_ltcg_date is None or elig_date < next_ltcg_date):
                    next_ltcg_date = elig_date

            if wlot.source == LotSource.OPENING_BALANCE:
                opening_total_qty = round(opening_total_qty + tax_lot.remaining_qty, 6)

            if tax_lot.unrealized_gain is not None:
                known_cost_gain_sum = round(known_cost_gain_sum + tax_lot.unrealized_gain, 2)
                has_known_cost_lot = True

        ltcg_mv = (
            round(ltcg_qty * current_rate, 2) if current_rate is not None else None
        )
        stcg_mv = (
            round(stcg_qty * current_rate, 2) if current_rate is not None else None
        )
        valuation = (
            holding.valuation
            if holding is not None
            else (round((ltcg_qty + stcg_qty) * current_rate, 2) if current_rate is not None else None)
        )

        scrip_summaries.append(
            ScripEligibilitySummary(
                canonical_key=key,
                isin=isin,
                scrip_name=scrip_name,
                scrip_codes=scrip_codes,
                holding_qty=holding.current_qty if holding else None,
                tradebook_net_qty=net_trade_qty,
                ltcg_eligible_qty=ltcg_qty,
                stcg_qty=stcg_qty,
                opening_balance_qty=opening_total_qty,
                current_rate=current_rate,
                current_valuation=valuation,
                ltcg_market_value=ltcg_mv,
                stcg_market_value=stcg_mv,
                known_cost_unrealized_gain=known_cost_gain_sum if has_known_cost_lot else None,
                next_ltcg_date=next_ltcg_date,
                reconciliation_status=status,
                lots=final_lots,
                warnings=scrip_warnings,
            )
        )

    scrip_summaries.sort(key=lambda s: s.scrip_name.upper())
    realized_gains.sort(key=lambda r: (r.sell_date, r.scrip_name))

    return PortfolioReport(
        as_of_date=effective_date,
        generated_at=datetime.now().replace(microsecond=0),
        account=account,
        holdings_files=holdings_files or [],
        trade_files=trade_files or [],
        scrips=scrip_summaries,
        realized_gains=realized_gains,
        unmatched_trade_scrips=sorted(
            unmatched_seen.values(), key=lambda d: (d["company"], d["scrip_code"])
        ),
        corporate_actions_detected=[sp.to_dict() for sp in split_events],
        warnings=warnings,
    )
