from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from .gatekeeper import evaluate_signal
from .market_feed import fetch_xauusd_price
from .models import SignalAlert
from .outlook_engine import (
    build_market_snapshot,
    check_news_window,
    list_holidays_for_date,
    resolve_structure_targets,
    self_adjust_outlook_state,
    should_attach_snapshot,
)
from .telegram_sender import (
    dispatch_with_sticker,
    format_market_snapshot,
    format_next_signal_prompt,
    format_progress_alert,
    format_signal_message,
    format_status_notice,
)
from .tracker import (
    evaluate_price_progress,
    load_active_trades,
    register_trade_from_signal,
    save_active_trades,
)

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_OUTLOOK = ROOT_DIR / "config" / "outlook_state.json"
DEFAULT_TRADES = ROOT_DIR / "config" / "active_trades.json"


def _load_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _get_now(now_gmt: str | None) -> datetime:
    if now_gmt:
        return datetime.fromisoformat(now_gmt.replace("Z", "+00:00")).astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def _apply_self_adjust(
    outlook_path: Path,
    outlook: Dict[str, Any],
    now_dt: datetime,
    observed_price: float | None = None,
) -> tuple[Dict[str, Any], list[str]]:
    adjusted, changes = self_adjust_outlook_state(outlook, now_gmt=now_dt, observed_price=observed_price)
    if changes:
        _save_json(outlook_path, adjusted)
    return adjusted, changes


def cmd_signal(args: argparse.Namespace) -> int:
    outlook_path = Path(args.outlook)
    raw_outlook = _load_json(outlook_path)
    now_dt = _get_now(args.now_gmt)
    quote = fetch_xauusd_price(raw_outlook, explicit_price=args.entry, dry_run=args.dry_run)
    outlook, _ = _apply_self_adjust(outlook_path, raw_outlook, now_dt, quote.price)
    direction = args.direction.upper()

    tp1, tp2, tp3, tp4 = resolve_structure_targets(
        direction=direction,  # type: ignore[arg-type]
        entry=quote.price,
        sl=args.sl,
        outlook_state=outlook,
        tp1=args.tp1,
        tp2=args.tp2,
        tp3=args.tp3,
        tp4=args.tp4,
    )

    default_rule = outlook.get("tp_structure_defaults", {}).get(
        "default_exit_rule",
        "close 50% & move SL to BE at TP1; trail SL on 5M structure",
    )

    alert = SignalAlert(
        symbol="XAUUSD",
        direction=direction,  # type: ignore[arg-type]
        engine=args.engine.upper(),  # type: ignore[arg-type]
        entry=quote.price,
        zone_low=args.zone_low,
        zone_high=args.zone_high,
        sl=args.sl,
        tp1=tp1,
        tp2=tp2,
        tp3=tp3,
        tp4_open=tp4,
        exit_rule=args.exit_rule or default_rule,
        adx_1h=args.adx_1h,
        divergence=args.divergence,
        post_news_reentry=args.post_news_reentry,
        timestamp_gmt=now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )

    trades_path = Path(args.trades_file)
    existing_trades = load_active_trades(trades_path)

    allowed, reason, is_reentry = evaluate_signal(
        alert, outlook, now_gmt=now_dt, existing_trades=existing_trades
    )
    if not allowed:
        print(f"BLOCKED: {reason}")
        return 1

    alert.post_news_reentry = is_reentry
    msg = format_signal_message(alert)
    res = dispatch_with_sticker("ENTRY", msg, dry_run=args.dry_run)
    output: Dict[str, Any] = {"quote": quote.__dict__, "signal": res}

    if args.include_outlook:
        snap = build_market_snapshot(
            alert.entry, outlook, now_gmt=now_dt, adx_1h=alert.adx_1h, source=quote.source
        )
        if should_attach_snapshot(snap, force=args.force_outlook):
            snap_msg = format_market_snapshot(snap)
            output["outlook"] = dispatch_with_sticker("MARKET_OUTLOOK", snap_msg, dry_run=args.dry_run)

    print(json.dumps(output, indent=2))

    if args.track:
        trade_id = f"AX-{int(now_dt.timestamp())}"
        existing_trades.append(
            register_trade_from_signal(alert, trade_id, opened_at_gmt=alert.timestamp_gmt)
        )
        save_active_trades(trades_path, existing_trades)

    return 0


def cmd_tick(args: argparse.Namespace) -> int:
    outlook_path = Path(args.outlook)
    raw_outlook = _load_json(outlook_path)
    now_dt = _get_now(args.now_gmt)
    quote = fetch_xauusd_price(raw_outlook, explicit_price=args.price, dry_run=args.dry_run)
    outlook, _ = _apply_self_adjust(outlook_path, raw_outlook, now_dt, quote.price)
    trades_path = Path(args.trades_file)
    trades = load_active_trades(trades_path)
    updated_trades = []
    sent = []

    for t in trades:
        t, events = evaluate_price_progress(t, quote.price, now_gmt=now_dt)
        for ev in events:
            text = format_progress_alert(ev, t)
            res = dispatch_with_sticker(ev, text, dry_run=args.dry_run)
            sent.append({"trade_id": t.trade_id, "event": ev, "result": res})
        updated_trades.append(t)

    save_active_trades(trades_path, updated_trades)
    out: Dict[str, Any] = {"quote": quote.__dict__, "alerts_sent": sent}

    if sent and args.include_outlook:
        snap = build_market_snapshot(quote.price, outlook, now_gmt=now_dt, source=quote.source)
        if should_attach_snapshot(snap, force=args.force_outlook):
            out["outlook"] = dispatch_with_sticker(
                "MARKET_OUTLOOK", format_market_snapshot(snap), dry_run=args.dry_run
            )

    print(json.dumps(out, indent=2))
    return 0


def cmd_prompt_next(args: argparse.Namespace) -> int:
    outlook_path = Path(args.outlook)
    raw_outlook = _load_json(outlook_path)
    now_dt = _get_now(args.now_gmt)
    mid_zone = (args.zone_low + args.zone_high) / 2.0
    quote = fetch_xauusd_price(raw_outlook, explicit_price=args.price, dry_run=args.dry_run)
    ref_price = args.price if args.price is not None else mid_zone
    outlook, _ = _apply_self_adjust(outlook_path, raw_outlook, now_dt, ref_price)
    msg = format_next_signal_prompt(
        "XAUUSD", args.direction.upper(), args.zone_low, args.zone_high
    )
    res = dispatch_with_sticker("NEXT_SIGNAL", msg, dry_run=args.dry_run)
    out: Dict[str, Any] = {"quote": quote.__dict__, "next_prompt": res}

    if args.include_outlook:
        snap = build_market_snapshot(ref_price, outlook, now_gmt=now_dt, source=quote.source)
        if should_attach_snapshot(snap, force=args.force_outlook):
            out["outlook"] = dispatch_with_sticker(
                "MARKET_OUTLOOK", format_market_snapshot(snap), dry_run=args.dry_run
            )

    print(json.dumps(out, indent=2))
    return 0


def cmd_outlook(args: argparse.Namespace) -> int:
    outlook_path = Path(args.outlook)
    raw_outlook = _load_json(outlook_path)
    now_dt = _get_now(args.now_gmt)
    quote = fetch_xauusd_price(raw_outlook, explicit_price=args.price, dry_run=args.dry_run)
    outlook, _ = _apply_self_adjust(outlook_path, raw_outlook, now_dt, quote.price)
    snap = build_market_snapshot(
        quote.price, outlook, now_gmt=now_dt, adx_1h=args.adx_1h, source=quote.source
    )

    if not should_attach_snapshot(snap, force=args.force):
        print(json.dumps({"quote": quote.__dict__, "posted": False, "reason": "Mid-range normal flow"}, indent=2))
        return 0

    msg = format_market_snapshot(snap)
    res = dispatch_with_sticker("MARKET_OUTLOOK", msg, dry_run=args.dry_run)
    print(json.dumps({"quote": quote.__dict__, "posted": True, "result": res}, indent=2))
    return 0


def cmd_check_calendar(args: argparse.Namespace) -> int:
    outlook_path = Path(args.outlook)
    raw_outlook = _load_json(outlook_path)
    now_dt = _get_now(args.now_gmt)
    quote = fetch_xauusd_price(raw_outlook, explicit_price=args.price, dry_run=args.dry_run)
    outlook, _ = _apply_self_adjust(outlook_path, raw_outlook, now_dt, quote.price)
    status, reason = check_news_window(now_dt, outlook)
    holidays = list_holidays_for_date(now_dt.strftime("%Y-%m-%d"), outlook)
    notices = []

    if status == "BLACKOUT":
        txt = format_status_notice("NEWS_BLACKOUT", f"Quiet window — {reason}")
        notices.append(dispatch_with_sticker("NEWS_BLACKOUT", txt, dry_run=args.dry_run))
    elif status == "POST_NEWS_REENTRY":
        txt = format_status_notice(
            "POST_NEWS_REENTRY", "Post-release re-entry window open once volatility settles."
        )
        notices.append(
            dispatch_with_sticker("POST_NEWS_REENTRY", txt, dry_run=args.dry_run)
        )

    for h in holidays:
        txt = format_status_notice("HOLIDAY_ADVISORY", f"Holiday / thin liquidity — {h}")
        notices.append(
            dispatch_with_sticker("HOLIDAY_ADVISORY", txt, dry_run=args.dry_run)
        )

    print(json.dumps({"quote": quote.__dict__, "status": status, "holidays": holidays, "notices": notices}, indent=2))
    return 0


def cmd_adjust(args: argparse.Namespace) -> int:
    outlook_path = Path(args.outlook)
    raw = _load_json(outlook_path)
    now_dt = _get_now(args.now_gmt)
    quote = fetch_xauusd_price(raw, explicit_price=args.price, dry_run=args.dry_run)
    adjusted, changes = self_adjust_outlook_state(raw, now_gmt=now_dt, observed_price=quote.price)
    if changes:
        _save_json(outlook_path, adjusted)
    print(json.dumps({"quote": quote.__dict__, "adjusted": bool(changes), "changes": changes}, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="A-X Regime Protocol CLI")
    parser.add_argument("--outlook", default=str(DEFAULT_OUTLOOK))
    parser.add_argument("--trades-file", default=str(DEFAULT_TRADES))
    parser.add_argument("--now-gmt", default=None)
    parser.add_argument("--dry-run", action="store_true")

    sub = parser.add_subparsers(dest="command", required=True)

    p_sig = sub.add_parser("signal", help="Dispatch a BUY or SELL XAUUSD signal")
    p_sig.add_argument("--direction", required=True, choices=["BUY", "SELL", "buy", "sell"])
    p_sig.add_argument("--engine", default="APEX_RUNNER", choices=["APEX_RUNNER", "XHOOK"])
    p_sig.add_argument("--entry", type=float, default=None)
    p_sig.add_argument("--zone-low", type=float, required=True)
    p_sig.add_argument("--zone-high", type=float, required=True)
    p_sig.add_argument("--sl", type=float, required=True)
    p_sig.add_argument("--tp1", type=float, default=None)
    p_sig.add_argument("--tp2", type=float, default=None)
    p_sig.add_argument("--tp3", type=float, default=None)
    p_sig.add_argument("--tp4", type=float, default=None)
    p_sig.add_argument("--exit-rule", default=None)
    p_sig.add_argument("--adx-1h", type=float, default=20.0)
    p_sig.add_argument(
        "--divergence",
        default=None,
        choices=["BULL_DIV", "BEAR_DIV", "HIDDEN_BULL", "HIDDEN_BEAR"],
    )
    p_sig.add_argument("--post-news-reentry", action="store_true")
    p_sig.add_argument("--track", action="store_true")
    p_sig.add_argument("--include-outlook", action="store_true")
    p_sig.add_argument("--force-outlook", action="store_true")
    p_sig.set_defaults(func=cmd_signal)

    p_tick = sub.add_parser("tick", help="Update active trades with current XAUUSD price")
    p_tick.add_argument("--price", type=float, default=None)
    p_tick.add_argument("--include-outlook", action="store_true")
    p_tick.add_argument("--force-outlook", action="store_true")
    p_tick.set_defaults(func=cmd_tick)

    p_next = sub.add_parser("next-prompt", help="Send next-signal heads-up alert")
    p_next.add_argument("--direction", required=True, choices=["BUY", "SELL", "buy", "sell"])
    p_next.add_argument("--zone-low", type=float, required=True)
    p_next.add_argument("--zone-high", type=float, required=True)
    p_next.add_argument("--price", type=float, default=None)
    p_next.add_argument("--include-outlook", action="store_true")
    p_next.add_argument("--force-outlook", action="store_true")
    p_next.set_defaults(func=cmd_prompt_next)

    p_out = sub.add_parser("outlook", help="Post a clean chart-style XAUUSD snapshot when warranted")
    p_out.add_argument("--price", type=float, default=None)
    p_out.add_argument("--adx-1h", type=float, default=20.0)
    p_out.add_argument("--force", action="store_true")
    p_out.set_defaults(func=cmd_outlook)

    p_cal = sub.add_parser("check-calendar", help="Check release blackout, re-entry, and holidays")
    p_cal.add_argument("--price", type=float, default=None)
    p_cal.set_defaults(func=cmd_check_calendar)

    p_adj = sub.add_parser("adjust", help="Self-adjust blackout windows and key levels")
    p_adj.add_argument("--price", type=float, default=None)
    p_adj.set_defaults(func=cmd_adjust)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
