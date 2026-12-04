from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional, Tuple

from .models import SignalAlert, TrackedTrade
from .outlook_engine import _parse_iso_gmt, check_news_window, classify_price_zone


def evaluate_signal(
    alert: SignalAlert,
    outlook_state: Dict[str, Any],
    now_gmt: Optional[datetime] = None,
    existing_trades: Optional[Iterable[TrackedTrade]] = None,
) -> Tuple[bool, str, bool]:
    current_time = (now_gmt or datetime.now(timezone.utc)).astimezone(timezone.utc)

    if alert.symbol.upper() != "XAUUSD":
        return False, "Symbol restricted to XAUUSD", False

    bias = str(outlook_state.get("bias", "both")).lower()
    if bias == "long_only" and alert.direction != "BUY":
        return False, "Bias is long_only", False
    if bias == "short_only" and alert.direction != "SELL":
        return False, "Bias is short_only", False

    news_status, news_reason = check_news_window(current_time, outlook_state)
    if news_status == "BLACKOUT":
        return False, news_reason, False

    post_news_flag = alert.post_news_reentry or (news_status == "POST_NEWS_REENTRY")

    anti = outlook_state.get("anti_overtrading", {})
    if anti.get("enabled", True) and existing_trades is not None:
        trades_list = list(existing_trades)
        today_str = current_time.strftime("%Y-%m-%d")
        today_trades = [t for t in trades_list if t.opened_at_gmt[:10] == today_str]

        daily_cap = anti.get("daily_trade_cap", outlook_state.get("max_trades_per_day"))
        if daily_cap is not None and len(today_trades) >= int(daily_cap):
            return False, f"Daily trade cap ({int(daily_cap)}) reached for {today_str}", post_news_flag

        max_sl_today = int(anti.get("max_consecutive_sl_per_day", 2))
        sl_today = [t for t in today_trades if t.sl_hit]
        if max_sl_today > 0 and len(sl_today) >= max_sl_today:
            return False, f"Daily SL stop limit ({max_sl_today}) reached for {today_str}", post_news_flag

        post_sl_cool = float(anti.get("post_sl_cooldown_minutes", 30))
        if post_sl_cool > 0 and sl_today:
            latest_sl = max(
                sl_today,
                key=lambda t: _parse_iso_gmt(t.closed_at_gmt or t.opened_at_gmt),
            )
            sl_time = _parse_iso_gmt(latest_sl.closed_at_gmt or latest_sl.opened_at_gmt)
            mins_since_sl = (current_time - sl_time).total_seconds() / 60.0
            if 0 <= mins_since_sl < post_sl_cool:
                rem = int(round(post_sl_cool - mins_since_sl))
                return False, f"Post-SL cooldown active ({rem}m remaining)", post_news_flag

        min_sec_between = float(anti.get("min_seconds_between_signals", 900))
        dup_dir_mins = float(anti.get("block_duplicate_direction_within_minutes", 30))
        min_move = float(anti.get("require_meaningful_price_move_dollars", 3.0))

        if trades_list:
            latest_trade = max(trades_list, key=lambda t: _parse_iso_gmt(t.opened_at_gmt))
            last_open = _parse_iso_gmt(latest_trade.opened_at_gmt)
            elapsed_secs = (current_time - last_open).total_seconds()
            elapsed_mins = elapsed_secs / 60.0

            if min_sec_between > 0 and 0 <= elapsed_secs < min_sec_between:
                rem_s = int(round(min_sec_between - elapsed_secs))
                return False, f"Signal spacing cooldown active ({rem_s}s remaining)", post_news_flag

            if (
                latest_trade.direction == alert.direction
                and dup_dir_mins > 0
                and 0 <= elapsed_mins < dup_dir_mins
            ):
                price_delta = abs(alert.entry - latest_trade.entry)
                if price_delta < min_move:
                    return (
                        False,
                        f"Duplicate {alert.direction} within {int(dup_dir_mins)}m without ${min_move:,.2f} move (${price_delta:,.2f} delta)",
                        post_news_flag,
                    )

    if alert.engine == "XHOOK" and alert.adx_1h >= 25.0:
        expected_div = "BULL_DIV" if alert.direction == "BUY" else "BEAR_DIV"
        if alert.divergence != expected_div:
            return (
                False,
                f"Counter-trend fade in strong trend requires {expected_div}",
                post_news_flag,
            )

    zone_state, sup, res = classify_price_zone(alert.entry, outlook_state)
    if alert.engine == "APEX_RUNNER" and alert.adx_1h < 25.0:
        if alert.direction == "BUY" and zone_state == "AT_RESISTANCE" and res is not None:
            return (
                False,
                f"BUY near resistance (${res:,.2f}) without trend momentum",
                post_news_flag,
            )
        if alert.direction == "SELL" and zone_state == "AT_SUPPORT" and sup is not None:
            return (
                False,
                f"SELL near support (${sup:,.2f}) without trend momentum",
                post_news_flag,
            )

    return True, "Approved", post_news_flag
