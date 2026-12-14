# ToneVault -> Facebook Marketplace Sync & Auto-Fill (v1.1.0)

Local unpacked Chrome extension (Manifest V3) scoped strictly to Facebook Marketplace (`create`, `you/selling`, and `item` pages). It performs two tasks locally in your browser:

1. **Auto-Fill Create Form** (`facebook.com/marketplace/create/item`): Reads the ToneVault listing payload from your clipboard and auto-fills Title, Price, Description, Brand, and best-effort Category/Condition dropdowns.
2. **Sync Live Links** (`facebook.com/marketplace/you/selling` or `/marketplace/item/*`): Scans your active Facebook Marketplace listing titles & URLs directly from your open browser tab and bulk-links matching SKUs in ToneVault in one click.

## Install / Upgrade (30 seconds)
1. Download `tonevault-fb-marketplace-autofill-extension.zip` from ToneVault (**Sync FB Links** or **Post to FB** modal) and unzip it.
2. Open `chrome://extensions` and enable **Developer mode** (top right).
3. **First time:** Click **Load unpacked** and select the unzipped `tonevault-fb-autofill` folder.
   **Upgrading from v1.0.0:** Replace the files in your existing `tonevault-fb-autofill` folder (or remove the old extension and load the new folder), then click the **Reload** icon on the extension card in `chrome://extensions`.

## Syncing Live Facebook Marketplace Links to ToneVault
1. Open [https://www.facebook.com/marketplace/you/selling](https://www.facebook.com/marketplace/you/selling) in Chrome (scroll once if you have many listings so Facebook renders them).
2. Click the **ToneVault FB Sync & Auto-Fill** extension icon — it automatically opens the **Sync Live Links** tab and scans every listing on the page.
3. Review the checked active listings and click **Sync N Links to ToneVault** (Chrome will ask once to allow access to your ToneVault origin, e.g. `https://tonevault.alexdziena.com`).
4. **Alternative (Zero Host Permission):** Click **Copy Sync JSON**, switch to ToneVault Inventory, click **Sync FB Links** → **Read Clipboard & Match**, review the SKU mapping table, and click **Link Matched SKUs**.

## Privacy & Security
- Reads only the active Facebook Marketplace tab when you click the extension icon.
- Never collects credentials, never bypasses Facebook or Cloudflare Access login, and only talks to the ToneVault URL you explicitly configure.
