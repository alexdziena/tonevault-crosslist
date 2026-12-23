#!/usr/bin/env bash
set -euo pipefail

# Pull latest verified commits from origin/main, back up SQLite first, restart, and verify /healthz.
# Usage: sudo bash /opt/tonevault/deploy/gcp-e2-micro/update.sh

if [[ "${EUID}" -ne 0 ]]; then
  echo "Please run as root (e.g., sudo bash /opt/tonevault/deploy/gcp-e2-micro/update.sh)" >&2
  exit 1
fi

APP_DIR="/opt/tonevault"
LOCK_FILE="${LOCK_FILE:-/run/tonevault-deploy.lock}"

if [[ "${TONEVAULT_DEPLOY_LOCK_HELD:-0}" != "1" ]]; then
  exec 9>"$LOCK_FILE"
  flock 9
fi

echo "==> Taking pre-deploy SQLite backup"
systemctl start tonevault-backup.service

echo "==> Pulling latest main branch"
sudo -u tonevault git -C "$APP_DIR" fetch origin main
sudo -u tonevault git -C "$APP_DIR" pull --ff-only origin main
chmod +x "$APP_DIR/deploy/gcp-e2-micro/"*.sh

echo "==> Ensuring runtime Python dependencies"
python3 -c "import spellchecker" 2>/dev/null || python3 -m pip install --break-system-packages -q "pyspellchecker>=0.8.1"

if [[ -z "$(swapon --show --noheadings 2>/dev/null || true)" && ! -f /swapfile ]]; then
  echo "==> Provisioning 1G swapfile for e2-micro OOM resilience"
  fallocate -l 1G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=1024 status=none
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  sysctl -w vm.swappiness=10 >/dev/null 2>&1 || true
  echo 'vm.swappiness=10' > /etc/sysctl.d/99-tonevault-swap.conf
fi

echo "==> Refreshing systemd units & restarting tonevault"
cp "$APP_DIR/deploy/gcp-e2-micro/tonevault.service" /etc/systemd/system/tonevault.service
cp "$APP_DIR/deploy/gcp-e2-micro/tonevault-backup.service" /etc/systemd/system/tonevault-backup.service
cp "$APP_DIR/deploy/gcp-e2-micro/tonevault-backup.timer" /etc/systemd/system/tonevault-backup.timer
cp "$APP_DIR/deploy/gcp-e2-micro/tonevault-supabase-ping.service" /etc/systemd/system/tonevault-supabase-ping.service
cp "$APP_DIR/deploy/gcp-e2-micro/tonevault-supabase-ping.timer" /etc/systemd/system/tonevault-supabase-ping.timer
if [[ -f /etc/systemd/system/tonevault-autodeploy.timer || -f /etc/systemd/system/tonevault-autodeploy.service ]]; then
  systemctl disable --now tonevault-autodeploy.timer 2>/dev/null || true
  systemctl stop tonevault-autodeploy.service 2>/dev/null || true
  rm -f /etc/systemd/system/tonevault-autodeploy.timer /etc/systemd/system/tonevault-autodeploy.service
fi
systemctl daemon-reload
systemctl enable --now tonevault-supabase-ping.timer
systemctl restart tonevault.service

echo "==> Checking /healthz"
for _ in $(seq 1 15); do
  if curl -fsS http://127.0.0.1:8765/healthz; then
    echo ""
    echo "Update complete."
    exit 0
  fi
  sleep 1
done

echo "Health check failed! Check logs with: journalctl -u tonevault -n 50" >&2
exit 1
