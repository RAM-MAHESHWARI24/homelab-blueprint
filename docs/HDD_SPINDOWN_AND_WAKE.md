# Drive Spin-Down, Wake-on-LAN, and a Wake Button

This guide covers three related questions:

1. Does putting the server to sleep at night protect the hard drive?
2. Can the data drive sleep on its own when idle and wake when someone opens a file?
3. How do you wake a sleeping server on demand, and where can a "Wake" button live?

It complements the [Power Management & RTC Wake](POWER_MANAGEMENT_RTCWAKE.md) guide, which describes the nightly S3 suspend, and [ADR-0003](adr/0003-acpi-s3-sleep-guard-power-automation.md), which records why we chose it.

---

## 1. Does nightly sleep protect the drive?

Partly. The nightly suspend mostly saves power and noise. It does little for the drive's lifespan.

| Effect | Impact on the drive |
|---|---|
| Fewer running hours (6 h a night is about 25% fewer) | Small benefit: less bearing and motor wear |
| Cooler nights | Small benefit |
| One spin-down and spin-up a day | Negligible cost: drives are rated for tens of thousands of start/stop cycles |
| Many spin-downs a day | **Harmful.** Each cycle adds wear and parks the heads. |

What actually keeps a drive healthy:

* **Temperature** steady and below about 45 °C, with airflow over the drive.
* **No vibration or knocks**, especially while it is spinning.
* **Clean power.** A UPS protects against power cuts during writes.
* **SMART monitoring**, so you see reallocated or pending sectors early (`sudo smartctl -a /dev/<disk>`).
* **Backups.** No power setting replaces a second copy of irreplaceable data such as family photos.

**Conclusion:** the nightly suspend is fine to keep for the power savings. Keeping the server on 24/7 is also fine for the drive. NAS-class drives are designed to run continuously.

---

## 2. Drive spin-down: the drive sleeps, the server stays on

Instead of suspending the whole machine, you can let only the HDD spin down after a period of inactivity:

* The server stays on, so SMB, Control Hub, Tailscale and downloads stay reachable.
* After N minutes without disk I/O, the HDD stops spinning (about 5 to 8 W saved per drive).
* **Any access wakes it automatically.** Opening a file over SMB, starting a movie or an app reading `/data` all spin the drive up through the kernel. No button and no Wake-on-LAN are needed.
* The only cost is a **5 to 10 second pause** on the first access while the platters spin up.

### Comparison

| | Whole-server sleep (S3) | Drive spin-down |
|---|---|---|
| Server reachable at night | No | Yes |
| Wake action needed | Yes (RTC alarm or Wake-on-LAN) | No: the next access wakes the drive |
| Drive rest | 6 hours a night, guaranteed | Whenever idle, if nothing keeps touching it |
| Power saved | Whole machine (~1.2 W while suspended) | Only the drive (~5 to 8 W per drive) |
| Downloads and backups overnight | Paused | Continue |

The two can be combined: spin-down during the day and S3 at night. Or drop S3 entirely if spin-down works well.

### 2.1. The catch: things that keep waking the drive

The drive only sleeps if nothing touches it. A homelab has many such readers:

* **Radarr, Sonarr, Bazarr** run periodic library scans and disk-space checks on `/data`.
* **qBittorrent** reads and writes continuously while seeding or downloading.
* **Media servers and Immich** scan libraries and generate thumbnails.
* **Docker logs, app databases and config folders**, if they sit on the HDD instead of the boot SSD.
* **Windows Explorer** browsing the share reads directory listings, thumbnails and `desktop.ini`.
* **SMART polling** by monitoring tools that use a command which wakes the disk.

If any of these hit the disk every few minutes, the drive cycles up and down all day. That does more harm than running continuously. Spin-down only pays off when:

1. The **OS, Docker, app configs and databases are on the SSD**, and only bulk media and data are on the HDD.
2. The **timeout is long**: 30 to 60 minutes. Never use a few minutes.
3. You **verify for a day or two** that the drive actually stays in standby (see [section 4](#4-verify-and-tune)).

---

## 3. Setting up drive spin-down

> Follow the repository's [live-server safety rules](../AGENTS.md#41-live-production-server-testing--safety-protocol). Everything in steps 3.1 and 3.2 is read-only. Make persistent changes in a tested branch and deploy them through git, not by hand-editing tracked files on the server.

### 3.1. Identify the data drive (read-only)

```bash
lsblk -o NAME,SIZE,ROTA,TRAN,MODEL,MOUNTPOINT   # ROTA=1 means a spinning HDD
ls -l /dev/disk/by-id/ | grep -v part           # stable names that survive reboots
findmnt /data /srv /var/lib/docker              # what is mounted where
```

Always refer to the drive by its `/dev/disk/by-id/...` path in configuration. `sdX` letters can change between boots, and hardcoding them breaks the [hardware neutrality](../AGENTS.md#13-universal-hardware-neutrality--probing) rule.

### 3.2. Check what is on the HDD (read-only)

```bash
docker info --format '{{.DockerRootDir}}'                       # Docker should be on the SSD
docker inspect --format '{{.Name}} {{range .Mounts}}{{.Source}} {{end}}' $(docker ps -q)
sudo iotop -oPa -d 10                                            # who is doing I/O right now
```

Anything except media and bulk data that lives on the HDD is a candidate to move to the SSD before you enable spin-down.

### 3.3. Test whether the drive accepts a standby timeout

```bash
sudo hdparm -C /dev/disk/by-id/<disk-id>      # current state: active/idle or standby
sudo hdparm -y /dev/disk/by-id/<disk-id>      # spin down NOW (one-off test)
sudo hdparm -C /dev/disk/by-id/<disk-id>      # should say: standby
ls /data > /dev/null                          # access wakes it (5-10 s pause)
```

If `hdparm -y` works, the drive supports spin-down. Many USB enclosures ignore `hdparm`. For those, use `hd-idle` ([section 3.5](#35-option-b-hd-idle-usb-drives-or-drives-that-ignore-hdparm)).

### 3.4. Option A: `hdparm` (internal SATA drives)

`hdparm -S` sets the drive's own idle timer. The value is encoded:

| `-S` value | Timeout |
|---|---|
| `1` to `240` | value × 5 seconds (for example, `120` = 10 min) |
| `241` to `251` | (value − 240) × 30 min (`241` = 30 min, `242` = 1 h) |

Test it for the current boot only:

```bash
sudo hdparm -S 242 /dev/disk/by-id/<disk-id>   # 1 hour
```

To make it persistent, add an entry to `/etc/hdparm.conf`:

```ini
/dev/disk/by-id/<disk-id> {
    spindown_time = 242
    apm = 127
}
```

`apm = 127` (or lower) allows spin-down on drives that otherwise refuse it. Values of 128 and above disable it on many drives.

### 3.5. Option B: `hd-idle` (USB drives, or drives that ignore `hdparm`)

`hd-idle` watches I/O counters and sends the spin-down command itself:

```bash
sudo apt install hd-idle
```

In `/etc/default/hd-idle`:

```ini
START_HD_IDLE=true
# -i 0: no default for other disks; -a <disk>: this disk; -i 3600: 1 hour
HD_IDLE_OPTS="-i 0 -a /dev/disk/by-id/<disk-id> -i 3600"
```

```bash
sudo systemctl enable --now hd-idle
```

### 3.6. Reduce spurious wake-ups

* **Samba:** stop Windows from repeatedly reading the share. In the share's `smb.conf` section, consider `veto files = /desktop.ini/Thumbs.db/` and `delete veto files = yes`. Mapped drives that Explorer keeps open will still poke the disk now and then.
* **Radarr and Sonarr:** set *Media Management → Rescan Series/Movie Folder* to "Only on manual" or a long interval. Metadata and RSS work happens on the SSD-backed config folder.
* **qBittorrent:** it cannot coexist with spin-down while seeding from the HDD. Either accept that the drive stays up while torrents are active, or pause seeding during spin-down hours.
* **SMART monitoring:** run `smartctl` with `-n standby` so a check skips a sleeping disk instead of waking it.

---

## 4. Verify and tune

Log the drive's state every 10 minutes for a day:

```bash
( while true; do echo "$(date +%H:%M) $(sudo hdparm -C /dev/disk/by-id/<disk-id> | tail -1)"; sleep 600; done ) | tee ~/spindown.log
```

Also check the drive's lifetime start and stop counters before and after:

```bash
sudo smartctl -A /dev/disk/by-id/<disk-id> | grep -Ei 'Start_Stop_Count|Load_Cycle_Count'
```

| What you see | Meaning | Action |
|---|---|---|
| Long `standby` stretches overnight and at work hours | Working as intended | Keep |
| `Start_Stop_Count` rising by more than ~10 a day | Something keeps waking the drive | Find the reader with `iotop` or `fatrace`, move it to the SSD or lengthen the timeout |
| Never reaches `standby` | A process touches the disk constantly, or the drive ignores the timer | Check `iotop`; try `hd-idle` |

A healthy target is fewer than about 10 spin-ups a day.

---

## 5. Waking the whole server: Wake-on-LAN

If you keep the nightly S3 suspend, you may want to wake the server before the 06:00 RTC alarm.

### 5.1. The magic packet

Wake-on-LAN uses one standard message, the **magic packet**: 6 bytes of `FF` followed by the target's MAC address repeated 16 times, sent as a UDP broadcast (usually port 9). Variants are rare: some cards require a 6-byte *SecureOn* password appended, and some can be set to wake on any unicast or ARP packet (`ethtool` flags `u` and `a`), but the plain magic packet (`g`) is the normal case.

### 5.2. Requirements on the server

* Wake-on-LAN enabled in the **BIOS/UEFI**. On laptops it often works **only on AC power** and **only through the Ethernet port**, never Wi-Fi.
* Enabled on the NIC: `sudo ethtool <nic> | grep Wake-on` should show `Wake-on: g`. To set it: `sudo ethtool -s <nic> wol g`. To keep it across reboots, add `wakeonlan: true` to the interface in Netplan. Change Netplan only through the [safe rollback flow](NETPLAN_STATIC_IP_QUIRKS.md).
* Record the **NIC's real MAC address** while the server is awake: `ip -br link`. A sleeping server usually disappears from the router's device list, so the router is not a reliable place to look it up at night.

### 5.3. Common reasons a wake packet does nothing

| Symptom | Cause | Fix |
|---|---|---|
| Wrong device | MAC copied from the router list belonged to another device (switch, extender, another PC) | Use the MAC from `ip -br link` on the server |
| Sent from a Windows PC with several adapters | The broadcast left through a virtual or unconnected adapter (`169.254.x.x`) | Bind the sender to the LAN adapter's IP and send to the subnet broadcast (for example `192.168.x.255`) |
| Sent over Wi-Fi | The router does not forward Wi-Fi broadcasts to wired ports | Send from a wired device, or use the router's own WoL feature |
| Works once, then never | NIC Wake-on-LAN setting reset on reboot | Make it persistent with Netplan `wakeonlan: true` |

### 5.4. Sending a magic packet

Linux or macOS: `wakeonlan <mac>` or `etherwake -i <nic> <mac>`.

Windows PowerShell, bound to the LAN adapter:

```powershell
$mac = '<aa:bb:cc:dd:ee:ff>' -split '[:-]' | ForEach-Object { [Convert]::ToByte($_, 16) }
$pkt = [byte[]](,0xFF * 6) + ($mac * 16)
$local = New-Object Net.IPEndPoint ([Net.IPAddress]::Parse('<this-pc-lan-ip>')), 0
$udp = New-Object Net.Sockets.UdpClient $local
$udp.EnableBroadcast = $true
[void]$udp.Send($pkt, $pkt.Length, '<lan-broadcast, e.g. 192.168.1.255>', 9)
$udp.Close()
```

---

## 6. Where can a "Wake" button live?

A suspended server cannot serve a web page, so a wake button **cannot be hosted on the server's own address** (for example the Control Hub at `:7575`). The button must live on a device that stays on:

| Option | How | Effort |
|---|---|---|
| **Phone app** | Any Wake-on-LAN app. Save the server's MAC and LAN broadcast address, then tap to wake. | Minutes, free |
| **Router** | Many routers (OpenWrt, ASUS, some ISP routers) have a built-in Wake-on-LAN page | Free, if supported |
| **Always-on mini device** | A Raspberry Pi or old phone runs a tiny page with a "Wake server" button on its own LAN IP. Control Hub can link to it. It can also watch the server while it sleeps. | Low cost, one-off setup |
| **Desktop shortcut** | The PowerShell script above as a shortcut on a PC | Free, but only works while that PC is on |

If you use drive spin-down ([section 2](#2-drive-spin-down-the-drive-sleeps-the-server-stays-on)) instead of whole-server sleep, none of this is needed: the server is always reachable and the drive wakes on demand.

---

## 7. Recommended path

1. While the server is awake, take inventory ([3.1](#31-identify-the-data-drive-read-only), [3.2](#32-check-what-is-on-the-hdd-read-only)) and move anything chatty off the HDD.
2. Test spin-down ([3.3](#33-test-whether-the-drive-accepts-a-standby-timeout)), then enable it with a 1-hour timeout ([3.4](#34-option-a-hdparm-internal-sata-drives) or [3.5](#35-option-b-hd-idle-usb-drives-or-drives-that-ignore-hdparm)).
3. Measure for a few days ([section 4](#4-verify-and-tune)).
4. Then decide:
   * The drive sleeps well → consider dropping the nightly S3 suspend, or keep it only for power savings.
   * You keep S3 → record the real MAC, enable persistent Wake-on-LAN ([5.2](#52-requirements-on-the-server)), and set up a wake button ([section 6](#6-where-can-a-wake-button-live)).

---

## 8. Field trial: replacing nightly sleep with spin-down

The blueprint is trialling spin-down as a replacement for the nightly S3 suspend. The decision and its success criteria are recorded in [ADR-0006](adr/0006-hdd-spindown-instead-of-nightly-suspend.md). The trial runs in two phases.

### 8.1. Phase A: manual trial on a live server (2 to 3 days)

No blueprint code changes. Every step is reversible.

1. **Record a baseline** of the wear counters:
   ```bash
   sudo mkdir -p /var/log/hdd-spindown-test
   sudo smartctl -A /dev/disk/by-id/<disk-id> \
     | grep -Ei 'Start_Stop|Load_Cycle|Power_On_Hours|Temperature' \
     | sudo tee /var/log/hdd-spindown-test/baseline.txt
   ```
2. **Set a 1-hour spin-down** by stable disk ID. Back up `/etc/hdparm.conf`, then use a `by-id` path and `spindown_time = 242` ([section 3.4](#34-option-a-hdparm-internal-sata-drives)). Apply it now with `sudo hdparm -S 242 /dev/disk/by-id/<disk-id>`.
3. **Turn off nightly suspend** with the Control Hub Sleep Guard toggle, or set `"enabled": false` in `/etc/server-suspend.conf` after backing it up. Confirm with a dry run:
   ```bash
   sudo DRY_RUN=1 /usr/local/sbin/server-suspend.sh
   sudo tail -1 /var/log/server-suspend.log   # expect: [DISABLED] ... Aborting suspend.
   ```
4. **Log drive state every 10 minutes** with a temporary script on a transient systemd timer. The timer disappears on reboot, so nothing is left behind. The script must never wake the disk: use `hdparm -C` for the power state and `smartctl -n standby` for counters (it skips a sleeping disk).
   ```bash
   sudo systemd-run --unit=hdd-spindown-log --on-calendar='*:0/10' \
     /usr/local/sbin/hdd-spindown-log.sh
   # appends: <time> state=<active/idle|standby> start_stop=<n> load_cycle=<n>
   ```

**Rollback:** turn Sleep Guard back on (or restore the `server-suspend.conf` backup), restore the `hdparm.conf` backup, and run `sudo systemctl stop hdd-spindown-log.timer`.

### 8.2. Evaluating the trial

Compare `/var/log/hdd-spindown-test/state.log` against `baseline.txt`:

| Check | Pass |
|---|---|
| Spin-ups a day (`Start_Stop_Count` delta) | Fewer than about 10 |
| `state=standby` entries | Long stretches, especially overnight |
| `Load_Cycle_Count` growth | Clearly slower than the pre-trial rate |
| Everyday use | Only the first-access delay of 5 to 10 seconds |

If the drive keeps waking, find the process responsible ([section 4](#4-verify-and-tune)) and move it to the SSD or lengthen its schedule before you judge the trial.

### 8.3. Phase B: blueprint feature (only after Phase A passes)

* The installer probes the HDD behind `HDD_DATA` and writes a managed spin-down entry by `/dev/disk/by-id`, with `HDD_SPINDOWN_MINUTES` (default 60). It falls back to `hd-idle`.
* Control Hub gets a power mode (*Drive spin-down*, *Server sleep*, *Both*) and a drive panel showing state, spin-ups per day and head-parking rate.
* Nightly suspend is off by default and stays available as an opt-in.
* Tests, documentation updates, ADR-0006 moved to **Accepted**, and the temporary trial logger removed.

---

## References

* [ADR-0006: Data-Drive Spin-Down Instead of Nightly Server Suspend](adr/0006-hdd-spindown-instead-of-nightly-suspend.md)
* [Power Management & RTC Wake](POWER_MANAGEMENT_RTCWAKE.md)
* [ADR-0003: ACPI S3 Suspend with RTC Wake](adr/0003-acpi-s3-sleep-guard-power-automation.md)
* [Storage and Hardlinks](STORAGE_AND_HARDLINKS.md)
* [Static IP changes and rollback](NETPLAN_STATIC_IP_QUIRKS.md)
* [Documentation hub](README.md)
