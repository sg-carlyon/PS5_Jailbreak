#!/bin/bash
# Install Docker and deploy ps5upload engine inside the LXC container.
# Run inside the container: bash setup-ps5upload.sh
set -e

INSTALL_DIR="/opt/ps5-kraken"
COMPOSE_FILE="${INSTALL_DIR}/container/ps5upload-compose.yaml"

echo "[*] Installing Docker..."
if ! command -v docker &>/dev/null; then
    apt-get update -qq
    apt-get install -y -qq ca-certificates curl gnupg >/dev/null 2>&1

    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc

    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
        > /etc/apt/sources.list.d/docker.list

    apt-get update -qq
    apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-compose-plugin >/dev/null 2>&1
    systemctl enable --now docker
    echo "  Docker installed."
else
    echo "  Docker already installed."
fi

mkdir -p /opt/ps5-kraken/uploads

echo "[*] Pulling ps5upload engine image..."
docker compose -f "$COMPOSE_FILE" pull

echo "[*] Starting ps5upload..."
docker compose -f "$COMPOSE_FILE" up -d

sleep 3

if docker ps --format '{{.Names}}' | grep -q ps5upload; then
    echo "[*] ps5upload is running!"
    echo "    Web UI:  http://$(hostname -I | awk '{print $1}'):19113"
    echo "    HTTPS:   https://$(hostname -I | awk '{print $1}'):19114"
else
    echo "[!] ps5upload failed to start. Check: docker logs ps5upload"
    exit 1
fi

echo "[*] Creating systemd service for auto-start..."
cat > /etc/systemd/system/ps5upload.service << EOF
[Unit]
Description=PS5Upload Engine (Docker)
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=${INSTALL_DIR}
ExecStart=/usr/bin/docker compose -f ${COMPOSE_FILE} up -d
ExecStop=/usr/bin/docker compose -f ${COMPOSE_FILE} down
TimeoutStartSec=120

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable ps5upload
echo "[*] ps5upload will auto-start on boot."
echo ""
echo "[*] Done! ps5upload integration ready."
