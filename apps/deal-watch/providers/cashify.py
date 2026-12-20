"""Cashify (cashify.in) refurbished-gadget provider.

Cashify's website is a Next.js app that reads everything from JSON endpoints
under https://www.cashify.in/api/omni01. The three this provider uses need no
login or token (found by watching the browser's network requests, see
docs/HOW_IT_WORKS.md):

    POST /product/catalogue/tsk/list/search/results   {"qry", "ps", "os"}
        Search. Each result is one listing: product_name, slug,
        product_discovery_id, availability, sale_price.
    POST /v1/product/detail/<product_discovery_id>    {"i_b_inv": true, "slug"}
        One listing with every variant in "vns": grade (grd), RAM/storage
        (strg), sale price (sp), member price (mp), MRP (mrp), stock (inv),
        variant id (v_id).
    GET  /v1/tat/<pincode>?vid=<variant id>
        Delivery check: {"st": true, "m": "Delivery by ..."}.

The same model is often listed under several product pages with different
names (for example "T14 GEN2A", "T14 AMD GEN 2" and "T14 Gen 2a"), so a watch
finds listings by search plus a name regex rather than by one fixed id.
"""
from __future__ import annotations

import re
import time
from urllib.parse import parse_qs, urlparse

SITE = "https://www.cashify.in"
API = SITE + "/api/omni01"


def _listing_url(slug: str) -> str:
    return SITE + slug


def _variant_url(slug: str, vid, pid) -> str:
    return f"{SITE}{slug}/{vid}?productId={pid}"


def search(http, query: str, max_pages: int = 4) -> list[dict]:
    out: list[dict] = []
    for page in range(1, max_pages + 1):
        res = http.json(f"{API}/product/catalogue/tsk/list/search/results",
                        {"qry": query, "ps": 50, "os": page}).get("results", [])
        out.extend(res)
        if len(res) < 50:
            break
    return out


def discover(watch: dict, http) -> list[dict]:
    pattern = re.compile(watch.get("match_name_regex") or r"(?!)", re.I)
    found: dict[str, dict] = {}
    for pid, slug in (watch.get("seed_listings") or {}).items():
        found[str(pid)] = {"id": str(pid), "name": "", "url": _listing_url(slug), "extra": {"slug": slug}}
    for query in watch.get("search_queries") or []:
        for r in search(http, query):
            name = r.get("product_name", "")
            if pattern.search(name):
                pid = str(r["product_discovery_id"])
                found[pid] = {"id": pid, "name": name, "url": _listing_url(r["slug"]),
                              "extra": {"slug": r["slug"], "from_price": r.get("sale_price"),
                                        "availability": r.get("availability")}}
        time.sleep(http.polite_delay)
    return list(found.values())


def variants(watch: dict, listing: dict, http) -> list[dict]:
    slug = listing["extra"]["slug"]
    data = http.json(f"{API}/v1/product/detail/{listing['id']}", {"i_b_inv": True, "slug": slug})
    out = []
    for v in data.get("vns", []):
        name = listing.get("name") or v.get("pn", "")
        out.append({
            "id": str(v["v_id"]),
            "listing_id": listing["id"],
            "listing_name": name,
            "label": f"{v.get('grd', '')} · {v.get('strg', '')}".strip(" ·"),
            "grade": v.get("grd", ""),
            "config": v.get("strg", ""),
            "price": v.get("sp"),
            "member_price": v.get("mp"),
            "mrp": v.get("mrp"),
            "stock": int(v.get("inv") or 0),
            "url": _variant_url(slug, v["v_id"], listing["id"]),
        })
    return out


def delivery(watch: dict, variant: dict, http):
    pincode = str(watch.get("pincode") or "").strip()
    if not pincode:
        return None
    d = http.json(f"{API}/v1/tat/{pincode}?vid={variant['id']}")
    return bool(d.get("st")), str(d.get("m") or "")


def parse_product_url(url: str) -> tuple[str, str]:
    """Product URL -> (product id, slug). Accepts the variant URLs the site shows."""
    u = urlparse(url)
    if not u.netloc.endswith("cashify.in"):
        raise ValueError("not a cashify.in URL")
    pid = (parse_qs(u.query).get("productId") or [""])[0]
    path = re.sub(r"/\d+/?$", "", u.path.rstrip("/"))
    if not pid or not path.startswith("/buy-"):
        raise ValueError("expected a product page URL with ?productId=…")
    return pid, path


def scaffold(url: str, http, name: str = "", pincode: str = "") -> dict:
    """A starter watch for one product page; widen match_name_regex to catch twin listings."""
    pid, slug = parse_product_url(url)
    listing = {"id": pid, "name": "", "url": _listing_url(slug), "extra": {"slug": slug}}
    found = variants({}, listing, http)
    product = found[0]["listing_name"] if found else slug.rsplit("/", 1)[-1]
    model = re.sub(r"\s*\(.*$", "", product).replace("- Refurbished", "").strip()
    words = [w for w in re.split(r"\W+", model) if w]
    query = " ".join(words[-4:]).lower() if words else model.lower()
    return {
        "name": name or model,
        "provider": "cashify",
        "enabled": True,
        "pincode": pincode,
        "seed_listings": {pid: slug},
        "search_queries": [query],
        "match_name_regex": r"\s*".join(re.escape(w) for w in model.split()),
        "discovery_interval_minutes": 60,
    }
