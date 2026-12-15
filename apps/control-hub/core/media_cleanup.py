"""
Cleanup suggestions (media pipeline plan section 9.7). Pure functions apart from reading the
resume files: no HTTP, no Flask.

The TVs play over the Samba share in Nova Video Player, which writes a resume file beside each
video it played: `.<video name>.<n>.archos.resume.xml` with `<path>` (the video's file name),
`<last_position>` in milliseconds and `<last_time_played>` (Unix seconds). Nova sets
last_position to -2 when the video was played to the end.

Watched state follows the title, not the exact file: after an upgrade Nova's finished resume
file still names the old file. So a film counts as watched when any resume file in its folder
says so, and an episode when one in its series folder has the same SxxEyy.

A film, or a whole season, is suggested when every file was watched (played to the end, or
past WATCHED_FRACTION of its runtime), the last play and the file's import are both older than
`min_days`, and the title is not tagged `keep`. Deleting goes through the apps (unmonitor, then
delete the files), so the files land in the apps' recycle bin and nothing is downloaded again.
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

from core.library_insights import runtime_minutes

FINISHED = -2
WATCHED_FRACTION = 0.9
MIN_DAYS = 30
SCAN_SKIP_DIRS = {".recycle", ".Trash-1000", "@eaDir", "lost+found"}
RESUME_RE = re.compile(r"^\.(?P<name>.+)\.\d+\.archos\.resume\.xml$")
EPISODE_RE = re.compile(r"S(\d{1,2})E(\d{1,3})", re.I)
MAX_RESUME_BYTES = 64 * 1024


def parse_resume(text: str) -> Optional[Dict[str, Any]]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None

    def num(tag: str) -> Optional[int]:
        node = root.find(tag)
        try:
            return int(str(node.text).strip()) if node is not None and node.text else None
        except ValueError:
            return None
    path = root.find("path")
    return {"name": (path.text or "").strip() if path is not None else "", "position_ms": num("last_position"),
            "played_at": num("last_time_played")}


def scan_resume_files(root: Path, read=None) -> Dict[str, Dict[str, Any]]:
    """{absolute video path: resume info} for every resume file under root (the recycle bin and
    system folders skipped). When one video has several resume files (one per TV), the latest
    play wins."""
    out: Dict[str, Dict[str, Any]] = {}
    read = read or (lambda p: p.read_text(encoding="utf-8", errors="replace")[:MAX_RESUME_BYTES])
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SCAN_SKIP_DIRS]
        for fn in filenames:
            m = RESUME_RE.match(fn)
            if not m:
                continue
            try:
                info = parse_resume(read(Path(dirpath) / fn))
            except OSError:
                continue
            if not info:
                continue
            video = str(Path(dirpath) / (info["name"] or m.group("name")))
            prev = out.get(video)
            if prev is None or (info.get("played_at") or 0) >= (prev.get("played_at") or 0):
                out[video] = info
    return out


def host_path(app_path: Any, data_root: str) -> Optional[str]:
    """/data/media/movies/X.mkv (inside the containers) -> <HDD_DATA>/media/movies/X.mkv."""
    p = str(app_path or "")
    if not p.startswith("/data/") or not data_root:
        return None
    return str(Path(data_root) / PurePosixPath(p[len("/data/"):]))


def watched(info: Optional[Dict[str, Any]], minutes: float) -> bool:
    if not info:
        return False
    pos = info.get("position_ms")
    if pos == FINISHED:
        return True
    if pos is None or pos <= 0 or minutes <= 0:
        return False
    return pos / 60000.0 >= WATCHED_FRACTION * minutes


class ResumeIndex:
    """Resume info looked up by exact file, by folder (films) and by series folder + episode."""

    def __init__(self, resume: Dict[str, Dict[str, Any]]):
        self.exact = resume
        self.by_dir: Dict[str, List[Dict[str, Any]]] = {}
        self.items = list(resume.items())
        for video, info in resume.items():
            self.by_dir.setdefault(str(Path(video).parent), []).append(info)

    @staticmethod
    def _pick(infos: List[Dict[str, Any]], minutes: float) -> Optional[Dict[str, Any]]:
        """A watched resume, carrying the latest play of any kind: someone who started the film
        again last week is still on it, so its age counts from then."""
        hits = [i for i in infos if watched(i, minutes)]
        if not hits:
            return None
        best = max(hits, key=lambda i: i.get("played_at") or 0)
        return dict(best, played_at=max(i.get("played_at") or 0 for i in infos) or best.get("played_at"))

    def movie(self, path: Optional[str], minutes: float) -> Optional[Dict[str, Any]]:
        """A watched resume in the film's folder, if any (see _pick for the play date)."""
        if not path:
            return None
        return self._pick(self.by_dir.get(str(Path(path).parent), []), minutes)

    def episode(self, path: Optional[str], series_root: Optional[str], minutes: float) -> Optional[Dict[str, Any]]:
        if not path:
            return None
        exact = self.exact.get(path)
        infos = [exact] if exact else []
        m = EPISODE_RE.search(Path(path).name)
        if m and series_root:
            want = (int(m.group(1)), int(m.group(2)))
            root = str(Path(series_root))
            for video, info in self.items:
                if video == path or not video.startswith(root):
                    continue
                e = EPISODE_RE.search(Path(video).name)
                if e and (int(e.group(1)), int(e.group(2))) == want:
                    infos.append(info)
        return self._pick(infos, minutes)


def _gb(size: float) -> float:
    return round(float(size or 0) / 1e9, 2)


def _days_since(ts: Optional[float], now_ts: float) -> Optional[float]:
    return None if ts is None else (now_ts - ts) / 86400.0


def suggest_movies(movies: Iterable[Dict[str, Any]], resume: Dict[str, Dict[str, Any]], data_root: str,
                   keep_tags: Set[int], now_ts: float, parse_ts: Callable[[Any], Optional[float]],
                   min_days: int = MIN_DAYS) -> List[Dict[str, Any]]:
    index = resume if isinstance(resume, ResumeIndex) else ResumeIndex(resume)
    out = []
    for m in movies or []:
        f = m.get("movieFile") or {}
        if not f or keep_tags & set(m.get("tags") or []):
            continue
        info = index.movie(host_path(f.get("path"), data_root), runtime_minutes(f.get("mediaInfo"), m.get("runtime")))
        if not info:
            continue
        played_days = _days_since(info.get("played_at"), now_ts)
        added_days = _days_since(parse_ts(f.get("dateAdded")), now_ts)
        if played_days is None or played_days < min_days or (added_days is not None and added_days < min_days):
            continue
        title = f"{m.get('title')} ({m['year']})" if m.get("year") else str(m.get("title") or "")
        out.append({"kind": "movie", "id": m.get("id"), "season": None, "title": title, "files": 1,
                    "size_gb": _gb(f.get("size")), "watched_days": int(played_days), "played_at": info.get("played_at")})
    return out


def suggest_seasons(series: Iterable[Dict[str, Any]], files_by_series: Dict[int, List[Dict[str, Any]]],
                    resume: Dict[str, Dict[str, Any]], data_root: str, keep_tags: Set[int], now_ts: float,
                    parse_ts: Callable[[Any], Optional[float]], min_days: int = MIN_DAYS) -> List[Dict[str, Any]]:
    """A season is suggested only when every one of its files was watched: a half-watched season
    stays, because someone is still on it."""
    index = resume if isinstance(resume, ResumeIndex) else ResumeIndex(resume)
    out = []
    for s in series or []:
        if keep_tags & set(s.get("tags") or []):
            continue
        seasons: Dict[int, List[Dict[str, Any]]] = {}
        for f in files_by_series.get(s.get("id")) or []:
            seasons.setdefault(int(f.get("seasonNumber") or 0), []).append(f)
        for number, files in sorted(seasons.items()):
            if number == 0:
                continue  # specials are small and odd; leave them alone
            root = host_path(s.get("path"), data_root)
            infos = [index.episode(host_path(f.get("path"), data_root), root, runtime_minutes(f.get("mediaInfo"), s.get("runtime")))
                     for f in files]
            if not all(infos):
                continue
            last_play = max(i.get("played_at") or 0 for i in infos if i)
            played_days = _days_since(last_play or None, now_ts)
            added = [parse_ts(f.get("dateAdded")) for f in files]
            newest_added = max((a for a in added if a), default=None)
            added_days = _days_since(newest_added, now_ts)
            if played_days is None or played_days < min_days or (added_days is not None and added_days < min_days):
                continue
            out.append({"kind": "series", "id": s.get("id"), "season": number,
                        "title": f"{s.get('title')} S{number:02d}", "files": len(files),
                        "size_gb": _gb(sum(float(f.get("size") or 0) for f in files)),
                        "watched_days": int(played_days), "played_at": last_play})
    return out


def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    rows = sorted(rows, key=lambda r: -r["size_gb"])
    return {"items": rows, "count": len(rows), "total_gb": round(sum(r["size_gb"] for r in rows), 2)}


def suggestion_key(kind: str, title_id: Any, season: Any = None) -> str:
    return f"{kind}:{title_id}:{'' if season is None else season}"
