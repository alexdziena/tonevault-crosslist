# ToneVault -> Facebook Marketplace Sync & Auto-Fill Extension (v1.2.0)

Local Chrome extension (Manifest V3) that helps you manage **Facebook Marketplace (Personal)** listings alongside ToneVault Crosslist:

1. **Auto-Fill Create** — Reads the JSON payload copied from ToneVault's **Post to FB** modal and fills Facebook's `Create new listing` form (Title, Price, Description, Brand, Category, Condition).
2. **Sync Live Links** — Scans your live listings on `facebook.com/marketplace/you/selling` (or an individual `/marketplace/item/<id>/` page) and 1-click links them back to your ToneVault SKUs.
3. **1-Click Pending Actions (Delete & Mark as Sold)** — When you delete a SKU in ToneVault (with remote delist checked), ToneVault queues a **DELETE** action; when a SKU sells out on Reverb/eBay/Etsy (qty -> 0), ToneVault queues a **MARK AS SOLD** action (never deleting sold-out listings). On your next visit to `facebook.com/marketplace/you/selling`, a non-destructive floating banner and toolbar badge appear so you can run all pending actions in 1 click.

## Install / Upgrade in Chrome (1 Minute)

1. Download and unzip `tonevault-fb-marketplace-autofill-extension.zip` from ToneVault (**Post to FB** or **Sync FB Links** modal).
2. Open `chrome://extensions` in Chrome and enable **Developer mode** (top right).
3. Click **Load unpacked** (or replace your existing extension folder and click the **Reload** icon on the card) and select the `tonevault-fb-autofill` folder.
4. Click the extension icon once, open **Pending**, and click **Refresh Queue** to grant access to your ToneVault URL (e.g. `https://tonevault.alexdziena.com`).
