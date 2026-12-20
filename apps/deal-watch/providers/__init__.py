"""Site providers for deal-watch.

A provider is a module in this package that knows how to read one shop. The
runner never talks to a shop directly; it calls these functions and works with
the plain dictionaries they return, so adding a shop means adding one file.

Required functions (``http`` is ``deal_watch.Http``):

    discover(watch, http) -> list[Listing]
        Every listing (product page) that matches the watch. May return only
        the watch's seed listings when the shop has no usable search.

    variants(watch, listing, http) -> list[Variant]
        Every buyable variant of one listing, with its current price and stock.

Optional functions:

    delivery(watch, variant, http) -> tuple[bool, str] | None
        Whether the variant can be delivered to watch["pincode"], and a short
        message such as "Delivery by Thu, 24 Dec". Called only for variants in
        stock.

    scaffold(url, http, **options) -> dict
        Build a starter watch file from a product URL (``deal_watch.py new``).

Listing: {"id": str, "name": str, "url": str, "extra": dict}
Variant: {"id": str, "listing_id": str, "listing_name": str, "label": str,
          "grade": str, "config": str, "price": float | None,
          "member_price": float | None, "mrp": float | None, "stock": int,
          "url": str}
"""
from __future__ import annotations

import importlib
import re
from types import ModuleType

_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def load(name: str) -> ModuleType:
    if not _NAME.match(name or ""):
        raise ValueError(f"invalid provider name: {name!r}")
    try:
        module = importlib.import_module(f"{__name__}.{name}")
    except ModuleNotFoundError as exc:
        raise ValueError(f"unknown provider: {name!r}") from exc
    for fn in ("discover", "variants"):
        if not callable(getattr(module, fn, None)):
            raise ValueError(f"provider {name!r} has no {fn}() function")
    return module
