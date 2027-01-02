# Power Management & Scheduled S3 Suspend / RTC Wake Blueprint ⚡

## 1. Overview
Running a home server 24/7 when all household members are asleep wastes electricity and generates unnecessary heat. This blueprint implements an automated **Suspend-to-RAM (S3)** routine that reduces power consumption to **<1.2 Watts** between 12:00 AM and 06:00 AM.

## 2. Dynamic Safety Guards
Rather than blindly suspending the system, `/usr/local/sbin/server-suspend.sh` checks live system state before sleep:
1. **Active Backup Detection:**
   ```bash
   pgrep -f "immich_backup_gdrive.sh" || pgrep -f "rclone sync" || pgrep -f "pg_dumpall"
   ```
   If a database snapshot or cloud backup is running, suspend is automatically deferred until the following check.
2. **One-Off Shift Buttons (`/run/server-suspend.override`):**
   Users can delay sleep by `+1h` or `+2h` from Control Hub. The script respects the override and automatically clears it upon waking up.
3. **Inhibition Toggle (`/run/server-suspend.skip`):**
   A simple touch flag disables sleep for the night.

## 3. Hardware RTC Wake Mechanism
The Linux kernel alarm is armed using `/usr/sbin/rtcwake`:
```bash
/usr/sbin/rtcwake -m mem -s 21600
```
This suspends the OS to RAM and programs the motherboard hardware Real-Time Clock to wake up the system precisely 6 hours later (06:00 AM).

## 4. Post-Wake Self-Healing Routine
When the system resumes from S3:
1. Pings public DNS (`1.1.1.1`) up to 30s until network link and DHCP recover.
2. Waits 5 seconds for daemon sockets to bind.
3. **Prowlarr Reset:** Calls `/api/v1/indexer/testall` to reset any backoff penalty timers accumulated during sleep.
4. **Sonarr/Radarr Sync:** Triggers `CheckHealth` and `RssSync` commands to immediately pick up any new releases uploaded overnight.

## 5. Dry-Run Testing & CI Simulation Mode
To test suspension deferral, override parsing, and duration calculation in CI or regression harnesses without invoking hardware Real-Time Clock sleep:
```bash
/usr/local/sbin/server-suspend.sh --dry-run
# or
DRY_RUN=1 /usr/local/sbin/server-suspend.sh
```

In test environments, all default file paths can be redirected to isolated sandbox paths via environment variables:
* `SERVER_SUSPEND_LOG`: Destination log file (default: `/var/log/server-suspend.log`)
* `SERVER_SUSPEND_SKIP`: Inhibition flag (default: `/run/server-suspend.skip`)
* `SERVER_SUSPEND_OVERRIDE`: Temporary override config (default: `/run/server-suspend.override`)
* `SERVER_SUSPEND_CONF`: Permanent schedule config (default: `/etc/server-suspend.conf`)

## 6. Laptop Host Battery Policy (UPower)
When running the homelab on a laptop, Ubuntu's default `/etc/UPower/UPower.conf` sets `CriticalPowerAction=HybridSleep`. During a prolonged power outage, once the battery hits `PercentageAction` (default `2%`):
1. `systemd-logind` attempts `hybrid-sleep` (write RAM image to swap, then suspend).
2. On hosts where swap is smaller than RAM, the kernel fails with `PM: Image saving failed: -28` (`No space left on device`).
3. `systemd-sleep` falls back to deep `suspend`, leaving the server unresponsive even if power returns until it is manually woken or hard-rebooted.

To avoid this, the blueprint includes [99-homelab-poweroff.conf](../system/power/99-homelab-poweroff.conf):
```ini
[UPower]
CriticalPowerAction=PowerOff
```

### Automatic & Manual Application
* **Installer (`setup/installer/deployer.py`):** Detects any `Battery` device under `/sys/class/power_supply/` and installs `99-homelab-poweroff.conf` to `/etc/UPower/UPower.conf.d/` (`0644`), then runs `systemctl try-restart upower.service`. Desktop/VM hosts without a battery are left untouched.
* **Manual install on an existing laptop server:**
  ```bash
  sudo cp system/power/99-homelab-poweroff.conf /etc/UPower/UPower.conf.d/
  sudo chmod 0644 /etc/UPower/UPower.conf.d/99-homelab-poweroff.conf
  sudo systemctl try-restart upower.service
  ```
* **Lid-close note:** If the laptop runs with its lid closed, also set `HandleLidSwitch=ignore` in `/etc/systemd/logind.conf` (or a drop-in under `/etc/systemd/logind.conf.d/`).
* **Auto power-on note:** After a clean `PowerOff`, most consumer laptops require pressing the power button once wall power returns (unless the BIOS exposes an **AC Recovery / Power on AC** option). With a clean shutdown, the next boot starts fresh and acquires DHCP cleanly.

