"""Release profiles card, the per-title "1080p Family" switch (media pipeline plan section 9.3)
and the media alert rules (section 9.8): the status file the hub reads, Check now / Re-apply
through the root helper, preference edits through homelab-config-apply, the Radarr/Sonarr
editor calls behind the switch, and each new alert collector."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

CH_DIR = Path(__file__).resolve().parent.parent
if str(CH_DIR) not in sys.path:
    sys.path.insert(0, str(CH_DIR))

import requests  # noqa: E402

import server  # noqa: E402
from core import alerts  # noqa: E402
from widgets import alerts as alerts_widget  # noqa: E402
from widgets import download_doctor as dd  # noqa: E402
from widgets import media_hub  # noqa: E402
from widgets import media_profiles as mp  # noqa: E402


def iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


STATUS = {
    "schema": 1, "pack_version": 1, "checked_at": None, "check_ok": True, "in_sync": False, "drift_since": None,
    "settings": {"enabled": True, "language_name": "Hindi", "default_profile": "compact", "default_profile_name": "1080p Compact",
                 "codecs": ["hevc"], "seeding": "while-it-helps", "stuck_downloads": "replace"},
    "choices": {"languages": ["Hindi", "Tamil"], "default_profiles": {"compact": "1080p Compact", "family": "1080p Family"}},
    "changes": [{"app": "radarr", "change": "update profile 1080p Compact", "detail": ["minimum score: 0 -> 100"]}],
    "findings": [{"app": "sonarr", "kind": "blackhole", "message": "Usenet Blackhole is enabled", "hint": "Remove it."}],
    "errors": [], "notes": [], "last_apply": None,
}


class FakeResponse:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._payload = payload
        self.content = b"" if payload is None else json.dumps(payload).encode()
        self.ok = status < 400

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.state = root / "media-profiles"
        self.state.mkdir()
        self.status_file = self.state / "status.json"
        self.helper = root / "homelab-media-profiles"
        self._orig = os.environ.get("CONTROL_HUB_TOKEN")
        os.environ["CONTROL_HUB_TOKEN"] = "profiles-test-token"
        self.client = server.create_app().test_client()
        self.headers = {"Authorization": "Bearer profiles-test-token"}
        patches = [mock.patch.object(mp, "MEDIA_PROFILES_STATUS_FILE", str(self.status_file)),
                   mock.patch.object(mp, "MEDIA_PROFILES_HELPER", str(self.helper)),
                   mock.patch.object(mp, "RADARR_API_KEY", "rk"), mock.patch.object(mp, "RADARR_URL", "http://127.0.0.1:7878"),
                   mock.patch.object(mp, "SONARR_API_KEY", "sk"), mock.patch.object(mp, "SONARR_URL", "http://127.0.0.1:8989"),
                   mock.patch.object(dd, "RADARR_API_KEY", "rk"), mock.patch.object(dd, "SONARR_API_KEY", "sk")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        mp.clear_cache()
        dd.clear_cache()

    def tearDown(self) -> None:
        self.tmp.cleanup()
        if self._orig is None:
            os.environ.pop("CONTROL_HUB_TOKEN", None)
        else:
            os.environ["CONTROL_HUB_TOKEN"] = self._orig

    def write_status(self, **kw):
        data = dict(STATUS, **dict({"checked_at": iso(time.time())}, **kw))
        self.status_file.write_text(json.dumps(data), encoding="utf-8")
        return data


class TestStatusRoute(Base):
    def test_not_installed(self):
        data = self.client.get("/api/media/profiles", headers=self.headers).get_json()
        self.assertFalse(data["configured"])
        self.assertFalse(data["can_run"])

    def test_status_running_and_stale(self):
        self.write_status(checked_at=iso(time.time() - 4 * 3600))
        self.helper.write_text("#!/bin/sh\n", encoding="utf-8")
        (self.state / "running.json").write_text(json.dumps({"action": "apply", "started_at": iso(time.time() - 30)}), encoding="utf-8")
        data = self.client.get("/api/media/profiles", headers=self.headers).get_json()
        self.assertTrue(data["configured"])
        self.assertTrue(data["stale"])
        self.assertTrue(data["can_run"])
        self.assertEqual(data["running"]["action"], "apply")
        self.assertEqual(data["status"]["findings"][0]["kind"], "blackhole")
        self.assertEqual(data["profiles"]["family"], "1080p Family")

    def test_leftover_running_marker_is_ignored(self):
        self.write_status()
        (self.state / "running.json").write_text(json.dumps({"action": "apply", "started_at": iso(time.time() - 7200)}), encoding="utf-8")
        self.assertIsNone(self.client.get("/api/media/profiles", headers=self.headers).get_json()["running"])

    def test_requires_auth(self):
        self.assertEqual(self.client.get("/api/media/profiles").status_code, 401)


class TestJobs(Base):
    def test_helper_missing(self):
        res = self.client.post("/api/media/profiles/apply", headers=self.headers)
        self.assertEqual(res.status_code, 503)

    def test_apply_starts_the_helper_detached(self):
        self.helper.write_text("#!/bin/sh\n", encoding="utf-8")
        with mock.patch.object(mp.subprocess, "Popen") as popen, mock.patch.object(mp.os, "geteuid", create=True, return_value=1000):
            res = self.client.post("/api/media/profiles/apply", headers=self.headers)
        self.assertEqual(res.status_code, 202)
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd, ["sudo", "-n", str(self.helper), "apply"])
        self.assertTrue(popen.call_args.kwargs["start_new_session"])

    def test_check_refused_while_running(self):
        self.helper.write_text("#!/bin/sh\n", encoding="utf-8")
        (self.state / "running.json").write_text(json.dumps({"action": "check", "started_at": iso(time.time())}), encoding="utf-8")
        with mock.patch.object(mp.subprocess, "Popen") as popen:
            res = self.client.post("/api/media/profiles/check", headers=self.headers)
        self.assertEqual(res.status_code, 409)
        popen.assert_not_called()


class TestPreferences(Base):
    def put(self, body):
        return self.client.put("/api/media/profiles/preferences", headers=self.headers, json=body)

    def test_empty_body_rejected(self):
        self.assertEqual(self.put({"colour": "blue"}).status_code, 400)

    def test_saves_through_config_apply_and_reapplies(self):
        self.write_status()
        result = {"ok": True, "changes": [{"field": "media_seeding", "old": "while-it-helps", "new": "off"}]}
        with mock.patch.object(mp.config_center, "_config_apply_available", return_value=True), \
             mock.patch.object(mp.config_center, "_run_config_apply", return_value=result) as run, \
             mock.patch.object(mp, "start_job", return_value=(True, "started")) as job:
            data = self.put({"seeding": "off", "language": "Hindi", "ignored": 1}).get_json()
        self.assertTrue(data["success"])
        self.assertEqual(run.call_args.args[:2], ("apply", {"media_seeding": "off", "media_second_language": "Hindi"}))
        job.assert_called_once_with("apply")
        self.assertIn("Re-applying", data["notes"][0])

    def test_validation_errors_are_passed_on(self):
        result = {"ok": False, "error": "family needs a language", "errors": ["family needs a language"]}
        with mock.patch.object(mp.config_center, "_config_apply_available", return_value=True), \
             mock.patch.object(mp.config_center, "_run_config_apply", return_value=result), \
             mock.patch.object(mp, "start_job") as job:
            res = self.put({"default_profile": "family", "language": ""})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.get_json()["errors"], ["family needs a language"])
        job.assert_not_called()

    def test_no_change_no_reapply(self):
        with mock.patch.object(mp.config_center, "_config_apply_available", return_value=True), \
             mock.patch.object(mp.config_center, "_run_config_apply", return_value={"ok": True, "changes": []}), \
             mock.patch.object(mp, "start_job") as job:
            self.assertTrue(self.put({"seeding": "off"}).get_json()["success"])
        job.assert_not_called()

    def test_new_default_profile_reaches_seerr(self):
        self.write_status()
        result = {"ok": True, "changes": [{"field": "media_default_profile", "old": "compact", "new": "family"}]}
        with mock.patch.object(mp.config_center, "_config_apply_available", return_value=True), \
             mock.patch.object(mp.config_center, "_run_config_apply", return_value=result), \
             mock.patch.object(mp, "start_job", return_value=(True, "started")), \
             mock.patch.object(mp, "_seerr_default", return_value="Seerr now requests 1080p Family by default.") as seerr:
            data = self.put({"default_profile": "family"}).get_json()
        seerr.assert_called_once_with("1080p Family")
        self.assertIn("Seerr now requests 1080p Family by default.", data["notes"])

    def test_helper_missing(self):
        with mock.patch.object(mp.config_center, "_config_apply_available", return_value=False):
            self.assertEqual(self.put({"seeding": "off"}).status_code, 503)


class TestSeerrDefault(Base):
    def test_updates_the_default_servers(self):
        calls = []

        def fake_get(url, headers=None, timeout=None):
            return FakeResponse(200, [{"id": 0, "name": "Radarr", "is4k": False, "activeProfileId": 9, "activeProfileName": "1080p Compact"}]
                                if url.endswith("/radarr") else [])

        def fake_put(url, json=None, headers=None, timeout=None):
            calls.append((url, json))
            return FakeResponse(200, json)

        def fake_arr(method, url, **kw):
            return FakeResponse(200, [{"id": 9, "name": "1080p Compact"}, {"id": 12, "name": "1080p Family"}])

        with mock.patch.object(mp, "SEERR_API_KEY", "sek"), mock.patch.object(mp.requests, "get", side_effect=fake_get), \
             mock.patch.object(mp.requests, "put", side_effect=fake_put), mock.patch.object(mp.requests, "request", side_effect=fake_arr):
            note = mp._seerr_default("1080p Family")
        self.assertEqual(note, "Seerr now requests 1080p Family by default.")
        url, body = calls[0]
        self.assertTrue(url.endswith("/api/v1/settings/radarr/0"))
        self.assertEqual((body["activeProfileId"], body["activeProfileName"]), (12, "1080p Family"))


class TestTitleSwitch(Base):
    def arr(self, profiles=None, fail_put=False):
        calls = []
        profiles = profiles if profiles is not None else [{"id": 9, "name": "1080p Compact"}, {"id": 12, "name": "1080p Family"}]

        def fake(method, url, params=None, json=None, headers=None, timeout=None):
            calls.append((method, url.split("/api/v3")[-1], json))
            if url.endswith("/qualityprofile"):
                return FakeResponse(200, profiles)
            if method == "PUT" and fail_put:
                return FakeResponse(404, {"message": "not found"})
            return FakeResponse(202, {"id": 1})
        return calls, fake

    def test_movie_to_family_and_search(self):
        self.write_status()
        calls, fake = self.arr()
        with mock.patch.object(mp.requests, "request", side_effect=fake):
            res = self.client.post("/api/media/titles/movie/44/profile", headers=self.headers, json={"profile": "family"})
        data = res.get_json()
        self.assertEqual(res.status_code, 200, data)
        self.assertEqual((data["profile"], data["searched"], data["via"]), ("1080p Family", True, "radarr"))
        self.assertIn(("PUT", "/movie/editor", {"movieIds": [44], "qualityProfileId": 12}), calls)
        self.assertIn(("POST", "/command", {"name": "MoviesSearch", "movieIds": [44]}), calls)

    def test_series_to_compact_without_search(self):
        calls, fake = self.arr()
        with mock.patch.object(mp.requests, "request", side_effect=fake):
            res = self.client.post("/api/media/titles/series/7/profile", headers=self.headers, json={"profile": "compact", "search": False})
        self.assertEqual(res.status_code, 200)
        self.assertIn(("PUT", "/series/editor", {"seriesIds": [7], "qualityProfileId": 9}), calls)
        self.assertFalse(any(c[1] == "/command" for c in calls))

    def test_family_missing_without_language(self):
        _, fake = self.arr(profiles=[{"id": 9, "name": "1080p Compact"}])
        with mock.patch.object(mp.requests, "request", side_effect=fake):
            res = self.client.post("/api/media/titles/movie/44/profile", headers=self.headers, json={"profile": "family"})
        self.assertEqual(res.status_code, 409)
        self.assertIn("second audio language", res.get_json()["error"])

    def test_bad_input(self):
        self.assertEqual(self.client.post("/api/media/titles/book/1/profile", headers=self.headers, json={"profile": "family"}).status_code, 400)
        self.assertEqual(self.client.post("/api/media/titles/movie/1/profile", headers=self.headers, json={"profile": "4k"}).status_code, 400)

    def test_unknown_title(self):
        _, fake = self.arr(fail_put=True)
        with mock.patch.object(mp.requests, "request", side_effect=fake):
            res = self.client.post("/api/media/titles/movie/999/profile", headers=self.headers, json={"profile": "family"})
        self.assertEqual(res.status_code, 404)


class TestTitleSearch(Base):
    def test_search_and_family_list_with_counts(self):
        movies = [{"id": 1, "title": "Sholay", "year": 1975, "qualityProfileId": 12, "hasFile": True},
                  {"id": 2, "title": "Goldfinger", "year": 1964, "qualityProfileId": 9, "hasFile": True}]
        series = [{"id": 7, "title": "Succession", "qualityProfileId": 9, "statistics": {"episodeFileCount": 10}}]

        def fake(method, url, params=None, json=None, headers=None, timeout=None):
            if url.endswith("/qualityprofile"):
                return FakeResponse(200, [{"id": 9, "name": "1080p Compact"}, {"id": 12, "name": "1080p Family"}])
            return FakeResponse(200, movies if url.endswith("/movie") else series)

        def fake_get(url, params=None, headers=None, timeout=None):
            return FakeResponse(200, [{"id": 9, "name": "1080p Compact"}, {"id": 12, "name": "1080p Family"}])

        with mock.patch.object(mp.requests, "request", side_effect=fake), mock.patch.object(dd.requests, "get", side_effect=fake_get):
            fam = self.client.get("/api/media/titles?profile=family", headers=self.headers).get_json()
            found = self.client.get("/api/media/titles?q=succ", headers=self.headers).get_json()
        self.assertEqual([i["title"] for i in fam["items"]], ["Sholay"])
        self.assertEqual(fam["counts"], {"compact": 2, "family": 1})
        self.assertEqual(found["items"][0], {"kind": "series", "id": 7, "title": "Succession", "year": None,
                                             "profile": "1080p Compact", "profile_slug": "compact", "has_file": True})


class TestSwitchTargets(unittest.TestCase):
    def test_queue_rows_carry_the_title_id(self):
        rec = {"_app": "sonarr", "downloadId": "AB" * 20, "series": {"id": 7, "title": "Succession", "qualityProfileId": 9},
               "episode": {"seasonNumber": 1, "episodeNumber": 1}}
        (row,) = dd.build_queue({}, {"protect": [], "extend": {}}, [], [rec], {"sonarr": {9: "1080p Compact"}})
        self.assertEqual((row["title_kind"], row["title_id"], row["profile"]), ("series", 7, "1080p Compact"))

    def test_wanted_items_carry_id_and_profile(self):
        missing = {"records": [{"seriesId": 53, "seasonNumber": 1, "episodeNumber": 2,
                                "series": {"title": "Bhay", "qualityProfileId": 9}}]}

        def fake_get(url, headers=None, params=None, timeout=4.0):
            return (200, missing) if "wanted" in url else (200, [])

        with mock.patch.object(media_hub, "_api_get", side_effect=fake_get):
            _, _, wanted = media_hub._arr_calendar_and_wanted("http://127.0.0.1:8989", "sk", "tv")
        self.assertEqual(wanted[0]["title_kind"], "series")
        self.assertEqual(wanted[0]["title_id"], 53)
        self.assertEqual(wanted[0]["profile_id"], 9)


# ------------------------------------------------------------------ alert rules (section 9.8)
CONFIG = alerts.load_config(Path("/nonexistent/alerts.json"))


class TestDoctorAndDriftRules(unittest.TestCase):
    def test_needs_attention_and_breaker(self):
        out = alerts.collect_doctor({"needs_attention": ["Goldfinger (1964)"], "breaker": True,
                                     "grace": "circuit breaker: 6 of 8 torrents turned bad at once"})
        rules = sorted(c.rule for c in out)
        self.assertEqual(rules, ["download_doctor_paused", "download_needs_attention"])
        self.assertIn("6 of 8", next(c for c in out if c.rule == "download_doctor_paused").message)
        self.assertEqual(alerts.collect_doctor(None), [])
        self.assertEqual(alerts.collect_doctor({"needs_attention": [], "breaker": False}), [])

    def test_drift_fires_after_an_hour(self):
        now = time.time()
        status = dict(STATUS, drift_since=iso(now - 1800))
        self.assertEqual(alerts.collect_profile_drift(status, now), [])
        status["drift_since"] = iso(now - 4000)
        (c,) = alerts.collect_profile_drift(status, now)
        self.assertEqual(c.rule, "profile_drift")
        self.assertIn("update profile 1080p Compact", c.message)
        self.assertIn("Usenet Blackhole", c.message)

    def test_no_drift_alert_when_in_sync_or_switched_off(self):
        now = time.time()
        self.assertEqual(alerts.collect_profile_drift(dict(STATUS, in_sync=True, drift_since=None), now), [])
        off = dict(STATUS, drift_since=iso(now - 9000), settings={"enabled": False})
        self.assertEqual(alerts.collect_profile_drift(off, now), [])


class TestIndexerRule(unittest.TestCase):
    def grabs(self, indexer, n, start=0):
        return [{"download_id": f"{indexer}{i}", "indexer": indexer, "date": f"2026-11-{10 + (i % 18):02d}T00:00:{i:02d}Z"}
                for i in range(start, start + n)]

    def test_low_import_rate_fires(self):
        grabs = self.grabs("Bad", 10) + self.grabs("Good", 10)
        imported = {"Bad0", "Bad1"} | {f"Good{i}" for i in range(9)}
        out = alerts.collect_indexers(CONFIG, {"grabs": grabs, "imported": imported, "queued": set(), "prowlarr": []})
        self.assertEqual([c.key for c in out], ["indexer_degraded:Bad"])
        self.assertIn("2 of its last 10", out[0].message)

    def test_queued_and_small_samples_do_not_count(self):
        grabs = self.grabs("New", 4) + self.grabs("Busy", 8)
        queued = {f"Busy{i}" for i in range(6)}
        out = alerts.collect_indexers(CONFIG, {"grabs": grabs, "imported": set(), "queued": queued, "prowlarr": []})
        self.assertEqual(out, [], "4 grabs, and 2 finished grabs, are too few to judge")

    def test_season_pack_counts_once(self):
        grabs = [{"download_id": "PACK", "indexer": "TPB", "date": "2026-11-20T00:00:00Z"}] * 10 + self.grabs("TPB", 4)
        out = alerts.collect_indexers(CONFIG, {"grabs": grabs, "imported": {"PACK"}, "queued": set(), "prowlarr": []})
        self.assertEqual(len(out), 1)
        self.assertIn("1 of its last 5", out[0].message)

    def test_prowlarr_failures(self):
        out = alerts.collect_indexers(CONFIG, {"grabs": [], "imported": set(), "queued": set(),
                                               "prowlarr": [{"indexer": "1337x", "disabled_till": "2026-11-29T10:00:00Z"}]})
        self.assertEqual(out[0].key, "indexer_failing:1337x")


class TestImportRules(unittest.TestCase):
    def rec(self, rid, langs, original="English", formats=(), app="radarr", did=None, title="Film (2020)"):
        return {"app": app, "id": rid, "download_id": did or f"D{rid}", "title": title, "release": f"Film.{rid}",
                "languages": list(langs), "formats": list(formats), "original_language": original}

    def test_first_sight_replays_nothing(self):
        state = {}
        self.assertEqual(alerts.collect_imports([self.rec(5, ["German"])], state, "Hindi"), [])
        self.assertEqual(state["media_imports"], {"radarr": 5})

    def test_language_mismatch_and_matches(self):
        state = {"media_imports": {"radarr": 1}}
        records = [self.rec(2, ["German"]),                       # neither English nor Hindi
                   self.rec(3, ["Hindi"]),                        # a Hindi dub is fine
                   self.rec(4, ["English", "Hindi"]),
                   self.rec(5, ["Unknown"]),                      # cannot tell: no alert
                   self.rec(6, ["Hindi"], original="Hindi")]
        out = alerts.collect_imports(records, state, "Hindi")
        self.assertEqual([c.key for c in out], ["import_lang:radarr:D2"])
        self.assertTrue(out[0].event)
        self.assertIn("German", out[0].message)
        self.assertEqual(state["media_imports"]["radarr"], 6)
        self.assertEqual(alerts.collect_imports(records, state, "Hindi"), [], "each import is reported once")

    def test_tv_incompatible_and_season_pack_once(self):
        state = {"media_imports": {"sonarr": 10}}
        records = [self.rec(11 + i, ["English"], formats=["Res · 1080p", "Compat · DV w/o HDR fallback"], app="sonarr", did="PACK")
                   for i in range(8)]
        out = alerts.collect_imports(records, state, "")
        self.assertEqual([c.rule for c in out], ["library_tv_incompatible"])

    def test_av1(self):
        state = {"media_imports": {"radarr": 0}}
        (c,) = alerts.collect_imports([self.rec(1, ["English"], formats=["Compat · AV1"])], state, "Hindi")
        self.assertEqual(c.rule, "library_tv_incompatible")


class TestDiskForecastRule(unittest.TestCase):
    def test_fires_within_the_window(self):
        f = {"ready": True, "days_until_full": 12.4, "daily_delta_gb": 35.2, "window_days": 9}
        (c,) = alerts.collect_disk_forecast(CONFIG, f, "/mnt/hdd/data")
        self.assertIn("12 days", c.message)

    def test_quiet_when_far_short_or_unready(self):
        for f in ({"ready": True, "days_until_full": 90, "window_days": 9},
                  {"ready": True, "days_until_full": 5, "window_days": 1},
                  {"ready": True, "days_until_full": None, "window_days": 20},
                  {"ready": False}):
            self.assertEqual(alerts.collect_disk_forecast(CONFIG, f, "/mnt"), [], f)

    def test_days_setting(self):
        config = alerts.apply_update(CONFIG, {"rules": {"disk_forecast": {"days": 10}}})
        f = {"ready": True, "days_until_full": 12, "daily_delta_gb": 1, "window_days": 9}
        self.assertEqual(alerts.collect_disk_forecast(config, f, "/mnt"), [])


class TestCollectMedia(unittest.TestCase):
    def test_wires_every_source(self):
        now = time.time()
        with mock.patch.object(alerts_widget, "_read_doctor_status", return_value={"needs_attention": ["X"], "breaker": False}), \
             mock.patch.object(mp, "read_status", return_value=dict(STATUS, drift_since=iso(now - 7200))), \
             mock.patch.object(mp, "_apps", return_value={"radarr": ("u", "k")}), \
             mock.patch.object(mp, "indexer_report", return_value={"grabs": [], "imported": set(), "queued": set(),
                                                                   "prowlarr": [{"indexer": "1337x"}]}), \
             mock.patch.object(mp, "recent_imports", return_value=[]), \
             mock.patch.object(alerts_widget, "HDD_DATA", ""):
            out = alerts_widget.collect_media(CONFIG, {})
        self.assertEqual(sorted(c.rule for c in out), ["download_needs_attention", "indexer_degraded", "profile_drift"])

    def test_disabled_rules_fetch_nothing(self):
        config = alerts.apply_update(CONFIG, {"rules": {"indexer_degraded": {"enabled": False},
                                                        "library_language_mismatch": {"enabled": False},
                                                        "library_tv_incompatible": {"enabled": False}}})
        with mock.patch.object(alerts_widget, "_read_doctor_status", return_value=None), \
             mock.patch.object(mp, "read_status", return_value=None), \
             mock.patch.object(mp, "_apps", return_value={"radarr": ("u", "k")}), \
             mock.patch.object(mp, "indexer_report") as ix, mock.patch.object(mp, "recent_imports") as imp, \
             mock.patch.object(alerts_widget, "HDD_DATA", ""):
            self.assertEqual(alerts_widget.collect_media(config, {}), [])
        ix.assert_not_called()
        imp.assert_not_called()

    def test_new_rules_have_defaults_and_info(self):
        for rule in ("download_needs_attention", "download_doctor_paused", "profile_drift", "indexer_degraded",
                     "library_language_mismatch", "library_tv_incompatible", "disk_forecast", "unlinked_media"):
            self.assertIn(rule, alerts.DEFAULT_CONFIG["rules"])
            self.assertIn(rule, alerts.RULE_INFO)


if __name__ == "__main__":
    unittest.main()
