from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal, Optional

Direction = Literal["BUY", "SELL"]
EngineName = Literal["APEX_RUNNER", "XHOOK"]
DivergenceType = Literal["BULL_DIV", "BEAR_DIV", "HIDDEN_BULL", "HIDDEN_BEAR"]
ZoneState = Literal["AT_SUPPORT", "AT_RESISTANCE", "BREAKOUT_ABOVE", "BREAKDOWN_BELOW", "MID_RANGE"]
AlertKind = Literal[
    "ENTRY",
    "NEXT_SIGNAL",
    "ZONE_TAPPED",
    "TP1",
    "TP2",
    "TP3",
    "TP4",
    "SL",
    "NEWS_BLACKOUT",
    "POST_NEWS_REENTRY",
    "HOLIDAY_ADVISORY",
    "MARKET_OUTLOOK",
]


@dataclass
class QuoteTick:
    symbol: str
    price: float
    source: str
    bid: Optional[float] = None
    ask: Optional[float] = None
    timestamp_gmt: str = field(
        default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )


@dataclass
class SignalAlert:
    symbol: str
    direction: Direction
    engine: EngineName
    entry: float
    zone_low: float
    zone_high: float
    sl: float
    tp1: float
    tp2: float
    tp3: float
    tp4_open: float
    exit_rule: str
    adx_1h: float = 0.0
    wr_1h: Optional[float] = None
    wr_5m: Optional[float] = None
    mfi_color: Optional[str] = None
    divergence: Optional[DivergenceType] = None
    post_news_reentry: bool = False
    timestamp_gmt: str = field(
        default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )


@dataclass
class MarketSnapshot:
    symbol: str
    price: float
    zone_state: ZoneState
    nearest_support: Optional[float]
    nearest_resistance: Optional[float]
    recommended_engine: EngineName
    bias: str
    news_status: str
    news_detail: str
    holidays: list[str]
    macro_note: str
    timestamp_gmt: str
    source: str = "manual"


@dataclass
class TrackedTrade:
    trade_id: str
    symbol: str
    direction: Direction
    entry: float
    zone_low: float
    zone_high: float
    sl: float
    tp1: float
    tp2: float
    tp3: float
    tp4_open: float
    status: Literal["ACTIVE", "CLOSED"] = "ACTIVE"
    zone_tapped: bool = False
    tp1_hit: bool = False
    tp2_hit: bool = False
    tp3_hit: bool = False
    tp4_hit: bool = False
    sl_hit: bool = False
    opened_at_gmt: str = field(
        default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    closed_at_gmt: Optional[str] = None
