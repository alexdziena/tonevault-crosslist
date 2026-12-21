"""Fulfillment material generators: PDF 1.4 shipping labels, inserts, receipts, and MIME emails."""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import os
import smtplib
import textwrap
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from shipping_optimizer import build_carrier_tracking_url


MATERIALS_DIR = Path(
    os.environ.get("CROSSLIST_MATERIALS_DIR") or (Path(__file__).resolve().parent / "generated_materials")
)


def _pdf_escape(text: str) -> str:
    safe = (
        str(text)
        .encode("latin-1", "replace")
        .decode("latin-1")
        .replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
    )
    return safe


class SimplePDFBuilder:
    """Minimal pure-Python PDF 1.4 writer with vector graphics, barcodes, and Type1 Helvetica."""

    def __init__(self, width: int = 612, height: int = 792):
        self.width = width
        self.height = height
        self.cmds: List[str] = []

    def rect(self, x: float, y: float, w: float, h: float, fill_rgb: Optional[Tuple[float, float, float]] = None,
             stroke_rgb: Optional[Tuple[float, float, float]] = None, line_width: float = 1.0) -> None:
        self.cmds.append("q")
        if line_width != 1.0:
            self.cmds.append(f"{line_width:.2f} w")
        if fill_rgb is not None:
            self.cmds.append(f"{fill_rgb[0]:.3f} {fill_rgb[1]:.3f} {fill_rgb[2]:.3f} rg")
        if stroke_rgb is not None:
            self.cmds.append(f"{stroke_rgb[0]:.3f} {stroke_rgb[1]:.3f} {stroke_rgb[2]:.3f} RG")
        self.cmds.append(f"{x:.2f} {y:.2f} {w:.2f} {h:.2f} re")
        if fill_rgb is not None and stroke_rgb is not None:
            self.cmds.append("B")
        elif fill_rgb is not None:
            self.cmds.append("f")
        else:
            self.cmds.append("S")
        self.cmds.append("Q")

    def line(self, x1: float, y1: float, x2: float, y2: float, width: float = 0.8,
             rgb: Tuple[float, float, float] = (0.15, 0.15, 0.18)) -> None:
        self.cmds.append(
            f"q {width:.2f} w {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} RG {x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S Q"
        )

    def text(self, x: float, y: float, content: str, size: int = 10, bold: bool = False,
             rgb: Tuple[float, float, float] = (0.08, 0.09, 0.11)) -> None:
        font = "/F2" if bold else "/F1"
        self.cmds.append(
            f"BT {font} {size} Tf {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} rg 1 0 0 1 {x:.2f} {y:.2f} Tm ({_pdf_escape(content)}) Tj ET"
        )

    def wrapped_text(self, x: float, y: float, content: str, max_chars: int = 76, line_height: int = 14,
                     size: int = 10, bold: bool = False, rgb: Tuple[float, float, float] = (0.15, 0.16, 0.18)) -> float:
        lines: List[str] = []
        for para in str(content).splitlines():
            lines.extend(textwrap.wrap(para, width=max_chars) or [""])
        cur_y = y
        for ln in lines:
            self.text(x, cur_y, ln, size=size, bold=bold, rgb=rgb)
            cur_y -= line_height
        return cur_y

    def barcode(self, x: float, y: float, w: float, h: float, code_value: str) -> None:
        """Render a crisp high-contrast deterministic bar pattern for the tracking number."""
        bits = "".join(f"{ord(c):08b}" for c in code_value)
        digest = hashlib.sha256(code_value.encode()).hexdigest()
        pattern = "1010" + bits + "".join(f"{int(ch, 16):04b}" for ch in digest[:16]) + "1010"
        bar_unit = w / max(1, len(pattern))
        cur_x = x
        self.cmds.append("q 0 0 0 rg")
        for bit in pattern:
            if bit == "1":
                self.cmds.append(f"{cur_x:.2f} {y:.2f} {max(0.8, bar_unit):.2f} {h:.2f} re f")
            cur_x += bar_unit
        self.cmds.append("Q")

    def build(self) -> bytes:
        stream_bytes = "\n".join(self.cmds).encode("latin-1", "replace")
        objs = [
            b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
            b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
            (
                f"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {self.width} {self.height}] "
                f"/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>\nendobj\n"
            ).encode("ascii"),
            b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
            b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>\nendobj\n",
            (
                f"6 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
                + stream_bytes
                + b"\nendstream\nendobj\n"
            ),
        ]
        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0]
        for obj in objs:
            offsets.append(len(out))
            out.extend(obj)
        xref_pos = len(out)
        out.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
        out.extend(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
        out.extend(
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
        )
        return bytes(out)


def _category_care_tips(category: str) -> str:
    tips = {
        "Electric Guitars": (
            "Climate Acclimation: If shipped through cold or hot weather, let the case sit sealed indoors for "
            "12-24 hours before opening to prevent finish checking. Tuning stability settles within 24 hours."
        ),
        "Acoustic Guitars": (
            "Humidity & Acclimation: Keep box/case sealed for 24 hours to acclimate gradually. Maintain 45-55% "
            "relative humidity for solid-wood acoustic tops."
        ),
        "Basses": (
            "Neck & Setup Note: Allow 12-24 hours of indoor acclimation before adjusting truss rod or string tension."
        ),
        "Amplifiers": (
            "Tube & Speaker Check: Before powering on, verify all vacuum tubes are firmly seated in their sockets "
            "and confirm speaker impedance load is properly connected."
        ),
        "Effects Pedals": (
            "Power Polarity Warning: Verify voltage (9V/12V/18V) and center-negative polarity before connecting power."
        ),
        "Synths & Keyboards": (
            "Power & Firmware: Allow cold hardware to reach room temperature to avoid internal condensation before powering on."
        ),
    }
    return tips.get(
        category,
        "Inspection Note: Please inspect your item carefully upon arrival and contact us right away if any transit damage occurred.",
    )


def _safe_user_subdir(user_id: str) -> str:
    import re
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(user_id or "default-owner"))[:80] or "default-owner"


def generate_order_materials(order: Dict[str, Any], item: Dict[str, Any], marketplace_name: str,
                             base_dir: Optional[Path] = None) -> Dict[str, str]:
    """Generate label.pdf, insert.pdf, receipt.pdf, and receipt.eml for a completed order."""
    from auth import DEFAULT_USER_ID, get_active_user_id

    root = base_dir or MATERIALS_DIR
    uid = get_active_user_id(order.get("user_id"))
    if uid and uid != DEFAULT_USER_ID:
        order_dir = root / _safe_user_subdir(uid) / order["order_number"]
    else:
        order_dir = root / order["order_number"]
    order_dir.mkdir(parents=True, exist_ok=True)

    date_str = dt.datetime.fromtimestamp(order["created_at"]).strftime("%Y-%m-%d %H:%M")

    # 1. 4x6" Reference Shipping Label PDF (288 x 432 pt) — clearly marked NOT VALID POSTAGE
    is_real_tracking = bool(order.get("tracking_is_real"))
    label_pdf = SimplePDFBuilder(width=288, height=432)
    label_pdf.rect(10, 10, 268, 412, stroke_rgb=(0.1, 0.1, 0.1), line_width=1.4)
    label_pdf.rect(10, 356, 268, 66, fill_rgb=(0.07, 0.07, 0.07))
    label_pdf.text(20, 405, "REFERENCE LABEL - NOT VALID POSTAGE", size=9, bold=True, rgb=(0.98, 0.72, 0.25))
    label_pdf.text(20, 386, f"{order['shipping_carrier'].upper()} - {order['shipping_service'][:28]}",
                   size=10, bold=True, rgb=(1, 1, 1))
    label_pdf.text(20, 368, f"Via {order['shipping_provider']} | Wt: {item['weight_lbs']:.1f} lb | "
                            f"{item['length_in']:.0f}x{item['width_in']:.0f}x{item['height_in']:.0f}\"",
                   size=8, rgb=(0.24, 0.81, 0.56))

    label_pdf.text(20, 340, "SHIP FROM:", size=7, bold=True, rgb=(0.35, 0.35, 0.40))
    label_pdf.text(20, 327, item.get("seller_name", "SellEverything Seller"), size=9, bold=True)
    label_pdf.text(20, 315, f"Origin ZIP {item.get('origin_zip', '37203')}", size=9)
    label_pdf.line(16, 303, 272, 303, width=0.8)

    label_pdf.text(20, 286, "SHIP TO:", size=8, bold=True, rgb=(0.35, 0.35, 0.40))
    label_pdf.text(20, 268, order["buyer_name"], size=12, bold=True)
    label_pdf.text(20, 252, order["ship_street"], size=10)
    label_pdf.text(20, 236, f"{order['ship_city']}, {order['ship_state']} {order['ship_zip']}", size=11, bold=True)
    label_pdf.line(16, 220, 272, 220, width=1.2)

    ext_ord = str(order.get("external_order_id") or "").strip()
    ord_hdr = f"ORDER #: {order['order_number']}" + (f" ({ext_ord})" if ext_ord else "")
    label_pdf.text(20, 204, ord_hdr[:42], size=9, bold=True)
    label_pdf.text(20, 190, f"SKU: {item['sku']}  |  CHANNEL: {marketplace_name}", size=8)
    label_pdf.text(20, 176, f"ITEM: {item['title'][:38]}", size=8)

    label_pdf.rect(18, 52, 252, 108, stroke_rgb=(0.15, 0.15, 0.15), line_width=0.9)
    trk_heading = "CARRIER TRACKING #" if is_real_tracking else "REFERENCE # (NOT PAID POSTAGE)"
    label_pdf.text(26, 144, trk_heading, size=8, bold=True)
    label_pdf.barcode(26, 76, 236, 58, order["tracking_number"])
    label_pdf.text(32, 60, order["tracking_number"], size=10, bold=True)
    label_pdf.text(20, 32, "Buy official postage on marketplace or carrier before shipping.", size=7, bold=True, rgb=(0.65, 0.18, 0.18))
    label_pdf.text(20, 20, f"Printed {date_str} | Est. Rate: ${order['shipping_cost']:.2f}", size=7)

    label_path = order_dir / "shipping_label.pdf"
    label_path.write_bytes(label_pdf.build())

    # 2. Packing / Shipping Insert PDF (Letter 612 x 792)
    insert_pdf = SimplePDFBuilder(width=612, height=792)
    insert_pdf.rect(36, 680, 540, 76, fill_rgb=(0.07, 0.07, 0.07))
    insert_pdf.text(56, 724, item.get("seller_name", "SellEverything Seller"), size=20, bold=True, rgb=(1, 1, 1))
    insert_pdf.text(56, 700, f"Thank you for your purchase via {marketplace_name}!", size=11, rgb=(0.24, 0.81, 0.56))

    insert_pdf.text(40, 646, "PACKING SLIP & ITEM CARE INSERT", size=14, bold=True)
    insert_pdf.line(40, 636, 572, 636, width=1.2)
    insert_pdf.text(40, 612, f"Order Number: {order['order_number']}", size=11, bold=True)
    insert_pdf.text(330, 612, f"Date: {date_str}", size=11)
    insert_pdf.text(40, 592, f"Buyer: {order['buyer_name']}", size=11)
    insert_pdf.text(330, 592, f"Tracking: {order['tracking_number']}", size=10)

    insert_pdf.rect(40, 446, 532, 126, fill_rgb=(0.96, 0.97, 0.99), stroke_rgb=(0.80, 0.83, 0.90))
    insert_pdf.text(56, 548, "ITEM INCLUDED IN THIS SHIPMENT", size=10, bold=True, rgb=(0.12, 0.45, 0.31))
    insert_pdf.text(56, 526, item["title"][:68], size=12, bold=True)
    insert_pdf.text(56, 504, f"Brand / Model: {item['brand']} {item['model']} ({item['year'] or 'Used'})", size=10)
    insert_pdf.text(56, 486, f"Condition: {item['condition']}   |   Finish: {item['finish_color'] or 'Standard'}", size=10)
    insert_pdf.text(56, 468, f"Serial Number: {item['serial_number'] or 'N/A'}   |   SKU: {item['sku']}", size=10)

    insert_pdf.rect(40, 290, 532, 134, fill_rgb=(0.98, 0.96, 0.92), stroke_rgb=(0.86, 0.78, 0.62))
    insert_pdf.text(56, 400, "UNBOXING CHECKLIST & CARE NOTES", size=11, bold=True, rgb=(0.45, 0.28, 0.08))
    insert_pdf.wrapped_text(56, 376, _category_care_tips(item["category"]), max_chars=74, line_height=16, size=10)
    insert_pdf.text(56, 310, "Inspected Prior to Dispatch: Condition, accessories, serial & protective packaging verified.",
                    size=9, bold=True, rgb=(0.30, 0.30, 0.32))

    insert_pdf.text(40, 240, f"Questions or support? Reply to {item.get('seller_email', 'orders@selleverything.local')}",
                    size=10)
    insert_pdf.text(40, 220, "Keep this packing slip alongside your serial number for warranty or insurance records.",
                    size=9, rgb=(0.40, 0.42, 0.45))

    insert_path = order_dir / "shipping_insert.pdf"
    insert_path.write_bytes(insert_pdf.build())

    # 3. Itemized Buyer Sales Receipt PDF (Letter 612 x 792) — buyer-facing only (never leaks seller fees/net payout)
    receipt_pdf = SimplePDFBuilder(width=612, height=792)
    receipt_pdf.rect(36, 690, 540, 66, fill_rgb=(0.07, 0.07, 0.07))
    receipt_pdf.text(56, 728, "OFFICIAL SALES RECEIPT", size=18, bold=True, rgb=(1, 1, 1))
    receipt_pdf.text(56, 706, f"{item.get('seller_name', 'SellEverything Seller')} | Order {order['order_number']}",
                     size=10, rgb=(0.24, 0.81, 0.56))

    receipt_pdf.text(40, 660, f"Order Date: {date_str}", size=10)
    receipt_pdf.text(320, 660, f"Channel: {marketplace_name}", size=10, bold=True)
    buyer_line = order["buyer_name"] + (f" ({order['buyer_email']})" if order.get("buyer_email") else "")
    receipt_pdf.text(40, 642, f"Buyer: {buyer_line}", size=10)
    ship_parts = [p for p in (order.get("ship_street"), order.get("ship_city"), order.get("ship_state"), order.get("ship_zip")) if str(p or "").strip()]
    receipt_pdf.text(40, 624, f"Ship To: {', '.join(ship_parts) if ship_parts else 'Local Pickup / TBD'}", size=10)
    receipt_pdf.line(40, 608, 572, 608)

    receipt_pdf.text(40, 586, "ITEMIZED CHARGES", size=11, bold=True)
    receipt_pdf.text(40, 562, item["title"][:62], size=10, bold=True)
    receipt_pdf.text(490, 562, f"${order['sale_price']:,.2f}", size=10, bold=True)
    receipt_pdf.text(40, 542, f"Shipping ({order['shipping_carrier']} {order['shipping_service']})", size=10)
    receipt_pdf.text(490, 542, f"${order['buyer_shipping_paid']:,.2f}", size=10)
    receipt_pdf.text(40, 522, "Estimated Marketplace Collected Sales Tax (pass-through)", size=10)
    receipt_pdf.text(490, 522, f"${order['estimated_tax']:,.2f}", size=10)

    total_buyer_paid = order["sale_price"] + order["buyer_shipping_paid"] + order["estimated_tax"]
    receipt_pdf.line(40, 504, 572, 504)
    receipt_pdf.text(40, 484, "TOTAL BUYER PAYMENT", size=11, bold=True)
    receipt_pdf.text(490, 484, f"${total_buyer_paid:,.2f}", size=11, bold=True)

    receipt_pdf.rect(40, 332, 532, 126, fill_rgb=(0.96, 0.96, 0.98), stroke_rgb=(0.82, 0.82, 0.88))
    receipt_pdf.text(56, 434, "ITEM & FULFILLMENT DETAILS", size=11, bold=True, rgb=(0.12, 0.16, 0.22))
    receipt_pdf.text(56, 410, f"Condition: {item.get('condition') or 'Used'} | Category: {item.get('category') or 'General'}", size=10)
    receipt_pdf.text(56, 390, f"SKU: {item['sku']} | Serial Number: {item.get('serial_number') or 'N/A'}", size=10)
    trk_display = order["tracking_number"] if order.get("tracking_is_real") else f"{order['tracking_number']} (Pending carrier scan)"
    receipt_pdf.text(56, 370, f"Tracking / Ref #: {trk_display}", size=10)
    receipt_pdf.text(56, 350, f"Questions? Contact {item.get('seller_email', 'orders@selleverything.local')}", size=9, rgb=(0.35, 0.38, 0.42))

    receipt_path = order_dir / "receipt.pdf"
    receipt_path.write_bytes(receipt_pdf.build())

    # 4. Email Receipt (.eml MIME multipart + optional SMTP delivery) — buyer-facing only
    email_html = render_email_receipt_html(order, item, marketplace_name, date_str)
    raw_trk_url = (
        (str(order.get("tracking_url") or "").strip() or build_carrier_tracking_url(order.get("shipping_carrier"), order.get("tracking_number")))
        if order.get("tracking_is_real")
        else ""
    )
    trk_url = raw_trk_url if raw_trk_url.lower().startswith("https://") else ""
    track_line = f"Track Shipment: {trk_url}\n" if trk_url else ""
    email_text = (
        f"Receipt for Order {order['order_number']} ({marketplace_name})\n"
        f"Date: {date_str}\n"
        f"Buyer: {order['buyer_name']}\n"
        f"Item: {item['title']} (SKU: {item['sku']}, S/N: {item['serial_number'] or 'N/A'})\n"
        f"Item Price: ${order['sale_price']:,.2f}\n"
        f"Shipping ({order['shipping_carrier']} {order['shipping_service']}): ${order['buyer_shipping_paid']:,.2f}\n"
        f"Estimated Tax: ${order['estimated_tax']:,.2f}\n"
        f"Total Paid: ${total_buyer_paid:,.2f}\n"
        f"Tracking Number: {order['tracking_number']}\n"
        f"{track_line}"
    )

    msg = EmailMessage()
    msg["Subject"] = f"Order Receipt {order['order_number']} - {item['title'][:50]}"
    msg["From"] = item.get("seller_email", "orders@selleverything.local")
    msg["To"] = order.get("buyer_email") or ""
    msg.set_content(email_text)
    msg.add_alternative(email_html, subtype="html")

    eml_path = order_dir / "receipt.eml"
    eml_path.write_bytes(msg.as_bytes())

    return {
        "label_pdf_path": str(label_path),
        "insert_pdf_path": str(insert_path),
        "receipt_pdf_path": str(receipt_path),
        "email_eml_path": str(eml_path),
        "email_html": email_html,
    }


def render_email_receipt_html(order: Dict[str, Any], item: Dict[str, Any], marketplace_name: str,
                              date_str: Optional[str] = None) -> str:
    """Render clean HTML for the email receipt (used in .eml and browser preview)."""
    if date_str is None:
        date_str = dt.datetime.fromtimestamp(order["created_at"]).strftime("%Y-%m-%d %H:%M")
    total_paid = order["sale_price"] + order["buyer_shipping_paid"] + order["estimated_tax"]
    ship_parts = [p for p in (order.get("ship_street"), order.get("ship_city"), order.get("ship_state"), order.get("ship_zip")) if str(p or "").strip()]
    ship_display = ", ".join(ship_parts) if ship_parts else "Local Pickup / TBD"
    raw_trk_url = (
        (str(order.get("tracking_url") or "").strip() or build_carrier_tracking_url(order.get("shipping_carrier"), order.get("tracking_number")))
        if order.get("tracking_is_real")
        else ""
    )
    trk_url = raw_trk_url if raw_trk_url.lower().startswith("https://") else ""
    tracking_display_html = (
        f'<a href="{html.escape(trk_url)}" target="_blank" rel="noopener" style="color:#0f766e;font-weight:700;">{html.escape(order["tracking_number"])}</a>'
        if trk_url
        else html.escape(order["tracking_number"])
    )
    return f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:24px;background:#F5F3FA;font-family:Roboto,Arial,sans-serif;color:#1D1B20;">
  <div style="max-width:600px;margin:0 auto;background:#FFFFFF;border-radius:16px;overflow:hidden;border:1px solid #E6E0E9;">
    <div style="background:#121212;color:#FFFFFF;padding:24px 28px;">
      <div style="font-size:12px;letter-spacing:0.8px;text-transform:uppercase;color:#3ECF8E;">{html.escape(marketplace_name)} Order Confirmation</div>
      <h1 style="margin:6px 0 0;font-size:22px;font-weight:600;">Receipt #{html.escape(order['order_number'])}</h1>
    </div>
    <div style="padding:24px 28px;">
      <p style="margin-top:0;">Hi {html.escape(order['buyer_name'])},</p>
      <p>Thank you for purchasing from <strong>{html.escape(item.get('seller_name', 'SellEverything Seller'))}</strong>. Your order has been recorded and packing details are below.</p>
      <div style="background:#F7F2FA;border-radius:12px;padding:16px;margin:18px 0;">
        <div style="font-weight:600;font-size:15px;">{html.escape(item['title'])}</div>
        <div style="font-size:13px;color:#49454F;margin-top:4px;">
          Condition: {html.escape(item['condition'])} &bull; Serial: {html.escape(item['serial_number'] or 'N/A')} &bull; SKU: {html.escape(item['sku'])}
        </div>
      </div>
      <table style="width:100%;border-collapse:collapse;font-size:14px;">
        <tr><td style="padding:6px 0;color:#49454F;">Item Price</td><td style="text-align:right;">${order['sale_price']:,.2f}</td></tr>
        <tr><td style="padding:6px 0;color:#49454F;">Shipping ({html.escape(order['shipping_carrier'])} {html.escape(order['shipping_service'])})</td><td style="text-align:right;">${order['buyer_shipping_paid']:,.2f}</td></tr>
        <tr><td style="padding:6px 0;color:#49454F;">Estimated Sales Tax</td><td style="text-align:right;">${order['estimated_tax']:,.2f}</td></tr>
        <tr style="border-top:1px solid #CAC4D0;font-weight:700;"><td style="padding:10px 0;">Total Paid</td><td style="text-align:right;">${total_paid:,.2f}</td></tr>
      </table>
      <div style="margin-top:18px;padding:14px;border:1px solid #CAC4D0;border-radius:12px;font-size:13px;">
        <strong>Tracking Number:</strong> {tracking_display_html}<br>
        <strong>Ship To:</strong> {html.escape(ship_display)}<br>
        <strong>Order Date:</strong> {html.escape(date_str)}
      </div>
    </div>
  </div>
</body>
</html>"""


def render_printable_html(kind: str, order: Dict[str, Any], item: Dict[str, Any], marketplace_name: str) -> str:
    """Render printable browser HTML for reference label, packing insert, or receipt."""
    date_str = dt.datetime.fromtimestamp(order["created_at"]).strftime("%Y-%m-%d %H:%M")
    if kind == "email":
        return render_email_receipt_html(order, item, marketplace_name, date_str)
    if kind == "label":
        is_real = bool(order.get("tracking_is_real"))
        ext_url = str(order.get("external_order_url") or "").strip()
        official_banner = (
            f'<a class="no-print" href="{html.escape(ext_url)}" target="_blank" rel="noopener" '
            f'style="display:inline-block;margin-bottom:12px;margin-left:8px;padding:8px 16px;background:#10b981;color:#052e16;text-decoration:none;border-radius:6px;font-weight:700;">'
            f'Open Official Order &amp; Buy/Print Postage on {html.escape(marketplace_name)} &rarr;</a>'
            if ext_url.startswith(("http://", "https://"))
            else ""
        )
        trk_label = "CARRIER TRACKING #" if is_real else "REFERENCE # (NOT PAID POSTAGE)"
        bars = "".join(
            f'<span style="display:inline-block;height:56px;width:{2 if int(h,16)%2 else 4}px;background:#111;margin-right:2px;"></span>'
            for h in hashlib.sha256(order["tracking_number"].encode()).hexdigest()[:36]
        )
        return f"""<!DOCTYPE html><html><head><title>Reference Label (Not Postage) {html.escape(order['order_number'])}</title>
<style>body{{font-family:Roboto,Arial,sans-serif;padding:20px;background:#f4f4f6}}.label{{width:4in;min-height:6in;background:#fff;border:2px solid #111;padding:16px;box-sizing:border-box}}@media print{{body{{padding:0;background:#fff}}.no-print{{display:none}}}}</style>
</head><body><button class="no-print" onclick="window.print()" style="margin-bottom:12px;padding:8px 16px;">Print 4x6 Reference Label</button>{official_banner}
<div class="label">
<div style="background:#f59e0b;color:#111;padding:6px 10px;font-weight:800;font-size:11px;text-align:center;letter-spacing:0.5px;">REFERENCE LABEL &mdash; NOT VALID POSTAGE</div>
<div style="background:#111;color:#fff;padding:10px;font-weight:700">{html.escape(order['shipping_carrier'])} - {html.escape(order['shipping_service'])}</div>
<p style="font-size:12px"><strong>FROM:</strong> {html.escape(item.get('seller_name','SellEverything Seller'))}, Origin ZIP {html.escape(item.get('origin_zip','37203'))}</p><hr>
<p style="font-size:16px"><strong>SHIP TO:</strong><br>{html.escape(order['buyer_name'])}<br>{html.escape(order['ship_street'])}<br>{html.escape(order['ship_city'])}, {html.escape(order['ship_state'])} {html.escape(order['ship_zip'])}</p><hr>
<p style="font-size:12px">Order: {html.escape(order['order_number'])} | SKU: {html.escape(item['sku'])} | Wt: {item['weight_lbs']} lbs</p>
<div style="border:1px solid #222;padding:12px;text-align:center;margin-top:14px"><div style="font-size:11px;font-weight:700;margin-bottom:6px">{trk_label}</div>{bars}<div style="font-family:monospace;font-weight:700;margin-top:6px">{html.escape(order['tracking_number'])}</div></div>
<p style="font-size:10px;color:#991b1b;font-weight:700;margin-top:10px;text-align:center;">Buy official postage on {html.escape(marketplace_name)} or Pirate Ship before mailing.</p>
</div></body></html>"""
    if kind == "insert":
        return f"""<!DOCTYPE html><html><head><title>Packing Insert {html.escape(order['order_number'])}</title>
<style>body{{font-family:Roboto,Arial,sans-serif;max-width:720px;margin:24px auto;padding:24px;border:1px solid #ddd}}@media print{{.no-print{{display:none}}}}</style>
</head><body><button class="no-print" onclick="window.print()" style="margin-bottom:12px;padding:8px 16px;">Print Packing Insert</button>
<h1>{html.escape(item.get('seller_name','SellEverything Seller'))}</h1>
<p>Order <strong>{html.escape(order['order_number'])}</strong> via {html.escape(marketplace_name)} &bull; {html.escape(date_str)}</p><hr>
<h2>{html.escape(item['title'])}</h2>
<p>Condition: <strong>{html.escape(item['condition'])}</strong> &bull; Serial #: <strong>{html.escape(item['serial_number'] or 'N/A')}</strong></p>
<div style="background:#fdf6ea;border:1px solid #e0c9a6;padding:16px;border-radius:8px;margin-top:16px">
<strong>Gear Care & Acclimation Note:</strong><br>{html.escape(_category_care_tips(item['category']))}</div></body></html>"""
    # receipt
    return render_email_receipt_html(order, item, marketplace_name, date_str)


def try_send_smtp_email(eml_path: str) -> Dict[str, Any]:
    """Send stored .eml via SMTP if SMTP_HOST is configured and recipient is valid; never crashes callers."""
    host = os.environ.get("SMTP_HOST", "").strip()
    if not host:
        return {
            "sent": False,
            "mode": "eml_saved_locally",
            "message": "SMTP_HOST not configured; MIME email receipt saved to disk and ready for preview/download.",
        }
    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "").strip()
    raw = Path(eml_path).read_bytes()
    from email.parser import BytesParser
    from email.policy import default as email_default_policy
    from email.utils import parseaddr

    parsed = BytesParser(policy=email_default_policy).parsebytes(raw)
    _, to_addr = parseaddr(str(parsed.get("To") or ""))
    to_addr = to_addr.strip()
    if not to_addr or "@" not in to_addr or to_addr.lower().endswith((".local", "@example.com")):
        return {
            "sent": False,
            "mode": "skipped_invalid_recipient",
            "message": "No deliverable buyer email address; skipped SMTP delivery.",
        }
    _, from_addr = parseaddr(str(parsed.get("From") or ""))
    sender = user or from_addr or "orders@selleverything.local"
    try:
        with smtplib.SMTP(host, port, timeout=10) as server:
            server.starttls()
            if user and password:
                server.login(user, password)
            server.sendmail(sender, [to_addr], raw)
        return {"sent": True, "mode": "smtp", "message": f"Dispatched to {to_addr} via {host}:{port}"}
    except Exception as exc:
        return {"sent": False, "mode": "smtp_error", "message": f"SMTP delivery failed ({exc}); receipt saved locally."}
