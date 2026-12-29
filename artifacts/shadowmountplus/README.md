# ShadowMountPlus 1.7beta14a — PS5 14.00-14.42 support

Kraken ships the upstream **ShadowMountPlus 1.7beta14a** ELF (released
2026-12-23). This version includes native retail 14.00-14.42 support, so
the local retail-kit fallback patch is no longer needed.

| File | Bytes | SHA-256 |
|---|---:|---|
| `shadowmountplus.elf` | 3,670,016 | `5972bb863c056cbc8f01631386c091057dfdf00f0fdef2f18d8953672cec5808` |

Source: upstream [`drakmor/ShadowMountPlus`](https://github.com/drakmor/ShadowMountPlus)
tag **1.7beta14a** (released 2026-12-23).

## Changes from 1.7beta13

- **1.7beta14a**: Alphabetical library sorting, Install All PKGs (local/USB/SMB
  with automatic base → update → DLC ordering), direct local patch installation.
- **1.7beta13b**: Testkit/Devkit detection improvements.
- **1.7beta13a**: Added 14.10 TestKit ShellCore offsets.

## Previous local patch (removed)

The retail-kit fallback patch (`shadowmountplus-14.00-retail-fallback.patch`)
is retained in the repo for reference but is no longer applied. Upstream
1.7beta13a and later include proper kit detection for all supported firmware.
