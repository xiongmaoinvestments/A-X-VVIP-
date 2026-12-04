from __future__ import annotations

import os
from typing import Dict, Optional
import requests

from .models import AlertKind, MarketSnapshot, SignalAlert, TrackedTrade
from .outlook_engine import sanitize_commentary

DEFAULT_STICKERS: Dict[AlertKind, str] = {
    "ENTRY": os.getenv("TELEGRAM_STICKER_ENTRY", ""),
    "NEXT_SIGNAL": os.getenv("TELEGRAM_STICKER_NEXT", ""),
    "ZONE_TAPPED": os.getenv("TELEGRAM_STICKER_ZONE", ""),
    "TP1": os.getenv("TELEGRAM_STICKER_TP1", ""),
    "TP2": os.getenv("TELEGRAM_STICKER_TP2", ""),
    "TP3": os.getenv("TELEGRAM_STICKER_TP3", ""),
    "TP4": os.getenv("TELEGRAM_STICKER_TP4", ""),
    "SL": os.getenv("TELEGRAM_STICKER_SL", ""),
    "NEWS_BLACKOUT": os.getenv("TELEGRAM_STICKER_NEWS", ""),
    "POST_NEWS_REENTRY": os.getenv("TELEGRAM_STICKER_REENTRY", ""),
    "HOLIDAY_ADVISORY": os.getenv("TELEGRAM_STICKER_HOLIDAY", ""),
    "MARKET_OUTLOOK": os.getenv("TELEGRAM_STICKER_OUTLOOK", ""),
}


def _fmt_price(val: float) -> str:
    return f"${val:,.2f}"


def format_signal_message(alert: SignalAlert) -> str:
    header = "🟢BUY" if alert.direction == "BUY" else "🔴SELL"
    tp4_suffix = "+" if alert.direction == "BUY" else " or lower"
    zone_line = f"Zone: {_fmt_price(alert.zone_low)} – {_fmt_price(alert.zone_high)}"
    clean_rule = sanitize_commentary(alert.exit_rule)
    tp4_line = f"TP4 / Open: {_fmt_price(alert.tp4_open)}{tp4_suffix} ({clean_rule})"

    lines = [
        header,
        f"Entry: {_fmt_price(alert.entry)}",
        zone_line,
        f"SL: {_fmt_price(alert.sl)}",
        f"TP1: {_fmt_price(alert.tp1)}",
        f"TP2: {_fmt_price(alert.tp2)}",
        f"TP3: {_fmt_price(alert.tp3)}",
        tp4_line,
        "",
        "#Risk management advised‼️‼️",
    ]
    return "\n".join(lines)


def _chart_ladder(price: float, sup: Optional[float], res: Optional[float]) -> str:
    res_str = _fmt_price(res) if res is not None else "—"
    sup_str = _fmt_price(sup) if sup is not None else "—"
    return f"R: {res_str}  ──●──  Spot: {_fmt_price(price)}  ──○──  S: {sup_str}"


def format_market_snapshot(snap: MarketSnapshot) -> str:
    sup_txt = _fmt_price(snap.nearest_support) if snap.nearest_support is not None else "N/A"
    res_txt = _fmt_price(snap.nearest_resistance) if snap.nearest_resistance is not None else "N/A"
    zone_label = snap.zone_state.replace("_", " ").title()
    clean_note = sanitize_commentary(snap.macro_note)
    clean_detail = sanitize_commentary(snap.news_detail)

    lines = [
        f"📈 XAUUSD | Chart View ({_fmt_price(snap.price)})",
        _chart_ladder(snap.price, snap.nearest_support, snap.nearest_resistance),
        f"Zone: {zone_label} | Support: {sup_txt} | Resistance: {res_txt}",
        f"Bias: {snap.bias} | Session Status: {snap.news_status} ({clean_detail})",
    ]
    if snap.holidays:
        clean_hol = "; ".join(sanitize_commentary(h) for h in snap.holidays)
        lines.append(f"Liquidity Note: {clean_hol}")
    if clean_note:
        lines.append(f"Market Note: {clean_note}")
    return "\n".join(lines)


def format_progress_alert(kind: AlertKind, trade: TrackedTrade) -> str:
    sym = trade.symbol.upper()
    if kind == "ZONE_TAPPED":
        return f"🎯 {sym} — Entry zone tapped ({_fmt_price(trade.zone_low)} – {_fmt_price(trade.zone_high)}). Trade active."
    if kind == "TP1":
        return f"💰 {sym} — TP1 hit ({_fmt_price(trade.tp1)}). Close 50% and move SL to breakeven."
    if kind == "TP2":
        return f"🚀 {sym} — TP2 hit ({_fmt_price(trade.tp2)}). Runner active."
    if kind == "TP3":
        return f"🔥 {sym} — TP3 hit ({_fmt_price(trade.tp3)}). Trail SL on 5M structure."
    if kind == "TP4":
        return f"🏆 {sym} — TP4 reached ({_fmt_price(trade.tp4_open)}+). Lock gains or trail runner tightly."
    if kind == "SL":
        return f"🛑 {sym} — SL hit ({_fmt_price(trade.sl)}). Flat and waiting for next valid setup."
    raise ValueError(f"Unsupported progress alert kind: {kind}")


def format_next_signal_prompt(
    symbol: str, direction: str, zone_low: float, zone_high: float
) -> str:
    badge = "🟢BUY" if direction.upper() == "BUY" else "🔴SELL"
    return f"⏳ {symbol.upper()} — Watching {_fmt_price(zone_low)} – {_fmt_price(zone_high)} for potential {badge} setup."


def format_status_notice(kind: AlertKind, detail: str) -> str:
    clean_detail = sanitize_commentary(detail)
    prefix_map = {
        "NEWS_BLACKOUT": "⚠️ XAUUSD",
        "POST_NEWS_REENTRY": "🔄 XAUUSD",
        "HOLIDAY_ADVISORY": "🎄 XAUUSD",
    }
    prefix = prefix_map.get(kind, "ℹ️ XAUUSD")
    return f"{prefix} — {clean_detail}"


def send_telegram_message(
    text: str,
    bot_token: Optional[str] = None,
    chat_id: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, object]:
    token = bot_token or os.getenv("TELEGRAM_BOT_TOKEN", "")
    target_chat = chat_id or os.getenv("TELEGRAM_CHAT_ID", "")

    if dry_run or not token or not target_chat:
        return {"ok": True, "dry_run": True, "text": text}

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = requests.post(url, json={"chat_id": target_chat, "text": text}, timeout=15)
    resp.raise_for_status()
    return resp.json()


def send_telegram_sticker(
    sticker_id: str,
    bot_token: Optional[str] = None,
    chat_id: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, object]:
    if not sticker_id:
        return {"ok": True, "skipped": True, "reason": "No sticker_id configured"}

    token = bot_token or os.getenv("TELEGRAM_BOT_TOKEN", "")
    target_chat = chat_id or os.getenv("TELEGRAM_CHAT_ID", "")

    if dry_run or not token or not target_chat:
        return {"ok": True, "dry_run": True, "sticker": sticker_id}

    url = f"https://api.telegram.org/bot{token}/sendSticker"
    resp = requests.post(
        url, json={"chat_id": target_chat, "sticker": sticker_id}, timeout=15
    )
    resp.raise_for_status()
    return resp.json()


def dispatch_with_sticker(
    kind: AlertKind,
    text: str,
    sticker_id: Optional[str] = None,
    bot_token: Optional[str] = None,
    chat_id: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, object]:
    msg_res = send_telegram_message(text, bot_token=bot_token, chat_id=chat_id, dry_run=dry_run)
    chosen_sticker = sticker_id if sticker_id is not None else DEFAULT_STICKERS.get(kind, "")
    sticker_res = send_telegram_sticker(
        chosen_sticker, bot_token=bot_token, chat_id=chat_id, dry_run=dry_run
    )
    return {"message": msg_res, "sticker": sticker_res}
