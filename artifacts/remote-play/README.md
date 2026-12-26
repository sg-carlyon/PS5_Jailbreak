# PS5 Remote Play (Jailbroken — No PSN Required)

## Payloads

| File | Version | Source |
|------|---------|--------|
| `offact.elf` | websrv v0.35 | [ps5-payload-dev/websrv](https://github.com/ps5-payload-dev/websrv/releases/tag/v0.35) |
| `rp-get-pin.elf` | v0.1.1 | [idlesauce/ps5-remoteplay-get-pin](https://github.com/idlesauce/ps5-remoteplay-get-pin/releases/tag/v0.1.1) |

## Setup (on PS5, after jailbreak)

1. **Offline Activate** — send `offact.elf` via Payload Manager (port 9021).
   Opens a web UI on `http://<PS5-IP>:8080`. Follow the prompts to create
   an offline-activated account. Reboot the PS5 after activation.

2. **Get Remote Play PIN** — after re-jailbreaking, send `rp-get-pin.elf`
   via Payload Manager. It prints the pairing PIN code in the payload
   output. Note it down.

3. **Enable Remote Play** — on PS5: Settings > System > Remote Play > Enable.

## Client Setup (CachyOS / Arch Linux)

Install chiaki-ng (open-source Remote Play client):

```bash
yay -S chiaki-ng-bin
```

Pair with PS5:
1. Launch chiaki-ng
2. PS5 should appear on LAN (192.168.0.173)
3. Enter the PIN from step 2
4. For Account ID: chiaki-ng has a built-in PSN ID lookup, or use a
   dummy/throwaway account (NEVER your main PSN on a jailbroken console)

## Notes

- Remote Play streams at up to 1080p/60fps over LAN
- PS5 must be on or in rest mode for wake-up to work
- DualSense haptics and adaptive triggers work through chiaki-ng
- Never connect your main PSN account to a jailbroken console (ban risk)
