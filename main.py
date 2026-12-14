"""Vilao.ai model browser — terminal CLI.

Fetches the live marketplace listing on every start, saves it to
data/vilao_models.json, then shows a menu:

    1) Free models
    2) Low price (listed high -> low, press s to flip)
    3) Cheap + reliable (success rate > 90%, cheapest first)

Usage:
    python main.py                 # interactive menu (fetches on start)
    python main.py --free          # straight to the free list
    python main.py --cheap         # straight to the price list
    python main.py --best          # straight to cheap+reliable list
    python main.py --type image    # restrict the fetch to one model type
    python main.py --refresh       # rebuild the JSON cache and exit
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import sys
from pathlib import Path

from nine_router import DEFAULT_COMBO_NAME, DEFAULT_ROUTER_URL, NineRouterError, sync_free_combo
from vilao_api import DATA_FILE, fetch_models, save_json

RELIABLE_MIN = 90.0
MIN_REQUESTS = 100  # ignore listings with almost no traffic


# ---------------------------------------------------------------- formatting
class C:
    on = sys.stdout.isatty()

    @staticmethod
    def _wrap(code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if C.on else text

    @staticmethod
    def dim(t: str) -> str:
        return C._wrap("2", t)

    @staticmethod
    def bold(t: str) -> str:
        return C._wrap("1", t)

    @staticmethod
    def green(t: str) -> str:
        return C._wrap("32", t)

    @staticmethod
    def yellow(t: str) -> str:
        return C._wrap("33", t)

    @staticmethod
    def cyan(t: str) -> str:
        return C._wrap("36", t)

    @staticmethod
    def red(t: str) -> str:
        return C._wrap("31", t)


def usd(value: float | None) -> str:
    """Compact USD formatting for per-token prices."""
    if value is None:
        return "-"
    if value == 0:
        return "free"
    if value < 0.0001:
        return f"${value:.7f}".rstrip("0")
    if value < 0.01:
        return f"${value:.6f}".rstrip("0").rstrip(".")
    if value < 1:
        return f"${value:.4f}".rstrip("0").rstrip(".")
    return f"${value:.2f}"


def pct(value: float | None) -> str:
    if value is None:
        return "  -  "
    text = f"{value:5.1f}%"
    if value >= 95:
        return C.green(text)
    if value >= 90:
        return C.yellow(text)
    return C.red(text)


def fit(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def ctx_label(ctx: int | None) -> str:
    if not ctx:
        return "-"
    if ctx >= 1_000_000:
        return f"{ctx / 1_000_000:g}M"
    if ctx >= 1000:
        return f"{ctx // 1000}K"
    return str(ctx)


def header(cols: int) -> None:
    print(C.dim("-" * cols))
    print(
        C.bold(
            f"{'#':>4}  {'MODEL (call name)':<42}{'TYPE':<10}"
            f"{'IN/1M':>10}{'OUT/1M':>10}{'OK%':>7}{'LAT':>8}{'CTX':>7}  SELLER"
        )
    )
    print(C.dim("-" * cols))


def render(models: list[dict], limit: int | None = None, note: str | None = None) -> None:
    rows = models[:limit] if limit else models
    cols = min(shutil.get_terminal_size((120, 24)).columns, 150)
    if note:
        print(C.dim(note))
    header(cols)

    for i, m in enumerate(rows, 1):
        if m["mode"] == "token":
            pin, pout = usd(m["price_in"]), usd(m["price_out"])
        elif m["mode"] == "request":
            pin, pout = usd(m["price_req"]) + "/req", "-"
        else:
            pin, pout = "free", "free"

        if m["is_free"]:
            pin = C.green(pin)
        lat = f"{m['latency_ms'] / 1000:.1f}s" if m["latency_ms"] else "-"
        seller = m["seller"] or m["provider"] or "-"
        if m["promo"]:
            seller += C.yellow(f" [{m['promo']}]")

        print(
            f"{i:>4}  {fit(m['call_name'], 42):<42}"
            f"{fit(m['type'] or '-', 9):<10}"
            f"{pin:>10}{pout:>10}{pct(m['success_rate']):>7}{lat:>8}"
            f"{ctx_label(m['ctx']):>7}  {seller}"
        )

    print(C.dim("-" * cols))
    print(C.dim(f"showing {len(rows)} of {len(models)}"))
    if any(m["mode"] == "request" for m in rows):
        print(C.dim("per-request models show their flat request price in the IN/1M column"))
    if any(m["mode"] == "token" for m in rows):
        print(C.dim("order = input + output price per 1M tokens (promo prices applied)"))


# ---------------------------------------------------------------- selections
def free_models(models: list[dict], reverse: bool = False) -> list[dict]:
    """Free listings; token-priced ones first, then free per-request ones."""
    rows = [m for m in models if m["is_free"]]
    token = sorted((m for m in rows if m["mode"] != "request"), key=lambda m: -(m["success_rate"] or 0))
    per_req = sorted((m for m in rows if m["mode"] == "request"), key=lambda m: -(m["success_rate"] or 0))
    return (token + per_req)[::-1] if reverse else token + per_req


def cheap_models(models: list[dict], reverse: bool = True) -> list[dict]:
    """Priced models, token-priced first, then per-request ones."""
    rows = [m for m in models if not m["is_free"]]
    token = sorted((m for m in rows if m["mode"] == "token"), key=lambda m: m["price_sum"], reverse=reverse)
    per_req = sorted((m for m in rows if m["mode"] == "request"), key=lambda m: m["price_sum"], reverse=reverse)
    return token + per_req


def best_models(models: list[dict], reverse: bool = False) -> list[dict]:
    """Cheap and reliable: success rate > 90% with real traffic volume."""
    rows = [
        m
        for m in models
        if not m["is_free"]
        and (m["success_rate"] or 0) > RELIABLE_MIN
        and m["requests"] >= MIN_REQUESTS
    ]
    token = sorted((m for m in rows if m["mode"] == "token"), key=lambda m: m["price_sum"], reverse=reverse)
    per_req = sorted((m for m in rows if m["mode"] == "request"), key=lambda m: m["price_sum"], reverse=reverse)
    return token + per_req


VIEWS = {
    "1": ("Free models", free_models, False),
    "2": ("Low price", cheap_models, True),
    "3": (f"Cheap + reliable (success > {RELIABLE_MIN:.0f}%)", best_models, False),
}


def _rows_for(view_key: str, models: list[dict], reverse: bool) -> list[dict]:
    _, selector, _ = VIEWS[view_key]
    return selector(models, reverse=reverse)


def show(view_key: str, models: list[dict], limit: int | None) -> None:
    title, _, default_reverse = VIEWS[view_key]
    rows = _rows_for(view_key, models, default_reverse)
    print()
    print(C.cyan(C.bold(f"== {title} ==")))
    if not rows:
        print(C.dim("nothing matched"))
        return
    render(rows, limit)


def interactive(view_key: str, models: list[dict], limit: int | None) -> None:
    """Show a view; 's' flips the price order, 'm' returns to the menu."""
    title, _, reverse = VIEWS[view_key]
    flippable = view_key in ("2", "3")
    while True:
        rows = _rows_for(view_key, models, reverse)
        print()
        head = C.cyan(C.bold(f"== {title} =="))
        if flippable:
            head += " " + C.dim(f"({'expensive->cheap' if reverse else 'cheap->expensive'})")
        print(head)
        render(rows, limit)
        hint = "s = flip order   m = back to menu   Enter = reprint"
        print(C.dim(hint if flippable else "m = back to menu   Enter = reprint"))
        ans = input("> ").strip().lower()
        if ans in ("m", "q", "quit", "exit"):
            return
        if ans == "s" and flippable:
            reverse = not reverse


# ---------------------------------------------------------------- entrypoint
def load_cached() -> tuple[list[dict], dict] | None:
    if not DATA_FILE.exists():
        return None
    try:
        payload = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        return payload["models"], payload["meta"]
    except (KeyError, ValueError, OSError):
        return None


def _prompt_password() -> str:
    if sys.stdin.isatty():
        return getpass.getpass("9router password> ")
    return input("9router password> ").strip()


def run_sync(
    models: list[dict],
    password: str | None,
    router_url: str,
    combo_name: str,
    min_ok: float,
) -> bool:
    pw = password or os.environ.get("NINE_ROUTER_PASSWORD") or _prompt_password()
    try:
        res = sync_free_combo(
            models,
            password=pw,
            base_url=router_url,
            combo_name=combo_name,
            min_success_rate=min_ok,
        )
    except NineRouterError as exc:
        print(C.red(f"sync failed: {exc}"))
        return False

    combo = res["combo"]
    print(
        C.green(f"{res['action']} combo '{combo['name']}' ({res['count']} models)")
        + C.dim(f" [node={res['node_prefix']}, id={combo['id']}]")
    )
    for idx, entry in enumerate(combo.get("models") or [], 1):
        print(f"  {idx:>2}. {entry}")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="Browse Vilao.ai marketplace models")
    ap.add_argument("--free", action="store_true", help="show free models")
    ap.add_argument("--cheap", action="store_true", help="show models by price")
    ap.add_argument("--best", action="store_true", help="show cheap + reliable models")
    ap.add_argument("--type", default=None, help="text|image|video|embedding|tts|transcribe")
    ap.add_argument("--limit", type=int, default=40, help="rows to print (0 = all)")
    ap.add_argument("--refresh", action="store_true", help="only refresh the JSON cache")
    ap.add_argument("--sync", action="store_true", help="sync free models into 9router combo")
    ap.add_argument("--router-url", default=DEFAULT_ROUTER_URL, help="9router base URL")
    ap.add_argument("--password", default=None, help="9router login password (or env NINE_ROUTER_PASSWORD)")
    ap.add_argument("--combo", default=DEFAULT_COMBO_NAME, help="9router combo name to update")
    ap.add_argument("--min-ok", type=float, default=0.0, help="min success rate %% when syncing (default: 0)")
    args = ap.parse_args()

    print(C.dim("fetching live model list from vilao.ai ..."))
    try:
        models, meta = fetch_models(args.type)
        path = save_json(DATA_FILE, models, meta)
        print(C.green(f"got {meta['count']} models in {meta['elapsed_s']}s") + C.dim(f" -> {path}"))
    except Exception as exc:  # network error, API change, bad JSON
        print(C.red(f"fetch failed: {exc}"))
        cached = load_cached()
        if not cached:
            return 1
        models, meta = cached
        print(C.dim(f"using cached data from {DATA_FILE} ({meta.get('fetched_at')})"))

    limit = None if args.limit == 0 else args.limit

    if args.sync:
        return 0 if run_sync(models, args.password, args.router_url, args.combo, args.min_ok) else 1

    if args.refresh:
        return 0

    if args.free or args.cheap or args.best:
        key = "1" if args.free else "2" if args.cheap else "3"
        show(key, models, limit)
        return 0

    while True:
        print()
        print(C.bold(f"Vilao models ({meta['count']} listings, type={meta['type_filter'] or 'all'})"))
        print(f"  {C.cyan('1')}  Free models")
        print(f"  {C.cyan('2')}  Low price (expensive -> cheap)")
        print(f"  {C.cyan('3')}  Cheap + reliable (success > {RELIABLE_MIN:.0f}%)")
        print(f"  {C.cyan('u')}  update 9router combo ({args.combo})")
        print(f"  {C.cyan('t')}  change type filter")
        print(f"  {C.cyan('r')}  refresh from API")
        print(f"  {C.cyan('q')}  quit")
        ans = input("> ").strip().lower()

        if ans in ("q", "quit", "exit"):
            return 0
        if ans == "u":
            run_sync(models, args.password, args.router_url, args.combo, args.min_ok)
            continue
        if ans == "r":
            print(C.dim("refreshing ..."))
            try:
                models, meta = fetch_models(meta["type_filter"])
                save_json(DATA_FILE, models, meta)
                print(C.green(f"got {meta['count']} models"))
            except Exception as exc:
                print(C.red(f"refresh failed: {exc}"))
            continue
        if ans == "t":
            print(C.dim("types: text image video embedding tts transcribe  (empty = all)"))
            chosen = input("type> ").strip().lower() or None
            try:
                models, meta = fetch_models(chosen)
                save_json(DATA_FILE, models, meta)
                print(C.green(f"got {meta['count']} models (type={chosen or 'all'})"))
            except Exception as exc:
                print(C.red(f"fetch failed: {exc}"))
            continue
        if ans in VIEWS:
            interactive(ans, models, limit)
            continue
        print(C.dim("unknown choice"))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (KeyboardInterrupt, EOFError):
        print()
        raise SystemExit(130)
