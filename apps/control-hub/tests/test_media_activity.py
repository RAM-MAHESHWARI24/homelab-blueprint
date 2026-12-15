"""Media activity feed and family notifications (media pipeline plan section 9.6): one line per
download from Radarr and Sonarr history, the apps' health warnings, downloads waiting for a
manual import, and "Ready to watch on the TV" messages for first imports only."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

CH_DIR = Path(__file__).resolve().parent.parent
if str(CH_DIR) not in sys.path:
    sys.path.insert(0, str(CH_DIR))

from core import alerts  # noqa: E402
from core import media_activity as ma  # noqa: E402

T0 = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc).timestamp()


def iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def movie_rec(rid, kind, ts, did="ABC123", movie_id=7, **extra):
    rec = {"id": rid, "eventType": kind, "date": iso(ts), "downloadId": did, "movieId": movie_id,
           "sourceTitle": "Dune.Part.Two.2024.1080p.BluRay.x265-GRP",
           "movie": {"title": "Dune: Part Two", "year": 2024},
           "quality": {"quality": {"name": "Bluray-1080p"}},
           "languages": [{"id": 26, "name": "Hindi"}, {"id": 1, "name": "English"}],
           "data": {}}
    rec.update(extra)
    return rec


def episode_rec(rid, kind, ts, ep, did="PACK1", season=2, **extra):
    rec = {"id": rid, "eventType": kind, "date": iso(ts), "downloadId": did, "episodeId": 100 + ep, "seriesId": 5,
           "sourceTitle": "Succession.S02.1080p.WEB.x265-GRP", "series": {"title": "Succession"},
           "episode": {"seasonNumber": season, "episodeNumber": ep},
           "quality": {"quality": {"name": "WEBDL-1080p"}}, "languages": [{"id": 1, "name": "English"}], "data": {}}
    rec.update(extra)
    return rec


class TestBuildEvents(unittest.TestCase):
    def test_grab_then_import_is_one_ready_line_with_languages_and_indexer(self):
        grab = movie_rec(1, "grabbed", T0, data={"indexer": "1337x (Prowlarr)",
                                                 "downloadUrl": "http://prowlarr:9696/4/download?apikey=SECRET",
                                                 "nzbInfoUrl": "https://x", "guid": "g"})
        imp = movie_rec(2, "downloadFolderImported", T0 + 600, data={"importedPath": "/data/media/movies/Dune"})
        events = ma.build_events("radarr", [grab, imp])
        self.assertEqual(len(events), 1)
        e = events[0]
        self.assertEqual((e["kind"], e["title"], e["languages"], e["quality"], e["indexer"]),
                         ("imported", "Dune: Part Two (2024)", ["Hindi", "English"], "Bluray-1080p", "1337x"))
        self.assertEqual(e["at"], iso(T0 + 600))
        # Only whitelisted fields leave the module: never a download URL with an API key in it.
        self.assertNotIn("SECRET", repr(events))
        self.assertNotIn("importedPath", repr(events))

    def test_import_next_to_a_deleted_file_is_a_replacement(self):
        recs = [movie_rec(1, "grabbed", T0), movie_rec(2, "movieFileDeleted", T0 + 590, did=None, data={"reason": "Upgrade"}),
                movie_rec(3, "downloadFolderImported", T0 + 600)]
        self.assertEqual(ma.build_events("radarr", recs)[0]["kind"], "replaced")
        far = [movie_rec(2, "movieFileDeleted", T0 - 3 * 86400, did=None), movie_rec(3, "downloadFolderImported", T0)]
        self.assertEqual(ma.build_events("radarr", far)[0]["kind"], "imported")

    def test_season_pack_is_one_line_and_single_episode_keeps_its_number(self):
        pack = [episode_rec(10 + ep, "downloadFolderImported", T0 + ep, ep) for ep in range(1, 11)]
        single = [episode_rec(30, "downloadFolderImported", T0 + 50, 3, did="ONE", season=4)]
        events = ma.build_events("sonarr", pack + single)
        by_title = {e["title"]: e for e in events}
        self.assertEqual(by_title["Succession S02"]["episodes"], 10)
        self.assertEqual(by_title["Succession S04E03"]["episodes"], 1)
        self.assertEqual(events[0]["title"], "Succession S04E03")  # newest first

    def test_latest_state_wins_failed_downloading_and_manual_import(self):
        failed = [movie_rec(1, "grabbed", T0, did="F1"),
                  movie_rec(2, "downloadFailed", T0 + 60, did="F1", data={"message": "Manually marked as failed"})]
        downloading = [movie_rec(3, "grabbed", T0 + 120, did="D1", movie_id=8)]
        manual = [movie_rec(4, "downloadFolderImported", T0 + 180, did="", movie_id=9)]
        ignored = [movie_rec(5, "downloadIgnored", T0 + 200, did="I1"), movie_rec(6, "renamed?", T0, did="X")]
        events = {e["id"]: e for e in ma.build_events("radarr", failed + downloading + manual + ignored)}
        self.assertEqual(events["radarr:F1"]["kind"], "failed")
        self.assertEqual(events["radarr:F1"]["message"], "Manually marked as failed")
        self.assertEqual(events["radarr:D1"]["kind"], "downloading")
        self.assertEqual(events["radarr:h4"]["kind"], "imported")
        self.assertNotIn("radarr:I1", events)
        self.assertNotIn("radarr:X", events)
        retried = failed + [movie_rec(7, "downloadFolderImported", T0 + 900, did="F1")]
        self.assertEqual(ma.build_events("radarr", retried)[0]["kind"], "imported")

    def test_numeric_event_types_and_bad_rows(self):
        self.assertEqual(ma.event_kind("radarr", 3), "imported")
        self.assertEqual(ma.event_kind("sonarr", "5"), "deleted")
        self.assertEqual(ma.event_kind("radarr", 6), "deleted")
        self.assertIsNone(ma.event_kind("radarr", 99))
        self.assertEqual(ma.build_events("radarr", [None, {"eventType": "grabbed"}, "x"]), [])

    def test_merge_sorts_newest_first_and_caps(self):
        a = [{"id": "a", "at_ts": 1}, {"id": "c", "at_ts": 3}]
        b = [{"id": "b", "at_ts": 2}]
        self.assertEqual([e["id"] for e in ma.merge_events(a, b, limit=2)], ["c", "b"])


class TestHealthAndAttention(unittest.TestCase):
    def test_health_keeps_warnings_and_errors(self):
        rows = [{"source": "IndexerStatusCheck", "type": "warning", "message": "Indexers unavailable: TPB"},
                {"source": "UpdateCheck", "type": "notice", "message": "Update available"},
                {"source": "DownloadClientCheck", "type": "error", "message": "Unable to reach qBittorrent"}, "bad"]
        items = ma.health_items("sonarr", rows)
        self.assertEqual([i["level"] for i in items], ["warning", "error"])
        self.assertEqual(ma.health_items("radarr", None), [])

    def test_attention_groups_a_blocked_pack_and_skips_healthy_downloads(self):
        blocked = [{"downloadId": "pack1", "title": "Show.S01", "trackedDownloadState": "importBlocked",
                    "trackedDownloadStatus": "warning", "series": {"title": "Show"},
                    "episode": {"seasonNumber": 1, "episodeNumber": n},
                    "statusMessages": [{"title": "x", "messages": ["Episode was unexpected considering the folder name"]}]}
                   for n in (1, 2)]
        healthy = [{"downloadId": "ok", "trackedDownloadState": "downloading", "trackedDownloadStatus": "ok"}]
        items = ma.attention_items("sonarr", blocked + healthy)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Show S01")
        self.assertEqual(items[0]["episodes"], 2)
        self.assertIn("unexpected", items[0]["message"])
        no_msg = [{"downloadId": "m1", "trackedDownloadState": "importPending", "trackedDownloadStatus": "warning",
                   "movie": {"title": "Heat", "year": 1995}}]
        item = ma.attention_items("radarr", no_msg)[0]
        self.assertEqual((item["title"], item["message"]), ("Heat (1995)", "Needs a manual import in the app"))


def ready(eid, at_ts, app="radarr", kind="imported", title="Dune: Part Two (2024)", episodes=0, langs=("Hindi", "English")):
    return {"id": eid, "app": app, "kind": kind, "title": title, "episodes": episodes, "at_ts": at_ts,
            "languages": list(langs)}


class TestFamilyTick(unittest.TestCase):
    CFG = {"enabled": True, "include_episodes": True}

    def test_first_sight_is_a_baseline_then_new_imports_are_announced_once_settled(self):
        fstate = {}
        old = ready("radarr:OLD", T0 - 3600)
        self.assertEqual(ma.family_tick(self.CFG, fstate, [old], T0, False), [])
        new = ready("radarr:NEW", T0 + 60)
        # Still settling (a pack imports episode by episode)
        self.assertEqual(ma.family_tick(self.CFG, fstate, [old, new], T0 + 120, False), [])
        out = ma.family_tick(self.CFG, fstate, [old, new], T0 + 60 + ma.SETTLE_SECONDS, False)
        self.assertEqual(out, [("Ready to watch on the TV", "Dune: Part Two (2024) · Hindi + English")])
        self.assertEqual(ma.family_tick(self.CFG, fstate, [old, new], T0 + 3600, False), [])

    def test_replacements_downloads_and_episodes_when_off_are_not_news(self):
        fstate = {"started": T0, "seen": []}
        events = [ready("radarr:UP", T0 + 10, kind="replaced"), ready("radarr:DL", T0 + 10, kind="downloading"),
                  ready("sonarr:EP", T0 + 10, app="sonarr", title="Succession S02", episodes=10, langs=())]
        cfg = dict(self.CFG, include_episodes=False)
        self.assertEqual(ma.family_tick(cfg, fstate, events, T0 + 3600, False), [])
        self.assertIn("radarr:UP", fstate["seen"])
        fstate = {"started": T0, "seen": []}
        out = ma.family_tick(self.CFG, fstate, events, T0 + 3600, False)
        self.assertEqual(out, [("Ready to watch on the TV", "Succession S02 (10 episodes)")])

    def test_quiet_hours_hold_then_send_one_digest(self):
        fstate = {"started": T0, "seen": []}
        a = ready("radarr:A", T0 + 10)
        b = ready("radarr:B", T0 + 20, title="Heat (1995)", langs=("English",))
        self.assertEqual(ma.family_tick(self.CFG, fstate, [a, b], T0 + 3600, True), [])
        self.assertEqual(len(fstate["queue"]), 2)
        out = ma.family_tick(self.CFG, fstate, [a, b], T0 + 7200, False)
        self.assertEqual(out[0][0], "Ready to watch on the TV: 2 new")
        self.assertIn("- Heat (1995) · English", out[0][1])
        self.assertEqual(fstate["queue"], [])

    def test_turning_it_off_forgets_the_baseline_and_queue(self):
        fstate = {"started": T0, "seen": ["x"], "queue": ["held"]}
        ma.family_tick({"enabled": False}, fstate, None, T0, False)
        self.assertNotIn("started", fstate)
        self.assertEqual(fstate["queue"], [])


class TestFamilyConfig(unittest.TestCase):
    def test_validation(self):
        base = alerts.apply_update(alerts.DEFAULT_CONFIG, {"channels": {"ntfy": {"topic": "homelab-admin-123456"}}})
        with self.assertRaises(ValueError):
            alerts.apply_update(base, {"family": {"enabled": True}})
        with self.assertRaises(ValueError):
            alerts.apply_update(base, {"family": {"ntfy_topic": "short"}})
        with self.assertRaises(ValueError):
            alerts.apply_update(base, {"family": {"ntfy_topic": "homelab-admin-123456"}})
        with self.assertRaises(ValueError):
            alerts.apply_update(base, {"family": {"telegram_chat_id": "-100123"}})
        ok = alerts.apply_update(base, {"family": {"enabled": True, "ntfy_topic": " family-news-abcdef ", "include_episodes": False}})
        self.assertEqual(ok["family"], {"enabled": True, "ntfy_topic": "family-news-abcdef", "telegram_chat_id": "",
                                        "include_episodes": False})

    def test_family_channels_reuse_the_admin_server_token_and_bot(self):
        cfg = alerts.apply_update(alerts.DEFAULT_CONFIG, {
            "channels": {"ntfy": {"topic": "homelab-admin-123456", "token": "tk", "enabled": False},
                         "telegram": {"bot_token": "1:abc", "chat_id": "42"}},
            "family": {"ntfy_topic": "family-news-abcdef", "telegram_chat_id": "-100777"}})
        chans = alerts.family_channels(cfg)
        self.assertEqual((chans["ntfy"]["topic"], chans["ntfy"]["token"], chans["ntfy"]["enabled"]),
                         ("family-news-abcdef", "tk", True))
        self.assertEqual((chans["telegram"]["chat_id"], chans["telegram"]["bot_token"]), ("-100777", "1:abc"))
        calls = []
        senders = {"ntfy": lambda c, m: (calls.append(("ntfy", c["topic"], m.message)), (True, ""))[1],
                   "telegram": lambda c, m: (calls.append(("telegram", c["chat_id"], m.message)), (False, "HTTP 403"))[1]}
        res = alerts.deliver_family(cfg, alerts.Outgoing("info", "Ready", "Heat"), senders=senders)
        self.assertEqual(res, {"ntfy": "", "telegram": "HTTP 403"})
        self.assertEqual(sorted(c[0] for c in calls), ["ntfy", "telegram"])
        self.assertEqual(alerts.deliver_family(alerts.DEFAULT_CONFIG, alerts.Outgoing("info", "x", "y")),
                         {"family": "not configured"})


class TestWidget(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_token = os.environ.get("CONTROL_HUB_TOKEN")
        os.environ["CONTROL_HUB_TOKEN"] = "activity-test-token-1234567890"
        import server
        from widgets import alerts as alerts_widget
        from widgets import media_activity as widget
        self.widget = widget
        self.alerts_widget = alerts_widget
        widget.clear_cache()
        root = Path(self.tmp.name)
        self.patches = [
            mock.patch.object(alerts_widget.engine, "config_path", root / "alerts.json"),
            mock.patch.object(alerts_widget.engine, "state_path", root / "alerts_state.json"),
        ]
        for p in self.patches:
            p.start()
        self.client = server.create_app().test_client()
        self.h = {"Authorization": "Bearer activity-test-token-1234567890"}

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.widget.clear_cache()
        if self._old_token is None:
            os.environ.pop("CONTROL_HUB_TOKEN", None)
        else:
            os.environ["CONTROL_HUB_TOKEN"] = self._old_token
        self.tmp.cleanup()

    def _fake_get(self, history, health=None, queue=None, fail=()):
        import requests

        def get(url, key, path, params=None, timeout=15):
            app = "radarr" if "7878" in url else "sonarr"
            if (app, path) in fail:
                raise requests.ConnectionError("down")
            if path == "/api/v3/history/since":
                return history.get(app, [])
            if path == "/api/v3/health":
                return (health or {}).get(app, [])
            raise AssertionError(path)
        return get

    def _apps(self):
        return [("radarr", "http://127.0.0.1:7878", "rk"), ("sonarr", "http://127.0.0.1:8989", "sk")]

    def test_endpoint_merges_both_apps_and_drops_internal_fields(self):
        history = {"radarr": [movie_rec(1, "downloadFolderImported", T0)],
                   "sonarr": [episode_rec(2, "downloadFolderImported", T0 + 60, 1)]}
        health = {"sonarr": [{"type": "warning", "message": "Usenet Blackhole is enabled", "source": "x"}]}
        with mock.patch.object(self.widget, "_apps", self._apps), \
                mock.patch.object(self.widget, "_get", self._fake_get(history, health)), \
                mock.patch.object(self.widget.download_doctor, "_arr_queue", lambda app, url, key: []):
            data = self.client.get("/api/media/activity", headers=self.h).get_json()
        self.assertTrue(data["configured"])
        self.assertEqual([e["title"] for e in data["events"]], ["Succession S02E01", "Dune: Part Two (2024)"])
        self.assertNotIn("at_ts", data["events"][0])
        self.assertNotIn("complete", data)
        self.assertEqual(data["health"][0]["message"], "Usenet Blackhole is enabled")
        self.assertEqual(data["errors"], [])
        self.assertEqual(self.client.get("/api/media/activity").status_code, 401)

    def test_unreachable_app_is_reported_not_fatal(self):
        with mock.patch.object(self.widget, "_apps", self._apps), \
                mock.patch.object(self.widget, "_get", self._fake_get({}, fail={("sonarr", "/api/v3/history/since")})), \
                mock.patch.object(self.widget.download_doctor, "_arr_queue", lambda app, url, key: []):
            data = self.widget.build_activity()
        self.assertFalse(data["complete"])
        self.assertIn("Sonarr history: ConnectionError", data["errors"])

    def test_not_configured_without_keys(self):
        with mock.patch.object(self.widget, "_apps", lambda: []):
            self.assertEqual(self.widget.build_activity()["configured"], False)

    def test_family_collect_sends_once_and_never_on_an_incomplete_first_feed(self):
        config = alerts.apply_update(alerts.DEFAULT_CONFIG, {"family": {"enabled": True, "ntfy_topic": "family-news-abcdef"}})
        quiet_off = dict(config, quiet_hours={"enabled": False, "start": "23:00", "end": "07:00"})
        state = {}
        sent = []
        senders = {"ntfy": lambda c, m: (sent.append((c["topic"], m.message)), (True, ""))[1]}
        now = datetime.fromtimestamp(T0, timezone.utc)
        with mock.patch.object(self.widget, "get_activity", lambda: {"configured": True, "complete": False, "events": []}):
            self.assertEqual(self.widget.family_collect(quiet_off, state, now, senders), [])
        self.assertNotIn("started", state["family"])
        feed = {"configured": True, "complete": True, "events": []}
        with mock.patch.object(self.widget, "get_activity", lambda: feed):
            self.widget.family_collect(quiet_off, state, now, senders)          # baseline
            feed["events"] = [ready("radarr:NEW", T0 + 60)]
            later = datetime.fromtimestamp(T0 + 600, timezone.utc)
            self.assertEqual(self.widget.family_collect(quiet_off, state, later, senders), ["Ready to watch on the TV"])
            self.assertEqual(self.widget.family_collect(quiet_off, state, later, senders), [])
        self.assertEqual(sent, [("family-news-abcdef", "Dune: Part Two (2024) · Hindi + English")])
        self.assertIsNone(state["family"]["last"]["error"])
        self.assertEqual(state["family"]["history"][0]["message"], "Dune: Part Two (2024) · Hindi + English")

    def test_family_settings_status_and_test_message_through_the_alerts_api(self):
        res = self.client.put("/api/alerts/config", headers=self.h, json={"family": {"enabled": True}})
        self.assertEqual(res.status_code, 400)
        res = self.client.put("/api/alerts/config", headers=self.h,
                              json={"family": {"enabled": True, "ntfy_topic": "family-news-abcdef"}})
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data["config"]["family"]["enabled"])
        self.assertEqual(data["family_status"], {"last": None, "history": [], "queued": 0})
        calls = []
        fake = lambda c, m: (calls.append((c["topic"], m.title)), (True, ""))[1]  # noqa: E731
        with mock.patch.dict(alerts.SENDERS, {"ntfy": fake}):
            out = self.client.post("/api/alerts/family/test", headers=self.h,
                                   json={"family": {"ntfy_topic": "family-other-abcdef"}}).get_json()
        self.assertEqual((out["ok"], out["sent_to"]), (True, ["ntfy"]))
        self.assertEqual(calls, [("family-other-abcdef", "Ready to watch on the TV")])
        bad = self.client.post("/api/alerts/family/test", headers=self.h, json={"family": {"ntfy_topic": "x"}})
        self.assertEqual(bad.status_code, 400)

    def test_family_role_may_read_the_feed(self):
        from core import auth
        self.assertIn("/api/media/activity", auth.FAMILY_ALLOWED_GET_PATHS)


if __name__ == "__main__":
    unittest.main()
