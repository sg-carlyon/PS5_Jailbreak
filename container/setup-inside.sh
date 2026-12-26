#!/bin/bash
# Internal container setup — runs INSIDE the LXC container
# Called by create-lxc.sh, or manually: bash setup-inside.sh [UPSTREAM_DNS]
set -e

DNS_UPSTREAM="${1:-192.168.0.54}"
INSTALL_DIR="/opt/ps5-kraken"
TARBALL="/tmp/ps5-kraken-repo.tar.gz"

echo "[*] Installing dependencies..."
apt-get update -qq
apt-get install -y -qq python3 curl openssl > /dev/null 2>&1

# Extract repo from tarball (pushed by create-lxc.sh or deploy.sh)
if [ ! -f "$TARBALL" ]; then
    echo "ERROR: Repo tarball not found at $TARBALL"
    echo "Push it into the container first (create-lxc.sh or deploy.sh does this)."
    exit 1
fi

echo "[*] Extracting repo to ${INSTALL_DIR}..."
mkdir -p "${INSTALL_DIR}"
tar xzf "$TARBALL" -C "${INSTALL_DIR}" --strip-components=1
rm -f "$TARBALL"

cd "${INSTALL_DIR}"

# Generate SSL cert if missing
if [ ! -f certs/localhost.pem ]; then
    echo "[*] Generating SSL certificate..."
    mkdir -p certs
    openssl req -x509 -newkey rsa:2048 -keyout certs/key.pem -out certs/cert.pem \
        -days 3650 -nodes -subj "/CN=manuals.playstation.net" 2>/dev/null
    cat certs/key.pem certs/cert.pem > certs/localhost.pem
    rm certs/key.pem certs/cert.pem
fi

# host.py manages fakedns.py internally as a subprocess — only one service needed.
# fakedns defaults to upstream 8.8.8.8; we patch start_dns() to forward through AdGuard.
echo "[*] Creating systemd service..."
cat > /etc/systemd/system/ps5-host.service << EOF
[Unit]
Description=PS5 Kraken Jailbreak Host (HTTPS + DNS)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${INSTALL_DIR}
ExecStart=/usr/bin/python3 host.py --ip 192.168.0.61
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF

echo "[*] Enabling and starting service..."
systemctl daemon-reload
systemctl enable ps5-host
systemctl start ps5-host

sleep 2

echo "[*] Service status:"
if systemctl is-active --quiet ps5-host; then
    echo "  ps5-host: running"
else
    echo "  ps5-host: FAILED"
    journalctl -u ps5-host --no-pager -n 20
fi

echo ""
echo "[*] Internal setup complete!"
echo "    host.py serves HTTPS on :443 and DNS on :53"
echo "    DNS intercepts manuals.playstation.net → 192.168.0.61"
