# ADR-0006: Data-Drive Spin-Down Instead of Nightly Server Suspend

## Status
**Proposed** (2026-12-20). A field trial (Phase A) is running on the reference server. This ADR becomes **Accepted** only if the trial meets the success criteria below. If accepted, it partially supersedes [ADR-0003](0003-acpi-s3-sleep-guard-power-automation.md): S3 suspend stays available but is no longer the default.

## Context
[ADR-0003](0003-acpi-s3-sleep-guard-power-automation.md) suspends the whole server to RAM from 00:00 to 06:00. Part of its motivation was to rest the data HDD. Operating it has shown several costs:

* **The server is unreachable for 6 hours.** SMB, Control Hub, Tailscale, downloads and backups all stop. Waking it early needs Wake-on-LAN from an always-on device, which is fragile: the server is often missing from the router's device list while asleep, Windows senders broadcast out the wrong adapter, and USB Ethernet adapters need the whole USB wake chain enabled. See [Wake-on-LAN troubleshooting](../HDD_SPINDOWN_AND_WAKE.md#53-common-reasons-a-wake-packet-does-nothing).
* **Nightly suspend does little for the drive.** One spin cycle a day is negligible wear. On the reference server, the dominant wear signal is the drive's **head-parking count** (`Load_Cycle_Count`) during the day. It was observed rising about 70 times an hour on a 2.5-inch laptop drive already near half of its rated cycles.
* **The data drive is mostly idle.** On the reference server, the OS, Docker and app configs live on the SSD. Only media and photos live on the HDD. Measured disk I/O showed minutes-long stretches with no reads or writes, and most reads are served from the page cache.

## Decision
Replace nightly whole-server suspend with **spin-down of the data drive only**:

1. The server stays on 24/7. The HDD behind `HDD_DATA` enters standby after a long idle timeout (default **60 minutes**) and the kernel spins it up again on the next access (SMB open, playback, app scan), with a 5 to 10 second delay.
2. The nightly S3 suspend is turned **off by default** through the existing `"enabled": false` switch in `/etc/server-suspend.conf` and the Control Hub Sleep Guard. It remains available as an opt-in.
3. **Phase A (trial, no code):** configure spin-down by hand on the reference server, disable suspend, and log drive state for 2 to 3 days. The procedure is in [Field trial](../HDD_SPINDOWN_AND_WAKE.md#8-field-trial-replacing-nightly-sleep-with-spin-down).
4. **Phase B (only if Phase A succeeds):** make spin-down a managed blueprint feature:
   * The installer probes the rotational disk behind `HDD_DATA` (no hardcoded `sdX`, per [hardware neutrality](../../AGENTS.md#13-universal-hardware-neutrality--probing)) and writes a managed `hdparm` entry by `/dev/disk/by-id`, with the timeout from `HDD_SPINDOWN_MINUTES`. It falls back to `hd-idle` for drives that ignore `hdparm`.
   * Control Hub gets a power mode (*Drive spin-down*, *Server sleep*, *Both*) and a drive panel showing spinning or standby, spin-ups per day and head-parking rate. It polls only with commands that never wake a sleeping disk (`hdparm -C`, `smartctl -n standby`).
   * Tests, documentation, and this ADR moved to **Accepted**.

### Success criteria for Phase A
* Fewer than about **10 spin-ups a day** (`Start_Stop_Count` delta).
* Long `standby` stretches in the state log, especially overnight.
* `Load_Cycle_Count` growth clearly slower than before the trial.
* No user-visible problems beyond the first-access spin-up delay.

## Alternatives Considered
* **Keep nightly S3 suspend (status quo):** Rejected as the default. It saves the most power, but the server is unreachable for 6 hours, early wake depends on fragile Wake-on-LAN, and it does not address daytime head parking.
* **Short spin-down timeout (a few minutes):** Rejected. Periodic jobs would cycle the drive many times an hour, which is worse wear than running continuously.
* **Run the HDD continuously with no power management:** Acceptable fallback if Phase A fails. NAS-class drives are designed for it, but laptop drives keep parking their heads.
* **Use both S3 and spin-down:** Supported as an opt-in mode in Phase B for users who want the extra power savings.
* **An always-on device as a wake button:** Kept as an optional add-on, documented in [the guide](../HDD_SPINDOWN_AND_WAKE.md#6-where-can-a-wake-button-live). It is not needed when the server never sleeps.

## Consequences
* **Always reachable:** SMB, Control Hub, remote access, overnight downloads and backups keep working all night. Post-wake recovery of indexers and the media apps is no longer needed every morning.
* **More power used:** the whole machine stays on for 6 extra hours a night (roughly 8 to 12 W on a laptop-class server, about 20 kWh a year). Only the drive's own power (1.5 to 2 W for a 2.5-inch drive) is saved while it is in standby.
* **First-access delay:** the first file opened after an idle hour waits 5 to 10 seconds for the drive to spin up.
* **Discipline required:** anything chatty must live on the SSD. A new job that polls `/data` every few minutes would defeat spin-down, so Phase B must surface the spin-up rate in Control Hub.

## References
* [Drive Spin-Down, Wake-on-LAN & Wake Button](../HDD_SPINDOWN_AND_WAKE.md)
* [ADR-0003: ACPI S3 Suspend with RTC Wake](0003-acpi-s3-sleep-guard-power-automation.md)
* [Power Management & RTC Wake](../POWER_MANAGEMENT_RTCWAKE.md)
* [Storage and Hardlinks](../STORAGE_AND_HARDLINKS.md)
