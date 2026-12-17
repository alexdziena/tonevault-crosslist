# Deploying ToneVault Crosslist on GCP `e2-micro` + Cloudflare Tunnel & Access

This setup runs ToneVault Crosslist 24/7 on Google Cloud's **Always Free `e2-micro`** tier with **zero open inbound firewall ports**, automatic HTTPS, and **Cloudflare Access** authentication (Google SSO or Email One-Time PIN) + app-level `REQUIRE_CF_ACCESS_EMAIL` verification.

---

## 1. Create the Always Free GCP `e2-micro` VM

To stay within GCP's Always Free limits, use these exact settings in Google Cloud Console (**Compute Engine → VM instances → Create instance**) or via `gcloud`:

- **Region**: `us-west1`, `us-central1`, or `us-east1` *(required for Always Free)*
- **Machine type**: `e2-micro` (2 vCPU shared, 1 GB RAM)
- **Boot disk**: **Ubuntu 24.04 LTS**, **30 GB Standard Persistent Disk** *(must be **Standard**, not Balanced or SSD, to stay free)*
- **Firewall**: Leave **Allow HTTP traffic** and **Allow HTTPS traffic** **UNCHECKED** *(Cloudflare Tunnel connects outbound only)*

Equivalent `gcloud` command:
```bash
gcloud compute instances create tonevault \
  --zone=us-west1-b \
  --machine-type=e2-micro \
  --image-family=ubuntu-2404-lts-amd64 \
  --image-project=ubuntu-os-cloud \
  --boot-disk-size=30GB \
  --boot-disk-type=pd-standard
```

---

## 2. Bootstrap the VM

SSH into the VM:
```bash
gcloud compute ssh tonevault --zone=us-west1-b
```

Run the bootstrap script:
```bash
git clone https://github.com/alexdziena/tonevault-crosslist.git /tmp/tv-bootstrap
sudo bash /tmp/tv-bootstrap/deploy/gcp-e2-micro/bootstrap.sh
rm -rf /tmp/tv-bootstrap
```

This installs:
- Dedicated `tonevault` system user & `/var/lib/tonevault` (`chmod 700`) for SQLite + PDFs + daily backups
- Hardened `systemd` service (`tonevault.service`) listening strictly on `127.0.0.1:8765`
- Daily WAL-safe SQLite online backup timer (`tonevault-backup.timer`, 14-day retention)
- `cloudflared` from Cloudflare's official apt repository
- `unattended-upgrades` for automatic Ubuntu security patches

---

## 3. Configure `/etc/tonevault/env`

Edit `/etc/tonevault/env` and set your Cloudflare hostname and allowed email:
```bash
sudo nano /etc/tonevault/env
```
```dotenv
HOST=127.0.0.1
PORT=8765
CROSSLIST_DB_PATH=/var/lib/tonevault/gear_crosslist.db
CROSSLIST_MATERIALS_DIR=/var/lib/tonevault/generated_materials
PUBLIC_BASE_URL=https://tonevault.yourdomain.com
REQUIRE_CF_ACCESS_EMAIL=you@example.com
```
Restart ToneVault:
```bash
sudo systemctl restart tonevault
curl -s http://127.0.0.1:8765/healthz
```

---

## 4. Create the Cloudflare Tunnel

1. Open **Cloudflare Zero Trust** (`https://one.dash.cloudflare.com/`) → **Networks → Tunnels → Create a tunnel**.
2. Choose **Cloudflared**, name it `tonevault`, and copy the tunnel install token.
3. On the VM, install `cloudflared` as a systemd service:
   ```bash
   sudo cloudflared service install <YOUR_CLOUDFLARE_TUNNEL_TOKEN>
   sudo systemctl status cloudflared
   ```
4. Back in Cloudflare Zero Trust → **Public Hostname → Add a public hostname**:
   - **Subdomain / Domain**: e.g. `tonevault.yourdomain.com`
   - **Service Type**: `HTTP`
   - **URL**: `127.0.0.1:8765`

---

## 5. Lock Down with Cloudflare Access (Critical!)

1. In **Cloudflare Zero Trust → Access → Applications → Add an application → Self-hosted**.
2. Set **Application domain** to `tonevault.yourdomain.com`.
3. Create an **Allow** policy restricting access strictly to your email (e.g., **Include → Emails → `you@example.com`**) using **One-Time PIN** or **Google** identity provider.
4. Save. Visit `https://tonevault.yourdomain.com` — you will be prompted by Cloudflare Access before reaching ToneVault, and `app.py` also verifies `Cf-Access-Authenticated-User-Email` + `Cf-Access-Jwt-Assertion` on every non-`/healthz` request.

> **OAuth Callback Note**: If you use Reverb/eBay/Etsy browser OAuth, update your marketplace developer app's Redirect URI to `https://tonevault.yourdomain.com/api/oauth/<marketplace>/callback`. Because you start OAuth from the same browser session, Cloudflare Access passes your existing session cookie through seamlessly on the callback.

---

## 6. Migrate Your Local `gear_crosslist.db` from Your Mac (Optional)

On your Mac, first create a clean WAL-checkpointed snapshot (never copy a live WAL DB directly):
```bash
python3 -c "import os, sqlite3; s=sqlite3.connect(os.path.expanduser('~/Projects/tonevault-crosslist/gear_crosslist.db')); d=sqlite3.connect('/tmp/gear_crosslist_migrate.db'); s.backup(d); d.close(); s.close()"
gcloud compute scp /tmp/gear_crosslist_migrate.db tonevault:/tmp/gear_crosslist_migrate.db --zone=us-west1-b
rm -f /tmp/gear_crosslist_migrate.db
```

Then on the VM:
```bash
sudo systemctl stop tonevault
sudo mv /tmp/gear_crosslist_migrate.db /var/lib/tonevault/gear_crosslist.db
sudo rm -f /var/lib/tonevault/gear_crosslist.db-wal /var/lib/tonevault/gear_crosslist.db-shm
sudo chown tonevault:tonevault /var/lib/tonevault/gear_crosslist.db
sudo chmod 600 /var/lib/tonevault/gear_crosslist.db
sudo systemctl start tonevault
```

---

## 7. Automatic & Manual Updates

### Automatic 60-Second Auto-Deploy (Default)
`bootstrap.sh` and `update.sh` install and enable `tonevault-autodeploy.timer`, which polls `origin/main` every 60 seconds (`auto-deploy.sh`, lock-protected and fast-forward-only). Whenever a new verified commit is pushed to `main`, it automatically runs `update.sh` (SQLite backup, fast-forward pull, systemd refresh, restart, and `/healthz` verification).

Check auto-deploy status & logs:
```bash
systemctl status tonevault-autodeploy.timer
journalctl -u tonevault-autodeploy -n 30 --no-pager
```

Pause auto-deploy anytime:
```bash
sudo systemctl disable --now tonevault-autodeploy.timer
```

### Manual Update
You can still trigger an immediate deploy anytime:
```bash
sudo bash /opt/tonevault/deploy/gcp-e2-micro/update.sh
```
This automatically runs a SQLite backup, fast-forwards `origin/main`, refreshes systemd timers, restarts `tonevault.service`, and verifies `/healthz`.
