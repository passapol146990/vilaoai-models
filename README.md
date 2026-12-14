# vilaoai-models

Terminal browser for the [vilao.ai](https://vilao.ai/models) model marketplace.
No API key, no dependencies, Python 3.10+.

It fetches the live listing every time it starts, writes it to
`data/vilao_models.json`, then shows a menu.

## Run

```bash
python main.py
```

```
1  Free models
2  Low price (expensive -> cheap)
3  Cheap + reliable (success > 90%)
u  update 9router combo (vilaoai-free)
t  change type filter
r  refresh from API
q  quit
```

Inside a list: `s` flips the price order, `m` returns to the menu, Enter reprints.

## Direct commands

```bash
python main.py --free               # free models
python main.py --cheap              # all priced models, expensive -> cheap
python main.py --best               # success rate > 90%, cheapest first
python main.py --type image         # text | image | video | embedding | tts | transcribe
python main.py --limit 0            # print every row
python main.py --refresh            # only rebuild the JSON cache, then exit
python main.py --sync               # fetch free models and update 9router combo
python main.py --sync --min-ok 90   # sync only free models with success rate >= 90%
```

9router sync options: `--router-url` (default `http://localhost:20128`), `--combo` (default `vilaoai-free`), `--password` (or env `NINE_ROUTER_PASSWORD`).

## Data source

```
GET https://vilao.ai/api/v1/llm/marketplace/models?page=N&limit=100&with_svg=false
```

Public, no auth. `limit` is capped server-side at 100, so the script paginates
(12 pages for ~1190 listings, ~2s with 5 parallel requests).

Price fields are raw integers. Multiply by `0.00004` for USD:

| raw | USD |
|---|---|
| `price_per_input_token: 2000` | `$0.08 / 1M` |
| `min_price_per_request: 14` | `$0.00056` |

Verified against the rendered prices on the site.

`pricing_mode` in the payload is **not** trustworthy (some rows claim
`"request"` while carrying token prices), so the mode is derived from which
price fields are actually populated. Promo prices override list prices when a
promotion is active.

## Files

| file | role |
|---|---|
| `main.py` | CLI, menu, table rendering |
| `vilao_api.py` | fetch + normalize + JSON cache |
| `data/vilao_models.json` | generated snapshot, rewritten on every run |

## Note

The marketplace is multi-seller: the same model name can appear many times
from different sellers at different prices and success rates. That is why the
listing shows `seller` and `call_name` (`prefix/model_id`) side by side.
