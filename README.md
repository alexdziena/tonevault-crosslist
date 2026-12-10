# ToneVault Crosslist — Multi-Channel Used Musical Equipment Crosslister

Web-based crosslisting console built with **Google Material Design 3** (`@material/web`), a **3-Acceptor Multi-Paxos + Fencing Token** inventory engine, and a zero-dependency Python 3 + SQLite WAL backend.

## Implemented Features
- **Primary & Free-to-List Marketplaces**: `reverb.com`, `sweetwater.com` (Gear Exchange), `ebay.com`, `etsy.com`, plus `mercari.com`, `facebook.com/marketplace`, `bonanza.com`, `poshmark.com`, and `offerup.com`.
- **Full Commission & Hidden-Fee Disclosure Before Enabling**: Every marketplace starts disabled and requires reviewing an itemized fee disclosure (including tax-inclusive fee bases, Etsy $0.20 listing + 15% Offsite Ads risk, eBay 6.7% Guitars vs 13.6% other gear, and Sweetwater 7.5% Cash vs 0% Gift Card payout) before the Material 3 toggle enables it.
- **Stringent Oversell Prevention (Multi-Paxos + Fencing Tokens + 60-Min Cart Holds)**:
  - Atomic 2-of-3 Paxos quorum commits for cart holds, releases, expirations, and sales.
  - Monotonic fencing tokens reject stale out-of-order channel updates.
  - 60-minute (3600s) TTL cart lease decrements other marketplaces by `-1` and restores `+1` automatically upon expiry.
  - Explicit per-marketplace cart-signal API feasibility documentation (`unsupported_by_public_api`, `checkout_hold_only`, `watcher_proxy_only`).
- **Dynamic Cross-Channel Pricing**: Default base price across all channels, custom fixed price overrides, or `% of another marketplace` with cycle detection.
- **Bi-Directional Attribute Sync & Poller**: App edits propagate immediately; background/manual poller detects external marketplace edits and propagates across all listed channels.
- **Independent Shipping Optimizer**: Compares Pirate Ship, Shippo, and EasyPost commercial rates (with DIM weight, Zone 1-8, and >48" surcharge detection) against marketplace default labels and only uses marketplace shipping if it is genuinely the cheapest option.
- **Fulfillment Materials**: Generates downloadable 4x6" shipping label PDFs, gear-care packing insert PDFs, itemized sales receipt PDFs, printable HTML views, and MIME `.eml` email receipts (with optional SMTP dispatch).

## Running Locally
```bash
python3 app.py
# Open http://127.0.0.1:8765
```

## Running Tests (pytest + Playwright)
```bash
# Run all unit, REST API integration, and Playwright E2E tests
.venv/bin/pytest -v

# Run subsets by marker
.venv/bin/pytest -m unit
.venv/bin/pytest -m integration
.venv/bin/pytest -m e2e
```

## Deploying (GCP `e2-micro` + Cloudflare Tunnel & Access)
See [deploy/gcp-e2-micro/README.md](deploy/gcp-e2-micro/README.md) for the Always Free Ubuntu 24.04 VPS setup (`systemd`, daily WAL-safe SQLite backups, zero open inbound ports via `cloudflared`, and Cloudflare Access + `REQUIRE_CF_ACCESS_EMAIL` verification).
