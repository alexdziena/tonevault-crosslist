# SellEverything Companion Extension (v1.4.0)

Local Chrome extension (Manifest V3) that connects **SellEverything** with **Facebook Marketplace**, **Facebook BST Groups / Messenger**, and **Pirate Ship**:

1. **Pirate Ship Single Label Auto-Fill & Tracking Sync** — Clicking **Buy Label on Pirate Ship** on SellEverything's **Shipping** or **Orders** tab copies the Ship-To address, buyer email, and exact boxed weight (lbs + oz) & dimensions to your clipboard. On `ship.pirateship.com`, click **Auto-Fill Single Label** in the floating SellEverything bar (or extension popup) to fill the form automatically without touching your Ship-From address or auto-buying. After buying the label, click **Sync Tracking** to push the real USPS/UPS tracking number straight back to SellEverything (and live to Reverb/eBay/Etsy).
2. **Facebook Marketplace Auto-Fill** — Reads the JSON payload copied from SellEverything's **Post to FB** modal and fills Facebook's `Create new listing` form (Title, Price, Description, Brand, Category, Condition).
3. **Sync Live FB Links & BST Messages** — Scans your live listings on `facebook.com/marketplace/you/selling` and propagates FB Group comments & Messenger offers back to SellEverything.
4. **1-Click Pending FB Actions (Delete & Mark as Sold)** — Queues **DELETE** for deleted SKUs and **MARK AS SOLD** for sold-out SKUs on your next visit to `facebook.com/marketplace/you/selling`.

## Install / Upgrade in Chrome (1 Minute)

1. Download and unzip `tonevault-fb-marketplace-autofill-extension.zip` from SellEverything (**Shipping**, **Orders**, or **Post to FB**).
2. Open `chrome://extensions` in Chrome and enable **Developer mode** (top right).
3. Click **Load unpacked** (or replace your existing unpacked folder and click the **Reload** icon on the card) and select the `tonevault-fb-autofill` folder.
4. *(Recommended)* In SellEverything **Settings → Chrome Extension API Tokens**, generate a `tv_pat_...` token and paste it into the extension popup's **Sync Links** tab so **Sync Tracking** and **Pending Actions** authenticate directly.
