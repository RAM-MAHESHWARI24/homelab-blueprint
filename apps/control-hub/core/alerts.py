"""
Alerts: watch the server and send a message when something needs attention.

    collectors  ->  conditions (what is wrong right now)  ->  engine  ->  channels

* A collector reads one source (backup status.json, disk usage, docker, CPU
  temperature, the TV updater log, sign-in failures) and returns Condition objects.
* The engine compares them with what was already firing: a new condition fires
  once it has lasted its rule's minimum duration, a firing one is repeated every
  REMIND_HOURS, and one that clears sends "Resolved".
* During quiet hours only critical alerts go out; the rest wait in a queue that is
  sent as one digest when quiet hours end. An optional daily summary goes out at
  a fixed time.
* Channels: ntfy (default, no account), Telegram, Discord and email (SMTP).

Settings live in alerts.json and state in alerts_state.json under the Control
Hub's state directory (both 0600, owned by the service user). Runs in one daemon
thread with a 60 s tick, well inside the service's CPU and memory limits.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import smtplib
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import requests

TICK_SECONDS = 60
REMIND_HOURS = 24
HISTORY_LIMIT = 100
SEVERITIES = ("critical", "warning", "info")
SECRET_FIELDS = {"ntfy": ["token"], "telegram": ["bot_token"], "discord": ["webhook_url"], "email": ["password"]}
MASK = "********"

DEFAULT_CONFIG: Dict = {
    "channels": {
        "ntfy": {"enabled": False, "server": "https://ntfy.sh", "topic": "", "token": ""},
        "telegram": {"enabled": False, "bot_token": "", "chat_id": ""},
        "discord": {"enabled": False, "webhook_url": ""},
        "email": {"enabled": False, "host": "", "port": 587, "starttls": True, "username": "",
                  "password": "", "sender": "", "recipient": ""},
    },
    "rules": {
        "backup_failed": {"enabled": True},
        "backup_stale": {"enabled": True},
        "drive_unreachable": {"enabled": True},
        "restore_test_failed": {"enabled": True},
        "disk_warning": {"enabled": True, "percent": 85},
        "disk_critical": {"enabled": True, "percent": 95},
        "container_down": {"enabled": True, "minutes": 5, "ignore": []},
        "cpu_temp": {"enabled": True, "celsius": 80, "minutes": 2},
        "tv_update_failed": {"enabled": True},
        "signin_failures": {"enabled": True},
        "app_updates": {"enabled": True},
        # Media pipeline (plan section 9.8)
        "download_needs_attention": {"enabled": True},
        "download_doctor_paused": {"enabled": True},
        "profile_drift": {"enabled": True},
        "indexer_degraded": {"enabled": True, "percent": 30},
        "library_language_mismatch": {"enabled": True},
        "library_tv_incompatible": {"enabled": True},
        "disk_forecast": {"enabled": True, "days": 30},
        "unlinked_media": {"enabled": True},
    },
    "quiet_hours": {"enabled": True, "start": "23:00", "end": "07:00"},
    "daily_summary": {"enabled": False, "time": "08:00"},
    # "Ready to watch on the TV" for the household (plan section 9.6): its own ntfy topic or
    # Telegram chat, sent with the admin channel's server, token or bot.
    "family": {"enabled": False, "ntfy_topic": "", "telegram_chat_id": "", "include_episodes": True},
}

RULE_INFO = {
    "backup_failed": ("Backup failed or was interrupted (photos, media settings)", "critical"),
    "backup_stale": ("No good backup for more than 26 hours (photos, media settings)", "warning"),
    "drive_unreachable": ("Backup remote not reachable (Drive login expired or remote renamed)", "critical"),
    "restore_test_failed": ("Photo backup restore test failed", "critical"),
    "disk_warning": ("Disk filling up", "warning"),
    "disk_critical": ("Disk almost full", "critical"),
    "container_down": ("App stopped or unhealthy", "warning"),
    "cpu_temp": ("CPU temperature high", "warning"),
    "tv_update_failed": ("TV app update failed", "warning"),
    "signin_failures": ("Too many failed dashboard sign-ins", "warning"),
    "app_updates": ("New app or blueprint release available", "info"),
    "download_needs_attention": ("Download needs attention (replaced 3 times without a healthy release)", "warning"),
    "download_doctor_paused": ("Download Doctor paused (most downloads failed at once: likely the network)", "warning"),
    "profile_drift": ("Release profiles differ from the pack for over an hour", "warning"),
    "indexer_degraded": ("Indexer degraded (few grabs import, or Prowlarr reports errors)", "warning"),
    "library_language_mismatch": ("New import has neither the original language nor the second language", "info"),
    "library_tv_incompatible": ("New import in AV1 or Dolby Vision without HDR fallback", "info"),
    "disk_forecast": ("Media disk projected to fill up soon", "warning"),
    "unlinked_media": ("Media files unlinked from Radarr or Sonarr", "warning"),
}


@dataclass
class Condition:
    key: str            # stable id, e.g. "disk_critical:/mnt/hdd"
    rule: str           # rule name in config["rules"]
    severity: str
    title: str
    message: str
    min_seconds: int = 0  # must hold this long before firing
    event: bool = False   # one-off (log line): sent once, never "resolved"


@dataclass
class Outgoing:
    severity: str
    title: str
    message: str
    resolved: bool = False
    tags: List[str] = field(default_factory=list)


# ---------------------------------------------------------------- config

def _merge(defaults, value):
    """Stored values over defaults; keys the defaults do not know are dropped."""
    if isinstance(defaults, dict) and isinstance(value, dict):
        return {k: _merge(v, value.get(k, v)) for k, v in defaults.items()}
    return value if value is not None else defaults


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return copy.deepcopy(default)


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def load_config(path: Path) -> Dict:
    return _merge(DEFAULT_CONFIG, load_json(path, {}))


def masked(config: Dict) -> Dict:
    """Config for the browser: secrets replaced by MASK (empty stays empty)."""
    out = copy.deepcopy(config)
    for channel, fields in SECRET_FIELDS.items():
        for f in fields:
            if out["channels"][channel].get(f):
                out["channels"][channel][f] = MASK
    return out


def _hhmm(value: str) -> str:
    h, m = str(value).split(":")
    h, m = int(h), int(m)
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError(f"invalid time {value!r}")
    return f"{h:02d}:{m:02d}"


def apply_update(current: Dict, update: Dict) -> Dict:
    """Validates an update from the browser. MASK keeps the stored secret."""
    new = _merge(DEFAULT_CONFIG, copy.deepcopy(current))
    for channel, fields in (update.get("channels") or {}).items():
        if channel not in new["channels"] or not isinstance(fields, dict):
            continue
        for key, value in fields.items():
            if key not in new["channels"][channel]:
                continue
            if value == MASK:
                continue
            default = DEFAULT_CONFIG["channels"][channel][key]
            if isinstance(default, bool):
                value = bool(value)
            elif isinstance(default, int):
                value = int(value)
            else:
                value = str(value).strip()
            new["channels"][channel][key] = value
    for rule, fields in (update.get("rules") or {}).items():
        if rule not in new["rules"] or not isinstance(fields, dict):
            continue
        for key, value in fields.items():
            if key == "enabled":
                new["rules"][rule]["enabled"] = bool(value)
            elif key == "ignore" and isinstance(value, list):
                new["rules"][rule]["ignore"] = [str(v).strip() for v in value if str(v).strip()]
            elif key in new["rules"][rule]:
                number = float(value)
                if number <= 0:
                    raise ValueError(f"{rule}.{key} must be positive")
                if key == "percent" and number >= 100:
                    raise ValueError(f"{rule}.percent must be below 100")
                new["rules"][rule][key] = int(number) if float(number).is_integer() else number
    for block in ("quiet_hours", "daily_summary"):
        for key, value in (update.get(block) or {}).items():
            if key == "enabled":
                new[block]["enabled"] = bool(value)
            elif key in ("start", "end", "time") and key in new[block]:
                new[block][key] = _hhmm(value)
    for key, value in (update.get("family") or {}).items():
        if key in ("enabled", "include_episodes"):
            new["family"][key] = bool(value)
        elif key in ("ntfy_topic", "telegram_chat_id"):
            new["family"][key] = str(value).strip()
    ntfy = new["channels"]["ntfy"]
    if ntfy["enabled"] and not ntfy["topic"]:
        raise ValueError("ntfy needs a topic")
    for label, topic in (("ntfy topic", ntfy["topic"]), ("Family ntfy topic", new["family"]["ntfy_topic"])):
        if topic and not _topic_ok(topic):
            raise ValueError(f"{label}: at least 12 letters, digits, - or _ (anyone who knows it can read the messages)")
    family = new["family"]
    if family["ntfy_topic"] and family["ntfy_topic"] == ntfy["topic"]:
        raise ValueError("Family ntfy topic must differ from the alerts topic")
    if family["telegram_chat_id"] and not new["channels"]["telegram"]["bot_token"]:
        raise ValueError("Family Telegram chat: add the Telegram bot token under Channels first")
    if family["enabled"] and not (family["ntfy_topic"] or family["telegram_chat_id"]):
        raise ValueError("Family notifications need an ntfy topic or a Telegram chat id")
    return new


def _topic_ok(topic: str) -> bool:
    return len(topic) >= 12 and topic.replace("-", "").replace("_", "").isalnum()


# ---------------------------------------------------------------- channels

PRIORITY = {"critical": "5", "warning": "4", "info": "3"}
TAGS = {"critical": "rotating_light", "warning": "warning", "info": "information_source"}


def send_ntfy(cfg: Dict, msg: Outgoing, timeout: int = 10) -> Tuple[bool, str]:
    url = f"{cfg['server'].rstrip('/')}/{cfg['topic']}"
    headers = {"Title": msg.title.encode("utf-8").decode("latin-1", "replace"),
               "Priority": "2" if msg.resolved else PRIORITY.get(msg.severity, "3"),
               "Tags": "white_check_mark" if msg.resolved else TAGS.get(msg.severity, "bell")}
    if cfg.get("token"):
        headers["Authorization"] = f"Bearer {cfg['token']}"
    r = requests.post(url, data=msg.message.encode("utf-8"), headers=headers, timeout=timeout)
    return r.ok, "" if r.ok else f"HTTP {r.status_code}: {r.text[:120]}"


def send_telegram(cfg: Dict, msg: Outgoing, timeout: int = 10) -> Tuple[bool, str]:
    r = requests.post(f"https://api.telegram.org/bot{cfg['bot_token']}/sendMessage",
                      json={"chat_id": cfg["chat_id"], "text": f"{msg.title}\n{msg.message}"}, timeout=timeout)
    return r.ok, "" if r.ok else f"HTTP {r.status_code}: {r.text[:120]}"


def send_discord(cfg: Dict, msg: Outgoing, timeout: int = 10) -> Tuple[bool, str]:
    r = requests.post(cfg["webhook_url"], json={"content": f"**{msg.title}**\n{msg.message}"[:1900]}, timeout=timeout)
    return r.ok, "" if r.ok else f"HTTP {r.status_code}: {r.text[:120]}"


def send_email(cfg: Dict, msg: Outgoing, timeout: int = 15) -> Tuple[bool, str]:
    em = EmailMessage()
    em["Subject"] = msg.title
    em["From"] = cfg["sender"] or cfg["username"]
    em["To"] = cfg["recipient"]
    em.set_content(msg.message)
    with smtplib.SMTP(cfg["host"], int(cfg["port"]), timeout=timeout) as smtp:
        if cfg.get("starttls", True):
            smtp.starttls()
        if cfg.get("username"):
            smtp.login(cfg["username"], cfg["password"])
        smtp.send_message(em)
    return True, ""


SENDERS: Dict[str, Callable[[Dict, Outgoing], Tuple[bool, str]]] = {
    "ntfy": send_ntfy, "telegram": send_telegram, "discord": send_discord, "email": send_email,
}

REQUIRED = {"ntfy": ["server", "topic"], "telegram": ["bot_token", "chat_id"], "discord": ["webhook_url"],
            "email": ["host", "port", "recipient"]}


def channel_ready(name: str, cfg: Dict) -> bool:
    return all(cfg.get(f) for f in REQUIRED[name])


def deliver(config: Dict, msg: Outgoing, only: Optional[str] = None, senders=None) -> Dict[str, str]:
    """Sends to every enabled channel (or just `only`). Returns {channel: "" or error}."""
    senders = senders or SENDERS
    results = {}
    for name, cfg in config["channels"].items():
        if only and name != only:
            continue
        if not only and not cfg.get("enabled"):
            continue
        if not channel_ready(name, cfg):
            results[name] = "not configured"
            continue
        try:
            ok, err = senders[name](cfg, msg)
            results[name] = "" if ok else (err or "failed")
        except Exception as exc:  # network, SMTP, DNS...
            results[name] = str(exc)[:200]
    return results


def family_channels(config: Dict) -> Dict[str, Dict]:
    """The admin channels' settings with the family topic or chat swapped in (enabled or not:
    the household may use a different app than the admin)."""
    fam = config.get("family") or {}
    out = {}
    if fam.get("ntfy_topic"):
        out["ntfy"] = dict(config["channels"]["ntfy"], topic=fam["ntfy_topic"], enabled=True)
    if fam.get("telegram_chat_id") and config["channels"]["telegram"].get("bot_token"):
        out["telegram"] = dict(config["channels"]["telegram"], chat_id=fam["telegram_chat_id"], enabled=True)
    return out


def deliver_family(config: Dict, msg: Outgoing, senders=None) -> Dict[str, str]:
    """Sends to the family topic and chat. Returns {channel: "" or error}."""
    channels = family_channels(config)
    if not channels:
        return {"family": "not configured"}
    return deliver({"channels": channels}, msg, senders=senders)


# ---------------------------------------------------------------- engine

def in_quiet_hours(config: Dict, now: datetime) -> bool:
    q = config["quiet_hours"]
    if not q.get("enabled"):
        return False
    start, end, cur = q["start"], q["end"], now.strftime("%H:%M")
    return (start <= cur < end) if start < end else (cur >= start or cur < end)


def evaluate(config: Dict, state: Dict, conditions: List[Condition], now: datetime) -> List[Outgoing]:
    """
    Updates `state` in place and returns the messages to send now. Pure: no I/O.
    state keys: pending {key: first_seen}, firing {key: {...}}, queue [..], history [..]
    """
    ts = now.timestamp()
    pending = state.setdefault("pending", {})
    firing = state.setdefault("firing", {})
    queue = state.setdefault("queue", [])
    history = state.setdefault("history", [])
    quiet = in_quiet_hours(config, now)
    # With no channel switched on nothing can be delivered: alerts are still listed in the
    # dashboard, and the open ones are sent as soon as a channel is turned on.
    can_send = any(ch.get("enabled") for ch in config["channels"].values())
    out: List[Outgoing] = []

    def emit(msg: Outgoing, key: str):
        history.insert(0, {"at": now.isoformat(timespec="seconds"), "key": key, "severity": msg.severity,
                           "title": msg.title, "message": msg.message, "resolved": msg.resolved,
                           "queued": can_send and quiet and msg.severity != "critical", "unsent": not can_send})
        del history[HISTORY_LIMIT:]
        if not can_send:
            return
        if quiet and msg.severity != "critical":
            queue.append({"severity": msg.severity, "title": msg.title, "message": msg.message,
                          "resolved": msg.resolved, "at": now.strftime("%H:%M")})
        else:
            out.append(msg)

    active = {}
    for c in conditions:
        if config["rules"].get(c.rule, {}).get("enabled", True):
            active[c.key] = c

    for key, c in active.items():
        if c.event:
            emit(Outgoing(c.severity, c.title, c.message), key)
            continue
        first = pending.setdefault(key, ts)
        if key in firing:
            f = firing[key]
            f["message"] = c.message
            if f.get("unsent") and can_send:
                f["unsent"] = False
                f["last_sent"] = ts
                emit(Outgoing(c.severity, c.title, c.message), key)
            elif ts - f["last_sent"] >= REMIND_HOURS * 3600:
                f["last_sent"] = ts
                emit(Outgoing(c.severity, f"Still: {c.title}", c.message), key)
        elif ts - first >= c.min_seconds:
            firing[key] = {"since": ts, "last_sent": ts, "title": c.title, "message": c.message,
                           "severity": c.severity, "rule": c.rule, "unsent": not can_send}
            emit(Outgoing(c.severity, c.title, c.message), key)

    for key in [k for k in pending if k not in active]:
        del pending[key]
    for key in [k for k in firing if k not in active]:
        f = firing.pop(key)
        emit(Outgoing("info", f"Resolved: {f['title']}", f"{f['message']}\nCleared at {now.strftime('%H:%M')}.", resolved=True), key)

    # Quiet hours over: send what waited, as one message.
    if not quiet and queue:
        lines = [f"{q['at']}  {'OK ' if q['resolved'] else ''}{q['title']}: {q['message'].splitlines()[0]}" for q in queue]
        worst = "warning" if any(q["severity"] == "warning" and not q["resolved"] for q in queue) else "info"
        out.append(Outgoing(worst, f"Overnight: {len(queue)} alert(s)", "\n".join(lines)))
        queue.clear()

    # Optional daily summary at a fixed time (once per day).
    summary = config["daily_summary"]
    today = now.strftime("%Y-%m-%d")
    if summary.get("enabled") and now.strftime("%H:%M") >= summary["time"] and state.get("summary_sent") != today:
        state["summary_sent"] = today
        body = "\n".join(f"- {f['title']}: {f['message'].splitlines()[0]}" for f in firing.values()) or "Nothing needs attention."
        out.append(Outgoing("info", f"Daily summary: {len(firing)} open alert(s)", body))
    return out


# ---------------------------------------------------------------- collectors

BACKUP_LABELS = {"photo": "Photo backup", "media": "Media settings backup"}


def collect_backup(status: Optional[Dict], summary: Optional[Dict], what: str = "photo") -> List[Condition]:
    """Alerts for one backup job; `what` names it in the message ("photo" keeps the original keys)."""
    if not status or not summary:
        return []
    label = BACKUP_LABELS.get(what, f"{what.capitalize()} backup")
    suffix = "" if what == "photo" else f":{what}"
    out = []
    pre = status.get("preflight") or {}
    remote_failed = any(c.get("name") == "remote" and not c.get("ok") for c in pre.get("checks") or [])
    title, sev = RULE_INFO["drive_unreachable"]
    if summary["state"] == "error" and remote_failed:
        out.append(Condition(f"drive_unreachable{suffix}", "drive_unreachable", sev, f"{label}: {title}", summary["message"]))
    elif summary["state"] in ("error", "interrupted"):
        out.append(Condition(f"backup_failed{suffix}", "backup_failed", "critical",
                             f"{label} failed or was interrupted", summary["message"]))
    if summary.get("stale"):
        out.append(Condition(f"backup_stale{suffix}", "backup_stale", "warning",
                             f"{label}: no good run for more than {int(summary.get('stale_after_hours') or 26)} hours",
                             f"Last good run: {summary.get('last_good') or 'never'} ({summary.get('age') or 'unknown'})."))
    return out


def collect_restore_test(status: Optional[Dict]) -> List[Condition]:
    """The last monthly restore test failed: the newest remote dump may not be restorable."""
    test = (status or {}).get("restore_test")
    if not isinstance(test, dict) or test.get("ok") is not False:
        return []
    title, sev = RULE_INFO["restore_test_failed"]
    return [Condition("restore_test", "restore_test_failed", sev, title, test.get("message") or "See the restore test log.")]


def collect_disks(config: Dict, mounts: List[str], usage=shutil.disk_usage) -> List[Condition]:
    out = []
    warn = config["rules"]["disk_warning"]["percent"]
    crit = config["rules"]["disk_critical"]["percent"]
    seen = set()
    for mount in mounts:
        try:
            u = usage(mount)
        except OSError:
            continue
        ident = None
        if usage is shutil.disk_usage:
            try:
                ident = ("dev", os.stat(mount).st_dev)
            except OSError:
                ident = None
        if ident is None:
            ident = ("size", u.total, u.used)
        if ident in seen:
            continue
        seen.add(ident)
        pct = round(u.used / u.total * 100, 1) if u.total else 0
        free_gb = round(u.free / 1e9, 1)
        if pct >= crit:
            t, s = RULE_INFO["disk_critical"]
            out.append(Condition(f"disk_critical:{mount}", "disk_critical", s, f"{t}: {mount}", f"{mount} is {pct}% full ({free_gb} GB free)."))
        elif pct >= warn:
            t, s = RULE_INFO["disk_warning"]
            out.append(Condition(f"disk_warning:{mount}", "disk_warning", s, f"{t}: {mount}", f"{mount} is {pct}% full ({free_gb} GB free)."))
    return out


def collect_containers(config: Dict, containers: List[Dict], catalog: Dict) -> List[Condition]:
    rule = config["rules"]["container_down"]
    ignore = set(rule.get("ignore") or [])
    title, sev = RULE_INFO["container_down"]
    out = []
    for c in containers:
        name = (c.get("Names") or "").strip()
        if name not in catalog or name in ignore:
            continue
        meta = catalog[name] or {}
        state, status = c.get("State", ""), c.get("Status", "")
        # Scheduled containers (e.g. immich_machine_learning) are intentionally
        # stopped outside their run window; only alert if running and unhealthy.
        if meta.get("scheduled") and state != "running":
            continue
        if state != "running" or "(unhealthy)" in status:
            label = meta.get("name", name)
            why = "unhealthy" if state == "running" else (state or "stopped")
            out.append(Condition(f"container:{name}", "container_down", sev, f"{title}: {label}",
                                 f"{label} ({name}) is {why}: {status or 'no status'}.", min_seconds=int(rule["minutes"] * 60)))
    return out


def collect_cpu_temp(config: Dict, temp_c: Optional[float]) -> List[Condition]:
    rule = config["rules"]["cpu_temp"]
    if temp_c is None or temp_c < rule["celsius"]:
        return []
    title, sev = RULE_INFO["cpu_temp"]
    return [Condition("cpu_temp", "cpu_temp", sev, title, f"CPU at {temp_c} °C (limit {rule['celsius']} °C).",
                      min_seconds=int(rule["minutes"] * 60))]


def collect_tv_errors(log_path: str, state: Dict) -> List[Condition]:
    """New `[ERROR]` lines in the TV updater log since the last tick (one event per tick)."""
    try:
        st = os.stat(log_path)
    except OSError:
        return []
    mark = state.setdefault("tv_log", {})
    if mark.get("ino") != st.st_ino or mark.get("offset", 0) > st.st_size:
        mark.update(ino=st.st_ino, offset=st.st_size)  # first sight or rotated: start from the end
        return []
    with open(log_path, "rb") as fh:
        fh.seek(mark["offset"])
        chunk = fh.read(min(st.st_size - mark["offset"], 256 * 1024)).decode("utf-8", "replace")
    mark["offset"] = st.st_size
    errors = [ln.split("[ERROR]", 1)[1].strip() for ln in chunk.splitlines() if "[ERROR]" in ln]
    if not errors:
        return []
    title, sev = RULE_INFO["tv_update_failed"]
    more = f"\n(+{len(errors) - 3} more in the TV log)" if len(errors) > 3 else ""
    return [Condition(f"tv_error:{int(time.time())}", "tv_update_failed", sev, title, "\n".join(errors[:3]) + more, event=True)]


def collect_signins(failures: Dict[str, int], limit: int) -> List[Condition]:
    title, sev = RULE_INFO["signin_failures"]
    return [Condition(f"signin:{ip}", "signin_failures", sev, title,
                      f"{count} failed sign-ins from {ip} in the last 5 minutes; that address is locked out for now.")
            for ip, count in failures.items() if count >= limit]


def collect_updates(rep: Optional[Dict], state: Dict) -> List[Condition]:
    """One-off events for newly discovered container or blueprint releases."""
    if not rep or not isinstance(rep.get("rows"), list):
        return []
    from core import updates

    fresh = updates.new_since_notified(rep, state.setdefault("updates_notified", {}))
    out: List[Condition] = []
    for row in fresh:
        name = row.get("image_name") or row.get("container") or "app"
        current = row.get("current") or "?"
        latest = row.get("latest") or "?"
        kind = row.get("kind")
        is_major = kind == "major"
        severity = "warning" if is_major else "info"
        prefix = "Major update available" if is_major else "Update available"
        title = f"{prefix}: {name} ({current} -> {latest})"
        parts = []
        if is_major:
            parts.append("Major version bump: read upstream release notes before upgrading.")
        elif row.get("kind_text"):
            parts.append(str(row["kind_text"]))
        if row.get("published"):
            parts.append(f"Published {row['published']}.")
        if row.get("release_url"):
            parts.append(str(row["release_url"]))
        if row.get("command"):
            parts.append(f"Command: {row['command']}")
        out.append(Condition(
            f"update:{row.get('container') or name}:{latest}",
            "app_updates",
            severity,
            title,
            "\n".join(parts) or title,
            event=True,
        ))
    return out


# ---------------------------------------------------------------- media pipeline (plan section 9.8)

PROFILE_DRIFT_SECONDS = 3600
INDEXER_LAST_GRABS = 20
INDEXER_MIN_GRABS = 5
FORECAST_MIN_DAYS = 3        # a single big download day says little about the trend
TV_INCOMPATIBLE = ("av1", "dv w/o hdr", "dv (w/o hdr")
NOT_A_LANGUAGE = {"", "unknown", "original", "any"}


def _utc_ts(iso) -> Optional[float]:
    try:
        return datetime.strptime(str(iso), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def collect_doctor(status: Optional[Dict]) -> List[Condition]:
    """Titles the Download Doctor gave up on, and its circuit breaker."""
    if not isinstance(status, dict):
        return []
    out = []
    sev = RULE_INFO["download_needs_attention"][1]
    for title in status.get("needs_attention") or []:
        out.append(Condition(f"download_attention:{title}", "download_needs_attention", sev, f"Download needs attention: {title}",
                             f"{title} was replaced 3 times in 7 days without a healthy release, so the Download Doctor "
                             "has stopped for it. Try an interactive search in Radarr or Sonarr, or another indexer."))
    if status.get("breaker"):
        out.append(Condition("download_doctor_paused", "download_doctor_paused", RULE_INFO["download_doctor_paused"][1],
                             "Download Doctor paused",
                             f"{status.get('grace') or 'Most downloads turned bad at once'}. That usually means the "
                             "network or VPN is down rather than the releases; nothing is replaced until it clears."))
    return out


def collect_profile_drift(status: Optional[Dict], now_ts: float) -> List[Condition]:
    """The 30-minute pack check has found differences for more than an hour."""
    if not isinstance(status, dict) or not (status.get("settings") or {}).get("enabled", True):
        return []
    since = _utc_ts(status.get("drift_since"))
    if status.get("in_sync") or since is None or now_ts - since < PROFILE_DRIFT_SECONDS:
        return []
    changes, findings = status.get("changes") or [], status.get("findings") or []
    lines = [f"- {c.get('app')}: {c.get('change')}" for c in changes[:5]]
    lines += [f"- {f.get('app')}: {f.get('message')}" for f in findings[:5]]
    head = f"{len(changes)} setting(s) differ from the release profile pack"
    if findings:
        head += f", and {len(findings)} item(s) need a manual step"
    tail = "Re-apply on Apps > Release profiles fixes the settings; the card names each manual step."
    return [Condition("profile_drift", "profile_drift", RULE_INFO["profile_drift"][1], "Release profiles drifted",
                      "\n".join([head + ":"] + lines + [tail]))]


def collect_indexers(config: Dict, report: Optional[Dict]) -> List[Condition]:
    """Per indexer: share of its last 20 finished grabs that imported (still-queued ones are not
    counted yet), plus indexers Prowlarr has paused after errors."""
    if not report:
        return []
    percent = config["rules"]["indexer_degraded"].get("percent", 30)
    sev = RULE_INFO["indexer_degraded"][1]
    imported, queued = report.get("imported") or set(), report.get("queued") or set()
    results: Dict[str, List[bool]] = {}
    seen = set()
    for g in sorted(report.get("grabs") or [], key=lambda g: g.get("date") or "", reverse=True):
        did = g.get("download_id")
        if not did or did in seen or did in queued or not g.get("indexer"):
            continue
        seen.add(did)
        results.setdefault(g["indexer"], []).append(did in imported)
    out = []
    for indexer, outcomes in sorted(results.items()):
        recent = outcomes[:INDEXER_LAST_GRABS]
        if len(recent) < INDEXER_MIN_GRABS:
            continue
        rate = 100.0 * sum(recent) / len(recent)
        if rate < percent:
            out.append(Condition(f"indexer_degraded:{indexer}", "indexer_degraded", sev, f"Indexer degraded: {indexer}",
                                 f"{indexer}: {sum(recent)} of its last {len(recent)} finished grabs imported ({rate:.0f}%). "
                                 "The rest were dead, fake or stuck releases. Lower its priority in Prowlarr or replace it."))
    for f in report.get("prowlarr") or []:
        name = f.get("indexer") or "indexer"
        until = f" until {f['disabled_till']}" if f.get("disabled_till") else ""
        out.append(Condition(f"indexer_failing:{name}", "indexer_degraded", sev, f"Indexer failing: {name}",
                             f"Prowlarr has paused {name}{until} after repeated errors. Test it in Prowlarr > Indexers."))
    return out


def collect_imports(records: Optional[List[Dict]], state: Dict, second_language: str = "") -> List[Condition]:
    """One-off events for imports seen since the last tick (one per download, so a season pack
    is one message): neither the original nor the second language, or AV1 / Dolby Vision
    without an HDR fallback, which many TVs cannot play."""
    if not records:
        return []
    mark = state.setdefault("media_imports", {})
    by_app: Dict[str, List[Dict]] = {}
    for r in records:
        by_app.setdefault(r["app"], []).append(r)
    out: List[Condition] = []
    for app, rows in by_app.items():
        last = mark.get(app)
        mark[app] = max([r["id"] for r in rows] + [last or 0])
        if last is None:
            continue  # first sight: start from here, never replay old imports
        done = set()
        for r in sorted((r for r in rows if r["id"] > last), key=lambda r: r["id"]):
            group = r.get("download_id") or f"id{r['id']}"
            if group in done:
                continue
            done.add(group)
            title = r.get("title") or r.get("release") or "a new download"
            release = r.get("release") or "unknown"
            langs = {str(x).lower() for x in r.get("languages") or []} - NOT_A_LANGUAGE
            wanted = {str(x).lower() for x in (r.get("original_language"), second_language) if x} - NOT_A_LANGUAGE
            if langs and wanted and not langs & wanted:
                sev = RULE_INFO["library_language_mismatch"][1]
                have = ", ".join(sorted(x.title() for x in langs))
                want = " or ".join(sorted(x.title() for x in wanted))
                out.append(Condition(f"import_lang:{app}:{group}", "library_language_mismatch", sev, f"Wrong language? {title}",
                                     f"{title} was imported with {have} audio; wanted {want}. Release: {release}.",
                                     event=True))
            formats = " ".join(r.get("formats") or []).lower()
            if any(tag in formats for tag in TV_INCOMPATIBLE):
                sev = RULE_INFO["library_tv_incompatible"][1]
                out.append(Condition(f"import_tv:{app}:{group}", "library_tv_incompatible", sev, f"May not play on the TVs: {title}",
                                     f"{title} was imported in AV1 or Dolby Vision without an HDR fallback. If a TV cannot "
                                     f"play it, replace it from Radarr or Sonarr. Release: {release}.",
                                     event=True))
    return out


def collect_disk_forecast(config: Dict, forecast: Optional[Dict], mount: str) -> List[Condition]:
    """The media disk fills within the configured number of days at its recent growth rate."""
    days = config["rules"]["disk_forecast"].get("days", 30)
    if not forecast or not forecast.get("ready") or float(forecast.get("window_days") or 0) < FORECAST_MIN_DAYS:
        return []
    left = forecast.get("days_until_full")
    if left is None or float(left) > days:
        return []
    daily = float(forecast.get("daily_delta_gb") or 0)
    return [Condition(f"disk_forecast:{mount}", "disk_forecast", RULE_INFO["disk_forecast"][1], f"Disk projected full: {mount}",
                      f"{mount} grows about {daily:.1f} GB a day (last {forecast.get('window_days')} days) and is full in "
                      f"about {float(left):.0f} days. The Download Doctor's space report and compact replacement free space.")]


def collect_unlinked_media(report: Optional[Dict]) -> List[Condition]:
    """Files or folders on /mnt/hdd/data/media missing from Radarr/Sonarr DB links."""
    if not isinstance(report, dict) or not report.get("available"):
        return []
    alert_items = report.get("alert_items") or []
    if not alert_items:
        return []
    sev = RULE_INFO["unlinked_media"][1]
    out: List[Condition] = []
    for item in alert_items[:8]:
        sz_b = int(item.get("bytes") or 0)
        size_txt = f"{sz_b / 1e9:.2f} GB" if sz_b >= 1e9 else f"{sz_b / 1e6:.1f} MB"
        vids = int(item.get("video_count") or 0)
        detail = f"{item.get('library')}: {size_txt}" + (f" ({vids} video(s))" if vids else "")
        out.append(Condition(
            f"unlinked_media:{item['key']}",
            "unlinked_media",
            sev,
            f"{item['category']}: {item['title']}",
            f"{detail}. {item['hint']}",
        ))
    if len(alert_items) > 8:
        extra_cnt = len(alert_items) - 8
        out.append(Condition(
            "unlinked_media:overflow",
            "unlinked_media",
            sev,
            f"{extra_cnt} more unlinked media item(s)",
            "Check System -> Storage Breakdown -> Unlinked Media for the complete list.",
        ))
    return out


def read_cpu_temp() -> Optional[float]:
    from core.telemetry_sampler import read_cpu_temp as _sampler_read_cpu_temp

    return _sampler_read_cpu_temp()


def docker_containers() -> Optional[List[Dict]]:
    try:
        proc = subprocess.run(["docker", "ps", "-a", "--format", "{{json .}}"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    rows = []
    for line in proc.stdout.splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


class AlertEngine:
    """Owns config/state files and the background thread."""

    def __init__(self, config_path: Path, state_path: Path, collect: Callable[["AlertEngine", Dict], List[Condition]]):
        self.config_path = config_path
        self.state_path = state_path
        self.collect = collect
        self.lock = threading.Lock()
        self.thread: Optional[threading.Thread] = None
        self.last_tick: Optional[float] = None
        self.last_results: Dict[str, str] = {}

    def config(self) -> Dict:
        return load_config(self.config_path)

    def state(self) -> Dict:
        return load_json(self.state_path, {})

    def save_config(self, config: Dict) -> None:
        with self.lock:
            save_json(self.config_path, config)

    def tick(self, now: Optional[datetime] = None) -> List[Outgoing]:
        now = now or datetime.now().astimezone()
        config = self.config()
        with self.lock:
            state = self.state()
            try:
                conditions = self.collect(self, state)
            except Exception as exc:  # a broken collector must not stop the others next time
                conditions = []
                state["collector_error"] = str(exc)[:200]
            outgoing = evaluate(config, state, conditions, now)
            channels = state.setdefault("channels", {})
            for msg in outgoing:
                for name, err in deliver(config, msg).items():
                    channels[name] = {"at": now.isoformat(timespec="seconds"), "error": err}
            save_json(self.state_path, state)
        self.last_tick = time.time()
        return outgoing

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return

        def loop():
            time.sleep(30)  # let the rest of the hub start first
            while True:
                try:
                    self.tick()
                except Exception:
                    pass
                time.sleep(TICK_SECONDS)

        self.thread = threading.Thread(target=loop, name="alerts", daemon=True)
        self.thread.start()

