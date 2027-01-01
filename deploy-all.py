#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PS5 Kraken container app-file deployer  ->  /opt/ps5-deploy/deploy-all.py

Runs INSIDE the LXC container (CTID 200, 192.168.0.61) once HEN is up.
The dashboard (dashboard.py) calls this as:  python3 /opt/ps5-deploy/deploy-all.py
with PS5_IP in the environment.

Step 0, FTP: AniketosHEN 0.04w has no built-in FTP server any more (it was moved
out to an optional plugin, which listens on 1337 by default). So this script
starts FTP itself: if nothing answers on FTP_PORT (2121) it sends the pinned,
SHA-256 verified ftpsrv v0.23 payload to the elfldr (9021), waits for 2121 to
answer a real login, and retries the send once. If an FTP server is already up
(HEN plugin set to 2121, HEN autostart, Payload Manager autoload), it uses that
and sends nothing, so two servers never fight over the port.

Then, in order, each step independent and idempotent:
  1. Playden 0.14.0         -> /data/homebrew/FAKE77031 (native 14.00-14.42,
                               replaces the old 0.13.0 + ng643 lapyfix approach)
  2. Porpoise 5.5           -> /data/homebrew/PPSA99764 (GameCube/Wii)
  3. PS2 (PS5SX2)           -> sends bundled self-updating installer to elfldr
                               (installs PPSA99203 itself)
  4. ShadowMountPlus        -> sends SMP 1.7beta13b ELF to elfldr (auto-mounter,
                               required by RecompStore 4.x)
  5. ProsperoStore v124     -> /data/homebrew/PPSA99000 (always re-deployed)
  6. RecompStore v4.0.3     -> sends RecompStore-Installer.elf to elfldr
                               (self-installs PPSA92000; needed for 14.xx fix)
  7. AIO-Activator v2.3.0   -> sends ELF to elfldr (offline account activation +
                               NP fake PSN signin, 14.00-14.42)
  8. AniketosHEN allowlist  -> adds PPSA99000, PPSA92000, PPSA99764 to
                               [app_jailbreak] exact_title_ids in config.ini

Everything downloaded is pinned by URL + SHA-256 and verified before use.
Stdlib only (Debian 12 minimal): ftplib, urllib, hashlib, zipfile, socket.

Env vars (all optional):
  PS5_IP            PS5 address              (default 192.168.0.173)
  FTP_PORT          FTP port on the PS5      (default 2121)
  ELFLDR_PORT       ELF loader port          (default 9021)
  ARTIFACTS_DIR     bundled repo artifacts   (default /opt/ps5-kraken/artifacts)
  HEN_CONFIG_PATH   AniketosHEN config.ini   (default /data/AniketosHEN/config.ini)
  SKIP              comma list of steps to skip: playden,porpoise,ps5lm,ps2,smp,stores,recomp,activator,allowlist
  FTP_AUTOSTART     "1" (default) send ftpsrv when FTP is down; "0" only wait
  FTP_WAIT_SECS     seconds to wait for FTP after each ftpsrv send (default 45)
  FTPSRV_ELF        use this local ftpsrv ELF instead of the pinned download
                    (its hash is logged, not checked)

Exit code: 0 if preconditions were met and every attempted step finished or was
safely skipped; non-zero only if the PS5 could not be reached at all.
"""

import hashlib
import io
import os
import socket
import sys
import tempfile
import time
import zipfile
from ftplib import FTP, error_perm
from urllib.request import Request, urlopen

# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

PS5_IP        = os.environ.get("PS5_IP", "192.168.0.173")
FTP_PORT      = int(os.environ.get("FTP_PORT", "2121"))
ELFLDR_PORT   = int(os.environ.get("ELFLDR_PORT", "9021"))
ARTIFACTS_DIR = os.environ.get("ARTIFACTS_DIR", "/opt/ps5-kraken/artifacts")
HEN_CONFIG    = os.environ.get("HEN_CONFIG_PATH", "/data/AniketosHEN/config.ini")
HOMEBREW      = "/data/homebrew"
PS5LM_LOCAL   = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ps5lm-plus", "PPSA99581")
SKIP          = {s.strip().lower() for s in os.environ.get("SKIP", "").split(",") if s.strip()}
FTP_AUTOSTART = os.environ.get("FTP_AUTOSTART", "1").strip() != "0"
FTP_WAIT      = int(os.environ.get("FTP_WAIT_SECS", "45"))
FTPSRV_LOCAL  = os.environ.get("FTPSRV_ELF", "").strip()

# ftpsrv (ps5-payload-dev, John Tornblom), the FTP server the Kraken repo
# verified on retail 14.00 (v0.23, port 2121, anonymous). SHA-256 computed from
# the GitHub release download on 2026-12-27. Cached under ARTIFACTS_DIR after
# the first verified download, so later boots don't need the internet for it.
FTPSRV = {
    "url":    "https://github.com/ps5-payload-dev/ftpsrv/releases/download/v0.23/ftpsrv-ps5.elf",
    "sha256": "93a20d6279e41af4a3d7c5d19edfa7954711a30e6dee921f7a33f3e447ef2ab9",
    "size":   192728,
    "cache":  os.path.join(ARTIFACTS_DIR, "ftpsrv", "ftpsrv-ps5-v0.23.elf"),
}

# Title IDs that must be in the AniketosHEN app-jailbreak allowlist.
ALLOWLIST_ADD = ["PPSA99575", "PPSA99581", "PPSA99203", "PPSA99000", "PPSA92000", "PPSA99764"]

# Pinned downloads. SHA-256 taken from each release's GitHub API asset digest
# (Porpoise, ng643 lapyfix) or the Kraken repo's own artifact READMEs/.sha256
# (the two MotoSquid stores). See deploy/REPORT for provenance of every hash.
PINNED = {
    "playden": {
        "url":    "https://github.com/leolobato/playden-ps5/releases/download/v0.14.0/playden-ps5-0.14.0.zip",
        "sha256": "0a5ba3cb3da34324a448db21e293e2e61d8caa1c433b968c2e8fc1eda9461359",
        "size":   61366821,
        "title":  "FAKE77031",
    },
    "porpoise": {
        "url":    "https://github.com/elripalda/Porpoise/releases/download/v5.5/Porpoise-5.5.zip",
        "sha256": "ba99c6efeb410862c98984754df67a21326637354476d418dff96a72d5cf9a0b",
        "size":   30222060,
        "title":  "PPSA99764",
    },
    "prosperostore": {
        "url":    "https://github.com/darkxex/ProsperoStore/releases/download/v1.000.124/PPSA99000.zip",
        "sha256": "d09651af5acd53fd8fb903740112f762fa61be324f62b2d9e7ba067f6d443250",
        "size":   32018948,
        "title":  "PPSA99000",
    },
}

# ELF payloads sent to elfldr (not FTP-deployed homebrew folders).
SMP = {
    "url":    "https://github.com/drakmor/ShadowMountPlus/releases/download/1.17beta13b/shadowmountplus.elf",
    "sha256": "ae28a25402ffa3d11edf0de835aab052d2514ac7b1a4b0a50c38ddb853b5986e",
    "size":   3643120,
    "cache":  os.path.join(ARTIFACTS_DIR, "smp", "shadowmountplus-1.7b13b.elf"),
}

RECOMP_INSTALLER = {
    "url":    "https://github.com/elripalda/RecompStore/releases/download/v4.0.3/RecompStore-Installer.elf",
    "sha256": "4180618c2e6e360cb20d09be7902ef5c01cf4690e1ec0ea3e56b27bbd9cee230",
    "size":   26320536,
    "cache":  os.path.join(ARTIFACTS_DIR, "recompstore", "RecompStore-Installer-v4.0.3.elf"),
}

AIO_ACTIVATOR = {
    "url":    "https://github.com/Epinorr/ps5-account-activator/releases/download/v2.3.0/AIO-Activator_v2.3.0.elf",
    "sha256": "b36a9d4890be2c7fb40db399a3b80a34ffe365ebc76ae7cd69c553472aca64c6",
    "size":   92576,
    "cache":  os.path.join(ARTIFACTS_DIR, "activator", "AIO-Activator-v2.3.0.elf"),
}

# Bundled self-updating PS2 installer (in the repo), sent to elfldr. It installs
# PPSA99203 to /data/homebrew by downloading the latest build from GitHub itself.
PS5SX2 = {
    "elf":    os.path.join(ARTIFACTS_DIR, "ps5sx2", "PS5SX2Installer.elf"),
    "sha256": "efdec4f8d968ef4a7c1880e75d26b96d212a042a6c208de46f0a859609f6224c",
    "title":  "PPSA99203",
}

USER_AGENT = "ps5-kraken-deployer/1.0"   # generic on purpose; no personal data

_summary = []   # (step, status, note)


# --------------------------------------------------------------------------- #
# Logging
# --------------------------------------------------------------------------- #

def log(msg):
    print(msg, flush=True)

def ok(step, note=""):
    _summary.append((step, "OK", note))
    log("[OK]   %s %s" % (step, ("- " + note) if note else ""))

def fail(step, note=""):
    _summary.append((step, "FAIL", note))
    log("[FAIL] %s %s" % (step, ("- " + note) if note else ""))

def skip(step, note=""):
    _summary.append((step, "SKIP", note))
    log("[SKIP] %s %s" % (step, ("- " + note) if note else ""))


# --------------------------------------------------------------------------- #
# Network helpers
# --------------------------------------------------------------------------- #

def port_open(host, port, timeout=2.0):
    try:
        s = socket.create_connection((host, port), timeout=timeout)
        s.close()
        return True
    except OSError:
        return False


def wait_for_port(host, port, total=60, interval=3):
    deadline = time.time() + total
    while time.time() < deadline:
        if port_open(host, port):
            return True
        time.sleep(interval)
    return port_open(host, port)


def download_verified(url, sha256, size_hint=None, dest=None):
    """Download url to a temp file, verify SHA-256, return the path.
    Raises on mismatch so an unverified file is never used."""
    log("  fetching %s" % url)
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    h = hashlib.sha256()
    total = 0
    if dest is None:
        fd, dest = tempfile.mkstemp(prefix="ps5dl-")
        os.close(fd)
    with urlopen(req, timeout=120) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(262144)
            if not chunk:
                break
            f.write(chunk)
            h.update(chunk)
            total += len(chunk)
    got = h.hexdigest()
    if got != sha256:
        os.unlink(dest)
        raise ValueError("SHA-256 mismatch for %s\n  expected %s\n  got      %s"
                         % (url, sha256, got))
    if size_hint and total != size_hint:
        log("  note: size %d != pinned %d (hash still matched)" % (total, size_hint))
    log("  verified %d bytes, sha256 ok" % total)
    return dest


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(262144), b""):
            h.update(chunk)
    return h.hexdigest()


def send_elf_to_elfldr(path, tries=3, gap=3):
    """Send a raw ELF to the PS5 elfldr socket (same protocol as the dashboard).
    The elfldr port can drop for a few seconds right after kstuff or another
    loader starts (seen in Payload Manager issue #154), so a refused connection
    is retried a few times before giving up."""
    with open(path, "rb") as f:
        data = f.read()
    last = None
    for i in range(1, tries + 1):
        try:
            s = socket.create_connection((PS5_IP, ELFLDR_PORT), timeout=15)
            try:
                s.sendall(data)
            finally:
                s.close()
            return len(data)
        except OSError as e:
            last = e
            log("  elfldr send try %d/%d failed: %s" % (i, tries, e))
            if i < tries:
                time.sleep(gap)
    raise last


# --------------------------------------------------------------------------- #
# Step 0: make sure FTP is up (start ftpsrv ourselves if it isn't)
# --------------------------------------------------------------------------- #

def ftp_answers():
    """True only when the FTP port accepts a real anonymous login, not just a
    TCP connect (a half-started server can accept and then hang)."""
    if not port_open(PS5_IP, FTP_PORT, 2):
        return False
    try:
        ftp = ftp_connect()
        try:
            ftp.quit()
        except Exception:
            ftp.close()
        return True
    except Exception as e:
        log("  FTP port open but login failed: %s" % e)
        return False


def wait_for_ftp(total, interval=2):
    deadline = time.time() + total
    while time.time() < deadline:
        if ftp_answers():
            return True
        time.sleep(interval)
    return ftp_answers()


def get_ftpsrv_elf():
    """Return a path to a verified ftpsrv ELF: FTPSRV_ELF override, then the
    verified cache, then a fresh pinned download (which refills the cache)."""
    if FTPSRV_LOCAL:
        if not os.path.isfile(FTPSRV_LOCAL):
            raise FileNotFoundError("FTPSRV_ELF not found: %s" % FTPSRV_LOCAL)
        log("  using FTPSRV_ELF %s (sha256 %s)" % (FTPSRV_LOCAL, sha256_file(FTPSRV_LOCAL)))
        return FTPSRV_LOCAL
    cache = FTPSRV["cache"]
    if os.path.isfile(cache) and sha256_file(cache) == FTPSRV["sha256"]:
        log("  using cached ftpsrv v0.23 (sha256 ok)")
        return cache
    try:
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        tmp = cache + ".part"
        download_verified(FTPSRV["url"], FTPSRV["sha256"], FTPSRV["size"], dest=tmp)
        os.replace(tmp, cache)
        return cache
    except OSError:
        # Artifacts dir not writable: fall back to a temp file for this run.
        return download_verified(FTPSRV["url"], FTPSRV["sha256"], FTPSRV["size"])


def ensure_ftp():
    """Get FTP answering on FTP_PORT. Returns True when it does."""
    if ftp_answers():
        log("[ftp] already up on %d - using it" % FTP_PORT)
        return True

    # Short grace period: HEN autostart or an FTP plugin may be starting now.
    log("[ftp] not up yet, giving it 10s in case HEN is starting one")
    if wait_for_ftp(10):
        log("[ftp] came up on its own")
        return True

    if not FTP_AUTOSTART:
        log("[ftp] FTP_AUTOSTART=0, waiting up to %ds without sending ftpsrv" % FTP_WAIT)
        return wait_for_ftp(FTP_WAIT)

    try:
        elf = get_ftpsrv_elf()
    except Exception as e:
        log("[ftp] could not get ftpsrv: %s" % e)
        log("[ftp] waiting up to %ds in case FTP starts another way" % FTP_WAIT)
        return wait_for_ftp(FTP_WAIT)

    for attempt in (1, 2):
        if ftp_answers():          # something else started it meanwhile
            log("[ftp] up on %d" % FTP_PORT)
            return True
        if not wait_for_port(PS5_IP, ELFLDR_PORT, total=20, interval=2):
            log("[ftp] elfldr (%d) not answering, attempt %d" % (ELFLDR_PORT, attempt))
            continue
        try:
            n = send_elf_to_elfldr(elf)
            log("[ftp] sent ftpsrv (%d bytes) to elfldr, attempt %d" % (n, attempt))
        except Exception as e:
            log("[ftp] send failed, attempt %d: %s" % (attempt, e))
            continue
        if wait_for_ftp(FTP_WAIT):
            log("[ftp] ftpsrv is answering on %d" % FTP_PORT)
            return True
        log("[ftp] no answer on %d within %ds after attempt %d" % (FTP_PORT, FTP_WAIT, attempt))
    return False


# --------------------------------------------------------------------------- #
# FTP helpers (anonymous, binary, port 2121)
# --------------------------------------------------------------------------- #

def ftp_connect():
    ftp = FTP()
    ftp.connect(PS5_IP, FTP_PORT, timeout=30)
    try:
        ftp.login("anonymous", "anonymous")
    except error_perm:
        ftp.login()  # some ftpsrv builds want a bare login
    ftp.set_pasv(True)
    try:
        ftp.voidcmd("TYPE I")
    except Exception:
        pass
    return ftp


def ftp_connect_retry(tries=3, gap=5):
    """ftp_connect with retries — covers brief FTP drops after an ELF send."""
    last = None
    for i in range(1, tries + 1):
        try:
            return ftp_connect()
        except Exception as e:
            last = e
            log("  FTP connect try %d/%d failed: %s" % (i, tries, e))
            if i < tries:
                time.sleep(gap)
    raise last


def get_cached_elf(entry):
    """Download a pinned ELF, verify SHA-256, cache it. Like get_ftpsrv_elf."""
    cache = entry.get("cache")
    if cache and os.path.isfile(cache) and sha256_file(cache) == entry["sha256"]:
        log("  using cached %s (sha256 ok)" % os.path.basename(cache))
        return cache
    if cache:
        try:
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            tmp = cache + ".part"
            download_verified(entry["url"], entry["sha256"], entry.get("size"), dest=tmp)
            os.replace(tmp, cache)
            return cache
        except OSError:
            pass
    return download_verified(entry["url"], entry["sha256"], entry.get("size"))


ELF_SEND_COOLDOWN = 8  # seconds between consecutive ELF sends to let elfldr settle
_last_elf_send = 0.0


def send_elf_checked(entry_or_path, label="payload"):
    """Download (if entry dict) or use path, send to elfldr, enforce cooldown."""
    global _last_elf_send
    if isinstance(entry_or_path, dict):
        path = get_cached_elf(entry_or_path)
    else:
        path = entry_or_path
    since = time.time() - _last_elf_send
    if since < ELF_SEND_COOLDOWN and _last_elf_send > 0:
        wait = ELF_SEND_COOLDOWN - since
        log("  cooldown %.0fs before sending %s" % (wait, label))
        time.sleep(wait)
    if not wait_for_port(PS5_IP, ELFLDR_PORT, total=20, interval=2):
        raise RuntimeError("elfldr %d not reachable" % ELFLDR_PORT)
    n = send_elf_to_elfldr(path)
    _last_elf_send = time.time()
    log("  sent %s (%d B) to elfldr" % (label, n))
    return n


def ftp_path_exists(ftp, path):
    try:
        ftp.voidcmd("SIZE " + path)   # works on files
        return True
    except Exception:
        pass
    cur = ftp.pwd()
    try:
        ftp.cwd(path)                 # works on dirs
        ftp.cwd(cur)
        return True
    except Exception:
        return False


def ftp_mkdirs(ftp, path):
    parts = [p for p in path.split("/") if p]
    cur = ""
    for p in parts:
        cur += "/" + p
        try:
            ftp.mkd(cur)
        except error_perm:
            pass  # already exists


def ftp_chmod(ftp, path, mode="777"):
    for cmd in ("SITE CHMOD %s %s" % (mode, path),
                "SITE CHMOD 0%s %s" % (mode, path)):
        try:
            ftp.voidcmd(cmd)
            return True
        except Exception:
            continue
    return False  # ftpsrv already stores 0777 by default; chmod is best-effort


def ftp_rmtree(ftp, path):
    """Best-effort recursive delete of a remote dir (for clean re-deploy)."""
    if not ftp_path_exists(ftp, path):
        return
    try:
        names = ftp.nlst(path)
    except Exception:
        names = []
    for name in names:
        child = name if name.startswith("/") else path.rstrip("/") + "/" + name.split("/")[-1]
        if child.rstrip("/") == path.rstrip("/"):
            continue
        # file?
        try:
            ftp.delete(child)
            continue
        except Exception:
            pass
        # dir?
        ftp_rmtree(ftp, child)
    try:
        ftp.rmd(path)
    except Exception:
        pass


def ftp_upload_tree(ftp, local_dir, remote_dir):
    """Upload local_dir/* into remote_dir, creating dirs, chmod 777 best-effort."""
    ftp_mkdirs(ftp, remote_dir)
    ftp_chmod(ftp, remote_dir)
    count = 0
    for root, dirs, files in os.walk(local_dir):
        rel = os.path.relpath(root, local_dir)
        rdir = remote_dir if rel == "." else remote_dir + "/" + rel.replace(os.sep, "/")
        if rel != ".":
            ftp_mkdirs(ftp, rdir)
            ftp_chmod(ftp, rdir)
        for name in files:
            lpath = os.path.join(root, name)
            rpath = rdir + "/" + name
            with open(lpath, "rb") as f:
                ftp.storbinary("STOR " + rpath, f)
            ftp_chmod(ftp, rpath)
            count += 1
    return count


def ftp_read_text(ftp, path):
    buf = io.BytesIO()
    ftp.retrbinary("RETR " + path, buf.write)
    return buf.getvalue().decode("utf-8", "replace")


def ftp_write_text(ftp, path, text):
    ftp.storbinary("STOR " + path, io.BytesIO(text.encode("utf-8")))


# --------------------------------------------------------------------------- #
# ZIP helpers
# --------------------------------------------------------------------------- #

def unzip_to(zip_path, dest_dir):
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(dest_dir)


def find_title_dir(root, title):
    """Find the directory named <title> anywhere under root (zips vary in layout)."""
    if os.path.basename(root.rstrip("/")) == title and os.path.isdir(root):
        return root
    for dirpath, dirnames, _ in os.walk(root):
        if title in dirnames:
            return os.path.join(dirpath, title)
    return None


# --------------------------------------------------------------------------- #
# Steps
# --------------------------------------------------------------------------- #

def deploy_homebrew_folder(key):
    """Fetch a pinned zip, find its PPSA title dir, FTP it to /data/homebrew,
    replacing any existing copy. Used for Porpoise and the stores."""
    item = PINNED[key]
    title = item["title"]
    remote = HOMEBREW + "/" + title
    tmp = tempfile.mkdtemp(prefix="ps5-%s-" % key)
    try:
        zpath = download_verified(item["url"], item["sha256"], item.get("size"))
        unzip_to(zpath, tmp)
        src = find_title_dir(tmp, title)
        if not src:
            raise RuntimeError("no %s/ folder inside the zip" % title)
        ftp = ftp_connect_retry()
        try:
            log("  removing any existing %s" % remote)
            ftp_rmtree(ftp, remote)
            n = ftp_upload_tree(ftp, src, remote)
        finally:
            ftp.quit()
        return n, remote
    finally:
        _rmtree(tmp)


def step_porpoise():
    if "porpoise" in SKIP:
        return skip("Porpoise 5.5")
    try:
        n, remote = deploy_homebrew_folder("porpoise")
        ok("Porpoise 5.5", "%d files -> %s (0777). 14.10 unverified upstream." % (n, remote))
    except Exception as e:
        fail("Porpoise 5.5", str(e))


def step_ps5lm():
    if "ps5lm" in SKIP:
        return skip("PS5LM-Plus")
    title = "PPSA99581"
    remote = HOMEBREW + "/" + title
    try:
        if not os.path.isdir(PS5LM_LOCAL):
            return skip("PS5LM-Plus", "local folder not found at %s" % PS5LM_LOCAL)
        ftp = ftp_connect_retry()
        try:
            log("  removing any existing %s" % remote)
            ftp_rmtree(ftp, remote)
            n = ftp_upload_tree(ftp, PS5LM_LOCAL, remote)
        finally:
            ftp.quit()
        ok("PS5LM-Plus", "%d files -> %s (0777)" % (n, remote))
    except Exception as e:
        fail("PS5LM-Plus", str(e))


def step_stores():
    """Deploy ProsperoStore v1.000.124 via FTP (always re-deployed for update)."""
    if "stores" in SKIP:
        return skip("ProsperoStore")
    try:
        n, remote = deploy_homebrew_folder("prosperostore")
        ok("ProsperoStore v124", "%d files -> %s (0777). 14.23 elevation fix." % (n, remote))
    except Exception as e:
        fail("ProsperoStore v124", str(e))


def step_smp():
    """Send ShadowMountPlus 1.7beta13b ELF to elfldr."""
    if "smp" in SKIP:
        return skip("ShadowMountPlus")
    try:
        send_elf_checked(SMP, "ShadowMountPlus 1.7b13b")
        ok("ShadowMountPlus", "sent to elfldr. Auto-mounter active until reboot.")
    except Exception as e:
        fail("ShadowMountPlus", str(e))


def step_recomp():
    """Send RecompStore v4.0.3 installer ELF to elfldr.
    On 14.xx the old zip-deployed copy can't self-update, so the new installer
    replaces it in-place and self-installs PPSA92000."""
    if "recomp" in SKIP:
        return skip("RecompStore v4.0.3")
    try:
        send_elf_checked(RECOMP_INSTALLER, "RecompStore-Installer v4.0.3")
        ok("RecompStore v4.0.3",
           "installer sent to elfldr; it self-installs PPSA92000. "
           "14.xx fix included. Needs SMP running.")
    except Exception as e:
        fail("RecompStore v4.0.3", str(e))


def step_activator():
    """Send AIO-Activator v2.3.0 ELF to elfldr for offline account activation."""
    if "activator" in SKIP:
        return skip("AIO-Activator")
    try:
        send_elf_checked(AIO_ACTIVATOR, "AIO-Activator v2.3.0")
        time.sleep(5)
        ok("AIO-Activator v2.3.0",
           "sent to elfldr. Wait for notification, then reboot.")
    except Exception as e:
        fail("AIO-Activator v2.3.0", str(e))


def step_ps2():
    if "ps2" in SKIP:
        return skip("PS2 / PS5SX2")
    elf = PS5SX2["elf"]
    try:
        if not os.path.isfile(elf):
            raise RuntimeError("installer not found at %s" % elf)
        got = sha256_file(elf)
        if got != PS5SX2["sha256"]:
            raise RuntimeError("bundled installer sha256 mismatch (got %s)" % got)
        n = send_elf_checked(elf, "PS5SX2 installer")
        ok("PS2 / PS5SX2", "sent installer (%d B) to elfldr; it self-installs %s. "
                           "Needs PS5 internet; finish any on-screen prompt." % (n, PS5SX2["title"]))
    except Exception as e:
        fail("PS2 / PS5SX2", str(e))


def step_playden():
    """Deploy Playden 0.14.0 FAKE77031 folder to /data/homebrew via FTP.
    Replaces the old 0.13.0 + ng643 lapyfix approach — 0.14.0 has native
    14.00-14.42 storage access so no patcher is needed."""
    if "playden" in SKIP:
        return skip("Playden 0.14.0")
    item = PINNED["playden"]
    title = item["title"]
    remote = HOMEBREW + "/" + title
    tmp = tempfile.mkdtemp(prefix="ps5-playden-")
    try:
        zpath = download_verified(item["url"], item["sha256"], item.get("size"))
        unzip_to(zpath, tmp)
        src = find_title_dir(tmp, title) or tmp
        ftp = ftp_connect_retry()
        try:
            log("  removing any existing %s" % remote)
            ftp_rmtree(ftp, remote)
            n = ftp_upload_tree(ftp, src, remote)
        finally:
            ftp.quit()
        ok("Playden 0.14.0", "%d files -> %s (0777). Native 14.10 support." % (n, remote))
    except Exception as e:
        fail("Playden 0.14.0", str(e))
    finally:
        _rmtree(tmp)


def step_allowlist():
    if "allowlist" in SKIP:
        return skip("HEN allowlist")
    try:
        # AniketosHEN 0.04w creates config.ini lazily on first settings access.
        # Wait up to 30s for it to appear — it may not exist on a fresh install
        # until HEN has fully loaded.
        ftp = ftp_connect_retry()
        found = False
        try:
            for attempt in range(1, 7):
                if ftp_path_exists(ftp, HEN_CONFIG):
                    found = True
                    break
                # Also try the 2.x path as fallback
                alt = "/data/AniketosHEN_2.0/config.ini"
                if ftp_path_exists(ftp, alt):
                    log("  found config at %s (2.x path)" % alt)
                    found = True
                    break
                if attempt < 6:
                    log("  config.ini not found yet, waiting 5s (attempt %d/6)" % attempt)
                    ftp.quit()
                    time.sleep(5)
                    ftp = ftp_connect_retry()
            if not found:
                # Create the config dir and a minimal config.ini
                log("  config.ini not found after 30s; creating minimal config")
                ftp_mkdirs(ftp, "/data/AniketosHEN")
                new_text = "[app_jailbreak]\nenabled=true\nexact_title_ids=" + ",".join(ALLOWLIST_ADD) + "\n"
                ftp_write_text(ftp, HEN_CONFIG, new_text)
                return ok("HEN allowlist", "created %s with %s" % (HEN_CONFIG, ",".join(ALLOWLIST_ADD)))
            text = ftp_read_text(ftp, HEN_CONFIG)
            new_text, changed, now = _ensure_allowlist(text, ALLOWLIST_ADD)
            if not changed:
                return ok("HEN allowlist", "already contains %s" % ", ".join(ALLOWLIST_ADD))
            ftp_write_text(ftp, HEN_CONFIG, new_text)
        finally:
            ftp.quit()
        ok("HEN allowlist", "exact_title_ids now: %s (reload HEN or wait for config mtime watch)" % now)
    except Exception as e:
        fail("HEN allowlist", str(e))


def _ensure_allowlist(text, add):
    """Add title IDs to [app_jailbreak] exact_title_ids, preserving everything
    else. Returns (new_text, changed, final_value)."""
    lines = text.splitlines()
    out = []
    in_sec = False
    done = False
    final_val = None
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            # leaving the section without finding the key -> insert it
            if in_sec and not done:
                cur = []
                merged = _merge_ids(cur, add)
                out.append("exact_title_ids=" + ",".join(merged))
                final_val = ",".join(merged)
                done = True
            in_sec = (stripped.lower() == "[app_jailbreak]")
            out.append(line)
            continue
        if in_sec and not done and stripped.lower().startswith("exact_title_ids"):
            cur_val = line.split("=", 1)[1].strip() if "=" in line else ""
            cur = [] if cur_val.lower() in ("", "none") else [x.strip() for x in cur_val.split(",") if x.strip()]
            merged = _merge_ids(cur, add)
            final_val = ",".join(merged)
            out.append("exact_title_ids=" + final_val)
            done = True
            continue
        out.append(line)
    if in_sec and not done:
        merged = _merge_ids([], add)
        out.append("exact_title_ids=" + ",".join(merged))
        final_val = ",".join(merged)
        done = True
    if not done:
        # no [app_jailbreak] section at all -> append one
        out.append("")
        out.append("[app_jailbreak]")
        out.append("enabled=true")
        merged = _merge_ids([], add)
        out.append("exact_title_ids=" + ",".join(merged))
        final_val = ",".join(merged)
    new_text = "\n".join(out)
    if not new_text.endswith("\n"):
        new_text += "\n"
    changed = (new_text != text)
    return new_text, changed, final_val


def _merge_ids(cur, add):
    merged = list(cur)
    for t in add:
        if t not in merged:
            merged.append(t)
    if len(merged) > 20:   # AniketosHEN caps exact_title_ids at 20
        log("  warning: exact_title_ids would exceed 20 IDs; kept first 20")
        merged = merged[:20]
    return merged


# --------------------------------------------------------------------------- #

def _rmtree(path):
    try:
        import shutil
        shutil.rmtree(path, ignore_errors=True)
    except Exception:
        pass


def main():
    log("=== PS5 Kraken app deploy ===  PS5=%s  FTP=%d  elfldr=%d" % (PS5_IP, FTP_PORT, ELFLDR_PORT))

    if not wait_for_port(PS5_IP, ELFLDR_PORT, total=30):
        log("[ABORT] elfldr (%d) not reachable - is the PS5 jailbroken?" % ELFLDR_PORT)
        return 2
    if not ensure_ftp():
        log("[ABORT] FTP (%d) still not answering after sending ftpsrv twice." % FTP_PORT)
        log("        Check the PS5 for a 'payload failed' toast, then re-run this script.")
        return 2

    # Phase 1: FTP deploys (Playden, Porpoise, PS5LM, ProsperoStore).
    # These run first while FTP is fresh from ensure_ftp().
    step_playden()
    step_porpoise()
    step_ps5lm()
    step_stores()

    # Phase 2: ELF payload sends (PS5SX2, SMP, RecompStore installer, Activator).
    # Each send has an 8s cooldown (ELF_SEND_COOLDOWN) so elfldr can settle.
    step_ps2()
    step_smp()
    step_recomp()
    step_activator()

    # Phase 3: re-verify FTP is alive after the ELF sends, then update allowlist.
    log("[ftp] re-checking FTP after ELF sends...")
    if not wait_for_ftp(20):
        log("[ftp] FTP dropped after ELF sends; resending ftpsrv")
        ensure_ftp()
    step_allowlist()

    log("=== Summary ===")
    worst_ok = True
    for step, status, note in _summary:
        log("  %-5s %-22s %s" % (status, step, note))
        if status == "FAIL":
            worst_ok = False
    log("=== Done%s ===" % ("" if worst_ok else " (some steps failed - see above)"))
    return 0   # preconditions met; per-step failures are shown, not fatal


if __name__ == "__main__":
    sys.exit(main())
