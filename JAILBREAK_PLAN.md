# PS5 14.10 jailbreak plan

Last validated: 2026-12-30

This is the current operating plan for the PS5 on firmware 14.10. It is intentionally sanitized: console IP addresses, MAC addresses, Wi-Fi passwords, tokens, and backup-vault identifiers stay outside this repository.

## Current setup

- Console: PS5 CFI-2002 B01 (Digital Edition Slim)
- Firmware: 14.100.003 (14.10)
- SSD: 872.7 GB total (~80 GB free)
- Jailbreak path: Inkjet web launcher via Proxmox host (User's Guide)
- HEN: nexHEN v1.50b240 (TCP 9028)
- kstuff: kstuff-ng-p2k v1.06.3 (Pharaoh2k unified ELF, FW 1.00-14.42)
- kstuff SHA-256: `1d159290460f1701d7f35a5871ed5e28db05f7d7f0705471a773aa7a2da05a3d`
- Mount manager: ShadowMountPlus 1.7beta14a (API port 10101)
- PS5 Shell: shsrv.elf on port 2323
- FTP: port 2121

## Infrastructure

- Proxmox LXC container CTID 200 (Debian 12) — hosts ps5-host and ps5-dashboard services
- ps5-host (`host.py`): HTTPS :443 + FakeDNS :53
- ps5-dashboard (`dashboard.py`): :8080 — web UI + auto-deploy watcher
- FakeDNS: blocks Sony update/telemetry domains only; upstream DNS to local resolver
- Both run as systemd services (`ps5-host`, `ps5-dashboard`)

## Normal boot procedure

1. Turn the PS5 off and back on normally. Do not remove power.
2. On the PS5, open **Settings -> Guide & Tips, Health & Safety, and Other Information -> User's Guide**.
3. Accept the self-signed certificate prompt if it appears.
4. Press **Jailbreak** and wait for the exploit to complete (~20-60 s).
5. Press **Load HEN** — host.py sends kstuff-ng-p2k v1.06.3 to TCP 9021, then loads nexHEN.
6. Wait for nexHEN to initialize on port 9028.
7. Open the dashboard at http://<CONTAINER-IP>:8080 to verify status and deploy apps.

The Proxmox container must be running before step 2. PS5 DNS must point to the container IP.

## Installed homebrew

| App | Title ID | Version | Category |
|---|---|---|---|
| PS5SX2 (PS2 emulator) | — | — | Emulators |
| PS5SX3 (PS3 emulator) | — | — | Emulators |
| Porpoise (Dolphin/Wii) | PPSA99764 | v5.5 | Emulators |
| Playtendoh (N64) | — | — | Emulators |
| Playden (NDS) | — | — | Emulators |
| RecompStore | PPSA92000 | v4.0.3 | Stores |
| ProsperoStore | PPSA99000 | v1.000.124 | Stores |
| Jobee's Lair | — | v1.0.1 | Stores |
| BlackBox | — | v2.2.0 | Stores |
| Pegasus DL+ | — | v2.0.11 | Stores |
| ActionSTORE PS3 | PPSA99424 | v0.3.18 | Stores |
| PS5Save | — | v4 | Tools |
| ProsperoDrop | PDRP00001 | v2.2.6 | Tools |
| PSBox Cloud Gaming | PPSA99810 | v2.0.1 | Tools |
| PS5LM Plus | PPSA99581 | v0.8.3 | AI |
| Prism5 | — | — | Tools |
| AIO-Activator | — | — | Tools |

## Network plan

The PS5 connects to the LAN. DNS is set manually to point at the Proxmox container:

- **Primary DNS:** container IP (FakeDNS on :53)
- **Secondary DNS:** `0.0.0.0`

FakeDNS blocks Sony update and telemetry domains and forwards everything else to the upstream resolver. No WAN blocking at the router level. No anti-ban guarantee is claimed. Keep the jailbroken console signed out of PSN.

## Recovery

If HEN services stop responding:

1. Stop launching apps and return to the Home screen.
2. Shut the PS5 down normally and start it again.
3. Reopen User's Guide and press Jailbreak, then Load HEN.

If the console enters Safe Mode after a power-cycle, follow [crash recovery](docs/RECOVERY.md) for the 14.00 Recovery PUP and USB reinstall procedure. The reinstall erases all user data but the console is not dead.

Do not overwrite a live kstuff payload. Stage the replacement, reboot, then load HEN once.

## Evidence boundary

Confirmed on this console:

- Inkjet jailbreak and kstuff-ng-p2k v1.06.3 loading on FW 14.10
- nexHEN v1.50b240 startup and HEN services on port 9028
- ShadowMountPlus 1.7beta14a autostart, app mounting and registration
- Dashboard auto-deploy of payloads and homebrew apps
- All listed homebrew apps installed and running
- PS5LM Plus v0.8.3 running GGUF models on PS5 GPU (11.44 GiB Vulkan heap)
- Porpoise v5.5 Dolphin emulator (GameCube/Wii games)
- PSBox Cloud Gaming v2.0.1 (Xbox Cloud Gaming, Remote Play, GeForce NOW)

Not confirmed:

- Every cold boot succeeding without retries
- All commercial game packages
- PSN safety or any way to avoid Sony enforcement
- Rest Mode resume stability

## Removed components

- **Overdrive** — removed 2026-12-29 (Sony C&D shut down backend)
- **PS5 Cleanup** — removed 2026-12-30 (not supported on FW 14.10)
- **Orbit Store** — replaced by ProsperoStore/RecompStore/Jobee's Lair
