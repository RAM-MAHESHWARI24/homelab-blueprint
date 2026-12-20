"""Offline tests for deal-watch: a fake provider stands in for the shop."""
from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path

MODULE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(MODULE))

import deal_watch as dw  # noqa: E402
from providers import cashify  # noqa: E402

# ---------------------------------------------------------------- fake shop

SHOP = {"listings": {}, "fail": False, "deliver": (True, "Delivery by Thu")}


def _discover(watch, http):
    if SHOP["fail"]:
        raise RuntimeError("shop down")
    return [{"id": lid, "name": l["name"], "url": f"https://shop/{lid}", "extra": {"from_price": 100}}
            for lid, l in SHOP["listings"].items()]


def _variants(watch, listing, http):
    if SHOP["fail"]:
        raise RuntimeError("shop down")
    return [dict(v, listing_id=listing["id"], listing_name=listing["name"], url=f"https://shop/{v['id']}")
            for v in SHOP["listings"][listing["id"]]["variants"]]


def _delivery(watch, variant, http):
    return SHOP["deliver"]


fake = types.ModuleType("providers.fake")
fake.discover, fake.variants, fake.delivery = _discover, _variants, _delivery
sys.modules["providers.fake"] = fake


def variant(vid, grade="Good", config="16 GB / 256 GB SSD", price=30000, stock=0):
    return {"id": vid, "label": f"{grade} · {config}", "grade": grade, "config": config,
            "price": price, "member_price": price - 1000, "mrp": price + 10000, "stock": stock}


def at(hour, day=20):
    return datetime(2026, 12, day, hour, 0).timestamp()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dealwatch_"))
        self.cfg = dw.merged(dw.DEFAULTS, {"state_dir": str(self.tmp / "state"),
                                           "watches_dir": str(self.tmp / "watches")})
        self.watch = dw.merged(dw.WATCH_DEFAULTS, {"id": "laptop", "name": "Laptop",
                                                    "provider": "fake", "pincode": "110001"})
        self.http = dw.Http(polite_delay=0)
        SHOP["fail"] = False
        SHOP["listings"] = {"L1": {"name": "Laptop A (Ryzen)", "variants": [
            variant("v1", "Fair", price=29000), variant("v2", "Good", price=31000),
            variant("v3", "Superb", "16 GB / 512 GB SSD", price=35000)]}}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_check(self, hour=8, dry_run=False, day=20, watch=None):
        n = dw.Notifier(None, dry_run=dry_run)
        ok = dw.check_watch(watch or self.watch, self.cfg, self.http, n, dry_run=dry_run, now=at(hour, day))
        return ok, [m["title"] for m in n.sent], n.sent

    def set(self, vid, **changes):
        for v in SHOP["listings"]["L1"]["variants"]:
            if v["id"] == vid:
                v.update(changes)


class TestChangeDetection(Base):
    def test_first_run_sends_one_watching_summary(self):
        ok, titles, _ = self.run_check()
        self.assertTrue(ok)
        self.assertEqual(titles, ["Watching: Laptop"])
        history = (self.tmp / "state" / "laptop.history.csv").read_text(encoding="utf-8")
        self.assertEqual(history.count("first-seen"), 3)

    def test_back_in_stock_is_urgent_and_carries_delivery(self):
        self.run_check()
        self.set("v2", stock=2)
        _, titles, sent = self.run_check()
        self.assertEqual(titles, ["IN STOCK: Good · 16 GB / 256 GB SSD Rs 31,000"])
        self.assertEqual(sent[0]["priority"], 5)

    def test_sold_out_price_drop_and_silent_rise(self):
        self.set("v2", stock=1)
        self.run_check()
        self.set("v2", stock=0)
        self.set("v1", price=27500)           # drop while out of stock: alert
        self.set("v3", price=36000)           # rise while out of stock: history only
        _, titles, _ = self.run_check()
        self.assertIn("Sold out: Good · 16 GB / 256 GB SSD", titles)
        self.assertIn("Price drop: Fair · 16 GB / 256 GB SSD Rs 27,500", titles)
        self.assertFalse(any("Price up" in t for t in titles))
        history = (self.tmp / "state" / "laptop.history.csv").read_text(encoding="utf-8")
        self.assertIn("price 35000->36000", history)

    def test_new_listing_sends_one_alert_not_one_per_variant(self):
        self.run_check()
        SHOP["listings"]["L2"] = {"name": "Laptop A twin", "variants": [variant("w1"), variant("w2")]}
        self.watch["discovery_interval_minutes"] = 0
        _, titles, _ = self.run_check(hour=9)
        self.assertEqual([t for t in titles if not t.startswith("Daily")], ["New listing: Laptop"])

    def test_failures_alert_once_then_recover(self):
        self.run_check()
        SHOP["fail"] = True
        self.watch["discovery_interval_minutes"] = 0
        alerts = []
        for _ in range(8):
            ok, titles, _ = self.run_check()
            self.assertFalse(ok)
            alerts += titles
        self.assertEqual(alerts, ["Watch failing: Laptop"])
        SHOP["fail"] = False
        _, titles, _ = self.run_check()
        self.assertIn("Watch recovered: Laptop", titles)

    def test_dry_run_writes_nothing(self):
        self.run_check(dry_run=True)
        self.assertFalse((self.tmp / "state" / "laptop.json").exists())
        self.assertFalse((self.tmp / "state" / "laptop.history.csv").exists())

    def test_daily_summary_once_a_day_after_the_hour(self):
        self.assertEqual(self.run_check(hour=7)[1], ["Watching: Laptop"])  # counts as today's summary
        self.assertEqual(self.run_check(hour=9)[1], [])
        self.assertEqual(self.run_check(hour=8, day=21)[1], [])
        self.assertEqual(self.run_check(hour=9, day=21)[1], ["Daily summary: Laptop"])
        self.assertEqual(self.run_check(hour=10, day=21)[1], [])
        self.assertEqual(self.run_check(hour=9, day=22)[1], ["Daily summary: Laptop"])

    def test_filters_and_max_price(self):
        self.watch["variant_filter"] = {"grades": ["Good", "Superb"], "config_regex": ""}
        self.watch["max_price"] = 32000
        self.run_check()
        state = json.loads((self.tmp / "state" / "laptop.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(state["variants"]), ["v2", "v3"])
        self.set("v3", stock=1)                 # above max_price: no stock alert
        self.set("v2", stock=1)                 # under max_price: alert
        _, titles, _ = self.run_check()
        self.assertEqual(titles, ["IN STOCK: Good · 16 GB / 256 GB SSD Rs 31,000"])

    def test_not_deliverable_is_reported(self):
        self.run_check()
        SHOP["deliver"] = (False, "")
        self.set("v1", stock=1)
        n = dw.Notifier(None)
        dw.check_watch(self.watch, self.cfg, self.http, n, now=at(8))
        state = json.loads((self.tmp / "state" / "laptop.json").read_text(encoding="utf-8"))
        self.assertEqual(state["variants"]["v1"]["delivery"], "NOT deliverable to 110001")
        SHOP["deliver"] = (True, "Delivery by Thu")


class TestConfig(Base):
    def test_load_watches_skips_bad_files(self):
        wdir = self.tmp / "watches"
        wdir.mkdir()
        (wdir / "good.json").write_text(json.dumps({"provider": "fake"}), encoding="utf-8")
        (wdir / "Bad Name.json").write_text(json.dumps({"provider": "fake"}), encoding="utf-8")
        (wdir / "broken.json").write_text("{", encoding="utf-8")
        (wdir / "noprovider.json").write_text("{}", encoding="utf-8")
        self.assertEqual([w["id"] for w in dw.load_watches(self.cfg)], ["good"])

    def test_ntfy_from_control_hub_alerts_json(self):
        hub = self.tmp / "alerts.json"
        hub.write_text(json.dumps({"channels": {"ntfy": {"server": "https://n.example/", "topic": "t1"}}}),
                       encoding="utf-8")
        cfg = dw.merged(self.cfg, {"ntfy_from_alerts_json": str(hub)})
        self.assertEqual(dw.resolve_ntfy(cfg), {"server": "https://n.example", "topic": "t1", "token": ""})
        cfg["ntfy"] = {"server": "https://ntfy.sh", "topic": "mine", "token": ""}
        self.assertEqual(dw.resolve_ntfy(cfg)["topic"], "mine")
        self.assertIsNone(dw.resolve_ntfy(dw.merged(self.cfg, {})))

    def test_unknown_provider_is_a_failed_check(self):
        self.watch["provider"] = "nope"
        ok, _, _ = self.run_check()
        self.assertFalse(ok)


class TestCashify(unittest.TestCase):
    def test_parse_product_url(self):
        pid, slug = cashify.parse_product_url(
            "https://www.cashify.in/buy-refurbished-laptops/renewed-thinkpad-t14-gen2a/234083?productId=122334")
        self.assertEqual((pid, slug), ("122334", "/buy-refurbished-laptops/renewed-thinkpad-t14-gen2a"))
        with self.assertRaises(ValueError):
            cashify.parse_product_url("https://example.com/x?productId=1")

    def test_example_regex_matches_every_t14_gen2_amd_listing_only(self):
        watch = json.loads((MODULE / "examples" / "cashify-thinkpad-t14-gen2-amd.json").read_text(encoding="utf-8"))
        rx = re.compile(watch["match_name_regex"], re.I)
        yes = ["Lenovo Thinkpad T Series T14 GEN2A (Amd Ryzen5 Pro 5000U Series 14 Inch)- Refurbished",
               "Lenovo Thinkpad T Series T14 AMD GEN 2 (Amd Ryzen5 Pro 5000U Series 14 Inch)- Refurbished",
               "Lenovo Thinkpad T Series T14 Gen 2a (Amd Ryzen5 Pro 5000U Series 14 Inch)- Refurbished"]
        no = ["Lenovo Thinkpad T Series T14 GEN 1 AMD (Amd Ryzen5 Pro 4000U Series 14 Inch)- Refurbished",
              "Lenovo Thinkpad T Series T14S GEN 2A (Amd Ryzen7 Pro 5000U Series 14 Inch)- Refurbished",
              "Lenovo Thinkpad T Series T14 Gen 2i (Intel Core i5 11th Gen 14 Inch)- Refurbished"]
        self.assertTrue(all(rx.search(n) for n in yes))
        self.assertFalse(any(rx.search(n) for n in no))


if __name__ == "__main__":
    unittest.main(verbosity=2)
