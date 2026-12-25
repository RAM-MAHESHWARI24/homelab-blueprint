# Case Study: A Direct Tailscale Connection Through Two Carrier-Grade NATs (Excitel and Airtel)

How a relayed Tailscale connection between a home server on **Excitel** (India) and a laptop on an **Airtel** network became direct, by moving Tailscale on the server to UDP port `3478`. It also records what was tried and did not work, and what is still unknown.

For the short version, see [Slow Remote Playback](NETWORKING_TAILSCALE_SAMBA.md#slow-remote-playback-direct-vs-relayed-connections).

> **Scope:** one Excitel line, one laptop, one Airtel network, tested on 2026-12-25. Providers differ by city and change their networks, so treat this as something to try, not as a guarantee. Addresses are left out on purpose.

## Result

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
| Outside port | The same for every destination, and equal to the server's own port each time it was compared (`3478`, `19302`, `41641`, `45001`). | Seen directly, one day |
| Unrequested incoming packets | Did not arrive. STUN replies from another address or port were dropped, and so were packets sent to the public address. | Seen directly; the test cannot tell the provider's NAT from the router |
| IPv6 on this line | Not active. The router's WAN was set to IPv4 only. It also offers `IPv4/IPv6`, which was **not** tried. | Whether Excitel would hand out IPv6 here is unknown |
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
| Tailscale on the server moved to port `3478` | Direct at the first `tailscale ping`, and still direct under load |

Not tried: IPv6 on the router, a public IPv4 address, and a rented server as a [Tailscale peer relay](https://tailscale.com/docs/features/peer-relay).

## Why Port 3478 Works

1. Tailscale learns each device's public address and port by asking STUN servers on UDP `3478`.
2. Of the ports tried, the laptop's provider kept that outside port only for traffic to `3478`. When the laptop then contacted the server on `41641`, it left from another port, so the server's packets went to the wrong one.
3. Excitel's side let packets in only from an address the server had already contacted, so the laptop's packets were dropped as well.
4. With the server on `3478`, the laptop's traffic keeps the port that STUN reported. Both sides then send to the right place, and both NATs accept the replies.

**What is not proven:** why the laptop's provider behaves like this. A separate mapping for each destination port would explain the STUN results, but then the `19302` test should have worked too, and it did not. Special treatment of `3478`, the standard STUN port, fits better. The provider has not confirmed either.

A forward on the home router cannot fix this, because it changes neither the laptop's outside port nor the provider's NAT.

## Limits

* It depends on Excitel keeping port `3478` unchanged on the shared public address. If another customer holds that port, the outside port may differ. Tailscale then falls back to a relay, as before.
* The laptop was tested on one network only. Another network may connect directly on any port, or not at all.
* All measurements are short and from one day. Long-term stability has not been measured.

## If It Goes Back to the Relay

1. Run `tailscale ping <server>`. `via DERP(...)` means relayed; an address ending in `:3478` means direct.
2. On the server, check that Tailscale still uses the port: `sudo ss -lnup | grep tailscaled`.
3. Check the outside port: `tailscale status --json` lists the server's own endpoints under `Self` → `Addrs`. The public one should end in `:3478`.
4. If the outside port has changed, the remaining options are IPv6 at both ends or a peer relay. Before enabling IPv6 on the router, add an IPv6 firewall on the server: its services may listen on IPv6 too, and there is no NAT in front of them.
