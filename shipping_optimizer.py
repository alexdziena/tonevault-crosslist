"""Independent multi-carrier shipping rate optimizer for musical equipment.

Compares third-party commercial shipping platforms (Pirate Ship, Shippo, EasyPost)
against marketplace default labels and retail counter rates, accounting for
dimensional weight (DIM), 48-inch length surcharges, and US postal zones.
"""

from __future__ import annotations

import json
import math
import os
import urllib.request
from decimal import Decimal, ROUND_CEILING
from typing import Any, Dict, List, Optional


def _ceil_boxed_inch(value: float) -> int:
    raw = float(value or 1.0)
    if not math.isfinite(raw) or raw < 1.0:
        raw = 1.0
    scaled = Decimal(str(raw)) * Decimal("1.10")
    return max(1, int(scaled.to_integral_value(rounding=ROUND_CEILING)))


def compute_boxed_dimensions(
    weight_lbs: float,
    length_in: float,
    width_in: float,
    height_in: float,
) -> Dict[str, Any]:
    """Derive boxed shipping weight (+2 lbs) and sorted dimensions (L >= W >= H, +10% each rounded up to nearest inch)."""
    raw_w = max(0.0, float(weight_lbs or 0.0))
    dims = sorted(
        [_ceil_boxed_inch(length_in), _ceil_boxed_inch(width_in), _ceil_boxed_inch(height_in)],
        reverse=True,
    )
    return {
        "weight_lbs": round(raw_w + 2.0, 2),
        "length_in": dims[0],
        "width_in": dims[1],
        "height_in": dims[2],
    }


# Carrier domestic service limits used for proactive shipping policy compatibility checks
_EBAY_SERVICE_LIMITS: List[tuple[str, Dict[str, Any]]] = [
    ("USPSFirstClass", {"label": "USPS First Class", "max_weight_lbs": 1.0, "max_length_in": 22, "max_lpg_in": 84}),
    ("USPSPriority", {"label": "USPS Priority Mail", "max_weight_lbs": 70.0, "max_length_in": 70, "max_lpg_in": 108}),
    ("USPSGroundAdvantage", {"label": "USPS Ground Advantage", "max_weight_lbs": 70.0, "max_length_in": 70, "max_lpg_in": 130}),
    ("USPSParcel", {"label": "USPS Parcel Select", "max_weight_lbs": 70.0, "max_length_in": 70, "max_lpg_in": 130}),
    ("USPSRetailGround", {"label": "USPS Retail Ground", "max_weight_lbs": 70.0, "max_length_in": 70, "max_lpg_in": 130}),
    ("US_UPSSurePost", {"label": "UPS SurePost", "max_weight_lbs": 70.0, "max_length_in": 60, "max_lpg_in": 130}),
    ("FedExSmartPost", {"label": "FedEx Ground Economy", "max_weight_lbs": 70.0, "max_length_in": 60, "max_lpg_in": 130}),
    ("UPS", {"label": "UPS", "max_weight_lbs": 150.0, "max_length_in": 108, "max_lpg_in": 165}),
    ("FedEx", {"label": "FedEx", "max_weight_lbs": 150.0, "max_length_in": 108, "max_lpg_in": 165}),
    ("USPS", {"label": "USPS", "max_weight_lbs": 70.0, "max_length_in": 70, "max_lpg_in": 108}),
]


def get_item_shipping_policy_warnings(boxed: Dict[str, Any]) -> List[str]:
    """Return proactive domestic carrier/policy compatibility warnings for a boxed item."""
    w = float(boxed.get("weight_lbs") or 0.0)
    dims = sorted(
        [int(boxed.get("length_in") or 1), int(boxed.get("width_in") or 1), int(boxed.get("height_in") or 1)],
        reverse=True,
    )
    longest, second, third = dims[0], dims[1], dims[2]
    lpg = longest + 2 * (second + third)
    warnings: List[str] = []
    if w > 150.0 or lpg > 165:
        warnings.append(
            f"Boxed size ({w:g} lbs, {longest}x{second}x{third}\", L+G={lpg}\") exceeds standard UPS/FedEx parcel limits (150 lbs / 165\" L+G) — freight or local pickup required."
        )
    elif w > 70.0 or lpg > 130:
        warnings.append(
            f"Boxed size ({w:g} lbs, {longest}x{second}x{third}\", L+G={lpg}\") exceeds USPS domestic limits (70 lbs / 130\" L+G) — use a UPS/FedEx shipping policy (not USPS-only)."
        )
    elif lpg > 108:
        warnings.append(
            f"Boxed L+G is {lpg}\" (>108\" USPS Priority Mail limit) — ensure USPS Ground Advantage or UPS/FedEx is enabled in your Etsy/eBay shipping policy."
        )
    if longest > 48:
        warnings.append(
            f"Boxed length ({longest}\") exceeds 48\" — expect carrier oversized-length surcharges on USPS/UPS/FedEx."
        )
    return warnings


def validate_ebay_fulfillment_policy_for_item(
    policy: Optional[Dict[str, Any]],
    boxed: Dict[str, Any],
    item_category: str = "",
) -> Dict[str, Any]:
    """Check whether an eBay Fulfillment Business Policy can legally and physically ship a boxed musical gear item."""
    if not policy:
        return {"compatible": True, "policy_name": "", "blocking_errors": [], "warnings": []}

    policy_name = str(policy.get("name") or policy.get("fulfillmentPolicyId") or "eBay Shipping Policy")
    w = float(boxed.get("weight_lbs") or 0.0)
    dims = sorted(
        [int(boxed.get("length_in") or 1), int(boxed.get("width_in") or 1), int(boxed.get("height_in") or 1)],
        reverse=True,
    )
    longest, second, third = dims[0], dims[1], dims[2]
    lpg = longest + 2 * (second + third)

    domestic_services: List[str] = []
    for opt in policy.get("shippingOptions") or []:
        if str(opt.get("optionType") or "DOMESTIC").upper() != "DOMESTIC":
            continue
        for svc in opt.get("shippingServices") or []:
            code = str(svc.get("shippingServiceCode") or "").strip()
            if code:
                domestic_services.append(code)

    blocking: List[str] = []
    warnings: List[str] = []
    compatible_services: List[str] = []
    incompatible_reasons: List[str] = []

    for code in domestic_services:
        low = code.lower()
        if "media" in low:
            blocking.append(
                f"Shipping policy '{policy_name}' includes '{code}' (USPS Media Mail), which eBay prohibits for "
                f"Musical Instruments & Gear ('{item_category or 'Musical Instruments'}'). Remove Media Mail at https://www.ebay.com/bp/manage."
            )
            continue

        matched_limit: Optional[Dict[str, Any]] = None
        for prefix, lim in _EBAY_SERVICE_LIMITS:
            if code.lower().startswith(prefix.lower()):
                matched_limit = lim
                break
        if not matched_limit:
            compatible_services.append(code)
            continue

        reasons: List[str] = []
        if w > matched_limit["max_weight_lbs"]:
            reasons.append(f"weight {w:g} lbs > {matched_limit['max_weight_lbs']:g} lb max")
        if longest > matched_limit["max_length_in"]:
            reasons.append(f"length {longest}\" > {matched_limit['max_length_in']}\" max")
        if lpg > matched_limit["max_lpg_in"]:
            reasons.append(f"L+G {lpg}\" > {matched_limit['max_lpg_in']}\" max")
        if reasons:
            incompatible_reasons.append(f"{code} ({', '.join(reasons)})")
        else:
            compatible_services.append(code)

    if domestic_services and not compatible_services and not blocking:
        blocking.append(
            f"None of the services in eBay shipping policy '{policy_name}' can ship this boxed item "
            f"({w:g} lbs, {longest}x{second}x{third}\", L+G={lpg}\"): {'; '.join(incompatible_reasons)}. "
            "Update your shipping policy at https://www.ebay.com/bp/manage."
        )
    elif incompatible_reasons:
        warnings.append(
            f"Some services in eBay policy '{policy_name}' cannot carry {w:g} lbs / {longest}x{second}x{third}\": "
            + "; ".join(incompatible_reasons)
        )

    return {
        "compatible": len(blocking) == 0,
        "policy_name": policy_name,
        "blocking_errors": blocking,
        "warnings": warnings,
    }


def estimate_usps_zone(origin_zip: str, dest_zip: str) -> int:
    """Estimate domestic US shipping zone (1-8) from 3-digit ZIP prefixes."""
    try:
        o = int(str(origin_zip).strip()[:3])
        d = int(str(dest_zip).strip()[:3])
    except (ValueError, IndexError):
        return 5
    diff = abs(o - d)
    if diff <= 15:
        return 2
    if diff <= 60:
        return 3
    if diff <= 140:
        return 4
    if diff <= 260:
        return 5
    if diff <= 420:
        return 6
    if diff <= 620:
        return 7
    return 8


def _compute_dimensional_metrics(
    weight_lbs: float,
    length_in: float,
    width_in: float,
    height_in: float,
) -> Dict[str, Any]:
    dims = sorted([max(1.0, float(length_in)), max(1.0, float(width_in)), max(1.0, float(height_in))], reverse=True)
    longest, second, third = dims[0], dims[1], dims[2]
    volume = longest * second * third
    girth = 2.0 * (second + third)
    length_plus_girth = longest + girth

    ups_fedex_dim = math.ceil(volume / 139.0)
    usps_dim = math.ceil(volume / 166.0) if volume > 1728.0 else math.ceil(weight_lbs)

    actual_ceil = math.ceil(max(0.5, float(weight_lbs)))
    return {
        "actual_weight_lbs": round(float(weight_lbs), 2),
        "longest_side_in": round(longest, 1),
        "length_plus_girth_in": round(length_plus_girth, 1),
        "cubic_feet": round(volume / 1728.0, 2),
        "ups_fedex_billable_lbs": max(actual_ceil, ups_fedex_dim),
        "usps_billable_lbs": max(actual_ceil, usps_dim),
        "oversized_48in": longest > 48.0,
        "usps_nonstandard_length": longest > 22.0,
        "usps_over_30in": longest > 30.0,
        "oversize_130_girth": length_plus_girth > 130.0,
        "over_70_lbs": float(weight_lbs) > 70.0,
    }


def _optional_live_easypost_quotes(
    weight_lbs: float,
    length_in: float,
    width_in: float,
    height_in: float,
    origin_zip: str,
    dest_zip: str,
) -> List[Dict[str, Any]]:
    """Query EasyPost live API only if EASYPOST_API_KEY is explicitly configured."""
    api_key = os.environ.get("EASYPOST_API_KEY", "").strip()
    if not api_key:
        return []
    payload = {
        "shipment": {
            "to_address": {"zip": dest_zip, "country": "US"},
            "from_address": {"zip": origin_zip, "country": "US"},
            "parcel": {
                "length": length_in,
                "width": width_in,
                "height": height_in,
                "weight": round(weight_lbs * 16.0, 1),
            },
        }
    }
    try:
        import base64

        token = base64.b64encode(f"{api_key}:".encode()).decode()
        req = urllib.request.Request(
            "https://api.easypost.com/v2/shipments",
            data=json.dumps(payload).encode(),
            headers={"Authorization": f"Basic {token}", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            data = json.loads(resp.read().decode())
        quotes = []
        for r in data.get("rates", []):
            quotes.append(
                {
                    "provider": "EasyPost Live API",
                    "carrier": r.get("carrier", "Carrier"),
                    "service": r.get("service", "Ground"),
                    "cost": round(float(r.get("rate", 999.0)), 2),
                    "transit_days": str(r.get("delivery_days") or "2-5"),
                    "is_marketplace_default": False,
                    "source": "live_api",
                    "notes": "Live commercial quote from EasyPost API",
                }
            )
        return quotes
    except Exception:
        return []


def compare_shipping_options(
    weight_lbs: float,
    length_in: float,
    width_in: float,
    height_in: float,
    origin_zip: str = "37203",
    dest_zip: str = "90210",
    marketplace_id: str = "reverb",
    declared_value: float = 500.0,
) -> Dict[str, Any]:
    """Compare independent third-party carrier rates vs marketplace default shipping."""
    m = _compute_dimensional_metrics(weight_lbs, length_in, width_in, height_in)
    zone = estimate_usps_zone(origin_zip, dest_zip)
    quotes: List[Dict[str, Any]] = []
    warnings: List[str] = []

    if m["oversized_48in"]:
        warnings.append(
            f"Box longest side ({m['longest_side_in']}\") exceeds 48\": triggers ~$18-$24 Additional Handling "
            "surcharge on UPS/FedEx. Trimming box <= 47.5\" saves significantly."
        )
    if m["ups_fedex_billable_lbs"] > math.ceil(weight_lbs) + 5:
        warnings.append(
            f"Dimensional Weight alert: box bills at {m['ups_fedex_billable_lbs']} lbs (actual {weight_lbs:.1f} lbs) "
            "under 139 DIM divisor."
        )

    ups_lbs = m["ups_fedex_billable_lbs"]
    usps_lbs = m["usps_billable_lbs"]

    # 1. Independent: Pirate Ship USPS Ground Advantage (available <= 70 lbs & <= 130" L+G)
    if not m["over_70_lbs"] and not m["oversize_130_girth"]:
        usps_base = 4.65 + (usps_lbs * (0.42 + 0.085 * zone))
        if m["usps_over_30in"]:
            usps_base += 15.00
        elif m["usps_nonstandard_length"]:
            usps_base += 4.50
        if m["cubic_feet"] > 2.0:
            usps_base += 12.00
        quotes.append(
            {
                "provider": "Pirate Ship (Independent)",
                "carrier": "USPS",
                "service": "USPS Ground Advantage Commercial",
                "cost": round(usps_base, 2),
                "transit_days": f"{min(6, 2 + zone // 2)}-{min(7, 3 + zone // 2)}",
                "is_marketplace_default": False,
                "source": "independent_rate_engine",
                "notes": f"Commercial Plus pricing (Zone {zone}, USPS billable {usps_lbs} lb).",
            }
        )

    # 2. Independent: Pirate Ship UPS Ground Saver / UPS Ground Commercial
    ups_ground_cost = 9.25 + (ups_lbs * (0.46 + 0.072 * zone))
    if m["oversized_48in"]:
        ups_ground_cost += 18.50
    if m["oversize_130_girth"]:
        ups_ground_cost += 52.00
    quotes.append(
        {
            "provider": "Pirate Ship (Independent)",
            "carrier": "UPS",
            "service": "UPS Ground Commercial",
            "cost": round(ups_ground_cost, 2),
            "transit_days": f"{max(1, zone - 2)}-{max(2, zone - 1)}",
            "is_marketplace_default": False,
            "source": "independent_rate_engine",
            "notes": f"Deep Pirate Ship UPS discount (Zone {zone}, UPS DIM {ups_lbs} lb).",
        }
    )

    if ups_lbs <= 15 and not m["oversized_48in"]:
        ups_saver = max(7.40, ups_ground_cost * 0.87)
        quotes.append(
            {
                "provider": "Pirate Ship (Independent)",
                "carrier": "UPS",
                "service": "UPS Ground Saver",
                "cost": round(ups_saver, 2),
                "transit_days": f"{max(2, zone - 1)}-{zone + 1}",
                "is_marketplace_default": False,
                "source": "independent_rate_engine",
                "notes": "Lowest-cost economy UPS tier for pedals & compact gear.",
            }
        )

    # 3. Independent: Shippo FedEx Home Delivery / Ground
    fedex_cost = 9.80 + (ups_lbs * (0.45 + 0.076 * zone))
    if m["oversized_48in"]:
        fedex_cost += 19.25
    if m["oversize_130_girth"]:
        fedex_cost += 54.00
    quotes.append(
        {
            "provider": "Shippo (Independent)",
            "carrier": "FedEx",
            "service": "FedEx Home Delivery",
            "cost": round(fedex_cost, 2),
            "transit_days": f"{max(1, zone - 2)}-{max(3, zone - 1)}",
            "is_marketplace_default": False,
            "source": "independent_rate_engine",
            "notes": f"Shippo multi-carrier commercial FedEx rate (Zone {zone}, DIM {ups_lbs} lb).",
        }
    )

    # 4. Independent: EasyPost Multi-Carrier (or live API if key set)
    live_quotes = _optional_live_easypost_quotes(weight_lbs, length_in, width_in, height_in, origin_zip, dest_zip)
    if live_quotes:
        quotes.extend(live_quotes)
    else:
        easypost_ups = round(ups_ground_cost * 1.02 + 0.05, 2)
        quotes.append(
            {
                "provider": "EasyPost (Independent)",
                "carrier": "UPS",
                "service": "UPS Ground (EasyPost Commercial)",
                "cost": easypost_ups,
                "transit_days": f"{max(1, zone - 2)}-{max(2, zone - 1)}",
                "is_marketplace_default": False,
                "source": "independent_rate_engine",
                "notes": "Includes $0.05 EasyPost label fee; configure EASYPOST_API_KEY for live carrier queries.",
            }
        )

    # 5. Marketplace Default Shipping Option (for verification & comparison)
    mp_default = _estimate_marketplace_default_quote(
        marketplace_id=marketplace_id,
        weight_lbs=weight_lbs,
        ups_lbs=ups_lbs,
        usps_lbs=usps_lbs,
        zone=zone,
        metrics=m,
        ups_commercial_baseline=ups_ground_cost,
        usps_commercial_baseline=quotes[0]["cost"] if quotes and quotes[0]["carrier"] == "USPS" else ups_ground_cost,
    )
    if mp_default is not None:
        quotes.append(mp_default)

    # 6. Retail Counter Baseline (never recommended, shown for transparency)
    retail_cost = round(max(ups_ground_cost, fedex_cost) * 1.58 + 6.50, 2)
    quotes.append(
        {
            "provider": "Retail Counter (Baseline)",
            "carrier": "UPS / USPS",
            "service": "Walk-in Retail Counter Rate",
            "cost": retail_cost,
            "transit_days": "3-6",
            "is_marketplace_default": False,
            "source": "retail_baseline",
            "notes": "Un-discounted retail counter price (avoid).",
        }
    )

    eligible_quotes = [q for q in quotes if q.get("eligible", True)]
    eligible_quotes.sort(key=lambda q: q["cost"])
    best = eligible_quotes[0]
    for q in quotes:
        q["is_recommended"] = q is best

    mp_cost = mp_default["cost"] if (mp_default and mp_default.get("eligible", True)) else None
    savings_vs_mp = round(mp_cost - best["cost"], 2) if mp_cost is not None else 0.0
    used_mp_default = bool(best["is_marketplace_default"])

    if declared_value >= 300.0:
        ins_cost = round(max(1.85, (declared_value / 100.0) * 0.85), 2)
        warnings.append(
            f"High-value gear (${declared_value:.0f}): optional 3rd-party instrument transit insurance via "
            f"Shipsurance adds ~${ins_cost:.2f} (recommended over carrier declared value)."
        )

    return {
        "origin_zip": origin_zip,
        "dest_zip": dest_zip,
        "zone": zone,
        "marketplace_id": marketplace_id,
        "package_metrics": m,
        "recommended": best,
        "marketplace_default": mp_default,
        "used_marketplace_default": used_mp_default,
        "savings_vs_marketplace_default": savings_vs_mp,
        "savings_vs_retail": round(retail_cost - best["cost"], 2),
        "warnings": warnings,
        "quotes": sorted(quotes, key=lambda q: (not q.get("eligible", True), q["cost"])),
    }


def _estimate_marketplace_default_quote(
    marketplace_id: str,
    weight_lbs: float,
    ups_lbs: int,
    usps_lbs: int,
    zone: int,
    metrics: Dict[str, Any],
    ups_commercial_baseline: float,
    usps_commercial_baseline: float,
) -> Optional[Dict[str, Any]]:
    if marketplace_id == "offerup":
        return {
            "provider": "OfferUp Default",
            "carrier": "Local Pickup",
            "service": "In-Person Cash Meetup Only",
            "cost": 0.0,
            "transit_days": "0",
            "is_marketplace_default": True,
            "eligible": True,
            "source": "marketplace_default",
            "notes": "OfferUp discontinued shipping; local pickup only.",
        }

    if marketplace_id == "poshmark":
        if weight_lbs > 10.0:
            return {
                "provider": "Poshmark Default Label",
                "carrier": "USPS",
                "service": "Poshmark Priority (Max 10 lbs EXCEEDED)",
                "cost": 999.99,
                "transit_days": "N/A",
                "is_marketplace_default": True,
                "eligible": False,
                "source": "marketplace_default",
                "notes": f"Ineligible: {weight_lbs:.1f} lbs exceeds Poshmark 10 lb max limit.",
            }
        if weight_lbs <= 5.0:
            # Poshmark flat $7.97 / $6.49 up to 5 lbs
            return {
                "provider": "Poshmark Default Label",
                "carrier": "USPS",
                "service": "Poshmark Flat Priority (<= 5 lbs)",
                "cost": 7.97,
                "transit_days": "2-4",
                "is_marketplace_default": True,
                "eligible": True,
                "source": "marketplace_default",
                "notes": "Flat label up to 5 lbs (can beat commercial rates on 3-5 lb Zone 7-8 packages!).",
            }
        upgrade = 4.50 * (math.ceil(weight_lbs) - 5)
        return {
            "provider": "Poshmark Default Label",
            "carrier": "USPS",
            "service": f"Poshmark Priority + {math.ceil(weight_lbs)} lb Overweight Upgrade",
            "cost": round(7.97 + upgrade, 2),
            "transit_days": "2-4",
            "is_marketplace_default": True,
            "eligible": True,
            "source": "marketplace_default",
            "notes": "Steep seller-paid overweight surcharges above 5 lbs.",
        }

    if marketplace_id == "reverb":
        # Reverb negotiated UPS/FedEx is strong, typically ~4-10% above Pirate Ship commercial
        cost = round(ups_commercial_baseline * 1.07 + 1.25, 2)
        return {
            "provider": "Reverb Shipping (Default)",
            "carrier": "UPS",
            "service": "Reverb Negotiated Ground",
            "cost": cost,
            "transit_days": f"{max(1, zone - 2)}-{max(2, zone - 1)}",
            "is_marketplace_default": True,
            "eligible": True,
            "source": "marketplace_default",
            "notes": "Reverb integrated label (usually slightly higher than Pirate Ship; includes Reverb Safe Shipping option).",
        }

    if marketplace_id == "ebay":
        base = min(ups_commercial_baseline, usps_commercial_baseline)
        cost = round(base * 1.09 + 0.90, 2)
        return {
            "provider": "eBay Labels (Default)",
            "carrier": "USPS / UPS",
            "service": "eBay Standard Discounted Label",
            "cost": cost,
            "transit_days": "2-5",
            "is_marketplace_default": True,
            "eligible": True,
            "source": "marketplace_default",
            "notes": "eBay standard negotiated discount; independent Pirate Ship/Shippo typically beats it.",
        }

    if marketplace_id == "etsy":
        base = min(ups_commercial_baseline, usps_commercial_baseline)
        cost = round(base * 1.11 + 1.10, 2)
        return {
            "provider": "Etsy Labels (Default)",
            "carrier": "USPS / FedEx",
            "service": "Etsy Integrated Shipping Label",
            "cost": cost,
            "transit_days": "2-5",
            "is_marketplace_default": True,
            "eligible": True,
            "source": "marketplace_default",
            "notes": "Etsy commercial label rate.",
        }

    if marketplace_id == "mercari":
        # Mercari uses weight-bracketed prepaid labels that penalize DIM weight heavily
        cost = round(min(ups_commercial_baseline, usps_commercial_baseline) * 1.16 + 2.00, 2)
        return {
            "provider": "Mercari Prepaid (Default)",
            "carrier": "UPS / USPS",
            "service": "Mercari Bracketed Prepaid Label",
            "cost": cost,
            "transit_days": "3-6",
            "is_marketplace_default": True,
            "eligible": True,
            "source": "marketplace_default",
            "notes": "Mercari prepaid label (also increases the 10% selling fee base if buyer-paid).",
        }

    if marketplace_id == "depop":
        if weight_lbs > 10.0:
            return {
                "provider": "Depop Shipping (Default)",
                "carrier": "USPS",
                "service": "Depop Shipping (Max 10 lbs — Use Own Label)",
                "cost": round(ups_commercial_baseline * 1.18, 2),
                "transit_days": "3-6",
                "is_marketplace_default": True,
                "eligible": False,
                "source": "marketplace_default",
                "notes": "Depop prepaid USPS labels cap at 10 lbs; heavy amps/guitars require your own commercial label.",
            }
        cost = round(min(usps_commercial_baseline * 1.15 + 1.50, 18.99), 2)
        return {
            "provider": "Depop Shipping (Default)",
            "carrier": "USPS",
            "service": "Depop USPS Ground Advantage Label",
            "cost": cost,
            "transit_days": "2-5",
            "is_marketplace_default": True,
            "eligible": True,
            "source": "marketplace_default",
            "notes": "Depop prepaid USPS label (using your own cheaper Pirate Ship/Shippo label saves margin).",
        }

    # Sweetwater / Facebook / Bonanza default
    cost = round(min(ups_commercial_baseline, usps_commercial_baseline) * 1.14 + 1.50, 2)
    return {
        "provider": f"{marketplace_id.title()} Default Label",
        "carrier": "USPS / UPS",
        "service": f"{marketplace_id.title()} Standard Label",
        "cost": cost,
        "transit_days": "3-6",
        "is_marketplace_default": True,
        "eligible": True,
        "source": "marketplace_default",
        "notes": "Standard marketplace shipping option.",
    }
