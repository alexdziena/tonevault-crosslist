# ToneVault -> Facebook Marketplace Auto-Fill (Local Chrome Extension)

A tiny Manifest V3 unpacked Chrome extension that auto-fills **Title**, **Price**, **Description**, and attempts **Category** and **Condition** on `https://www.facebook.com/marketplace/create/item` using a listing payload copied from ToneVault Crosslist.

## Install in Chrome / Brave / Edge (1 minute)
1. Download and unzip `tonevault-fb-marketplace-autofill-extension.zip` (from ToneVault's **Post to FB** modal) — or point directly to `chrome_extension/fb_marketplace_autofill/` in this repo.
2. Open `chrome://extensions` in your browser.
3. Toggle **Developer mode** ON (top-right corner).
4. Click **Load unpacked** and select the unzipped `tonevault-fb-autofill` folder.

## Usage
1. In ToneVault, click **Post to FB** on any item's **Facebook Marketplace (Personal)** row.
2. Click **Download Photos (.zip)** (unzip once so you can drag-and-drop the photos into Facebook) and click **Copy for Extension**.
3. Open `https://www.facebook.com/marketplace/create/item` (button in the modal).
4. Click the **ToneVault FB Auto-Fill** icon in your Chrome toolbar and click **Auto-Fill Facebook Form**.
5. Drag in your unzipped photos, review the dropdowns, click **Publish**, and paste the resulting `facebook.com/marketplace/item/...` URL back into ToneVault to mark the item live.

## Permissions & Privacy
- Strictly scoped to `https://www.facebook.com/marketplace/create/*`.
- Runs 100% locally in your browser; never sends data to any third-party server.
