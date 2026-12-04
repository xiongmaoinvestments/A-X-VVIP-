from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Optional
import requests

from .models import AlertKind, MarketSnapshot, SignalAlert, TrackedTrade
from .outlook_engine import format_outlook_message, sanitize_commentary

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


def _fmt_num(val: float) -> str:
    if float(val).is_integer():
        return f"{int(round(val))}"
    return f"{val:.2f}".rstrip("0").rstrip(".")


def format_signal_message(alert: SignalAlert) -> str:
    if alert.direction == "BUY":
        header = "🟢 GOLD BUY ENTRY"
        tp4_text = f"TP4: {_fmt_num(alert.tp4_open)}+ (50% & BE at TP1)"
    else:
        header = "🔴 GOLD SELL ENTRY"
        tp4_text = f"TP4: {_fmt_num(alert.tp4_open)} or lower (50% & BE at TP1)"

    zone_line = f"@{_fmt_num(alert.zone_low)} - {_fmt_num(alert.zone_high)}"

    lines = [
        header,
        zone_line,
        "",
        f"🛑 SL: {_fmt_num(alert.sl)}",
        "",
        f"TP1: {_fmt_num(alert.tp1)}",
        f"TP2: {_fmt_num(alert.tp2)}",
        f"TP3: {_fmt_num(alert.tp3)}",
        "",
        tp4_text,
        "",
        "‼️ PROPER RISK MANAGEMENT IS KEY ‼️",
    ]
    return "\n".join(lines)


def format_market_snapshot(snap: MarketSnapshot) -> str:
    return format_outlook_message(snap)


def format_progress_alert(kind: AlertKind, trade: TrackedTrade) -> str:
    sym = trade.symbol.upper()
    if kind == "ZONE_TAPPED":
        return f"🎯 {sym} — Price entered zone ({_fmt_num(trade.zone_low)} - {_fmt_num(trade.zone_high)}). Stay sharp."
    if kind == "TP1":
        return f"💰 TP1 HIT — {sym} ({_fmt_num(trade.tp1)}). Book partial & move SL to breakeven."
    if kind == "TP2":
        return f"🚀 TP2 HIT — {sym} ({_fmt_num(trade.tp2)}). Runner active."
    if kind == "TP3":
        return f"🔥 TP3 HIT — {sym} ({_fmt_num(trade.tp3)}). Trail SL tightly."
    if kind == "TP4":
        return f"🏆 TP4 REACHED — {sym} ({_fmt_num(trade.tp4_open)}). Protect gains."
    if kind == "SL":
        return f"🛑 SL HIT — {sym} ({_fmt_num(trade.sl)}). Stay disciplined and wait for the next setup."
    raise ValueError(f"Unsupported progress alert kind: {kind}")


def format_next_signal_prompt(
    symbol: str, direction: str, zone_low: float, zone_high: float
) -> str:
    badge = "🟢 BUY" if direction.upper() == "BUY" else "🔴 SELL"
    return (
        f"⏳ {symbol.upper()} — Watching {_fmt_num(zone_low)} - {_fmt_num(zone_high)} for a potential {badge} setup.\n"
        f"Wait for confirmation before entering."
    )


def format_status_notice(kind: AlertKind, detail: str) -> str:
    clean_detail = sanitize_commentary(detail)
    prefix_map = {
        "NEWS_BLACKOUT": "⚠️ MARKET NOTICE",
        "POST_NEWS_REENTRY": "🔄 POST-NEWS UPDATE",
        "HOLIDAY_ADVISORY": "🗓️ LIQUIDITY NOTICE",
    }
    prefix = prefix_map.get(kind, "ℹ️ MARKET UPDATE")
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


def send_telegram_photo(
    photo_source: str,
    caption: Optional[str] = None,
    bot_token: Optional[str] = None,
    chat_id: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, object]:
    if not photo_source:
        return {"ok": True, "skipped": True, "reason": "No photo_source provided"}

    token = bot_token or os.getenv("TELEGRAM_BOT_TOKEN", "")
    target_chat = chat_id or os.getenv("TELEGRAM_CHAT_ID", "")

    if dry_run or not token or not target_chat:
        return {"ok": True, "dry_run": True, "photo": photo_source, "caption": caption or ""}

    url = f"https://api.telegram.org/bot{token}/sendPhoto"
    local_path = Path(photo_source)
    if local_path.exists() and local_path.is_file():
        data = {"chat_id": target_chat}
        if caption:
            data["caption"] = caption
        with local_path.open("rb") as img_file:
            resp = requests.post(url, data=data, files={"photo": img_file}, timeout=20)
    else:
        payload = {"chat_id": target_chat, "photo": photo_source}
        if caption:
            payload["caption"] = caption
        resp = requests.post(url, json=payload, timeout=20)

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
    photo_source: Optional[str] = None,
) -> Dict[str, object]:
    photo_res = None
    if photo_source:
        photo_res = send_telegram_photo(
            photo_source,
            caption=text,
            bot_token=bot_token,
            chat_id=chat_id,
            dry_run=dry_run,
        )
        msg_res = {"ok": True, "sent_as_photo_caption": True, "photo_result": photo_res}
    else:
        msg_res = send_telegram_message(text, bot_token=bot_token, chat_id=chat_id, dry_run=dry_run)

    chosen_sticker = sticker_id if sticker_id is not None else DEFAULT_STICKERS.get(kind, "")
    sticker_res = send_telegram_sticker(
        chosen_sticker, bot_token=bot_token, chat_id=chat_id, dry_run=dry_run
    )
    return {"message": msg_res, "sticker": sticker_res}
