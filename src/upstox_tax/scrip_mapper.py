"""Maps Upstox Tradebook (Scrip Code, Company) entries to Holdings ISINs."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from .models import HoldingRecord, TradeRecord

# Known non-obvious BSE/Upstox scrip_code -> ISIN mappings (e.g. ETFs, demerged entities,
# or abbreviated/renamed company names in Upstox tradebook exports).
DEFAULT_SCRIP_CODE_TO_ISIN: dict[str, str] = {
    "500112": "INE062A01020",  # STATE BANK OF INDIA -> SBI - EQ
    "500180": "INE040A01034",  # HDFC BANK
    "500182": "INE158A01026",  # HEROHONDA M -> HERO MOTOCO
    "500312": "INE213A01029",  # ONG CORP LTD -> ONGC
    "500520": "INE101A01026",  # MAHINDRA & MAHINDRA
    "500570": "INE155A01022",  # TATA MOTORS (CV / RS2/-)
    "544569": "INE1TAE01010",  # Tata Motors Limited (PV / demerged)
    "541154": "INE066F01020",  # HAL -> HINDUSTAN AERO
    "542649": "INE415G01027",  # RVNL -> RAIL VIKAS NIGAM
    "543781": "INF769K01JP9",  # Mirae Asset Mutual Fund -> MIRAE ASSET GOLD ETF
    "590103": "INF204KB14I2",  # NIFTY BEES -> NIP ETF NIFTY50 BEES
    "N4189": "INF247L01DJ0",   # MOTILALAMC - MODEFENCE -> MOMF NID ETF
}

_STOPWORDS = {
    "EQ",
    "EQUITY",
    "LTD",
    "LIMITED",
    "RS",
    "RE",
    "RS2",
    "RS5",
    "RE1",
    "RE10",
    "ETF",
    "FUND",
    "SERVICES",
    "SHIPBUILDERS",
    "CORPORATION",
    "CORP",
}

_ALIAS_REPLACEMENTS: list[tuple[str, str]] = [
    ("HEROHONDA M", "HERO MOTOCO"),
    ("ONG CORP", "ONGC"),
    ("BHARAT ELECT", "BHARAT ELECTRONIC"),
    ("INDUS IND BK", "INDUSIND BANK"),
    ("I T C", "ITC"),
    ("HAL", "HINDUSTAN AERO"),
    ("RVNL", "RAIL VIKAS NIGAM"),
    ("NIFTY BEES", "NIFTY50 BEES"),
    ("MOTILALAMC MODEFENCE", "MOMF NID"),
]


def normalize_scrip_text(text: str) -> str:
    """Normalize Upstox company/scrip strings for resilient comparison."""
    cleaned = text.upper()
    cleaned = re.sub(r"\bRS\.?\s*\d+/-?", " ", cleaned)
    cleaned = re.sub(r"\bRE\.?\s*\d+/-?", " ", cleaned)
    cleaned = re.sub(r"\bEQ\s*\d*/-?", " ", cleaned)
    cleaned = re.sub(r"[^A-Z0-9]+", " ", cleaned)
    for src, dst in _ALIAS_REPLACEMENTS:
        cleaned = re.sub(rf"\b{re.escape(src)}\b", dst, cleaned)
    tokens = [t for t in cleaned.split() if t not in _STOPWORDS]
    return " ".join(tokens)


@dataclass(frozen=True)
class ScripResolution:
    """Resolved canonical identifier and metadata for a tradebook scrip."""

    canonical_key: str
    isin: str | None
    scrip_name: str
    scrip_code: str
    matched_by: str  # "override", "known_code", "name_match", "unmatched_trade_only"


class ScripMapper:
    """Resolves TradeRecord scrips to HoldingRecord ISINs cleanly and deterministically."""

    def __init__(
        self,
        holdings: list[HoldingRecord],
        user_overrides: dict[str, str] | None = None,
    ) -> None:
        self.holdings_by_isin: dict[str, HoldingRecord] = {
            h.isin: h for h in holdings
        }
        self.user_overrides: dict[str, str] = {
            k.strip().upper(): v.strip().upper()
            for k, v in (user_overrides or {}).items()
        }
        self._normalized_holdings: list[tuple[HoldingRecord, str, set[str]]] = [
            (
                h,
                normalize_scrip_text(h.scrip_name),
                set(normalize_scrip_text(h.scrip_name).split()),
            )
            for h in holdings
        ]
        self._cache: dict[tuple[str, str], ScripResolution] = {}

    @classmethod
    def from_mapping_file(
        cls, holdings: list[HoldingRecord], path: str | Path | None
    ) -> ScripMapper:
        if not path:
            return cls(holdings)
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Mapping file must contain a JSON object of scrip_code/name -> ISIN")
        return cls(holdings, user_overrides={str(k): str(v) for k, v in data.items()})

    def resolve(self, trade: TradeRecord) -> ScripResolution:
        code = trade.scrip_code.strip().upper()
        company = trade.company.strip()
        cache_key = (code, company.upper())
        if cache_key in self._cache:
            return self._cache[cache_key]

        # 1. Explicit user override (by scrip_code or company name)
        for key in (code, company.upper()):
            if key and key in self.user_overrides:
                isin = self.user_overrides[key]
                holding = self.holdings_by_isin.get(isin)
                res = ScripResolution(
                    canonical_key=isin,
                    isin=isin,
                    scrip_name=holding.scrip_name if holding else company,
                    scrip_code=code,
                    matched_by="override",
                )
                self._cache[cache_key] = res
                return res

        # 2. Built-in scrip_code -> ISIN table (applied if ISIN exists in holdings
        #    or even when sold out so same scrip across periods shares one ISIN).
        if code in DEFAULT_SCRIP_CODE_TO_ISIN:
            isin = DEFAULT_SCRIP_CODE_TO_ISIN[code]
            if not self.holdings_by_isin or isin in self.holdings_by_isin:
                holding = self.holdings_by_isin.get(isin)
                res = ScripResolution(
                    canonical_key=isin,
                    isin=isin,
                    scrip_name=holding.scrip_name if holding else company,
                    scrip_code=code,
                    matched_by="known_code",
                )
                self._cache[cache_key] = res
                return res

        # 3. Normalized name / token / prefix similarity against holdings
        best_holding: HoldingRecord | None = None
        best_score = 0.0
        norm_trade = normalize_scrip_text(company)
        trade_tokens = set(norm_trade.split())

        for holding, norm_hold, hold_tokens in self._normalized_holdings:
            if not norm_trade or not norm_hold:
                continue
            if norm_trade == norm_hold:
                score = 1.0
            else:
                seq_score = SequenceMatcher(None, norm_trade, norm_hold).ratio()
                # Prefix match on truncated Upstox holding names (e.g., BHARAT DYNAMIC vs BHARAT DYNAMICS)
                prefix_bonus = 0.0
                if norm_hold.startswith(norm_trade) or norm_trade.startswith(norm_hold):
                    prefix_bonus = 0.25
                token_overlap = 0.0
                if trade_tokens and hold_tokens:
                    # Also count prefix token matches (e.g. ENERG vs ENERGY, AVIA vs AVIATION)
                    matched_tokens = sum(
                        1
                        for tt in trade_tokens
                        if any(ht.startswith(tt[:4]) or tt.startswith(ht[:4]) for ht in hold_tokens if len(tt) >= 3 and len(ht) >= 3)
                        or tt in hold_tokens
                    )
                    token_overlap = matched_tokens / max(len(trade_tokens), len(hold_tokens))
                score = max(seq_score + prefix_bonus * 0.5, 0.55 * token_overlap + 0.45 * seq_score)

            if score > best_score:
                best_score = score
                best_holding = holding

        if best_holding is not None and best_score >= 0.72:
            res = ScripResolution(
                canonical_key=best_holding.isin,
                isin=best_holding.isin,
                scrip_name=best_holding.scrip_name,
                scrip_code=code,
                matched_by="name_match",
            )
            self._cache[cache_key] = res
            return res

        # 4. Fallback: trade-only scrip (e.g. completely sold out before holdings snapshot)
        canonical = f"CODE:{code}" if code else f"NAME:{norm_trade or company.upper()}"
        res = ScripResolution(
            canonical_key=canonical,
            isin=None,
            scrip_name=company,
            scrip_code=code,
            matched_by="unmatched_trade_only",
        )
        self._cache[cache_key] = res
        return res
