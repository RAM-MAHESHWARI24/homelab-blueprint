# How deal-watch works, and how the Cashify provider was built

This page explains the design, records how the Cashify provider was worked out, and shows how to add another shop. For installing and creating watches, see the [README](../README.md).

## Contents

- [Design](#design)
- [How the Cashify provider was built](#how-the-cashify-provider-was-built)
- [Adding a shop](#adding-a-shop)
- [Rules for providers](#rules-for-providers)

---

## Design

### The pieces

| Piece | Job |
| :--- | :--- |
| `deal_watch.py` | Loads the settings and every watch file, runs each check, compares with the saved state, sends ntfy alerts, keeps the history CSV. Knows nothing about any shop. |
| `providers/<shop>.py` | Talks to one shop and returns plain dictionaries: listings and variants. Knows nothing about state or alerts. |
| `watches/*.json` | One product each: which shop, how to find its listings, which variants matter, the pincode, which alerts to send. |
| `state/<watch>.json` | What the last successful check saw, per variant. |

Keeping shops behind a small contract (two required functions, see [providers/\_\_init\_\_.py](../providers/__init__.py)) means the alert logic is written and tested once, with a fake shop, and a new shop is one file.

### One check, step by step

1. **Discover listings**, at most once per `discovery_interval_minutes` (default hourly). The provider searches the shop and keeps results whose name matches `match_name_regex`, plus the `seed_listings`. A listing seen for the first time sends a single "New listing" alert, not one per variant.
2. **Read variants** of every known listing: grade, configuration, price, member price, MRP and stock count. `variant_filter` drops variants you do not care about.
3. **Delivery check** for variants in stock: the provider asks the shop whether it delivers to the watch's pincode, and the answer (for example "Delivery by Thu, 24 Dec") goes into the alert.
4. **Compare** each variant with the saved state:
   - stock 0 → more than 0: **in stock** (priority 5),
   - more than 0 → 0: **sold out**,
   - price changed: **price drop** (alert), or **price up** (alert only while in stock),
   - unknown variant: **new variant**; a variant that disappears is marked `removed` in history.
5. **Summaries:** the first run sends "Watching: …" with every price, so you know the watch works. After that, one summary a day after `daily_summary_hour`.
6. **Save** the state atomically (write a temporary file, then rename) and append changes to the history CSV.

### Failure handling

A check that throws (network down, shop changed its API, a broken watch file) does not crash the run or affect other watches. It increments a per-watch failure counter. When the counter reaches `alert_after_failures` (6, about an hour at 10-minute checks), one "Watch failing" alert is sent with the last error. The next successful check sends one "Watch recovered" alert. The delivery check is treated as a bonus: if only it fails, the in-stock alert still goes out, without a delivery date.

### Being a polite client

- Runs every 10 minutes, with a random start delay (`startup_jitter_seconds`) so requests do not land exactly on the minute.
- About one request per listing per run, plus a few searches once an hour, with `polite_delay_seconds` between requests.
- `flock` in the cron line prevents overlapping runs if a check is slow.
- A browser-like user agent, a 25-second timeout and two retries with back-off.

### Why ntfy, and why the Control Hub's topic

ntfy needs no account: a phone subscribes to a topic name and anything published to it arrives as a push notification, with priority levels the phone can map to sounds. On a blueprint server, the Control Hub already keeps an ntfy topic for its own alerts (Control Hub → Alerts). deal-watch reads the server, topic and token from that file at run time (`ntfy_from_alerts_json`), so there is one place to set up notifications and no secret is copied into another file.

### Why cron and not a daemon

A check takes a few seconds every 10 minutes. A cron job uses no memory in between, survives reboots without a unit file, and shows up in the Control Hub's cron view automatically. State lives on the system disk, so the checks never spin up a sleeping data drive.

---

## How the Cashify provider was built

This is the method that found Cashify's data, recorded so the same approach can be used for another shop.

### 1. Look at the page itself

Fetching the product page with `curl` returned about 1 MB of HTML. It contained a schema.org `ProductGroup` block (`<script type="application/ld+json">`) listing variants with prices and `OutOfStock`/`InStock`. That was a start, but it showed only 7 variants where the shop had 8, had no stock counts, and nothing about delivery.

The page is a Next.js app (`self.__next_f.push(...)` payloads), so the real data comes from JSON calls the browser makes after loading.

### 2. Watch the browser's network requests

The delivery check ("Check Delivery", enter a PIN code) loads its code on demand, so it is not in the initial JavaScript. Driving a real browser with Playwright, typing a pincode and recording every request to `cashify.in/api` revealed the endpoints:

```python
page.on("response", record)                    # keep method, URL, body, response
page.goto(product_url, wait_until="networkidle")
page.locator("input[placeholder^='Postal code']").fill("110001")
page.get_by_text("Check", exact=True).click()
```

The same can be done by hand: open the browser's developer tools, **Network** tab, filter on `Fetch/XHR`, and use the page.

| Request | What it returns |
| :--- | :--- |
| `POST /api/omni01/v1/product/detail/<product id>` with `{"i_b_inv": true, "slug": "<page path>"}` | The listing and every variant in `vns`: `grd` (grade), `strg` (RAM / storage), `sp` (sale price), `mp` (member price), `mrp`, `inv` (stock count), `v_id` (variant id) |
| `GET /api/omni01/v1/tat/<pincode>?vid=<variant id>` | `{"st": true, "m": "Delivery by Thu, 24 Dec'26 by 10:00 PM"}` |
| `POST /api/omni01/product/catalogue/tsk/list/search/results` with `{"qry": "...", "ps": 50, "os": <page>}` | Search results: `product_name`, `slug`, `product_discovery_id` (the id the detail call needs), `availability`, `sale_price` |

### 3. Check what the requests really need

The browser sent an `x-authorization: Bearer …` header with an anonymous token. Repeating each request with plain `curl` and **no** token returned the same data, so the provider sends only a user agent and JSON. That keeps it to the standard library and avoids token handling that could break.

### 4. Find every listing of the model

On the website, searching `thinkpad t14` showed the in-stock models first, and the sold-out T14 Gen 2 AMD was easy to miss. Calling the search API directly with several phrasings turned up **three** separate listings of the same laptop, and showed that no single specific phrasing finds them all (`thinkpad t14 gen 2` misses the first, `thinkpad t14 gen2a` finds only the first; `thinkpad t14 amd` happens to find all three):

| Product id | Name on Cashify |
| :--- | :--- |
| 122334 | T14 GEN2A (Amd Ryzen5 Pro 5000U Series 14 Inch) |
| 122529 | T14 AMD GEN 2 (Amd Ryzen5 Pro 5000U Series 14 Inch) |
| 123565 | T14 Gen 2a (Amd Ryzen5 Pro 5000U Series 14 Inch) |

So a watch finds listings by several searches plus a name pattern that describes the model (T14, not T14s, with a Ryzen Pro 5000-series CPU) rather than one spelling. Together the three listings had 15 variants across four grades and two storage sizes.

### 5. Verify before trusting it

Before relying on alerts, the runner was tested with simulated changes: a variant coming back in stock, one selling out, price drops and rises, a new listing appearing, an hour of failures and the recovery. Those scenarios are now the offline tests in [tests/test_deal_watch.py](../tests/test_deal_watch.py).

---

## Adding a shop

1. **Find the data** the way described above: page source first (look for `application/ld+json` or an embedded JSON state), then the browser's Network tab while you search, open a product, and check delivery. Note the requests for search, product detail and delivery, and which fields hold the name, variants, price and stock.
2. **Check what is required:** repeat each request with `curl` and as few headers as possible. Prefer endpoints that work without a login.
3. **Create `providers/<shop>.py`** with:

   ```python
   def discover(watch, http):          # -> list of listings
       ...
       return [{"id": "...", "name": "...", "url": "https://...", "extra": {...}}]

   def variants(watch, listing, http): # -> list of variants
       return [{"id": "...", "listing_id": listing["id"], "listing_name": listing["name"],
                "label": "Good · 8 GB / 256 GB", "grade": "Good", "config": "8 GB / 256 GB",
                "price": 19999, "member_price": None, "mrp": 29999, "stock": 3,
                "url": "https://..."}]

   def delivery(watch, variant, http): # optional -> (True, "Delivery by Fri") or None
       ...
   ```

   Use `http.json(url, body=None)` for every request (it sets the user agent, timeout and retries) and `time.sleep(http.polite_delay)` between pages. `stock` must be an integer (0 for out of stock); when a shop only says in or out of stock, use 1 or 0. Optionally add `scaffold(url, http, name, pincode)` so `deal_watch.py new <shop> <url>` works.
4. **Write a watch** with `"provider": "<shop>"` and test with `run --dry-run`.
5. **Add tests** for any parsing in the provider (URL parsing, field mapping) to `tests/`, without network access, and run `bash ci.sh`.

## Rules for providers

- Standard library only, explicit timeouts, no logins or stored credentials.
- Never raise for a single odd variant: skip it. Raise for "the shop answered with something unexpected" so the watch reports failing instead of silently showing nothing.
- Keep requests few: one search per query per discovery, one detail request per listing per check.
- Personal use: alerts for yourself, at the default pace.
