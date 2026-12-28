#!/usr/bin/env python3
"""PS5 Kraken Dashboard — web UI + auto-deploy watcher.

Serves a mobile-friendly dashboard on :8080 and watches for HEN
to come online (port 5055). When detected, auto-sends payloads
with 5-second gaps.
"""

import http.server
import json
import os
import re
import socket
import shutil
import subprocess
import threading
import time
from datetime import datetime
from ftplib import FTP, error_perm
from pathlib import Path
from urllib.request import Request, urlopen

LISTEN_PORT = 8080
PS5_IP = os.environ.get("PS5_IP", "192.168.0.173")
ARTIFACTS = Path("/opt/ps5-kraken/artifacts")
FLAG_FILE = Path("/tmp/ps5-autodeploy-done")
LOG_FILE = Path("/tmp/ps5-dashboard.log")
AUTODEPLOY_ENABLED_FILE = Path("/tmp/ps5-autodeploy-enabled")

PAYLOAD_DELAY = 5  # seconds between payloads

AUTODEPLOY_PAYLOADS = [
    ("Payload Manager", "payload-manager/pldmgr_v0.6.6.elf"),
    ("ShadowMountPlus", "shadowmountplus/shadowmountplus.elf"),
    ("Prism5", "prism5/prism5-a7c0ed9.elf"),
]

DEPLOY_APPS_SCRIPT = Path("/opt/ps5-deploy/deploy-all.py")

PS3_FW_LOCAL = ARTIFACTS / "ps5sx3" / "PS3UPDAT.PUP"
PS3_FW_REMOTE = "/data/homebrew/PPSA99303/rpcs3/games/PS3UPDAT.PUP"
PS2_BIOS_LOCAL = ARTIFACTS / "ps2bios" / "OpenPS2BIOS-0.8.bin"
PS2_BIOS_REMOTE = "/data/PCSX2/bios/OpenPS2BIOS.bin"
FTP_PORT = int(os.environ.get("FTP_PORT", "2121"))

# After the elfldr payloads, also run the app-file deployer (Playden 0.14, Porpoise,
# PS5SX2, SMP, ProsperoStore, RecompStore, AIO-Activator, HEN allowlist).
# deploy-all.py starts FTP itself (sends ftpsrv to elfldr if 2121 isn't answering),
# so the dashboard no longer waits for FTP. Set RUN_APPS_AFTER_AUTODEPLOY=0 for
# payloads-only auto-deploy.
RUN_APPS_AFTER_AUTODEPLOY = os.environ.get("RUN_APPS_AFTER_AUTODEPLOY", "1") != "0"
APPS_DELAY = int(os.environ.get("APPS_DELAY_SECS", "5"))
SEND_TRIES = 3

log_lines = []
lock = threading.Lock()
watcher_status = {"state": "idle", "detail": ""}
deploy_apps_status = {"state": "idle", "detail": ""}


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


def ps5_status():
    elfldr = port_open(PS5_IP, 9021, 0.5)
    hen = port_open(PS5_IP, 5055, 0.5)
    health = port_open(PS5_IP, 9048, 0.5)
    prism = port_open(PS5_IP, 8787, 0.5)

    if hen:
        state = "jailbroken"
    elif elfldr:
        state = "exploited"
    else:
        state = "offline"

    return {
        "state": state,
        "ip": PS5_IP,
        "ports": {
            "9021_elfldr": elfldr,
            "5055_hen": hen,
            "9048_health": health,
            "8787_prism5": prism,
        },
        "autodeploy_done": FLAG_FILE.exists(),
    }


def send_payload(elf_path):
    path = ARTIFACTS / elf_path
    if not path.exists():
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

    FLAG_FILE.touch()
    log("=== All payloads deployed ===")
    return True


def deploy_apps_worker():
    global deploy_apps_status
    deploy_apps_status = {"state": "running", "detail": "Starting batch deploy..."}
    log("=== Batch app deploy started ===")
    try:
        proc = subprocess.Popen(
            ["python3", str(DEPLOY_APPS_SCRIPT)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, env={**os.environ, "PS5_IP": PS5_IP},
        )
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log(f"DEPLOY: {line}")
                deploy_apps_status["detail"] = line[-120:]
        proc.wait(timeout=600)
        if proc.returncode == 0:
            deploy_apps_status = {"state": "done", "detail": "All apps deployed"}
            log("=== Batch app deploy complete ===")
        else:
            deploy_apps_status = {"state": "failed", "detail": f"Exit code {proc.returncode}"}
            log(f"=== Batch app deploy failed (exit {proc.returncode}) ===")
    except Exception as e:
        deploy_apps_status = {"state": "failed", "detail": str(e)}
        log(f"=== Batch app deploy error: {e} ===")


def start_deploy_apps():
    if deploy_apps_status.get("state") == "running":
        return False
    threading.Thread(target=deploy_apps_worker, daemon=True).start()
    return True


fw_upload_status = {"state": "idle", "detail": ""}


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


def upload_firmware_worker(local_path, remote_path, label):
    global fw_upload_status
    fw_upload_status = {"state": "running", "detail": f"Uploading {label}..."}
    log(f"=== Uploading {label} via FTP ===")
    try:
        if not local_path.exists():
            fw_upload_status = {"state": "failed", "detail": f"{label} file not found on server"}
            log(f"  {label} not found at {local_path}")
            return
        size_mb = local_path.stat().st_size / 1024 / 1024
        log(f"  {local_path.name} ({size_mb:.1f} MB) -> {remote_path}")
        ftp = ftp_connect_dash()
        remote_dir = "/".join(remote_path.split("/")[:-1])
        ftp_mkdirs_dash(ftp, remote_dir)
        with open(local_path, "rb") as f:
            ftp.storbinary("STOR " + remote_path, f)
        ftp.quit()
        fw_upload_status = {"state": "done", "detail": f"{label} uploaded ({size_mb:.0f} MB)"}
        log(f"=== {label} upload complete ===")
    except Exception as e:
        fw_upload_status = {"state": "failed", "detail": str(e)[:120]}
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
    "ps4": "/data/homebrew",
    "wii": "/data/porpoise/games",
    "ps3": "/data/homebrew/PPSA99303/rpcs3/games",
    "ps5": "/data/homebrew",
    "wiiu": "/data/cemu/games",
    "switch": "/data/eden/roms",
}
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

NAS_APPS = [
    {
        "key": "playtendoh",
        "name": "Playtendoh v5.1.0",
        "desc": "Wii U + Switch + 3DS + DS (Cemu + Eden + Azahar + melonDS)",
        "nas_path": "PS5/PPSA99360-Playtendoh",
        "ps5_path": "/data/homebrew/PPSA99360",
        "icon": "&#127918;",
    },
    {
        "key": "jobeeslair",
        "name": "Jobee'sLair v1.0",
        "desc": "On-console store — 2500+ games, TorBox debrid, phone companion",
        "nas_path": "",
        "ps5_path": "/data/homebrew/JobeesLair.exfat",
        "icon": "&#128722;",
        "github_url": "https://github.com/JVK3R/JobeesLair/releases/download/v1.0.0/JobeesLair.exfat",
        "single_file": True,
    },
    {
        "key": "blackbox",
        "name": "BlackBox v2.2.0",
        "desc": "Store — 3000+ games, PKG/RAR/ZIP/7z/exFAT, phone panel, 21 langs",
        "nas_path": "",
        "ps5_path": "/data/homebrew/BlackBox-2.2.0.exfat",
        "icon": "&#128230;",
        "github_url": "https://github.com/D3ATHLY/blackbox/releases/download/2.2.0/BlackBox-2.2.0.exfat",
        "single_file": True,
    },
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
sync_status = {"state": "idle", "detail": "", "results": []}
deploy_app_status = {"state": "idle", "detail": "", "progress": ""}


def xfer_worker(url, target_dir, filename):
    global xfer_status
    xfer_status = {"state": "running", "detail": f"Connecting...", "progress": ""}
    log(f"=== Game file transfer: {filename} -> {target_dir} ===")
    try:
        ftp = ftp_connect_dash()
        ftp_mkdirs_dash(ftp, target_dir)
        req = Request(url, headers={"User-Agent": "ps5-kraken/1.0"})
        resp = urlopen(req, timeout=60)
        total = int(resp.headers.get("Content-Length", 0))
        remote_path = target_dir.rstrip("/") + "/" + filename
        uploaded = [0]

        def on_block(data):
            uploaded[0] += len(data)
            if total > 0:
                pct = uploaded[0] * 100 // total
                mb = uploaded[0] // (1024 * 1024)
                total_mb = total // (1024 * 1024)
                xfer_status["detail"] = f"Uploading {filename}"
                xfer_status["progress"] = f"{mb}/{total_mb} MB ({pct}%)"
            else:
                xfer_status["progress"] = f"{uploaded[0] // (1024 * 1024)} MB"

        xfer_status["detail"] = f"Uploading {filename}..."
        ftp.storbinary("STOR " + remote_path, resp, blocksize=65536, callback=on_block)
        ftp.quit()
        resp.close()
        final = xfer_status["progress"] or f"{uploaded[0] // (1024 * 1024)} MB"
        xfer_status = {"state": "done", "detail": f"Uploaded {filename} ({final})", "progress": ""}
        log(f"=== Game file uploaded: {filename} -> {remote_path} ({uploaded[0]:,} B) ===")
    except Exception as e:
        xfer_status = {"state": "failed", "detail": str(e)[:120], "progress": ""}
        log(f"=== Game file upload failed: {e} ===")


def xfer_local_worker(local_path, target_dir, filename):
    global xfer_status
    xfer_status = {"state": "running", "detail": f"Uploading {filename}...", "progress": ""}
    log(f"=== Local file transfer: {filename} -> {target_dir} ===")
    try:
        ftp = ftp_connect_dash()
        ftp_mkdirs_dash(ftp, target_dir)
        total = os.path.getsize(local_path)
        remote_path = target_dir.rstrip("/") + "/" + filename
        uploaded = [0]

        def on_block(data):
            uploaded[0] += len(data)
            pct = uploaded[0] * 100 // total if total else 0
            mb = uploaded[0] // (1024 * 1024)
            total_mb = total // (1024 * 1024)
            xfer_status["detail"] = f"Uploading {filename}"
            xfer_status["progress"] = f"{mb}/{total_mb} MB ({pct}%)"

        with open(local_path, "rb") as f:
            ftp.storbinary("STOR " + remote_path, f, blocksize=65536, callback=on_block)
        ftp.quit()
        xfer_status = {"state": "done", "detail": f"Uploaded {filename}", "progress": ""}
        log(f"=== Local file uploaded: {filename} -> {remote_path} ({total:,} B) ===")
    except Exception as e:
        xfer_status = {"state": "failed", "detail": str(e)[:120], "progress": ""}
        log(f"=== Local file upload failed: {e} ===")


def start_xfer_url(url, target_dir, filename):
    if xfer_status.get("state") == "running":
        return False
    threading.Thread(target=xfer_worker, args=(url, target_dir, filename), daemon=True).start()
    return True


def start_xfer_local(local_path, target_dir, filename):
    if xfer_status.get("state") == "running":
        return False
    threading.Thread(target=xfer_local_worker, args=(local_path, target_dir, filename), daemon=True).start()
    return True


def ftp_list_dir(remote_dir):
    try:
        ftp = ftp_connect_dash()
        ftp.cwd(remote_dir)
        items = []
        lines = []
        ftp.retrlines("LIST", lines.append)
        for line in lines:
            parts = line.split(None, 8)
            if len(parts) >= 9:
                name = parts[8]
                is_dir = line.startswith("d")
                size = int(parts[4]) if not is_dir else 0
                items.append({"name": name, "size": size, "is_dir": is_dir})
        ftp.quit()
        return items
    except Exception:
        return []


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


def nas_to_ps5_worker(nas_path, target_dir, filename):
    global xfer_status
    xfer_status = {"state": "running", "detail": "Downloading from NAS...", "progress": ""}
    log(f"=== NAS -> PS5: {nas_path} -> {target_dir}/{filename} ===")
    tmp = Path("/tmp") / f"nas_xfer_{filename}"
    try:
        if not NAS_PASS:
            xfer_status = {"state": "failed", "detail": "NAS_PASS not set", "progress": ""}
            return
        cmd = [
            "smbclient", f"//{NAS_HOST}/{NAS_SHARE}",
            "-U", f"{NAS_USER}%{NAS_PASS}",
            "-m", NAS_SMB_PROTO,
            "-c", f'get "{nas_path}" "{tmp}"',
        ]
        xfer_status["detail"] = f"Downloading {filename} from NAS..."
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if proc.returncode != 0 or not tmp.exists():
            err = proc.stderr.strip().split("\n")[-1] if proc.stderr.strip() else "download failed"
            xfer_status = {"state": "failed", "detail": err[:120], "progress": ""}
            log(f"=== NAS download failed: {err} ===")
            return
        size_mb = tmp.stat().st_size / (1024 * 1024)
        xfer_status["detail"] = f"Uploading {filename} to PS5 ({size_mb:.0f} MB)..."
        log(f"  NAS download complete ({size_mb:.0f} MB), uploading to PS5...")
        xfer_local_worker(str(tmp), target_dir, filename)
    except subprocess.TimeoutExpired:
        xfer_status = {"state": "failed", "detail": "NAS download timed out (30 min)", "progress": ""}
        log("=== NAS download timed out ===")
    except Exception as e:
        xfer_status = {"state": "failed", "detail": str(e)[:120], "progress": ""}
        log(f"=== NAS transfer error: {e} ===")
    finally:
        if tmp.exists():
            tmp.unlink()


def start_nas_transfer(nas_path, target_dir, filename):
    if xfer_status.get("state") == "running":
        return False
    threading.Thread(
        target=nas_to_ps5_worker, args=(nas_path, target_dir, filename),
        daemon=True,
    ).start()
    return True


def sync_check_worker():
    global sync_status
    sync_status = {"state": "running", "detail": "Scanning...", "results": []}
    log("=== Sync check: NAS vs PS5 ===")
    results = []
    total_missing = 0
    for nas_folder, game_key in NAS_PS5_MAP.items():
        sync_status["detail"] = f"Checking {nas_folder}..."
        nas_result = nas_list_dir(nas_folder)
        if nas_result["error"]:
            results.append({"platform": nas_folder, "game_key": game_key,
                            "error": nas_result["error"], "missing": []})
            continue
        nas_items = {f["name"]: f for f in nas_result["items"]}
        ps5_dir = GAME_DIRS[game_key]
        ps5_list = ftp_list_dir(ps5_dir)
        ps5_names = {f["name"].lower() for f in ps5_list}
        missing = []
        for name, info in sorted(nas_items.items()):
            base = os.path.splitext(name)[0].lower()
            if name.lower() not in ps5_names and base not in {os.path.splitext(n)[0] for n in ps5_names}:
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


def folder_to_ps5_worker(nas_path, target_dir, folder_name):
    global xfer_status
    xfer_status = {"state": "running", "detail": f"Downloading {folder_name}...", "progress": ""}
    log(f"=== NAS folder -> PS5: {nas_path} -> {target_dir}/{folder_name} ===")
    safe = folder_name.replace(" ", "_").replace("/", "_")[:40]
    tar_path = Path(f"/tmp/nas_folder_{safe}.tar")
    extract_dir = Path(f"/tmp/nas_folder_{safe}")
    try:
        cmd = [
            "smbclient", f"//{NAS_HOST}/{NAS_SHARE}",
            "-U", f"{NAS_USER}%{NAS_PASS}",
            "-m", NAS_SMB_PROTO,
            "-D", nas_path,
            "-Tc", str(tar_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if proc.returncode != 0 or not tar_path.exists():
            err = proc.stderr.strip().split("\n")[-1] if proc.stderr.strip() else "download failed"
            xfer_status = {"state": "failed", "detail": err[:120], "progress": ""}
            return
        if extract_dir.exists():
            shutil.rmtree(extract_dir)
        extract_dir.mkdir(parents=True)
        subprocess.run(["tar", "xf", str(tar_path), "-C", str(extract_dir)],
                       check=True, timeout=300)
        tar_path.unlink()
        all_files = [f for f in extract_dir.rglob("*") if f.is_file()]
        total = len(all_files)
        ps5_target = target_dir.rstrip("/") + "/" + folder_name
        xfer_status["detail"] = f"Uploading {folder_name} ({total} files)..."
        ftp = ftp_connect_dash()
        ftp_mkdirs_dash(ftp, ps5_target)
        uploaded = 0
        for f in all_files:
            rel = f.relative_to(extract_dir)
            remote = ps5_target + "/" + str(rel)
            remote_dir = "/".join(remote.split("/")[:-1])
            ftp_mkdirs_dash(ftp, remote_dir)
            with open(f, "rb") as fh:
                ftp.storbinary("STOR " + remote, fh)
            uploaded += 1
            if uploaded % 3 == 0 or uploaded == total:
                xfer_status["detail"] = f"{folder_name}: {rel.name}"
                xfer_status["progress"] = f"{uploaded}/{total} files"
        ftp.quit()
        xfer_status = {"state": "done", "detail": f"Transferred {folder_name}", "progress": ""}
        log(f"=== Folder transferred: {folder_name} ({uploaded} files) ===")
    except Exception as e:
        xfer_status = {"state": "failed", "detail": str(e)[:120], "progress": ""}
        log(f"=== Folder transfer failed: {e} ===")
    finally:
        if tar_path.exists():
            tar_path.unlink()
        if extract_dir.exists():
            shutil.rmtree(extract_dir, ignore_errors=True)


def sync_all_worker(items):
    global xfer_status
    total = len(items)
    for i, item in enumerate(items):
        xfer_status = {"state": "running",
                       "detail": f"[{i+1}/{total}] {item['name']}...",
                       "progress": f"{i}/{total} games"}
        log(f"=== Sync {i+1}/{total}: {item['name']} ===")
        try:
            if item.get("is_dir"):
                folder_to_ps5_worker(item["nas_path"],
                                     GAME_DIRS[item["game_key"]], item["name"])
            else:
                nas_to_ps5_worker(item["nas_path"],
                                  GAME_DIRS[item["game_key"]], item["name"])
        except Exception as e:
            log(f"  Sync item failed: {e}")
        if xfer_status.get("state") == "failed":
            log(f"  Skipping rest due to failure")
            break
    xfer_status = {"state": "done",
                   "detail": f"Synced {i+1}/{total} games", "progress": ""}
    log(f"=== Sync all complete ({i+1}/{total}) ===")


def start_sync_all(items):
    if xfer_status.get("state") == "running":
        return False
    threading.Thread(target=sync_all_worker, args=(items,), daemon=True).start()
    return True


def deploy_app_worker(app):
    global deploy_app_status
    deploy_app_status = {"state": "running", "detail": f"Downloading {app['name']}...", "progress": ""}
    log(f"=== Deploying {app['name']} to PS5 ===")
    if app.get("single_file") and app.get("github_url"):
        tmp_file = Path(f"/tmp/nas_app_{app['key']}")
        try:
            req = Request(app["github_url"], headers={"User-Agent": "ps5-dashboard"})
            with urlopen(req, timeout=600) as resp:
                with open(tmp_file, "wb") as fh:
                    total = int(resp.headers.get("Content-Length", 0))
                    downloaded = 0
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        downloaded += len(chunk)
                        if total:
                            pct = int(downloaded * 100 / total)
                            deploy_app_status["progress"] = f"{downloaded // (1024*1024)}/{total // (1024*1024)} MB"
                            deploy_app_status["detail"] = f"Downloading... {pct}%"
            deploy_app_status["detail"] = f"Uploading to PS5..."
            deploy_app_status["progress"] = ""
            ftp = ftp_connect_dash()
            remote_dir = "/".join(app["ps5_path"].split("/")[:-1])
            ftp_mkdirs_dash(ftp, remote_dir)
            with open(tmp_file, "rb") as fh:
                ftp.storbinary("STOR " + app["ps5_path"], fh)
            ftp.quit()
            deploy_app_status = {"state": "done", "detail": f"Deployed {app['name']}", "progress": ""}
            log(f"=== {app['name']} deployed ===")
        except Exception as e:
            deploy_app_status = {"state": "failed", "detail": str(e)[:120], "progress": ""}
            log(f"=== Deploy failed: {e} ===")
        finally:
            if tmp_file.exists():
                tmp_file.unlink()
        return
    tar_path = Path(f"/tmp/nas_app_{app['key']}.tar")
    extract_dir = Path(f"/tmp/nas_app_{app['key']}")
    try:
        cmd = [
            "smbclient", f"//{NAS_HOST}/{NAS_SHARE}",
            "-U", f"{NAS_USER}%{NAS_PASS}",
            "-m", NAS_SMB_PROTO,
            "-D", app["nas_path"],
            "-Tc", str(tar_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0 or not tar_path.exists():
            err = proc.stderr.strip().split("\n")[-1] if proc.stderr.strip() else "download failed"
            deploy_app_status = {"state": "failed", "detail": err[:120], "progress": ""}
            return
        deploy_app_status["detail"] = "Extracting..."
        if extract_dir.exists():
            shutil.rmtree(extract_dir)
        extract_dir.mkdir(parents=True)
        subprocess.run(["tar", "xf", str(tar_path), "-C", str(extract_dir)],
                       check=True, timeout=120)
        tar_path.unlink()
        all_files = [f for f in extract_dir.rglob("*") if f.is_file()]
        total = len(all_files)
        log(f"  {total} files extracted, uploading to PS5...")
        deploy_app_status["detail"] = f"Uploading to PS5 ({total} files)..."
        ftp = ftp_connect_dash()
        ftp_mkdirs_dash(ftp, app["ps5_path"])
        uploaded = 0
        for f in all_files:
            rel = f.relative_to(extract_dir)
            remote = app["ps5_path"].rstrip("/") + "/" + str(rel)
            remote_dir = "/".join(remote.split("/")[:-1])
            ftp_mkdirs_dash(ftp, remote_dir)
            with open(f, "rb") as fh:
                ftp.storbinary("STOR " + remote, fh)
            uploaded += 1
            if uploaded % 5 == 0 or uploaded == total:
                deploy_app_status["detail"] = f"Uploading {rel.name}"
                deploy_app_status["progress"] = f"{uploaded}/{total} files"
        ftp.quit()
        deploy_app_status = {"state": "done", "detail": f"Deployed {app['name']} ({uploaded} files)", "progress": ""}
        log(f"=== {app['name']} deployed ({uploaded} files) ===")
    except Exception as e:
        deploy_app_status = {"state": "failed", "detail": str(e)[:120], "progress": ""}
        log(f"=== Deploy failed: {e} ===")
    finally:
        if tar_path.exists():
            tar_path.unlink()
        if extract_dir.exists():
            shutil.rmtree(extract_dir, ignore_errors=True)


def deploy_bios_worker(bios):
    global deploy_app_status
    deploy_app_status = {"state": "running", "detail": f"Downloading {bios['name']}...", "progress": ""}
    log(f"=== Deploying {bios['name']} from NAS to PS5 ===")
    tmp = Path(f"/tmp/nas_bios_{bios['key']}.bin")
    try:
        cmd = [
            "smbclient", f"//{NAS_HOST}/{NAS_SHARE}",
            "-U", f"{NAS_USER}%{NAS_PASS}",
            "-m", NAS_SMB_PROTO,
            "-c", f'get "{bios["nas_path"]}" "{tmp}"',
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if proc.returncode != 0 or not tmp.exists():
            deploy_app_status = {"state": "failed", "detail": "NAS download failed", "progress": ""}
            return
        size_mb = tmp.stat().st_size / (1024 * 1024)
        deploy_app_status["detail"] = f"Uploading to PS5 ({size_mb:.1f} MB)..."
        ftp = ftp_connect_dash()
        remote_dir = "/".join(bios["ps5_path"].split("/")[:-1])
        ftp_mkdirs_dash(ftp, remote_dir)
        with open(tmp, "rb") as f:
            ftp.storbinary("STOR " + bios["ps5_path"], f)
        ftp.quit()
        deploy_app_status = {"state": "done", "detail": f"Deployed {bios['name']}", "progress": ""}
        log(f"=== {bios['name']} deployed ===")
    except Exception as e:
        deploy_app_status = {"state": "failed", "detail": str(e)[:120], "progress": ""}
        log(f"=== BIOS deploy failed: {e} ===")
    finally:
        if tmp.exists():
            tmp.unlink()


def start_deploy_app(app):
    if deploy_app_status.get("state") == "running":
        return False
    threading.Thread(target=deploy_app_worker, args=(app,), daemon=True).start()
    return True


def start_deploy_bios(bios):
    if deploy_app_status.get("state") == "running":
        return False
    threading.Thread(target=deploy_bios_worker, args=(bios,), daemon=True).start()
    return True


def autodeploy_enabled():
    return AUTODEPLOY_ENABLED_FILE.exists()


def set_autodeploy(enabled):
    if enabled:
        AUTODEPLOY_ENABLED_FILE.touch()
    elif AUTODEPLOY_ENABLED_FILE.exists():
        AUTODEPLOY_ENABLED_FILE.unlink()


def watcher_loop():
    global watcher_status
    log("Auto-deploy watcher started")
    set_autodeploy(True)

    while True:
        if not autodeploy_enabled():
            watcher_status = {"state": "disabled", "detail": "Auto-deploy is off"}
            time.sleep(5)
            continue

        if FLAG_FILE.exists():
            watcher_status = {
                "state": "done",
                "detail": "Payloads deployed this session",
            }
            # Wait for PS5 to go offline (reboot/shutdown), then reset
            while port_open(PS5_IP, 5055, 1):
                time.sleep(10)
            if FLAG_FILE.exists():
                FLAG_FILE.unlink()
            log("PS5 went offline — ready for next jailbreak")

        watcher_status = {"state": "watching", "detail": "Waiting for HEN (port 5055)..."}

        # Poll for HEN
        while not port_open(PS5_IP, 5055, 1):
            if not autodeploy_enabled():
                break
            time.sleep(5)

        if not autodeploy_enabled():
            continue

        # HEN is up — stabilize
        log("HEN detected on port 5055 — waiting 10s to stabilize...")
        watcher_status = {"state": "stabilizing", "detail": "HEN detected, stabilizing..."}
        time.sleep(10)

        if not port_open(PS5_IP, 5055, 1):
            log("HEN went away during stabilization")
            continue

        # Deploy elfldr payloads (Payload Manager, ShadowMountPlus, Prism5)
        watcher_status = {"state": "deploying", "detail": "Sending payloads..."}
        if not deploy_all():
            continue

        if RUN_APPS_AFTER_AUTODEPLOY and DEPLOY_APPS_SCRIPT.exists():
            time.sleep(APPS_DELAY)
            watcher_status = {"state": "deploying", "detail": "Starting FTP and deploying apps..."}
            deploy_apps_worker()
        elif RUN_APPS_AFTER_AUTODEPLOY:
            log(f"App deployer not installed at {DEPLOY_APPS_SCRIPT} — skipping app deploy")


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


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="PS5 Kraken">
<title>PS5 Kraken</title>
<style>
:root {
  --bg: #07090c; --card: rgba(138,155,181,0.06); --card-solid: #0d1016;
  --rim: rgba(255,255,255,0.09); --border: rgba(138,155,181,0.12);
  --text: #ededed; --dim: #8a9bb5; --accent: #1fa8e0;
  --green: #40b268; --red: #e15343; --yellow: #ffcd3c; --blue: #32a0ee;
  --glow: rgba(31,168,224,0.15); --pill: #f4f6f9;
}
* { margin: 0; padding: 0; box-sizing: border-box; }
body {
  font-family: -apple-system, system-ui, 'Segoe UI', sans-serif;
  background: var(--bg); color: var(--text);
  padding: 16px 16px 38vh; max-width: 720px; margin: 0 auto;
  -webkit-user-select: none; user-select: none;
  min-height: 100vh;
}
header {
  text-align: center; padding: 8px 0 20px;
}
header h1 {
  font-size: 22px; font-weight: 700; letter-spacing: -0.3px;
}
header h1 span { color: var(--accent); }
header .sub { font-size: 11px; color: var(--dim); margin-top: 2px; letter-spacing: 0.5px; }

.glass {
  background: var(--card);
  border: 1px solid var(--rim);
  border-radius: 14px; padding: 16px; margin-bottom: 14px;
  backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px);
  position: relative;
}
.glass::before {
  content: ''; position: absolute; inset: 0; border-radius: 14px;
  background: linear-gradient(135deg, rgba(255,255,255,0.03) 0%, transparent 50%);
  pointer-events: none;
}
.glass h2 {
  font-size: 11px; color: var(--dim); text-transform: uppercase;
  letter-spacing: 1.2px; font-weight: 600; margin-bottom: 12px;
}

.row { display: flex; justify-content: space-between; align-items: center; }
.row + .row { margin-top: 6px; }

.port-row { display: flex; align-items: center; gap: 10px; padding: 5px 0; }
.port-name { font-size: 13px; color: var(--dim); min-width: 100px; }
.dot { width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }
.dot.on { background: var(--green); box-shadow: 0 0 8px rgba(64,178,104,0.5); }
.dot.off { background: #2a3643; }

.badge {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 4px 12px; border-radius: 20px;
  font-size: 11px; font-weight: 600; text-transform: uppercase;
  letter-spacing: 0.5px;
}
.badge-jailbroken { background: rgba(64,178,104,0.12); color: var(--green); }
.badge-exploited { background: rgba(255,205,60,0.12); color: var(--yellow); }
.badge-offline { background: rgba(225,83,67,0.1); color: var(--red); }
.badge-watching { background: rgba(31,168,224,0.12); color: var(--accent); }
.badge-deploying { background: rgba(50,160,238,0.15); color: var(--blue); }
.badge-done { background: rgba(64,178,104,0.12); color: var(--green); }
.badge-disabled { background: rgba(138,155,181,0.08); color: #5a6a80; }
.badge-stabilizing { background: rgba(255,205,60,0.12); color: var(--yellow); }
.badge-idle { background: rgba(138,155,181,0.08); color: var(--dim); }

.pill {
  display: inline-flex; align-items: center; justify-content: center;
  padding: 7px 18px; border-radius: 24px; font-size: 13px;
  font-weight: 600; cursor: pointer; border: none;
  transition: all 0.2s ease; white-space: nowrap;
}
.pill:active { transform: scale(0.97); }
.pill-accent {
  background: var(--accent); color: #07090c;
  box-shadow: 0 2px 12px rgba(31,168,224,0.3);
}
.pill-accent:active { background: #1890c5; }
.pill-accent:disabled { opacity: 0.5; cursor: default; transform: none; }
.pill-ghost {
  background: transparent; color: var(--dim);
  border: 1px solid var(--border); padding: 6px 16px;
}
.pill-ghost.active { border-color: var(--green); color: var(--green); }
.pill-blue {
  background: rgba(31,168,224,0.12); color: var(--accent);
  border: 1px solid rgba(31,168,224,0.25);
}
.pill-blue:active { background: rgba(31,168,224,0.2); }
.pill-blue:disabled { opacity: 0.5; cursor: default; transform: none; }

.deploy-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 10px; }
@media (max-width: 400px) { .deploy-grid { grid-template-columns: 1fr; } }
.deploy-card {
  background: rgba(138,155,181,0.04); border: 1px solid var(--border);
  border-radius: 10px; padding: 12px; cursor: pointer;
  transition: border-color 0.2s, background 0.2s;
}
.deploy-card:active { border-color: var(--accent); background: rgba(31,168,224,0.06); }
.deploy-card h3 { font-size: 13px; font-weight: 600; margin-bottom: 4px; }
.deploy-card p { font-size: 11px; color: var(--dim); line-height: 1.4; }
.deploy-card .ic { font-size: 18px; margin-bottom: 6px; display: block; }
.deploy-card[disabled] { opacity: 0.5; cursor: default; }

.payload-btn {
  width: 100%; padding: 9px 12px; border: 1px solid var(--border);
  border-radius: 8px; background: transparent; color: var(--text);
  font-size: 13px; cursor: pointer; margin-top: 6px;
  display: flex; justify-content: space-between; align-items: center;
  transition: border-color 0.2s;
}
.payload-btn:active { border-color: var(--accent); background: rgba(31,168,224,0.06); }
.payload-btn .sz { color: var(--dim); font-size: 11px; }

#terminal-wrap {
  position: fixed; bottom: 0; left: 0; right: 0; z-index: 100;
  background: var(--card-solid); border-top: 1px solid var(--rim);
  border-radius: 16px 16px 0 0;
  box-shadow: 0 -4px 24px rgba(0,0,0,0.6);
  transition: height 0.3s ease;
}
#terminal-wrap.minimized { height: 40px; overflow: hidden; }
#terminal-wrap.minimized .term-box { display: none; }
.term-bar {
  display: flex; justify-content: space-between; align-items: center;
  padding: 10px 16px 6px; cursor: pointer;
}
.term-bar h2 {
  font-size: 11px; color: var(--dim); text-transform: uppercase;
  letter-spacing: 1.2px; font-weight: 600; margin: 0;
}
.term-bar .pills { display: flex; gap: 6px; }
.term-box {
  background: #04060a; padding: 8px 12px;
  font-family: 'SF Mono', 'Menlo', 'Cascadia Code', 'Courier New', monospace;
  font-size: 10px; line-height: 1.5;
  color: #8a9bb5; height: 26vh; overflow-y: auto;
  white-space: pre-wrap; word-break: break-all;
}
.term-box .t-log { color: #8a9bb5; }
.term-box .t-ok { color: var(--green); }
.term-box .t-err { color: var(--red); }
.term-box .t-warn { color: var(--yellow); }
.term-box .t-send { color: var(--blue); }
.term-box .t-hen { color: #a29bfe; }

.detail-text { font-size: 12px; color: var(--dim); margin-top: 6px; }

@keyframes pulse { 0%,100% { opacity: 1; } 50% { opacity: 0.4; } }
.watching-glow { animation: pulse 2s ease-in-out infinite; }

.toast {
  position: fixed; bottom: 60px; left: 50%; transform: translateX(-50%);
  background: var(--card-solid); border: 1px solid var(--rim);
  padding: 10px 20px; border-radius: 24px; font-size: 12px;
  color: var(--text); opacity: 0; transition: opacity 0.3s;
  z-index: 200; backdrop-filter: blur(12px);
  box-shadow: 0 4px 16px rgba(0,0,0,0.4);
}
.toast.show { opacity: 1; }

.collapse-toggle {
  font-size: 11px; color: var(--dim); cursor: pointer;
  background: none; border: none; padding: 4px 0; margin-top: 0;
  letter-spacing: 0.3px;
}
.collapse-toggle:hover { color: var(--accent); }
.collapse-body { display: none; margin-top: 8px; }
.collapse-body.open { display: block; }

@media (min-width: 600px) {
  body { padding: 24px 24px 36vh; }
  .glass { padding: 18px; }
  .deploy-grid { grid-template-columns: 1fr 1fr; }
}
</style>
</head>
<body>

<header>
  <h1><span>PS5</span> Kraken</h1>
  <div class="sub">JAILBREAK DASHBOARD</div>
</header>

<!-- PS5 Status -->
<div class="glass" id="ps5-card">
  <div class="row">
    <h2>PS5 Status</h2>
    <span id="ps5-state" class="badge badge-offline">offline</span>
  </div>
  <div style="font-size:12px;color:var(--dim);margin-bottom:8px" id="ps5-ip"></div>
  <div id="ports"></div>
</div>

<!-- Deploy -->
<div class="glass">
  <div class="row">
    <h2>Deploy</h2>
    <div style="display:flex;align-items:center;gap:8px">
      <span class="badge badge-idle" id="ad-badge">idle</span>
      <button class="pill pill-ghost" id="ad-toggle" onclick="toggleAD()">AUTO</button>
    </div>
  </div>
  <div id="ad-detail" class="detail-text"></div>

  <div class="deploy-grid">
    <div class="deploy-card" onclick="deployAll()" id="deploy-btn">
      <span class="ic">&#9889;</span>
      <h3>Send Payloads</h3>
      <p>Push kstuff chain to elfldr</p>
    </div>
    <div class="deploy-card" onclick="deployApps()" id="apps-btn">
      <span class="ic">&#128230;</span>
      <h3>Install Apps</h3>
      <p>Playden 0.14 + SMP + stores + HEN</p>
    </div>
  </div>
  <div id="apps-status" class="detail-text"></div>
</div>

<!-- Homebrew Apps (NAS -> PS5) -->
<div class="glass">
  <div class="row">
    <h2>Homebrew Apps</h2>
    <span class="badge badge-idle" id="ha-badge">idle</span>
  </div>
  <div class="deploy-grid" id="ha-apps"></div>
  <div style="margin-top:12px">
    <div style="font-size:11px;color:var(--dim);text-transform:uppercase;letter-spacing:1px;font-weight:600;margin-bottom:6px">BIOS Files (NAS &rarr; PS5)</div>
    <div id="ha-bios"></div>
  </div>
  <div id="ha-status" class="detail-text" style="margin-top:8px"></div>
  <div id="ha-progress" style="font-size:12px;color:var(--accent);margin-top:4px"></div>
</div>

<!-- Firmware -->
<div class="glass">
  <div class="row">
    <h2>Firmware &amp; BIOS</h2>
    <span class="badge badge-idle" id="fw-badge">idle</span>
  </div>
  <div class="deploy-grid">
    <div class="deploy-card" onclick="uploadFW('ps3fw')" id="ps3fw-btn">
      <span class="ic">&#127918;</span>
      <h3>PS3 Firmware</h3>
      <p>Upload PS3UPDAT.PUP v4.93 to PS5SX3</p>
    </div>
    <div class="deploy-card" onclick="uploadFW('ps2bios')" id="ps2bios-btn">
      <span class="ic">&#128190;</span>
      <h3>PS2 BIOS</h3>
      <p>Upload OpenPS2BIOS 0.8 to PCSX2</p>
    </div>
  </div>
  <div id="fw-status" class="detail-text"></div>
</div>

<!-- Game Files -->
<div class="glass">
  <div class="row">
    <h2>Game Files</h2>
    <span class="badge badge-idle" id="gf-badge">idle</span>
  </div>
  <div style="display:flex;gap:6px;margin-bottom:10px;flex-wrap:wrap">
    <button class="pill pill-ghost active" id="gf-ps2" onclick="setGameDir('ps2')">PS2</button>
    <button class="pill pill-ghost" id="gf-ps3" onclick="setGameDir('ps3')">PS3</button>
    <button class="pill pill-ghost" id="gf-ps4" onclick="setGameDir('ps4')">PS4</button>
    <button class="pill pill-ghost" id="gf-ps5" onclick="setGameDir('ps5')">PS5</button>
    <button class="pill pill-ghost" id="gf-wii" onclick="setGameDir('wii')">Wii/GC</button>
    <button class="pill pill-ghost" id="gf-wiiu" onclick="setGameDir('wiiu')">Wii U</button>
    <button class="pill pill-ghost" id="gf-switch" onclick="setGameDir('switch')">Switch</button>
  </div>
  <div id="gf-dirinfo" style="font-size:11px;color:var(--dim);margin-bottom:8px"></div>
  <input type="text" id="gf-url" placeholder="Paste download URL..." style="
    width:100%;padding:9px 12px;border:1px solid var(--border);border-radius:8px;
    background:rgba(138,155,181,0.04);color:var(--text);font-size:13px;
    margin-bottom:8px;outline:none;box-sizing:border-box;
  " />
  <input type="text" id="gf-name" placeholder="Filename (auto-detected from URL)" style="
    width:100%;padding:9px 12px;border:1px solid var(--border);border-radius:8px;
    background:rgba(138,155,181,0.04);color:var(--text);font-size:13px;
    margin-bottom:10px;outline:none;box-sizing:border-box;
  " />
  <div style="display:flex;gap:8px;flex-wrap:wrap">
    <button class="pill pill-accent" id="gf-upload-btn" onclick="gameUpload()">Upload to PS5</button>
    <button class="pill pill-blue" onclick="gameListFiles()">Browse PS5</button>
    <button class="pill pill-ghost" onclick="gameListLocal()">Local files</button>
    <button class="pill pill-ghost" onclick="nasBrowse()" id="nas-btn">NAS</button>
    <button class="pill pill-blue" onclick="syncCheck()" id="sync-btn">Sync Check</button>
  </div>
  <div id="gf-status" class="detail-text" style="margin-top:8px"></div>
  <div id="gf-progress" style="font-size:12px;color:var(--accent);margin-top:4px"></div>
  <div id="gf-files" style="margin-top:8px"></div>
  <div id="sync-results" style="margin-top:8px"></div>
</div>

<!-- Payloads -->
<div class="glass">
  <div class="row">
    <h2>Payloads</h2>
    <button class="collapse-toggle" id="pl-toggle" onclick="togglePayloads()">Show all</button>
  </div>
  <div class="collapse-body" id="payloads"></div>
</div>

<!-- Log -->
<div class="glass">
  <div class="row">
    <h2>Log</h2>
    <button class="collapse-toggle" id="log-toggle" onclick="toggleLog()">Show</button>
  </div>
  <div class="collapse-body" id="log-body">
    <div id="log" style="
      background: rgba(4,6,10,0.6); border: 1px solid var(--border);
      border-radius: 8px; padding: 10px;
      font-family: 'SF Mono', monospace; font-size: 11px;
      color: var(--dim); max-height: 150px; overflow-y: auto;
      white-space: pre-wrap; word-break: break-all;
    "></div>
  </div>
</div>

<!-- Terminal -->
<div id="terminal-wrap">
  <div class="term-bar" onclick="toggleMinimize()">
    <h2>Terminal</h2>
    <div class="pills" onclick="event.stopPropagation()">
      <button class="pill pill-ghost active" id="term-toggle" onclick="toggleTerm()" style="font-size:11px;padding:4px 12px">LIVE</button>
      <button class="pill pill-ghost" id="min-toggle" onclick="toggleMinimize()" style="font-size:11px;padding:4px 10px">&#9660;</button>
    </div>
  </div>
  <div class="term-box" id="terminal"></div>
</div>

<div class="toast" id="toast"></div>

<script>
let refreshing = false;

function toast(msg, ms) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.classList.add('show');
  setTimeout(() => t.classList.remove('show'), ms || 2500);
}

async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    const [st, ad, lg] = await Promise.all([
      fetch('/api/status').then(r => r.json()),
      fetch('/api/autodeploy').then(r => r.json()),
      fetch('/api/log').then(r => r.json()),
    ]);

    const badge = document.getElementById('ps5-state');
    badge.textContent = st.state;
    badge.className = 'badge badge-' + st.state;
    document.getElementById('ps5-ip').textContent = st.ip;

    const pd = document.getElementById('ports');
    const names = {'9021_elfldr':'elfldr :9021','5055_hen':'HEN :5055','9048_health':'Health :9048','8787_prism5':'Prism5 :8787'};
    pd.innerHTML = Object.entries(st.ports).map(([k,v]) =>
      `<div class="port-row"><span class="port-name">${names[k]||k}</span><span class="dot ${v?'on':'off'}"></span></div>`
    ).join('');

    const adBtn = document.getElementById('ad-toggle');
    adBtn.textContent = ad.enabled ? 'AUTO ON' : 'AUTO';
    adBtn.className = 'pill pill-ghost' + (ad.enabled ? ' active' : '');

    const adBadge = document.getElementById('ad-badge');
    adBadge.textContent = ad.watcher.state;
    adBadge.className = 'badge badge-' + ad.watcher.state;
    if (ad.watcher.state === 'watching') adBadge.classList.add('watching-glow');
    document.getElementById('ad-detail').textContent = ad.watcher.detail || '';

    const logBox = document.getElementById('log');
    logBox.textContent = lg.lines.join('\\n');
    logBox.scrollTop = logBox.scrollHeight;
  } catch(e) {}
  refreshing = false;
}

async function loadPayloads() {
  const data = await fetch('/api/payloads').then(r => r.json());
  document.getElementById('payloads').innerHTML = data.map(p =>
    `<button class="payload-btn" onclick="sendOne('${p.path}')">
      <span>${p.name}</span><span class="sz">${p.size_human}</span>
    </button>`
  ).join('');
}

async function sendOne(path) {
  toast('Sending...');
  const r = await fetch('/api/send', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({path})
  }).then(r => r.json());
  toast(r.ok ? 'Sent!' : 'Failed: ' + r.error, 3000);
  refresh();
}

let gameDir = 'ps2';
const gameDirPaths = {ps2: '/data/PCSX2/games', ps3: '/data/homebrew/PPSA99303/rpcs3/games', ps4: '/data/homebrew', ps5: '/data/homebrew', wii: '/data/porpoise/games', wiiu: '/data/cemu/games', 'switch': '/data/eden/roms'};
const gameDirLabels = {ps2: 'PS2 ISOs → /data/PCSX2/games/', ps3: 'PS3 games → rpcs3/games/', ps4: 'PS4 FPKGs → /data/homebrew/', ps5: 'PS5 FPKGs → /data/homebrew/', wii: 'Wii/GC ISOs → /data/porpoise/games/', wiiu: 'Wii U games → /data/cemu/games/', 'switch': 'Switch ROMs → /data/eden/roms/'};

function setGameDir(d) {
  gameDir = d;
  ['ps2','ps3','ps4','ps5','wii','wiiu','switch'].forEach(k => {
    const btn = document.getElementById('gf-'+k);
    btn.className = 'pill pill-ghost' + (k===d ? ' active' : '');
  });
  document.getElementById('gf-dirinfo').textContent = gameDirLabels[d];
  document.getElementById('gf-files').innerHTML = '';
}
setGameDir('ps2');

function filenameFromUrl(url) {
  try {
    const u = new URL(url);
    const parts = u.pathname.split('/').filter(Boolean);
    return parts.length ? decodeURIComponent(parts[parts.length-1]) : '';
  } catch(e) { return ''; }
}

document.getElementById('gf-url').addEventListener('input', function() {
  const nameInput = document.getElementById('gf-name');
  if (!nameInput.dataset.manual) {
    nameInput.value = filenameFromUrl(this.value);
  }
});
document.getElementById('gf-name').addEventListener('input', function() {
  this.dataset.manual = this.value ? '1' : '';
});

async function gameUpload() {
  const url = document.getElementById('gf-url').value.trim();
  const name = document.getElementById('gf-name').value.trim();
  if (!url) { toast('Enter a download URL', 2000); return; }
  if (!name) { toast('Enter a filename', 2000); return; }
  const btn = document.getElementById('gf-upload-btn');
  btn.textContent = 'Uploading...'; btn.disabled = true;
  toast('Downloading & uploading to PS5...');
  try {
    const r = await fetch('/api/games/upload', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({url, dir: gameDir, filename: name})
    }).then(r => r.json());
    if (!r.ok) { toast('Failed: '+r.error, 3000); btn.textContent='Upload to PS5'; btn.disabled=false; return; }
    const poll = setInterval(async () => {
      try {
        const s = await fetch('/api/games/upload/status').then(r => r.json());
        document.getElementById('gf-status').textContent = s.detail || '';
        document.getElementById('gf-progress').textContent = s.progress || '';
        const badge = document.getElementById('gf-badge');
        badge.textContent = s.state; badge.className = 'badge badge-' + (s.state === 'running' ? 'deploying' : s.state);
        if (s.state === 'done') {
          clearInterval(poll); toast('File uploaded!', 4000);
          btn.textContent='Upload to PS5'; btn.disabled=false;
          document.getElementById('gf-url').value = '';
          document.getElementById('gf-name').value = '';
          document.getElementById('gf-name').dataset.manual = '';
        } else if (s.state === 'failed') {
          clearInterval(poll); toast('Failed: '+s.detail, 4000);
          btn.textContent='Upload to PS5'; btn.disabled=false;
        }
      } catch(e) {}
    }, 1500);
  } catch(e) { toast('Error: '+e, 3000); btn.textContent='Upload to PS5'; btn.disabled=false; }
}

function formatSize(bytes) {
  if (bytes >= 1073741824) return (bytes/1073741824).toFixed(1)+' GB';
  if (bytes >= 1048576) return (bytes/1048576).toFixed(1)+' MB';
  if (bytes >= 1024) return (bytes/1024).toFixed(0)+' KB';
  return bytes+' B';
}

async function gameListFiles() {
  const box = document.getElementById('gf-files');
  box.innerHTML = '<div style="font-size:12px;color:var(--dim)">Loading...</div>';
  try {
    const data = await fetch('/api/games/list?dir='+gameDir).then(r=>r.json());
    if (!data.length) { box.innerHTML = '<div style="font-size:12px;color:var(--dim)">Directory empty or FTP not running</div>'; return; }
    box.innerHTML = data.map(f =>
      '<div style="display:flex;justify-content:space-between;padding:5px 0;border-bottom:1px solid var(--border);font-size:12px">' +
      '<span style="color:'+(f.is_dir?'var(--accent)':'var(--text)')+'">'+
      (f.is_dir?'&#128193; ':'')+ f.name.replace(/</g,'&lt;') +'</span>' +
      '<span style="color:var(--dim)">'+(f.is_dir?'DIR':formatSize(f.size))+'</span></div>'
    ).join('');
  } catch(e) { box.innerHTML='<div style="font-size:12px;color:var(--red)">FTP error</div>'; }
}

async function gameListLocal() {
  const box = document.getElementById('gf-files');
  box.innerHTML = '<div style="font-size:12px;color:var(--dim)">Loading local files...</div>';
  try {
    const data = await fetch('/api/games/local').then(r=>r.json());
    if (!data.length) { box.innerHTML = '<div style="font-size:12px;color:var(--dim)">No files in /opt/ps5-kraken/uploads/</div>'; return; }
    box.innerHTML = data.map(f =>
      '<button class="payload-btn" onclick="uploadLocal(\\'' + f.name.replace(/'/g,"\\\\'") + '\\')">' +
      '<span>'+f.name.replace(/</g,'&lt;')+'</span><span class="sz">'+f.size_human+'</span></button>'
    ).join('');
  } catch(e) { box.innerHTML='<div style="font-size:12px;color:var(--red)">Error</div>'; }
}

async function uploadLocal(name) {
  const btn = document.getElementById('gf-upload-btn');
  btn.textContent = 'Uploading...'; btn.disabled = true;
  toast('Uploading '+name+' to PS5...');
  try {
    const r = await fetch('/api/games/upload-local', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({filename: name, dir: gameDir})
    }).then(r=>r.json());
    if (!r.ok) { toast('Failed: '+r.error, 3000); btn.textContent='Upload to PS5'; btn.disabled=false; return; }
    const poll = setInterval(async () => {
      try {
        const s = await fetch('/api/games/upload/status').then(r=>r.json());
        document.getElementById('gf-status').textContent = s.detail || '';
        document.getElementById('gf-progress').textContent = s.progress || '';
        if (s.state === 'done' || s.state === 'failed') {
          clearInterval(poll); toast(s.state==='done'?'Uploaded!':'Failed', 3000);
          btn.textContent='Upload to PS5'; btn.disabled=false;
        }
      } catch(e) {}
    }, 1500);
  } catch(e) { toast('Error: '+e, 3000); btn.textContent='Upload to PS5'; btn.disabled=false; }
}

let nasPath = '';
async function nasBrowse(subdir) {
  const box = document.getElementById('gf-files');
  nasPath = (subdir || '').replace(/^\\/+/, '');
  box.innerHTML = '<div style="font-size:12px;color:var(--dim)">Loading NAS...</div>';
  try {
    const qs = nasPath ? '?path='+encodeURIComponent(nasPath) : '';
    const data = await fetch('/api/nas/list'+qs).then(r=>r.json());
    if (data.error) { box.innerHTML = '<div style="font-size:12px;color:var(--red)">'+data.error+'</div>'; return; }
    if (!data.items || !data.items.length) { box.innerHTML = '<div style="font-size:12px;color:var(--dim)">Empty / NAS unavailable</div>'; return; }
    let html = '';
    if (nasPath) {
      const parent = nasPath.includes('/') ? nasPath.substring(0, nasPath.lastIndexOf('/')) : '';
      html += '<button class="payload-btn" onclick="nasBrowse(\\''+parent.replace(/'/g,"\\\\'")+'\\')"><span style="color:var(--accent)">&#128193; ..</span><span class="sz">UP</span></button>';
    }
    html += data.items.map(f => {
      const fp = nasPath ? nasPath+'/'+f.name : f.name;
      if (f.is_dir) {
        return '<button class="payload-btn" onclick="nasBrowse(\\''+fp.replace(/'/g,"\\\\'")+'\\')"><span style="color:var(--accent)">&#128193; '+f.name.replace(/</g,'&lt;')+'</span><span class="sz">DIR</span></button>';
      }
      return '<button class="payload-btn" onclick="nasTransfer(\\''+fp.replace(/'/g,"\\\\'")+'\\',\\''+f.name.replace(/'/g,"\\\\'")+'\\')"><span>'+f.name.replace(/</g,'&lt;')+'</span><span class="sz">'+formatSize(f.size)+'</span></button>';
    }).join('');
    box.innerHTML = html;
  } catch(e) { box.innerHTML='<div style="font-size:12px;color:var(--red)">NAS error: '+e+'</div>'; }
}

async function nasTransfer(nasFile, name) {
  if (!confirm('Transfer '+name+' from NAS to PS5 ('+gameDirLabels[gameDir]+')')) return;
  const btn = document.getElementById('gf-upload-btn');
  btn.textContent = 'Transferring...'; btn.disabled = true;
  toast('NAS → PS5: '+name+'...');
  try {
    const r = await fetch('/api/nas/transfer', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({path: nasFile, dir: gameDir, filename: name})
    }).then(r=>r.json());
    if (!r.ok) { toast('Failed: '+r.error, 3000); btn.textContent='Upload to PS5'; btn.disabled=false; return; }
    const poll = setInterval(async () => {
      try {
        const s = await fetch('/api/games/upload/status').then(r=>r.json());
        document.getElementById('gf-status').textContent = s.detail || '';
        document.getElementById('gf-progress').textContent = s.progress || '';
        const badge = document.getElementById('gf-badge');
        badge.textContent = s.state; badge.className = 'badge badge-' + (s.state==='running'?'deploying':s.state);
        if (s.state === 'done' || s.state === 'failed') {
          clearInterval(poll); toast(s.state==='done'?'Transferred!':'Failed: '+s.detail, 4000);
          btn.textContent='Upload to PS5'; btn.disabled=false;
        }
      } catch(e) {}
    }, 1500);
  } catch(e) { toast('Error: '+e, 3000); btn.textContent='Upload to PS5'; btn.disabled=false; }
}

async function syncCheck() {
  const btn = document.getElementById('sync-btn');
  const box = document.getElementById('sync-results');
  btn.textContent = 'Scanning...'; btn.disabled = true;
  box.innerHTML = '<div style="font-size:12px;color:var(--dim)">Comparing NAS vs PS5...</div>';
  document.getElementById('gf-files').innerHTML = '';
  try {
    const r = await fetch('/api/sync/check', {method:'POST'}).then(r=>r.json());
    if (!r.ok) { toast('Failed: '+r.error, 3000); btn.textContent='Sync Check'; btn.disabled=false; return; }
    const poll = setInterval(async () => {
      try {
        const s = await fetch('/api/sync/status').then(r=>r.json());
        if (s.state === 'running') {
          box.innerHTML = '<div style="font-size:12px;color:var(--dim)">'+s.detail+'</div>';
        } else if (s.state === 'done') {
          clearInterval(poll);
          btn.textContent = 'Sync Check'; btn.disabled = false;
          renderSyncResults(s);
        } else if (s.state === 'failed') {
          clearInterval(poll);
          btn.textContent = 'Sync Check'; btn.disabled = false;
          box.innerHTML = '<div style="font-size:12px;color:var(--red)">'+s.detail+'</div>';
        }
      } catch(e) {}
    }, 1500);
  } catch(e) { toast('Error: '+e, 3000); btn.textContent='Sync Check'; btn.disabled=false; }
}

function renderSyncResults(s) {
  const box = document.getElementById('sync-results');
  if (!s.results || !s.results.length) { box.innerHTML = '<div style="font-size:12px;color:var(--dim)">No data</div>'; return; }
  let totalMissing = 0;
  s.results.forEach(r => { totalMissing += (r.missing||[]).length; });
  let html = '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">'
    + '<span style="font-size:13px;font-weight:600;color:'+(totalMissing?'var(--accent)':'var(--green)')+'\">'
    + (totalMissing ? totalMissing+' game'+(totalMissing>1?'s':'')+' on NAS not on PS5' : 'PS5 is up to date') + '</span>';
  if (totalMissing) {
    html += '<div style="display:flex;gap:6px">'
      + '<button class="pill pill-accent" style="font-size:11px;padding:5px 14px" onclick="syncAllMissing()">Sync All</button>'
      + '<button class="pill pill-blue" style="font-size:11px;padding:5px 14px" onclick="syncSelected()">Sync Selected</button>'
      + '</div>';
  }
  html += '</div>';
  window._syncMissing = [];
  s.results.forEach(r => {
    if (r.error) {
      html += '<div style="font-size:11px;color:var(--red);margin-bottom:4px">'+r.platform+': '+r.error+'</div>';
      return;
    }
    const count = (r.missing||[]).length;
    html += '<div style="font-size:11px;color:var(--dim);margin:8px 0 4px;text-transform:uppercase;letter-spacing:1px;font-weight:600">'
      + r.platform + ' <span style="font-weight:400">(NAS: '+r.nas_count+' / PS5: '+r.ps5_count+')</span></div>';
    if (!count) {
      html += '<div style="font-size:12px;color:var(--green);padding:4px 0">All synced</div>';
      return;
    }
    r.missing.forEach((f, idx) => {
      const gIdx = window._syncMissing.length;
      window._syncMissing.push(f);
      const esc = f.name.replace(/</g,'&lt;').replace(/'/g,"\\\\'");
      const path = f.nas_path.replace(/'/g,"\\\\'");
      const isDir = f.is_dir ? 'true' : 'false';
      const icon = f.is_dir ? '&#128193; ' : '';
      html += '<div style="display:flex;align-items:center;gap:8px;border-bottom:1px solid var(--border);padding:4px 0">'
        + '<input type="checkbox" class="sync-cb" data-idx="'+gIdx+'" style="accent-color:var(--accent);width:16px;height:16px;flex-shrink:0" checked>'
        + '<button class="payload-btn" style="flex:1;margin:0" onclick="nasTransferDir(\\''+path+'\\',\\''+esc+'\\','+isDir+')">'
        + '<span style="color:var(--accent)">'+icon+f.name.replace(/</g,'&lt;')+'</span>'
        + '<span class="sz">'+(f.is_dir?'DIR':formatSize(f.size))+'</span></button></div>';
    });
  });
  box.innerHTML = html;
}

function nasTransferDir(nasFile, name, isDir) {
  if (!confirm('Transfer '+name+' from NAS to PS5?')) return;
  const btn = document.getElementById('gf-upload-btn');
  btn.textContent = 'Transferring...'; btn.disabled = true;
  toast('NAS -> PS5: '+name+'...');
  fetch('/api/nas/transfer', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({path: nasFile, dir: gameDir, filename: name, is_dir: isDir})
  }).then(r=>r.json()).then(r => {
    if (!r.ok) { toast('Failed: '+r.error, 3000); btn.textContent='Upload to PS5'; btn.disabled=false; return; }
    pollXferStatus();
  }).catch(e => { toast('Error: '+e, 3000); btn.textContent='Upload to PS5'; btn.disabled=false; });
}

function syncAllMissing() {
  if (!confirm('Sync all missing games from NAS to PS5?')) return;
  toast('Syncing all missing games...');
  fetch('/api/sync/all', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({})})
    .then(r=>r.json()).then(r => {
      if (!r.ok) { toast('Failed: '+r.error, 3000); return; }
      toast('Syncing '+r.count+' games...'); pollXferStatus();
    }).catch(e => toast('Error: '+e, 3000));
}

function syncSelected() {
  const cbs = document.querySelectorAll('.sync-cb:checked');
  if (!cbs.length) { toast('No games selected', 2000); return; }
  const items = [];
  cbs.forEach(cb => { items.push(window._syncMissing[parseInt(cb.dataset.idx)]); });
  if (!confirm('Sync '+items.length+' selected game'+(items.length>1?'s':'')+' to PS5?')) return;
  toast('Syncing '+items.length+' games...');
  fetch('/api/sync/all', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({items})})
    .then(r=>r.json()).then(r => {
      if (!r.ok) { toast('Failed: '+r.error, 3000); return; }
      pollXferStatus();
    }).catch(e => toast('Error: '+e, 3000));
}

function pollXferStatus() {
  const btn = document.getElementById('gf-upload-btn');
  btn.textContent = 'Syncing...'; btn.disabled = true;
  const poll = setInterval(async () => {
    try {
      const s = await fetch('/api/games/upload/status').then(r=>r.json());
      document.getElementById('gf-status').textContent = s.detail || '';
      document.getElementById('gf-progress').textContent = s.progress || '';
      const badge = document.getElementById('gf-badge');
      badge.textContent = s.state; badge.className = 'badge badge-' + (s.state==='running'?'deploying':s.state);
      if (s.state === 'done' || s.state === 'failed') {
        clearInterval(poll); toast(s.state==='done'?'Sync complete!':'Failed: '+s.detail, 4000);
        btn.textContent='Upload to PS5'; btn.disabled=false;
      }
    } catch(e) {}
  }, 1500);
}

async function uploadFW(which) {
  const names = {ps3fw: 'PS3 Firmware', ps2bios: 'PS2 BIOS'};
  const btn = document.getElementById(which + '-btn');
  btn.querySelector('h3').textContent = 'Uploading...';
  btn.setAttribute('disabled','');
  toast('Uploading ' + names[which] + ' via FTP...');
  try {
    const r = await fetch('/api/upload-fw', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({which})
    }).then(r => r.json());
    if (!r.ok) { toast('Failed: '+r.error, 3000); btn.querySelector('h3').textContent=names[which]; btn.removeAttribute('disabled'); return; }
    const poll = setInterval(async () => {
      try {
        const s = await fetch('/api/upload-fw/status').then(r => r.json());
        document.getElementById('fw-status').textContent = s.detail || '';
        const badge = document.getElementById('fw-badge');
        badge.textContent = s.state; badge.className = 'badge badge-' + s.state;
        if (s.state === 'done') { clearInterval(poll); toast(names[which]+' uploaded!', 4000); btn.querySelector('h3').textContent=names[which]; btn.removeAttribute('disabled'); }
        else if (s.state === 'failed') { clearInterval(poll); toast('Failed: '+s.detail, 4000); btn.querySelector('h3').textContent=names[which]; btn.removeAttribute('disabled'); }
      } catch(e) {}
    }, 2000);
  } catch(e) { toast('Error: '+e, 3000); btn.querySelector('h3').textContent=names[which]; btn.removeAttribute('disabled'); }
}

async function deployApps() {
  const btn = document.getElementById('apps-btn');
  btn.querySelector('h3').textContent = 'Installing...';
  btn.setAttribute('disabled','');
  toast('Deploying Playden 0.14 + SMP + stores + HEN...');
  try {
    const r = await fetch('/api/deploy-apps', {method:'POST'}).then(r => r.json());
    if (!r.ok) { toast('Failed: '+r.error, 3000); btn.querySelector('h3').textContent='Install Apps'; btn.removeAttribute('disabled'); return; }
    const poll = setInterval(async () => {
      try {
        const s = await fetch('/api/deploy-apps/status').then(r => r.json());
        document.getElementById('apps-status').textContent = s.detail || '';
        if (s.state === 'done') { clearInterval(poll); toast('Apps deployed!', 4000); btn.querySelector('h3').textContent='Install Apps'; btn.removeAttribute('disabled'); }
        else if (s.state === 'failed') { clearInterval(poll); toast('Failed: '+s.detail, 4000); btn.querySelector('h3').textContent='Install Apps'; btn.removeAttribute('disabled'); }
      } catch(e) {}
    }, 2000);
  } catch(e) { toast('Error: '+e, 3000); btn.querySelector('h3').textContent='Install Apps'; btn.removeAttribute('disabled'); }
}

async function deployAll() {
  const btn = document.getElementById('deploy-btn');
  btn.querySelector('h3').textContent = 'Sending...';
  toast('Deploying payloads...');
  const r = await fetch('/api/deploy-all', {method:'POST'}).then(r => r.json());
  btn.querySelector('h3').textContent = 'Send Payloads';
  toast(r.ok ? 'All deployed!' : 'Deploy failed', 3000);
  refresh();
}

async function toggleAD() {
  await fetch('/api/autodeploy/toggle', {method:'POST'});
  refresh();
}

let termLive = true;
function colorLine(raw) {
  let line = raw.replace(/^\\S+\\s+\\S+\\s+\\S+\\[\\d+\\]:\\s*/, '');
  if (!line) line = raw;
  let cls = 't-log';
  if (/ERR|FAIL|error|panic|crash/i.test(line)) cls = 't-err';
  else if (/WARN|timeout/i.test(line)) cls = 't-warn';
  else if (/sent|success|running|ready|served/i.test(line)) cls = 't-ok';
  else if (/sending|send|upload/i.test(line)) cls = 't-send';
  else if (/HEN|kstuff|bootstrapper|AniketosHEN/i.test(line)) cls = 't-hen';
  return `<span class="${cls}">${line.replace(/&/g,'&amp;').replace(/</g,'&lt;')}</span>`;
}

async function refreshTerm() {
  if (!termLive) return;
  try {
    const data = await fetch('/api/terminal').then(r => r.json());
    const box = document.getElementById('terminal');
    const atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
    box.innerHTML = data.lines.map(colorLine).join('\\n');
    if (atBottom) box.scrollTop = box.scrollHeight;
  } catch(e) {}
}

function toggleTerm() {
  termLive = !termLive;
  const btn = document.getElementById('term-toggle');
  btn.textContent = termLive ? 'LIVE' : 'PAUSED';
  btn.className = 'pill pill-ghost' + (termLive ? ' active' : '');
}

let minimized = false;
function toggleMinimize() {
  minimized = !minimized;
  const wrap = document.getElementById('terminal-wrap');
  wrap.className = minimized ? 'minimized' : '';
  document.getElementById('min-toggle').innerHTML = minimized ? '&#9650;' : '&#9660;';
  document.body.style.paddingBottom = minimized ? '56px' : '38vh';
}

let plOpen = false;
function togglePayloads() {
  plOpen = !plOpen;
  document.getElementById('payloads').className = 'collapse-body' + (plOpen ? ' open' : '');
  document.getElementById('pl-toggle').textContent = plOpen ? 'Hide' : 'Show all';
}
let logOpen = false;
function toggleLog() {
  logOpen = !logOpen;
  document.getElementById('log-body').className = 'collapse-body' + (logOpen ? ' open' : '');
  document.getElementById('log-toggle').textContent = logOpen ? 'Hide' : 'Show';
}

async function loadApps() {
  try {
    const data = await fetch('/api/apps/list').then(r=>r.json());
    const appBox = document.getElementById('ha-apps');
    appBox.innerHTML = data.apps.map(a =>
      `<div class="deploy-card" onclick="deployApp('${a.key}')" id="ha-${a.key}">
        <span class="ic">${a.icon}</span>
        <h3>${a.name}</h3>
        <p>${a.desc}</p>
      </div>`
    ).join('');
    const biosBox = document.getElementById('ha-bios');
    if (data.bios && data.bios.length) {
      biosBox.innerHTML = data.bios.map(b =>
        `<button class="payload-btn" onclick="deployBios('${b.key}')">
          <span>${b.name}</span><span class="sz">${b.desc}</span>
        </button>`
      ).join('');
    }
  } catch(e) {}
}

async function deployApp(key) {
  if (!confirm('Deploy this app from NAS to PS5 via FTP?')) return;
  toast('Deploying from NAS to PS5...');
  try {
    const r = await fetch('/api/apps/deploy', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({app: key})
    }).then(r=>r.json());
    if (!r.ok) { toast('Failed: '+r.error, 3000); return; }
    pollAppDeploy();
  } catch(e) { toast('Error: '+e, 3000); }
}

async function deployBios(key) {
  if (!confirm('Deploy this BIOS from NAS to PS5?')) return;
  toast('Deploying BIOS to PS5...');
  try {
    const r = await fetch('/api/apps/deploy', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({bios: key})
    }).then(r=>r.json());
    if (!r.ok) { toast('Failed: '+r.error, 3000); return; }
    pollAppDeploy();
  } catch(e) { toast('Error: '+e, 3000); }
}

function pollAppDeploy() {
  const poll = setInterval(async () => {
    try {
      const s = await fetch('/api/apps/deploy/status').then(r=>r.json());
      document.getElementById('ha-status').textContent = s.detail || '';
      document.getElementById('ha-progress').textContent = s.progress || '';
      const badge = document.getElementById('ha-badge');
      badge.textContent = s.state;
      badge.className = 'badge badge-' + (s.state==='running'?'deploying':s.state);
      if (s.state === 'done' || s.state === 'failed') {
        clearInterval(poll);
        toast(s.state==='done' ? 'Deployed!' : 'Failed: '+s.detail, 4000);
      }
    } catch(e) {}
  }, 1500);
}

loadApps();
loadPayloads();
refresh();
refreshTerm();
setInterval(refresh, 3000);
setInterval(refreshTerm, 2000);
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

    def do_GET(self):
        if self.path == "/":
            self.respond_html(DASHBOARD_HTML)
        elif self.path == "/api/status":
            self.respond_json(ps5_status())
        elif self.path == "/api/payloads":
            self.respond_json(list_payloads())
        elif self.path == "/api/autodeploy":
            self.respond_json({
                "enabled": autodeploy_enabled(),
                "watcher": watcher_status,
            })
        elif self.path == "/api/terminal" or self.path.startswith("/api/terminal?"):
            self.respond_json({"lines": get_terminal(100)})
        elif self.path == "/api/log":
            with lock:
                lines = list(log_lines)
            self.respond_json({"lines": lines})
        elif self.path == "/api/deploy-apps/status":
            self.respond_json(deploy_apps_status)
        elif self.path == "/api/upload-fw/status":
            self.respond_json(fw_upload_status)
        elif self.path == "/api/games/upload/status":
            self.respond_json(xfer_status)
        elif self.path.startswith("/api/games/list"):
            from urllib.parse import parse_qs, urlparse
            qs = parse_qs(urlparse(self.path).query)
            d = qs.get("dir", ["ps2"])[0]
            remote = GAME_DIRS.get(d, GAME_DIRS["ps2"])
            self.respond_json(ftp_list_dir(remote))
        elif self.path == "/api/games/local":
            self.respond_json(list_local_uploads())
        elif self.path.startswith("/api/nas/list"):
            from urllib.parse import parse_qs, urlparse
            qs = parse_qs(urlparse(self.path).query)
            subdir = qs.get("path", [""])[0]
            self.respond_json(nas_list_dir(subdir))
        elif self.path == "/api/sync/status":
            self.respond_json(sync_status)
        elif self.path == "/api/apps/list":
            self.respond_json({
                "apps": NAS_APPS,
                "bios": NAS_BIOS_FILES,
            })
        elif self.path == "/api/apps/deploy/status":
            self.respond_json(deploy_app_status)
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path == "/api/deploy-apps":
            has_script = DEPLOY_APPS_SCRIPT.exists()
            if not has_script:
                self.respond_json({"ok": False, "error": "deploy script not found"})
            elif deploy_apps_status.get("state") == "running":
                self.respond_json({"ok": False, "error": "already running"})
            else:
                start_deploy_apps()
                self.respond_json({"ok": True})
            return
        elif self.path == "/api/send":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            path = body.get("path", "")
            ok, msg = send_payload(path)
            self.respond_json({"ok": ok, "error": "" if ok else msg})
        elif self.path == "/api/deploy-all":
            ok = deploy_all()
            self.respond_json({"ok": ok})
        elif self.path == "/api/autodeploy/toggle":
            set_autodeploy(not autodeploy_enabled())
            log(f"Auto-deploy {'enabled' if autodeploy_enabled() else 'disabled'}")
            self.respond_json({"enabled": autodeploy_enabled()})
        elif self.path == "/api/upload-fw":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            which = body.get("which", "")
            if which == "ps3fw":
                if start_fw_upload(PS3_FW_LOCAL, PS3_FW_REMOTE, "PS3 Firmware v4.93"):
                    self.respond_json({"ok": True})
                else:
                    self.respond_json({"ok": False, "error": "upload already running"})
            elif which == "ps2bios":
                if start_fw_upload(PS2_BIOS_LOCAL, PS2_BIOS_REMOTE, "OpenPS2BIOS 0.8"):
                    self.respond_json({"ok": True})
                else:
                    self.respond_json({"ok": False, "error": "upload already running"})
            else:
                self.respond_json({"ok": False, "error": "unknown firmware type"})
        elif self.path == "/api/games/upload":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            url = body.get("url", "").strip()
            d = body.get("dir", "ps2")
            filename = body.get("filename", "").strip()
            if not url or not filename:
                self.respond_json({"ok": False, "error": "url and filename required"})
            elif d not in GAME_DIRS:
                self.respond_json({"ok": False, "error": "invalid dir"})
            elif start_xfer_url(url, GAME_DIRS[d], filename):
                self.respond_json({"ok": True})
            else:
                self.respond_json({"ok": False, "error": "transfer already running"})
        elif self.path == "/api/games/upload-local":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            filename = body.get("filename", "").strip()
            d = body.get("dir", "ps2")
            if not filename:
                self.respond_json({"ok": False, "error": "filename required"})
            elif d not in GAME_DIRS:
                self.respond_json({"ok": False, "error": "invalid dir"})
            else:
                local_path = str(UPLOADS_DIR / filename)
                if not os.path.isfile(local_path):
                    self.respond_json({"ok": False, "error": "file not found in uploads/"})
                elif start_xfer_local(local_path, GAME_DIRS[d], filename):
                    self.respond_json({"ok": True})
                else:
                    self.respond_json({"ok": False, "error": "transfer already running"})
        elif self.path == "/api/nas/transfer":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            nas_path = body.get("path", "").strip()
            d = body.get("dir", "ps2")
            filename = body.get("filename", "").strip()
            is_dir = body.get("is_dir", False)
            if not nas_path or not filename:
                self.respond_json({"ok": False, "error": "path and filename required"})
            elif d not in GAME_DIRS:
                self.respond_json({"ok": False, "error": "invalid dir"})
            elif xfer_status.get("state") == "running":
                self.respond_json({"ok": False, "error": "transfer already running"})
            elif is_dir:
                threading.Thread(target=folder_to_ps5_worker,
                                 args=(nas_path, GAME_DIRS[d], filename),
                                 daemon=True).start()
                self.respond_json({"ok": True})
            elif start_nas_transfer(nas_path, GAME_DIRS[d], filename):
                self.respond_json({"ok": True})
            else:
                self.respond_json({"ok": False, "error": "transfer already running"})
        elif self.path == "/api/sync/check":
            if start_sync_check():
                self.respond_json({"ok": True})
            else:
                self.respond_json({"ok": False, "error": "sync check already running"})
        elif self.path == "/api/sync/all":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            items = body.get("items", [])
            if not items:
                all_missing = []
                for r in sync_status.get("results", []):
                    all_missing.extend(r.get("missing", []))
                items = all_missing
            if not items:
                self.respond_json({"ok": False, "error": "no items to sync"})
            elif start_sync_all(items):
                self.respond_json({"ok": True, "count": len(items)})
            else:
                self.respond_json({"ok": False, "error": "transfer already running"})
        elif self.path == "/api/apps/deploy":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length)) if length else {}
            app_key = body.get("app", "")
            bios_key = body.get("bios", "")
            if app_key:
                app = next((a for a in NAS_APPS if a["key"] == app_key), None)
                if not app:
                    self.respond_json({"ok": False, "error": "unknown app"})
                elif start_deploy_app(app):
                    self.respond_json({"ok": True})
                else:
                    self.respond_json({"ok": False, "error": "deploy already running"})
            elif bios_key:
                bios = next((b for b in NAS_BIOS_FILES if b["key"] == bios_key), None)
                if not bios:
                    self.respond_json({"ok": False, "error": "unknown BIOS"})
                elif start_deploy_bios(bios):
                    self.respond_json({"ok": True})
                else:
                    self.respond_json({"ok": False, "error": "deploy already running"})
            else:
                self.respond_json({"ok": False, "error": "app or bios key required"})
        else:
            self.send_error(404)


def main():
    log(f"Dashboard starting on :{LISTEN_PORT}")
    log(f"PS5 target: {PS5_IP}")

    # Start watcher thread
    t = threading.Thread(target=watcher_loop, daemon=True)
    t.start()

    server = http.server.HTTPServer(("0.0.0.0", LISTEN_PORT), Handler)
    log(f"Dashboard ready at http://0.0.0.0:{LISTEN_PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()


if __name__ == "__main__":
    main()
