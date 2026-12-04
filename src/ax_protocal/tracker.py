from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .models import AlertKind, SignalAlert, TrackedTrade


def load_active_trades(path: Path) -> List[TrackedTrade]:
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [TrackedTrade(**item) for item in raw.get("trades", [])]


def save_active_trades(path: Path, trades: List[TrackedTrade]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: Dict[str, Any] = {"trades": [asdict(t) for t in trades]}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def register_trade_from_signal(
    alert: SignalAlert, trade_id: str, opened_at_gmt: Optional[str] = None
) -> TrackedTrade:
    return TrackedTrade(
        trade_id=trade_id,
        symbol=alert.symbol.upper(),
        direction=alert.direction,
        entry=alert.entry,
        zone_low=alert.zone_low,
        zone_high=alert.zone_high,
        sl=alert.sl,
        tp1=alert.tp1,
        tp2=alert.tp2,
        tp3=alert.tp3,
        tp4_open=alert.tp4_open,
        opened_at_gmt=opened_at_gmt or alert.timestamp_gmt,
    )


def evaluate_price_progress(
    trade: TrackedTrade, current_price: float, now_gmt: Optional[datetime] = None
) -> Tuple[TrackedTrade, List[AlertKind]]:
    triggered: List[AlertKind] = []
    if trade.status == "CLOSED":
        return trade, triggered

    now_iso = (now_gmt or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if not trade.zone_tapped and trade.zone_low <= current_price <= trade.zone_high:
        trade.zone_tapped = True
        triggered.append("ZONE_TAPPED")

    if trade.direction == "BUY":
        if not trade.sl_hit and current_price <= trade.sl:
            trade.sl_hit = True
            trade.status = "CLOSED"
            trade.closed_at_gmt = now_iso
            triggered.append("SL")
            return trade, triggered
        if not trade.tp1_hit and current_price >= trade.tp1:
            trade.tp1_hit = True
            triggered.append("TP1")
        if not trade.tp2_hit and current_price >= trade.tp2:
            trade.tp2_hit = True
            triggered.append("TP2")
        if not trade.tp3_hit and current_price >= trade.tp3:
            trade.tp3_hit = True
            triggered.append("TP3")
        if not trade.tp4_hit and current_price >= trade.tp4_open:
            trade.tp4_hit = True
            triggered.append("TP4")
    else:
        if not trade.sl_hit and current_price >= trade.sl:
            trade.sl_hit = True
            trade.status = "CLOSED"
            trade.closed_at_gmt = now_iso
            triggered.append("SL")
            return trade, triggered
        if not trade.tp1_hit and current_price <= trade.tp1:
            trade.tp1_hit = True
            triggered.append("TP1")
        if not trade.tp2_hit and current_price <= trade.tp2:
            trade.tp2_hit = True
            triggered.append("TP2")
        if not trade.tp3_hit and current_price <= trade.tp3:
            trade.tp3_hit = True
            triggered.append("TP3")
        if not trade.tp4_hit and current_price <= trade.tp4_open:
            trade.tp4_hit = True
            triggered.append("TP4")

    return trade, triggered
