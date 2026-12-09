"""
Library insights and the indexer scoreboard (media pipeline plan, section 9.4).

Pure functions over what Radarr, Sonarr, Prowlarr and the Download Doctor already
report; widgets/library_insights.py fetches the data and caches the results.

* dual-audio coverage: films in another original language that also carry the
  household's second language, and the ones that don't (upgrade candidates);
* wrong-language files: audio in neither the original nor the second language;
* low picture quality: below the app's own minimum size for their quality, or a picture
  bitrate under the floor for its resolution, codec and bit depth (VIDEO_FLOORS_MBPS), or
  standard definition on an HD profile;
* files the TVs may not play: AV1, or Dolby Vision without an HDR10/HLG fallback;
* oversized titles on the compact profile, with the space a compact copy would save
  and the compact replacement job's progress;
* per-indexer track record, and suggested Prowlarr priorities.

Audio languages come from media info (ISO 639-2 codes such as ``hin/eng``);
``und`` (untagged) is unknown, never "wrong".
"""

from __future__ import annotations

import re
import statistics
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

# Thresholds from the plan: section 8.6 (oversized) and section 3.4 (compact estimates).
FILM_OVERSIZED_MB_MIN = 55
TV_OVERSIZED_MB_MIN = 30
FILM_COMPACT_MB_MIN = 35
TV_COMPACT_MB_MIN = 18
SCOREBOARD_MIN_FINISHED = 5    # fewer finished grabs than this is too little to rank an indexer
LIST_LIMIT = 50

# Language names as Radarr/Sonarr spell them -> the ISO 639-2 codes media info uses.
LANGUAGE_CODES: Dict[str, Tuple[str, ...]] = {
    "english": ("eng",), "hindi": ("hin",), "tamil": ("tam",), "telugu": ("tel",), "malayalam": ("mal",),
    "kannada": ("kan",), "bengali": ("ben",), "marathi": ("mar",), "punjabi": ("pan",), "gujarati": ("guj",),
    "urdu": ("urd",), "spanish": ("spa",), "french": ("fre", "fra"), "german": ("ger", "deu"), "italian": ("ita",),
    "japanese": ("jpn",), "korean": ("kor",), "chinese": ("chi", "zho"), "portuguese": ("por",),
    "russian": ("rus",), "turkish": ("tur",), "arabic": ("ara",), "dutch": ("dut", "nld"), "swedish": ("swe",),
    "danish": ("dan",), "norwegian": ("nor", "nob", "nno"), "polish": ("pol",), "thai": ("tha",),
    "indonesian": ("ind",), "persian": ("per", "fas"), "hebrew": ("heb",), "greek": ("gre", "ell"),
    "czech": ("cze", "ces"), "hungarian": ("hun",), "finnish": ("fin",), "vietnamese": ("vie",),
    "ukrainian": ("ukr",), "romanian": ("rum", "ron"),
}
UNKNOWN_AUDIO = {"", "und", "unk", "mul", "zxx", "mis", "qaa"}


def codes_for(language_name: Any) -> Set[str]:
    return set(LANGUAGE_CODES.get(str(language_name or "").strip().lower(), ()))


def audio_codes(media_info: Optional[Dict[str, Any]]) -> Set[str]:
    """``hin/eng`` -> {"hin", "eng"}; untagged tracks are dropped."""
    raw = str((media_info or {}).get("audioLanguages") or "")
    return {c.strip().lower() for c in re.split(r"[/,]", raw)} - UNKNOWN_AUDIO


def runtime_minutes(media_info: Optional[Dict[str, Any]], fallback: Any = 0) -> float:
    """``1:48:00`` or, under an hour, ``43:15`` (media info) else the app's runtime in minutes."""
    raw = str((media_info or {}).get("runTime") or "")
    parts = raw.split(":")
    if len(parts) in (2, 3) and all(p.replace(".", "", 1).isdigit() for p in parts):
        h, m, s = (float(p) for p in (["0"] + parts if len(parts) == 2 else parts))
        if h * 60 + m + s / 60 > 0:
            return h * 60 + m + s / 60
    try:
        return max(float(fallback or 0), 0.0)
    except (TypeError, ValueError):
        return 0.0


def mb_per_min(size_bytes: Any, minutes: float) -> Optional[float]:
    try:
        size = float(size_bytes or 0)
    except (TypeError, ValueError):
        return None
    return size / 1e6 / minutes if minutes > 0 and size > 0 else None


# Lowest picture bitrate (Mbps) that still looks clean on a TV, by frame width, codec family and
# bit depth. Below it, dark scenes break into blocks and gradients band (seen live: a 720p 8-bit
# x264 encode at 0.9 Mbps). Checked against the live library: the floors flag that file and
# 0.5 Mbps 720p sitcom encodes, and leave 1.0-1.5 Mbps 10-bit HEVC 1080p alone (10-bit is what keeps gradients from banding).
VIDEO_FLOORS_MBPS: Dict[str, Dict[str, float]] = {
    "1080p": {"hevc10": 1.0, "hevc8": 1.6, "avc": 2.0, "old": 3.0},
    "720p": {"hevc10": 0.8, "hevc8": 1.0, "avc": 1.5, "old": 2.0},
}
HD_WIDTH = {"1080p": 1800, "720p": 1200}   # width, because scope films are cropped in height


def codec_family(media_info: Optional[Dict[str, Any]]) -> str:
    codec = str((media_info or {}).get("videoCodec") or "").lower().replace(".", "").replace("-", "")
    try:
        depth = int((media_info or {}).get("videoBitDepth") or 8)
    except (TypeError, ValueError):
        depth = 8
    if codec in ("x265", "h265", "hevc", "av1", "vp9"):
        return "hevc10" if depth >= 10 else "hevc8"
    if codec in ("x264", "h264", "avc"):
        return "avc"
    return "old" if codec else ""


def frame_width(media_info: Optional[Dict[str, Any]]) -> int:
    m = re.match(r"^\s*(\d+)\s*x\s*\d+", str((media_info or {}).get("resolution") or ""))
    return int(m.group(1)) if m else 0


def video_mbps(media_info: Optional[Dict[str, Any]], size_bytes: Any, minutes: float) -> Optional[float]:
    """The picture's bitrate: media info's own figure when it has one (usually 0 for MKV),
    else the file's average bitrate minus its audio tracks."""
    mi = media_info or {}
    try:
        own = float(mi.get("videoBitrate") or 0)
    except (TypeError, ValueError):
        own = 0.0
    if own > 0:
        return own / 1e6
    try:
        size = float(size_bytes or 0)
        audio = float(mi.get("audioBitrate") or 0) * max(int(mi.get("audioStreamCount") or 1), 1)
    except (TypeError, ValueError):
        return None
    if size <= 0 or minutes <= 0:
        return None
    total = size * 8 / (minutes * 60)
    return max(total - audio, 0.0) / 1e6


def _codec_label(family: str, media_info: Dict[str, Any]) -> str:
    codec = str(media_info.get("videoCodec") or "?")
    return f"{codec} {'10' if family == 'hevc10' else '8'}-bit" if family in ("hevc10", "hevc8", "avc") else codec


def picture_issue(media_info: Optional[Dict[str, Any]], size_bytes: Any, minutes: float,
                  profile: str = "", rate: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Why the picture will look poor, or None. A file in standard definition counts only
    on an HD profile; a file without media info is never flagged. ``rate`` overrides the
    file's own bitrate (a season is judged on its average: CRF encodes vary by episode)."""
    mi = media_info or {}
    width, family = frame_width(mi), codec_family(mi)
    if not width or not family:
        return None
    if rate is None:
        rate = video_mbps(mi, size_bytes, minutes)
    tier = "1080p" if width >= HD_WIDTH["1080p"] else ("720p" if width >= HD_WIDTH["720p"] else "")
    if not tier:
        if re.search(r"(1080|720|2160)p", profile or ""):
            return {"video_mbps": round(rate, 1) if rate is not None else None, "floor": None,
                    "reason": f"standard definition ({mi.get('resolution')}) on the {profile} profile"}
        return None
    floor = VIDEO_FLOORS_MBPS[tier][family]
    if rate is None or rate >= floor:
        return None
    # 0.96 under a 1.0 floor would read "about 1.0 Mbps; clean needs 1.0" at one decimal.
    shown = f"about {rate:.1f}" if round(rate, 1) < floor else f"just under {floor}"
    return {"video_mbps": round(rate, 2), "floor": floor,
            "reason": f"{tier} {_codec_label(family, mi)} at {shown} Mbps; clean needs {floor} Mbps or more"}


def tv_incompatible(media_info: Optional[Dict[str, Any]]) -> str:
    """Why Nova on the TVs may not play it, or "" when it should."""
    mi = media_info or {}
    codec = str(mi.get("videoCodec") or "").lower()
    if codec == "av1":
        return "AV1"
    hdr = str(mi.get("videoDynamicRangeType") or "").upper()
    if "DV" in hdr.split() and not any(x in hdr for x in ("HDR10", "HLG")):
        return "Dolby Vision without HDR10 fallback"
    return ""


def _quality_name(f: Dict[str, Any]) -> str:
    return str(((f.get("quality") or {}).get("quality") or {}).get("name") or "")


def _gb(size: float) -> float:
    return round(float(size or 0) / 1e9, 1)


def _label(row: Dict[str, Any]) -> str:
    title, year = row.get("title") or "", row.get("year")
    return f"{title} ({year})" if year else title


def _language_issue(codes: Set[str], original: Set[str], second: Set[str]) -> bool:
    wanted = original | second
    return bool(codes) and bool(wanted) and not codes & wanted


# ------------------------------------------------------------------ films
def analyze_movies(movies: Iterable[Dict[str, Any]], min_mb: Dict[str, float], profiles: Dict[int, str],
                   keep_tags: Set[int], second_language: str = "", compact_profile: str = "1080p Compact") -> Dict[str, Any]:
    second = codes_for(second_language)
    coverage = {"eligible": 0, "with_both": 0, "untagged": 0}
    candidates, wrong, low, incompatible, oversized = [], [], [], [], []
    files = 0
    for m in movies or []:
        f = m.get("movieFile") if isinstance(m, dict) else None
        if not isinstance(f, dict):
            continue
        files += 1
        mi = f.get("mediaInfo") or {}
        codes = audio_codes(mi)
        original_name = (m.get("originalLanguage") or {}).get("name") or ""
        original = codes_for(original_name)
        minutes = runtime_minutes(mi, m.get("runtime"))
        rate = mb_per_min(f.get("size"), minutes)
        base = {"kind": "movie", "id": m.get("id"), "title": _label(m), "profile": profiles.get(m.get("qualityProfileId"), ""),
                "size_gb": _gb(f.get("size") or 0), "audio": "/".join(sorted(codes)) or "untagged",
                "mb_per_min": round(rate, 1) if rate else None}
        if second and original and not original & second:
            coverage["eligible"] += 1
            if not codes:
                coverage["untagged"] += 1
            elif second & codes and original & codes:
                coverage["with_both"] += 1
            elif not second & codes:
                candidates.append(dict(base, original=original_name))
        if _language_issue(codes, original, second):
            wrong.append(dict(base, original=original_name))
        floor = float(min_mb.get(_quality_name(f)) or 0)
        below_min = bool(rate is not None and floor and rate < floor)
        picture = picture_issue(mi, f.get("size"), minutes, base["profile"])
        if below_min or picture:
            low.append(dict(base, quality=_quality_name(f), minimum=floor if below_min else None,
                            video_mbps=(picture or {}).get("video_mbps"), reason=(picture or {}).get("reason")))
        why = tv_incompatible(mi)
        if why:
            incompatible.append(dict(base, reason=why))
        kept = bool(keep_tags & set(m.get("tags") or []))
        if rate and rate > FILM_OVERSIZED_MB_MIN and profiles.get(m.get("qualityProfileId")) == compact_profile:
            saving = float(f.get("size") or 0) - FILM_COMPACT_MB_MIN * 1e6 * minutes
            oversized.append(dict(base, saving_gb=_gb(max(saving, 0)), kept=kept))
    pct = round(100.0 * coverage["with_both"] / (coverage["eligible"] - coverage["untagged"]), 0) \
        if second and coverage["eligible"] - coverage["untagged"] > 0 else None
    return {
        "files": files,
        "coverage": dict(coverage, percent=pct, language=second_language or None),
        "upgrade_candidates": sorted(candidates, key=lambda r: r["title"])[:LIST_LIMIT],
        "upgrade_candidates_total": len(candidates),
        "wrong_language": sorted(wrong, key=lambda r: r["title"]),
        "low_bitrate": sorted(low, key=lambda r: r["mb_per_min"] or 0),
        "tv_incompatible": sorted(incompatible, key=lambda r: r["title"]),
        "oversized": sorted(oversized, key=lambda r: -r["saving_gb"]),
    }


# ------------------------------------------------------------------ series
def analyze_series(series: Iterable[Dict[str, Any]], files_by_series: Dict[int, List[Dict[str, Any]]],
                   min_mb: Dict[str, float], profiles: Dict[int, str], keep_tags: Set[int], second_language: str = "",
                   compact_profile: str = "1080p Compact", compact_status: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Per season: episode-level checks are grouped so a season pack is one row."""
    second = codes_for(second_language)
    compact = (compact_status or {}).get("titles") or {}
    inflight = (compact_status or {}).get("inflight")
    wrong, low, incompatible, oversized = [], [], [], []
    for s in series or []:
        sid = s.get("id")
        files = files_by_series.get(sid) or []
        if not files:
            continue
        original_name = (s.get("originalLanguage") or {}).get("name") or ""
        original = codes_for(original_name)
        kept = bool(keep_tags & set(s.get("tags") or []))
        on_compact = profiles.get(s.get("qualityProfileId")) == compact_profile
        seasons: Dict[int, Dict[str, Any]] = {}
        for f in files:
            season = int(f.get("seasonNumber") or 0)
            agg = seasons.setdefault(season, {"size": 0.0, "minutes": 0.0, "wrong": 0, "low": 0, "incompatible": set(),
                                              "episodes": 0, "audio": set(), "looks": {}, "vbits": 0.0, "vmin": 0.0})
            mi = f.get("mediaInfo") or {}
            minutes = runtime_minutes(mi, s.get("runtime"))
            agg["episodes"] += 1
            agg["size"] += float(f.get("size") or 0)
            agg["minutes"] += minutes
            codes = audio_codes(mi)
            agg["audio"] |= codes
            agg["wrong"] += _language_issue(codes, original, second)
            rate = mb_per_min(f.get("size"), minutes)
            floor = float(min_mb.get(_quality_name(f)) or 0)
            agg["low"] += bool(rate is not None and floor and rate < floor)
            look = (frame_width(mi), codec_family(mi))
            if all(look):
                agg["looks"].setdefault(look, [0, mi])[0] += 1
            vr = video_mbps(mi, f.get("size"), minutes)
            if vr is not None and minutes > 0:
                agg["vbits"] += vr * minutes
                agg["vmin"] += minutes
            why = tv_incompatible(mi)
            if why:
                agg["incompatible"].add(why)
        for season, agg in sorted(seasons.items()):
            title = f"{s.get('title')} S{season:02d}"
            rate = mb_per_min(agg["size"], agg["minutes"])
            base = {"kind": "series", "id": sid, "season": season, "title": title,
                    "profile": profiles.get(s.get("qualityProfileId"), ""), "episodes": agg["episodes"],
                    "size_gb": _gb(agg["size"]), "audio": "/".join(sorted(agg["audio"])) or "untagged",
                    "mb_per_min": round(rate, 1) if rate else None}
            if agg["wrong"]:
                wrong.append(dict(base, affected=agg["wrong"], original=original_name))
            # The picture is judged per season, on its average and its most common encode.
            vmbps = agg["vbits"] / agg["vmin"] if agg["vmin"] else None
            looks = sorted(agg["looks"].values(), key=lambda x: -x[0])
            picture = picture_issue(looks[0][1], 0, 0, base["profile"], rate=vmbps) if looks and vmbps is not None else None
            if agg["low"] or picture:
                low.append(dict(base, affected=agg["episodes"] if picture else agg["low"],
                                video_mbps=round(vmbps, 1) if vmbps is not None else None,
                                reason=(picture or {}).get("reason")))
            if agg["incompatible"]:
                incompatible.append(dict(base, reason=", ".join(sorted(agg["incompatible"]))))
            if on_compact and rate and rate > TV_OVERSIZED_MB_MIN:
                key = f"sonarr:{sid}:{season}"
                job = compact.get(key) or {}
                saving = agg["size"] - TV_COMPACT_MB_MIN * 1e6 * agg["minutes"]
                oversized.append(dict(base, key=key, kept=kept, saving_gb=_gb(max(saving, 0)),
                                      compact={"last_result": job.get("last_result"),
                                               "last_search": _iso(job.get("last_search")),
                                               "failures": job.get("failures") or 0,
                                               "downloading": bool(inflight) and inflight == title}))
    return {
        "wrong_language": sorted(wrong, key=lambda r: r["title"]),
        "low_bitrate": sorted(low, key=lambda r: r["title"]),
        "tv_incompatible": sorted(incompatible, key=lambda r: r["title"]),
        "oversized": sorted(oversized, key=lambda r: -r["saving_gb"]),
    }


def _iso(ts: Any) -> Optional[str]:
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None
    except (TypeError, ValueError, OSError):
        return None


def downloads_left_bytes(queues: Iterable[Iterable[Dict[str, Any]]]) -> float:
    """What the downloads still in the apps' queues will write. Sonarr lists a season pack once
    per episode, each row with the whole download's size, so each download id counts once."""
    seen: Dict[str, float] = {}
    for records in queues:
        for q in records or []:
            if not isinstance(q, dict):
                continue
            did = str(q.get("downloadId") or q.get("id") or "")
            try:
                left = max(float(q.get("sizeleft") or 0), 0.0)
            except (TypeError, ValueError):
                left = 0.0
            seen[did] = max(seen.get(did, 0.0), left)
    return sum(seen.values())


def space_summary(movies: Dict[str, Any], series: Dict[str, Any], compact_status: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    rows = [r for r in (movies.get("oversized") or []) + (series.get("oversized") or []) if not r.get("kept")]
    return {
        "reclaimable_gb": round(sum(r["saving_gb"] for r in rows), 1),
        "titles": len(rows),
        "saved_gb": round(float((compact_status or {}).get("saved_gb") or 0), 1),
        "job_state": (compact_status or {}).get("state"),
        "job_mode": (compact_status or {}).get("mode"),
        "inflight": (compact_status or {}).get("inflight"),
    }


# ------------------------------------------------------------------ indexers
def indexer_name(raw: Any) -> str:
    """Radarr/Sonarr call a synced indexer "1337x (Prowlarr)"; Prowlarr calls it "1337x"."""
    return re.sub(r"\s*\(Prowlarr\)\s*$", "", str(raw or "")).strip()


def _parse_ts(value: Any) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def scoreboard(report: Optional[Dict[str, Any]], doctor_actions: Iterable[Dict[str, Any]],
               prowlarr_indexers: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """One row per indexer over the report window (30 days), plus suggested priorities."""
    report = report or {}
    imported_at: Dict[str, str] = report.get("imported_at") or {}
    imported = set(report.get("imported") or set()) | set(imported_at)
    queued = set(report.get("queued") or set())
    rows: Dict[str, Dict[str, Any]] = {}

    def row(name: str) -> Dict[str, Any]:
        return rows.setdefault(name, {"indexer": name, "grabs": 0, "finished": 0, "imported": 0, "dead_on_arrival": 0,
                                      "_hours": [], "_ids": set(), "apps": set()})

    for g in sorted(report.get("grabs") or [], key=lambda g: g.get("date") or ""):
        did, name = g.get("download_id"), indexer_name(g.get("indexer"))
        if not did or not name:
            continue
        r = row(name)
        if did in r["_ids"]:
            continue
        r["_ids"].add(did)
        r["grabs"] += 1
        r["apps"].add(g.get("app") or "")
        if did in imported:
            r["finished"] += 1
            r["imported"] += 1
            start, end = _parse_ts(g.get("date")), _parse_ts(imported_at.get(did))
            if start and end and end >= start:
                r["_hours"].append((end - start) / 3600)
        elif did not in queued:
            r["finished"] += 1
    replaced: Dict[str, Set[str]] = {}
    for a in doctor_actions or []:
        if a.get("action") in ("replace", "remove") and str(a.get("result") or "ok") == "ok" and a.get("hash"):
            replaced.setdefault(indexer_name(a.get("indexer")), set()).add(str(a["hash"]).upper())
    for name, hashes in replaced.items():
        if name:
            row(name)["dead_on_arrival"] = len(hashes)
    failing = {indexer_name(f.get("indexer")): f for f in report.get("prowlarr") or []}
    by_name = {indexer_name(i.get("name")): i for i in prowlarr_indexers or [] if isinstance(i, dict)}
    for name in by_name:
        row(name)
    out = []
    for name, r in rows.items():
        p = by_name.get(name) or {}
        hours = sorted(r.pop("_hours"))
        r.pop("_ids")
        r["apps"] = sorted(a for a in r["apps"] if a)
        r["import_rate"] = round(100.0 * r["imported"] / r["finished"]) if r["finished"] else None
        r["dead_on_arrival_rate"] = round(100.0 * r["dead_on_arrival"] / r["grabs"]) if r["grabs"] else None
        r["median_hours_to_import"] = round(statistics.median(hours), 1) if hours else None
        r["prowlarr_id"] = p.get("id")
        r["priority"] = p.get("priority")
        r["enabled"] = p.get("enable") if p else None
        f = failing.get(name)
        r["failing"] = {"disabled_till": f.get("disabled_till"), "since": f.get("since")} if f else None
        out.append(r)
    out.sort(key=lambda r: (r["priority"] if r["priority"] is not None else 99, r["indexer"].lower()))
    return {"indexers": out, "suggestions": suggest_priorities(out),
            "min_finished": SCOREBOARD_MIN_FINISHED}


def suggest_priorities(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Reorders the indexers that have enough finished grabs: best import rate first, then the
    faster one. The existing priority numbers are reused, so other indexers keep their place
    (in Prowlarr a lower number is tried first)."""
    ranked = [r for r in rows if r.get("prowlarr_id") is not None and r.get("priority") is not None
              and r.get("finished", 0) >= SCOREBOARD_MIN_FINISHED and r.get("import_rate") is not None]
    if len(ranked) < 2:
        return []
    numbers = sorted(r["priority"] for r in ranked)
    best_first = sorted(ranked, key=lambda r: (-r["import_rate"], r["median_hours_to_import"] or 1e9, r["indexer"].lower()))
    out = []
    for new, r in zip(numbers, best_first, strict=True):
        if new != r["priority"]:
            out.append({"indexer": r["indexer"], "prowlarr_id": r["prowlarr_id"], "current": r["priority"], "suggested": new,
                        "reason": f"{r['import_rate']}% of {r['finished']} finished grabs imported"})
    return out
