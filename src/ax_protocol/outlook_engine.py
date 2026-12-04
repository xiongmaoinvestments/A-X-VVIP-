from __future__ import annotations

import copy
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from .models import Direction, EngineName, MarketSnapshot, ZoneState

_SENSITIVE_PATTERNS = [
    r"\bA-X\s*Regime\s*Protocol\b",
    r"\bApex\s*Runner\s*Protocol\b",
    r"\bAPEX_RUNNER\b",
    r"\bXHOOK\b",
    r"\bXHook\b",
    r"\bBULL_DIV\b",
    r"\bBEAR_DIV\b",
    r"\bHIDDEN_BULL\b",
    r"\bHIDDEN_BEAR\b",
    r"\bWilliams\s*%R\b",
    r"\bADX\b",
    r"\bMFI\b",
    r"\bfirm\s*bot\b",
]

_RECURRING_CATALYSTS: List[Dict[str, Any]] = [
    {
        "name": "FOMC Rate Decision & Statement",
        "kind": "FOMC",
        "utc_dates": [
            "2026-12-09",
            "2027-01-28",
            "2027-03-18",
            "2027-04-29",
            "2027-06-17",
            "2027-07-29",
            "2027-09-16",
            "2027-10-28",
            "2027-12-08",
        ],
        "release_hm_utc": (19, 0),
        "pre_minutes": 15,
        "post_minutes": 45,
    },
    {
        "name": "US CPI Release",
        "kind": "CPI",
        "utc_dates": [
            "2026-12-10",
            "2027-01-13",
            "2027-02-11",
            "2027-03-10",
            "2027-04-13",
            "2027-05-12",
            "2027-06-10",
            "2027-07-14",
            "2027-08-11",
            "2027-09-14",
            "2027-10-14",
            "2027-11-10",
            "2027-12-10",
        ],
        "release_hm_utc": (13, 30),
        "pre_minutes": 15,
        "post_minutes": 15,
    },
    {
        "name": "US Non-Farm Payrolls (NFP)",
        "kind": "NFP",
        "utc_dates": [
            "2026-12-04",
            "2027-01-08",
            "2027-02-05",
            "2027-03-05",
            "2027-04-02",
            "2027-05-07",
            "2027-06-04",
            "2027-07-02",
            "2027-08-06",
            "2027-09-03",
            "2027-10-08",
            "2027-11-05",
            "2027-12-03",
        ],
        "release_hm_utc": (13, 30),
        "pre_minutes": 15,
        "post_minutes": 15,
    },
]


def sanitize_commentary(text: str) -> str:
    cleaned = text
    for pat in _SENSITIVE_PATTERNS:
        cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+([.,;:|])", r"\1", cleaned)
    return cleaned.strip(" -|")


def _parse_iso_gmt(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _fmt_iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def self_adjust_outlook_state(
    outlook_state: Dict[str, Any],
    now_gmt: Optional[datetime] = None,
    observed_price: Optional[float] = None,
) -> Tuple[Dict[str, Any], List[str]]:
    state = copy.deepcopy(outlook_state)
    cfg = state.get("self_adjust", {})
    if not cfg.get("enabled", True):
        return state, []

    now_utc = (now_gmt or datetime.now(timezone.utc)).astimezone(timezone.utc)
    changes: List[str] = []

    if cfg.get("auto_seed_upcoming_events", True):
        windows = list(state.get("blackout_windows_gmt", []))
        existing_starts = {w.get("start") for w in windows}
        existing_names_dates = {(w.get("name", ""), w.get("start", "")[:10]) for w in windows}

        for cat in _RECURRING_CATALYSTS:
            hr, mn = cat["release_hm_utc"]
            for d_str in cat["utc_dates"]:
                yr, mo, dy = [int(x) for x in d_str.split("-")]
                rel_dt = datetime(yr, mo, dy, hr, mn, tzinfo=timezone.utc)
                start_dt = rel_dt - timedelta(minutes=int(cat["pre_minutes"]))
                end_dt = rel_dt + timedelta(minutes=int(cat["post_minutes"]))
                start_iso = _fmt_iso_z(start_dt)
                end_iso = _fmt_iso_z(end_dt)

                if start_dt < now_utc - timedelta(days=1) or start_dt > now_utc + timedelta(days=30):
                    continue

                if start_iso not in existing_starts and (cat["name"], d_str) not in existing_names_dates:
                    windows.append(
                        {
                            "name": f"{cat['name']} ({d_str})",
                            "start": start_iso,
                            "end": end_iso,
                            "reentry_after": end_iso,
                        }
                    )
                    existing_starts.add(start_iso)
                    existing_names_dates.add((cat["name"], d_str))
                    changes.append(f"Added blackout window: {cat['name']} on {d_str}")

        if cfg.get("auto_prune_expired_events", True):
            prune_hrs = float(cfg.get("prune_after_hours", 6.0))
            kept: List[Dict[str, Any]] = []
            for w in windows:
                end_dt = _parse_iso_gmt(w["end"])
                if (now_utc - end_dt).total_seconds() > prune_hrs * 3600.0:
                    changes.append(f"Pruned expired window: {w.get('name', 'Event')}")
                    continue
                kept.append(w)
            windows = kept

        windows.sort(key=lambda item: item["start"])
        state["blackout_windows_gmt"] = windows

    if observed_price is not None and cfg.get("auto_expand_levels", True):
        step = float(cfg.get("level_step_dollars", 25.0))
        max_side = int(cfg.get("max_levels_per_side", 6))
        levels = state.setdefault("key_levels", {})
        supports = sorted([round(float(x), 2) for x in levels.get("support", [])], reverse=True)
        resistances = sorted([round(float(x), 2) for x in levels.get("resistance", [])])

        if resistances and observed_price >= max(resistances) - (step * 0.25):
            top_r = max(resistances)
            while top_r <= observed_price + step:
                top_r = round((math.floor(top_r / step) + 1) * step, 2)
                if top_r not in resistances:
                    resistances.append(top_r)
                    changes.append(f"Added resistance level: ${top_r:,.2f}")
            resistances = sorted(set(resistances))[-max_side:]

        if supports and observed_price <= min(supports) + (step * 0.25):
            bot_s = min(supports)
            while bot_s >= observed_price - step and bot_s > step:
                bot_s = round((math.ceil(bot_s / step) - 1) * step, 2)
                if bot_s > 0 and bot_s not in supports:
                    supports.append(bot_s)
                    changes.append(f"Added support level: ${bot_s:,.2f}")
            supports = sorted(set(supports), reverse=True)[:max_side]

        levels["support"] = supports
        levels["resistance"] = resistances

    if changes:
        state["updated_at"] = _fmt_iso_z(now_utc)

    return state, changes


def check_news_window(
    now_gmt: datetime, outlook_state: Dict[str, Any]
) -> Tuple[str, str]:
    now_utc = now_gmt.astimezone(timezone.utc)
    anti = outlook_state.get("anti_overtrading", {})
    cooldown_mins = int(
        anti.get("post_news_reentry_cooldown_minutes", outlook_state.get("post_news_cooldown_minutes", 20))
    )
    reentry_enabled = bool(outlook_state.get("post_news_reentry_enabled", True))

    for win in outlook_state.get("blackout_windows_gmt", []):
        start = _parse_iso_gmt(win["start"])
        end = _parse_iso_gmt(win["end"])
        name = sanitize_commentary(win.get("name", "Scheduled Release"))

        if start <= now_utc <= end:
            return "BLACKOUT", f"Quiet window active for {name} ({win['start']} to {win['end']})"

        elapsed_minutes = (now_utc - end).total_seconds() / 60.0
        if 0 < elapsed_minutes <= cooldown_mins:
            if not reentry_enabled:
                return "BLACKOUT", f"Re-entry paused after {name}"
            return "POST_NEWS_REENTRY", f"Post-release settling/re-entry window ({int(elapsed_minutes)}m/{cooldown_mins}m) after {name}"

    return "ALLOWED", "Normal market flow"


def list_holidays_for_date(date_str: str, outlook_state: Dict[str, Any]) -> List[str]:
    return [
        sanitize_commentary(h["note"])
        for h in outlook_state.get("holiday_windows", [])
        if h.get("date") == date_str
    ]


def classify_price_zone(
    price: float, outlook_state: Dict[str, Any]
) -> Tuple[ZoneState, Optional[float], Optional[float]]:
    levels = outlook_state.get("key_levels", {})
    supports = sorted([float(x) for x in levels.get("support", [])], reverse=True)
    resistances = sorted([float(x) for x in levels.get("resistance", [])])
    prox = float(outlook_state.get("zone_proximity_dollars", 12.0))

    nearest_sup = next((s for s in supports if s <= price), supports[-1] if supports else None)
    nearest_res = next((r for r in resistances if r >= price), resistances[-1] if resistances else None)

    if resistances and price > max(resistances):
        return "BREAKOUT_ABOVE", nearest_sup, max(resistances)
    if supports and price < min(supports):
        return "BREAKDOWN_BELOW", min(supports), nearest_res

    if nearest_res is not None and abs(nearest_res - price) <= prox:
        return "AT_RESISTANCE", nearest_sup, nearest_res
    if nearest_sup is not None and abs(price - nearest_sup) <= prox:
        return "AT_SUPPORT", nearest_sup, nearest_res

    return "MID_RANGE", nearest_sup, nearest_res


def resolve_structure_targets(
    direction: Direction,
    entry: float,
    sl: float,
    outlook_state: Dict[str, Any],
    tp1: Optional[float] = None,
    tp2: Optional[float] = None,
    tp3: Optional[float] = None,
    tp4: Optional[float] = None,
) -> Tuple[float, float, float, float]:
    levels = outlook_state.get("key_levels", {})
    supports = sorted([float(x) for x in levels.get("support", [])], reverse=True)
    resistances = sorted([float(x) for x in levels.get("resistance", [])])
    ext = float(outlook_state.get("tp_structure_defaults", {}).get("runner_extension_dollars", 25.0))
    risk = max(abs(entry - sl), 5.0)
    min_tp1_cushion = max(risk * 1.25, 10.0)

    if direction == "BUY":
        candidates = [r for r in resistances if r >= entry + min_tp1_cushion]
        if not candidates:
            candidates = [r for r in resistances if r > entry]
        while len(candidates) < 3:
            last_lvl = candidates[-1] if candidates else entry + min_tp1_cushion
            candidates.append(round(last_lvl + 25.0, 2))
        auto_tp1, auto_tp2, auto_tp3 = candidates[0], candidates[1], candidates[2]
        auto_tp4 = round(max(auto_tp3 + ext, auto_tp3 + 15.0), 2)
    else:
        candidates = [s for s in supports if s <= entry - min_tp1_cushion]
        if not candidates:
            candidates = [s for s in supports if s < entry]
        while len(candidates) < 3:
            last_lvl = candidates[-1] if candidates else entry - min_tp1_cushion
            candidates.append(round(max(last_lvl - 25.0, 1.0), 2))
        auto_tp1, auto_tp2, auto_tp3 = candidates[0], candidates[1], candidates[2]
        auto_tp4 = round(max(min(auto_tp3 - ext, auto_tp3 - 15.0), 1.0), 2)

    return (
        float(tp1 if tp1 is not None else auto_tp1),
        float(tp2 if tp2 is not None else auto_tp2),
        float(tp3 if tp3 is not None else auto_tp3),
        float(tp4 if tp4 is not None else auto_tp4),
    )


def build_market_snapshot(
    price: float,
    outlook_state: Dict[str, Any],
    now_gmt: Optional[datetime] = None,
    adx_1h: float = 20.0,
    source: str = "manual",
) -> MarketSnapshot:
    now_dt = (now_gmt or datetime.now(timezone.utc)).astimezone(timezone.utc)
    zone_state, nearest_sup, nearest_res = classify_price_zone(price, outlook_state)
    news_status, news_detail = check_news_window(now_dt, outlook_state)
    holidays = list_holidays_for_date(now_dt.strftime("%Y-%m-%d"), outlook_state)

    if adx_1h >= 25.0 or zone_state in ("BREAKOUT_ABOVE", "BREAKDOWN_BELOW"):
        rec_engine: EngineName = "APEX_RUNNER"
    else:
        rec_engine = "XHOOK"

    clean_note = sanitize_commentary(str(outlook_state.get("macro_note", "")).strip())

    return MarketSnapshot(
        symbol="XAUUSD",
        price=price,
        zone_state=zone_state,
        nearest_support=nearest_sup,
        nearest_resistance=nearest_res,
        recommended_engine=rec_engine,
        bias=str(outlook_state.get("bias", "both")).upper(),
        news_status=news_status,
        news_detail=news_detail,
        holidays=holidays,
        macro_note=clean_note,
        timestamp_gmt=now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        source=source,
    )


def format_outlook_message(snap: MarketSnapshot) -> str:
    sup_txt = f"{snap.nearest_support:,.2f}" if snap.nearest_support is not None else "key support"
    res_txt = f"{snap.nearest_resistance:,.2f}" if snap.nearest_resistance is not None else "upper resistance"
    clean_note = sanitize_commentary(snap.macro_note)
    clean_detail = sanitize_commentary(snap.news_detail)

    if snap.zone_state == "AT_SUPPORT":
        structure_line = f"Gold is holding near support around {sup_txt} (spot {snap.price:,.2f}), with buyers testing reactions while overhead resistance sits near {res_txt}."
    elif snap.zone_state == "AT_RESISTANCE":
        structure_line = f"Gold is testing resistance around {res_txt} (spot {snap.price:,.2f}) after moving up from support near {sup_txt}."
    elif snap.zone_state == "BREAKOUT_ABOVE":
        structure_line = f"Gold is pushing above {res_txt} (spot {snap.price:,.2f}), watching continuation and pullbacks toward prior structure."
    elif snap.zone_state == "BREAKDOWN_BELOW":
        structure_line = f"Gold is trading below {sup_txt} (spot {snap.price:,.2f}) with sellers pressing lower levels."
    else:
        structure_line = f"Gold is moving between support near {sup_txt} and resistance near {res_txt} (spot {snap.price:,.2f})."

    if clean_note:
        structure_line = f"{structure_line} {clean_note}"

    if snap.news_status == "BLACKOUT":
        guidance_line = f"High-impact window active ({clean_detail}). Stand aside and avoid new entries until the release settles."
    elif snap.news_status == "POST_NEWS_REENTRY":
        guidance_line = f"Post-release settling phase ({clean_detail}). Wait for spreads and candle structure to confirm before acting."
    else:
        guidance_line = "We are monitoring price action closely for a high-probability entry. Stay patient and wait for confirmation before executing."

    lines = [
        "📊 GOLD OUTLOOK – XAUUSD",
        "",
        structure_line,
        "",
        guidance_line,
        "",
        "⚠️ Protect your capital and stay disciplined.",
    ]

    if snap.holidays:
        clean_hol = "; ".join(sanitize_commentary(h) for h in snap.holidays)
        lines.extend(["", f"🗓️ {clean_hol}"])

    return "\n".join(lines)


def should_attach_snapshot(
    snapshot: MarketSnapshot, force: bool = False
) -> bool:
    if force:
        return True
    if snapshot.news_status in ("BLACKOUT", "POST_NEWS_REENTRY"):
        return True
    if snapshot.holidays:
        return True
    if snapshot.zone_state in ("AT_SUPPORT", "AT_RESISTANCE", "BREAKOUT_ABOVE", "BREAKDOWN_BELOW"):
        return True
    return False
