import asyncio
import re
import time
from typing import Optional
from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, Message

import db
from handlers.state import clear_user_state, set_user_state
from services import fx, voltx
from services.logs import post_buy_log, post_live_user_otp_hit, post_refund_log, post_sale_log
from services.premium_emojis import PACK_ICONS, app_icon_id, flag_icon_id
from ui import DIVIDER, ICONS, btn, card_head, edit_and_answer, esc, kb, mask_phone, mbold, pe, pe_flag, rich_table, safe_answer, safe_edit, safe_send, spec

router = Router()

COUNTRIES_PER_PAGE = 20
SERVICES_PER_PAGE = 20
MAX_SWAPS_PER_ORDER = 15

_active_otp_tasks: dict[int, asyncio.Task] = {}
# otp_oid -> {seen_ids, alloc_ms, no_plus, national, candidate_rids, swaps, last_swap_ts, operator}
_live_sessions: dict[int, dict] = {}
_CORE_OTP_CODES = {c for c, _, _ in voltx.POPULAR_SERVICES}
_user_svc_origin: dict[int, str] = {}
_user_search_origin: dict[int, str] = {}
_user_svc_view: dict[tuple[int, str], tuple[int, str]] = {}


def set_user_origin(uid: int, origin: str) -> None:
    _user_svc_origin[uid] = origin
    _user_search_origin[uid] = origin


def _resolve_svc_back(uid: int, svc: str) -> str:
    if svc == "tg":
        return "browse:tg"
    origin = _user_svc_origin.get(uid)
    if origin:
        return origin
    return "browse:start" if svc in _CORE_OTP_CODES else "otp:all:1"


def _origin_label(cb: str) -> str:
    if cb.startswith("otp:all:"):
        return "Other Apps"
    if cb == "otp:home":
        return "OTP Hub"
    if cb == "browse:tg":
        return "Telegram Hub"
    return "Catalog"


def _service_back_row(uid: int, svc: str) -> list:
    if svc == "tg":
        return [
            btn("Telegram Hub", cb="browse:tg", style="primary", icon=ICONS["back"]),
            btn("Catalog", cb="browse:start", style="success", icon=ICONS["back"]),
        ]
    back_cb = _resolve_svc_back(uid, svc)
    if back_cb in ("otp:home",) or back_cb.startswith("otp:all:"):
        return [
            btn(_origin_label(back_cb), cb=back_cb, style="primary", icon=ICONS["back"]),
            btn("Catalog", cb="browse:start", style="success", icon=ICONS["back"]),
        ]
    return [btn("Catalog", cb="browse:start", style="success", icon=ICONS["back"])]


def _sort_label(sort_dir: str) -> str:
    return {"t": "Top Traffic", "a": "A → Z"}.get(sort_dir, "Top Traffic")


def _digits_only(s: str) -> str:
    return re.sub(r"[^0-9]", "", s or "")


async def _show_voltx_error(call: CallbackQuery, err: Exception, back_cb: str = "otp:home") -> None:
    msg = str(err)
    is_owner = await db.is_owner(call.from_user.id)
    if getattr(err, "code", "") == "VOLTX_KEY_MISSING" or "VOLTX_KEY_MISSING" in msg:
        txt = (
            f"{card_head('lock', '🔑', 'OTP SERVICE PAUSED')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>"
            f"{pe('warning', '⚠️')} Live OTP service is not configured yet.\n"
            f"Please ask an owner to set the OTP API key in Control Center."
            f"</blockquote>"
        )
        rows = []
        if is_owner:
            rows.append([btn("Set OTP API Key", cb="adm:set:voltx_api_key", style="primary", icon=PACK_ICONS["lock"])])
        rows.append([btn("Back", cb=back_cb, style="success", icon=ICONS["back"])])
        await edit_and_answer(call, txt, kb(rows))
        return

    txt = (
        f"{card_head('warning', '⚠️', 'OTP SERVICE NOTICE')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>{esc(msg)}</blockquote>"
    )
    await edit_and_answer(call, txt, kb([[btn("Back", cb=back_cb, style="success", icon=ICONS["back"])]]))


@router.callback_query(F.data == "otp:home")
async def cb_otp_home(call: CallbackQuery) -> None:
    uid = call.from_user.id
    clear_user_state(uid)
    set_user_origin(uid, "otp:home")
    store_name, curr = await asyncio.gather(
        db.get_setting("store_name", "SGXCODEX Acc Store"),
        db.get_user_currency(uid),
    )

    try:
        catalog, default_price = await voltx.fetch_live_catalog()
    except Exception:
        catalog, default_price = [], 0.0

    hits_map = {s["code"]: s for s in catalog}
    min_p, max_p = voltx.price_range_inr(catalog, default_price)
    price_disp = fx.fmt_otp_rate(min_p, curr, short=False) if abs(max_p - min_p) < 0.01 else f"{fx.fmt_otp_rate(min_p, curr, short=False)} – {fx.fmt_otp_rate(max_p, curr, short=False)}"
    live_cnt = len(catalog)
    top_svc = catalog[0] if catalog else None
    surge_line = (
        f"\n{pe('bolt', '⚡️')} <b>Hottest Now</b>  ›  <b>{esc(top_svc['name'])}</b> ({pe('fire', '🔥')} {top_svc['hits_15m']} live hits)"
        if top_svc and top_svc.get("hits_15m")
        else ""
    )

    ranked_pop = sorted(
        voltx.POPULAR_SERVICES,
        key=lambda item: (
            -(hits_map.get(item[0], {}).get("score", 0.0)),
            -(hits_map.get(item[0], {}).get("hits_15m", 0)),
        ),
    )
    tbl_rows = []
    rows = []
    for i in range(0, len(ranked_pop), 2):
        row = []
        for code, name, em in ranked_pop[i:i + 2]:
            eid = app_icon_id(code)
            st = hits_map.get(code)
            p_inr = float(st["price_inr"]) if (st and st.get("price_inr") is not None) else await voltx.get_service_price_inr(code)
            p_short = fx.fmt_otp_rate(p_inr, curr, short=True)
            h_n = int((st or {}).get("hits_15m") or 0)
            r_n = int((st or {}).get("range_count") or 0)
            stat_s = f"{pe('fire', '🔥')} <b>{h_n} hits</b>" if h_n else (f"<code>{r_n} routes</code>" if r_n else "Live")
            app_ico = pe(eid or "phone", em)
            tbl_rows.append([f"{app_ico} <b>{esc(name)}</b>", f"<b>{p_short}</b>", stat_s])
            base_lbl = name if eid else f"{em} {name}"
            row.append(btn(base_lbl, cb=f"otp:svc:{code}:1:t", style="primary", icon=eid or PACK_ICONS["phone"]))
        rows.append(row)

    tbl = rich_table(["App", "Rate", "Traffic"], tbl_rows, alignments=["left", "right", "right"])
    surge_html = surge_line.replace("\n", "<br/>")
    text = (
        f"{card_head('bolt', '⚡️', store_name, 'AUTO HIGH-TRAFFIC OTP')}<br/>"
        f"{DIVIDER}"
        f"<blockquote>"
        f"{pe('fire', '🔥')} <b>Live Traffic</b>  ›  <code>{live_cnt} active apps</code>{surge_html}<br/>"
        f"{pe('coin', '🪙')} <b>OTP Rates</b>  ›  <b>{price_disp}</b> / SMS<br/>"
        f"{pe('refresh', '↩️')} <b>Protection</b>  ›  Auto best-route + free swap + 100% auto-refund"
        f"</blockquote>"
        f"{tbl}"
        f"{pe('bolt', '⚡️')} Pick an app below (auto-ranked by live traffic):"
    )

    rows.append([
        btn("Search Live Apps", cb="otp:ss", style="success", icon=ICONS["search"]),
        btn("Other Apps", cb="otp:all:1", style="primary", icon=PACK_ICONS["globe"]),
    ])
    rows.append([btn("Catalog", cb="browse:start", style="danger", icon=ICONS["back"])])
    await edit_and_answer(call, text, kb(rows))


@router.callback_query(F.data.startswith("otp:all:"))
async def cb_otp_all_services(call: CallbackQuery) -> None:
    uid = call.from_user.id
    page = max(1, int(call.data.split(":")[2] or 1))
    set_user_origin(uid, f"otp:all:{page}")
    try:
        (all_services, _), curr = await asyncio.gather(
            voltx.fetch_live_catalog(),
            db.get_user_currency(uid),
        )
    except Exception as e:
        await _show_voltx_error(call, e, "browse:start")
        return

    core_codes = {c for c, _, _ in voltx.POPULAR_SERVICES}
    non_core = [s for s in all_services if s["code"] not in core_codes and s.get("range_count", 0) > 0]
    now_ms = int(time.time() * 1000)
    recent_cutoff_ms = now_ms - 3 * 3600 * 1000
    services = [
        s for s in non_core
        if s.get("hits_15m", 0) > 0 or s.get("hits_5m", 0) > 0 or int(s.get("last_at") or 0) >= recent_cutoff_ms
    ] or non_core
    services.sort(key=lambda s: (-int(s.get("hits_15m") or 0), -int(s.get("hits_5m") or 0), -int(s.get("last_at") or 0), -int(s.get("range_count") or 0)))

    if not services:
        await edit_and_answer(
            call,
            f"{card_head('phone', '📱', 'OTHER APPS')}\n{DIVIDER}\nNo other live-traffic apps active right now — tap Refresh shortly.",
            kb([[btn("Refresh", cb="otp:all:1", style="primary", icon=PACK_ICONS["refresh"]), btn("Catalog", cb="browse:start", style="success", icon=ICONS["back"])]]),
        )
        return

    total = len(services)
    total_pages = max(1, (total + SERVICES_PER_PAGE - 1) // SERVICES_PER_PAGE)
    page = min(page, total_pages)
    slice_s = services[(page - 1) * SERVICES_PER_PAGE: page * SERVICES_PER_PAGE]

    tbl_rows = []
    rows = []
    for i in range(0, len(slice_s), 2):
        row = []
        for s in slice_s[i:i + 2]:
            eid = app_icon_id(s["code"])
            p_val = float(s["price_inr"]) if s.get("price_inr") is not None else 0.0
            p_short = fx.fmt_otp_rate(p_val, curr, short=True)
            app_ico = pe(eid or "phone", "📱")
            stat = f"{pe('fire', '🔥')} <b>{s['hits_15m']} hits</b>" if s.get("hits_15m") else f"<code>{s['range_count']} routes</code>"
            tbl_rows.append([f"{app_ico} <b>{esc(s['name'])}</b>", f"<b>{p_short}</b>", stat])
            row.append(btn(s["name"][:22], cb=f"otp:svc:{s['code']}:1:t", style="primary", icon=eid or PACK_ICONS["phone"]))
        rows.append(row)

    tbl = rich_table(["App", "Rate", "Traffic"], tbl_rows, alignments=["left", "right", "right"])
    text = (
        f"{card_head('globe', '🌐', 'OTHER APPS', f'{total} Live · Pg {page}/{total_pages}')}<br/>"
        f"{DIVIDER}<br/>"
        f"Non-popular apps with active traffic:"
        f"{tbl}"
    )

    if total_pages > 1:
        nav = []
        if page > 1:
            nav.append(btn("‹ Prev", cb=f"otp:all:{page - 1}", style="danger"))
        nav.append(btn(f"{page} / {total_pages}", cb="noop", style="danger"))
        if page < total_pages:
            nav.append(btn("Next ›", cb=f"otp:all:{page + 1}", style="danger"))
        rows.append(nav)

    rows.append([
        btn("Search App", cb="otp:ss", style="primary", icon=ICONS["search"]),
        btn("Catalog", cb="browse:start", style="success", icon=ICONS["back"]),
    ])
    await edit_and_answer(call, text, kb(rows))


@router.callback_query(F.data == "otp:ss")
async def cb_otp_search_svc(call: CallbackQuery) -> None:
    uid = call.from_user.id
    set_user_state(uid, "otp_service_search")
    s_back = _user_search_origin.get(uid, "browse:start")
    text = (
        f"{card_head('search', '🔎', 'SEARCH LIVE OTP SERVICE')}\n"
        f"{DIVIDER}\n"
        f"Send the app name (or code):\n\n"
        f"<code>WhatsApp</code>  ·  <code>Facebook</code>  ·  <code>TikTok</code>  ·  <code>Telegram</code>  ·  <code>IMO</code>"
    )
    await edit_and_answer(call, text, kb([[btn(_origin_label(s_back), cb=s_back, style="success", icon=ICONS["back"])]]))


async def _render_service_countries(
    target: Message,
    uid: int,
    svc: str,
    page: int = 1,
    sort_dir: str = "t",
    edit: bool = True,
    call: Optional[CallbackQuery] = None,
) -> None:
    try:
        (countries, otp_price), (catalog, _), u, curr = await asyncio.gather(
            voltx.fetch_service_countries(svc, sort_dir=sort_dir),
            voltx.fetch_live_catalog(),
            db.get_user(uid),
            db.get_user_currency(uid),
        )
    except Exception as e:
        back_cb = _resolve_svc_back(uid, svc)
        if call is not None:
            await _show_voltx_error(call, e, back_cb)
        else:
            await safe_send(target, f"{pe('warning', '⚠️')} {esc(e)}", kb([_service_back_row(uid, svc)]))
        return

    svc_name = voltx.service_display_name(svc, catalog)
    svc_ico = app_icon_id(svc) or "phone"
    if not countries:
        txt = (
            f"{card_head(svc_ico, '📱', svc_name.upper(), 'NO LIVE TRAFFIC')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>No high-traffic ranges are active for <b>{esc(svc_name)}</b> right now. Check Other Apps for active live routes.</blockquote>"
        )
        mk = kb([
            [btn("Other Apps", cb="otp:all:1", style="primary", icon=PACK_ICONS["globe"])],
            [btn("Catalog", cb="browse:start", style="success", icon=ICONS["back"])],
        ])
        if call is not None:
            await edit_and_answer(call, txt, mk)
        else:
            await safe_send(target, txt, mk)
        return

    total_ranges = sum(c["range_count"] for c in countries)
    total_hits = sum(c["hits"] for c in countries)
    total_pages = max(1, (len(countries) + COUNTRIES_PER_PAGE - 1) // COUNTRIES_PER_PAGE)
    page = max(1, min(page, total_pages))
    _user_svc_view[(uid, svc)] = (page, sort_dir)
    slice_c = countries[(page - 1) * COUNTRIES_PER_PAGE: page * COUNTRIES_PER_PAGE]

    bal = float(u["balance"]) if u else 0.0
    price_disp = fx.fmt_otp_rate(otp_price, curr, short=False)
    fire_ico = pe("fire", "🔥")
    hits_badge = f" · {fire_ico} {total_hits} live hits" if total_hits else ""

    globe_ico = pe("globe", "🌐")
    active_val = f"<code>{total_ranges} ranges</code>  •  {globe_ico} <code>{len(countries)} Regions</code>{hits_badge}"

    top_route_line = ""
    if page == 1 and countries:
        top_c = countries[0]
        top_code = f"{top_c['iso']}{top_c['dial']}" if top_c.get("dial") else top_c["iso"]
        top_stat = f" ({top_c['hits']} hits)" if top_c.get("hits") else f" ({top_c['range_count']} routes)"
        top_flag = pe_flag(top_c["flag"])
        top_route_line = f"<br/>{spec('Top Route', f'{top_flag} <code>{esc(top_code)}</code>{top_stat}')}"

    reg_tbl = rich_table(
        ["Region", "15m Hits", "Routes"],
        [
            [
                f"{pe_flag(c['flag'])} <code>{esc(c['iso'] + (c['dial'] or ''))}</code>",
                f"{pe('fire', '🔥')} <b>{c['hits']}h</b>" if c["hits"] > 0 else "—",
                f"<code>{c['range_count']}</code>",
            ]
            for c in slice_c
        ],
        alignments=["left", "right", "right"],
    )

    text = (
        f"{card_head(svc_ico, '📱', svc_name.upper(), 'HIGH TRAFFIC')}<br/>"
        f"{DIVIDER}"
        f"<blockquote>"
        f"{spec('Wallet', f'<code>{fx.fmt_money(bal, curr)}</code>')}<br/>"
        f"{spec('Rate', f'<b>{price_disp}</b> per SMS')}<br/>"
        f"{spec('Active', active_val)}{top_route_line}<br/>"
        f"{spec('Page', f'<code>{page} / {total_pages}</code>')}"
        f"</blockquote>"
        f"{reg_tbl}"
    )

    rows = []
    if page == 1 and countries:
        rows.append([
            btn("Auto Best", cb=f"otp:b:{svc}:BEST:auto", style="success", icon=PACK_ICONS["bolt"])
        ])

    for i in range(0, len(slice_c), 2):
        row = []
        for c in slice_c[i:i + 2]:
            f_eid = flag_icon_id(c["flag"])
            code_part = f"{c['iso']}{c['dial']}" if c["dial"] else c["iso"]
            row.append(btn(code_part, cb=f"otp:c:{svc}:{c['country_id']}", style="primary", icon=f_eid or PACK_ICONS["globe"]))
        rows.append(row)

    if total_pages > 1:
        win = 6
        start_p = max(1, page - 2)
        end_p = min(total_pages, start_p + win - 1)
        start_p = max(1, end_p - win + 1)
        rows.append([
            btn(f"[{p}]" if p == page else str(p), cb=f"otp:svc:{svc}:{p}:{sort_dir}", style="danger")
            for p in range(start_p, end_p + 1)
        ])

    next_sort = "a" if sort_dir == "t" else "t"
    rows.append([
        btn("Find Country", cb=f"otp:cs:{svc}", style="primary", icon=ICONS["search"]),
        btn(f"Sort: {_sort_label(sort_dir)}", cb=f"otp:svc:{svc}:1:{next_sort}", style="primary", icon=ICONS["sort"]),
    ])
    rows.append(_service_back_row(uid, svc))

    mk = kb(rows)
    if call is not None:
        await edit_and_answer(call, text, mk)
    elif edit:
        await safe_edit(target, text, mk)
    else:
        await safe_send(target, text, mk)


async def show_service_countries_msg(message: Message, svc: str) -> None:
    clear_user_state(message.from_user.id)
    await _render_service_countries(message, message.from_user.id, svc, 1, "t", edit=False)


async def show_range_detail_msg(message: Message, svc: str, iso: str, rid: str = "") -> None:
    clear_user_state(message.from_user.id)
    await _render_country_detail(message, message.from_user.id, svc, iso, rid=rid, edit=False)


@router.callback_query(F.data.startswith("otp:svc:"))
async def cb_otp_service_countries(call: CallbackQuery) -> None:
    parts = call.data.split(":")
    svc = parts[2]
    page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 1
    sort_dir = parts[4] if len(parts) > 4 else "t"
    clear_user_state(call.from_user.id)
    await _render_service_countries(call.message, call.from_user.id, svc, page, sort_dir, call=call)


@router.callback_query(F.data.startswith("otp:cs:"))
async def cb_otp_country_search(call: CallbackQuery) -> None:
    uid = call.from_user.id
    svc = call.data.split(":")[2]
    set_user_state(uid, "otp_country_search", {"svc": svc})
    svc_pg, svc_sort = _user_svc_view.get((uid, svc), (1, "t"))
    text = (
        f"{card_head('search', '🔎', 'FIND COUNTRY')}\n"
        f"{DIVIDER}\n"
        f"Type a country name, ISO code, or dial code:\n\n"
        f"<code>Madagascar</code>  ·  <code>DE</code>  ·  <code>+228</code>  ·  <code>Togo</code>"
    )
    await edit_and_answer(call, text, kb([[btn("Back", cb=f"otp:svc:{svc}:{svc_pg}:{svc_sort}", style="success", icon=ICONS["back"])]]))


async def _render_country_detail(
    target: Message,
    uid: int,
    svc: str,
    iso: str,
    rid: str = "",
    edit: bool = True,
    call: Optional[CallbackQuery] = None,
) -> None:
    try:
        (countries, otp_price), (catalog, _), curr = await asyncio.gather(
            voltx.fetch_service_countries(svc),
            voltx.fetch_live_catalog(),
            db.get_user_currency(uid),
        )
    except Exception as e:
        if call is not None:
            await _show_voltx_error(call, e, f"otp:svc:{svc}:1:t")
        else:
            await safe_send(target, f"{pe('warning', '⚠️')} {esc(e)}", kb([[btn("Back", cb=f"otp:svc:{svc}:1:t", style="success", icon=ICONS["back"])]]))
        return

    c = next((x for x in countries if x["country_id"].upper() == iso.upper()), None)
    if not c:
        if call is not None:
            await safe_answer(call, "Country range no longer active — pick another!", show_alert=True)
        await _render_service_countries(target, uid, svc, edit=edit, call=call)
        return

    svc_name = voltx.service_display_name(svc, catalog)
    svc_ico = app_icon_id(svc) or "phone"
    dial_s = f" ({c['iso']}{c['dial']})" if c["dial"] else ""
    region_s = f"{pe_flag(c['flag'])} {esc(c['name'])}{dial_s}"
    price_disp = fx.fmt_otp_rate(otp_price, curr, short=False)
    best_r = c["ranges"][0]
    c_hits = c["hits"]
    c_rcnt = c["range_count"]
    picked_r = next((r for r in c["ranges"] if rid and r["rid"] == rid), None)
    shown_r = picked_r or best_r
    range_spec_lbl = "Target Range" if (picked_r and picked_r["rid"] != best_r["rid"]) else "Best Range"
    range_spec_val = shown_r["label"]
    buy_rid = picked_r["rid"] if picked_r else "auto"
    fire_ico = pe("fire", "🔥")
    hits_line = f"{spec('Live Hits (15m)', f'{fire_ico} <b>{c_hits} hits</b>')}\n" if c_hits > 0 else ""

    text = (
        f"{card_head(svc_ico, '📱', svc_name.upper(), c['iso'])}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Region', region_s)}\n"
        f"{spec('Active Ranges', f'<code>{c_rcnt}</code> live routes')}\n"
        f"{hits_line}"
        f"{spec(range_spec_lbl, f'<code>{esc(range_spec_val)}</code>')}\n"
        f"{spec('Price', f'<b>{price_disp}</b>')}\n"
        f"{spec('Protection', 'Free Swap + Auto-Refund (30m)')}"
        f"</blockquote>\n"
        f"<i>Tap <b>Get Best Number</b> to allocate immediately from the top traffic range.</i>"
    )

    rows = [[btn("Get Best Number", cb=f"otp:b:{svc}:{c['country_id']}:{buy_rid}", style="success", icon=PACK_ICONS["bolt"])]]
    if c["range_count"] > 1:
        rows.append([btn(f"Choose Range ({c['range_count']} routes)", cb=f"otp:r:{svc}:{c['country_id']}", style="primary", icon=PACK_ICONS["signal"])])
    svc_pg, svc_sort = _user_svc_view.get((uid, svc), (1, "t"))
    rows.append([btn("Countries", cb=f"otp:svc:{svc}:{svc_pg}:{svc_sort}", style="primary", icon=ICONS["back"])])
    mk = kb(rows)
    if call is not None:
        await edit_and_answer(call, text, mk)
    elif edit:
        await safe_edit(target, text, mk)
    else:
        await safe_send(target, text, mk)


@router.callback_query(F.data.startswith("otp:c:"))
async def cb_otp_country_detail(call: CallbackQuery) -> None:
    uid = call.from_user.id
    _, _, svc, iso = call.data.split(":", 3)
    await _render_country_detail(call.message, uid, svc, iso, edit=True, call=call)


@router.callback_query(F.data.startswith("otp:r:"))
async def cb_otp_ranges(call: CallbackQuery) -> None:
    uid = call.from_user.id
    _, _, svc, iso = call.data.split(":", 3)
    try:
        (countries, otp_price), curr = await asyncio.gather(
            voltx.fetch_service_countries(svc),
            db.get_user_currency(uid),
        )
    except Exception as e:
        await _show_voltx_error(call, e, f"otp:c:{svc}:{iso}")
        return

    c = next((x for x in countries if x["country_id"] == iso), None)
    if not c:
        await safe_answer(call, "Country unavailable.", show_alert=True)
        return

    price_disp = fx.fmt_otp_rate(otp_price, curr, short=False)
    c_name_up = c["name"].upper()
    rng_ico = app_icon_id(svc) or flag_icon_id(c["flag"]) or "signal"
    shown_ranges = c["ranges"][:16]
    tbl = rich_table(
        ["Range Prefix", "Live Status"],
        [
            [
                f"<code>{esc(r['label'])}</code>",
                f"{pe('fire', '🔥')} <b>{r['hits']} hits</b>" if r["hits"] > 0 else "Active",
            ]
            for r in shown_ranges
        ],
        alignments=["left", "right"],
    )
    text = (
        f"{card_head(rng_ico, '📶', f'{c_name_up} RANGES', 'HIGH TRAFFIC FIRST')}<br/>"
        f"{DIVIDER}"
        f"<blockquote>{spec('Price', f'<b>{price_disp}</b> per SMS')}</blockquote>"
        f"{tbl}"
        f"Select a range prefix:"
    )
    rows = []
    for i in range(0, len(shown_ranges), 2):
        row = []
        for r in shown_ranges[i:i + 2]:
            row.append(btn(r["label"], cb=f"otp:b:{svc}:{iso}:{r['rid']}", style="primary", icon=PACK_ICONS["bolt"] if r["hits"] > 0 else PACK_ICONS["signal"]))
        rows.append(row)
    rows.append([btn("Back", cb=f"otp:c:{svc}:{iso}", style="success", icon=ICONS["back"])])
    await edit_and_answer(call, text, kb(rows))


async def _poll_otp_sms(
    bot: Bot,
    chat_id: int,
    message_id: int,
    otp_oid: int,
    act_id: str,
    user_id: int,
    price: float,
    phone: str,
    no_plus: str,
    national: str,
    country_name: str,
    svc_code: str,
    svc_name: str,
    curr: str,
    seen_ids: set[str],
    alloc_ms: int,
) -> None:
    try:
        deadline = time.time() + 1800.0
        while time.time() < deadline:
            await asyncio.sleep(4.0)
            conn = await db.get_db()
            cur = await conn.execute("SELECT status, phone FROM otp_orders WHERE id = ?", (otp_oid,))
            row = await cur.fetchone()
            if not row or row["status"] != "pending":
                return

            try:
                res = await voltx.check_otp_for_number(no_plus, national, seen_ids=seen_ids, min_time_ms=alloc_ms)
            except Exception:
                continue

            if res and res.get("code"):
                code = res["code"]
                full_msg = res.get("message") or code
                voltx.record_range_success(svc_code, row["provider_id"] if "provider_id" in row.keys() else "")
                await conn.execute("UPDATE otp_orders SET status = 'completed', code = ? WHERE id = ?", (code, otp_oid))
                await conn.execute(
                    "UPDATE orders SET status = 'completed', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
                    (f"Phone: {phone}\nService: {svc_name}\nOTP: {code}\nSMS: {full_msg[:200]}", user_id, f"vtx:{act_id}"),
                )
                await conn.commit()
                await post_sale_log(
                    bot=bot,
                    order_label=f"otp{otp_oid}",
                    server_label=f"OTP · {svc_name}",
                    country_label=country_name,
                    phone_raw=phone,
                    amount_inr=price,
                    buyer_id=user_id,
                    is_whatsapp=(svc_code == "wa"),
                )
                asyncio.create_task(
                    post_live_user_otp_hit(
                        bot=bot,
                        svc_code=svc_code,
                        svc_name=svc_name,
                        phone_raw=phone,
                        otp_code=code,
                        rid=(row["provider_id"] if "provider_id" in row.keys() else "") or "",
                    )
                )
                svc_ico = app_icon_id(svc_code) or "check"
                text = (
                    f"{pe(svc_ico, '✅')} <b>{mbold(f'{svc_name.upper()} OTP RECEIVED')}</b>\n"
                    f"{DIVIDER}\n"
                    f"<blockquote>"
                    f"{spec('Service', esc(svc_name))}\n"
                    f"{spec('Country', esc(country_name))}\n"
                    f"{spec('Number', f'<code>{esc(phone)}</code>')}\n"
                    f"{spec('Code', f'<code>{esc(code)}</code>')}\n"
                    f"{spec('SMS', f'<code>{esc(full_msg[:180])}</code>')}"
                    f"</blockquote>"
                )
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id,
                        message_id=message_id,
                        text=text,
                        parse_mode="HTML",
                        reply_markup=kb([
                            [btn(f"Copy Code: {code}", copy_text=code, style="success", icon=PACK_ICONS["check"])],
                            [btn("Buy Another", cb=f"otp:svc:{svc_code}:1:t", style="primary"), btn("Main Menu", cb="menu:main", style="success", icon=ICONS["back"])],
                        ]),
                    )
                except Exception:
                    pass
                return

        # Expired after 30m -> auto-refund + mask number
        conn = await db.get_db()
        cur = await conn.execute("SELECT status, provider_id FROM otp_orders WHERE id = ?", (otp_oid,))
        row = await cur.fetchone()
        if row and row["status"] == "pending":
            voltx.record_range_miss(svc_code, row["provider_id"] or "")
            masked_dd = f"Phone: {mask_phone(phone)}\nService: {svc_name}\nStatus: Expired (Refunded)"
            await conn.execute("UPDATE otp_orders SET status = 'expired' WHERE id = ?", (otp_oid,))
            await conn.execute(
                "UPDATE orders SET status = 'refunded', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
                (masked_dd, user_id, f"vtx:{act_id}"),
            )
            await conn.commit()
            if price > 0:
                await db.adjust_balance(user_id, price, "refund", "otp_expired", act_id, add_spent=-price)
            asyncio.create_task(
                post_refund_log(
                    bot=bot,
                    order_label=f"otp{otp_oid}",
                    server_label=f"OTP · {svc_name}",
                    country_label=country_name,
                    phone_raw=phone,
                    amount_inr=price,
                    buyer_id=user_id,
                    reason="30m Timeout (Auto-Refund)",
                    svc_code=svc_code,
                )
            )
            refund_note = f"<b>{fx.fmt_money(price, curr)}</b> refunded to your wallet." if price > 0 else "Free OTP — no wallet charge was deducted."
            try:
                await bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=(
                        f"{pe('clock', '⏱')} <b>Number Expired</b>\n\n"
                        f"No SMS arrived in 30 minutes for <code>{esc(mask_phone(phone))}</code>.\n"
                        f"{refund_note}"
                    ),
                    parse_mode="HTML",
                    reply_markup=kb([[btn("Try Another Range", cb=f"otp:svc:{svc_code}:1:t", style="primary"), btn("Main Menu", cb="menu:main", style="success")]]),
                )
            except Exception:
                pass
    finally:
        _active_otp_tasks.pop(otp_oid, None)


def _active_card_text(
    svc_name: str,
    c_flag: str,
    c_name: str,
    phone: str,
    rid: str,
    operator: str,
    price: float,
    curr: str,
    swaps_left: int,
    svc_code: str = "",
) -> str:
    region_s = f"{pe_flag(c_flag)} {esc(c_name)}" if c_flag else esc(c_name)
    op_line = f"{spec('Operator', esc(operator))}\n" if operator else ""
    svc_ico = app_icon_id(svc_code) or "phone"
    return (
        f"{card_head(svc_ico, '📱', f'{svc_name.upper()} NUMBER ACTIVE')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Region', region_s)}\n"
        f"{op_line}"
        f"{spec('Range', f'<code>{esc(rid)}XXX</code>')}\n"
        f"{spec('Number', f'<code>{esc(phone)}</code>')}\n"
        f"{spec('Price', f'<b>{fx.fmt_otp_rate(price, curr, short=False)}</b>')}\n"
        f"{spec('Swaps Left', f'<code>{swaps_left}</code>')}\n"
        f"{spec('Timeout', '30 minutes (auto-refund if no SMS)')}"
        f"</blockquote>\n"
        f"{pe('clock', '⏳')} <i>Send the OTP to this number now — code appears here automatically.</i>"
    )


def _active_card_kb(otp_oid: int, phone: str = "", svc_code: str = ""):
    rows = []
    if phone:
        rows.append([btn(phone, copy_text=phone, style="primary", icon=app_icon_id(svc_code) or PACK_ICONS["phone"])])
    rows.extend([
        [
            btn("Check SMS Now", cb=f"otp:chk:{otp_oid}", style="primary", icon=PACK_ICONS["refresh"]),
            btn("Swap Number", cb=f"otp:swap:{otp_oid}", style="success", icon=PACK_ICONS["bolt"]),
        ],
        [btn("Cancel & Refund", cb=f"otp:can:{otp_oid}", style="danger", icon=PACK_ICONS["cross"])],
    ])
    return kb(rows)


@router.callback_query(F.data.startswith("otp:b:"))
async def cb_otp_buy(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    _, _, svc, iso_arg, rid_arg = call.data.split(":", 4)
    curr, u = await asyncio.gather(db.get_user_currency(uid), db.get_user(uid))

    try:
        (countries, otp_price), (catalog, _) = await asyncio.gather(
            voltx.fetch_service_countries(svc),
            voltx.fetch_live_catalog(),
        )
    except Exception as e:
        await _show_voltx_error(call, e, f"otp:svc:{svc}:1:t")
        return

    if not countries:
        await safe_answer(call, "No live ranges active right now.", show_alert=True)
        return

    if iso_arg == "BEST":
        # Collect top live ranges across highest-traffic countries automatically
        svc_obj = next((s for s in catalog if s["code"] == svc), None)
        candidates = list((svc_obj or {}).get("ranges") or [])
        if not candidates:
            for co in countries[:5]:
                candidates.extend(co.get("ranges") or [])
        c = countries[0]
    else:
        c = next((x for x in countries if x["country_id"] == iso_arg), None)
        if not c:
            await safe_answer(call, "Country range no longer active.", show_alert=True)
            return
        candidates = list(c["ranges"]) if rid_arg == "auto" else [{"rid": rid_arg, "iso": c["iso"], "country_name": c["name"], "flag": c["flag"]}]

    bal = float(u["balance"]) if u else 0.0
    if otp_price > 0:
        if bal < otp_price:
            await safe_answer(call, f"Insufficient balance ({fx.fmt_money(bal, curr)}). Need {fx.fmt_money(otp_price, curr)}.", show_alert=True)
            return

        ok = await db.adjust_balance(uid, -otp_price, "purchase", f"otp_{svc}", f"{iso_arg}:{rid_arg}", add_spent=otp_price)
        if not ok:
            await safe_answer(call, "Insufficient balance.", show_alert=True)
            return

    try:
        alloc = await voltx.allocate_number(candidates, max_attempts=6)
    except Exception as e:
        if otp_price > 0:
            await db.adjust_balance(uid, otp_price, "refund", "otp_buy_fail", f"{iso_arg}:{rid_arg}", add_spent=-otp_price)
        svc_disp = voltx.service_display_name(svc, catalog)
        asyncio.create_task(
            post_refund_log(
                bot=bot,
                order_label="PreCheck",
                server_label=f"OTP · {svc_disp}",
                country_label=c["name"],
                phone_raw="Not Assigned",
                amount_inr=otp_price,
                buyer_id=uid,
                reason=f"Allocation failed ({getattr(e, 'code', None) or 'No stock'})",
                svc_code=svc,
            )
        )
        back_dest = f"otp:svc:{svc}:1:t" if iso_arg == "BEST" else f"otp:c:{svc}:{iso_arg}"
        await _show_voltx_error(call, e, back_dest)
        return

    now = int(time.time())
    used_rid = alloc["rid"]
    actual_iso = alloc.get("iso") or c["iso"]
    actual_cname = alloc.get("country") or c["name"]
    actual_flag = alloc.get("flag") or c["flag"]
    act_id = f"vx_{now}_{uid}_{used_rid}"
    phone = alloc["phone"]
    svc_name = voltx.service_display_name(svc, catalog)

    conn = await db.get_db()
    cur = await conn.execute(
        "INSERT INTO otp_orders(user_id, service_code, service_name, activation_id, country_id, country_name, provider_id, phone, price_inr, status, expires_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
        (uid, svc, svc_name, act_id, actual_iso, actual_cname, used_rid, phone, otp_price, now + 1800, now),
    )
    otp_oid = cur.lastrowid
    await conn.execute(
        "INSERT INTO orders(user_id, category, country_code, country_name, item_ref, price_inr, status, delivery_data, created_at) VALUES (?, ?, ?, ?, ?, ?, 'waiting_code', ?, ?)",
        (uid, f"OTP · {svc_name}", actual_iso, actual_cname, f"vtx:{act_id}", otp_price, f"Phone: {phone}\nService: {svc_name}\nRange: {used_rid}XXX", now),
    )
    await conn.commit()

    _live_sessions[otp_oid] = {
        "seen_ids": alloc["seen_ids"],
        "alloc_ms": alloc["alloc_ms"],
        "no_plus": alloc["no_plus"],
        "national": alloc["national"],
        "iso_mode": iso_arg,
        "used_rids": {used_rid},
        "swaps": 0,
        "last_swap_ts": 0.0,
        "operator": alloc["operator"],
        "flag": actual_flag,
    }

    text = _active_card_text(
        svc_name, actual_flag, actual_cname, phone, used_rid, alloc["operator"], otp_price, curr, MAX_SWAPS_PER_ORDER, svc_code=svc
    )
    sent = await safe_edit(call.message, text, _active_card_kb(otp_oid, phone, svc))
    task = asyncio.create_task(
        _poll_otp_sms(
            bot, sent.chat.id, sent.message_id, otp_oid, act_id, uid, otp_price,
            phone, alloc["no_plus"], alloc["national"], actual_cname, svc, svc_name, curr,
            alloc["seen_ids"], alloc["alloc_ms"],
        )
    )
    _active_otp_tasks[otp_oid] = task
    asyncio.create_task(
        post_buy_log(
            bot=bot,
            order_label=f"otp{otp_oid}",
            server_label=f"OTP · {svc_name}",
            country_label=actual_cname,
            phone_raw=phone,
            amount_inr=otp_price,
            buyer_id=uid,
            svc_code=svc,
        )
    )
    await safe_answer(call, "Number issued!")


@router.callback_query(F.data.startswith("otp:chk:"))
async def cb_otp_check_now(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    otp_oid = int(call.data.split(":")[2])
    conn = await db.get_db()
    cur = await conn.execute("SELECT * FROM otp_orders WHERE id = ? AND user_id = ?", (otp_oid, uid))
    row = await cur.fetchone()
    if not row:
        await safe_answer(call, "Order not found.", show_alert=True)
        return
    if row["status"] != "pending":
        await safe_answer(call, f"Order already {row['status']}.", show_alert=True)
        return

    sess = _live_sessions.get(otp_oid, {})
    no_plus = sess.get("no_plus") or _digits_only(row["phone"])
    national = sess.get("national") or (no_plus[-7:] if len(no_plus) >= 7 else no_plus)
    seen_ids = sess.get("seen_ids") or set()
    alloc_ms = sess.get("alloc_ms") or ((int(row["created_at"]) - 15) * 1000)

    try:
        res = await voltx.check_otp_for_number(no_plus, national, seen_ids=seen_ids, min_time_ms=alloc_ms)
    except Exception as e:
        await safe_answer(call, f"Check error: {e}", show_alert=True)
        return

    if res and res.get("code"):
        code = res["code"]
        full_msg = res.get("message") or code
        voltx.record_range_success(row["service_code"], row["provider_id"] or "")
        act_id = row["activation_id"]
        old_task = _active_otp_tasks.pop(otp_oid, None)
        if old_task:
            old_task.cancel()

        await conn.execute("UPDATE otp_orders SET status = 'completed', code = ? WHERE id = ?", (code, otp_oid))
        await conn.execute(
            "UPDATE orders SET status = 'completed', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
            (f"Phone: {row['phone']}\nService: {row['service_name']}\nOTP: {code}\nSMS: {full_msg[:200]}", uid, f"vtx:{act_id}"),
        )
        await conn.commit()
        await post_sale_log(
            bot=bot,
            order_label=f"otp{otp_oid}",
            server_label=f"OTP · {row['service_name']}",
            country_label=row["country_name"],
            phone_raw=row["phone"],
            amount_inr=float(row["price_inr"]),
            buyer_id=uid,
            is_whatsapp=(row["service_code"] == "wa"),
        )
        asyncio.create_task(
            post_live_user_otp_hit(
                bot=bot,
                svc_code=row["service_code"],
                svc_name=row["service_name"],
                phone_raw=row["phone"],
                otp_code=code,
                rid=row["provider_id"] or "",
            )
        )
        phone_s = f"<code>{esc(row['phone'])}</code>"
        svc_ico = app_icon_id(row["service_code"]) or "check"
        r_svc_up = row["service_name"].upper()
        text = (
            f"{pe(svc_ico, '✅')} <b>{mbold(f'{r_svc_up} OTP RECEIVED')}</b>\n"
            f"{DIVIDER}\n"
            f"<blockquote>"
            f"{spec('Service', esc(row['service_name']))}\n"
            f"{spec('Country', esc(row['country_name']))}\n"
            f"{spec('Number', phone_s)}\n"
            f"{spec('Code', f'<code>{esc(code)}</code>')}\n"
            f"{spec('SMS', f'<code>{esc(full_msg[:180])}</code>')}"
            f"</blockquote>"
        )
        await edit_and_answer(
            call,
            text,
            kb([
                [btn(f"Copy Code: {code}", copy_text=code, style="success", icon=PACK_ICONS["check"])],
                [btn("Buy Another", cb=f"otp:svc:{row['service_code']}:1:t", style="primary"), btn("Main Menu", cb="menu:main", style="success", icon=ICONS["back"])],
            ]),
            answer_text=f"Code: {code}",
        )
        return

    await safe_answer(call, "No SMS yet — keep waiting or try Swap Number if number is restricted.", show_alert=False)


@router.callback_query(F.data.startswith("otp:swap:"))
async def cb_otp_swap(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    otp_oid = int(call.data.split(":")[2])
    conn = await db.get_db()
    cur = await conn.execute("SELECT * FROM otp_orders WHERE id = ? AND user_id = ?", (otp_oid, uid))
    row = await cur.fetchone()
    if not row or row["status"] != "pending":
        await safe_answer(call, "This order is no longer active.", show_alert=True)
        return

    sess = _live_sessions.setdefault(otp_oid, {"swaps": 0, "last_swap_ts": 0.0})
    if time.time() - sess.get("last_swap_ts", 0.0) < 2.0:
        await safe_answer(call, "Wait 2 seconds before swapping again.", show_alert=False)
        return
    if sess.get("swaps", 0) >= MAX_SWAPS_PER_ORDER:
        await safe_answer(call, "Max free swaps reached — cancel for refund or wait for SMS.", show_alert=True)
        return

    # Ensure no SMS already arrived on current number
    no_plus_old = sess.get("no_plus") or _digits_only(row["phone"])
    nat_old = sess.get("national") or (no_plus_old[-7:] if len(no_plus_old) >= 7 else no_plus_old)
    try:
        chk = await voltx.check_otp_for_number(
            no_plus_old, nat_old, seen_ids=sess.get("seen_ids") or set(),
            min_time_ms=sess.get("alloc_ms") or ((int(row["created_at"]) - 15) * 1000),
        )
        if chk and chk.get("code"):
            await safe_answer(call, f"OTP already arrived ({chk['code']}) — tap Check SMS Now!", show_alert=True)
            return
    except Exception:
        pass

    # Pull fresh live-ranked ranges dynamically so traffic shifts are followed automatically!
    svc = row["service_code"]
    iso_mode = sess.get("iso_mode") or row["country_id"]
    voltx.record_range_miss(svc, row["provider_id"] or "")
    used_rids: set[str] = sess.setdefault("used_rids", {row["provider_id"]})
    used_rids.add(row["provider_id"])

    try:
        (countries, _), (catalog, _) = await asyncio.gather(
            voltx.fetch_service_countries(svc),
            voltx.fetch_live_catalog(),
        )
        if iso_mode == "BEST":
            svc_obj = next((s for s in catalog if s["code"] == svc), None)
            candidates = list((svc_obj or {}).get("ranges") or [])
        else:
            co = next((x for x in countries if x["country_id"] == row["country_id"]), None)
            candidates = list((co or {}).get("ranges") or [])
        if not candidates:
            candidates = [{"rid": row["provider_id"], "iso": row["country_id"], "country_name": row["country_name"], "flag": sess.get("flag", "")}]
        # Prefer unseen high-traffic ranges first, reset rotation once all tried
        unseen = [x for x in candidates if x["rid"] not in used_rids]
        if not unseen:
            used_rids.clear()
            used_rids.add(row["provider_id"])
        alloc = await voltx.allocate_number(candidates, exclude_rids=used_rids, max_attempts=6)
    except Exception as e:
        await safe_answer(call, f"Swap unavailable: {e}", show_alert=True)
        return

    old_task = _active_otp_tasks.pop(otp_oid, None)
    if old_task:
        old_task.cancel()

    new_phone = alloc["phone"]
    used_rid = alloc["rid"]
    used_rids.add(used_rid)
    new_iso = alloc.get("iso") or row["country_id"]
    new_cname = alloc.get("country") or row["country_name"]
    new_flag = alloc.get("flag") or sess.get("flag") or ""
    swaps_used = sess.get("swaps", 0) + 1
    sess.update({
        "seen_ids": alloc["seen_ids"],
        "alloc_ms": alloc["alloc_ms"],
        "no_plus": alloc["no_plus"],
        "national": alloc["national"],
        "swaps": swaps_used,
        "last_swap_ts": time.time(),
        "operator": alloc["operator"],
        "flag": new_flag,
    })

    await conn.execute(
        "UPDATE otp_orders SET phone = ?, provider_id = ?, country_id = ?, country_name = ?, expires_at = ? WHERE id = ?",
        (new_phone, used_rid, new_iso, new_cname, int(time.time()) + 1800, otp_oid),
    )
    await conn.execute(
        "UPDATE orders SET country_code = ?, country_name = ?, delivery_data = ? WHERE user_id = ? AND item_ref = ?",
        (new_iso, new_cname, f"Phone: {new_phone}\nService: {row['service_name']}\nRange: {used_rid}XXX", uid, f"vtx:{row['activation_id']}"),
    )
    await conn.commit()

    curr = await db.get_user_currency(uid)
    text = _active_card_text(
        row["service_name"], new_flag, new_cname, new_phone, used_rid,
        alloc["operator"], float(row["price_inr"]), curr, max(0, MAX_SWAPS_PER_ORDER - swaps_used),
        svc_code=row["service_code"],
    )
    sent = await safe_edit(call.message, text, _active_card_kb(otp_oid, new_phone, row["service_code"]))
    task = asyncio.create_task(
        _poll_otp_sms(
            bot, sent.chat.id, sent.message_id, otp_oid, row["activation_id"], uid, float(row["price_inr"]),
            new_phone, alloc["no_plus"], alloc["national"], new_cname, row["service_code"],
            row["service_name"], curr, alloc["seen_ids"], alloc["alloc_ms"],
        )
    )
    _active_otp_tasks[otp_oid] = task
    await safe_answer(call, f"Swapped! New route ({used_rid}XXX)")


@router.callback_query(F.data.startswith("otp:can:"))
async def cb_otp_cancel(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    otp_oid = int(call.data.split(":")[2])
    conn = await db.get_db()
    cur = await conn.execute("SELECT * FROM otp_orders WHERE id = ? AND user_id = ?", (otp_oid, uid))
    row = await cur.fetchone()
    if not row or row["status"] != "pending":
        await safe_answer(call, "Cannot cancel this order anymore.", show_alert=True)
        return

    sess = _live_sessions.get(otp_oid, {})
    no_plus = sess.get("no_plus") or _digits_only(row["phone"])
    nat = sess.get("national") or (no_plus[-7:] if len(no_plus) >= 7 else no_plus)
    try:
        chk = await voltx.check_otp_for_number(
            no_plus, nat, seen_ids=sess.get("seen_ids") or set(),
            min_time_ms=sess.get("alloc_ms") or ((int(row["created_at"]) - 15) * 1000),
        )
        if chk and chk.get("code"):
            await safe_answer(call, f"Code already arrived ({chk['code']}) — tap Check SMS Now!", show_alert=True)
            return
    except Exception:
        pass

    old_task = _active_otp_tasks.pop(otp_oid, None)
    if old_task:
        old_task.cancel()
    _live_sessions.pop(otp_oid, None)
    voltx.record_range_miss(row["service_code"], row["provider_id"] or "")

    masked_dd = f"Phone: {mask_phone(row['phone'])}\nService: {row['service_name']}\nStatus: Cancelled (Refunded)"
    await conn.execute("UPDATE otp_orders SET status = 'cancelled' WHERE id = ?", (otp_oid,))
    await conn.execute(
        "UPDATE orders SET status = 'refunded', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
        (masked_dd, uid, f"vtx:{row['activation_id']}"),
    )
    await conn.commit()

    price = float(row["price_inr"])
    curr = await db.get_user_currency(uid)
    if price > 0:
        await db.adjust_balance(uid, price, "refund", "otp_cancel", row["activation_id"], add_spent=-price)
    asyncio.create_task(
        post_refund_log(
            bot=bot,
            order_label=f"otp{otp_oid}",
            server_label=f"OTP · {row['service_name']}",
            country_label=row["country_name"],
            phone_raw=row["phone"],
            amount_inr=price,
            buyer_id=uid,
            reason="Cancelled by user",
            svc_code=row["service_code"],
        )
    )

    can_note = f"<b>{fx.fmt_money(price, curr)}</b> refunded to your wallet." if price > 0 else "Free OTP — no wallet charge was deducted."
    await edit_and_answer(
        call,
        f"{pe('check', '✅')} <b>Order Cancelled</b>\n\n{can_note}",
        kb([
            [btn("Buy Another", cb=f"otp:svc:{row['service_code']}:1:t", style="primary"), btn("Catalog", cb="browse:start", style="success", icon=ICONS["back"])],
            [btn("Main Menu", cb="menu:main", style="danger", icon=ICONS["back"])],
        ]),
        answer_text="Refunded!",
    )


async def handle_otp_text(message: Message, state: dict) -> bool:
    uid = message.from_user.id
    mode = state.get("mode", "")
    raw = (message.text or "").strip()

    if mode == "otp_service_search":
        clear_user_state(uid)
        q = raw.lower()
        s_back = _user_search_origin.get(uid, "browse:start")
        s_lbl = _origin_label(s_back)
        try:
            svcs, _ = await voltx.fetch_live_catalog()
        except Exception as e:
            await safe_send(message, f"{pe('warning', '⚠️')} {esc(e)}", kb([[btn(s_lbl, cb=s_back, style="success", icon=ICONS["back"])]]))
            return True

        matched = [s for s in svcs if q in s["name"].lower() or q == s["code"].lower()][:16]
        if not matched:
            await safe_send(
                message,
                f"No live high-traffic OTP service matched <code>{esc(raw)}</code>.",
                kb([[btn("Search Again", cb="otp:ss", style="primary", icon=ICONS["search"]), btn(s_lbl, cb=s_back, style="success", icon=ICONS["back"])]]),
            )
            return True

        curr = await db.get_user_currency(uid)
        tbl = rich_table(
            ["App", "Rate", "Traffic"],
            [
                [
                    f"{pe(app_icon_id(s['code']) or 'phone', '📱')} <b>{esc(s['name'])}</b>",
                    f"<b>{fx.fmt_otp_rate(float(s['price_inr']) if s.get('price_inr') is not None else 0.0, curr, short=True)}</b>",
                    f"{pe('fire', '🔥')} <b>{s['hits_15m']} hits</b>" if s.get("hits_15m") else f"<code>{s['range_count']} routes</code>",
                ]
                for s in matched
            ],
            alignments=["left", "right", "right"],
        )
        rows = []
        for i in range(0, len(matched), 2):
            rows.append([
                btn(
                    s["name"][:22],
                    cb=f"otp:svc:{s['code']}:1:t",
                    style="primary",
                    icon=app_icon_id(s["code"]) or PACK_ICONS["phone"],
                )
                for s in matched[i:i + 2]
            ])
        rows.append([btn(s_lbl, cb=s_back, style="success", icon=ICONS["back"])])
        await safe_send(message, f"<b>{mbold('LIVE OTP SERVICE RESULTS')}</b><br/>{DIVIDER}<br/>Matches for <code>{esc(raw)}</code>:{tbl}", kb(rows))
        return True

    if mode == "otp_country_search":
        svc = state.get("data", {}).get("svc", "wa")
        clear_user_state(uid)
        svc_pg, svc_sort = _user_svc_view.get((uid, svc), (1, "t"))
        q = raw.lower()
        q_digits = q.lstrip("+")
        try:
            countries, _ = await voltx.fetch_service_countries(svc)
        except Exception as e:
            await safe_send(message, f"{pe('warning', '⚠️')} {esc(e)}", kb([[btn("Back", cb=f"otp:svc:{svc}:{svc_pg}:{svc_sort}", style="success", icon=ICONS["back"])]]))
            return True

        matched = [
            c for c in countries
            if q in c["name"].lower()
            or q == c["iso"].lower()
            or (c["dial"] and q_digits == c["dial"].lstrip("+"))
        ][:16]
        if not matched:
            await safe_send(
                message,
                f"No live range matched <code>{esc(raw)}</code> for this app.",
                kb([[btn("Try Again", cb=f"otp:cs:{svc}", style="primary", icon=ICONS["search"]), btn("Back", cb=f"otp:svc:{svc}:{svc_pg}:{svc_sort}", style="success", icon=ICONS["back"])]]),
            )
            return True

        tbl = rich_table(
            ["Region", "15m Hits", "Routes"],
            [
                [
                    f"{pe_flag(c['flag'])} <code>{esc(c['iso'] + (c['dial'] or ''))}</code>",
                    f"{pe('fire', '🔥')} <b>{c['hits']}h</b>" if c["hits"] > 0 else "—",
                    f"<code>{c['range_count']}</code>",
                ]
                for c in matched
            ],
            alignments=["left", "right", "right"],
        )
        rows = []
        for i in range(0, len(matched), 2):
            row = []
            for c in matched[i:i + 2]:
                f_eid = flag_icon_id(c["flag"])
                code_part = f"{c['iso']}{c['dial']}" if c["dial"] else c["iso"]
                row.append(btn(code_part, cb=f"otp:c:{svc}:{c['country_id']}", style="primary", icon=f_eid or PACK_ICONS["globe"]))
            rows.append(row)
        rows.append([btn("All Countries", cb=f"otp:svc:{svc}:{svc_pg}:{svc_sort}", style="success", icon=ICONS["back"])])
        await safe_send(message, f"<b>{mbold('COUNTRY RESULTS')}</b><br/>{DIVIDER}<br/>Matches for <code>{esc(raw)}</code>:{tbl}", kb(rows))
        return True

    return False
