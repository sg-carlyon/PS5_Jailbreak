#!/usr/bin/env python3
"""ps5upload engine API client for Kraken dashboard integration.

Talks to the ps5upload engine at http://localhost:19113. All calls are
non-blocking with short timeouts so the dashboard stays responsive.
"""

import json
import os
from urllib.error import URLError
from urllib.request import Request, urlopen

ENGINE_URL = os.environ.get("PS5UPLOAD_URL", "http://127.0.0.1:19113")
TIMEOUT = 5


def _get(path):
    try:
        r = urlopen(f"{ENGINE_URL}{path}", timeout=TIMEOUT)
        return json.loads(r.read())
    except (URLError, OSError, json.JSONDecodeError):
        return None


def _post(path, body=None):
    data = json.dumps(body or {}).encode()
    req = Request(f"{ENGINE_URL}{path}", data=data,
                  headers={"Content-Type": "application/json"})
    try:
        r = urlopen(req, timeout=TIMEOUT)
        return json.loads(r.read())
    except (URLError, OSError, json.JSONDecodeError):
        return None


def available():
    """Check if ps5upload engine is running."""
    r = _get("/api/version")
    return r is not None


def version():
    """Get engine version string."""
    r = _get("/api/version")
    return r.get("version", "unknown") if r else None


def discover_consoles():
    """Scan the LAN for PS5 consoles."""
    return _post("/api/discover") or []


def consoles():
    """List saved consoles."""
    return _get("/api/consoles") or []


def ps5_status(addr=None):
    """Get PS5 status from ps5upload."""
    params = f"?addr={addr}" if addr else ""
    return _get(f"/api/ps5/status{params}")


def ps5_readiness(addr=None):
    """Check if PS5 helper is connected and ready."""
    params = f"?addr={addr}" if addr else ""
    return _get(f"/api/ps5/readiness{params}")


def installed_apps(addr=None):
    """List installed apps on the PS5."""
    params = f"?addr={addr}" if addr else ""
    return _get(f"/api/ps5/apps/installed{params}")


def games_library():
    """Get the cached games library."""
    return _get("/api/games/installed") or []


def send_payload(path, addr=None):
    """Send an ELF payload to the PS5."""
    body = {"path": path}
    if addr:
        body["addr"] = addr
    return _post("/api/payload/send", body)


def send_helper(addr=None):
    """Send the ps5upload helper payload."""
    body = {"helper": True}
    if addr:
        body["addr"] = addr
    return _post("/api/payload/send-check", body)


def install_pkg(path, addr=None):
    """Queue a PKG file for installation on the PS5."""
    body = {"path": path}
    if addr:
        body["addr"] = addr
    return _post("/api/pkg/install", body)


def queue_transfer(src, dest, addr=None):
    """Queue a file transfer to the PS5."""
    body = {"src": src, "dest": dest}
    if addr:
        body["addr"] = addr
    return _post("/api/transfer/file", body)


def queue_status():
    """Get the current transfer/install queue."""
    return _get("/api/queue") or []


def power_control(action, addr=None):
    """Power control: standby, reboot, shutdown."""
    body = {"action": action, "confirm_friends": True}
    if addr:
        body["addr"] = addr
    return _post("/api/ps5/power/control", body)


def wake(addr=None):
    """Wake the PS5 via Wake-on-LAN."""
    body = {}
    if addr:
        body["addr"] = addr
    return _post("/api/ps5/power/wake", body)


def save_backup(addr=None):
    """Trigger a save data backup."""
    params = f"?addr={addr}" if addr else ""
    return _get(f"/api/ps5/saves{params}")


def volumes(addr=None):
    """Get PS5 storage volumes info."""
    params = f"?addr={addr}" if addr else ""
    return _get(f"/api/ps5/volumes{params}")
