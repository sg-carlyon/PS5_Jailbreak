# Upstream

This repository is the community distribution of the **Kraken** jailbreak chain
and **Inkjet** launcher.

Runtime exploit files were originally synced from:

- **Repository:** [MotoSquid/PS5-14.00-Debug-Menu](https://github.com/MotoSquid/PS5-14.00-Debug-Menu)
- **Synced from commit:** `bbe9fed39767f9c7b23accb4efcf1414f7c91dbc`

Kraken `main` also includes merged PR #9 (`b197fa925a15c8496c3ae4bb681a887efff6342a`,
fd17 probe realignment) directly on the probes. Debug-Menu was later trimmed to
standard Debug Settings only; Kraken is maintained independently as the
community jailbreak/HEN distribution. The engine repo contains the probe
history, calibration notes, evidence logs and kernel research; this repo
vendors only the runtime files needed by Inkjet + AniketosHEN so end users get
a clear folder to run.

## Vendored runtime files

- `document/en/ps5/index.html`
- `document/en/ps5/src/**` (runtime engine + `payload.probe757.js` / `payload.probe1410.js` + `probe757_payload.elf`)
- `host.py`, `scripts/fakedns.py`, `scripts/probe_retry.py` (`host.py` auto-sends kstuff-ng-p2k to TCP 9021 before loading nexHEN)
- `Tester/server.py`, `Tester/README.md`
- `artifacts/aniketoshen-1400/**` (AniketosHEN 2.1 14.00 port, bootstrapper `.lzma` auto-unpacked to `.elf` on first use, patch and checksums)
- `artifacts/kstuff/**` (kstuff-ng-p2k v1.06.3 unified ELF, historical P3/P2 payloads, license, patches and verification notes)
- `artifacts/shadowmountplus/**` (ShadowMountPlus 1.7beta14a, upstream unmodified, patch retained for reference)
- `artifacts/orbit-store/**` (Orbit Store 1.9.7 14.00 service patch scripts/stubs, app image checksum, global fakelib copies and checksums; `orbit-store.elf` and `PPSA99177.ffpkg` are release assets)
- `artifacts/retroarch/**` (optional RetroArch v4.7.0-beta-4 14.00 folder build notes, libc hash fix, `mount-retro.elf` and checksums; full ZIP is a v1.1.0 release asset)
- `artifacts/payload-manager/**` (optional unmodified upstream PS5 Payload Manager v0.6.7 ELF, GPL-3.0 licence, checksum and 14.00 verification notes)
- `artifacts/nexhen/**` (nexHEN v2.00 PS5 ELF and bundled kstuff-14xx.elf; GPL-3.0)
- `artifacts/prospero-store/**` (optional ProsperoStore v1.000.123 14.00 port notes, libc fix checksum and HEN allowlist/verification; patched ZIP is a v1.1.0 release asset)
- `artifacts/recomp-store/**` (optional RecompStore v4.0.0 14.00 port notes, rebuilt payloads and checksums; patched ZIP and full installer are v1.1.0 release assets)

## Bundled bootstrapper

- Source: **AniketosHEN 2.1** upstream commit `e33328e7b67ea15b481fcc26673cc724ef4a7c54`
  (`Andrew-dll/AniketosHEN_2.0`), source-rebuilt with local 14.00/Kraken fixes.
- `bootstrapper.elf.lzma` — 7,706,731 bytes, SHA-256
  `8ab044db0a5e0070859c6f6ffeac5622d914f8d57ecff4a283a0d0718f6535a9`
- Unpacked `bootstrapper.elf` — 43,385,608 bytes, SHA-1
  `69f77b5a34a3fcfa4a99031ac3c578a04b923762` (also in
  `artifacts/aniketoshen-1400/bootstrapper.elf.sha1`), SHA-256
  `9649e776996b52f683e9529be6c2aadd2813a4659d31de5ad98b6b33867604ea`
- Source-built wrapper `AniketosHEN.elf` — 8,232,176 bytes, SHA-256
  `e81cfee08bae1e774b688915aaa8da0ddbca26fa6412ae0439909ad5b11e0c6a`
  (Kraken `host.py` sends `bootstrapper.elf` directly to TCP 9021)
- Port patch: `artifacts/aniketoshen-1400/aniketoshen-2.1-1400-port.patch`
  (kstuff process fallback/honor user override, no-TF wait, graceful `/update`
  unmount + read-only `/system`/`/system_ex` restore, parent-dir fsync,
  `/system_tmp` scratch relocation, daemon ShellUI watchdog re-injection).
- Unpacked automatically by `host.py` / `Tester/server.py` to
  `artifacts/aniketoshen-1400/bootstrapper.elf` when only `.lzma` is present.
- Tested on retail 14.00 with the P3 kstuff payload: fresh boot -> Jailbreak ->
  Load HEN reached TCP 5055/9048, `.boot_state phase=running`, health
  `shellui:true`, x5guard diagnostics 45/45 components with 0 misses, payload
  autostart, RetroArch launch/close/relaunch succeeded, ShadowMountPlus
  cold-boot autostart worked, and forced ShellUI restart recovered via the
  watchdog (~15 s). 14.10 remains untested. Details:
  `artifacts/aniketoshen-1400/README.md`.

## kstuff-ng-p2k v1.06.5 (primary, FW 1.00–14.42)

- `artifacts/kstuff/kstuff-ng-p2k-1.06.5.elf` — 2,252,336 bytes, SHA-256
  `525a4442100db8cf5ff9b1b32470554d205b5510a7243d945cffb85f3282281b`
- Upstream [`Pharaoh2k/kstuff-ng-p2k`](https://github.com/Pharaoh2k/kstuff-ng-p2k)
  tag `v1.06-p2k.5`. Pharaoh2k's unified single-ELF fork supporting FW 1.00–14.42.
- Changes from v1.06.4: fix SIGSEGV crashes on games with entitlement-only
  encrypted DLCs (Silent Hill f, Silent Hill Townfall, LEGO Batman), UELF
  encrypted-FPKG & Rest Mode resume hardening (prevents distrusted key table
  re-enable after wake, retires quiesced keyed slots on unmount), eliminates
  false-positive dead-fake-key alerts on stock SBL handles.
- GPL-3.0; authors: EchoStretch, Drakmor, Pharaoh2k, ArkSama and Fuuko.
- `host.py` auto-sends this ELF raw over TCP `9021` before loading nexHEN.

## nexHEN v2.00 (PS4 4.74–14.05 / PS5 any with kernel exploit)

- `artifacts/nexhen/nexHEN-PS5.elf` — 2,544,360 bytes, SHA-256
  `68c074a08ac87c850c8e875e790798c7efc0d2e5a5e39e26e298f558e4e0aa8e`.
- Bundled `artifacts/nexhen/kstuff-14xx.elf` — 2,173,752 bytes (nexHEN's own
  kstuff-ng v1.06 split variant; overridden at runtime by kstuff-ng-p2k v1.06.5
  sent first via TCP 9021, which is newer and has DLC crash + rest mode fixes).
- Upstream [`ItsJokerZz/nexHEN`](https://github.com/ItsJokerZz/nexHEN) tag
  `v2.00` (released 2027-01-02), GPL-3.0.
- All-in-one HEN: fake PKG support (via kstuff), FTP server, ELF loader,
  package installer, plugin system, cheats & patches (GoldHEN XML +
  PS-Game-Patch JSON/YML), game rename, play time tracking, folders, console
  info overlay, auto-update (NIGHTLY/RELEASE channels).
- v2.00 headline changes from v1.50:
  - Bundles kstuff-ng v1.06 internally (split: ≤13.60 and 14.00–14.42);
    14.xx no longer needs kstuff loaded first. Override via
    `/data/nexHEN/assets/services/kstuff.elf`. New "Keep kstuff Updated" toggle.
  - Plugins no longer crash long-loading games (waits up to 2 min).
  - Cheats/patches no longer freeze PS5 games; reworked code patching.
  - PS4 4K/1440p output on every firmware without Pro mode.
  - 120Hz now works for PS5 games (renamed "120Hz for Games").
  - Toolbox pages update live while open.
  - GoldHEN SDK (syscall 500) works on PS5.
  - NEO Enabler (gasb07) as third PS4 Pro patch source.
  - Display service kept in memory — fixes black screens and rest-mode hangs.
  - Home screen stability fixes; can unload nexHEN via Options button.
  - FGNG frame generation shows native + generated FPS in overlay.
- Bundled services under `/data/nexHEN/assets/services`.
- `host.py` sends kstuff-ng-p2k then this ELF to TCP `9021`; nexHEN takes over
  from there (port 9028 toolbox, FTP 2121).
- Running on retail 14.10 as the primary HEN.

## kstuff-ng payload — P3 (historical, Kraken original)

- `artifacts/kstuff/kstuff-ng-14.00-notf-fpkgp2-p3.elf` — 2,073,600 bytes
- SHA-256: `86ef057dfb1bbd787b0c8e8e9d388bb48a9a5ed6f142172c64031a5ba8cdd0d5` (also in `artifacts/kstuff/kstuff-ng-14.00-notf-fpkgp2-p3.elf.sha256`)
- Built from [`mja00/kstuff-ng`](https://github.com/mja00/kstuff-ng) branch
  `feat/14.00-no-tf` at commit `8823d2308273b7bfbac85cbf9fc6e7c2935ded5a`
  (includes `bcf43ccd1191b6a1841dfafe354d769df3363785` and `1b4e0d927f`) with
  `KSTUFF_KELF_NO_TF=1 FPKG_FW_14_PLUS=1 KSTUFF_FPKG_P2=1 KSTUFF_FSELF_P3=1
  KSTUFF_FSELF_P3_NOXO=1 KSTUFF_KLOGK=1`, plus local changes in
  `artifacts/kstuff/kstuff-ng-p3-local-changes-8823-mprotect.patch`
  (`-fuse-ld=lld --image-base=0`, `secflags_compat.c` shim, and the no-TF
  `SYS_mprotect` `vm_map` `max_protection` widening hook).
- GPL-3.0; see `artifacts/kstuff/LICENSE`, `README.md` and `VERIFICATION.md`.
- Retained as a historical reference; superseded by kstuff-ng-p2k above.
- Verified on retail 14.00 (2026-12-22): RetroArch core loading fixed and
  verified (NES, SNES, GB/GBA, Genesis, Nintendo DS via melonDS DS + DeSmuME,
  N64 all loaded and rendered frames); P3 fake-SELF hooks retained from the
  previous P3 build (`HomebrewTest2vo3.pkg` reached a running app).
- Historical P2 artifact retained at `artifacts/kstuff/kstuff-ng-14.10-notf-fpkgp2.elf`
  (2,013,656 bytes, SHA-256 `08a2591cfd2608186508646c9c4d0b3a38d36d8554cb71a3e0887d2cced42e04`,
  unmodified TLG `ceb9959` copy; FPKG install worked but fake-SELF launch did not).

## ShadowMountPlus 1.7beta14a (PS5 14.00–14.42)

- `artifacts/shadowmountplus/shadowmountplus.elf` — 3,667,760 bytes, SHA-256
  `5972bb863c056cbc8f01631386c091057dfdf00f0fdef2f18d8953672cec5808`
- Upstream [`drakmor/ShadowMountPlus`](https://github.com/drakmor/ShadowMountPlus)
  tag `1.7beta14a` (released 2026-12-23). This version includes native retail
  14.00–14.42 support, so the local retail-kit fallback patch is no longer needed.
- Changes from 1.7beta13: alphabetical library sorting, Install All PKGs
  (local/USB/SMB with automatic base → update → DLC ordering), direct local
  patch installation, Testkit/Devkit detection improvements, 14.10 TestKit
  ShellCore offsets.
- Verified on retail 14.10: SMP autostart, hooks installed, on-demand app
  mounting and registration.
- Details: `artifacts/shadowmountplus/README.md`.

## Orbit Store 1.9.7 (PS5 14.00 service patch + app image)

- Upstream: [`saawant12/orbit-store-ps5`](https://github.com/saawant12/orbit-store-ps5)
  v1.9.7 (`orbit_store.elf` SHA-256 `4e62fd3f…`, native TV app image
  `PPSA99177.ffpkg` 218,824,704 bytes SHA-256 `71424fb7…`, native app 1.13.7).
- `orbit-store.elf` release asset (patched service) — 60,174,944 bytes,
  SHA-256 `37fd4bb57816d7e92665aa9bf0c67a6639012332be44b05c4810e4ae4b54ee07`.
- Patches: 14.00 `__kernel_init` stub at VA `0x6f2a00` (accepts `0x14000000`
  and installs 14.00 kernel offsets) and extractor/copy mode immediates changed
  to `0777` (10 sites in `extract.c`/`files.c`); no early `umask(0)` (HEN
  payloads already run umask `0000`). Patch scripts and stubs are in
  `artifacts/orbit-store/`.
- App image `PPSA99177.ffpkg` is unmodified upstream; release asset, checksum
  in `artifacts/orbit-store/PPSA99177.ffpkg.sha256`.
- Companion global fakelib: ampr_emu 0.4.2.1, pgo_stub 0.6 and dlc_emu 0.3
  nolog under `/data/shadowmount/fakelib` and latest emulator overrides under
  `/data/shadowmount/emus`; copies and hashes in
  `artifacts/orbit-store/global-fakelib/`.
- Verified on retail 14.00: service on TCP `34177`, app image mount/launch/close,
  `0777` extraction, downloads/extraction/registration/launch for Alisa,
  Ascendshaft and Everlune. Details: `artifacts/orbit-store/README.md`.

## RetroArch PS5 v4.7.0-beta-4 folder build (optional)

- Release asset: `PS5_RetroArch-v4.7.0-beta-4-14.00-libcfix.zip` —
  `1,549,823,020` bytes, SHA-256
  `224559828611288fdbadd677cf0a751e753aceebe72dc18436a3c993f3c96359`.
- **Not source-rebuilt:** upstream `mihawk-99/PS5_RetroArch` v4.7.0-beta-4
  folder release (`PS5_RetroArch-v4.7.0-beta-4.zip`, SHA-256
  `31510fb32b1e0b2b3c41d1232f5730ec9d8e4c248c7d6b5a63adddd5f880a455`), with
  `sce_module/libc.prx` replaced by our canonical-NID-hash repair
  (`e6ff45d1…` → `f8ef6543…`), plus `config/frontend.cfg` and root `dev.conf`.
  `eboot.bin` is unchanged (`22e1814e…`).
- Verified on retail 14.00 with P3 kstuff + AniketosHEN 2.1: Vulkan/RADV XMB
  at 3840x2160, ~119–125 fps, WebUI port 6769 and Lapy elevation; no bundled
  games/BIOS/keys. With the updated P3 mprotect artifact, libretro core loading
  works and NES/SNES/GB/GBA/Genesis/NDS/N64 cores rendered game frames
  (game-mode `--max-frames` tests, not manual play); 14.10 untested.
- fPKG repacks (`RetroArch-alembic.pkg`, `RetroArch-v4.7.0-beta-4-fix.pkg`)
  are not the working path yet: Alembic exits on read-only `/app0`, pkgkit
  fails NAPS layout.
- `artifacts/retroarch/mount-retro.elf` (SHA-256 `b0b923e3…`) remains a manual
  fallback; ShadowMountPlus now mounts `/data/homebrew/PPSA99169` on demand.
- See `artifacts/retroarch/README.md` for installation, provenance, licences
  and credits (Mihawk / PS5_RetroArch, RetroArch/libretro and core authors).

## PS5 Payload Manager v0.6.7 (optional)

- Unmodified upstream release ELF: `artifacts/payload-manager/pldmgr_v0.6.7.elf`
  — `2,845,144` bytes, SHA-256
  `08a7d721f2f266f292cbb13d64d6b1e21f671b75e8d7c87b2cb098e9ccb844fb`.
- Upstream [`itsPLK/ps5-payload-manager`](https://github.com/itsPLK/ps5-payload-manager)
  tag `v0.6.7`, GPL-3.0. Rebuilt with latest SDK for FW 14.42 support;
  updates can now be installed from within the app.
- Previous version v0.6.6 verified on retail 14.00 standalone via TCP `9021`.
  Details: `artifacts/payload-manager/README.md` and `VERIFICATION.md`.

## ProsperoStore v1.000.123 (PS5 14.00 port)

- Upstream [`darkxex/ProsperoStore`](https://github.com/darkxex/ProsperoStore)
  `v1.000.123` (commit `10eeb0d6be37518d2f1e9386ffb3cdd4e7adae9f`, GPL-3.0),
  release `PPSA99000.zip` SHA-256 `a7e5818e…`.
- Patched release asset `PPSA99000-01.000.123-14.00-libcfix.zip`
  — `32,449,258` bytes, SHA-256 `08693350…`; only
  `PPSA99000/sce_module/libc.prx` changed (`e6ff45d1…` -> `f8ef6543…`)
  and ZIP entries stored `0777`; checksum in `artifacts/prospero-store/`.
- Requires ShadowMountPlus + 9021 loader + AniketosHEN
  `[app_jailbreak] exact_title_ids` containing `PPSA99000` (and
  `PPSA92000`); verified on retail 14.00: HEN elevation succeeds
  (`status 0 via hen after 1258 ms`, uid 0), 315-app catalog online/icons,
  installed ChihiroStation (`PPSA98662`, 27 MB) and launched from Home to
  first-run setup at ~119–125 fps. Worker fast path/large apps, updates,
  image apps and 14.10 remain untested. Details:
  `artifacts/prospero-store/README.md`, `VERIFICATION.md`.

## RecompStore v4.0.0 (PS5 14.00 port)

- Upstream [`elripalda/RecompStore`](https://github.com/elripalda/RecompStore)
  `v4.0.0` (commit `7d2d9bac4c09c05f2299aefa2010b9d6e9e566fc`,
  GPL-3.0-or-later), release `PPSA92000.zip` SHA-256 `e972a974…`.
- Patched release assets (v1.1.0):
  `PPSA92000-04.000.000-14.00-libcfix-payloads.zip` (`25,740,203` B, SHA-256
  `a0259a8b…`), `RecompStore-Installer-14.00.elf` (`26,796,232` B, SHA-256
  `b5c9dc21…`), and rebuilt payloads under `artifacts/recomp-store/payloads/`;
  checksums in `artifacts/recomp-store/`.
- Changes: fixed `libc.prx`; rebuilt launcher/copier/receiver/installer with
  upstream ps5-payload-sdk to fix 14.00 startup failure seen in upstream
  Mihawk-fork payloads; HEN allowlist entry `PPSA92000`.
- Verified on retail 14.00: UI first-run checks green, catalog/network,
  installed Prospero Themes (`PPSA90210`, 9.3 MB) and PKG Folderizer
  (`PPSA99180`, 60 MB, 209 files) via rebuilt copier fast path; normal
  in-store Open with rebuilt launcher opened `PPSA90210`; SMP registered all.
  Rebuilt receiver/full-installer runtime and 14.10 remain open. Details:
  `artifacts/recomp-store/README.md`, `VERIFICATION.md`.
