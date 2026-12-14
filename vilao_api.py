"""Vilao.ai marketplace model fetcher (stdlib only).

Endpoint used by the public /models page:
    GET https://vilao.ai/api/v1/llm/marketplace/models?page=N&limit=100&with_svg=false

Raw prices in the payload are integer-ish "micro units". Multiplying by
0.00004 gives USD, e.g. price_per_input_token=2000 -> $0.08 / 1M tokens,
min_price_per_request=14 -> $0.00056. Verified against the rendered page.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

API_URL = "https://vilao.ai/api/v1/llm/marketplace/models"
PRICE_UNIT = 0.00004  # raw -> USD
PAGE_LIMIT = 100  # server caps at 100 regardless of a larger limit

DATA_FILE = Path(__file__).with_name("data") / "vilao_models.json"

MODEL_TYPES = ("text", "image", "video", "embedding", "tts", "transcribe")


def _get_json(url: str, timeout: int = 30) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (compatible; vilao-models-cli/1.0)",
            "Referer": "https://vilao.ai/models",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_page(page: int, model_type: str | None = None) -> dict:
    url = f"{API_URL}?page={page}&limit={PAGE_LIMIT}&with_svg=false"
    if model_type:
        url += f"&type={model_type}"
    return _get_json(url)


def fetch_all(model_type: str | None = None, workers: int = 5) -> list[dict]:
    """Fetch every page of the marketplace listing."""
    first = fetch_page(1, model_type)
    total = int(first.get("total") or 0)
    pages = max(1, -(-total // PAGE_LIMIT))  # ceil

    rows: list[dict] = list(first.get("data") or [])
    if pages > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(fetch_page, p, model_type) for p in range(2, pages + 1)]
            for fut in futures:
                try:
                    rows.extend(fut.result().get("data") or [])
                except (urllib.error.URLError, TimeoutError, ValueError):
                    continue  # a lost page must not kill the whole run
    return rows


def _money(raw) -> float | None:
    if raw is None:
        return None
    try:
        return float(raw) * PRICE_UNIT
    except (TypeError, ValueError):
        return None


def _pick(*values):
    """First value that is not None (0 is a legitimate price)."""
    for v in values:
        if v is not None:
            return v
    return None


def normalize(raw: dict) -> dict:
    """Flatten one API row into the fields the CLI shows.

    `pricing_mode` in the payload is unreliable (some rows say "request" while
    carrying token prices), so the mode is derived from which price fields are
    actually populated.
    """
    promo = raw.get("promo") or {}
    promo_active = bool(promo.get("promotion_id"))

    list_in = _money(raw.get("price_per_input_token"))
    list_out = _money(raw.get("price_per_output_token"))
    list_req = _money(raw.get("price_per_request"))

    token_priced = list_in is not None or list_out is not None
    request_priced = list_req is not None

    if promo_active:
        # A promo that zeroes the token prices but still charges per request is
        # a request-priced promo, not a free model.
        p_in = _money(promo.get("promo_input_price"))
        p_out = _money(promo.get("promo_output_price"))
        p_req = _money(promo.get("promo_request_price"))
        promo_tokens = p_in is not None or p_out is not None
        promo_zero = (p_in in (0.0, None)) and (p_out in (0.0, None))
        if promo_tokens and promo_zero and p_req:
            token_priced = False
            request_priced = True
            list_req = p_req
        elif promo_tokens:
            list_in = _pick(p_in, list_in)
            list_out = _pick(p_out, list_out)
            request_priced = False if token_priced else request_priced
        elif p_req is not None:
            list_req = p_req
            request_priced = True
            token_priced = False

    if token_priced:
        mode = "token"
        price_in, price_out, price_req = list_in, list_out, None
    elif request_priced:
        mode = "request"
        price_in, price_out, price_req = None, None, list_req
    else:
        mode = "free"  # listed on the site with no price at all
        price_in = price_out = price_req = None

    if mode == "token":
        is_free = (price_in or 0) == 0 and (price_out or 0) == 0
    elif mode == "request":
        is_free = (price_req or 0) == 0
    else:
        is_free = True

    if mode == "token":
        price_sum = (price_in or 0) + (price_out or 0)
    else:
        price_sum = price_req or 0.0

    requests = int(raw.get("total_requests") or 0)
    raw_rate = raw.get("success_rate")
    success_rate = float(raw_rate) if raw_rate is not None else None

    return {
        "name": raw.get("display_name") or raw.get("model_id") or "?",
        "model_id": raw.get("model_id"),
        "prefix": raw.get("provider_prefix"),
        "seller": raw.get("seller_name"),
        "provider": raw.get("provider_name"),
        "type": raw.get("type"),
        "mode": mode,
        "price_in": price_in,
        "price_out": price_out,
        "price_req": price_req,
        "list_in": _money(raw.get("price_per_input_token")),
        "list_out": _money(raw.get("price_per_output_token")),
        "price_sum": price_sum,
        "is_free": is_free,
        "promo": promo.get("name") if promo_active else None,
        "percent_off": promo.get("percent_off") if promo_active else None,
        "ctx": raw.get("max_context_length"),
        "requests": requests,
        "success_rate": success_rate,
        "latency_ms": raw.get("avg_latency_ms"),
        "tps": raw.get("avg_tps"),
        "rating": raw.get("avg_rating"),
        "rating_count": raw.get("rating_count"),
        "verified": bool(raw.get("provider_verified")),
        "tools": bool((raw.get("options") or {}).get("supports_tools")),
        "vision": bool((raw.get("options") or {}).get("supports_vision")),
        "call_name": f"{raw.get('provider_prefix')}/{raw.get('model_id')}",
    }


def fetch_models(model_type: str | None = None) -> tuple[list[dict], dict]:
    """Fetch + normalize everything. Returns (models, meta)."""
    started = time.time()
    rows = fetch_all(model_type)
    seen: set[tuple] = set()
    models: list[dict] = []
    for row in rows:
        key = (row.get("provider_prefix"), row.get("model_id"))
        if key in seen:
            continue
        seen.add(key)
        models.append(normalize(row))
    models.sort(key=lambda m: (m["mode"] != "token", m["price_sum"], -(m["success_rate"] or 0)))
    meta = {
        "source": API_URL,
        "fetched_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "type_filter": model_type,
        "count": len(models),
        "elapsed_s": round(time.time() - started, 2),
        "price_unit": PRICE_UNIT,
    }
    return models, meta


def save_json(path: Path, models: list[dict], meta: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"meta": meta, "models": models}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path
