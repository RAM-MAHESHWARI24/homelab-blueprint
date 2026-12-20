#!/usr/bin/env python3
"""deal-watch: stock and price alerts for online listings, sent to ntfy.

Each file in the watches folder (*.json) is one watch: a product on one shop,
every variant of it (grade, RAM/storage, colour...), a delivery pincode and
your alert preferences. Every run, for each watch:

  1. discover matching listings (at most once per discovery interval),
  2. read every variant's price and stock,
  3. check delivery to the pincode for variants in stock,
  4. compare with the saved state and notify on changes:
       in stock (urgent), new listing, new variant, price drop, sold out,
  5. send a daily summary, and one alert if checks keep failing.

Shops are plug-ins in providers/ (see providers/__init__.py). Standard library
only. Usage:

  deal_watch.py run [--dry-run] [--watch ID]   one check (what cron runs)
  deal_watch.py status [--watch ID]            last known prices and stock
  deal_watch.py summary [--watch ID]           send the summary now
  deal_watch.py test-notify                    send a test ntfy message
  deal_watch.py new PROVIDER URL [--pincode P] [--name N] [--id ID]
                                               write a starter watch file
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import providers  # noqa: E402  (local package next to this file)

DEFAULT_CONFIG = HERE / "config.json"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
WATCH_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
DEFAULTS = {
    "watches_dir": "watches",
    "state_dir": "state",
    "ntfy": {"server": "https://ntfy.sh", "topic": "", "token": ""},
    "ntfy_from_alerts_json": "",
    "daily_summary_hour": 9,
    "alert_after_failures": 6,
    "startup_jitter_seconds": 30,
    "http_timeout_seconds": 25,
    "polite_delay_seconds": 1.5,
}
WATCH_DEFAULTS = {
    "enabled": True,
    "pincode": "",
    "discovery_interval_minutes": 60,
    "max_price": None,
    "variant_filter": {"grades": [], "config_regex": ""},
    "alerts": {"in_stock": True, "new_listing": True, "new_variant": True, "price_drop": True,
               "price_rise_in_stock": True, "sold_out": True, "daily_summary": True},
    "ntfy_topic": "",
}


def log(msg: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


# --------------------------------------------------------------------- I/O

def load_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def save_json(path: Path, data) -> None:
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def merged(defaults: dict, values: dict) -> dict:
    out = json.loads(json.dumps(defaults))
    for key, value in (values or {}).items():
        if isinstance(out.get(key), dict) and isinstance(value, dict):
            out[key] = {**out[key], **value}
        else:
            out[key] = value
    return out


class Http:
    """Small JSON client with retries; providers receive one of these."""

    def __init__(self, timeout: float = 25, polite_delay: float = 1.5, retries: int = 2):
        self.timeout, self.polite_delay, self.retries = timeout, polite_delay, retries

    def json(self, url: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"user-agent": UA, "accept": "application/json"}
        if data is not None:
            headers["content-type"] = "application/json"
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            req = urllib.request.Request(url, data=data, headers=headers,
                                         method="POST" if data is not None else "GET")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last = exc
                if attempt < self.retries:
                    time.sleep(3 * (attempt + 1))
        raise RuntimeError(f"{url}: {last}")


# -------------------------------------------------------------------- config

def load_config(path: Path) -> dict:
    raw = load_json(path)
    if raw is None:
        raise SystemExit(f"config missing or invalid: {path} (copy config.example.json)")
    cfg = merged(DEFAULTS, raw)
    base = Path(path).resolve().parent
    for key in ("watches_dir", "state_dir"):
        p = Path(cfg[key])
        cfg[key] = p if p.is_absolute() else base / p
    return cfg


def resolve_ntfy(cfg: dict) -> dict | None:
    """ntfy settings from config.json, or from the Control Hub's alerts.json when set."""
    ntfy = dict(cfg.get("ntfy") or {})
    if not ntfy.get("topic") and cfg.get("ntfy_from_alerts_json"):
        hub = load_json(Path(cfg["ntfy_from_alerts_json"]), {}) or {}
        hub_ntfy = (hub.get("channels") or {}).get("ntfy") or {}
        for key in ("server", "topic", "token"):
            if hub_ntfy.get(key):
                ntfy[key] = hub_ntfy[key]
    if not ntfy.get("topic"):
        return None
    ntfy["server"] = (ntfy.get("server") or "https://ntfy.sh").rstrip("/")
    return ntfy


def load_watches(cfg: dict, only: str | None = None) -> list[dict]:
    watches = []
    for file in sorted(Path(cfg["watches_dir"]).glob("*.json")):
        wid = file.stem.lower()
        if only and wid != only:
            continue
        raw = load_json(file)
        if not isinstance(raw, dict):
            log(f"skipping {file.name}: not valid JSON")
            continue
        if not WATCH_ID.match(wid):
            log(f"skipping {file.name}: file name must be lowercase letters, digits, - or _")
            continue
        watch = merged(WATCH_DEFAULTS, raw)
        watch["id"] = wid
        if not watch.get("provider"):
            log(f"skipping {file.name}: no provider")
            continue
        watches.append(watch)
    return watches


# --------------------------------------------------------------------- ntfy

class Notifier:
    def __init__(self, ntfy: dict | None, dry_run: bool = False):
        self.ntfy, self.dry_run, self.sent = ntfy, dry_run, []

    def send(self, watch: dict, title: str, message: str, priority: int = 3,
             tags: list[str] | None = None, click: str | None = None) -> None:
        self.sent.append({"watch": watch.get("id"), "title": title, "priority": priority})
        log(f"NOTIFY p{priority} [{watch.get('id')}] {title} | {message.replace(chr(10), ' / ')}")
        if self.dry_run or not self.ntfy:
            return
        payload = {"topic": watch.get("ntfy_topic") or self.ntfy["topic"], "title": title,
                   "message": message[:3900], "priority": priority, "tags": tags or []}
        if click:
            payload["click"] = click
        headers = {"content-type": "application/json", "user-agent": "deal-watch"}
        if self.ntfy.get("token"):
            headers["authorization"] = f"Bearer {self.ntfy['token']}"
        req = urllib.request.Request(self.ntfy["server"], data=json.dumps(payload).encode("utf-8"),
                                     headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15):
                pass
        except (urllib.error.URLError, TimeoutError) as exc:
            log(f"ntfy send failed: {exc}")


# -------------------------------------------------------------------- check

def rupees(x) -> str:
    try:
        return f"Rs {int(round(float(x))):,}"
    except (TypeError, ValueError):
        return "?"


def short_name(name: str) -> str:
    name = re.sub(r"\s*-\s*Refurbished\s*$", "", name or "")
    return re.sub(r"\s*\(.*$", "", name).strip() or name


def wanted(watch: dict, v: dict) -> bool:
    f = watch.get("variant_filter") or {}
    grades = [g.lower() for g in f.get("grades") or []]
    if grades and (v.get("grade") or "").lower() not in grades:
        return False
    if f.get("config_regex") and not re.search(f["config_regex"], v.get("config") or "", re.I):
        return False
    return True


def under_max(watch: dict, v: dict) -> bool:
    return watch.get("max_price") in (None, "", 0) or (v.get("price") or 0) <= float(watch["max_price"])


def append_history(path: Path, stamp: str, v: dict, event: str) -> None:
    new = not path.exists()
    with open(path, "a", encoding="utf-8") as f:
        if new:
            f.write("time,listing,variant_id,variant,price,member_price,mrp,stock,event\n")
        row = [stamp, v.get("listing_id"), v.get("id"), v.get("label"), v.get("price"),
               v.get("member_price"), v.get("mrp"), v.get("stock"), event]
        f.write(",".join("" if x is None else str(x).replace(",", " ") for x in row) + "\n")


def summary_text(watch: dict, variants: dict) -> str:
    live = [v for v in variants.values() if not v.get("removed")]
    live.sort(key=lambda v: (-(v.get("stock") or 0), v.get("price") or 0))
    lines = [f"{v['label']}: {rupees(v.get('price'))} - "
             f"{'IN STOCK (' + str(v['stock']) + ')' if v.get('stock') else 'out'}"
             f" [{short_name(v.get('listing_name', ''))}]" for v in live]
    in_stock = sum(1 for v in live if v.get("stock"))
    return f"{in_stock} of {len(live)} variants in stock\n" + "\n".join(lines)


def check_watch(watch: dict, cfg: dict, http: Http, notifier: Notifier, dry_run: bool = False,
                force_summary: bool = False, now: float | None = None) -> bool:
    """One check of one watch. Returns True when the check itself succeeded."""
    now = time.time() if now is None else now
    state_dir = Path(cfg["state_dir"])
    state_dir.mkdir(parents=True, exist_ok=True)
    state_path = state_dir / f"{watch['id']}.json"
    history = state_dir / f"{watch['id']}.history.csv"
    st = load_json(state_path, {}) or {}
    first_run = not st.get("variants")
    st.setdefault("listings", {})
    st.setdefault("variants", {})
    title = watch.get("name") or watch["id"]
    alerts = watch.get("alerts") or {}
    stamp = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M")

    def save():
        if not dry_run:
            save_json(state_path, st)

    def hist(v, event):
        if not dry_run:
            append_history(history, stamp, v, event)

    try:
        provider = providers.load(watch["provider"])
        new_listings: set[str] = set()
        due = first_run or now - st.get("last_discovery", 0) >= float(watch["discovery_interval_minutes"]) * 60
        if due:
            for listing in provider.discover(watch, http):
                known = listing["id"] in st["listings"]
                prev_name = (st["listings"].get(listing["id"]) or {}).get("name")
                listing["name"] = listing.get("name") or prev_name or ""
                st["listings"][listing["id"]] = listing
                if not known and not first_run:
                    new_listings.add(listing["id"])
                    if alerts.get("new_listing"):
                        extra = listing.get("extra") or {}
                        notifier.send(watch, f"New listing: {title}",
                                      f"{listing['name']}\nFrom {rupees(extra.get('from_price'))}"
                                      f"{', ' + str(extra['availability']) if extra.get('availability') else ''}",
                                      priority=4, tags=["new"], click=listing.get("url"))
            st["last_discovery"] = now
        if not st["listings"]:
            raise RuntimeError("no listings found: check seed_listings, search_queries and match_name_regex")

        current: dict[str, dict] = {}
        for listing in st["listings"].values():
            for v in provider.variants(watch, listing, http):
                if wanted(watch, v):
                    current[v["id"]] = v
            time.sleep(http.polite_delay)
        if not current:
            raise RuntimeError("no variants returned (or none pass variant_filter)")
    except Exception as exc:  # site change or network: alert once, then stay quiet
        st["fail_count"] = int(st.get("fail_count", 0)) + 1
        log(f"[{watch['id']}] check failed ({st['fail_count']}): {exc}")
        if st["fail_count"] >= int(cfg["alert_after_failures"]) and not st.get("fail_alerted"):
            notifier.send(watch, f"Watch failing: {title}",
                          f"{st['fail_count']} checks in a row failed.\nLast error: {str(exc)[:300]}",
                          priority=3, tags=["warning"])
            st["fail_alerted"] = True
        save()
        return False

    if st.get("fail_alerted"):
        notifier.send(watch, f"Watch recovered: {title}", "Checks are working again.",
                      priority=2, tags=["white_check_mark"])
    st["fail_count"], st["fail_alerted"] = 0, False

    pincode = str(watch.get("pincode") or "")
    for vid, cur in current.items():
        prev = st["variants"].get(vid)
        where = short_name(cur.get("listing_name", ""))
        if cur["stock"] > 0 and callable(getattr(provider, "delivery", None)):
            try:
                res = provider.delivery(watch, cur, http)
            except Exception as exc:  # delivery is a bonus; never fail the check on it
                res = None
                log(f"[{watch['id']}] delivery check failed: {exc}")
            if res is not None:
                cur["delivery"] = res[1] if res[0] else f"NOT deliverable to {pincode}"
        deliver = f"\n{pincode}: {cur['delivery']}" if cur.get("delivery") else ""
        stock_alert = (alerts.get("in_stock") and under_max(watch, cur))

        if prev is None or prev.get("removed"):
            hist(cur, "first-seen")
            if first_run:
                if cur["stock"] > 0 and stock_alert:
                    notifier.send(watch, f"IN STOCK: {cur['label']} {rupees(cur['price'])}",
                                  f"{where}\nStock: {cur['stock']}, member price "
                                  f"{rupees(cur.get('member_price'))}{deliver}",
                                  priority=5, tags=["rotating_light"], click=cur["url"])
            elif cur["stock"] > 0 and stock_alert:
                notifier.send(watch, f"IN STOCK (new): {cur['label']} {rupees(cur['price'])}",
                              f"{where}\nStock: {cur['stock']}{deliver}",
                              priority=5, tags=["rotating_light", "new"], click=cur["url"])
            elif alerts.get("new_variant") and cur["listing_id"] not in new_listings:
                notifier.send(watch, f"New variant: {cur['label']}",
                              f"{where}\n{rupees(cur['price'])}, out of stock",
                              priority=3, tags=["new"], click=cur["url"])
            continue

        events = []
        if prev.get("stock", 0) == 0 and cur["stock"] > 0:
            events.append("back-in-stock")
            if stock_alert:
                notifier.send(watch, f"IN STOCK: {cur['label']} {rupees(cur['price'])}",
                              f"{where}\nStock: {cur['stock']}, member price "
                              f"{rupees(cur.get('member_price'))}{deliver}",
                              priority=5, tags=["rotating_light"], click=cur["url"])
        elif prev.get("stock", 0) > 0 and cur["stock"] == 0:
            events.append("sold-out")
            if alerts.get("sold_out"):
                notifier.send(watch, f"Sold out: {cur['label']}", f"{where}\nWas {rupees(prev.get('price'))}.",
                              priority=2, tags=["x"], click=cur["url"])

        old, new = prev.get("price"), cur.get("price")
        if old and new and new != old:
            events.append(f"price {old}->{new}")
            diff = new - old
            drop_ok = diff < 0 and alerts.get("price_drop") and under_max(watch, cur)
            rise_ok = diff > 0 and cur["stock"] > 0 and alerts.get("price_rise_in_stock")
            if drop_ok or rise_ok:
                notifier.send(watch, f"Price {'drop' if diff < 0 else 'up'}: {cur['label']} {rupees(new)}",
                              f"{where}\n{rupees(old)} -> {rupees(new)} "
                              f"({'-' if diff < 0 else '+'}{rupees(abs(diff))[3:]})\n"
                              f"{'IN STOCK (' + str(cur['stock']) + ')' if cur['stock'] else 'Out of stock'}",
                              priority=4 if (diff < 0 and cur["stock"] > 0) else 3,
                              tags=["chart_with_downwards_trend" if diff < 0 else "chart_with_upwards_trend"],
                              click=cur["url"])
        if events:
            hist(cur, "; ".join(events))

    for vid, prev in st["variants"].items():
        if vid not in current and not prev.get("removed"):
            hist(prev, "removed")
            current[vid] = dict(prev, removed=True, stock=0)
    st["variants"] = current

    today = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    if first_run:
        notifier.send(watch, f"Watching: {title}",
                      f"{len(st['listings'])} listings"
                      f"{', pincode ' + pincode if pincode else ''}.\n" + summary_text(watch, current),
                      priority=2, tags=["eyes"])
        st["last_summary"] = today
    elif force_summary or (alerts.get("daily_summary")
                           and datetime.fromtimestamp(now).hour >= int(cfg["daily_summary_hour"])
                           and st.get("last_summary") != today):
        any_stock = any(v.get("stock") for v in current.values())
        notifier.send(watch, f"Daily summary: {title}", summary_text(watch, current),
                      priority=3 if any_stock else 1, tags=["clipboard"])
        st["last_summary"] = today

    st["last_ok"] = stamp
    save()
    log(f"[{watch['id']}] ok: {len(st['listings'])} listings, {len(current)} variants, "
        f"{sum(1 for v in current.values() if v.get('stock'))} in stock")
    return True


# ---------------------------------------------------------------------- CLI

def cmd_run(cfg, args) -> int:
    watches = [w for w in load_watches(cfg, args.watch) if w.get("enabled")]
    if not watches:
        log(f"no enabled watches in {cfg['watches_dir']}")
        return 0
    if cfg.get("startup_jitter_seconds") and not args.dry_run and not args.no_jitter:
        time.sleep(random.uniform(0, float(cfg["startup_jitter_seconds"])))
    http = Http(float(cfg["http_timeout_seconds"]), float(cfg["polite_delay_seconds"]))
    notifier = Notifier(resolve_ntfy(cfg), dry_run=args.dry_run)
    if notifier.ntfy is None:
        log("ntfy is not configured: alerts are only logged")
    ok = [check_watch(w, cfg, http, notifier, dry_run=args.dry_run,
                      force_summary=getattr(args, "force_summary", False)) for w in watches]
    return 0 if all(ok) else 1


def cmd_status(cfg, args) -> int:
    for watch in load_watches(cfg, args.watch):
        st = load_json(Path(cfg["state_dir"]) / f"{watch['id']}.json", {}) or {}
        print(f"== {watch['id']}: {watch.get('name', '')} ({'enabled' if watch.get('enabled') else 'disabled'})")
        print(f"   last ok: {st.get('last_ok', 'never')}, listings: {len(st.get('listings', {}))}, "
              f"failures in a row: {st.get('fail_count', 0)}")
        if st.get("variants"):
            print("   " + summary_text(watch, st["variants"]).replace("\n", "\n   "))
    return 0


def cmd_test_notify(cfg, args) -> int:
    ntfy = resolve_ntfy(cfg)
    if not ntfy:
        print("ntfy is not configured: set ntfy.topic in config.json (or ntfy_from_alerts_json).")
        return 1
    Notifier(ntfy).send({"id": "test"}, "deal-watch test", "If you can read this, alerts work.",
                        priority=3, tags=["tada"])
    print(f"Sent a test message to {ntfy['server']} (topic hidden).")
    return 0


def cmd_new(cfg, args) -> int:
    provider = providers.load(args.provider)
    if not callable(getattr(provider, "scaffold", None)):
        print(f"provider {args.provider!r} cannot build a watch from a URL; copy an example instead.")
        return 1
    http = Http(float(cfg["http_timeout_seconds"]), float(cfg["polite_delay_seconds"]))
    watch = provider.scaffold(args.url, http, name=args.name or "", pincode=args.pincode or "")
    wid = (args.id or re.sub(r"[^a-z0-9]+", "-", watch["name"].lower()).strip("-"))[:64]
    if not WATCH_ID.match(wid):
        print(f"invalid watch id {wid!r}: use lowercase letters, digits, - or _")
        return 1
    target = Path(cfg["watches_dir"]) / f"{wid}.json"
    if target.exists() and not args.force:
        print(f"{target} exists (use --force to replace it)")
        return 1
    Path(cfg["watches_dir"]).mkdir(parents=True, exist_ok=True)
    save_json(target, watch)
    print(f"Wrote {target}\nCheck it with: deal_watch.py run --dry-run --watch {wid}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Stock and price alerts for online listings, sent to ntfy.")
    parser.add_argument("--config", default=os.environ.get("DEAL_WATCH_CONFIG", str(DEFAULT_CONFIG)),
                        help="config.json path (default: next to this script, or $DEAL_WATCH_CONFIG)")
    sub = parser.add_subparsers(dest="cmd")
    p_run = sub.add_parser("run", help="check every enabled watch once (default)")
    p_run.add_argument("--dry-run", action="store_true", help="log alerts, send nothing, save nothing")
    p_run.add_argument("--watch", help="only this watch id")
    p_run.add_argument("--no-jitter", action="store_true", help="skip the random start delay")
    p_sum = sub.add_parser("summary", help="send the summary now")
    p_sum.add_argument("--watch")
    p_st = sub.add_parser("status", help="print the last known prices and stock")
    p_st.add_argument("--watch")
    sub.add_parser("test-notify", help="send a test ntfy message")
    p_new = sub.add_parser("new", help="write a starter watch file from a product URL")
    p_new.add_argument("provider")
    p_new.add_argument("url")
    p_new.add_argument("--pincode", default="")
    p_new.add_argument("--name", default="")
    p_new.add_argument("--id", default="")
    p_new.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    cfg = load_config(Path(args.config))

    if args.cmd in (None, "run"):
        for attr, default in (("dry_run", False), ("watch", None), ("no_jitter", False)):
            if not hasattr(args, attr):
                setattr(args, attr, default)
        return cmd_run(cfg, args)
    if args.cmd == "summary":
        args.dry_run, args.no_jitter, args.force_summary = False, True, True
        return cmd_run(cfg, args)
    return {"status": cmd_status, "test-notify": cmd_test_notify, "new": cmd_new}[args.cmd](cfg, args)


if __name__ == "__main__":
    sys.exit(main())
