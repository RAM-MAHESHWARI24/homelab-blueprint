# Networking Blueprint: Tailscale Subnet Routing & Samba Shares 🌐

## 1. Tailscale Subnet Routing (Zero Router Port Forwarding)
To securely access home server services (Jellyfin, Immich, Control Hub) from outside the house without exposing open ports to the public internet:

### Configuration
1. Enable IP forwarding in `/etc/sysctl.d/99-tailscale.conf`:
   ```ini
   net.ipv4.ip_forward = 1
   net.ipv6.conf.all.forwarding = 1
   ```
2. Apply changes: `sudo sysctl -p /etc/sysctl.d/99-tailscale.conf`
3. Advertise your local home LAN subnet:
   ```bash
   sudo tailscale up --advertise-routes=192.168.1.0/24
   ```
4. In the Tailscale Admin Console, approve the subnet route under your server device settings.

All Tailscale-connected phones and laptops can now access `http://<your-server-ip>:7575` directly from cellular or external Wi-Fi networks.

### Slow Remote Playback: Direct vs Relayed Connections
Tailscale connects two devices directly when it can. When neither router lets a direct connection through (for example, both ends are behind carrier-grade NAT), traffic goes through one of Tailscale's DERP relays instead, which is much slower. Raw SMB suffers most, because every seek waits for several round trips.

1. **Check the path** from the client:
   ```bash
   tailscale status          # "direct <ip>:<port>" or "relay <region>" next to the server
   tailscale ping <server>   # "via DERP(<region>)" means relayed
   ```
   On one relayed setup, SMB reads ran at about 1 MB/s although the relay itself carried almost 3 MB/s: a player usually asks for one block at a time and waits a full round trip for each. Samba's own settings (`sendfile`, async I/O) made no noticeable difference there.
2. **Get a direct connection.** Any one of these can be enough:
   - **A port forward:** enable UPnP or forward UDP `41641` to the server. This only works if the router's WAN address (on its status page) is the same as the public address `tailscale netcheck` shows on the server. If they differ, the provider runs carrier-grade NAT; ask it for a public IPv4 address, or try the next option.
   - **Tailscale on UDP port `3478`:** worth trying when carrier-grade NAT is involved, because it needs no router change. On the one Airtel network tested, the laptop kept the same outside port for traffic to `3478`, the port Tailscale uses to discover addresses, but not for the other ports tried. See [Move Tailscale to Port 3478](#move-tailscale-to-port-3478).
   - **IPv6 at both ends:** `tailscale netcheck` must say `IPv6: yes` on the server and on the client. If the server says no, look for an IPv6 setting on its router.
3. **If it stays relayed, use BBR congestion control on the server.** It recovers faster after each pause on a slow, distant link. Measured over the relay above in two rounds that alternated both settings: a seek plus the first 1 MB went from 0.6–1.8 to about 0.45–0.5 seconds both times. Sequential 64 KB reads improved in one round (0.7–1.2 to 1.9 MB/s) and not in the other (about 1.5 MB/s either way), so expect faster seeking rather than more bandwidth. It applies to every outgoing TCP connection of the server, so the installer does not set it:
   ```bash
   echo tcp_bbr | sudo tee /etc/modules-load.d/homelab-bbr.conf
   sudo tee /etc/sysctl.d/98-homelab-tcp-latency.conf <<'EOT'
   net.ipv4.tcp_congestion_control = bbr
   net.ipv4.tcp_slow_start_after_idle = 0
   EOT
   sudo modprobe tcp_bbr && sudo sysctl -p /etc/sysctl.d/98-homelab-tcp-latency.conf
   ```
   Reconnect the share afterwards, because open connections keep the old setting. To undo it, delete both files and restart the server.
4. **Keep the link free and the video small.** A large upload over the same relay slows playback too. Play through Jellyfin (`:8096`), which can lower the bitrate, or prefer compact HEVC releases.

### Move Tailscale to Port 3478
On one server behind Excitel's carrier-grade NAT, with the laptop on Airtel, this turned a relayed connection into a direct one. SMB reads went from 2.0–2.5 to 3.6–4.5 MB/s, and the delay from about 95 ms to mostly 14–25 ms. It has been tested on that one pair of networks, so it may not help on yours. The [case study](TAILSCALE_CGNAT_EXCITEL_CASE_STUDY.md) has the measurements, the failed attempts and the open questions.

1. **Check that the port is free** on the server. This must print nothing (a UniFi controller or a TURN server often uses it):
   ```bash
   sudo ss -Hlnup | grep ':3478 '
   ```
2. **Change the port with an automatic undo.** Restarting Tailscale interrupts remote access, so the timer restores the old port after 10 minutes unless you cancel it. The paths are those of the Ubuntu and Debian package:
   ```bash
   test -e /etc/default/tailscaled.before-port-3478 || sudo cp -p /etc/default/tailscaled /etc/default/tailscaled.before-port-3478
   sudo systemd-run --unit=tailscale-port-undo --on-active=10min /bin/sh -c \
     'cp -p /etc/default/tailscaled.before-port-3478 /etc/default/tailscaled && systemctl restart tailscaled'
   sudo sed -i 's/^PORT=.*/PORT="3478"/' /etc/default/tailscaled
   sudo systemd-run --unit=tailscale-port-apply --on-active=3s systemctl restart tailscaled
   ```
3. **Test from the client:** `tailscale ping <server>` should end with an address and `:3478` instead of `DERP`.
4. **Keep it or let it go.** To keep the new port, cancel the undo within the 10 minutes: `sudo systemctl stop tailscale-port-undo.timer`. If it did not help, do nothing and the timer restores the old port. When this was first used, the timer was armed but cancelled, so the restore itself has not been seen to run; have another way to reach the server if you can.

Other devices learn the new port by themselves. If you forward a port to Tailscale or allow it in a firewall, change that rule to `3478` too.

### Overlapping Subnets
Many routers use `192.168.1.0/24`, so the network you are visiting may use the same addresses as the subnet your server advertises. A LAN address such as `<server-lan-ip>` is then ambiguous.

* Away from home, use the server's Tailscale address (`100.x.y.z`) or MagicDNS name. Neither needs the subnet route.
* If you do not need other devices on the home LAN, turn the route off on that client: `tailscale set --accept-routes=false` ("Use Tailscale subnets" in the Windows tray menu).

---

## 2. Samba Shares (`system/networking/homelab-shares.conf.example`)
Samba is an opt-in module of the Setup Wizard. The installer renders the template to `/etc/samba/homelab-shares.conf`, adds one `include =` line to `smb.conf`, validates with `testparm` and sets the host user's Samba password. `teardown.sh` removes both again.

* **`[Media]` (`DATA_DIR`, default `/mnt/hdd/data`):**
  - Browseable share for adding torrents, managing movies and playing media.
  - File permissions: `create mask = 0664`, `directory mask = 0775`.
  - Streaming & seek tuning: `use sendfile = yes`, `aio read size = 1`, `aio write size = 1` allow kernel `sendfile()` reads and asynchronous disk I/O, which lowers copying overhead on the server. This does not speed up a connection limited by the network, such as a Tailscale relay.
* **`[Photos]` (`MEMORIES_DIR`):**
  - The photo library, with `use sendfile = yes`, async I/O, and `vfs_fruit` extras for macOS clients.
* **Custom `[global]` multichannel note & Gigabit link check:**
  - If enabling SMB multichannel manually in `/etc/samba/smb.conf`, the valid Samba 4 directive is `server multi channel support = yes` (`server multi channel = yes` is an unknown parameter that `smbd` ignores; `testparm` reports it).
  - Verify your server NIC negotiated `1000Mb/s` (`ethtool <iface>`); a Gigabit adapter showing `Speed: 100Mb/s` usually points to the cable or a 100 Mb/s router or switch port, and caps LAN transfers at about 11 MB/s.

No share exposes the root filesystem. Access is limited to the host user (`valid users = {{HOST_USER}}`).
