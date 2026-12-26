#!/bin/bash
# Deploy PS5 Kraken to Proxmox LXC container
# Run this from your laptop inside the PS5-Kraken-Jailbreak directory.
#
# First time (creates container):
#   bash container/deploy.sh root@proxmox-host --create
#
# Update existing container:
#   bash container/deploy.sh root@proxmox-host
#
set -e

CTID=200
REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"

if [ -z "$1" ]; then
    echo "Usage: bash container/deploy.sh <user@proxmox-host> [--create]"
    echo ""
    echo "  --create   First-time setup: creates LXC container ${CTID}"
    echo "  (no flag)  Update: pushes latest code and restarts service"
    exit 1
fi

PVE_HOST="$1"
CREATE=false
[ "$2" = "--create" ] && CREATE=true

echo "[*] Packaging repo..."
cd "$REPO_DIR"

# Tar everything except .git, deploy/, __pycache__, container/
# (container/ scripts stay on Proxmox host, not inside the container)
tar czf /tmp/ps5-kraken-repo.tar.gz \
    --exclude='.git' \
    --exclude='deploy' \
    --exclude='__pycache__' \
    --exclude='container' \
    --exclude='*.pyc' \
    --transform='s,^\./,ps5-kraken/,' \
    .

SIZE=$(du -h /tmp/ps5-kraken-repo.tar.gz | cut -f1)
echo "  Tarball: ${SIZE}"

if $CREATE; then
    echo "[*] Uploading to ${PVE_HOST} for first-time setup..."
    scp /tmp/ps5-kraken-repo.tar.gz "${PVE_HOST}:/tmp/ps5-kraken-repo.tar.gz"
    scp container/create-lxc.sh container/setup-inside.sh "${PVE_HOST}:/tmp/"

    echo "[*] Creating container on Proxmox..."
    ssh "${PVE_HOST}" "cd /tmp && bash create-lxc.sh /tmp/ps5-kraken-repo.tar.gz"
else
    echo "[*] Pushing update to container ${CTID}..."
    scp /tmp/ps5-kraken-repo.tar.gz "${PVE_HOST}:/tmp/ps5-kraken-repo.tar.gz"

    ssh "${PVE_HOST}" "
        pct push ${CTID} /tmp/ps5-kraken-repo.tar.gz /tmp/ps5-kraken-repo.tar.gz
        pct exec ${CTID} -- bash -c '
            rm -rf /opt/ps5-kraken-old
            mv /opt/ps5-kraken /opt/ps5-kraken-old 2>/dev/null || true
            mkdir -p /opt/ps5-kraken
            tar xzf /tmp/ps5-kraken-repo.tar.gz -C /opt/ps5-kraken --strip-components=1
            rm -f /tmp/ps5-kraken-repo.tar.gz
            # Preserve SSL cert from old install
            if [ -f /opt/ps5-kraken-old/certs/localhost.pem ]; then
                cp /opt/ps5-kraken-old/certs/localhost.pem /opt/ps5-kraken/certs/localhost.pem
            fi
            rm -rf /opt/ps5-kraken-old
            systemctl restart ps5-host
        '
    "

    echo "[*] Checking service..."
    ssh "${PVE_HOST}" "pct exec ${CTID} -- systemctl is-active ps5-host"
fi

rm -f /tmp/ps5-kraken-repo.tar.gz

echo ""
echo "[*] Done! Container ${CTID} is serving at 192.168.0.61"
