# deal-watch 🛒

Stock and price alerts for products you want to buy, sent to your phone through [ntfy](https://ntfy.sh).

You describe a product once in a small **watch file**. The server then checks it every 10 minutes and tells you when:

- any variant comes **in stock** (urgent alert, with the price and the delivery date to your pincode),
- a **new listing** of the same product appears (shops often list one model under several pages),
- a price **drops** (or rises while it is in stock),
- something **sells out**,
- and once a day, a **summary** of every variant's price and stock.

Every variant is tracked separately: on Cashify that means each **grade** (Best Value, Fair, Good, Superb) times each **RAM/storage** option.

It is part of the [Homelab Blueprint](https://github.com/RAM-MAHESHWARI24/homelab-blueprint), and also runs on its own on any Linux machine with Python 3.10+. Standard library only: nothing to `pip install`.

**Shops supported:** [Cashify](https://www.cashify.in) (`cashify`). Adding a shop means adding one file; see [How it works](docs/HOW_IT_WORKS.md#adding-a-shop).

---

## Contents

- [How it works](#how-it-works)
- [Folder layout](#folder-layout)
- [Install](#install)
- [Create your own watch](#create-your-own-watch)
- [Watch file reference](#watch-file-reference)
- [Notifications](#notifications)
- [Commands](#commands)
- [Where things live](#where-things-live)
- [Troubleshooting](#troubleshooting)
- [Development](#development)

---

## How it works

```
cron, every 10 min
   │
   ▼
deal_watch.py run ── for each file in watches/ ──┐
                                                 ▼
                       providers/<shop>.py   discover listings (hourly)
                                             read every variant: price, stock
                                             delivery check to your pincode
                                                 │
                     state/<watch>.json  ◄── compare with last run ──► ntfy alert
                     state/<watch>.history.csv   (every change is logged)
```

- **One watch = one product.** A watch can cover several listings (product pages) of the same product, and every variant of each.
- **Listings are found by search plus a name pattern**, not by one fixed id, because shops relist the same model under new pages and names. For the ThinkPad T14 Gen 2 AMD, Cashify has three pages: "T14 GEN2A", "T14 AMD GEN 2" and "T14 Gen 2a".
- **Polite by design:** about one request per listing per run, a 1.5-second pause between requests, a random start delay, and search at most once an hour.
- **Quiet when broken:** if a shop changes its site or the network is down, you get **one** "watch failing" alert after an hour of failures, then one "recovered" alert, instead of a message every 10 minutes.

The full story of how the Cashify provider was built (finding the shop's JSON API from the browser) is in [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md).

---

## Folder layout

```
apps/deal-watch/
├── deal_watch.py            # the runner and CLI (run, status, summary, test-notify, new)
├── providers/
│   ├── __init__.py          # the provider contract (what a shop plug-in must return)
│   └── cashify.py           # Cashify: search, variants, delivery-by-pincode
├── config.example.json      # settings: ntfy, folders, summary hour (copy to config.json)
├── examples/
│   └── cashify-thinkpad-t14-gen2-amd.json   # a complete watch to copy
├── watches/                 # YOUR watch files, one per product (git-ignored)
├── state/                   # last-seen prices and history (git-ignored, standalone only)
├── host/cron/deal-watch     # the cron schedule the blueprint installer renders
├── docs/HOW_IT_WORKS.md     # design, how the Cashify API was found, adding a shop
├── tests/                   # offline tests with a fake shop
├── install.sh               # standalone install
└── ci.sh                    # checks run by CI
```

---

## Install

### With the Homelab Blueprint

Tick **🛒 Deal watch** in the setup wizard (Power mode), or add `deal_watch` to `enabled_services` in a headless profile, and run the installer. It creates:

| Path | What |
| :--- | :--- |
| `/etc/homelab/deal-watch/config.json` | Settings (root-owned, readable by the `homelab` user) |
| `/etc/homelab/deal-watch/watches/` | Your watch files |
| `/var/lib/homelab/deal-watch/` | State, price history and log |
| `/etc/cron.d/deal-watch` | Runs every 10 minutes as `homelab` |

**ntfy comes from the Control Hub:** the config points `ntfy_from_alerts_json` at the Control Hub's alert settings, so alerts go to the topic you already set up under Control Hub → Alerts. To use a different topic, set `ntfy.topic` in the config (or `ntfy_topic` in one watch).

Everything lives on the system disk, so the checks never wake a spun-down data drive.

### On its own

```bash
git clone https://github.com/RAM-MAHESHWARI24/homelab-blueprint.git
cd homelab-blueprint/apps/deal-watch
./install.sh            # creates config.json, watches/ and state/
nano config.json        # set ntfy.topic (pick a long, hard-to-guess name)
python3 deal_watch.py test-notify
./install.sh --cron     # run every 10 minutes from your crontab
```

---

## Create your own watch

A watch is one JSON file in the watches folder. **The file name is the watch id** (lowercase letters, digits, `-`, `_`), for example `my-laptop.json`. On a blueprint install the folder is `/etc/homelab/deal-watch/watches/`, so prefix the commands below with `sudo` and pass `--config /etc/homelab/deal-watch/config.json`.

### Option 1: build it from a product link (quickest)

Open the product on the shop's website, copy the address, then:

```bash
python3 deal_watch.py new cashify 'https://www.cashify.in/buy-refurbished-laptops/…/234083?productId=122334' \
    --pincode 110001 --id my-laptop
python3 deal_watch.py run --dry-run --watch my-laptop
```

The dry run prints every variant it found and the alerts it *would* send, without sending or saving anything.

The generated watch matches that one product name. If the shop lists the same model under other names, widen `match_name_regex` and add more `search_queries` (see [Finding every listing](#finding-every-listing)).

### Option 2: copy the example

```bash
cp examples/cashify-thinkpad-t14-gen2-amd.json watches/my-laptop.json
nano watches/my-laptop.json     # set your pincode, adjust the name pattern
python3 deal_watch.py run --dry-run --watch my-laptop
```

### Turn it on

Nothing else to do: the next scheduled run (within 10 minutes) picks up every enabled file in the watches folder. The first run sends a **"Watching: …"** message with all current prices, so you know it works. To pause a watch, set `"enabled": false`; to remove it, delete the file.

### Finding every listing

Shops often list the same product several times with different names. To catch them all:

1. Search the shop's website with a few phrasings (`thinkpad t14 amd`, `thinkpad t14 ryzen`, `t14 gen 2`) and note every product name that is really your model.
2. Put those phrasings in `search_queries`.
3. Write `match_name_regex` so it matches all of those names and **nothing else**. Match on what defines the model, not on how it is spelled. For the T14 Gen 2 AMD, the example matches "T14 (not T14s) with a Ryzen Pro 5000-series CPU", or any spelling of "Gen 2 AMD".
4. Check with `run --dry-run`: the first line says how many listings it found.

Use more than one phrasing: on Cashify, `thinkpad t14 gen 2` misses the "GEN2A" listing and `thinkpad t14 gen2a` finds only that one. The website's search page also shows in-stock items first, so sold-out listings are easy to overlook there; the search deal-watch uses returns them too. Keep the product you started from in `seed_listings` so it is tracked even if no search returns it.

---

## Watch file reference

| Field | Required | Meaning |
| :--- | :--- | :--- |
| `name` | yes | Shown in every alert, for example `ThinkPad T14 Gen 2 AMD` |
| `provider` | yes | The shop: `cashify` |
| `enabled` | no | `false` pauses the watch (default `true`) |
| `pincode` | no | Delivery check for variants in stock (Cashify: 6-digit Indian PIN code) |
| `seed_listings` | no | Listings to always track, `{ "product id": "/product-slug" }` |
| `search_queries` | no | Searches used to find more listings (hourly) |
| `match_name_regex` | no | Case-insensitive pattern a listing's name must match to be tracked |
| `discovery_interval_minutes` | no | How often to search for new listings (default `60`) |
| `max_price` | no | Only send in-stock and price-drop alerts at or below this price |
| `variant_filter.grades` | no | Only track these grades, for example `["Good", "Superb"]` (default: all) |
| `variant_filter.config_regex` | no | Only track configurations that match, for example `"512 GB"` |
| `alerts.*` | no | Turn single alert types off: `in_stock`, `new_listing`, `new_variant`, `price_drop`, `price_rise_in_stock`, `sold_out`, `daily_summary` |
| `ntfy_topic` | no | Send this watch's alerts to a different topic |

Settings in `config.json`:

| Field | Default | Meaning |
| :--- | :--- | :--- |
| `watches_dir`, `state_dir` | `watches`, `state` | Folders, relative to `config.json` unless absolute |
| `ntfy.server`, `ntfy.topic`, `ntfy.token` | `https://ntfy.sh`, empty, empty | Where alerts go. A token is only needed for protected topics. |
| `ntfy_from_alerts_json` | empty | Read the ntfy server, topic and token from the Control Hub instead (used when `ntfy.topic` is empty) |
| `daily_summary_hour` | `9` | Hour (server time) after which the daily summary is sent |
| `alert_after_failures` | `6` | Failed checks in a row (about an hour) before one "watch failing" alert |
| `startup_jitter_seconds` | `30` | Random delay before each scheduled run, so requests do not hit on the minute |
| `http_timeout_seconds`, `polite_delay_seconds` | `25`, `1.5` | Request timeout and the pause between requests |

---

## Notifications

| Event | ntfy priority | Contents |
| :--- | :--- | :--- |
| Variant **in stock** | 🔴 5 (urgent) | Grade and configuration, price, member price, stock count, delivery date to your pincode, link to the variant |
| New listing found | 4 (high) | Product name, starting price, availability |
| Price drop | 4 if in stock, otherwise 3 | Old and new price, difference, stock |
| Price rise while in stock | 3 | Old and new price |
| New variant (out of stock) | 3 | Grade and configuration, price |
| Sold out | 2 (low) | Last price |
| Watch failing / recovered | 3 / 2 | Last error |
| Daily summary | 1 (min), or 3 if anything is in stock | Every variant: price and stock, cheapest first |

Tap a notification to open the product page. In the ntfy app, give the topic a loud sound for priority 5 so in-stock alerts cut through.

---

## Commands

```bash
python3 deal_watch.py run [--dry-run] [--watch ID]   # one check (what cron runs)
python3 deal_watch.py status [--watch ID]            # last known prices and stock
python3 deal_watch.py summary [--watch ID]           # send the summary now
python3 deal_watch.py test-notify                    # send a test message
python3 deal_watch.py new cashify URL [--pincode P] [--name N] [--id ID] [--force]
```

`--config PATH` (or `DEAL_WATCH_CONFIG`) selects the settings file; the default is `config.json` next to the script. On a blueprint install:

```bash
sudo -u homelab DEAL_WATCH_CONFIG=/etc/homelab/deal-watch/config.json \
    python3 /opt/homelab-blueprint/apps/deal-watch/deal_watch.py status
```

---

## Where things live

| | Blueprint install | Standalone |
| :--- | :--- | :--- |
| Settings | `/etc/homelab/deal-watch/config.json` | `config.json` |
| Watches | `/etc/homelab/deal-watch/watches/*.json` | `watches/*.json` |
| State | `/var/lib/homelab/deal-watch/<watch>.json` | `state/<watch>.json` |
| Price history | `/var/lib/homelab/deal-watch/<watch>.history.csv` | `state/<watch>.history.csv` |
| Log | `/var/lib/homelab/deal-watch/deal-watch.log` | `state/deal-watch.log` |
| Schedule | `/etc/cron.d/deal-watch` | your crontab |

The history CSV has one row per change (`first-seen`, `back-in-stock`, `sold-out`, `price A->B`, `removed`) and opens in any spreadsheet.

---

## Troubleshooting

| Symptom | Check |
| :--- | :--- |
| No "Watching" message after adding a watch | `run --dry-run --watch ID` and read the first lines; then `test-notify`. On the blueprint, check the log in `/var/lib/homelab/deal-watch/`. |
| `ntfy is not configured` | Set `ntfy.topic`, or set up ntfy under Control Hub → Alerts |
| `no listings found` | `seed_listings`, `search_queries` or `match_name_regex` match nothing; try the product name from the shop page |
| Fewer variants than the website shows | `variant_filter` is hiding some, or a listing is missing: widen `match_name_regex` |
| "Watch failing" alert | The shop changed its site or blocked the request. The last error is in the alert and the log. |
| Watch file ignored | The file name must be lowercase letters, digits, `-` or `_`, and end in `.json` |

---

## Development

```bash
bash ci.sh                                   # compile, JSON checks, unit tests, shellcheck
python3 -m unittest discover -s tests -v     # tests only (offline, fake shop)
```

Use deal-watch for personal alerts only, at the default pace. Shops' websites and APIs can change without notice; when they do, the watch reports "failing" and the provider needs an update.

**Blueprint docs:** [Documentation hub](https://github.com/RAM-MAHESHWARI24/homelab-blueprint/blob/main/docs/README.md) · [Control Hub alerts (ntfy setup)](https://github.com/RAM-MAHESHWARI24/homelab-blueprint/blob/main/docs/CONTROL_HUB_ALERTS.md) · [Root README](https://github.com/RAM-MAHESHWARI24/homelab-blueprint/blob/main/README.md)

License: MIT, see [LICENSE](LICENSE).
