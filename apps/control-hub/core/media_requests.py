"""
Request tracker (media pipeline plan section 9.7). Pure functions: no HTTP, no Flask.

For each Seerr request, the stage in the pipeline:

  waiting    the request needs approval in Seerr
  declined   / failed: Seerr declined it, or could not add it to Radarr or Sonarr
  searching  approved and in the app, but nothing is downloading: no release passed the profile
  upcoming   approved, but the film is not released (Radarr waits for it) or the show has not aired
  downloading  in the app's queue (with progress and the app's state)
  ready      the file is imported (partly ready: some seasons of a show)

Seerr's request records carry no titles: `media.externalServiceId` is the Radarr movie id or
the Sonarr series id, so the title and the live state come from the apps.

summarize_rejections() turns an interactive search (GET /api/v3/release, which never grabs) into
the top reasons nothing was grabbed: "all 12 candidates: not enough seeders (9), ...".
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional

TRACKER_LIMIT = 25
READY_DAYS = 7          # completed requests stay on the list this long

# Seerr: request status and media status
REQ_PENDING, REQ_APPROVED, REQ_DECLINED, REQ_FAILED, REQ_COMPLETED = 1, 2, 3, 4, 5
MEDIA_PARTIAL, MEDIA_AVAILABLE = 4, 5

STAGE_ORDER = {"downloading": 0, "searching": 1, "waiting": 2, "failed": 3, "partly_ready": 4, "upcoming": 5, "ready": 6,
               "declined": 7}


def _int(value: Any) -> Optional[int]:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def queue_progress(records: Iterable[Dict[str, Any]]) -> Optional[float]:
    size = sum(float(r.get("size") or 0) for r in records)
    left = sum(float(r.get("sizeleft") or 0) for r in records)
    if size <= 0:
        return None
    return round(max(0.0, min(100.0, 100.0 * (size - left) / size)), 1)


def request_stage(req: Dict[str, Any], item: Optional[Dict[str, Any]], queue: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Stage of one request. `item` is the Radarr movie or Sonarr series (None if not in the app),
    `queue` its records in the app's queue."""
    status = _int(req.get("status"))
    media = req.get("media") or {}
    mstatus = _int(media.get("status"))
    if status == REQ_PENDING:
        return {"stage": "waiting", "detail": "Waiting for approval in Seerr"}
    if status == REQ_DECLINED:
        return {"stage": "declined", "detail": "Declined in Seerr"}
    if status == REQ_FAILED:
        return {"stage": "failed", "detail": "Seerr could not add it to Radarr or Sonarr"}
    if mstatus == MEDIA_AVAILABLE:
        return {"stage": "ready", "detail": "Ready to watch"}
    if queue:
        state = str(queue[0].get("trackedDownloadState") or "downloading")
        status_text = str(queue[0].get("trackedDownloadStatus") or "").lower()
        out = {"stage": "downloading", "progress": queue_progress(queue), "app_state": state,
               "detail": "Downloading"}
        if status_text in ("warning", "error"):
            messages = [m for r in queue for b in r.get("statusMessages") or [] for m in (b or {}).get("messages") or []]
            out["detail"] = f"Needs attention: {messages[0]}" if messages else "Needs attention in the app"
        return out
    if item is not None and item.get("hasFile"):
        return {"stage": "ready", "detail": "Ready to watch (Seerr updates shortly)"}
    if mstatus == MEDIA_PARTIAL:
        return {"stage": "partly_ready", "detail": "Some episodes are ready; the rest are being searched for"}
    if item is None:
        return {"stage": "searching", "detail": "Not in Radarr or Sonarr yet"}
    if item.get("isAvailable") is False:  # Radarr: not released in the form the profile wants yet
        when = str(item.get("digitalRelease") or item.get("physicalRelease") or "")[:10]
        return {"stage": "upcoming", "detail": f"Not released yet{f' (expected {when})' if when else ''}; Radarr searches then"}
    if str(item.get("status") or "").lower() == "upcoming":  # Sonarr: the show has not aired
        return {"stage": "upcoming", "detail": "Not aired yet; Sonarr searches when episodes air"}
    if item.get("monitored") is False:
        return {"stage": "searching", "detail": "Not monitored in the app, so nothing is searched for"}
    return {"stage": "searching", "detail": "No release has passed the profile yet"}


def build_tracker(requests: Iterable[Dict[str, Any]], items: Dict[str, Dict[int, Dict[str, Any]]],
                  queues: Dict[str, Dict[int, List[Dict[str, Any]]]], titles: Dict[str, str],
                  now_ts: float, parse_ts) -> List[Dict[str, Any]]:
    """Open requests first (downloading, searching, waiting), then recently completed ones.
    items/queues are keyed by app ("radarr"/"sonarr") then the app's id; titles by "movie:tmdb"."""
    out = []
    for req in requests or []:
        if not isinstance(req, dict):
            continue
        media = req.get("media") or {}
        kind = "movie" if (req.get("type") or media.get("mediaType")) == "movie" else "tv"
        app = "radarr" if kind == "movie" else "sonarr"
        app_id = _int(media.get("externalServiceId"))
        item = items.get(app, {}).get(app_id) if app_id is not None else None
        queue = queues.get(app, {}).get(app_id, []) if app_id is not None else []
        stage = request_stage(req, item, queue)
        created = parse_ts(req.get("createdAt"))
        # Seerr touches updatedAt on every availability sync; mediaAddedAt is when it became available.
        updated = parse_ts(media.get("mediaAddedAt")) or parse_ts(req.get("updatedAt")) or created
        if stage["stage"] in ("ready", "declined") and updated and now_ts - updated > READY_DAYS * 86400:
            continue
        if item is not None:
            title = item.get("title") or ""
            if kind == "movie" and item.get("year"):
                title = f"{title} ({item['year']})"
        else:
            title = titles.get(f"{kind}:{media.get('tmdbId')}") or f"TMDB {media.get('tmdbId')}"
        seasons = sorted({_int(s.get("seasonNumber")) for s in req.get("seasons") or []} - {None})
        if seasons:
            title = f"{title} " + ", ".join(f"S{s:02d}" for s in seasons)
        by = req.get("requestedBy") or {}
        out.append(dict(stage, id=_int(req.get("id")), kind="movie" if kind == "movie" else "series", app=app,
                        app_id=app_id, title=title, seasons=seasons,
                        requested_by=by.get("displayName") or by.get("username") or by.get("plexUsername") or "Someone",
                        requested_at=req.get("createdAt"), _sort=(STAGE_ORDER.get(stage["stage"], 9), -(created or 0))))
    out.sort(key=lambda r: r["_sort"])
    for r in out:
        r.pop("_sort")
    return out[:TRACKER_LIMIT]


# ------------------------------------------------------------------ why is nothing downloading
_NUMBERS = re.compile(r"\d[\d.,]*\s*(?:GiB|MiB|KiB|GB|MB|KB|B|%|seconds?|minutes?|hours?|days?)?", re.I)


def reason_key(reason: str) -> str:
    """'Not enough seeders: 2. Minimum: 4' -> 'Not enough seeders';
    'Size (3.2 GiB) is larger than maximum allowed size (2 GiB)' -> 'Size is larger than maximum allowed size'."""
    text = re.sub(r"\([^)]*\)", "", str(reason or ""))
    text = text.split(":")[0]
    text = _NUMBERS.sub("", text)
    text = re.sub(r"\s+", " ", text).strip(" .,-")
    return text or "Rejected"


def summarize_rejections(releases: Any, limit: int = 4) -> Dict[str, Any]:
    rows = [r for r in releases or [] if isinstance(r, dict)]
    acceptable = [r for r in rows if not r.get("rejected") and not r.get("rejections")]
    counts: Counter = Counter()
    for r in rows:
        if r in acceptable:
            continue
        keys = {reason_key(x if isinstance(x, str) else (x or {}).get("reason", "")) for x in r.get("rejections") or []}
        counts.update(keys or {"Rejected"})
    reasons = [{"reason": k, "count": n} for k, n in counts.most_common(limit)]
    if not rows:
        summary = "No releases found on any indexer."
    elif acceptable:
        summary = (f"{len(acceptable)} of {len(rows)} releases pass the profile, so the app should grab one on its next "
                   "search. Use Search now.")
    else:
        top = ", ".join(f"{x['reason'].lower()} ({x['count']})" for x in reasons[:3])
        summary = f"All {len(rows)} releases were rejected: {top}."
    best = None
    if acceptable:
        b = acceptable[0]
        best = {"title": str(b.get("title") or "")[:200], "seeders": b.get("seeders"),
                "size_gb": round(float(b.get("size") or 0) / 1e9, 2), "indexer": b.get("indexer")}
    return {"candidates": len(rows), "acceptable": len(acceptable), "reasons": reasons, "summary": summary, "best": best}
