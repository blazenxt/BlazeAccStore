import asyncio
import time
from datetime import datetime, timezone
from aiogram import Bot, F, Router
from aiogram.types import BufferedInputFile, CallbackQuery, Message

import db
from handlers.state import clear_user_state, get_user_state, set_user_state
from services import cheap_api, fx, payments
from services.payments import build_upi_qr, create_ccpayment_invoice
from services.premium_emojis import PACK_ICONS
from ui import DIVIDER, ICONS, btn, card_head, edit_and_answer, esc, kb, mbold, pe, safe_answer, safe_edit, safe_send, spec

router = Router()


async def _notify_admins_deposit(
    bot: Bot,
    dep_id: int,
    user_id: int,
    method: str,
    amount: float,
    ref: str,
    auto_paid: bool = False,
) -> None:
    admin_ids = await db.get_all_staff_ids()

    u = await db.get_user(user_id)
    uname = f"@{u['username']}" if u and u["username"] else str(user_id)
    if auto_paid:
        text = (
            f"{pe('check', '✅')} <b>AUTO-PAID DEPOSIT #{dep_id}</b>\n"
            f"{DIVIDER}\n"
            f"User    :  {esc(uname)} (<code>{user_id}</code>)\n"
            f"Method  :  <b>{esc(method.upper())}</b>\n"
            f"Amount  :  <b>₹{amount:.2f}</b>\n"
            f"UTR/Ref :  <code>{esc(ref)}</code>\n"
            f"Status  :  <i>Credited automatically</i>"
        )
        markup = None
    else:
        text = (
            f"{pe('cash', '💳')} <b>NEW DEPOSIT REQUEST #{dep_id}</b>\n"
            f"{DIVIDER}\n"
            f"User    :  {esc(uname)} (<code>{user_id}</code>)\n"
            f"Method  :  <b>{esc(method.upper())}</b>\n"
            f"Amount  :  <b>₹{amount:.2f}</b>\n"
            f"UTR/Ref :  <code>{esc(ref)}</code>"
        )
        markup = kb([[
            btn("Approve", cb=f"adm:dep_ok:{dep_id}", style="success", icon=PACK_ICONS["check"]),
            btn("Reject", cb=f"adm:dep_no:{dep_id}", style="danger", icon=PACK_ICONS["cross"]),
        ]])
    for aid in admin_ids:
        try:
            await bot.send_message(aid, text, reply_markup=markup, parse_mode="HTML")
        except Exception:
            pass


@router.callback_query(F.data == "wal:main")
async def cb_wallet_main(call: CallbackQuery) -> None:
    uid = call.from_user.id
    clear_user_state(uid)
    u, curr, store_name = await asyncio.gather(
        db.get_user(uid),
        db.get_user_currency(uid),
        db.get_setting("store_name", "SGXCODEX Acc Store"),
    )
    bal = float(u["balance"])
    dep = float(u["deposited"])
    spent = float(u["spent"])
    fx_line = f"\n{spec('Live Rate', f'<code>1 USD = ₹{fx.get_usd_rate():.2f}</code>')}" if curr == "USD" else ""
    text = (
        f"{card_head('money', '💰', f'{store_name} · WALLET', curr)}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Available', f'<b>{fx.fmt_money(bal, curr)}</b>')}\n"
        f"{spec('Deposited', fx.fmt_money(dep, curr))}\n"
        f"{spec('Spent', fx.fmt_money(spent, curr))}{fx_line}"
        f"</blockquote>"
    )
    markup = kb([
        [
            btn("Add Balance", cb="wallet:add_funds", style="success", icon=ICONS["add_funds"]),
            btn("Ledger", cb="wal:txns", style="primary", icon=ICONS["txns"]),
        ],
        [
            btn("Switch Currency", cb="curr:choose", style="primary", icon=PACK_ICONS["exchange"]),
            btn("Home", cb="menu:main", style="success", icon=ICONS["back"]),
        ],
    ])
    await edit_and_answer(call, text, markup)


@router.callback_query(F.data.startswith("wal:txns"))
async def cb_wallet_txns(call: CallbackQuery) -> None:
    uid = call.from_user.id
    parts = call.data.split(":")
    page = max(1, int(parts[2])) if len(parts) > 2 and parts[2].isdigit() else 1
    per_page = 8
    conn = await db.get_db()
    cur = await conn.execute("SELECT COUNT(*) AS cnt FROM transactions WHERE user_id = ?", (uid,))
    total = int((await cur.fetchone())["cnt"])

    if total == 0:
        text = (
            f"{card_head('doc', '📝', 'LEDGER')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>No wallet transactions yet.</blockquote>"
        )
        markup = kb([
            [btn("1 / 1", cb="noop", style="danger")],
            [btn("Wallet", cb="wal:main", style="success", icon=ICONS["back"])],
        ])
        await edit_and_answer(call, text, markup)
        return

    total_pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, total_pages)
    offset = (page - 1) * per_page
    cur = await conn.execute(
        "SELECT * FROM transactions WHERE user_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
        (uid, per_page, offset),
    )
    rows_db, curr = await asyncio.gather(cur.fetchall(), db.get_user_currency(uid))

    lines = [card_head("doc", "📝", "LEDGER", f"Pg {page}/{total_pages}"), DIVIDER]
    for r in rows_db:
        dt = datetime.fromtimestamp(int(r["created_at"]), tz=timezone.utc).strftime("%d %b %H:%M")
        amt = float(r["amount"])
        sign = "+" if amt >= 0 else "-"
        amt_s = fx.fmt_money(abs(amt), curr, compact=True)
        lines.append(
            f"▸ <code>{dt}</code>  <b>{sign}{amt_s}</b>  •  {esc(r['type'])} ({esc(r['method'] or 'system')})"
        )

    nav = []
    if page > 1:
        nav.append(btn("‹", cb=f"wal:txns:{page-1}", style="danger"))
    nav.append(btn(f"{page} / {total_pages}", cb="noop", style="danger"))
    if page < total_pages:
        nav.append(btn("›", cb=f"wal:txns:{page+1}", style="danger"))

    markup = kb([nav, [btn("Wallet", cb="wal:main", style="success", icon=ICONS["back"])]])
    await edit_and_answer(call, "\n".join(lines), markup)


@router.callback_query(F.data == "wallet:add_funds")
async def cb_add_funds(call: CallbackQuery) -> None:
    uid = call.from_user.id
    clear_user_state(uid)
    curr, direct_s, binance_s = await asyncio.gather(
        db.get_user_currency(uid),
        db.get_setting("direct_api_payments", "0"),
        db.get_setting("binance_enabled", "1"),
    )
    direct_on = direct_s == "1"
    binance_on = (binance_s == "1") and (not direct_on)
    bolt_ico = pe("bolt", "⚡️")
    route_note = f"\n{spec('Verify', f'{bolt_ico} Instant Auto-Credit')}" if direct_on else ""
    if curr == "USD":
        text = (
            f"{card_head('plus', '➕', 'DEPOSIT FUNDS', 'USD / USDT')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>{spec('Live FX', f'<code>1 USD = ₹{fx.get_usd_rate():.2f}</code>')}{route_note}</blockquote>\n"
            f"Choose a payment rail below:"
        )
        crypto_row = [btn("Crypto · USDT ($)", cb="deposit:ccpayment", style="success", icon=PACK_ICONS["coin"])]
        if binance_on:
            crypto_row.append(btn("Binance Pay ($)", cb="deposit:binance", style="success", icon=ICONS["binance"]))
        rows = [
            crypto_row,
            [btn("UPI Instant (INR → $)", cb="deposit:upi", style="primary", icon=ICONS["upi"])],
            [btn("Wallet", cb="wal:main", style="primary", icon=ICONS["back"])],
        ]
    else:
        text = (
            f"{card_head('plus', '➕', 'DEPOSIT FUNDS', 'INR')}\n"
            f"{DIVIDER}\n"
            f"{f'<blockquote>{route_note.lstrip()}</blockquote>' + chr(10) if route_note else ''}"
            f"Choose a payment rail below:"
        )
        crypto_row = [btn("Crypto · USDT", cb="deposit:ccpayment", style="primary", icon=PACK_ICONS["coin"])]
        if binance_on:
            crypto_row.append(btn("Binance Pay", cb="deposit:binance", style="primary", icon=ICONS["binance"]))
        rows = [
            [btn("UPI Instant", cb="deposit:upi", style="primary", icon=ICONS["upi"])],
            crypto_row,
            [btn("Wallet", cb="wal:main", style="success", icon=ICONS["back"])],
        ]
    await edit_and_answer(call, text, kb(rows))


@router.callback_query(F.data == "deposit:upi")
async def cb_deposit_upi(call: CallbackQuery) -> None:
    uid = call.from_user.id
    s, curr = await asyncio.gather(db.get_all_settings(), db.get_user_currency(uid))
    direct_on = s.get("direct_api_payments", "0") == "1"
    if direct_on:
        try:
            w = await cheap_api.get_supplier_wallet()
            limits = w.get("limits") or {}
            upi_min = float(limits.get("min_inr") or 50)
            upi_max = float(limits.get("max_inr") or 50000)
        except Exception:
            upi_min, upi_max = 50.0, 50000.0
    else:
        upi_min = float(s.get("upi_min", "30"))
        upi_max = float(s.get("upi_max", "299"))

    set_user_state(uid, "dep_amount", {"method": "upi", "min": upi_min, "max": upi_max, "input_curr": "INR", "direct_api": direct_on})
    fx_note = f"\n<i>Auto-converts to USD at <code>1$ = ₹{fx.get_usd_rate():.2f}</code>.</i>" if curr == "USD" else ""
    tag = "AUTO-PAY" if direct_on else ""
    text = (
        f"{card_head('bolt', '⚡️', 'UPI INSTANT', tag)}\n"
        f"{DIVIDER}\n"
        f"<blockquote>{spec('Min', f'<b>₹{upi_min:g}</b>')}\n{spec('Max', f'<b>₹{upi_max:,g}</b>')}</blockquote>{fx_note}\n"
        f"Send the deposit amount in <b>INR (₹)</b>:"
    )
    markup = kb([[btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])]])
    await edit_and_answer(call, text, markup)


@router.callback_query(F.data == "deposit:ccpayment")
async def cb_deposit_ccpayment(call: CallbackQuery) -> None:
    uid = call.from_user.id
    s, curr = await asyncio.gather(db.get_all_settings(), db.get_user_currency(uid))
    direct_on = s.get("direct_api_payments", "0") == "1"
    net = "bep20"
    if direct_on:
        try:
            w = await cheap_api.get_supplier_wallet()
            limits = w.get("limits") or {}
            cmin_inr = float(limits.get("min_inr") or 50)
            cmax_inr = float(limits.get("max_inr") or 50000)
            nets = (w.get("methods") or {}).get("crypto", {}).get("networks") or []
            if nets and nets[0].get("network"):
                net = str(nets[0]["network"])
        except Exception:
            cmin_inr, cmax_inr = 50.0, 50000.0
    else:
        cmin_inr = float(s.get("crypto_min", "10"))
        cmax_inr = 100000.0

    if curr == "USD":
        min_usd = max(0.20, round(cmin_inr / fx.get_usd_rate(), 2))
        max_usd = round(cmax_inr / fx.get_usd_rate(), 2)
        set_user_state(uid, "dep_amount", {"method": "ccpayment", "min": min_usd, "max": max_usd, "input_curr": "USD", "direct_api": direct_on, "net": net})
        limit_str = f"<code>${min_usd:g}</code>"
        prompt = "Send the deposit amount in <b>USD ($)</b> (e.g. <code>5</code>):"
    else:
        set_user_state(uid, "dep_amount", {"method": "ccpayment", "min": cmin_inr, "max": cmax_inr, "input_curr": "INR", "direct_api": direct_on, "net": net})
        limit_str = f"<code>₹{cmin_inr:g}</code>"
        prompt = "Send the deposit amount in <b>INR (₹)</b>:"
    tag = net.upper() if direct_on else ""
    text = (
        f"{card_head('coin', '🪙', 'CRYPTO · USDT', tag)}\n"
        f"{DIVIDER}\n"
        f"<blockquote>{spec('Min', limit_str)}</blockquote>\n"
        f"{prompt}"
    )
    markup = kb([[btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])]])
    await edit_and_answer(call, text, markup)


@router.callback_query(F.data == "deposit:binance")
async def cb_deposit_binance(call: CallbackQuery) -> None:
    uid = call.from_user.id
    s = await db.get_all_settings()
    if s.get("binance_enabled", "1") != "1" or s.get("direct_api_payments", "0") == "1":
        clear_user_state(uid)
        msg = (
            "Binance Pay is off while API payment mode is ON."
            if s.get("direct_api_payments", "0") == "1"
            else "Binance Pay is currently disabled. Please use UPI or Crypto."
        )
        await safe_answer(call, msg, show_alert=True)
        return
    bmin_inr = float(s.get("binance_min", "10"))
    curr = await db.get_user_currency(uid)
    if curr == "USD":
        min_usd = max(0.20, round(bmin_inr / fx.get_usd_rate(), 2))
        set_user_state(uid, "dep_amount", {"method": "binance", "min": min_usd, "max": 2000.0, "input_curr": "USD"})
        limit_str = f"<code>${min_usd:g}</code>"
        prompt = "Send the deposit amount in <b>USD ($)</b> (e.g. <code>5</code>):"
    else:
        set_user_state(uid, "dep_amount", {"method": "binance", "min": bmin_inr, "max": 100000.0, "input_curr": "INR"})
        limit_str = f"<code>₹{bmin_inr:g}</code>"
        prompt = "Send the deposit amount in <b>INR (₹)</b>:"
    text = (
        f"{card_head('cash', '💵', 'BINANCE PAY')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>{spec('Min', limit_str)}</blockquote>\n"
        f"{prompt}"
    )
    markup = kb([[btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])]])
    await edit_and_answer(call, text, markup)


@router.callback_query(F.data == "deposit:cancel")
async def cb_deposit_cancel(call: CallbackQuery) -> None:
    clear_user_state(call.from_user.id)
    markup = kb([[
        btn("Wallet", cb="wal:main", style="primary", icon=ICONS["wallet"]),
        btn("Main Menu", cb="menu:main", style="success", icon=ICONS["back"]),
    ]])
    await edit_and_answer(call, "Deposit cancelled.", markup)


async def handle_deposit_text(message: Message, bot: Bot, state: dict) -> bool:
    uid = message.from_user.id
    mode = state["mode"]
    raw = (message.text or "").strip()

    if mode == "dep_amount":
        input_curr = state["data"].get("input_curr", "INR")
        try:
            amt_raw = round(float(raw.replace("₹", "").replace("$", "").strip()), 2)
        except ValueError:
            ex = "5" if input_curr == "USD" else "50"
            await safe_send(message, f"{pe('cross', '❌')} Please enter a valid numeric amount (e.g. <code>{ex}</code>).",
                            kb([[btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])]]))
            return True

        dmin = float(state["data"]["min"])
        dmax = float(state["data"]["max"])
        sym = "$" if input_curr == "USD" else "₹"
        if amt_raw < dmin or amt_raw > dmax:
            await safe_send(
                message,
                f"{pe('cross', '❌')} Amount must be between <b>{sym}{dmin:g}</b> and <b>{sym}{dmax:g}</b>.",
                kb([[btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])]]),
            )
            return True

        method = state["data"]["method"]
        s = await db.get_all_settings()
        amt = fx.inr_from_user_amount(amt_raw, input_curr)
        is_direct = bool(state["data"].get("direct_api")) or (s.get("direct_api_payments", "0") == "1")

        if method == "upi" and is_direct:
            clear_user_state(uid)
            try:
                res = await cheap_api.create_fampay_topup(amt)
            except Exception as e:
                await safe_send(
                    message,
                    f"{pe('cross', '❌')} Unable to generate payment invoice: <code>{esc(e)}</code>",
                    kb([[btn("Wallet", cb="wal:main", style="primary", icon=ICONS["wallet"])]]),
                )
                return True
            it = res.get("topup") if isinstance(res.get("topup"), dict) else res
            tid = int(it.get("topup_id") or it.get("id"))
            ref = str(it.get("reference") or it.get("purpose_code") or f"API{tid}")
            vpa = str(it.get("vpa") or "")
            upi_intent = str(it.get("upi_intent") or "")
            conn = await db.get_db()
            cur_d = await conn.execute(
                "INSERT INTO deposits(user_id, method, amount_inr, utr_or_txid, gateway_ref, status, created_at) VALUES (?, 'upi_api', ?, ?, ?, 'pending_review', ?)",
                (uid, amt, ref, f"cheapapi:{tid}", int(time.time())),
            )
            dep_id = cur_d.lastrowid
            await conn.commit()

            qr_bytes = await cheap_api.fetch_topup_qr_bytes(tid)
            if not qr_bytes and upi_intent:
                qr_bytes = payments.render_qr_png(upi_intent)

            usd_eq = fx.fmt_money(amt, "USD")
            vpa_line = f"\n{spec('UPI ID', f'<code>{esc(vpa)}</code>')}" if vpa else ""
            link_line = f"\n\n{pe('link', '🔗')} <b>UPI Pay Link:</b>\n<code>{esc(upi_intent)}</code>" if upi_intent else ""
            caption = (
                f"{card_head('bolt', '⚡️', 'UPI AUTO-PAY', f'#{dep_id}')}\n"
                f"{DIVIDER}\n"
                f"<blockquote>"
                f"{spec('Amount', f'<b>₹{amt:.2f}</b> (~<b>{usd_eq}</b>)')}{vpa_line}\n"
                f"{spec('Ref', f'<code>{esc(ref)}</code>')}"
                f"</blockquote>{link_line}\n\n"
                f"Scan QR & pay exact amount, then tap <b>Verify Payment</b> for instant credit."
            )
            markup = kb([
                [
                    btn("Verify Payment", cb=f"dep:apichk:{dep_id}:{tid}", style="success", icon=PACK_ICONS["check"]),
                    btn("Submit UTR", cb=f"dep:apiutr:{dep_id}:{tid}", style="primary", icon=PACK_ICONS["doc"]),
                ],
                [btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])],
            ])
            if qr_bytes:
                await message.answer_photo(
                    BufferedInputFile(qr_bytes, filename=f"upi_{dep_id}.png"),
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=markup,
                )
            else:
                await safe_send(message, caption, markup)
            return True

        if method == "upi":
            upi_id = s.get("upi_id", "").strip()
            upi_name = s.get("upi_name", "Blaze Store").strip()
            if not upi_id:
                clear_user_state(uid)
                support = s.get("support_username", "Zucms").lstrip("@")
                await safe_send(
                    message,
                    f"{pe('warning', '⚠️')} UPI ID is not configured yet. Please contact @{esc(support)} or configure it in /admin.",
                    kb([[btn("Back", cb="wal:main", style="success", icon=ICONS["back"])]]),
                )
                return True

            note = f"BLZ{uid}"
            qr_bytes = build_upi_qr(upi_id, upi_name, amt, note)
            set_user_state(uid, "dep_utr", {"method": "upi", "amount": amt})
            usd_eq = fx.fmt_money(amt, "USD")
            caption = (
                f"{card_head('bolt', '⚡️', 'UPI PAYMENT')}\n"
                f"{DIVIDER}\n"
                f"<blockquote>"
                f"{spec('Amount', f'<b>₹{amt:.2f}</b> (~<b>{usd_eq}</b>)')}\n"
                f"{spec('UPI ID', f'<code>{esc(upi_id)}</code>')}\n"
                f"{spec('Name', esc(upi_name))}"
                f"</blockquote>\n"
                f"Scan QR or pay above, then send your <b>12-digit UTR / Transaction ID</b> here."
            )
            await message.answer_photo(
                BufferedInputFile(qr_bytes, filename="upi_qr.png"),
                caption=caption,
                parse_mode="HTML",
                reply_markup=kb([[btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])]]),
            )
            return True

        usd_rate = fx.get_usd_rate()
        usdt_amt = round(amt_raw, 2) if input_curr == "USD" else round(amt / usd_rate, 2)
        amt_disp = f"<b>${usdt_amt:.2f} USDT</b> (<code>₹{amt:.2f}</code>)" if input_curr == "USD" else f"<b>₹{amt:.2f}</b> (~<b>{usdt_amt:.2f} USDT</b>)"

        if method == "ccpayment" and is_direct:
            net = state["data"].get("net", "bep20")
            clear_user_state(uid)
            try:
                res = await cheap_api.create_crypto_topup(amt, network=net)
            except Exception as e:
                await safe_send(
                    message,
                    f"{pe('cross', '❌')} Unable to create crypto invoice: <code>{esc(e)}</code>",
                    kb([[btn("Wallet", cb="wal:main", style="primary", icon=ICONS["wallet"])]]),
                )
                return True
            it = res.get("topup") if isinstance(res.get("topup"), dict) else res
            tid = int(it.get("topup_id") or it.get("id"))
            ref = str(it.get("reference") or f"API{tid}")
            c_addr = str(it.get("crypto_address") or "")
            c_amt = str(it.get("crypto_amount") or "")
            net_lbl = str(it.get("network") or net).upper()
            conn = await db.get_db()
            cur_d = await conn.execute(
                "INSERT INTO deposits(user_id, method, amount_inr, utr_or_txid, gateway_ref, status, created_at) VALUES (?, 'crypto_api', ?, ?, ?, 'pending_review', ?)",
                (uid, amt, ref, f"cheapapi:{tid}", int(time.time())),
            )
            dep_id = cur_d.lastrowid
            await conn.commit()

            set_user_state(uid, "dep_api_txid", {"dep_id": dep_id, "tid": tid})
            send_exact = f"<code>{esc(c_amt)} USDT</code>" if c_amt else amt_disp
            await safe_send(
                message,
                f"{card_head('coin', '🪙', 'CRYPTO DEPOSIT', f'#{dep_id}')}\n{DIVIDER}\n"
                f"<blockquote>"
                f"{spec('Amount', amt_disp)}\n"
                f"{spec('Send Exact', send_exact)}\n"
                f"{spec('Network', esc(net_lbl))}\n"
                f"{spec('Address', f'<code>{esc(c_addr)}</code>')}\n"
                f"{spec('Ref', f'<code>{esc(ref)}</code>')}"
                f"</blockquote>\n"
                f"Send USDT and reply with your <b>TXID / Hash</b> (or tap below).",
                kb([
                    [
                        btn("Submit TXID / Hash", cb=f"dep:apitxid:{dep_id}:{tid}", style="success", icon=PACK_ICONS["doc"]),
                        btn("Check Status", cb=f"dep:apichk:{dep_id}:{tid}", style="primary", icon=PACK_ICONS["refresh"]),
                    ],
                    [btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])],
                ]),
            )
            return True

        if method == "ccpayment":
            order_ref = f"CC{uid}_{int(time.time())}"
            inv = await create_ccpayment_invoice(order_ref, amt, uid)
            if inv and inv.get("address"):
                addr = inv["address"]
                chain = inv.get("chain", "USDT")
                set_user_state(uid, "dep_utr", {"method": "ccpayment", "amount": amt, "gateway_ref": order_ref})
                await safe_send(
                    message,
                    f"{card_head('coin', '🪙', 'CRYPTO DEPOSIT')}\n{DIVIDER}\n"
                    f"<blockquote>"
                    f"{spec('Amount', amt_disp)}\n"
                    f"{spec('Chain', esc(chain))}\n"
                    f"{spec('Address', f'<code>{esc(addr)}</code>')}"
                    f"</blockquote>\n"
                    f"Send exact amount and reply with your <b>TXID / Hash</b>.",
                    kb([[btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])]]),
                )
                return True

            wallet_addr = s.get("crypto_wallet_address", "").strip()
            net = s.get("crypto_network", "USDT (TRC20 / BEP20)")
            if not wallet_addr:
                clear_user_state(uid)
                support = s.get("support_username", "Zucms").lstrip("@")
                await safe_send(
                    message,
                    f"{pe('warning', '⚠️')} Crypto wallet / CCPayment is not configured yet. Contact @{esc(support)}.",
                    kb([[btn("Back", cb="wal:main", style="success", icon=ICONS["back"])]]),
                )
                return True
            set_user_state(uid, "dep_utr", {"method": "ccpayment", "amount": amt})
            await safe_send(
                message,
                f"{card_head('coin', '🪙', 'CRYPTO DEPOSIT')}\n{DIVIDER}\n"
                f"<blockquote>"
                f"{spec('Amount', amt_disp)}\n"
                f"{spec('Network', esc(net))}\n"
                f"{spec('Address', f'<code>{esc(wallet_addr)}</code>')}"
                f"</blockquote>\n"
                f"Send USDT and reply with your <b>TXID / Hash</b> to verify.",
                kb([[btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])]]),
            )
            return True

        if method == "binance":
            if s.get("binance_enabled", "1") != "1" or is_direct:
                clear_user_state(uid)
                await safe_send(
                    message,
                    f"{pe('warning', '⚠️')} Binance Pay is currently disabled. Please use UPI or Crypto.",
                    kb([[btn("Add Balance", cb="wallet:add_funds", style="primary", icon=ICONS["add_funds"])]]),
                )
                return True
            bpay_id = s.get("binance_pay_id", "").strip()
            if not bpay_id:
                clear_user_state(uid)
                support = s.get("support_username", "Zucms").lstrip("@")
                await safe_send(
                    message,
                    f"{pe('warning', '⚠️')} Binance Pay ID is not configured yet. Contact @{esc(support)}.",
                    kb([[btn("Back", cb="wal:main", style="success", icon=ICONS["back"])]]),
                )
                return True
            set_user_state(uid, "dep_utr", {"method": "binance", "amount": amt})
            await safe_send(
                message,
                f"{card_head('cash', '💵', 'BINANCE PAY · USDT')}\n{DIVIDER}\n"
                f"<blockquote>"
                f"{spec('Amount', amt_disp)}\n"
                f"{spec('Binance ID', f'<code>{esc(bpay_id)}</code>')}"
                f"</blockquote>\n"
                f"Transfer via Binance Pay and reply with your <b>Binance Order ID</b>.",
                kb([[btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])]]),
            )
            return True

    if mode == "dep_utr":
        if len(raw) < 4:
            await safe_send(message, f"{pe('cross', '❌')} Invalid UTR / Transaction ID. Please send the valid reference ID.",
                            kb([[btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])]]))
            return True
        method = state["data"]["method"]
        if method == "binance":
            s_cur = await db.get_all_settings()
            if s_cur.get("binance_enabled", "1") != "1" or s_cur.get("direct_api_payments", "0") == "1":
                clear_user_state(uid)
                await safe_send(
                    message,
                    f"{pe('warning', '⚠️')} Binance Pay is currently disabled. Please use UPI or Crypto.",
                    kb([[btn("Add Balance", cb="wallet:add_funds", style="primary", icon=ICONS["add_funds"])]]),
                )
                return True
        amt = float(state["data"]["amount"])
        gref = state["data"].get("gateway_ref", "")
        clear_user_state(uid)

        conn = await db.get_db()
        cur = await conn.execute(
            "INSERT INTO deposits(user_id, method, amount_inr, utr_or_txid, gateway_ref, status, created_at) VALUES (?, ?, ?, ?, ?, 'pending_review', ?)",
            (uid, method, amt, raw, gref, int(time.time())),
        )
        dep_id, curr = await asyncio.gather(asyncio.sleep(0, result=cur.lastrowid), db.get_user_currency(uid))
        await conn.commit()

        await _notify_admins_deposit(bot, dep_id, uid, method, amt, raw)
        await safe_send(
            message,
            f"{pe('check', '✅')} <b>Deposit Request #{dep_id} Submitted</b>\n\n"
            f"Amount  :  <b>{fx.fmt_money(amt, curr)}</b>\n"
            f"Ref     :  <code>{esc(raw)}</code>\n"
            f"Status  :  <i>Pending verification</i>\n\n"
            f"<blockquote>{pe('clock', '⏱')} Your balance will be credited as soon as it is verified.</blockquote>",
            kb([[
                btn("Wallet", cb="wal:main", style="primary", icon=ICONS["wallet"]),
                btn("Main Menu", cb="menu:main", style="success", icon=ICONS["back"]),
            ]]),
        )
        return True

    if mode == "dep_api_utr":
        if len(raw) < 6:
            await safe_send(message, f"{pe('cross', '❌')} UTR must be at least 6 characters.",
                            kb([[btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])]]))
            return True
        dep_id = int(state["data"]["dep_id"])
        tid = int(state["data"]["tid"])
        clear_user_state(uid)
        conn = await db.get_db()
        await conn.execute("UPDATE deposits SET utr_or_txid = ? WHERE id = ? AND user_id = ?", (raw, dep_id, uid))
        await conn.commit()
        try:
            res = await cheap_api.verify_upi_topup(tid, raw)
            it = res.get("topup") if isinstance(res.get("topup"), dict) else res
            st = str(it.get("status") or "").lower()
            if st == "paid":
                approved = await db.approve_deposit_if_pending(dep_id)
                if approved:
                    amt = float(approved["amount_inr"])
                    await db.adjust_balance(uid, amt, "deposit", approved["method"], raw, add_deposited=amt)
                    curr = await db.get_user_currency(uid)
                    await _notify_admins_deposit(bot, dep_id, uid, f"{approved['method']} (AUTO-PAID)", amt, raw, auto_paid=True)
                    await safe_send(
                        message,
                        f"{card_head('check', '✅', f'DEPOSIT #{dep_id} CREDITED')}\n{DIVIDER}\n"
                        f"<blockquote>{spec('Added', f'<b>{fx.fmt_money(amt, curr)}</b>')}\n{spec('UTR', f'<code>{esc(raw)}</code>')}</blockquote>",
                        kb([
                            [btn("Wallet", cb="wal:main", style="primary", icon=ICONS["wallet"]), btn("Open Catalog", cb="browse:start", style="success", icon=ICONS["browse"])],
                            [btn("Home", cb="menu:main", style="primary", icon=ICONS["back"])],
                        ]),
                    )
                    return True
            await safe_send(
                message,
                f"{pe('clock', '⏳')} UTR submitted (Status: <b>{esc(st.upper() or 'PENDING')}</b>).\nTap <b>Verify Payment</b> in a few seconds.",
                kb([[btn("Verify Payment", cb=f"dep:apichk:{dep_id}:{tid}", style="success", icon=PACK_ICONS["check"]), btn("Wallet", cb="wal:main", style="primary", icon=ICONS["wallet"])]]),
            )
        except Exception as e:
            await safe_send(
                message,
                f"{pe('cross', '❌')} Verification error: <code>{esc(e)}</code>",
                kb([[btn("Verify Payment", cb=f"dep:apichk:{dep_id}:{tid}", style="success", icon=PACK_ICONS["check"]), btn("Wallet", cb="wal:main", style="primary", icon=ICONS["wallet"])]]),
            )
        return True

    if mode == "dep_api_txid":
        if len(raw) < 8:
            await safe_send(message, f"{pe('cross', '❌')} TXID must be at least 8 characters.",
                            kb([[btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])]]))
            return True
        dep_id = int(state["data"]["dep_id"])
        tid = int(state["data"]["tid"])
        clear_user_state(uid)
        conn = await db.get_db()
        await conn.execute("UPDATE deposits SET utr_or_txid = ? WHERE id = ? AND user_id = ?", (raw, dep_id, uid))
        await conn.commit()
        try:
            res = await cheap_api.submit_crypto_txid(tid, raw)
            it = res.get("topup") if isinstance(res.get("topup"), dict) else res
            st = str(it.get("status") or "pending").lower()
            if st == "paid":
                approved = await db.approve_deposit_if_pending(dep_id)
                if approved:
                    amt = float(approved["amount_inr"])
                    await db.adjust_balance(uid, amt, "deposit", approved["method"], raw, add_deposited=amt)
                    curr = await db.get_user_currency(uid)
                    await _notify_admins_deposit(bot, dep_id, uid, f"{approved['method']} (AUTO-PAID)", amt, raw, auto_paid=True)
                    await safe_send(
                        message,
                        f"{card_head('check', '✅', f'CRYPTO #{dep_id} CREDITED')}\n{DIVIDER}\n"
                        f"<blockquote>{spec('Added', f'<b>{fx.fmt_money(amt, curr)}</b>')}\n{spec('TXID', f'<code>{esc(raw)}</code>')}</blockquote>",
                        kb([
                            [btn("Wallet", cb="wal:main", style="primary", icon=ICONS["wallet"]), btn("Open Catalog", cb="browse:start", style="success", icon=ICONS["browse"])],
                            [btn("Home", cb="menu:main", style="primary", icon=ICONS["back"])],
                        ]),
                    )
                    return True
            await safe_send(
                message,
                f"{pe('check', '✅')} TXID submitted (<code>{esc(raw)}</code>).\nStatus: <b>{esc(st.upper())}</b> — Tap <b>Check Status</b> once confirmed.",
                kb([[btn("Check Status", cb=f"dep:apichk:{dep_id}:{tid}", style="success", icon=PACK_ICONS["refresh"]), btn("Wallet", cb="wal:main", style="primary", icon=ICONS["wallet"])]]),
            )
        except Exception as e:
            await safe_send(
                message,
                f"{pe('cross', '❌')} TXID error: <code>{esc(e)}</code>",
                kb([[btn("Check Status", cb=f"dep:apichk:{dep_id}:{tid}", style="success", icon=PACK_ICONS["refresh"]), btn("Wallet", cb="wal:main", style="primary", icon=ICONS["wallet"])]]),
            )
        return True

    return False


@router.callback_query(F.data.startswith("dep:apichk:"))
async def cb_dep_api_check(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    _, _, dep_s, tid_s = call.data.split(":")
    dep_id, tid = int(dep_s), int(tid_s)
    conn = await db.get_db()
    cur = await conn.execute("SELECT * FROM deposits WHERE id = ? AND user_id = ?", (dep_id, uid))
    d = await cur.fetchone()
    if not d:
        await safe_answer(call, "Deposit not found.", show_alert=True)
        return
    if d["status"] == "approved":
        await safe_answer(call, "Already credited to your wallet!", show_alert=True)
        return
    try:
        if d["method"] == "upi_api":
            res = await cheap_api.check_fampay_topup(tid)
        else:
            res = await cheap_api.get_supplier_topup(tid)
        it = res.get("topup") if isinstance(res.get("topup"), dict) else res
        st = str(it.get("status") or "").lower()
        if st == "paid":
            approved = await db.approve_deposit_if_pending(dep_id)
            if approved:
                amt = float(approved["amount_inr"])
                await db.adjust_balance(uid, amt, "deposit", approved["method"], approved["utr_or_txid"], add_deposited=amt)
                curr = await db.get_user_currency(uid)
                ref_s = esc(approved["utr_or_txid"])
                await asyncio.gather(
                    safe_answer(call, f"Paid! {fx.fmt_money(amt, curr)} credited!", show_alert=True),
                    _notify_admins_deposit(bot, dep_id, uid, f"{approved['method']} (AUTO-PAID)", amt, approved["utr_or_txid"], auto_paid=True),
                    safe_send(
                        call.message,
                        f"{card_head('check', '✅', f'DEPOSIT #{dep_id} CREDITED')}\n{DIVIDER}\n"
                        f"<blockquote>{spec('Added', f'<b>{fx.fmt_money(amt, curr)}</b>')}\n{spec('Ref', f'<code>{ref_s}</code>')}</blockquote>",
                        kb([
                            [btn("Wallet", cb="wal:main", style="primary", icon=ICONS["wallet"]), btn("Open Catalog", cb="browse:start", style="success", icon=ICONS["browse"])],
                            [btn("Home", cb="menu:main", style="primary", icon=ICONS["back"])],
                        ]),
                    ),
                )
            else:
                await safe_answer(call, "Already credited!", show_alert=True)
            return
        note = it.get("note") or res.get("message") or f"Status: {st.upper() or 'PENDING'} — Pay first, then tap Verify again in 5–10s."
        await safe_answer(call, str(note)[:190], show_alert=True)
    except Exception as e:
        await safe_answer(call, f"Check error: {str(e)[:170]}", show_alert=True)


@router.callback_query(F.data.startswith("dep:apiutr:"))
async def cb_dep_api_utr(call: CallbackQuery) -> None:
    uid = call.from_user.id
    _, _, dep_s, tid_s = call.data.split(":")
    dep_id, tid = int(dep_s), int(tid_s)
    set_user_state(uid, "dep_api_utr", {"dep_id": dep_id, "tid": tid})
    await asyncio.gather(
        safe_answer(call),
        safe_send(
            call.message,
            f"{card_head('doc', '📝', f'SUBMIT UTR · #{dep_id}')}\n{DIVIDER}\nSend your <b>12-digit UTR / Reference ID</b>:",
            kb([[btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])]]),
        ),
    )


@router.callback_query(F.data.startswith("dep:apitxid:"))
async def cb_dep_api_txid(call: CallbackQuery) -> None:
    uid = call.from_user.id
    _, _, dep_s, tid_s = call.data.split(":")
    dep_id, tid = int(dep_s), int(tid_s)
    set_user_state(uid, "dep_api_txid", {"dep_id": dep_id, "tid": tid})
    await asyncio.gather(
        safe_answer(call),
        safe_send(
            call.message,
            f"{card_head('coin', '🪙', f'SUBMIT TXID · #{dep_id}')}\n{DIVIDER}\nSend your <b>BEP20 Transaction Hash (TXID)</b>:",
            kb([[btn("Cancel", cb="deposit:cancel", style="danger", icon=PACK_ICONS["cross"])]]),
        ),
    )
