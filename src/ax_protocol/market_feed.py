from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
import requests

from .models import QuoteTick

_MEMORY_CACHE: Dict[str, Tuple[float, QuoteTick]] = {}


def _resolve_reference_price(outlook_state: Dict[str, Any]) -> float:
    if outlook_state.get("reference_price") is not None:
        try:
            val = float(outlook_state["reference_price"])
            if val > 0:
                return val
        except (TypeError, ValueError):
            pass

    levels = outlook_state.get("key_levels", {})
    supports = sorted([float(x) for x in levels.get("support", []) if float(x) > 0], reverse=True)
    resistances = sorted([float(x) for x in levels.get("resistance", []) if float(x) > 0])

    if supports and resistances:
        return round((supports[0] + resistances[0]) / 2.0, 2)
    if supports:
        return round(supports[0], 2)
    if resistances:
        return round(resistances[0], 2)
    return 3675.0


def _extract_price_from_payload(payload: Dict[str, Any]) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    if "price" in payload and payload["price"] is not None:
        price = float(payload["price"])
        bid = float(payload["bid"]) if payload.get("bid") is not None else None
        ask = float(payload["ask"]) if payload.get("ask") is not None else None
        return price, bid, ask

    data = payload.get("data")
    if isinstance(data, dict) and data.get("amount") is not None:
        price = float(data["amount"])
        return price, None, None

    rates = payload.get("rates")
    if isinstance(rates, dict):
        if rates.get("XAU") is not None and float(rates["XAU"]) > 0:
            xau_per_usd = float(rates["XAU"])
            price = round(1.0 / xau_per_usd, 2) if xau_per_usd < 1.0 else round(xau_per_usd, 2)
            return price, None, None

    return None, None, None


def _read_disk_cache(cache_path: Path, ttl_seconds: int) -> Optional[QuoteTick]:
    if not cache_path.exists():
        return None
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        fetched_at = float(raw.get("fetched_at_epoch", 0.0))
        if (time.time() - fetched_at) <= ttl_seconds:
            return QuoteTick(
                symbol="XAUUSD",
                price=float(raw["price"]),
                source=str(raw.get("source", "cache")),
                bid=raw.get("bid"),
                ask=raw.get("ask"),
                timestamp_gmt=str(raw.get("timestamp_gmt", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))),
            )
    except Exception:
        return None
    return None


def _write_disk_cache(cache_path: Path, tick: QuoteTick) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(
                {
                    "fetched_at_epoch": time.time(),
                    "symbol": tick.symbol,
                    "price": tick.price,
                    "source": tick.source,
                    "bid": tick.bid,
                    "ask": tick.ask,
                    "timestamp_gmt": tick.timestamp_gmt,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    except Exception:
        pass


def fetch_xauusd_price(
    outlook_state: Dict[str, Any],
    explicit_price: Optional[float] = None,
    cache_path: Optional[Path] = None,
    dry_run: bool = False,
) -> QuoteTick:
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if explicit_price is not None:
        return QuoteTick(
            symbol="XAUUSD",
            price=round(float(explicit_price), 2),
            source="cli_override",
            timestamp_gmt=now_iso,
        )

    feed_cfg = outlook_state.get("market_feed", {})
    ttl = int(feed_cfg.get("cache_ttl_seconds", 30))
    timeout = float(feed_cfg.get("timeout_seconds", 10.0))
    cache_file = cache_path or Path("/tmp/ax_xauusd_quote_cache.json")

    mem_hit = _MEMORY_CACHE.get("XAUUSD")
    if mem_hit and (time.time() - mem_hit[0]) <= ttl:
        return mem_hit[1]

    disk_hit = _read_disk_cache(cache_file, ttl)
    if disk_hit is not None:
        _MEMORY_CACHE["XAUUSD"] = (time.time(), disk_hit)
        return disk_hit

    if dry_run or not feed_cfg.get("enabled", True):
        fallback_price = _resolve_reference_price(outlook_state)
        return QuoteTick(
            symbol="XAUUSD",
            price=round(fallback_price, 2),
            source="dry_run_reference",
            timestamp_gmt=now_iso,
        )

    endpoints = []
    primary_url = os.getenv("XAUUSD_FEED_URL") or feed_cfg.get("primary_url_template", "")
    if primary_url:
        endpoints.append(primary_url)
    for fb in feed_cfg.get("fallback_urls", []):
        if fb and fb not in endpoints:
            endpoints.append(fb)

    headers: Dict[str, str] = {}
    api_key = os.getenv("GOLDPRICE_API_KEY", "").strip()
    if api_key:
        headers["X-API-Key"] = api_key

    for url in endpoints:
        try:
            resp = requests.get(url, headers=headers, timeout=timeout)
            resp.raise_for_status()
            payload = resp.json()
            if isinstance(payload, dict):
                price, bid, ask = _extract_price_from_payload(payload)
                if price is not None and price > 0:
                    tick = QuoteTick(
                        symbol="XAUUSD",
                        price=round(price, 2),
                        source=url,
                        bid=bid,
                        ask=ask,
                        timestamp_gmt=now_iso,
                    )
                    _MEMORY_CACHE["XAUUSD"] = (time.time(), tick)
                    _write_disk_cache(cache_file, tick)
                    return tick
        except Exception:
            continue

    if cache_file.exists():
        try:
            raw = json.loads(cache_file.read_text(encoding="utf-8"))
            if raw.get("price") is not None:
                return QuoteTick(
                    symbol="XAUUSD",
                    price=round(float(raw["price"]), 2),
                    source="stale_cache_fallback",
                    timestamp_gmt=str(raw.get("timestamp_gmt", now_iso)),
                )
        except Exception:
            pass

    fallback_ref = _resolve_reference_price(outlook_state)
    return QuoteTick(
        symbol="XAUUSD",
        price=round(fallback_ref, 2),
        source="state_reference_fallback",
        timestamp_gmt=now_iso,
    )
