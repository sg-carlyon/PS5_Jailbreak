# Prism5 v0.2.0 — Public Alpha

**Upscaler swap and frame generation for jailbroken PS5.**
From [HSgod/Prism5](https://github.com/HSgod/Prism5), GPL-3.0-or-later.

| File | Bytes | SHA-256 |
|---|---:|---|
| `prism5-a7c0ed9.elf` | 5,391,624 | `57e144ab89124818dee6dfe464cb83147a40e1c28db1d328ed22e8e7e73d0f19` |

Released 2026-12-24 (pre-release).

## Firmware

Tested live through FW 13.60. Toolchain supports 14.00–14.42 but hardware
validation is pending for those versions.

## Features

- **Upscalers:** FSR 3.1.6, PSSR (Pro), BYO FSR 4 / DLSS K, Custom ML v2
- **Frame Gen:** 4K HDR x2/x3 FSR 3.1 optical flow, LSFG 4, Anti-Lag
- **Extras:** RCAS sharpening, color grading, split-screen compare, 120 Hz VRR,
  per-game profiles, HUD protection

## Usage

1. Load `prism5-a7c0ed9.elf` via Payload Manager **before** launching a game.
2. Open `http://<PS5-IP>:8787` from phone/PC to configure.
3. Launch the game — Prism5 intercepts the GPU pipeline.

Keep port 8787 off the public internet.
