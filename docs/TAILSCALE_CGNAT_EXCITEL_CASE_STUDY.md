# Case Study: Why Remote Tailscale Is Slow (CGNAT, Mumbai Relay & Permanent Fixes)

Why a remote Tailscale connection to a home server behind **Excitel** (India) falls back to the slow **Mumbai DERP relay**, why that creates high latency and sluggish SMB playback, why the UDP port `3478` workaround eventually breaks again, and what actually fixes it permanently.

For the short operational runbook, see [Slow Remote Playback](NETWORKING_TAILSCALE_SAMBA.md#slow-remote-playback-direct-vs-relayed-connections).

> **Scope:** one Excitel line, tested initially on 2026-12-25 (Airtel remote client) and re-verified on 2027-01-02 (CGNAT port rotation + IPv6 test). Providers differ by city and change their networks, so treat ISP behavior as observed, not guaranteed. Personal addresses are left out on purpose.

---

## 1. Plain-English Explanation: Why Is There Latency?

Think of every device on the internet as a house. To talk **directly** at full speed, your remote laptop needs your home server's street address (public IP) and front-door number (UDP port).

### What Happens When Both Sides Are Behind CGNAT (Double CGNAT)
Most Indian home ISPs (including Excitel) and mobile/remote networks (Airtel, Jio, hotel/office Wi-Fi) do **not** give you your own public IPv4 address. Instead, they put dozens or hundreds of customers behind one shared ISP router (**Carrier-Grade NAT / CGNAT**).

* Neither your home server nor your remote laptop can accept an unrequested incoming packet — the ISP's CGNAT router drops it.
* Normally, Tailscale works around this with **UDP hole punching**: both sides learn their temporary public `IP:port` from a STUN server and send UDP packets to each other at the exact same moment so both NATs treat the other side as a "reply" and let it through.
* When **either** side changes its outside port depending on who it talks to (symmetric/strict NAT), or remaps the server's port, the two sides aim at the **wrong door numbers** — packets miss each other and get dropped.

```mermaid
flowchart LR
    subgraph Direct["Fast Direct Path (14-25 ms)"]
        L1["Remote Laptop"] <-->|"Direct Encrypted UDP"| S1["Home Server"]
    end

    subgraph Relayed["Slow Fallback Path (90-180 ms)"]
        L2["Remote Laptop (CGNAT)"] <-->|"HTTPS / TCP"| M["Mumbai Public DERP Relay (Shared & Throttled)"]
        M <-->|"HTTPS / TCP"| S2["Home Server (Excitel CGNAT)"]
    end
```

### Four Reasons the Mumbai Relay Feels Slow
When direct UDP fails, Tailscale automatically routes all traffic through its nearest public relay (**Mumbai DERP / `bom`**). Even if your internet plan is fast, four things combine to make it feel laggy:

1. **Geographic Detour (Base Latency):** Every packet from your remote device must travel to Mumbai, get processed, and travel back to your home server (and the reverse for every reply). Latency jumps from **14–25 ms** to **90–180 ms**.
2. **Shared & Rate-Limited Public Server:** Tailscale's public Mumbai DERP serves thousands of free users across India. Tailscale applies fair-queuing and bandwidth caps so no single user starves the relay (typically capping single-stream throughput around **2–3 MB/s**).
3. **TCP-over-TCP Congestion Stalls:** Public DERP tunnels WireGuard over **HTTPS (TCP port 443)**. When you transfer files over SMB or HTTP (also TCP) inside that TCP tunnel, a single dropped packet makes *both* TCP layers pause and slow down at once.
4. **Why SMB Suffers Most (Round-Trip Amplification):** Unlike HTTP streaming (which downloads large chunks ahead of time), raw SMB reads small blocks and waits for acknowledgments on every seek. High latency directly kills SMB speed:

```mermaid
sequenceDiagram
    participant Player as Remote Player (SMB)
    participant DERP as Mumbai DERP Relay
    participant Server as Home Server (Samba)

    Note over Player,Server: Every seek or small read waits a full round trip (~100 ms+)
    Player->>DERP: Read Block 1 (~50 ms)
    DERP->>Server: Forward Request (~50 ms)
    Server-->>DERP: Send Block 1 (~50 ms)
    DERP-->>Player: Deliver Block 1 (~50 ms)
    Note over Player: Player waits before asking for Block 2!
    Player->>DERP: Read Block 2...
```

---

## 2. Measured Result (Relayed vs Direct)

The same 4.1 GB file was read over SMB from random positions. BBR was already on for every row.

| | Relayed (Mumbai DERP), 1 round | Direct (port 3478), 2 rounds |
| :--- | :--- | :--- |
| One file, sequential 1 MB reads | 2.0–2.5 MB/s | 3.6–4.5 MB/s |
| Four parallel reads, total | 2.1 MB/s | 3.7–3.9 MB/s |
| Seek plus the first 1 MB (median) | 0.48 s | 0.26–0.27 s |
| `tailscale ping` | about 90–100 ms, up to 180 ms | mostly 14–25 ms, 51 ms once |

The laptop's own internet download was about 5 MB/s, so that is now the limit. The server uploaded 11.5 MB/s in a single test, close to the 100 Mb/s its network link had negotiated.

## The Setup

* **Server:** Ubuntu, Tailscale 1.104.5, behind a Syrotech `SY-GPON-1110-WADONT` fibre router on Excitel (PPPoE).
* **Laptop:** Windows 11 on an Airtel connection. It had IPv6; the server did not.

## Findings: Excitel (server side)

| Checked | Found | How sure |
| :--- | :--- | :--- |
| Carrier-grade NAT | Yes. The router's WAN address was a private `10.x` address, different from the public one `tailscale netcheck` showed. | Seen directly |
| Outside port | On 2026-12-25, matched the server's own port (`3478`, `19302`, `41641`, `45001`). On 2027-01-02, Excitel CGNAT remapped local `:3478` to external `:1024` (and switched back to `:3478` only after a PPPoE reconnect assigned a different shared IP). | Seen directly across two days |
| Unrequested incoming packets | Did not arrive. STUN replies from another address or port were dropped, and so were packets sent to the public address. | Seen directly; the test cannot tell the provider's NAT from the router |
| IPv6 on this line | **Not available (tested 2027-01-02).** Switching the router's PPPoE WAN to `IPv4/IPv6` (`Prefix Acquisition Mode: Automatic`) left `Status → Network → IPv6 Information` stuck on `Connecting` with `-` for IPv6 Address, Default Gateway, DNS, and Prefix. Neither the server nor LAN clients received a global IPv6 address. | Tested directly |
| IPv6 across Excitel | Rolling out: [APNIC's measurements](https://stats.labs.apnic.net/ipv6/AS133982?c=IN&p=1&v=1&w=30&x=1) had 15.5% of measured Excitel users IPv6-capable (30-day average, 2026-12-24), up from 0.7% a year earlier. | Third-party measurement |
| Static IPv4 | Not offered, according to several customers in a [2026 forum thread](https://techenclave.com/t/excite-fiber-provides-static-ip-help-appreciated/419350). | User reports, not confirmed with Excitel |
| Changing the router's "NAT type" | One customer in that thread says support restored remote CCTV access by switching NAT4 to NAT2 on a different router brand. The Advanced NAT page of this router has no such setting. | One user report |

Router notes: the ordinary `user` login hides the WAN, IPv6 and forwarding pages; the administrator login shows them. Existing forwards are under **Application → Advanced NAT → Virtual Host Configuration** and appear only after a WAN interface is chosen.

## Findings: Airtel (laptop side)

| Checked | Found |
| :--- | :--- |
| Outside port towards UDP `3478` | The same for five STUN servers at different addresses |
| Outside port towards `443`, `5349` and `19302` | A different one for each port |
| Unrequested incoming packets | Did not arrive (Windows Firewall may also have dropped them) |

`tailscale netcheck` reported `MappingVariesByDestIP: false`, which looks like an easy NAT. Our reading is that it compares Tailscale's own STUN servers, which all use port `3478`, so it missed this.

## What Was Tried

| Attempt | Result |
| :--- | :--- |
| Samba `sendfile` and async I/O | No noticeable difference over the relay |
| BBR congestion control on the server | Faster seeks over the relay, no reliable gain in throughput |
| Forwarding UDP `41641` on the server's router | No direct connection and no test packet arrived; removed again. A check from inside the LAN could not show whether the router applied the rule. |
| Direct UDP with the server on ports `19302` and `45001` | Failed, 2 of 2 each |
| Direct UDP with the server on port `3478` | Worked in both directions, 3 of 3. It carried 40 Mb/s with 0.1% loss; offered 70 Mb/s, about 45 Mb/s arrived. |
| Tailscale on the server moved to port `3478` | Direct at the first `tailscale ping` on Airtel (2026-12-25), **but not permanent** — broke again on 2027-01-02 when Excitel CGNAT remapped the outside port to `:1024`, and on other strict remote networks. |
| Router WAN switched to `IPv4/IPv6` (2027-01-02, after adding an IPv6 `nftables` firewall on the server) | Excitel PPPoE stayed at `Status: Connecting` and assigned no IPv6 address or prefix (`tailscale netcheck` remained `IPv6: no`). |

Not yet deployed: a public IPv4 ISP plan, or a dedicated VPS as a [Tailscale Peer Relay](https://tailscale.com/docs/features/peer-relay).

## Why Port 3478 Worked Once — and Why It Broke Again

```mermaid
flowchart TD
    A["Server listens locally on UDP :3478"] --> B{"Did Excitel CGNAT keep outside port :3478?"}
    B -->|"Yes (Dec 25, lucky NAT slot)"| C{"Does remote Wi-Fi/ISP keep port for :3478?"}
    B -->|"No — remapped to :1024 (Jan 2)"| F["Hole punch fails → Falls back to Mumbai DERP"]
    C -->|"Yes (Airtel test)"| D["Direct UDP connection (14-25 ms, fast!)"]
    C -->|"No (strict remote Wi-Fi / CGNAT)"| F
```

1. Tailscale learns each device's public address and port by asking STUN servers on UDP `3478`.
2. On the Airtel network tested on 2026-12-25, the client kept that same outside port only for traffic aimed at `:3478`. Moving the server from `:41641` to `:3478` let both sides hit the right ports and connect directly.
3. **Why it isn't permanent (confirmed 2027-01-02):**
   * **Server-side CGNAT port rotation:** Because Excitel shares public IPv4 addresses across customers, `tailscale status --json` showed Excitel remapped the server's public endpoint from `:3478` to `:1024` (another customer held `:3478` or the NAT table rotated). As soon as the outside port is no longer `:3478`, the trick stops working.
   * **Remote-network variation:** Other remote locations (different mobile ISPs, hotel/office Wi-Fi, strict symmetric NAT) randomize outbound ports even for destination `:3478`, forcing a fallback to the Mumbai DERP relay.

A port forward on the home router cannot fix this, because Excitel's CGNAT sits *outside* your home router.

---

## Permanent Solutions Compared

When your home ISP gives neither a public IPv4 nor IPv6, **at least one reachable public UDP endpoint** is required to avoid Tailscale's overloaded public Mumbai DERP.

```mermaid
flowchart LR
    L["Remote Laptop (Any CGNAT / Wi-Fi)"] <-->|"Dedicated Encrypted UDP"| VPS["Your Indian VPS — Tailscale Peer Relay (Static Public IP, No CGNAT)"]
    VPS <-->|"Dedicated Encrypted UDP"| S["Home Server (Excitel CGNAT)"]
```

| Solution | Cost | Latency | Throughput | Works from ANY remote network? | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Public Mumbai DERP** *(default fallback)* | Free | 90–180 ms | ~2–2.5 MB/s (stalls on SMB) | Yes | Overloaded TCP relay with fair-queuing rate limits |
| **Move server to UDP `3478`** *(current workaround)* | Free | 14–25 ms *(when working)* | Full line speed *(when working)* | **No** | Breaks whenever Excitel remaps `:3478` (e.g. to `:1024`) or remote NAT is strict |
| **IPv6 at both ends** | Free | 14–25 ms | Full line speed | Only where both ISPs have IPv6 | Confirmed **not served** by Excitel on this line (`2027-01-02`); requires host IPv6 firewall first |
| **Tailscale Peer Relay on OCI Always Free** *(Mumbai/Hyderabad)* | **Free** (up to 10 TB/mo egress) | ~15–35 ms | ~50 Mbps (~6 MB/s) on pure-free; **full line speed** on PAYG-free (\$0 within free limits) | **Yes** (dedicated UDP) | Included free in Tailscale Personal plan; pure-free OCI has Mumbai/Hyderabad capacity limits & 7-day idle check (PAYG lifts both while staying \$0 under free tier) |
| **Tailscale Peer Relay on Paid Indian VPS** *(Bengaluru/Mumbai/Delhi)* | ~\$4–6/mo | ~15–35 ms | **Full line speed** (Gigabit VPS) | **Yes** (dedicated UDP) | Simplest zero-headache permanent fix; 1–4 TB/mo egress |
| **Switch ISP / Static IPv4** | Varies by ISP | 14–25 ms | Full line speed | Almost all (except UDP-blocked firewalls) | Forward UDP `41641` on router; no relay hop at all |

### Why a Tailscale Peer Relay Beats the Public Mumbai Relay
* **UDP instead of TCP:** Forwards encrypted WireGuard packets directly over UDP — eliminating TCP-over-TCP congestion collapse.
* **Dedicated bandwidth:** Only your own tailnet uses it — no shared rate limits.
* **Zero home exposure:** You never open ports on your home router or expose home services to the internet; traffic stays end-to-end encrypted between your laptop and home server (the VPS cannot decrypt it).
* **Automatic direct preference:** Whenever a direct connection *is* possible (e.g., on home LAN or a friendly remote network), Tailscale still goes direct and bypasses the VPS automatically.

### Safety Prerequisite Before Ever Testing IPv6
Because IPv6 has **no NAT**, any service listening on `[::]` (`sshd`, `smbd`, Docker `docker-proxy` containers, Control Hub) becomes directly reachable from the public internet unless blocked by a host firewall. Keep a dedicated IPv6-only `nftables` table (allowing only `lo`, `tailscale0`, `established/related`, `ipv6-icmp`, link-local/ULA, and Tailscale UDP ports `3478`/`41641`, dropping everything else — without using `flush ruleset` so Docker and Tailscale chains stay untouched).

## If It Goes Back to the Relay

1. Run `tailscale ping <server>`. `via DERP(...)` means relayed; an address ending in `:3478` means direct.
2. On the server, check that Tailscale still uses the port: `sudo ss -lnup | grep tailscaled`.
3. Check the outside port: `tailscale status --json` lists the server's own endpoints under `Self` → `Addrs`. The public one should end in `:3478`.
4. If the outside port has changed, the remaining options are IPv6 at both ends or a peer relay. Before enabling IPv6 on the router, add an IPv6 firewall on the server: its services may listen on IPv6 too, and there is no NAT in front of them.
