#!/bin/bash
# Create PS5 Kraken jailbreak LXC container on Proxmox
# Run this ON your Proxmox host as root
#
# Usage: bash create-lxc.sh [/path/to/ps5-kraken-repo.tar.gz]
#
# The tarball is built by deploy.sh on your laptop. If no path is given,
# looks for /tmp/ps5-kraken-repo.tar.gz.
#
# Configuration — edit these if needed:
CTID=200
HOSTNAME="ps5-kraken"
STORAGE="local-lvm"
BRIDGE="vmbr0"
IP="192.168.0.61/24"
GATEWAY="192.168.0.1"
DNS_UPSTREAM="192.168.0.54"   # your AdGuard
DISK="2"                      # GB
RAM="512"                     # MB
CORES="1"
TEMPLATE="debian-12-standard"

set -e

TARBALL="${1:-/tmp/ps5-kraken-repo.tar.gz}"
SETUP_SCRIPT="$(dirname "$0")/setup-inside.sh"

if [ ! -f "$TARBALL" ]; then
    echo "ERROR: Repo tarball not found: $TARBALL"
    echo "Run deploy.sh on your laptop first, or pass the tarball path."
    exit 1
fi
if [ ! -f "$SETUP_SCRIPT" ]; then
    echo "ERROR: setup-inside.sh not found next to this script"
    exit 1
fi

echo "=== PS5 Kraken LXC Container Setup ==="
echo "  CTID:     ${CTID}"
echo "  IP:       ${IP}"
echo "  Gateway:  ${GATEWAY}"
echo "  DNS:      ${DNS_UPSTREAM}"
echo "  Tarball:  ${TARBALL}"
echo ""

# Step 1: Download template if missing
TEMPLATE_FILE=$(pveam list ${STORAGE%%\-*} 2>/dev/null | grep "${TEMPLATE}" | head -1 | awk '{print $1}')
if [ -z "$TEMPLATE_FILE" ]; then
    echo "[1/5] Downloading Debian 12 template..."
    pveam update
    TEMPLATE_FILE=$(pveam available --section system | grep "${TEMPLATE}" | tail -1 | awk '{print $2}')
    pveam download local "$TEMPLATE_FILE"
    TEMPLATE_FILE="local:vztmpl/${TEMPLATE_FILE}"
else
    echo "[1/5] Template found: ${TEMPLATE_FILE}"
fi

# Step 2: Create container (privileged — needs ports 53 and 443)
echo "[2/5] Creating container ${CTID}..."
pct create ${CTID} "${TEMPLATE_FILE}" \
    --hostname "${HOSTNAME}" \
    --storage "${STORAGE}" \
    --rootfs "${STORAGE}:${DISK}" \
    --cores ${CORES} \
    --memory ${RAM} \
    --swap 256 \
    --net0 "name=eth0,bridge=${BRIDGE},ip=${IP},gw=${GATEWAY}" \
    --nameserver "${DNS_UPSTREAM}" \
    --features nesting=1 \
    --unprivileged 0 \
    --start 0 \
    --onboot 1

echo "[3/5] Starting container..."
pct start ${CTID}
sleep 3

# Step 4: Push files into container
echo "[4/5] Pushing repo and setup script into container..."
pct push ${CTID} "$TARBALL" /tmp/ps5-kraken-repo.tar.gz
pct push ${CTID} "$SETUP_SCRIPT" /root/setup-inside.sh
pct exec ${CTID} -- chmod +x /root/setup-inside.sh

# Step 5: Run the internal setup
echo "[5/5] Running internal setup..."
pct exec ${CTID} -- bash /root/setup-inside.sh "${DNS_UPSTREAM}"

echo ""
echo "=== Container ${CTID} (${HOSTNAME}) is ready ==="
echo ""
echo "  Container IP:  ${IP%%/*}"
echo "  Exploit host:  https://${IP%%/*}/ (HTTPS :443)"
echo "  DNS server:    ${IP%%/*}:53 (intercepts manuals.playstation.net)"
echo "  DNS upstream:  ${DNS_UPSTREAM} (AdGuard ad-blocking)"
echo ""
echo "  PS5 Setup (one-time):"
echo "    Settings > Network > Set Up Internet Connection"
echo "    > Advanced Settings > DNS Settings > Manual"
echo "    Primary DNS:   ${IP%%/*}"
echo "    Secondary DNS: ${DNS_UPSTREAM}"
echo ""
echo "  To re-jailbreak after reboot:"
echo "    Just open User's Guide on PS5. That's it."
echo ""
echo "  Container management:"
echo "    pct enter ${CTID}        # shell into container"
echo "    pct stop ${CTID}         # stop container"
echo "    pct start ${CTID}        # start container"
echo "    journalctl -u ps5-host   # host.py logs (inside container)"
echo ""
echo "  To update from laptop:"
echo "    cd PS5-Kraken-Jailbreak && bash container/deploy.sh root@<proxmox-host>"
