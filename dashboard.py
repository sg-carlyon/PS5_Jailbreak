#!/usr/bin/env python3
"""PS5 Kraken Dashboard — web UI + auto-deploy watcher.

Serves a mobile-friendly dashboard on :8080 and watches for HEN to come
online. When detected, sends the payloads and installs any missing apps.
"""

import http.server
import json
import os
import re
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from ftplib import FTP, error_perm
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

try:
    import ps5upload_api
except ImportError:
    ps5upload_api = None

LISTEN_PORT = 8080
PS5_IP = os.environ.get("PS5_IP", "192.168.0.173")
ARTIFACTS = Path("/opt/ps5-kraken/artifacts")
FLAG_FILE = Path("/tmp/ps5-autodeploy-done")
LOG_FILE = Path("/tmp/ps5-dashboard.log")
AUTODEPLOY_ENABLED_FILE = Path("/tmp/ps5-autodeploy-enabled")

NEXHEN_PORT = 9028
HEN_PORTS = (NEXHEN_PORT, 5055)  # nexHEN, AniketosHEN
PAYLOAD_DELAY = 5  # seconds between payloads
INSTALLER_DELAY = 8  # lets the loader settle after an installer starts

AUTODEPLOY_PAYLOADS = [
    ("Payload Manager", "payload-manager/pldmgr_v0.6.7.elf"),
    ("ShadowMountPlus", "shadowmountplus/shadowmountplus.elf"),
    ("FGNG", "fgng/ps5-fg-ng-1.0.1.elf"),
]

DEPLOY_APPS_SCRIPT = Path("/opt/ps5-deploy/deploy-all.py")
APPS_DIR = Path("/opt/ps5-kraken/apps")
SHELL_PORT = 2323
CONTAINER_IP = os.environ.get("CONTAINER_IP", "192.168.0.61")

PS3_FW_LOCAL = ARTIFACTS / "ps5sx3" / "PS3UPDAT.PUP"
PS3_FW_REMOTE = "/data/homebrew/PPSA99303/rpcs3/games/PS3UPDAT.PUP"
PS2_BIOS_LOCAL = ARTIFACTS / "ps2bios" / "OpenPS2BIOS-0.8.bin"
PS2_BIOS_REMOTE = "/data/PCSX2/bios/OpenPS2BIOS.bin"
FTP_PORT = int(os.environ.get("FTP_PORT", "2121"))

# Set RUN_APPS_AFTER_AUTODEPLOY=0 for payloads-only auto-setup.
RUN_APPS_AFTER_AUTODEPLOY = os.environ.get("RUN_APPS_AFTER_AUTODEPLOY", "1") != "0"
APPS_DELAY = int(os.environ.get("APPS_DELAY_SECS", "5"))
SEND_TRIES = 3

log_lines = []
lock = threading.Lock()
watcher_status = {"state": "idle", "detail": ""}


def log(msg):
    ts = datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] {msg}"
    with lock:
        log_lines.append(line)
        if len(log_lines) > 200:
            log_lines.pop(0)
    print(line, flush=True)


def port_open(host, port, timeout=1.0):
    try:
        s = socket.create_connection((host, port), timeout=timeout)
        s.close()
        return True
    except (OSError, ConnectionRefusedError):
        return False


def hen_up(timeout=1.0):
    return any(port_open(PS5_IP, p, timeout) for p in HEN_PORTS)


def ps5_status():
    ports = {"loader": 9021, "nexhen": NEXHEN_PORT, "aniketos": 5055, "ftp": FTP_PORT, "fgng": 8111}
    with ThreadPoolExecutor(len(ports)) as pool:
        up = dict(zip(ports, pool.map(lambda p: port_open(PS5_IP, p, 0.5), ports.values())))
    hen = "nexHEN" if up["nexhen"] else "AniketosHEN" if up["aniketos"] else ""
    if hen:
        state = "ready"
    elif up["loader"]:
        state = "exploited"
    else:
        state = "offline"
    return {
        "state": state,
        "ip": PS5_IP,
        "hen": hen,
        "services": {"Loader": up["loader"], "HEN": bool(hen), "FTP": up["ftp"], "FGNG": up["fgng"]},
    }


def send_payload(elf_path):
    path = (ARTIFACTS / elf_path).resolve()
    if not path.is_relative_to(ARTIFACTS.resolve()) or not path.is_file():
        return False, f"File not found: {path}"

    data = path.read_bytes()
    last = "PS5 elfldr (port 9021) not reachable"
    for attempt in range(1, SEND_TRIES + 1):
        if port_open(PS5_IP, 9021, 2):
            try:
                sock = socket.create_connection((PS5_IP, 9021), timeout=10)
                sock.sendall(data)
                sock.close()
                log(f"Sent {path.name} ({len(data):,} bytes)")
                return True, f"Sent {path.name}"
            except Exception as e:
                last = str(e)
        if attempt < SEND_TRIES:
            log(f"Send of {path.name} failed ({last}), retrying in 3s ({attempt}/{SEND_TRIES})")
            time.sleep(3)
    log(f"Failed to send {path.name}: {last}")
    return False, last


def deploy_all():
    log("=== Auto-deploy started ===")
    for i, (name, elf) in enumerate(AUTODEPLOY_PAYLOADS):
        ok, msg = send_payload(elf)
        if not ok:
            log(f"Deploy failed at {name}: {msg}")
            return False
        if i < len(AUTODEPLOY_PAYLOADS) - 1:
            log(f"Waiting {PAYLOAD_DELAY}s before next payload...")
            time.sleep(PAYLOAD_DELAY)

    if ps5upload_api and ps5upload_api.available():
        log("Sending ps5upload helper...")
        time.sleep(PAYLOAD_DELAY)
        ps5upload_api.send_helper(PS5_IP)
        log("ps5upload helper sent")

    FLAG_FILE.touch()
    log("=== All payloads deployed ===")
    return True


SCRIPT_STEPS = {"playden", "porpoise", "ps5lm", "ps2", "smp", "stores", "recomp", "activator", "allowlist"}


def run_deploy_script(steps, on_line=None):
    """Run only the given deploy-all.py steps. Returns the failed step lines."""
    skip = ",".join(sorted(SCRIPT_STEPS - set(steps)))
    proc = subprocess.Popen(
        ["python3", str(DEPLOY_APPS_SCRIPT)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, env={**os.environ, "PS5_IP": PS5_IP, "SKIP": skip},
    )
    failed = []
    for line in proc.stdout:
        line = line.rstrip()
        if not line or line.startswith("[SKIP]"):
            continue
        log(f"DEPLOY: {line}")
        if line.startswith(("[FAIL]", "[ABORT]")):
            failed.append(line.split("]", 1)[1].strip())
        if on_line:
            on_line(line)
    if proc.wait() != 0 and not failed:
        failed.append(f"deployer exited with code {proc.returncode}")
    return failed


fw_upload_status = {"state": "idle", "detail": "", "progress": ""}


def ftp_connect_dash():
    ftp = FTP()
    ftp.connect(PS5_IP, FTP_PORT, timeout=30)
    try:
        ftp.login("anonymous", "anonymous")
    except error_perm:
        ftp.login()
    ftp.set_pasv(True)
    return ftp


def ftp_mkdirs_dash(ftp, path):
    parts = [p for p in path.split("/") if p]
    cur = ""
    for p in parts:
        cur += "/" + p
        try:
            ftp.mkd(cur)
        except error_perm:
            pass


def ftp_store(ftp, remote_path, src, total=0, on_progress=None):
    """Upload to a .part name and rename, so a cut-off transfer never looks complete."""
    sent = [0]

    def on_block(data):
        sent[0] += len(data)
        if on_progress:
            on_progress(sent[0], total)

    part = remote_path + ".part"
    ftp.storbinary("STOR " + part, src, blocksize=262144, callback=on_block)
    if total and sent[0] != total:
        raise OSError(f"transfer cut off at {sent[0]:,} of {total:,} bytes")
    try:
        ftp.delete(remote_path)
    except error_perm:
        pass
    ftp.rename(part, remote_path)
    return sent[0]


def mb_progress(status):
    def update(done, total):
        mb = done // 1048576
        status["progress"] = f"{mb}/{total // 1048576} MB ({done * 100 // total}%)" if total else f"{mb} MB"
    return update


def url_to_ps5(url, remote_path, status):
    req = Request(url, headers={"User-Agent": "ps5-dashboard"})
    with urlopen(req, timeout=60) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        ftp = ftp_connect_dash()
        try:
            ftp_mkdirs_dash(ftp, remote_path.rsplit("/", 1)[0])
            return ftp_store(ftp, remote_path, resp, total, mb_progress(status))
        finally:
            ftp.close()


def smb_cmd(*args):
    return ["smbclient", f"//{NAS_HOST}/{NAS_SHARE}", "-U", f"{NAS_USER}%{NAS_PASS}",
            "-m", NAS_SMB_PROTO, *args]


def smb_error(errfile):
    errfile.seek(0)
    lines = errfile.read().decode(errors="replace").strip().split("\n")
    return f"NAS read failed: {lines[-1][:100] or 'unknown error'}"


def nas_file_to_ps5(nas_path, remote_path, status):
    folder, name = nas_path.rsplit("/", 1) if "/" in nas_path else ("", nas_path)
    listing = nas_list_dir(folder)
    if listing["error"]:
        raise OSError(f"NAS: {listing['error']}")
    entry = next((f for f in listing["items"] if f["name"] == name), None)
    if not entry:
        raise OSError(f"not found on NAS: {nas_path}")
    ftp = ftp_connect_dash()
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(smb_cmd("-c", f'get "{nas_path}" -'), stdout=subprocess.PIPE, stderr=err)
        try:
            ftp_mkdirs_dash(ftp, remote_path.rsplit("/", 1)[0])
            return ftp_store(ftp, remote_path, proc.stdout, entry["size"], mb_progress(status))
        finally:
            proc.kill()
            proc.wait()
            ftp.close()


def nas_folder_to_ps5(nas_path, remote_dir, status):
    """Stream a NAS folder straight to the PS5; nothing is staged on disk."""
    prefix = nas_path.strip("/") + "/"
    ftp = ftp_connect_dash()
    made = set()
    count = size = 0
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(smb_cmd("-D", nas_path, "-Tc", "-"), stdout=subprocess.PIPE, stderr=err)
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
                for member in tar:
                    if not member.isfile():
                        continue
                    rel = member.name.removeprefix("./").lstrip("/").removeprefix(prefix)
                    if ".." in rel.split("/"):
                        raise OSError(f"unsafe path from NAS: {rel}")
                    remote = f"{remote_dir}/{rel}"
                    parent = remote.rsplit("/", 1)[0]
                    if parent not in made:
                        ftp_mkdirs_dash(ftp, parent)
                        made.add(parent)
                    status["detail"] = rel.rsplit("/", 1)[-1]
                    base = size

                    def on_progress(done, _total):
                        status["progress"] = f"{count} files, {(base + done) // 1048576} MB"

                    size += ftp_store(ftp, remote, tar.extractfile(member), member.size, on_progress)
                    count += 1
            if proc.wait(timeout=60) != 0 or not count:
                raise OSError(smb_error(err))
        except tarfile.TarError:
            raise OSError(smb_error(err))
        finally:
            proc.kill()
            proc.wait()
            ftp.close()
    return count


def upload_firmware_worker(local_path, remote_path, label):
    global fw_upload_status
    fw_upload_status = {"state": "running", "detail": f"Uploading {label}...", "progress": ""}
    log(f"=== Uploading {label} ===")
    try:
        total = local_path.stat().st_size
        ftp = ftp_connect_dash()
        try:
            ftp_mkdirs_dash(ftp, remote_path.rsplit("/", 1)[0])
            with open(local_path, "rb") as f:
                ftp_store(ftp, remote_path, f, total, mb_progress(fw_upload_status))
        finally:
            ftp.close()
        fw_upload_status = {"state": "done", "detail": f"{label} uploaded", "progress": ""}
        log(f"=== {label} uploaded ===")
    except Exception as e:
        fw_upload_status = {"state": "failed", "detail": str(e)[:160], "progress": ""}
        log(f"=== {label} upload failed: {e} ===")


def start_fw_upload(local_path, remote_path, label):
    if fw_upload_status.get("state") == "running":
        return False
    threading.Thread(
        target=upload_firmware_worker, args=(local_path, remote_path, label),
        daemon=True,
    ).start()
    return True


GAME_DIRS = {
    "ps2": "/data/PCSX2/games",
    "ps4": "/data/nexHEN/pkgs",
    "wii": "/data/porpoise/games",
    "ps3": "/data/homebrew/PPSA99303/rpcs3/games",
    "ps5": "/data/homebrew",
    "wiiu": "/data/cemu/games",
    "switch": "/data/eden/roms",
}
PKG_DIR = "/data/nexHEN/pkgs"  # listed by nexHEN's Package Installer


def game_target(platform, filename):
    return PKG_DIR if filename.lower().endswith(".pkg") else GAME_DIRS[platform]


UPLOADS_DIR = Path("/opt/ps5-kraken/uploads")

NAS_HOST = os.environ.get("NAS_HOST", "192.168.0.1")
NAS_SHARE = os.environ.get("NAS_SHARE", "Games")
NAS_USER = os.environ.get("NAS_USER", "Admin")
NAS_PASS = os.environ.get("NAS_PASS", "")
NAS_SMB_PROTO = "SMB3"
NAS_PS5_MAP = {
    "PS2": "ps2",
    "PS3": "ps3",
    "PS4": "ps4",
    "PS5": "ps5",
    "Wii": "wii",
    "WiiU": "wiiu",
    "Switch": "switch",
}

# One of step (deploy-all.py), elf (installer payload), nas (folder) or url (single file).
APPS = [
    {"key": "ps5sx2", "group": "Emulators", "name": "PS5SX2", "desc": "PlayStation 2",
     "title": "PPSA99203", "step": "ps2"},
    {"key": "ps5sx3", "group": "Emulators", "name": "PS5SX3", "desc": "PlayStation 3 v1.10 (also needs PS3 firmware, below)",
     "title": "PPSA99303", "elf": "ps5sx3/PS5SX3-Installer.elf"},
    {"key": "porpoise", "group": "Emulators", "name": "Porpoise", "desc": "GameCube and Wii",
     "title": "PPSA99764", "step": "porpoise"},
    {"key": "playtendoh", "group": "Emulators", "name": "Playtendoh", "desc": "Wii U, Switch, 3DS and DS",
     "title": "PPSA99360", "nas": "PS5/PPSA99360-Playtendoh"},
    {"key": "playden", "group": "Emulators", "name": "Playden", "desc": "Your Steam, GOG and Epic PC games",
     "title": "FAKE77031", "step": "playden"},
    {"key": "recompstore", "group": "Stores", "name": "RecompStore", "desc": "Native ports, emulators and tools (v4.0.3)",
     "title": "PPSA92000", "step": "recomp"},
    {"key": "prosperostore", "group": "Stores", "name": "ProsperoStore", "desc": "Homebrew store (v1.000.124)",
     "title": "PPSA99000", "step": "stores"},
    {"key": "jobeeslair", "group": "Stores", "name": "Jobee'sLair", "desc": "Store with TorBox and phone companion (v1.0.2)",
     "file": "/data/homebrew/JobeesLair.exfat",
     "url": "https://github.com/JVK3R/JobeesLair/releases/download/v1.0.2/JobeesLair.exfat"},
    {"key": "blackbox", "group": "Stores", "name": "BlackBox", "desc": "Store with phone panel (v2.2.0)",
     "file": "/data/homebrew/BlackBox-2.2.0.exfat",
     "url": "https://github.com/D3ATHLY/blackbox/releases/download/2.2.0/BlackBox-2.2.0.exfat"},
    {"key": "pegasus", "group": "Stores", "name": "Pegasus DL+", "desc": "Download manager, file browser and phone/PC remote (v2.0.13)",
     "file": "/data/homebrew/PPSA99998.ffpfsc",
     "url": "https://github.com/pegasus-ps5/pegasus-dl/releases/download/native-v2.0.13/PPSA99998.ffpfsc"},
    {"key": "actionstore", "group": "Stores", "name": "ActionSTORE Unified", "desc": "PS1/PS2/PS3/Switch game store (v1.0.66)",
     "title": "PPSA99425", "shell_deploy": "PPSA99425"},
{"key": "ps5save", "group": "Tools", "name": "PS5Save", "desc": "USB save backup payload — plug in USB first (v4)",
     "elf": "payloads/ps5save-v4.elf", "manual": True},
    {"key": "psbox", "group": "Tools", "name": "PSBox Cloud Gaming", "desc": "Xbox Cloud Gaming, Remote Play and GeForce NOW (v2.0.1)",
     "title": "PPSA99810"},
    {"key": "ps5lm", "group": "Tools", "name": "PS5LM Plus", "desc": "Run AI models on the console (v0.8.3)",
     "title": "PPSA99581"},
    {"key": "prosperodrop", "group": "Tools", "name": "ProsperoDrop", "desc": "Download manager, torrent client and debrid (v2.2.6)",
     "elf": "prosperodrop/ProsperoDrop-PS5-v2.2.6.elf"},
    {"key": "patchdl", "group": "Tools", "name": "PatchDL", "desc": "Download official game updates from Sony (v0.3.22)",
     "elf": "patchdl/patchdl_0.3.22.elf"},
    {"key": "fgng", "group": "Tools", "name": "FGNG",
     "desc": "Frame generation (MOTION + FSR3). 30→60, 40→120, 60→120. Auto-starts per game (v1.0.1)",
     "elf": "fgng/ps5-fg-ng-1.0.1.elf", "manual": True},
    {"key": "ps5cleanup", "group": "Tools", "name": "PS5 Cleanup", "desc": "Clean jailbreak leftovers, backup and restore saves/trophies (v2.0)",
     "elf": "ps5-cleanup/ps5cleanup_v2.0.elf", "manual": True},
    {"key": "elnino", "group": "Tools", "name": "ElNino Autoloader",
     "desc": "Homescreen jailbreak tile — install once, then reboot. Loads kstuff+nexHEN (v1.0.8)",
     "elf": "elnino-autoloader/eymenhuda-elninoautoloader-v1.0.8.elf", "manual": True},
    {"key": "activator", "group": "Tools", "name": "AIO-Activator",
     "desc": "Offline account activation. Run once, then reboot", "step": "activator", "manual": True},
]

NAS_BIOS_FILES = [
    {
        "key": "ps2_pal",
        "name": "PS2 BIOS (PAL v2.30)",
        "desc": "Australian/European PS2 games",
        "nas_path": "BIOS/PS2/ps2-0230e-20080220.bin",
        "ps5_path": "/data/PCSX2/bios/ps2-0230e-20080220.bin",
    },
    {
        "key": "ps2_usa",
        "name": "PS2 BIOS (USA v2.30)",
        "desc": "American PS2 games",
        "nas_path": "BIOS/PS2/ps2-0230a-20080220.bin",
        "ps5_path": "/data/PCSX2/bios/ps2-0230a-20080220.bin",
    },
    {
        "key": "ps1_pal",
        "name": "PS1 BIOS (PAL)",
        "desc": "Australian/European PS1 games",
        "nas_path": "BIOS/PS1/scph5502.bin",
        "ps5_path": "/data/PCSX2/bios/scph5502.bin",
    },
    {
        "key": "ps1_usa",
        "name": "PS1 BIOS (USA)",
        "desc": "American PS1 games",
        "nas_path": "BIOS/PS1/scph5501.bin",
        "ps5_path": "/data/PCSX2/bios/scph5501.bin",
    },
]

xfer_status = {"state": "idle", "detail": "", "progress": ""}
xfer_lock = threading.Lock()
app_lock = threading.Lock()
sync_status = {"state": "idle", "detail": "", "results": []}
deploy_app_status = {"state": "idle", "detail": "", "progress": ""}


def start_xfer(label, job):
    """Run one game transfer in the background. job(status) does the work."""
    global xfer_status
    if not xfer_lock.acquire(blocking=False):
        return False
    xfer_status = {"state": "running", "detail": f"{label}...", "progress": ""}

    def worker():
        global xfer_status
        log(f"=== Transfer: {label} ===")
        try:
            xfer_status = {"state": "done", "detail": job(xfer_status) or f"{label} is on the PS5", "progress": ""}
        except Exception as e:
            xfer_status = {"state": "failed", "detail": f"{label}: {e}"[:200], "progress": ""}
        finally:
            xfer_lock.release()
        log(f"=== Transfer {xfer_status['state']}: {xfer_status['detail']} ===")

    threading.Thread(target=worker, daemon=True).start()
    return True


def local_to_ps5(local_path, remote_path, status):
    ftp = ftp_connect_dash()
    try:
        ftp_mkdirs_dash(ftp, remote_path.rsplit("/", 1)[0])
        with open(local_path, "rb") as f:
            ftp_store(ftp, remote_path, f, os.path.getsize(local_path), mb_progress(status))
    finally:
        ftp.close()


def nas_item_to_ps5(item, status):
    platform, name = item["game_key"], item["name"]
    if item.get("is_dir"):
        nas_folder_to_ps5(item["nas_path"], f"{GAME_DIRS[platform]}/{name}", status)
    else:
        nas_file_to_ps5(item["nas_path"], f"{game_target(platform, name)}/{name}", status)


def sync_items(items, status):
    failed = []
    for i, item in enumerate(items, 1):
        status.update(detail=f"{i} of {len(items)}: {item['name']}", progress="")
        try:
            nas_item_to_ps5(item, status)
        except Exception as e:
            log(f"  {item['name']} failed: {e}")
            failed.append(f"{item['name']} ({e})")
    if failed:
        raise OSError(f"{len(failed)} of {len(items)} failed: " + "; ".join(failed))
    return f"{len(items)} game{'s' if len(items) != 1 else ''} copied to the PS5"


def ftp_list_dir(remote_dir):
    """List a PS5 folder. A missing folder is empty; an unreachable PS5 raises."""
    ftp = ftp_connect_dash()
    try:
        try:
            ftp.cwd(remote_dir)
        except error_perm:
            return []
        lines = []
        ftp.retrlines("LIST", lines.append)
    finally:
        ftp.close()
    items = []
    for line in lines:
        parts = line.split(None, 8)
        if len(parts) >= 9 and parts[8] not in (".", ".."):
            is_dir = line.startswith("d")
            items.append({"name": parts[8], "size": 0 if is_dir else int(parts[4]), "is_dir": is_dir})
    return items


def _ftp_rmdir(ftp, path):
    lines = []
    ftp.retrlines(f"LIST {path}", lines.append)
    for line in lines:
        parts = line.split(None, 8)
        if len(parts) < 9 or parts[8] in (".", ".."):
            continue
        child = f"{path}/{parts[8]}"
        if line.startswith("d"):
            _ftp_rmdir(ftp, child)
        else:
            ftp.delete(child)
    ftp.rmd(path)


def ftp_delete_recursive(remote_path):
    ftp = ftp_connect_dash()
    try:
        try:
            ftp.delete(remote_path)
            return
        except error_perm:
            pass
        _ftp_rmdir(ftp, remote_path)
    finally:
        ftp.close()


def list_local_uploads():
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    files = []
    for f in sorted(UPLOADS_DIR.iterdir()):
        if f.is_file():
            size = f.stat().st_size
            files.append({
                "name": f.name,
                "size": size,
                "size_human": f"{size / (1024*1024):.1f} MB" if size > 1024*1024 else f"{size / 1024:.0f} KB",
            })
    return files


def nas_list_dir(subdir=""):
    if not NAS_PASS:
        return {"error": "NAS_PASS not set", "items": []}
    path = subdir.strip("/")
    ls_target = (path + "/*") if path else "*"
    cmd = [
        "smbclient", f"//{NAS_HOST}/{NAS_SHARE}",
        "-U", f"{NAS_USER}%{NAS_PASS}",
        "-m", NAS_SMB_PROTO,
        "-c", f"ls \"{ls_target}\"",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            err = proc.stderr.strip().split("\n")[-1] if proc.stderr.strip() else "unknown"
            return {"error": err[:120], "items": []}
        smb_re = re.compile(
            r"^\s\s(.+?)\s+([ADHNSR]+)\s+(\d+)\s+\w{3}\s+\w{3}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\s+\d{4}$"
        )
        items = []
        for line in proc.stdout.strip().split("\n"):
            if "blocks of size" in line or "blocks available" in line:
                continue
            m = smb_re.match(line)
            if not m:
                continue
            name = m.group(1)
            if name in (".", ".."):
                continue
            attrs = m.group(2)
            size = int(m.group(3))
            is_dir = "D" in attrs
            items.append({"name": name, "size": size, "is_dir": is_dir})
        return {"error": "", "items": items}
    except subprocess.TimeoutExpired:
        return {"error": "NAS connection timed out", "items": []}
    except Exception as e:
        return {"error": str(e)[:120], "items": []}


def sync_check_worker():
    global sync_status
    sync_status = {"state": "running", "detail": "Scanning...", "results": []}
    log("=== Sync check: NAS vs PS5 ===")
    if not port_open(PS5_IP, FTP_PORT, 2):
        sync_status = {"state": "failed", "detail": "The PS5 is not reachable. Jailbreak it first.", "results": []}
        return
    app_folders = {a["nas"] for a in APPS if a.get("nas")}
    results = []
    total_missing = 0
    for nas_folder, game_key in NAS_PS5_MAP.items():
        sync_status["detail"] = f"Checking {nas_folder}..."
        nas_result = nas_list_dir(nas_folder)
        if nas_result["error"]:
            results.append({"platform": nas_folder, "game_key": game_key,
                            "error": nas_result["error"], "missing": []})
            continue
        nas_items = {f["name"]: f for f in nas_result["items"]
                     if f"{nas_folder}/{f['name']}" not in app_folders}
        try:
            ps5_list = [f for d in sorted({GAME_DIRS[game_key], game_target(game_key, ".pkg")})
                        for f in ftp_list_dir(d)]
        except Exception as e:
            sync_status = {"state": "failed", "detail": f"Lost the PS5 connection: {e}"[:160], "results": []}
            return
        ps5_names = {f["name"].lower() for f in ps5_list if not f["name"].endswith(".part")}
        ps5_bases = {os.path.splitext(n)[0] for n in ps5_names}
        missing = []
        for name, info in sorted(nas_items.items()):
            base = os.path.splitext(name)[0].lower()
            if name.lower() not in ps5_names and base not in ps5_bases:
                missing.append({
                    "name": name, "size": info["size"],
                    "is_dir": info.get("is_dir", False),
                    "nas_path": f"{nas_folder}/{name}", "game_key": game_key,
                })
        total_missing += len(missing)
        results.append({
            "platform": nas_folder, "game_key": game_key, "error": "",
            "missing": missing, "nas_count": len(nas_items), "ps5_count": len(ps5_list),
        })
    detail = f"{total_missing} new file{'s' if total_missing != 1 else ''} found" if total_missing else "PS5 is up to date"
    sync_status = {"state": "done", "detail": detail, "results": results}
    log(f"=== Sync check complete: {detail} ===")


def start_sync_check():
    if sync_status.get("state") == "running":
        return False
    threading.Thread(target=sync_check_worker, daemon=True).start()
    return True


def ps5_app_state():
    """Map app key -> installed. Raises when FTP is not reachable."""
    homebrew = {f["name"] for f in ftp_list_dir("/data/homebrew")}
    state = {}
    for app in APPS:
        if app.get("manual"):
            continue
        if app.get("file"):
            state[app["key"]] = app["file"].rsplit("/", 1)[1] in homebrew
        elif app.get("title"):
            state[app["key"]] = app["title"] in homebrew and any(
                f["name"] == "eboot.bin" for f in ftp_list_dir("/data/homebrew/" + app["title"]))
        else:
            state[app["key"]] = True
    return state


def shell_deploy_app(title_id, status):
    """Deploy an app to the PS5 via shell http_get from /opt/ps5-kraken/apps/."""
    local_dir = APPS_DIR / title_id
    if not local_dir.is_dir():
        raise OSError(f"App directory not found: {local_dir}")

    files = []
    for root, dirs, filenames in os.walk(local_dir):
        for f in filenames:
            full = os.path.join(root, f)
            rel = os.path.relpath(full, local_dir)
            files.append(rel)

    remote_base = f"/data/homebrew/{title_id}"
    base_url = f"http://{CONTAINER_IP}:{LISTEN_PORT}/apps/{title_id}"

    s = socket.create_connection((PS5_IP, SHELL_PORT), timeout=10)
    s.settimeout(30)
    time.sleep(0.5)
    try:
        s.recv(4096)
    except socket.timeout:
        pass

    def shell_run(cmd, wait=3):
        s.sendall((cmd + "\n").encode())
        time.sleep(wait)
        out = b""
        while True:
            try:
                chunk = s.recv(16384)
                if not chunk:
                    break
                out += chunk
            except socket.timeout:
                break
        return out.decode(errors="replace")

    dirs_needed = set()
    for f in files:
        d = os.path.dirname(f)
        while d:
            dirs_needed.add(d)
            d = os.path.dirname(d)

    status.update(progress="Creating directories...")
    shell_run(f"mkdir {remote_base}", wait=1)
    for d in sorted(dirs_needed):
        shell_run(f"mkdir {remote_base}/{d}", wait=1)

    failed = []
    for i, f in enumerate(sorted(files)):
        pct = f"{i + 1}/{len(files)}"
        status.update(progress=f"[{pct}] {f}")
        log(f"  shell deploy [{pct}] {f}")
        url = f"{base_url}/{f}"
        dest = f"{remote_base}/{f}"
        result = shell_run(f"http_get -o {dest} {url}", wait=8)
        if "failed" in result.lower():
            failed.append(f)
            log(f"  FAILED: {f} — {result.strip()[:80]}")

    s.close()

    if failed:
        raise OSError(f"{len(failed)} files failed: {', '.join(failed[:5])}")
    return f"Installed {title_id} ({len(files)} files)"


def install_app(app, status):
    status.update(detail=f"Installing {app['name']}...", progress="")
    if app.get("shell_deploy"):
        shell_deploy_app(app["shell_deploy"], status)
    elif app.get("step"):
        failed = run_deploy_script({app["step"]}, lambda line: status.update(progress=line.strip()[:120]))
        if failed:
            raise OSError("; ".join(failed))
        if app["step"] in ("ps2", "recomp", "activator"):
            return f"{app['name']} started. Watch for its message on the PS5"
    elif app.get("elf"):
        ok, msg = send_payload(app["elf"])
        if not ok:
            raise OSError(msg)
        return f"{app['name']} started. Watch for its message on the PS5"
    elif app.get("nas"):
        nas_folder_to_ps5(app["nas"], "/data/homebrew/" + app["title"], status)
    else:
        url_to_ps5(app["url"], app["file"], status)


def install_missing(status):
    """Install every app that is not on the PS5 yet. Returns a list of failures."""
    if not port_open(PS5_IP, FTP_PORT, 2):
        status.update(detail="Starting FTP on the PS5...", progress="")
        failed = run_deploy_script(set())  # no steps: only makes sure FTP is up
        if failed:
            return failed
    installed = ps5_app_state()
    failed = []
    if not port_open(PS5_IP, NEXHEN_PORT, 2):
        failed += run_deploy_script({"allowlist"})  # only AniketosHEN uses the allowlist
    for app in APPS:
        if app.get("manual") or installed.get(app["key"], True):
            continue
        if not any(app.get(k) for k in ("step", "elf", "nas", "url", "file", "shell_deploy")):
            continue
        try:
            install_app(app, status)
            log(f"  {app['name']}: sent")
            if app.get("elf") or app.get("step") in ("ps2", "recomp"):
                time.sleep(INSTALLER_DELAY)
        except Exception as e:
            log(f"  {app['name']} failed: {e}")
            failed.append(f"{app['name']}: {e}")
    return failed


def bios_to_ps5(bios, status):
    nas_file_to_ps5(bios["nas_path"], bios["ps5_path"], status)


def run_app_job(label, job):
    """Run job(status) as the single active app job. Returns True on success, None if busy."""
    global deploy_app_status
    if not app_lock.acquire(blocking=False):
        return None
    try:
        deploy_app_status = {"state": "running", "detail": f"{label}...", "progress": ""}
        log(f"=== {label} ===")
        try:
            detail = job(deploy_app_status) or f"{label}: done"
            deploy_app_status = {"state": "done", "detail": detail, "progress": ""}
        except Exception as e:
            deploy_app_status = {"state": "failed", "detail": f"{label}: {e}"[:300], "progress": ""}
        log(f"=== {deploy_app_status['detail']} ===")
        return deploy_app_status["state"] == "done"
    finally:
        app_lock.release()


def start_app_job(label, job):
    if app_lock.locked():
        return False
    threading.Thread(target=run_app_job, args=(label, job), daemon=True).start()
    return True


def setup_job(status):
    status["detail"] = "Sending payloads..."
    if not deploy_all():
        raise OSError("could not send the payloads; is the PS5 still jailbroken?")
    if RUN_APPS_AFTER_AUTODEPLOY:
        time.sleep(APPS_DELAY)
        failed = install_missing(status)
        if failed:
            raise OSError("; ".join(failed))
    return "Everything is set up. Installers may still be finishing on the PS5"


def autodeploy_enabled():
    return AUTODEPLOY_ENABLED_FILE.exists()


def set_autodeploy(enabled):
    if enabled:
        AUTODEPLOY_ENABLED_FILE.touch()
    elif AUTODEPLOY_ENABLED_FILE.exists():
        AUTODEPLOY_ENABLED_FILE.unlink()


def wait_for_hen_offline():
    """Return after about 30s without HEN, so a HEN reload does not count as a reboot."""
    misses = 0
    while misses < 3:
        misses = 0 if hen_up() else misses + 1
        time.sleep(10)


def watcher_loop():
    global watcher_status
    log("Auto-setup watcher started")
    set_autodeploy(True)

    while True:
        if not autodeploy_enabled():
            watcher_status = {"state": "disabled", "detail": "Auto-setup is off"}
            time.sleep(5)
            continue

        if FLAG_FILE.exists():
            watcher_status = {"state": "done", "detail": "Setup has run since the last jailbreak"}
            wait_for_hen_offline()
            FLAG_FILE.unlink(missing_ok=True)
            log("PS5 went offline - ready for next jailbreak")

        watcher_status = {"state": "watching", "detail": "Waiting for the next jailbreak"}
        while autodeploy_enabled() and not hen_up() and not FLAG_FILE.exists():
            time.sleep(5)
        if not autodeploy_enabled() or FLAG_FILE.exists():
            continue

        log("HEN detected - waiting 10s to stabilize...")
        watcher_status = {"state": "stabilizing", "detail": "HEN detected, letting it settle"}
        time.sleep(10)
        if not hen_up():
            log("HEN went away during stabilization")
            continue

        watcher_status = {"state": "deploying", "detail": "Setting up the PS5"}
        run_app_job("Setup", setup_job)
        if not FLAG_FILE.exists():
            time.sleep(30)


def get_terminal(lines=80):
    """Read recent ps5-host journal entries."""
    try:
        out = subprocess.check_output(
            ["journalctl", "-u", "ps5-host", "--no-pager", "-n", str(lines),
             "--output", "short-iso"],
            stderr=subprocess.STDOUT, timeout=5,
        ).decode(errors="replace")
        return out.strip().split("\n")
    except Exception as e:
        return [f"(journal read failed: {e})"]


def list_payloads():
    payloads = []
    for elf in sorted(ARTIFACTS.rglob("*.elf")):
        rel = elf.relative_to(ARTIFACTS)
        size = elf.stat().st_size
        payloads.append({
            "path": str(rel),
            "name": elf.stem,
            "size": size,
            "size_human": f"{size / 1024 / 1024:.1f} MB" if size > 1024 * 1024 else f"{size / 1024:.0f} KB",
        })
    return payloads


DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="PS5 Kraken">
<title>PS5 Kraken</title>
<style>
:root {
  --bg: #07090c; --card: #0d1117; --border: #1f2833; --text: #ededed; --dim: #93a4bd;
  --accent: #1fa8e0; --green: #4cc777; --red: #f0705f; --yellow: #ffcd3c;
}
* { margin: 0; padding: 0; box-sizing: border-box; }
body { font: 15px/1.45 -apple-system, system-ui, 'Segoe UI', sans-serif; background: var(--bg);
  color: var(--text); padding: 16px; max-width: 760px; margin: 0 auto; }
header { display: flex; justify-content: space-between; align-items: center; padding: 4px 2px 16px; }
h1 { font-size: 21px; letter-spacing: -0.3px; }
h1 span { color: var(--accent); }
h2 { font-size: 17px; }
h3 { font-size: 13px; color: var(--dim); font-weight: 600; margin: 18px 0 4px; }
section, details.card { background: var(--card); border: 1px solid var(--border); border-radius: 14px;
  padding: 16px; margin-bottom: 14px; }
.head { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
.dim { color: var(--dim); font-size: 13px; }
.badge { padding: 4px 12px; border-radius: 20px; font-size: 13px; font-weight: 600; background: #1a222d; color: var(--dim); }
.badge.ready { background: #11301d; color: var(--green); }
.badge.exploited { background: #332a0e; color: var(--yellow); }
.badge.offline { background: #351813; color: var(--red); }
button { font: inherit; font-size: 14px; font-weight: 600; min-height: 40px; padding: 8px 16px; border-radius: 10px;
  border: 1px solid var(--border); background: #151c26; color: var(--text); cursor: pointer; }
button:hover:not(:disabled) { border-color: var(--accent); }
button.primary { background: var(--accent); border-color: var(--accent); color: #04121a; }
button.on { border-color: var(--accent); color: var(--accent); }
button.quiet { background: none; color: var(--dim); }
button:disabled { opacity: .45; cursor: default; }
button:focus-visible, input:focus-visible, summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
#headline { font-size: 19px; margin-bottom: 4px; }
#next { margin: 0 0 14px 20px; }
#next:empty { display: none; }
.services { display: flex; gap: 14px; flex-wrap: wrap; margin-top: 14px; }
.services span::before { content: ''; display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: #3a4655; margin-right: 6px; }
.services span.up::before { background: var(--green); }
.item { display: flex; align-items: center; gap: 12px; padding: 9px 0; border-top: 1px solid var(--border); }
.item .grow { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.item input { width: 20px; height: 20px; accent-color: var(--accent); }
.ok { color: var(--green); font-size: 13px; font-weight: 600; white-space: nowrap; }
.err { color: var(--red); }
.job { margin-top: 12px; padding: 10px 12px; border-radius: 10px; background: #131a24; font-size: 14px; overflow-wrap: anywhere; }
.job:empty { display: none; }
.job.failed { color: var(--red); }
.job.done { color: var(--green); }
.btns { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 12px; }
input[type=text], input[type=url] { width: 100%; min-height: 42px; padding: 9px 12px; margin-top: 8px; font: inherit;
  border: 1px solid var(--border); border-radius: 10px; background: #080b10; color: var(--text); }
summary { cursor: pointer; font-weight: 600; min-height: 28px; }
pre { background: #04060a; border-radius: 8px; padding: 10px; margin-top: 6px; font-size: 12px; line-height: 1.5;
  color: var(--dim); max-height: 280px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; }
#toast { position: fixed; bottom: 20px; left: 50%; transform: translateX(-50%); max-width: 90vw; background: #1a222d;
  border: 1px solid var(--border); padding: 10px 18px; border-radius: 12px; opacity: 0; transition: opacity .2s; pointer-events: none; }
#toast.show { opacity: 1; }
</style>
</head>
<body>
<header><h1><span>PS5</span> Kraken</h1><span id="badge" class="badge">Checking</span></header>

<section>
  <h2 id="headline">Checking the PS5...</h2>
  <ol id="next" class="dim"></ol>
  <div class="btns" style="margin-top:0">
    <button class="primary" id="setup">Set up now</button>
    <button id="auto" aria-pressed="false">Auto-setup</button>
  </div>
  <p class="dim" style="margin-top:8px">Setup starts the background tools and installs any app that is missing.</p>
  <div class="job" id="setup-job" role="status"></div>
  <div class="services dim" id="services"></div>
</section>

<section>
  <div class="head"><h2>Emulators and stores</h2><span class="dim" id="apps-note"></span></div>
  <div id="apps"></div>
  <div class="job" id="app-job" role="status"></div>
</section>

<section>
  <div class="head"><h2>Games</h2><button class="primary" id="sync">Find new games on NAS</button></div>
  <div class="job" id="xfer-job" role="status"></div>
  <div id="sync-out"></div>
  <details style="margin-top:14px">
    <summary>Browse or add games one at a time</summary>
    <div class="btns" id="platforms"></div>
    <p class="dim" id="folder" style="margin-top:8px"></p>
    <div class="btns">
      <button id="b-ps5">On the PS5</button><button id="b-nas">On the NAS</button><button id="b-local">On this server</button>
    </div>
    <div id="files" style="margin-top:10px"></div>
    <h3>From a link</h3>
    <input type="url" id="url" placeholder="https://..." aria-label="Download link">
    <input type="text" id="fname" placeholder="File name" aria-label="File name">
    <div class="btns"><button id="b-url">Download to PS5</button></div>
  </details>
</section>

<details class="card">
  <summary>BIOS and firmware</summary>
  <p class="dim" style="margin-top:6px">Needed once per emulator. Files stay on the PS5 after a reboot.</p>
  <div id="bios" style="margin-top:10px"></div>
  <div class="job" id="fw-job" role="status"></div>
</details>

<details class="card" id="ps5upload-section">
  <summary>PS5 Manager (ps5upload)</summary>
  <div id="ps5u-status" style="margin:10px 0"></div>
  <div class="btns" style="margin:8px 0">
    <button onclick="ps5uAction('helper')">Send Helper</button>
    <button onclick="ps5uAction('wake')">Wake PS5</button>
    <button onclick="ps5uAction('standby')">Standby</button>
    <button onclick="ps5uAction('reboot')">Reboot PS5</button>
  </div>
  <div id="ps5u-queue" style="margin:8px 0"></div>
  <div id="ps5u-storage" style="margin:8px 0"></div>
</details>

<details class="card" id="advanced">
  <summary>Advanced: payloads and logs</summary>
  <h3>Jailbreak log</h3><pre id="log-host"></pre>
  <h3>Dashboard log</h3><pre id="log-dash"></pre>
  <h3>Send a single payload</h3>
  <p class="dim">For troubleshooting. Setup already sends the ones you need.</p>
  <div id="payloads"></div>
</details>
<div id="toast" role="alert"></div>

<script>
const $ = id => document.getElementById(id);
const PLATFORMS = {
  ps2: ['PS2', '/data/PCSX2/games'], ps3: ['PS3', '/data/homebrew/PPSA99303/rpcs3/games'],
  ps4: ['PS4', '/data/nexHEN/pkgs'], ps5: ['PS5', '/data/homebrew'], wii: ['Wii / GameCube', '/data/porpoise/games'],
  wiiu: ['Wii U', '/data/cemu/games'], 'switch': ['Switch', '/data/eden/roms'],
};
let st = null, installed = null, catalog = null, platform = 'ps2', syncing = false, missing = [], wasBusy = false;

function el(tag, props, ...kids) {
  const n = Object.assign(document.createElement(tag), props || {});
  n.append(...kids.filter(k => k != null));
  return n;
}
function button(text, onclick, cls) { return el('button', {textContent: text, onclick, className: cls || ''}); }
function row(title, desc, ...right) {
  return el('div', {className: 'item'}, el('div', {className: 'grow'}, el('div', {textContent: title}),
    desc ? el('div', {className: 'dim', textContent: desc}) : null), ...right);
}
let toastTimer;
function toast(msg) {
  $('toast').textContent = msg; $('toast').classList.add('show');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').classList.remove('show'), 4000);
}
const get = path => fetch(path).then(r => r.json());
async function post(path, body) {
  let r;
  try { r = await fetch(path, {method: 'POST', body: JSON.stringify(body || {})}).then(r => r.json()); }
  catch (e) { r = {ok: false, error: 'The dashboard server is not answering.'}; }
  if (!r.ok) toast(r.error);
  refresh();
  return r.ok;
}
function size(b) {
  return b >= 1073741824 ? (b / 1073741824).toFixed(1) + ' GB' : b >= 1048576 ? (b / 1048576).toFixed(0) + ' MB' : Math.ceil(b / 1024) + ' KB';
}
function showJob(id, job) {
  $(id).className = 'job ' + job.state;
  $(id).textContent = job.state === 'idle' ? '' : [job.detail, job.progress].filter(Boolean).join(' - ');
}

function render() {
  const ready = st.state === 'ready', busy = st.app_job.state === 'running';
  $('badge').className = 'badge ' + st.state;
  $('badge').textContent = {ready: 'Ready', exploited: 'HEN not loaded', offline: 'Not jailbroken'}[st.state];
  $('headline').textContent = ready ? (busy ? 'Working on your PS5' : st.hen + ' is running')
    : st.state === 'exploited' ? 'Almost there: load HEN' : 'The PS5 is off or not jailbroken';
  const steps = ready ? [] : ["Tap the ElNino Autoloader tile on the Home screen (or open User's Guide)", 'Wait for the jailbreak to complete',
    'Go back to the Home screen' + (st.auto ? '. Setup then starts by itself' : ', then press Set up now')];
  $('next').start = st.state === 'exploited' ? 2 : 1;
  $('next').replaceChildren(...steps.slice(st.state === 'exploited' ? 1 : 0).map(t => el('li', {textContent: t})));
  $('setup').disabled = !ready || busy;
  $('auto').textContent = 'Auto-setup: ' + (st.auto ? 'on' : 'off');
  $('auto').className = st.auto ? 'on' : '';
  $('auto').setAttribute('aria-pressed', st.auto);
  $('services').replaceChildren(...Object.entries(st.services).map(([k, v]) =>
    el('span', {className: v ? 'up' : '', textContent: k + (v ? ' on' : ' off')})));
  const setup = /^(Setup|Everything is set up)/.test(st.app_job.detail) || st.watcher.state === 'deploying';
  const settling = {state: 'running', detail: st.watcher.detail, progress: ''};
  showJob('setup-job', st.watcher.state === 'stabilizing' ? settling : setup ? st.app_job : {state: 'idle'});
  const bios = / BIOS \(/.test(st.app_job.detail);
  showJob('app-job', setup || bios ? {state: 'idle'} : st.app_job);
  showJob('xfer-job', st.xfer_job);
  showJob('fw-job', bios && st.fw_job.state !== 'running' ? st.app_job : st.fw_job);
  $('sync').disabled = !st.services.FTP || syncing || st.xfer_job.state === 'running';
  $('b-url').disabled = $('b-ps5').disabled = !st.services.FTP;
  $('bios').querySelectorAll('button').forEach(b => b.disabled = !st.services.FTP || busy);
  renderApps(ready, busy);
}

function renderApps(ready, busy) {
  if (!catalog) return;
  $('apps-note').textContent = !ready ? 'Jailbreak the PS5 to install' : !st.services.FTP ? 'FTP is off. Set up now will start it' : !installed ? 'Checking what is installed...' : '';
  const key = JSON.stringify([ready, busy, installed]);
  if ($('apps').dataset.key === key) return;
  $('apps').dataset.key = key;
  const out = [];
  for (const group of [...new Set(catalog.apps.map(a => a.group))]) {
    out.push(el('h3', {textContent: group}));
    for (const a of catalog.apps.filter(a => a.group === group)) {
      const has = installed && installed[a.key];
      const b = button(a.manual ? 'Run' : has ? 'Reinstall' : 'Install', () => {
        if ((has || a.manual) && !confirm((a.manual ? 'Run ' : 'Reinstall ') + a.name + '?')) return;
        post('/api/apps/deploy', {app: a.key});
      }, has || a.manual ? 'quiet' : '');
      b.disabled = !ready || busy;
      b.setAttribute('aria-label', b.textContent + ' ' + a.name);
      out.push(row(a.name, a.desc, has ? el('span', {className: 'ok', textContent: 'Installed'}) : null, b));
    }
  }
  $('apps').replaceChildren(...out);
}

let checking = false;
async function checkInstalled() {
  if (checking) return;
  checking = true;
  try { const r = await get('/api/apps/installed'); installed = r.ok ? r.installed : null; } catch (e) {}
  checking = false;
}

let refreshing = false;
async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    st = await get('/api/status');
    const busy = st.app_job.state === 'running';
    if (st.state !== 'ready' || !st.services.FTP) installed = null;
    else if (!installed || (wasBusy && !busy)) checkInstalled();
    wasBusy = busy;
    render();
  } catch (e) {
    $('badge').className = 'badge offline'; $('badge').textContent = 'No connection';
    $('headline').textContent = 'The dashboard server is not answering';
    $('next').replaceChildren();
  }
  refreshing = false;
}

async function runSync() {
  syncing = true; $('sync').disabled = true;
  $('sync-out').replaceChildren(el('p', {className: 'dim', textContent: 'Comparing the NAS with the PS5...'}));
  if (!await post('/api/sync/check')) { syncing = false; $('sync-out').replaceChildren(); return; }
  let s;
  do { await new Promise(r => setTimeout(r, 1000)); try { s = await get('/api/sync/status'); } catch (e) {} }
  while (!s || s.state === 'running');
  syncing = false;
  const out = [];
  missing = [];
  if (s.state === 'failed') out.push(el('p', {className: 'err', textContent: s.detail}));
  for (const p of s.results) {
    if (p.error) out.push(el('p', {className: 'err', textContent: p.platform + ': ' + p.error}));
    if (!p.missing.length) continue;
    out.push(el('h3', {textContent: p.platform}));
    for (const f of p.missing) {
      const box = el('input', {type: 'checkbox', checked: true});
      missing.push([box, f]);
      out.push(el('label', {className: 'item'}, box, el('span', {className: 'grow', textContent: f.name}),
        el('span', {className: 'dim', textContent: f.is_dir ? 'Folder' : size(f.size)})));
    }
  }
  if (missing.length) out.push(el('div', {className: 'btns'},
    button('All', () => missing.forEach(m => m[0].checked = true), 'quiet'),
    button('None', () => missing.forEach(m => m[0].checked = false), 'quiet'),
    button('Copy selected to PS5', async () => {
      const items = missing.filter(m => m[0].checked).map(m => m[1]);
      if (!items.length) return toast('Select at least one game.');
      await post('/api/sync/all', {items});
    }, 'primary')));
  else if (s.state === 'done' && !s.results.some(r => r.error)) out.push(el('p', {className: 'ok', textContent: 'Every NAS game is on the PS5.'}));
  $('sync-out').replaceChildren(...out);
  render();
}

function setPlatform(p) {
  platform = p;
  $('platforms').replaceChildren(...Object.entries(PLATFORMS).map(([k, v]) => {
    const b = button(v[0], () => setPlatform(k), k === p ? 'on' : '');
    b.setAttribute('aria-pressed', k === p);
    return b;
  }));
  $('folder').textContent = 'Goes to ' + PLATFORMS[p][1] + (p === 'ps5' ? ' (.pkg files go to /data/nexHEN/pkgs)' : '')
    + (p === 'ps4' ? '. Install them from the nexHEN Package Installer' : '');
  $('files').replaceChildren();
}
async function browse(path, onItem) {
  $('files').replaceChildren(el('p', {className: 'dim', textContent: 'Loading...'}));
  let r;
  try { r = await get(path); } catch (e) { r = {error: 'The dashboard server is not answering.', items: []}; }
  if (r.error) $('files').replaceChildren(el('p', {className: 'err', textContent: r.error}));
  else if (!r.items.length) $('files').replaceChildren(el('p', {className: 'dim', textContent: 'Nothing here yet.'}));
  else $('files').replaceChildren(...r.items.map(f => row(f.name, f.is_dir ? 'Folder' : size(f.size), ...onItem(f))));
}
function browseNas(path) {
  const up = path ? button('Up one folder', () => browseNas(path.split('/').slice(0, -1).join('/')), 'quiet') : null;
  browse('/api/nas/list?path=' + encodeURIComponent(path), f => {
    const full = path ? path + '/' + f.name : f.name;
    const copy = button('Copy', () => {
      if (confirm('Copy ' + f.name + ' to the PS5 as a ' + PLATFORMS[platform][0] + ' game?'))
        post('/api/games/nas', {path: full, filename: f.name, is_dir: f.is_dir, dir: platform});
    });
    return f.is_dir ? [button('Open', () => browseNas(full), 'quiet'), path ? copy : null] : [copy];
  }).then(() => { if (up) $('files').prepend(up); });
}

$('setup').onclick = () => post('/api/setup');
$('auto').onclick = () => post('/api/autodeploy/toggle');
$('sync').onclick = runSync;
const NAS_MAP = {ps2:'PS2',ps3:'PS3',ps4:'PS4',ps5:'PS5',wii:'Wii',wiiu:'WiiU','switch':'Switch'};
function browsePS5() {
  browse('/api/games/list?dir=' + platform, f => [button('Delete', () => {
    if (confirm('Delete ' + f.name + ' from the PS5?'))
      post('/api/games/delete', {name: f.name, dir: platform}).then(ok => { if (ok) { toast('Deleted ' + f.name); browsePS5(); } });
  }, 'quiet')]);
}
$('b-ps5').onclick = browsePS5;
$('b-nas').onclick = () => browseNas(NAS_MAP[platform] || '');
$('b-local').onclick = () => browse('/api/games/local', f => [button('Copy', () => post('/api/games/local', {filename: f.name, dir: platform}))]);
$('url').oninput = () => {
  try { $('fname').value = decodeURIComponent(new URL($('url').value).pathname.split('/').pop()); } catch (e) {}
};
$('b-url').onclick = async () => {
  if (await post('/api/games/url', {url: $('url').value, filename: $('fname').value, dir: platform})) $('url').value = $('fname').value = '';
};

async function refreshLogs() {
  if (!$('advanced').open) return;
  try {
    const r = await get('/api/logs');
    for (const [id, lines] of [['log-host', r.host], ['log-dash', r.dashboard]]) {
      const box = $(id), stick = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
      if (String(getSelection())) continue;
      box.textContent = lines.join('\n');
      if (stick) box.scrollTop = box.scrollHeight;
    }
  } catch (e) {}
}
$('advanced').ontoggle = refreshLogs;

async function init() {
  setPlatform('ps2');
  refresh();
  catalog = await get('/api/apps/list');
  $('bios').replaceChildren(
    row('PS3 firmware', 'Required by PS5SX3', button('Copy', () => post('/api/upload-fw', {which: 'ps3fw'}))),
    row('OpenPS2BIOS', 'Free PS2 BIOS replacement', button('Copy', () => post('/api/upload-fw', {which: 'ps2bios'}))),
    ...catalog.bios.map(b => row(b.name, b.desc, button('Copy', () => post('/api/apps/deploy', {bios: b.key})))));
  if (st) render();
  const payloads = await get('/api/payloads');
  $('payloads').replaceChildren(...payloads.map(p => row(p.name, p.path + ', ' + p.size_human, button('Send', () => {
    if (confirm('Send ' + p.name + ' to the PS5?')) post('/api/send', {path: p.path}).then(ok => ok && toast('Sent ' + p.name));
  }, 'quiet'))));
}
async function ps5uRefresh() {
  try {
    const r = await get('/api/ps5upload/status');
    const s = $('ps5u-status');
    if (!r || !r.available) {
      s.innerHTML = '<span class="dim">ps5upload engine not running</span>';
      $('ps5upload-section').style.opacity = '0.5';
      return;
    }
    $('ps5upload-section').style.opacity = '1';
    let html = '<span class="ok">Engine v' + r.version + '</span>';
    if (r.ps5 && r.ps5.status) html += ' &mdash; PS5: ' + r.ps5.status;
    s.innerHTML = html;
    const q = $('ps5u-queue');
    if (r.queue && r.queue.length) {
      q.innerHTML = '<b>Queue:</b> ' + r.queue.map(i => i.name || i.kind || 'item').join(', ');
    } else {
      q.innerHTML = '<span class="dim">No pending transfers</span>';
    }
  } catch (e) {}
}
async function ps5uAction(action) {
  if (action === 'helper') {
    if (!confirm('Send ps5upload helper to PS5?')) return;
    const r = await post('/api/ps5upload/helper');
    toast(r ? 'Helper sent' : 'Failed to send helper');
  } else if (action === 'wake') {
    await post('/api/ps5upload/power', {action: 'wake'});
    toast('Wake signal sent');
  } else {
    if (!confirm(action.charAt(0).toUpperCase() + action.slice(1) + ' the PS5?')) return;
    const r = await post('/api/ps5upload/power', {action});
    toast(r ? action + ' sent' : 'Failed');
  }
}
init();
setInterval(refresh, 3000);
setInterval(refreshLogs, 3000);
setInterval(ps5uRefresh, 5000);
ps5uRefresh();
</script>
</body>
</html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def respond_json(self, data, code=200):
        body = json.dumps(data).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", len(body))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def respond_html(self, html):
        body = html.encode()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", len(body))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def serve_app_file(self, rel_path):
        safe = Path(rel_path)
        if ".." in safe.parts:
            self.send_error(403)
            return
        fpath = APPS_DIR / safe
        if not fpath.is_file():
            self.send_error(404)
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", fpath.stat().st_size)
            self.end_headers()
            with open(fpath, "rb") as f:
                while chunk := f.read(65536):
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def read_json(self):
        length = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(length)) if length else {}

    def do_GET(self):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        path = url.path
        if path == "/":
            self.respond_html(DASHBOARD_HTML)
        elif path == "/api/status":
            self.respond_json({
                **ps5_status(),
                "auto": autodeploy_enabled(),
                "watcher": watcher_status,
                "app_job": deploy_app_status,
                "xfer_job": xfer_status,
                "fw_job": fw_upload_status,
                "ps5upload": ps5upload_api.available() if ps5upload_api else False,
            })
        elif path == "/api/payloads":
            self.respond_json(list_payloads())
        elif path == "/api/logs":
            with lock:
                lines = list(log_lines)
            self.respond_json({"dashboard": lines, "host": get_terminal(100)})
        elif path == "/api/apps/list":
            self.respond_json({
                "apps": [{k: a.get(k) for k in ("key", "group", "name", "desc", "manual")} for a in APPS],
                "bios": [{k: b[k] for k in ("key", "name", "desc")} for b in NAS_BIOS_FILES],
            })
        elif path == "/api/apps/installed":
            try:
                self.respond_json({"ok": True, "installed": ps5_app_state()})
            except Exception as e:
                self.respond_json({"ok": False, "error": str(e)})
        elif path == "/api/games/list":
            platform = query.get("dir", ["ps2"])[0]
            try:
                self.respond_json({"error": "", "items": ftp_list_dir(GAME_DIRS.get(platform, GAME_DIRS["ps2"]))})
            except Exception:
                self.respond_json({"error": "The PS5 is not reachable. Jailbreak it first.", "items": []})
        elif path == "/api/games/local":
            self.respond_json({"error": "", "items": list_local_uploads()})
        elif path == "/api/nas/list":
            self.respond_json(nas_list_dir(query.get("path", [""])[0]))
        elif path == "/api/sync/status":
            self.respond_json(sync_status)
        elif path == "/api/ps5upload/status":
            if ps5upload_api and ps5upload_api.available():
                self.respond_json({"available": True, "version": ps5upload_api.version(),
                                   "ps5": ps5upload_api.ps5_status(PS5_IP),
                                   "queue": ps5upload_api.queue_status()})
            else:
                self.respond_json({"available": False})
        elif path == "/api/ps5upload/games":
            self.respond_json({"games": ps5upload_api.games_library() if ps5upload_api else []})
        elif path == "/api/ps5upload/volumes":
            self.respond_json((ps5upload_api.volumes(PS5_IP) if ps5upload_api else None) or {"error": "unavailable"})
        elif path == "/api/ps5upload/saves":
            self.respond_json((ps5upload_api.save_backup(PS5_IP) if ps5upload_api else None) or {"error": "unavailable"})
        elif path.startswith("/apps/"):
            self.serve_app_file(path[6:])
        else:
            self.send_error(404)

    def do_POST(self):
        body = self.read_json()
        busy = "Something else is still running. Wait for it to finish."
        ok, error = False, busy
        if self.path == "/api/send":
            ok, error = send_payload(body.get("path", ""))
        elif self.path == "/api/setup":
            ok = start_app_job("Setup", setup_job)
        elif self.path == "/api/autodeploy/toggle":
            set_autodeploy(not autodeploy_enabled())
            log(f"Auto-setup {'enabled' if autodeploy_enabled() else 'disabled'}")
            ok = True
        elif self.path == "/api/upload-fw":
            files = {"ps3fw": (PS3_FW_LOCAL, PS3_FW_REMOTE, "PS3 firmware"),
                     "ps2bios": (PS2_BIOS_LOCAL, PS2_BIOS_REMOTE, "OpenPS2BIOS")}
            which = files.get(body.get("which"))
            ok, error = (start_fw_upload(*which), busy) if which else (False, "unknown file")
        elif self.path == "/api/games/delete":
            platform = body.get("dir")
            name = body.get("name", "").strip()
            if platform not in GAME_DIRS or not name or "/" in name:
                ok, error = False, "pick a platform and a file name"
            else:
                remote = f"{GAME_DIRS[platform]}/{name}"
                try:
                    ftp_delete_recursive(remote)
                    ok, error = True, ""
                    log(f"Deleted {name} from {GAME_DIRS[platform]}")
                except Exception as e:
                    ok, error = False, f"Delete failed: {e}"
        elif self.path in ("/api/games/url", "/api/games/local", "/api/games/nas"):
            ok, error = self.start_game_transfer(body)
        elif self.path == "/api/sync/check":
            ok = start_sync_check()
        elif self.path == "/api/sync/all":
            items = body.get("items", [])
            if not items or any(i.get("game_key") not in GAME_DIRS for i in items):
                error = "nothing to sync"
            else:
                ok = start_xfer("Sync", lambda st: sync_items(items, st))
        elif self.path == "/api/apps/deploy":
            app = next((a for a in APPS if a["key"] == body.get("app")), None)
            bios = next((b for b in NAS_BIOS_FILES if b["key"] == body.get("bios")), None)
            if app:
                ok = start_app_job(app["name"], lambda st: install_app(app, st))
            elif bios:
                ok = start_app_job(bios["name"], lambda st: bios_to_ps5(bios, st))
            else:
                error = "unknown app"
        elif self.path.startswith("/api/ps5upload/") and not ps5upload_api:
            ok, error = False, "ps5upload module not available"
        elif self.path == "/api/ps5upload/install":
            path = body.get("path", "")
            r = ps5upload_api.install_pkg(path, PS5_IP) if path else None
            ok, error = (True, "") if r else (False, "ps5upload unavailable or bad path")
        elif self.path == "/api/ps5upload/transfer":
            src, dest = body.get("src", ""), body.get("dest", "")
            r = ps5upload_api.queue_transfer(src, dest, PS5_IP) if src and dest else None
            ok, error = (True, "") if r else (False, "ps5upload unavailable or missing src/dest")
        elif self.path == "/api/ps5upload/power":
            action = body.get("action", "")
            if action == "wake":
                r = ps5upload_api.wake(PS5_IP)
            elif action in ("standby", "reboot", "shutdown"):
                r = ps5upload_api.power_control(action, PS5_IP)
            else:
                r = None
            ok, error = (True, "") if r else (False, "ps5upload unavailable or invalid action")
        elif self.path == "/api/ps5upload/helper":
            r = ps5upload_api.send_helper(PS5_IP)
            ok, error = (True, "") if r else (False, "ps5upload unavailable")
        else:
            self.send_error(404)
            return
        self.respond_json({"ok": ok, "error": "" if ok else error})

    def start_game_transfer(self, body):
        platform = body.get("dir")
        name = body.get("filename", "").strip()
        if platform not in GAME_DIRS or not name or "/" in name:
            return False, "pick a platform and a file name"
        remote = f"{game_target(platform, name)}/{name}"
        if self.path == "/api/games/url":
            url = body.get("url", "").strip()
            if not url.startswith(("http://", "https://")):
                return False, "enter an http or https link"
            job = lambda st: url_to_ps5(url, remote, st) and None
        elif self.path == "/api/games/local":
            local = UPLOADS_DIR / name
            if not local.is_file():
                return False, "file not found in uploads/"
            job = lambda st: local_to_ps5(local, remote, st)
        else:
            item = {"nas_path": body.get("path", ""), "name": name, "game_key": platform,
                    "is_dir": body.get("is_dir", False)}
            if not item["nas_path"]:
                return False, "no NAS path given"
            job = lambda st: nas_item_to_ps5(item, st)
        return start_xfer(name, job), "A transfer is already running."


def main():
    log(f"Dashboard starting on :{LISTEN_PORT}")
    log(f"PS5 target: {PS5_IP}")

    # Start watcher thread
    t = threading.Thread(target=watcher_loop, daemon=True)
    t.start()

    server = http.server.ThreadingHTTPServer(("0.0.0.0", LISTEN_PORT), Handler)
    log(f"Dashboard ready at http://0.0.0.0:{LISTEN_PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()


if __name__ == "__main__":
    main()
