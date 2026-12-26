#!/bin/bash
set -e

cd "$(dirname "$0")"

echo "[*] Stopping systemd-resolved..."
sudo systemctl stop systemd-resolved 2>/dev/null || true

echo "[*] Starting PS5 Kraken host (14.10)..."
echo "[*] Open User's Guide on PS5 > Jailbreak > Load HEN"
echo "[*] Press Ctrl+C to stop"
echo ""

sudo python3 host.py "$@"
