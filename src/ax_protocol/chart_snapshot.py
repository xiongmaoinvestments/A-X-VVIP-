from __future__ import annotations

import os
from pathlib import Path
from typing import Optional
import requests


def fetch_tradingview_chart(
    output_path: str = "/tmp/xauusd_chart.png",
    symbol: str = "OANDA:XAUUSD",
    interval: str = "1H",
    width: int = 800,
    height: int = 600,
    api_key: Optional[str] = None,
) -> Optional[str]:
    key = api_key or os.getenv("CHART_IMG_API_KEY", "").strip()
    if not key:
        return None

    url = "https://api.chart-img.com/v1/tradingview/advanced-chart"
    params = {
        "symbol": symbol,
        "interval": interval,
        "width": width,
        "height": height,
    }
    headers = {
        "Authorization": f"Bearer {key}",
    }

    try:
        resp = requests.get(url, params=params, headers=headers, timeout=25)
        resp.raise_for_status()
        content_type = resp.headers.get("Content-Type", "")
        if "image" not in content_type and not resp.content.startswith(b"\x89PNG"):
            return None

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(resp.content)
        return str(out)
    except Exception:
        return None
