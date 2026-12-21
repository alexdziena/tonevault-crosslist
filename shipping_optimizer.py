"""Independent multi-carrier shipping rate optimizer for musical equipment.

Compares third-party commercial shipping platforms (Pirate Ship, Shippo, EasyPost)
against marketplace default labels and retail counter rates, accounting for
dimensional weight (DIM), 48-inch length surcharges, and US postal zones.
"""

from __future__ import annotations

import json
import math
import os
import re
import urllib.parse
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


def _positive_optional_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num <= 0.0:
        return None
    return num


def resolve_item_boxed_dimensions(item: Dict[str, Any]) -> Dict[str, Any]:
    """Return effective boxed dimensions for an item.

    Explicit user-entered boxed dimensions (boxed_weight_lbs / boxed_length_in /
    boxed_width_in / boxed_height_in) are ALWAYS preserved as-is without adding
    +10% or +2 lbs. The automatic +10% (rounded up) and +2 lbs rule is ONLY
    applied to unboxed inventory dimensions when no explicit boxed value is set.
    """
    auto_boxed = compute_boxed_dimensions(
        float(item.get("weight_lbs") or 10.0),
        float(item.get("length_in") or 12.0),
        float(item.get("width_in") or 12.0),
        float(item.get("height_in") or 6.0),
    )
    custom_w = _positive_optional_float(item.get("boxed_weight_lbs"))
    custom_l = _positive_optional_float(item.get("boxed_length_in"))
    custom_wi = _positive_optional_float(item.get("boxed_width_in"))
    custom_h = _positive_optional_float(item.get("boxed_height_in"))
    is_custom = any(v is not None for v in (custom_w, custom_l, custom_wi, custom_h))
    return {
        "weight_lbs": round(custom_w, 2) if custom_w is not None else auto_boxed["weight_lbs"],
        "length_in": round(custom_l, 2) if custom_l is not None else auto_boxed["length_in"],
        "width_in": round(custom_wi, 2) if custom_wi is not None else auto_boxed["width_in"],
        "height_in": round(custom_h, 2) if custom_h is not None else auto_boxed["height_in"],
        "is_custom_boxed": is_custom,
    }


def build_carrier_tracking_url(carrier: Optional[str], tracking_number: Optional[str]) -> str:
    """Build a canonical HTTPS carrier tracking URL for a real carrier tracking number.

    Returns an empty string for blank inputs or unpaid local REF-LOCAL-... references.
    Supports USPS, UPS, FedEx, DHL, OnTrac/LaserShip, and Canada Post, with automatic
    format detection for 1Z... (UPS) and IMpb/international US (USPS) tracking IDs,
    falling back to Parcelsapp universal tracking for other real carriers.
    """
    cleaned = re.sub(r"\s+", "", str(tracking_number or ""))
    if not cleaned:
        return ""
    upper = cleaned.upper()
    if upper.startswith("REF-LOCAL-"):
        return ""

    q = urllib.parse.quote(cleaned, safe="")
    c = str(carrier or "").strip().lower()

    # Unambiguous tracking number formats first (overrides generic/combined carrier strings like "Pirate Ship" or "USPS / UPS")
    if re.fullmatch(r"1Z[A-Z0-9]{16}", upper):
        return f"https://www.ups.com/track?tracknum={q}"
    if re.fullmatch(r"[A-Z]{2}\d{9}US", upper):
        return f"https://tools.usps.com/go/TrackConfirmAction?tLabels={q}"

    # Explicit carrier match
    if "fedex" in c or "fed ex" in c:
        return f"https://www.fedex.com/fedextrack/?trknbr={q}"
    if "dhl" in c:
        return f"https://www.dhl.com/us-en/home/tracking.html?tracking-id={q}"
    if "ontrac" in c or "lasership" in c:
        return f"https://www.ontrac.com/tracking/?number={q}"
    if "canada" in c:
        return f"https://www.canadapost-postescanada.ca/track-reperage/en#/search?searchFor={q}"

    has_usps = ("usps" in c) or ("postal" in c) or ("stamps" in c)
    has_ups = bool(re.search(r"(?:^|[^a-z])ups", c))
    if has_usps and not has_ups:
        return f"https://tools.usps.com/go/TrackConfirmAction?tLabels={q}"
    if has_ups and not has_usps:
        return f"https://www.ups.com/track?tracknum={q}"

    # Numeric format auto-detection for "Other", "Pirate Ship", or combined carrier names
    if re.fullmatch(r"(?:420\d{5})?9[2-5]\d{18,22}", upper):
        return f"https://tools.usps.com/go/TrackConfirmAction?tLabels={q}"

    return f"https://parcelsapp.com/en/tracking/{q}"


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


# Representative US 3-digit ZIP prefix (lat, lon) centroids covering all 50 states, DC & PR.
# Used with Haversine distance and official USPS domestic zone mile bands.
_ZIP3_RANGES_LATLON: List[tuple[int, int, float, float]] = [
    (6, 9, 18.47, -66.11),      # PR / VI
    (10, 27, 42.36, -71.06),    # MA
    (28, 29, 41.82, -71.41),    # RI
    (30, 38, 43.00, -71.45),    # NH
    (39, 49, 44.31, -69.78),    # ME
    (50, 59, 44.26, -72.58),    # VT
    (60, 69, 41.76, -72.68),    # CT
    (70, 89, 40.74, -74.17),    # NJ
    (100, 119, 40.71, -74.00),  # NYC / Long Island
    (120, 149, 42.89, -76.15),  # Upstate NY
    (150, 169, 40.44, -79.99),  # Western PA (Pittsburgh)
    (170, 196, 40.00, -75.16),  # Eastern/Central PA (Philadelphia)
    (197, 199, 39.74, -75.55),  # DE
    (200, 205, 38.90, -77.04),  # DC
    (206, 219, 39.29, -76.61),  # MD
    (220, 246, 37.54, -77.44),  # VA
    (247, 268, 38.35, -81.63),  # WV
    (270, 289, 35.78, -78.64),  # NC
    (290, 299, 34.00, -81.03),  # SC
    (300, 319, 33.75, -84.39),  # GA
    (320, 329, 30.33, -81.66),  # N FL
    (330, 349, 25.76, -80.19),  # S/Central FL
    (350, 369, 33.52, -86.81),  # AL
    (370, 385, 36.16, -86.78),  # TN
    (386, 397, 32.30, -90.18),  # MS
    (398, 399, 33.75, -84.39),  # GA overflow
    (400, 427, 38.25, -85.76),  # KY
    (430, 459, 39.96, -82.99),  # OH
    (460, 479, 39.77, -86.16),  # IN
    (480, 499, 42.33, -83.05),  # MI
    (500, 528, 41.59, -93.62),  # IA
    (530, 549, 43.04, -87.91),  # WI
    (550, 567, 44.98, -93.27),  # MN
    (570, 577, 43.55, -96.73),  # SD
    (580, 588, 46.88, -96.79),  # ND
    (590, 599, 46.60, -112.03), # MT
    (600, 629, 41.88, -87.63),  # IL
    (630, 658, 38.63, -90.20),  # MO
    (660, 679, 39.05, -95.68),  # KS
    (680, 693, 41.26, -95.93),  # NE
    (700, 714, 29.95, -90.07),  # LA
    (716, 729, 34.75, -92.29),  # AR
    (730, 749, 35.47, -97.52),  # OK
    (750, 769, 32.78, -96.80),  # N TX (Dallas)
    (770, 779, 29.76, -95.37),  # SE TX (Houston)
    (780, 789, 30.27, -97.74),  # Central/S TX (Austin/SA)
    (790, 799, 31.76, -106.49), # W TX (El Paso/Lubbock)
    (800, 816, 39.74, -104.99), # CO
    (820, 831, 41.14, -104.82), # WY
    (832, 838, 43.62, -116.21), # ID
    (840, 847, 40.76, -111.89), # UT
    (850, 865, 33.45, -112.07), # AZ
    (870, 884, 35.08, -106.65), # NM
    (885, 885, 31.76, -106.49), # El Paso TX
    (889, 898, 36.17, -115.14), # NV
    (900, 935, 34.05, -118.24), # Southern CA (LA)
    (936, 961, 37.77, -122.42), # Northern CA (SF/Sac)
    (967, 968, 21.31, -157.86), # HI
    (970, 979, 45.52, -122.68), # OR
    (980, 994, 47.61, -122.33), # WA
    (995, 999, 61.22, -149.90), # AK
]


def _zip3_to_latlon(zip_code: str) -> Optional[tuple[float, float]]:
    digits = "".join(ch for ch in str(zip_code or "") if ch.isdigit())
    if len(digits) < 3:
        return None
    z3 = int(digits[:3])
    for lo, hi, lat, lon in _ZIP3_RANGES_LATLON:
        if lo <= z3 <= hi:
            return (lat, lon)
    return None


def _haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r_miles = 3958.7613
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r_miles * math.asin(min(1.0, math.sqrt(a)))


def estimate_usps_zone(origin_zip: str, dest_zip: str) -> int:
    """Estimate domestic US shipping zone (1-8) using 3-digit ZIP geographic coordinates & official USPS distance bands."""
    c1 = _zip3_to_latlon(origin_zip)
    c2 = _zip3_to_latlon(dest_zip)
    if not c1 or not c2:
        return 5
    miles = _haversine_miles(c1[0], c1[1], c2[0], c2[1])
    if miles <= 50.0:
        return 1
    if miles <= 150.0:
        return 2
    if miles <= 300.0:
        return 3
    if miles <= 600.0:
        return 4
    if miles <= 1000.0:
        return 5
    if miles <= 1400.0:
        return 6
    if miles <= 1800.0:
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
    easypost_api_key: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Query EasyPost live API when an API key is configured in Settings or EASYPOST_API_KEY."""
    api_key = str(easypost_api_key or os.environ.get("EASYPOST_API_KEY", "")).strip()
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
        from marketplace_auth import _get_ssl_context

        token = base64.b64encode(f"{api_key}:".encode()).decode()
        req = urllib.request.Request(
            "https://api.easypost.com/v2/shipments",
            data=json.dumps(payload).encode(),
            headers={"Authorization": f"Basic {token}", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5.0, context=_get_ssl_context()) as resp:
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
                    "is_verified_live": True,
                    "quote_type": "live_carrier_api",
                    "source": "live_api",
                    "notes": "Live carrier quote returned by EasyPost API.",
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
    easypost_api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Compare live EasyPost carrier quotes (when configured) or honest offline commercial estimates vs marketplace defaults."""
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

    # 1. Independent estimate: Pirate Ship USPS Ground Advantage (available <= 70 lbs & <= 130" L+G)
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
                "provider": "Pirate Ship (Estimated)",
                "carrier": "USPS",
                "service": "USPS Ground Advantage Commercial",
                "cost": round(usps_base, 2),
                "transit_days": f"{min(6, 2 + zone // 2)}-{min(7, 3 + zone // 2)}",
                "is_marketplace_default": False,
                "is_verified_live": False,
                "quote_type": "offline_estimate",
                "source": "offline_rate_estimate",
                "notes": f"Offline Commercial Plus estimate (Zone {zone}, USPS billable {usps_lbs} lb). Verify exact rate on Pirate Ship.",
            }
        )

    # 2. Independent estimate: Pirate Ship UPS Ground Commercial / Ground Saver
    ups_ground_cost = 9.25 + (ups_lbs * (0.46 + 0.072 * zone))
    if m["oversized_48in"]:
        ups_ground_cost += 18.50
    if m["oversize_130_girth"]:
        ups_ground_cost += 52.00
    quotes.append(
        {
            "provider": "Pirate Ship (Estimated)",
            "carrier": "UPS",
            "service": "UPS Ground Commercial",
            "cost": round(ups_ground_cost, 2),
            "transit_days": f"{max(1, zone - 2)}-{max(2, zone - 1)}",
            "is_marketplace_default": False,
            "is_verified_live": False,
            "quote_type": "offline_estimate",
            "source": "offline_rate_estimate",
            "notes": f"Offline UPS Commercial estimate (Zone {zone}, UPS DIM {ups_lbs} lb). Verify exact rate on Pirate Ship.",
        }
    )

    if ups_lbs <= 15 and not m["oversized_48in"]:
        ups_saver = max(7.40, ups_ground_cost * 0.87)
        quotes.append(
            {
                "provider": "Pirate Ship (Estimated)",
                "carrier": "UPS",
                "service": "UPS Ground Saver",
                "cost": round(ups_saver, 2),
                "transit_days": f"{max(2, zone - 1)}-{zone + 1}",
                "is_marketplace_default": False,
                "is_verified_live": False,
                "quote_type": "offline_estimate",
                "source": "offline_rate_estimate",
                "notes": "Offline economy UPS estimate for compact parcels.",
            }
        )

    # 3. Independent estimate: Shippo FedEx Home Delivery / Ground
    fedex_cost = 9.80 + (ups_lbs * (0.45 + 0.076 * zone))
    if m["oversized_48in"]:
        fedex_cost += 19.25
    if m["oversize_130_girth"]:
        fedex_cost += 54.00
    quotes.append(
        {
            "provider": "Shippo (Estimated)",
            "carrier": "FedEx",
            "service": "FedEx Home Delivery",
            "cost": round(fedex_cost, 2),
            "transit_days": f"{max(1, zone - 2)}-{max(3, zone - 1)}",
            "is_marketplace_default": False,
            "is_verified_live": False,
            "quote_type": "offline_estimate",
            "source": "offline_rate_estimate",
            "notes": f"Offline FedEx Commercial estimate (Zone {zone}, DIM {ups_lbs} lb).",
        }
    )

    # 4. Live EasyPost Carrier Quotes (when API key is configured in Settings or env)
    live_quotes = _optional_live_easypost_quotes(
        weight_lbs, length_in, width_in, height_in, origin_zip, dest_zip, easypost_api_key=easypost_api_key
    )
    if live_quotes:
        quotes.extend(live_quotes)
    else:
        easypost_ups = round(ups_ground_cost * 1.02 + 0.05, 2)
        quotes.append(
            {
                "provider": "EasyPost (Estimated)",
                "carrier": "UPS",
                "service": "UPS Ground (EasyPost Commercial)",
                "cost": easypost_ups,
                "transit_days": f"{max(1, zone - 2)}-{max(2, zone - 1)}",
                "is_marketplace_default": False,
                "is_verified_live": False,
                "quote_type": "offline_estimate",
                "source": "offline_rate_estimate",
                "notes": "Offline estimate (+$0.05 EasyPost fee). Add an EasyPost API Key in Settings for live carrier quotes.",
            }
        )

    # 5. Marketplace Default Shipping Option (for comparison)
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
        mp_default.setdefault("is_verified_live", False)
        mp_default.setdefault("quote_type", "offline_estimate")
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
            "is_verified_live": False,
            "quote_type": "offline_estimate",
            "source": "retail_baseline",
            "notes": "Un-discounted retail counter estimate (avoid).",
        }
    )

    eligible_quotes = [q for q in quotes if q.get("eligible", True)]
    # Prefer live EasyPost quotes when present; otherwise sort by estimated cost
    eligible_quotes.sort(key=lambda q: (not bool(live_quotes and q.get("is_verified_live")), q["cost"]))
    best = eligible_quotes[0]
    for q in quotes:
        q["is_recommended"] = q is best

    mp_cost = mp_default["cost"] if (mp_default and mp_default.get("eligible", True)) else None
    savings_vs_mp = round(mp_cost - best["cost"], 2) if mp_cost is not None else 0.0
    used_mp_default = bool(best["is_marketplace_default"])

    if declared_value >= 300.0:
        ins_cost = round(max(1.85, (declared_value / 100.0) * 0.85), 2)
        warnings.append(
            f"High-value item (${declared_value:.0f}): optional 3rd-party transit insurance via "
            f"Shipsurance adds ~${ins_cost:.2f} (often cheaper than carrier declared value)."
        )

    return {
        "origin_zip": origin_zip,
        "dest_zip": dest_zip,
        "weight_lbs": round(float(weight_lbs), 2),
        "length_in": round(float(length_in), 2),
        "width_in": round(float(width_in), 2),
        "height_in": round(float(height_in), 2),
        "zone": zone,
        "marketplace_id": marketplace_id,
        "has_live_rates": bool(live_quotes),
        "buy_label_url": "https://ship.pirateship.com/",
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
