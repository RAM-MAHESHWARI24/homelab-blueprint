"""Finding TVs on the LAN: the Add-a-TV scan and TVs whose DHCP address changed."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import tv_updater  # noqa: E402

PROFILES = [
    {"id": "upstairs", "name": "Upstairs", "default_ip": "10.9.8.41", "port": 5555, "match_models": ["mitv-axfr0"]},
    {"id": "garage", "name": "Garage", "default_ip": "10.9.8.60", "port": 5555, "match_models": ["r4"], "paused": True},
]


class _Isolated(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.patches = [
            mock.patch.object(tv_updater, "TARGET_PROFILES", PROFILES),
            mock.patch.object(tv_updater, "TV_PROFILES_FILE", d / "tv_profiles.json"),
            mock.patch.object(tv_updater, "STATE_FILE", d / "state.json"),
            mock.patch.object(tv_updater, "DEVICES_CACHE_FILE", d / "devices_cache.json"),
            mock.patch.object(tv_updater, "DHCP_SUBNET_PREFIX", "10.9.8"),
            mock.patch.object(tv_updater, "DHCP_SCAN_RANGE", (30, 120)),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()


class TestScanLan(_Isolated):
    def test_scan_covers_the_whole_subnet(self):
        """A new TV at .128 is found even when dhcp_scan_range stops at .120."""
        probed = []

        def port_open(ip, port=5555, timeout=0.4):
            probed.append(ip)
            return ip in ("10.9.8.128", "10.9.8.7")

        with mock.patch.object(tv_updater, "is_port_open", side_effect=port_open):
            found = tv_updater.scan_lan_adb_devices()
        self.assertIn("10.9.8.1", probed)
        self.assertIn("10.9.8.254", probed)
        self.assertEqual(sorted(c["ip"] for c in found), ["10.9.8.128", "10.9.8.7"])
        self.assertTrue(all(not c["already_added"] for c in found))


class TestRediscovery(_Isolated):
    def test_moved_tv_is_found_at_its_new_address(self):
        """An up-to-date TV whose address changed is followed, so the dashboard stops calling it offline."""
        tv_updater.save_cached_ips({"upstairs": "10.9.8.41", "garage": "10.9.8.60"})
        models = {"10.9.8.42": "MiTV-AXFR0", "10.9.8.7": ""}
        with mock.patch.object(tv_updater, "is_port_open", side_effect=lambda ip, port=5555, timeout=0.4: ip in models), \
             mock.patch.object(tv_updater, "get_device_model", side_effect=lambda ip, port=5555: models.get(ip, "")):
            state = {"devices": {}}
            moved = tv_updater.rediscover_moved_tvs(state, now=10_000)
        self.assertEqual(moved, ["upstairs"])
        self.assertEqual(tv_updater.load_cached_ips()["upstairs"], "10.9.8.42")
        self.assertEqual(tv_updater.load_cached_ips()["garage"], "10.9.8.60", "a paused TV is left alone")
        self.assertEqual(tv_updater.load_state()["last_rediscovery"], 10_000)

    def test_runs_at_most_once_per_interval(self):
        with mock.patch.object(tv_updater, "is_port_open", return_value=False) as port, \
             mock.patch.object(tv_updater, "discover_online_tvs", return_value=[]) as discover:
            state = {"last_rediscovery": 10_000}
            self.assertEqual(tv_updater.rediscover_moved_tvs(state, now=10_000 + 60), [])
            port.assert_not_called()
            discover.assert_not_called()
            tv_updater.rediscover_moved_tvs(state, now=10_000 + tv_updater.REDISCOVERY_INTERVAL_SEC)
            discover.assert_called_once_with(target_profile_ids=["upstairs"])

    def test_tv_at_its_address_is_not_searched_for(self):
        tv_updater.save_cached_ips({"upstairs": "10.9.8.41"})
        with mock.patch.object(tv_updater, "is_port_open", return_value=True), \
             mock.patch.object(tv_updater, "discover_online_tvs") as discover:
            self.assertEqual(tv_updater.rediscover_moved_tvs({}, now=50_000), [])
            discover.assert_not_called()


if __name__ == "__main__":
    unittest.main()
