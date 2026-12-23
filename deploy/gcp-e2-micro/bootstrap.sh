#!/usr/bin/env bash
set -euo pipefail

# Idempotent bootstrap for Ubuntu 24.04 on GCP e2-micro + Cloudflare Tunnel.
# Usage: sudo bash bootstrap.sh [repo_url]

if [[ "${EUID}" -ne 0 ]]; then
  echo "Please run as root (e.g., sudo bash bootstrap.sh)" >&2
  exit 1
fi

REPO_URL="${1:-https://github.com/alexdziena/tonevault-crosslist.git}"
APP_DIR="/opt/tonevault"
DATA_DIR="/var/lib/tonevault"
CONF_DIR="/etc/tonevault"

export DEBIAN_FRONTEND=noninteractive

echo "==> Installing base packages & unattended security upgrades"
apt-get update -y
apt-get install -y --no-install-recommends ca-certificates curl git gnupg python3 python3-cryptography python3-jwt unattended-upgrades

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

echo "==> Installing cloudflared from Cloudflare's official apt repository"
install -d -m 0755 /usr/share/keyrings
curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg
echo "deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main" \
  > /etc/apt/sources.list.d/cloudflared.list
apt-get update -y
apt-get install -y cloudflared

echo "==> Creating dedicated tonevault system user & directories"
if ! id -u tonevault >/dev/null 2>&1; then
  useradd --system --no-create-home --shell /usr/sbin/nologin tonevault
fi

install -d -m 0755 "$APP_DIR"
install -d -m 0700 -o tonevault -g tonevault "$DATA_DIR" "$DATA_DIR/generated_materials" "$DATA_DIR/backups"
install -d -m 0750 -o root -g tonevault "$CONF_DIR"

echo "==> Cloning or updating ToneVault Crosslist in $APP_DIR"
if [[ ! -d "$APP_DIR/.git" ]]; then
  git clone --branch main "$REPO_URL" "$APP_DIR"
else
  git -C "$APP_DIR" fetch origin main
  git -C "$APP_DIR" checkout main
  git -C "$APP_DIR" pull --ff-only origin main
fi
chown -R tonevault:tonevault "$APP_DIR"
chmod +x "$APP_DIR/deploy/gcp-e2-micro/"*.sh

if [[ ! -f "$CONF_DIR/env" ]]; then
  cp "$APP_DIR/deploy/gcp-e2-micro/env.example" "$CONF_DIR/env"
  chown tonevault:tonevault "$CONF_DIR/env"
  chmod 600 "$CONF_DIR/env"
  echo "==> Created $CONF_DIR/env from template (edit PUBLIC_BASE_URL & SUPABASE_URL/ADMIN_EMAILS!)"
else
  echo "==> Preserving existing $CONF_DIR/env"
fi

echo "==> Installing systemd service, daily SQLite backup timer & Supabase keep-alive timer"
cp "$APP_DIR/deploy/gcp-e2-micro/tonevault.service" /etc/systemd/system/tonevault.service
cp "$APP_DIR/deploy/gcp-e2-micro/tonevault-backup.service" /etc/systemd/system/tonevault-backup.service
cp "$APP_DIR/deploy/gcp-e2-micro/tonevault-backup.timer" /etc/systemd/system/tonevault-backup.timer
cp "$APP_DIR/deploy/gcp-e2-micro/tonevault-supabase-ping.service" /etc/systemd/system/tonevault-supabase-ping.service
cp "$APP_DIR/deploy/gcp-e2-micro/tonevault-supabase-ping.timer" /etc/systemd/system/tonevault-supabase-ping.timer
systemctl daemon-reload
systemctl enable --now tonevault.service
systemctl enable --now tonevault-backup.timer
systemctl enable --now tonevault-supabase-ping.timer

echo "==> Verifying local health endpoint"
for _ in $(seq 1 15); do
  if curl -fsS http://127.0.0.1:8765/healthz >/dev/null 2>&1; then
    echo "ToneVault is healthy on http://127.0.0.1:8765/healthz"
    break
  fi
  sleep 1
done

cat <<'EOF'

Bootstrap complete! Next steps:
  1. Edit /etc/tonevault/env and set PUBLIC_BASE_URL and REQUIRE_CF_ACCESS_EMAIL:
       sudo nano /etc/tonevault/env
       sudo systemctl restart tonevault
  2. Connect your Cloudflare Tunnel (using the token from Cloudflare Zero Trust):
       sudo cloudflared service install <YOUR_CLOUDFLARE_TUNNEL_TOKEN>
  3. Confirm zero public ports are open in your GCP firewall and test via your
     Cloudflare Access protected HTTPS hostname.
EOF
