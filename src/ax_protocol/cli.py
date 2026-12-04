from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from .gatekeeper import evaluate_signal_gate
from .market_feed import fetch_xauusd_price
from .models import SignalAlert
from .outlook_engine import (
    build_market_snapshot,
    check_news_window,
    resolve_structure_targets,
    self_adjust_outlook_state,
    should_attach_snapshot,
)
from .telegram_sender import (
    dispatch_with_sticker,
    format_market_snapshot,
    format_next_signal_prompt,
    format_signal_message,
    format_status_notice,
)
from .tracker import create_tracked_trade, evaluate_active_trades

DEFAULT_STATE_PATH = Path("config/outlook_state.json")
DEFAULT_TRADES_PATH = Path("config/active_trades.json")


def _load_json(path: Path, fallback: Dict[str, Any]) -> Dict[str, Any]:
    if not path.exists():
        return fallback
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _resolve_price(explicit_price: Optional[float]) -> tuple[float, str]:
    if explicit_price is not None:
        return float(explicit_price), "manual"
    return fetch_xauusd_price()


def _attach_outlook_if_needed(
    snap,
    include_outlook: bool,
    force_outlook: bool,
    dry_run: bool,
    photo_source: str = "",
) -> Optional[Dict[str, Any]]:
    if not include_outlook and not force_outlook:
        return None
    if not should_attach_snapshot(snap, force=force_outlook):
        return {"skipped": True, "reason": "No major catalyst or boundary condition active"}
    text = format_market_snapshot(snap)
    return dispatch_with_sticker(
        "MARKET_OUTLOOK",
        text,
        dry_run=dry_run,
        photo_source=photo_source or None,
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="ax-protocol", description="A-X Regime Protocol XAUUSD dispatcher")
    parser.add_argument("--dry-run", action="store_true", help="Format and evaluate without sending to Telegram")
    parser.add_argument("--state-file", default=str(DEFAULT_STATE_PATH), help="Path to outlook_state.json")
    parser.add_argument("--trades-file", default=str(DEFAULT_TRADES_PATH), help="Path to active_trades.json")
    parser.add_argument("--photo", default="", help="Optional path or URL to TradingView chart screenshot")

    sub = parser.add_subparsers(dest="command", required=True)

    # 1. signal
    p_sig = sub.add_parser("signal", help="Validate and dispatch a trade signal")
    p_sig.add_argument("--direction", required=True, choices=["BUY", "SELL", "buy", "sell"])
    p_sig.add_argument("--engine", default="AUTO", choices=["AUTO", "XHOOK", "APEX_RUNNER", "auto", "xhook", "apex_runner"])
    p_sig.add_argument("--entry", type=float, default=None)
    p_sig.add_argument("--zone-low", type=float, required=True)
    p_sig.add_argument("--zone-high", type=float, required=True)
    p_sig.add_argument("--sl", type=float, required=True)
    p_sig.add_argument("--tp1", type=float, default=None)
    p_sig.add_argument("--tp2", type=float, default=None)
    p_sig.add_argument("--tp3", type=float, default=None)
    p_sig.add_argument("--tp4", type=float, default=None)
    p_sig.add_argument("--divergence", default="NONE")
    p_sig.add_argument("--post-news-reentry", action="store_true")
    p_sig.add_argument("--include-outlook", action="store_true")
    p_sig.add_argument("--force-outlook", action="store_true")
    p_sig.add_argument("--track", action="store_true")

    # 2. tick
    p_tick = sub.add_parser("tick", help="Evaluate active trades against live or provided price")
    p_tick.add_argument("--price", type=float, default=None)
    p_tick.add_argument("--include-outlook", action="store_true")
    p_tick.add_argument("--force-outlook", action="store_true")

    # 3. next-prompt
    p_next = sub.add_parser("next-prompt", help="Send next setup watch prompt")
    p_next.add_argument("--direction", required=True, choices=["BUY", "SELL", "buy", "sell"])
    p_next.add_argument("--zone-low", type=float, required=True)
    p_next.add_argument("--zone-high", type=float, required=True)
    p_next.add_argument("--price", type=float, default=None)
    p_next.add_argument("--include-outlook", action="store_true")
    p_next.add_argument("--force-outlook", action="store_true")

    # 4. outlook
    p_out = sub.add_parser("outlook", help="Dispatch market outlook snapshot")
    p_out.add_argument("--price", type=float, default=None)
    p_out.add_argument("--force", action="store_true")

    # 5. check-calendar
    p_cal = sub.add_parser("check-calendar", help="Check macro blackout/re-entry status")
    p_cal.add_argument("--price", type=float, default=None)

    # 6. adjust
    p_adj = sub.add_parser("adjust", help="Run self-adjustment on outlook state")
    p_adj.add_argument("--price", type=float, default=None)

    args = parser.parse_args(argv)
    now_gmt = datetime.now(timezone.utc)
    state_path = Path(args.state_file)
    trades_path = Path(args.trades_file)
    photo_source = (args.photo or os.getenv("CHART_IMAGE_PATH", "")).strip()

    state = _load_json(state_path, {"key_levels": {"support": [], "resistance": []}, "blackout_windows_gmt": []})
    trades_doc = _load_json(trades_path, {"trades": []})

    if args.command == "adjust":
        obs_price, src = _resolve_price(args.price)
        updated_state, changes = self_adjust_outlook_state(state, now_gmt=now_gmt, observed_price=obs_price)
        if not args.dry_run:
            _save_json(state_path, updated_state)
        print(json.dumps({"ok": True, "price": obs_price, "source": src, "changes": changes}, indent=2))
        return 0

    if args.command == "check-calendar":
        obs_price, src = _resolve_price(args.price)
        updated_state, changes = self_adjust_outlook_state(state, now_gmt=now_gmt, observed_price=obs_price)
        if not args.dry_run and changes:
            _save_json(state_path, updated_state)
        status, detail = check_news_window(now_gmt, updated_state)
        if status in ("BLACKOUT", "POST_NEWS_REENTRY"):
            notice = format_status_notice(status, detail)
            res = dispatch_with_sticker(status, notice, dry_run=args.dry_run)
            print(json.dumps({"ok": True, "status": status, "detail": detail, "dispatched": res}, indent=2))
        else:
            print(json.dumps({"ok": True, "status": status, "detail": detail, "price": obs_price, "source": src}, indent=2))
        return 0

    if args.command == "outlook":
        obs_price, src = _resolve_price(args.price)
        updated_state, changes = self_adjust_outlook_state(state, now_gmt=now_gmt, observed_price=obs_price)
        if not args.dry_run and changes:
            _save_json(state_path, updated_state)
        snap = build_market_snapshot(obs_price, updated_state, now_gmt=now_gmt, source=src)
        res = _attach_outlook_if_needed(
            snap,
            include_outlook=True,
            force_outlook=args.force,
            dry_run=args.dry_run,
            photo_source=photo_source,
        )
        print(json.dumps({"ok": True, "snapshot": snap.__dict__, "result": res}, indent=2))
        return 0

    if args.command == "next-prompt":
        obs_price, src = _resolve_price(args.price)
        updated_state, changes = self_adjust_outlook_state(state, now_gmt=now_gmt, observed_price=obs_price)
        if not args.dry_run and changes:
            _save_json(state_path, updated_state)
        snap = build_market_snapshot(obs_price, updated_state, now_gmt=now_gmt, source=src)
        outlook_res = _attach_outlook_if_needed(
            snap,
            include_outlook=args.include_outlook,
            force_outlook=args.force_outlook,
            dry_run=args.dry_run,
            photo_source=photo_source,
        )
        prompt_text = format_next_signal_prompt("XAUUSD", args.direction, args.zone_low, args.zone_high)
        res = dispatch_with_sticker("NEXT_SIGNAL", prompt_text, dry_run=args.dry_run)
        print(json.dumps({"ok": True, "outlook": outlook_res, "next_prompt": res}, indent=2))
        return 0

    if args.command == "tick":
        obs_price, src = _resolve_price(args.price)
        updated_state, changes = self_adjust_outlook_state(state, now_gmt=now_gmt, observed_price=obs_price)
        if not args.dry_run and changes:
            _save_json(state_path, updated_state)
        snap = build_market_snapshot(obs_price, updated_state, now_gmt=now_gmt, source=src)
        outlook_res = _attach_outlook_if_needed(
            snap,
            include_outlook=args.include_outlook,
            force_outlook=args.force_outlook,
            dry_run=args.dry_run,
            photo_source=photo_source,
        )
        updated_trades, events = evaluate_active_trades(
            trades_doc.get("trades", []),
            obs_price,
            now_gmt=now_gmt,
            dry_run=args.dry_run,
        )
        if not args.dry_run:
            _save_json(trades_path, {"trades": updated_trades})
        print(json.dumps({"ok": True, "price": obs_price, "source": src, "outlook": outlook_res, "events": events}, indent=2))
        return 0

    if args.command == "signal":
        direction = args.direction.upper()
        entry_val = float(args.entry) if args.entry is not None else round((args.zone_low + args.zone_high) / 2.0, 2)
        updated_state, changes = self_adjust_outlook_state(state, now_gmt=now_gmt, observed_price=entry_val)
        if not args.dry_run and changes:
            _save_json(state_path, updated_state)

        snap = build_market_snapshot(entry_val, updated_state, now_gmt=now_gmt, source="signal")
        chosen_engine = snap.recommended_engine if args.engine.upper() == "AUTO" else args.engine.upper()

        decision = evaluate_signal_gate(
            direction=direction,
            engine=chosen_engine,
            entry=entry_val,
            zone_low=args.zone_low,
            zone_high=args.zone_high,
            sl=args.sl,
            now_gmt=now_gmt,
            outlook_state=updated_state,
            active_trades=trades_doc.get("trades", []),
            post_news_reentry=args.post_news_reentry,
        )
        if not decision.allowed:
            print(json.dumps({"ok": False, "blocked": True, "reason": decision.reason}, indent=2))
            return 2

        tp1, tp2, tp3, tp4 = resolve_structure_targets(
            direction=direction,
            entry=entry_val,
            sl=args.sl,
            outlook_state=updated_state,
            tp1=args.tp1,
            tp2=args.tp2,
            tp3=args.tp3,
            tp4=args.tp4,
        )

        alert = SignalAlert(
            symbol="XAUUSD",
            direction=direction,
            engine=chosen_engine,
            entry=entry_val,
            zone_low=args.zone_low,
            zone_high=args.zone_high,
            sl=args.sl,
            tp1=tp1,
            tp2=tp2,
            tp3=tp3,
            tp4_open=tp4,
            divergence=args.divergence,
        )

        outlook_res = _attach_outlook_if_needed(
            snap,
            include_outlook=args.include_outlook,
            force_outlook=args.force_outlook,
            dry_run=args.dry_run,
            photo_source=photo_source,
        )

        msg_text = format_signal_message(alert)
        sig_res = dispatch_with_sticker("ENTRY", msg_text, dry_run=args.dry_run)

        if args.track:
            tracked = create_tracked_trade(alert, now_gmt=now_gmt)
            trades_list = list(trades_doc.get("trades", []))
            trades_list.append(tracked.__dict__)
            if not args.dry_run:
                _save_json(trades_path, {"trades": trades_list})

        print(json.dumps({"ok": True, "outlook": outlook_res, "signal": sig_res}, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
