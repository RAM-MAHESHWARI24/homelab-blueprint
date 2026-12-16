"""
Widget: Alerts (Phase 2B)
Channels, rules, quiet hours and recent alerts. The engine itself lives in
core/alerts.py; this module wires its collectors to the hub's data sources and
exposes the settings to the dashboard.
"""

import json
import shutil
import subprocess
import time
from datetime import datetime

from flask import Blueprint, jsonify, request

from config import (
    ALERTS_CONFIG_FILE,
    ALERTS_STATE_FILE,
    BACKUP_CRON_FILE,
    BACKUP_STALE_HOURS,
    BACKUP_STATUS_FILE,
    DOCTOR_STATUS_FILE,
    HDD_DATA,
    MEDIA_BACKUP_CRON_FILE,
    MEDIA_BACKUP_STATUS_FILE,
    HDD_MEMORIES,
    SERVICES_CATALOG,
    STORAGE_HISTORY_FILE,
    TV_UPDATER_LOG_FILE,
    TV_UPDATER_PY,
    get_tz_abbr,
)
from core import alerts, auth, backup_health, storage_sizes
from widgets import media_activity, media_profiles, storage_hub
from widgets import updates as updates_widget

alerts_bp = Blueprint("alerts", __name__)


def _backup_running() -> bool:
    try:
        res = subprocess.run(["pgrep", "-f", "immich_backup_gdrive.sh"], capture_output=True, text=True, timeout=2)
        return bool(res.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        return False


def _media_backup_running() -> bool:
    try:
        res = subprocess.run(["pgrep", "-f", "media_config_backup.py"], capture_output=True, text=True, timeout=2)
        return bool(res.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        return False


def collect(engine: alerts.AlertEngine, state: dict) -> list:
    """Reads every source once and returns what is wrong right now."""
    config = engine.config()
    conditions = []

    status = backup_health.read_status(BACKUP_STATUS_FILE)
    if status is not None:
        summary = backup_health.summarize(
            status, running=_backup_running(), schedule=backup_health.cron_time(BACKUP_CRON_FILE),
            tz_abbr=get_tz_abbr(), stale_after_hours=BACKUP_STALE_HOURS,
        )
        conditions += alerts.collect_backup(status, summary)
        conditions += alerts.collect_restore_test(status)

    media = backup_health.read_status(MEDIA_BACKUP_STATUS_FILE)
    if media is not None:
        summary = backup_health.summarize(
            media, running=_media_backup_running(),
            schedule=backup_health.cron_time(MEDIA_BACKUP_CRON_FILE, "media_config_backup.py"),
            tz_abbr=get_tz_abbr(), stale_after_hours=BACKUP_STALE_HOURS,
        )
        conditions += alerts.collect_backup(media, summary, what="media")

    mounts = ["/"] + [p for p in (HDD_DATA, HDD_MEMORIES) if p]
    conditions += alerts.collect_disks(config, mounts)

    rows = alerts.docker_containers()
    if rows is not None:
        conditions += alerts.collect_containers(config, rows, SERVICES_CATALOG)

    conditions += alerts.collect_cpu_temp(config, alerts.read_cpu_temp())

    if TV_UPDATER_PY and TV_UPDATER_LOG_FILE:
        conditions += alerts.collect_tv_errors(TV_UPDATER_LOG_FILE, state)

    conditions += alerts.collect_signins(auth.failure_counts(), auth.LOGIN_MAX_FAILURES)

    if config["rules"].get("app_updates", {}).get("enabled", True):
        conditions += alerts.collect_updates(updates_widget.get_updates_report(refresh_mode="due"), state)

    conditions += collect_media(config, state)
    try:
        media_activity.family_collect(config, state)
    except Exception as exc:  # noqa: BLE001 - family news must never stop the admin alerts
        state.setdefault("family", {})["last"] = {"at": datetime.now().astimezone().isoformat(timespec="seconds"),
                                                  "error": str(exc)[:200]}
    return conditions


def _rule_on(config: dict, rule: str) -> bool:
    return config["rules"].get(rule, {}).get("enabled", True)


def _read_doctor_status():
    try:
        with open(DOCTOR_STATUS_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def collect_media(config: dict, state: dict) -> list:
    """Media pipeline rules (plan section 9.8). Each source is skipped when it is not installed;
    the app-history ones are cached in widgets/media_profiles.py, so a tick stays cheap."""
    out = []
    out += alerts.collect_doctor(_read_doctor_status())
    profiles = media_profiles.read_status()
    out += alerts.collect_profile_drift(profiles, time.time())
    if media_profiles._apps():
        if _rule_on(config, "indexer_degraded"):
            out += alerts.collect_indexers(config, media_profiles.indexer_report())
        if _rule_on(config, "library_language_mismatch") or _rule_on(config, "library_tv_incompatible"):
            language = ((profiles or {}).get("settings") or {}).get("language_name") or ""
            out += alerts.collect_imports(media_profiles.recent_imports(), state, language)
    if HDD_DATA and _rule_on(config, "disk_forecast"):
        try:
            data_mount, mount_exists = storage_sizes.resolve_data_mount(HDD_DATA)
            probe_path = data_mount if mount_exists else HDD_DATA
            du = shutil.disk_usage(probe_path)
            forecast = storage_sizes.compute_fill_forecast(STORAGE_HISTORY_FILE, data_mount, du.used, du.total)
            out += alerts.collect_disk_forecast(config, forecast, HDD_DATA)
        except OSError:
            pass
    if HDD_DATA and _rule_on(config, "unlinked_media"):
        out += alerts.collect_unlinked_media(storage_hub.scan_unlinked_media(force=False))
    return out


engine = alerts.AlertEngine(ALERTS_CONFIG_FILE, ALERTS_STATE_FILE, collect)


def start_alerts() -> None:
    engine.start()


def _overview():
    config = engine.config()
    state = engine.state()
    now = datetime.now().astimezone()
    return {
        "config": alerts.masked(config),
        "rules_info": {k: {"title": t, "severity": s} for k, (t, s) in alerts.RULE_INFO.items()},
        "channel_status": state.get("channels", {}),
        "firing": [
            {"key": k, "title": f["title"], "message": f["message"], "severity": f["severity"],
             "since": datetime.fromtimestamp(f["since"]).astimezone().strftime(f"%Y-%m-%d %H:%M {get_tz_abbr()}")}
            for k, f in state.get("firing", {}).items()
        ],
        "history": state.get("history", [])[:30],
        "queued": len(state.get("queue", [])),
        "quiet_now": alerts.in_quiet_hours(config, now),
        "any_channel": any(c.get("enabled") for c in config["channels"].values()),
        "collector_error": state.get("collector_error"),
        "family_status": {
            "last": (state.get("family") or {}).get("last"),
            "history": ((state.get("family") or {}).get("history") or [])[:10],
            "queued": len((state.get("family") or {}).get("queue") or []),
        },
    }


@alerts_bp.route("/api/alerts", methods=["GET"])
def get_alerts():
    return jsonify(_overview())


@alerts_bp.route("/api/alerts/config", methods=["PUT"])
def put_alerts_config():
    try:
        new = alerts.apply_update(engine.config(), request.get_json(silent=True) or {})
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    engine.save_config(new)
    return jsonify(_overview())


@alerts_bp.route("/api/alerts/test", methods=["POST"])
def test_alert_channel():
    """Sends a test message to one channel, using the form's unsaved values when given."""
    body = request.get_json(silent=True) or {}
    channel = body.get("channel")
    if channel not in alerts.SENDERS:
        return jsonify({"error": f"unknown channel {channel!r}"}), 400
    try:
        config = alerts.apply_update(engine.config(), {"channels": body.get("channels") or {}})
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    msg = alerts.Outgoing("info", "Control Hub test alert",
                          f"This is a test from the Control Hub ({datetime.now().strftime('%Y-%m-%d %H:%M')}). Alerts will arrive here.")
    result = alerts.deliver(config, msg, only=channel).get(channel, "not configured")
    return jsonify({"channel": channel, "ok": result == "", "error": result or None})


@alerts_bp.route("/api/alerts/family/test", methods=["POST"])
def test_family_channel():
    """Sends a sample "Ready to watch" message to the family topic or chat, using the form's
    unsaved values when given."""
    body = request.get_json(silent=True) or {}
    try:
        config = alerts.apply_update(engine.config(), {"family": dict(body.get("family") or {}, enabled=False)})
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    msg = alerts.Outgoing("info", "Ready to watch on the TV",
                          "This is a test from the Control Hub. New films and episodes will be announced here.")
    results = alerts.deliver_family(config, msg)
    errors = {k: v for k, v in results.items() if v}
    return jsonify({"ok": not errors, "sent_to": sorted(k for k, v in results.items() if not v),
                    "error": "; ".join(f"{k}: {v}" for k, v in errors.items()) or None})


@alerts_bp.route("/api/alerts/check", methods=["POST"])
def run_alert_check():
    """Evaluates every rule now instead of waiting for the next minute."""
    sent = engine.tick()
    data = _overview()
    data["sent_now"] = [{"title": m.title, "severity": m.severity} for m in sent]
    return jsonify(data)
