import hashlib
import io
import json
import time
from typing import Any, Optional
from urllib.parse import quote
import httpx
import qrcode

import db


def render_qr_png(payload: str) -> bytes:
    qr = qrcode.QRCode(box_size=8, border=2)
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def build_upi_qr(upi_id: str, name: str, amount_inr: float, note: str) -> bytes:
    pa = quote(upi_id.strip(), safe="@._-")
    pn = quote(name.strip(), safe="")
    tn = quote(note.strip(), safe="")
    uri = (
        f"upi://pay?pa={pa}&pn={pn}&am={amount_inr:.2f}"
        f"&cu=INR&tn={tn}"
    )
    return render_qr_png(uri)


async def create_ccpayment_invoice(
    order_id: str,
    amount_inr: float,
    user_id: int,
) -> Optional[dict[str, Any]]:
    app_id = await db.get_setting("ccpayment_app_id", "")
    app_secret = await db.get_setting("ccpayment_secret", "")
    if not app_id or not app_secret:
        return None

    usd_rate = float(await db.get_setting("usd_to_inr", "86.0"))
    amount_usd = round(max(0.10, amount_inr / usd_rate), 2)
    ts = str(int(time.time()))
    payload = {
        "orderId": order_id,
        "price": str(amount_usd),
        "coinId": 1280,  # USDT
        "productName": f"Wallet Topup ₹{amount_inr:.2f}",
        "buyerEmailOrUserId": str(user_id),
        "expiredAt": int(time.time()) + 1800,
    }
    body_str = json.dumps(payload, separators=(",", ":"))
    sign_src = f"{app_id}{ts}{body_str}"
    sign = hashlib.sha256((sign_src + app_secret).encode()).hexdigest()

    headers = {
        "Content-Type": "application/json",
        "Appid": app_id,
        "Timestamp": ts,
        "Sign": sign,
    }
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            "https://ccpayment.com/ccpayment/v2/createAppOrderDepositAddress",
            headers=headers,
            content=body_str,
        )
        data = resp.json()
        if data.get("code") == 10000 and data.get("data"):
            return data["data"]
        return None
