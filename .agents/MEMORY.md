# ToneVault Crosslist — Project Working Memory

- **Repository**: `https://github.com/alexdziena/tonevault-crosslist` (branch `main`, remote `origin`)
- **Project Directory**: `/Users/alexdziena/Projects/tonevault-crosslist`
- **Runtime**: Python 3.9 stdlib HTTP server (`python3 app.py`, default `http://127.0.0.1:8765`), SQLite WAL (`gear_crosslist.db`).
- **Test Environment**: `.venv/bin/pytest -v` (`pytest`, `playwright`, `pytest-playwright`, `requests`, Chrome channel).
  - Automated setup: `.agents/environment.json` provisions `.venv`, installs `requirements.txt`, and ensures Google Chrome is available for Playwright E2E tests.
  - Latest verified test baseline: **32 passed** (`22` unit, `6` REST API integration, `4` Playwright E2E) in `tests/`.

## Architecture & Module Map
- `app.py`: `ThreadingHTTPServer` (configurable `HOST`/`PORT`, clean `SIGTERM` shutdown), `GET /healthz`, `GET /api/export/sweetwater-gx.csv`, REST API endpoints, reverse-proxy `PUBLIC_BASE_URL`/`X-Forwarded-Proto` OAuth callback resolution, optional `REQUIRE_CF_ACCESS_EMAIL` Cloudflare Access gate, and background 3s loop (`expire_stale_cart_reservations`, periodic attribute/live-order polling & eBay eligible-offer refresh). Supports `CROSSLIST_DB_PATH` & `CROSSLIST_MATERIALS_DIR` for isolated testing.
- `deploy/gcp-e2-micro/`: Always Free GCP `e2-micro` + Cloudflare Tunnel & Cloudflare Access deployment bundle (`bootstrap.sh`, `update.sh`, `backup-db.sh`, hardened `tonevault.service`, daily `tonevault-backup.timer`, `env.example`, and `README.md`).
- `db.py`: SQLite WAL schema (`marketplaces`, `items`, `item_marketplace_listings`, `cart_reservations`, `paxos_acceptors`, `paxos_log`, `sync_events`, `orders`, `marketplace_credentials`, `external_orders_processed`, `offer_campaigns`) + non-destructive schema migrations.
- `marketplaces.py`: 9 free-to-list/commission marketplaces (`reverb`, `sweetwater`, `ebay`, `etsy`, `mercari`, `facebook`, `bonanza`, `poshmark`, `offerup`), full/hidden fee calculators, pre-enablement disclosure enforcement, `SYNCABLE_ATTRIBUTES`, listing URL builders, and outbound quantity sync hook.
- `marketplace_auth.py`: Per-marketplace seller auth (`reverb`, `ebay`, `etsy`, `bonanza`, `facebook`), OAuth 2.0 (+ PKCE with `%20` scopes & separate `keystring` + `shared_secret` -> `x-api-key` normalization for Etsy), macOS LibreSSL CA trust store (`_get_ssl_context()` using `SystemRootCertificates.keychain` + `certifi` + `/etc/ssl/cert.pem`), live for-sale listing fetchers, and CSV/JSON export parser for non-API channels.
- `live_sync.py`: Live order & Awaiting-Payment polling (`Reverb`, `eBay` Fulfillment + Trading `GetOrders`, `Etsy` receipts) and outbound `PUT`/`POST` quantity & price sync (`Reverb` `inventory: 0`, `eBay` `inventory_item`/`ReviseInventoryStatus`/`EndFixedPriceItem`, `Etsy` `state: inactive`/`inventory`).
- `offers_engine.py`: Statistical 7-day Expected Gross Sales optimizer (`evaluate_gross_sales_recommendations`), Reverb 5%+/24h Price Drop & Direct Offer support, eBay Negotiation API (`find_eligible_items`, `send_offer_to_interested_buyers`), and engagement editor.
- `paxos_consensus.py`: 3-acceptor Multi-Paxos + monotonic `paxos_log` fencing tokens (`_CONSENSUS_LOCK` + `BEGIN IMMEDIATE`), 60-minute (`3600s`) cart reservation leases.
- `pricing.py`: Uniform base price, fixed overrides, and `% of another marketplace` with DFS cycle detection.
- `shipping_optimizer.py`: Independent rate shopping (Pirate Ship, Shippo, EasyPost) vs. marketplace defaults & retail counter, with DIM weight, Zone 1-8, and >48" surcharge alerts.
- `materials.py`: Pure-Python PDF 1.4 generator (4×6" thermal shipping label with vector barcode, gear care insert, itemized receipt), printable HTML views, and MIME `.eml` email receipts.
- `inventory_ops.py`: Deduplication preview/commit, `bulk_update_items`, `export_sweetwater_gx_csv` (Sweetwater Gear Exchange Bulk Imports CSV draft exporter, max 200 items/file with resolved channel pricing & CSV formula escaping), and `delete_inventory` (`sku`, `skus`, `category`, `all` with double-confirmation enforcement and order snapshot preservation).
- `static/`: Material Design 3 (`@material/web`) SPA (`index.html`, `styles.css`, `app.js`).

## Active Invariants & Operational Notes
- **Secrets Protection**: `gear_crosslist.db*` stores live seller OAuth/API tokens and MUST stay ignored via `.gitignore`.
- **Conversation Privacy**: Never add agent conversations or `*transcript*.txt` files to public/shared resources (public GitHub repo, shared Drive/folder, etc.) without explicit user request and an "Are you sure?" confirmation; `*transcript*.txt` is ignored via `.gitignore`.
- **Sandbox vs Live Network**: Integration/E2E tests bind localhost ports and run Chrome; unit tests run fully inside the sandbox. Live server `app.py` requires outbound HTTPS access to reach `api.reverb.com`, `api.ebay.com`, and `openapi.etsy.com`.
- **Current Live State Note**: Live Reverb account (`alexs-boutique-2155`) was authenticated by the user; keep live Reverb listings untouched during automated verification.
