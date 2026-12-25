const state = {
  tab: "catalog",
  meta: null,
  user: null,
  currency: localStorage.getItem("blz_curr") || "INR",
  token: localStorage.getItem("blz_tok") || "",
  tier: "cheap",
  sort: "price_asc",
  filters: { spam: "any", premium: "any", email: "any", origin: "any", q: "" },
  searchText: "",
  countries: [],
  countriesStats: { total_stock: 0, total_regions: 0 },
  selectedCountry: null,
  offersData: null,
  offersPage: 1,
  walletData: null,
  ordersData: null,
  adminSubTab: "overview",
  adminOverview: null,
  pollTimer: null,
};

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function money(pair) {
  if (!pair) return state.currency === "USD" ? "$0.00" : "₹0.00";
  return state.currency === "USD" ? pair.usd_display : pair.inr_display;
}

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add("hidden"), 2600);
}

function copyText(txt, label = "Copied!") {
  navigator.clipboard?.writeText(txt).then(() => toast(label)).catch(() => toast(txt));
}

function openModal(html) {
  document.getElementById("modalCard").innerHTML = html;
  document.getElementById("modalBackdrop").classList.remove("hidden");
}

function closeModal() {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
  document.getElementById("modalBackdrop").classList.add("hidden");
}

async function api(path, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (state.token) headers["Authorization"] = "Bearer " + state.token;
  if (opts.body && typeof opts.body === "object" && !(opts.body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const resp = await fetch(path, { ...opts, headers, credentials: "include" });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const err = new Error(data.error || `Request failed (${resp.status})`);
    err.status = resp.status;
    throw err;
  }
  return data;
}

function syncHeader() {
  if (state.meta) {
    document.getElementById("brandName").textContent = state.meta.store_name || "BLAZE";
    document.getElementById("fxBadge").textContent = `1 USD = ₹${Number(state.meta.usd_rate || 92.95).toFixed(2)} · Live FX`;
  }
  const cBtn = document.getElementById("currBtn");
  cBtn.textContent = state.currency === "USD" ? "USD $" : "INR ₹";

  const wBtn = document.getElementById("walletBtn");
  const aBtn = document.getElementById("authBtn");
  const admNav = document.getElementById("adminNavBtn");

  if (state.user) {
    wBtn.textContent = money(state.user.balance);
    wBtn.classList.remove("hidden");
    aBtn.textContent = state.user.username ? "@" + state.user.username : state.user.first_name;
    aBtn.classList.remove("primary-pill");
    aBtn.onclick = openProfileModal;
    admNav.classList.toggle("hidden", !state.user.is_admin);
  } else {
    wBtn.classList.add("hidden");
    aBtn.textContent = "Login";
    aBtn.classList.add("primary-pill");
    aBtn.onclick = openLoginModal;
    admNav.classList.add("hidden");
  }
}

async function refreshMeta() {
  const m = await api("/api/meta");
  state.meta = m;
  state.user = m.user || null;
  if (state.user && state.user.currency) {
    state.currency = state.user.currency;
    localStorage.setItem("blz_curr", state.currency);
  }
  syncHeader();
}

async function toggleCurrency() {
  const next = state.currency === "USD" ? "INR" : "USD";
  state.currency = next;
  localStorage.setItem("blz_curr", next);
  if (state.user) {
    try {
      await api("/api/currency", { method: "POST", body: { currency: next } });
    } catch {}
  }
  syncHeader();
  renderCurrentTab();
  toast(`Currency switched to ${next}`);
}

function nav(tab) {
  state.tab = tab;
  document.querySelectorAll(".nav-item").forEach((el) => {
    el.classList.toggle("active", el.dataset.tab === tab);
  });
  renderCurrentTab();
}

function renderCurrentTab() {
  if (state.tab === "catalog") return renderCatalog();
  if (state.tab === "wallet") return renderWallet();
  if (state.tab === "orders") return renderOrders();
  if (state.tab === "admin") return renderAdmin();
}

// ── Auth & Profile Modals ───────────────────────────────────────────────────

function openLoginModal() {
  const botU = state.meta?.bot_username || "BLAZE_CHEAP_TG_BOT";
  openModal(`
    <div class="card-header">
      <div class="card-title">🔐 Sign In with Telegram</div>
      <button class="pill-btn" onclick="closeModal()">✕</button>
    </div>
    <p style="font-size:13px;color:var(--muted);margin-top:0">
      Enter your Telegram <b>@username</b> or numeric <b>User ID</b>. Make sure you've sent <code>/start</code> to
      <a href="https://t.me/${esc(botU)}" target="_blank" style="color:#60a5fa">@${esc(botU)}</a>.
    </p>
    <div style="display:flex;flex-direction:column;gap:10px">
      <input id="loginIdent" class="input" placeholder="@username or User ID (e.g. 8708907310)" />
      <button class="btn primary full" onclick="submitLoginReq()">Send 1-Tap Approval in Telegram</button>
      <div id="loginStep2" class="hidden" style="border-top:1px solid var(--border);padding-top:10px;display:flex;flex-direction:column;gap:8px">
        <div class="badge blue" style="justify-content:center">Check @${esc(botU)} DM — Tap Approve or paste code below</div>
        <input id="loginCode" class="input mono" placeholder="6-digit code" />
        <button class="btn success full" onclick="submitLoginCode()">Verify Code</button>
      </div>
      <div id="loginErr" style="font-size:12px;color:#fca5a5"></div>
    </div>
  `);
}

let _activeLoginReqId = "";

async function submitLoginReq() {
  const ident = document.getElementById("loginIdent").value.trim();
  const errEl = document.getElementById("loginErr");
  errEl.textContent = "";
  if (!ident) return (errEl.textContent = "Enter @username or User ID");
  try {
    const res = await api("/api/auth/request", { method: "POST", body: { identifier: ident } });
    _activeLoginReqId = res.req_id;
    document.getElementById("loginStep2").classList.remove("hidden");
    toast("Check Telegram DM!");
    if (state.pollTimer) clearInterval(state.pollTimer);
    state.pollTimer = setInterval(async () => {
      try {
        const p = await api(`/api/auth/poll?req_id=${encodeURIComponent(_activeLoginReqId)}`);
        if (p.status === "approved" && p.token) {
          clearInterval(state.pollTimer);
          state.pollTimer = null;
          state.token = p.token;
          localStorage.setItem("blz_tok", p.token);
          await refreshMeta();
          closeModal();
          renderCurrentTab();
          toast("Signed in!");
        } else if (p.status === "denied" || p.status === "expired") {
          clearInterval(state.pollTimer);
          state.pollTimer = null;
          errEl.textContent = "Login request " + p.status;
        }
      } catch {}
    }, 1600);
  } catch (e) {
    errEl.textContent = e.message;
  }
}

async function submitLoginCode() {
  const code = document.getElementById("loginCode").value.trim();
  const errEl = document.getElementById("loginErr");
  try {
    const res = await api("/api/auth/verify", { method: "POST", body: { req_id: _activeLoginReqId, code } });
    state.token = res.token;
    localStorage.setItem("blz_tok", res.token);
    await refreshMeta();
    closeModal();
    renderCurrentTab();
    toast("Signed in!");
  } catch (e) {
    errEl.textContent = e.message;
  }
}

function openProfileModal() {
  const u = state.user;
  if (!u) return openLoginModal();
  const botU = state.meta?.bot_username || "";
  const refUrl = `https://t.me/${botU}?start=ref_${u.user_id}`;
  openModal(`
    <div class="card-header">
      <div class="card-title">👤 Account Profile</div>
      <button class="pill-btn" onclick="closeModal()">✕</button>
    </div>
    <div class="kv-list">
      <div class="kv-row"><span class="kv-k">Name</span><span class="kv-v">${esc(u.first_name)}</span></div>
      <div class="kv-row"><span class="kv-k">Handle</span><span class="kv-v">${u.username ? "@" + esc(u.username) : "—"}</span></div>
      <div class="kv-row"><span class="kv-k">User ID</span><span class="kv-v mono">${u.user_id}</span></div>
      <div class="kv-row"><span class="kv-k">Balance</span><span class="kv-v" style="color:#6ee7b7">${money(u.balance)}</span></div>
      <div class="kv-row"><span class="kv-k">Orders / Referrals</span><span class="kv-v">${u.orders_count} / ${u.referrals_count}</span></div>
    </div>
    <div style="margin-top:12px;display:flex;flex-direction:column;gap:8px">
      <div style="font-size:12px;color:var(--muted)">Referral Link (Reward: ${money(state.meta?.referral_reward)})</div>
      <div class="toolbar">
        <input class="input mono" readonly value="${esc(refUrl)}" />
        <button class="btn primary" onclick="copyText('${esc(refUrl)}', 'Referral link copied!')">Copy</button>
      </div>
      <button class="btn danger full" onclick="logout()">Sign Out</button>
    </div>
  `);
}

async function logout() {
  await api("/api/auth/logout", { method: "POST" }).catch(() => {});
  state.token = "";
  localStorage.removeItem("blz_tok");
  state.user = null;
  syncHeader();
  closeModal();
  renderCurrentTab();
}

// ── Catalog View ────────────────────────────────────────────────────────────

async function renderCatalog() {
  const el = document.getElementById("mainContent");
  if (state.selectedCountry) return renderOffersView(el);

  el.innerHTML = `
    <div class="tier-tabs">
      <button class="tier-tab ${state.tier === "cheap" ? "active" : ""}" onclick="setTier('cheap')">
        <strong>⚡️ Tier 1 · Budget</strong><small>High-volume drops</small>
      </button>
      <button class="tier-tab ${state.tier === "good" ? "active" : ""}" onclick="setTier('good')">
        <strong>💎 Tier 2 · Verified</strong><small>24h freeze shield</small>
      </button>
      <button class="tier-tab ${state.tier === "manual" ? "active" : ""}" onclick="setTier('manual')">
        <strong>📦 Tier 3 · Vault</strong><small>In-house stock</small>
      </button>
    </div>

    <div class="card">
      <div class="toolbar" style="margin-bottom:10px">
        <input id="countrySearchInput" class="input" placeholder="Search country (India, BD, US, +91...)" value="${esc(state.searchText)}" oninput="onSearchInput(this.value)" />
        <select class="select" onchange="setSort(this.value)">
          <option value="price_asc" ${state.sort === "price_asc" ? "selected" : ""}>Price ↑</option>
          <option value="price_desc" ${state.sort === "price_desc" ? "selected" : ""}>Price ↓</option>
          <option value="az" ${state.sort === "az" ? "selected" : ""}>A → Z</option>
        </select>
      </div>
      <div class="chip-row">
        <button class="chip ${state.filters.spam === "no" ? "active" : ""}" onclick="toggleFilter('spam','no')">🛡 Spam Clean</button>
        <button class="chip ${state.filters.premium === "yes" ? "active" : ""}" onclick="toggleFilter('premium','yes')">⭐️ Premium</button>
        <button class="chip ${state.filters.email === "yes" ? "active" : ""}" onclick="toggleFilter('email','yes')">📧 Email Linked</button>
        <button class="chip" onclick="resetFilters()">↻ Reset</button>
      </div>
    </div>

    <div class="card">
      <div class="card-header">
        <div class="card-title">🌍 Regions <span id="regionSummary" class="badge blue">Loading...</span></div>
      </div>
      <div id="countryGrid" class="grid-2">
        <div class="skeleton"></div><div class="skeleton"></div>
        <div class="skeleton"></div><div class="skeleton"></div>
      </div>
    </div>
  `;

  try {
    const qs = new URLSearchParams({
      tier: state.tier,
      sort: state.sort,
      spam: state.filters.spam,
      premium: state.filters.premium,
      email: state.filters.email,
      origin: state.filters.origin,
    });
    const res = await api(`/api/countries?${qs.toString()}`);
    state.countries = res.countries || [];
    state.countriesStats = { total_stock: res.total_stock || 0, total_regions: res.total_regions || 0 };
    paintCountryGrid();
  } catch (e) {
    document.getElementById("countryGrid").innerHTML = `<div style="color:#fca5a5;font-size:13px">${esc(e.message)}</div>`;
  }
}

function paintCountryGrid() {
  const sumEl = document.getElementById("regionSummary");
  const grid = document.getElementById("countryGrid");
  if (!grid || !sumEl) return;

  const q = state.searchText.trim().toLowerCase();
  const list = q
    ? state.countries.filter(
        (c) =>
          c.name.toLowerCase().includes(q) ||
          c.code.toLowerCase().includes(q) ||
          c.dial.toLowerCase().includes(q)
      )
    : state.countries;

  sumEl.textContent = `${state.countriesStats.total_stock.toLocaleString()} acc · ${state.countriesStats.total_regions} regions`;
  if (!list.length) {
    grid.innerHTML = `<div style="grid-column:1/-1;color:var(--muted);font-size:13px;padding:12px 0">No matching regions.</div>`;
    return;
  }
  grid.innerHTML = list
    .map(
      (c) => `
    <button class="country-btn" onclick="openCountry('${esc(c.code)}', 1)">
      <div class="c-left">
        <span class="c-flag">${esc(c.flag)}</span>
        <div style="min-width:0">
          <div class="c-name">${esc(c.name)}</div>
          <div class="c-sub">${esc(c.code)}${esc(c.dial)} · ${c.stock.toLocaleString()}</div>
        </div>
      </div>
      <span class="c-price">${money(c.min_price)}</span>
    </button>
  `
    )
    .join("");
}

function onSearchInput(val) {
  state.searchText = val;
  paintCountryGrid();
}

function setTier(t) {
  state.tier = t;
  state.selectedCountry = null;
  renderCatalog();
}

function setSort(s) {
  state.sort = s;
  renderCatalog();
}

function toggleFilter(k, val) {
  state.filters[k] = state.filters[k] === val ? "any" : val;
  renderCatalog();
}

function resetFilters() {
  state.filters = { spam: "any", premium: "any", email: "any", origin: "any", q: "" };
  state.searchText = "";
  renderCatalog();
}

async function openCountry(cc, page = 1) {
  state.selectedCountry = cc;
  state.offersPage = page;
  renderOffersView(document.getElementById("mainContent"));
}

async function renderOffersView(el) {
  const cc = state.selectedCountry;
  const page = state.offersPage;
  el.innerHTML = `
    <div class="card">
      <div class="card-header">
        <button class="pill-btn" onclick="state.selectedCountry=null;renderCatalog()">← Regions</button>
        <div id="countryTitle" class="card-title">Loading ${esc(cc)}...</div>
        <button class="pill-btn primary-pill" onclick="openBulkModal('${esc(cc)}')">📦 Bulk (1–15)</button>
      </div>
      <div id="countryMetaRow" class="chip-row" style="margin-bottom:10px"></div>
      <div id="offersGrid" class="grid-2">
        <div class="skeleton"></div><div class="skeleton"></div>
        <div class="skeleton"></div><div class="skeleton"></div>
      </div>
      <div id="offersPager" class="pager"></div>
    </div>
  `;

  try {
    const qs = new URLSearchParams({
      tier: state.tier,
      cc,
      page: String(page),
      per_page: "16",
      spam: state.filters.spam,
      premium: state.filters.premium,
      email: state.filters.email,
      origin: state.filters.origin,
    });
    const res = await api(`/api/offers?${qs.toString()}`);
    state.offersData = res;
    const c = res.country;
    document.getElementById("countryTitle").innerHTML = `${esc(c.flag)} ${esc(c.name)}`;
    document.getElementById("countryMetaRow").innerHTML = `
      <span class="badge blue">Available: ${res.available.toLocaleString()}</span>
      <span class="badge green">Total Acc: ${res.total_acc.toLocaleString()}</span>
      <span class="badge">Page ${res.page} / ${res.total_pages}</span>
    `;
    const grid = document.getElementById("offersGrid");
    if (!res.items.length) {
      grid.innerHTML = `<div style="grid-column:1/-1;color:var(--muted);font-size:13px">No offers match current filters.</div>`;
    } else {
      grid.innerHTML = res.items
        .map(
          (it) => `
        <button class="offer-btn" onclick="openOfferModal('${esc(it.item_id)}')">
          <div class="c-left">
            <span class="c-flag">${esc(c.flag)}</span>
            <div>
              <div class="c-name">${esc(c.code)}${esc(c.dial)} · #${esc(it.item_id)}</div>
              <div class="c-sub">${esc(it.origin)} ${it.spam ? "· ⚠️ Spam" : "· Clean"} ${it.premium ? "· ⭐️" : ""}</div>
            </div>
          </div>
          <span class="c-price">${money(it.price)}</span>
        </button>
      `
        )
        .join("");
    }

    const pager = document.getElementById("offersPager");
    if (res.total_pages > 1) {
      const sp = Math.max(1, page - 2);
      const ep = Math.min(res.total_pages, sp + 4);
      let btns = "";
      for (let p = sp; p <= ep; p++) {
        btns += `<button class="pill-btn ${p === page ? "primary-pill" : ""}" onclick="openCountry('${esc(cc)}', ${p})">${p}</button>`;
      }
      pager.innerHTML = btns;
    }
  } catch (e) {
    document.getElementById("offersGrid").innerHTML = `<div style="color:#fca5a5;font-size:13px">${esc(e.message)}</div>`;
  }
}

async function openOfferModal(itemId, force = false) {
  openModal(`<div class="skeleton"></div>`);
  try {
    const res = await api(`/api/offer/${encodeURIComponent(itemId)}${force ? "?force=1" : ""}`);
    const it = res.item;
    const devText =
      it.active_sessions !== null && it.active_sessions !== undefined
        ? `${it.active_sessions} ${it.active_sessions === 1 ? "device" : "devices"}`
        : "—";
    openModal(`
      <div class="card-header">
        <div class="card-title">👤 ACCOUNT SPECS · #${esc(it.item_id)}</div>
        <button class="pill-btn" onclick="closeModal()">✕</button>
      </div>
      <div class="kv-list">
        <div class="kv-row"><span class="kv-k">Region</span><span class="kv-v">${esc(it.flag)} ${esc(it.country_name)} (${esc(it.country_code)}${esc(it.dial)})</span></div>
        <div class="kv-row"><span class="kv-k">Price</span><span class="kv-v" style="color:#6ee7b7">${money(it.price)}</span></div>
        <div class="kv-row"><span class="kv-k">Origin</span><span class="kv-v">${esc(it.origin)}</span></div>
        <div class="kv-row"><span class="kv-k">Chats</span><span class="kv-v">${it.channels} Ch · ${it.groups} Grp · ${it.admin} Adm</span></div>
        <div class="kv-row"><span class="kv-k">Devices</span><span class="kv-v">${esc(devText)}</span></div>
        <div class="kv-row"><span class="kv-k">Spam</span><span class="kv-v">${esc(it.spam_str)}</span></div>
        <div class="kv-row"><span class="kv-k">2FA</span><span class="kv-v">${it.twofa ? "Yes" : "No"}</span></div>
        <div class="kv-row"><span class="kv-k">Email</span><span class="kv-v">${it.has_email ? "Yes" : "No"}</span></div>
        <div class="kv-row"><span class="kv-k">Premium</span><span class="kv-v">${it.premium ? "⭐️ Yes" : "No"}</span></div>
      </div>
      <div style="display:flex;flex-direction:column;gap:8px;margin-top:14px">
        <button id="buyNowBtn" class="btn success full" onclick="buyOffer('${esc(it.item_id)}')">✓ Instant Buy · ${money(it.price)}</button>
        <div class="grid-2">
          <button class="btn" onclick="openOfferModal('${esc(it.item_id)}', true)">↻ Re-Check</button>
          <button class="btn" onclick="closeModal()">Close</button>
        </div>
      </div>
    `);
  } catch (e) {
    openModal(`<div class="card-header"><div class="card-title">Unavailable</div><button class="pill-btn" onclick="closeModal()">✕</button></div><p style="color:#fca5a5">${esc(e.message)}</p>`);
  }
}

async function buyOffer(itemId) {
  if (!state.user) return openLoginModal();
  const btn = document.getElementById("buyNowBtn");
  btn.disabled = true;
  btn.textContent = "⏳ Buying...";
  try {
    const res = await api("/api/buy", { method: "POST", body: { item_id: itemId, tier: state.tier } });
    await refreshMeta();
    const o = res.order;
    openModal(`
      <div class="card-header">
        <div class="card-title">✅ Order #${o.id} Delivered</div>
        <button class="pill-btn" onclick="closeModal()">✕</button>
      </div>
      <div class="kv-list">
        <div class="kv-row"><span class="kv-k">Country</span><span class="kv-v">${esc(o.country)}</span></div>
        <div class="kv-row"><span class="kv-k">Phone</span><span class="kv-v mono">${esc(o.phone)}</span></div>
        <div class="kv-row"><span class="kv-k">2FA Pass</span><span class="kv-v mono">${esc(o.password || "None")}</span></div>
        <div class="kv-row"><span class="kv-k">Paid</span><span class="kv-v">${money(o.price)}</span></div>
      </div>
      <div id="otpResultBox" style="margin-top:10px"></div>
      <div style="display:flex;flex-direction:column;gap:8px;margin-top:12px">
        <button class="btn primary full" onclick="copyText('${esc(o.phone)}', 'Phone copied!')">Copy Phone</button>
        ${o.has_session ? `
          <div class="grid-2">
            <button class="btn success" onclick="fetchOrderOtp(${o.id}, 'otpResultBox')">🔑 Get OTP Code</button>
            <button class="btn" onclick="downloadSession(${o.id})">📁 Session File</button>
          </div>
        ` : ""}
      </div>
    `);
    renderCurrentTab();
  } catch (e) {
    toast(e.message);
    btn.disabled = false;
    btn.textContent = "Retry Buy";
    if (e.status === 402) {
      closeModal();
      nav("wallet");
    }
  }
}

function openBulkModal(cc) {
  if (!state.user) return openLoginModal();
  openModal(`
    <div class="card-header">
      <div class="card-title">📦 Bulk Buy · ${esc(cc)}</div>
      <button class="pill-btn" onclick="closeModal()">✕</button>
    </div>
    <p style="font-size:13px;color:var(--muted);margin-top:0">Choose quantity (1–15):</p>
    <div class="grid-3" style="margin-bottom:10px">
      <button class="btn" onclick="runBulk('${esc(cc)}', 3)">3 Accounts</button>
      <button class="btn" onclick="runBulk('${esc(cc)}', 7)">7 Accounts</button>
      <button class="btn" onclick="runBulk('${esc(cc)}', 15)">15 Accounts</button>
    </div>
    <div class="toolbar">
      <input id="bulkQtyIn" type="number" min="1" max="15" value="5" class="input" />
      <button class="btn success" onclick="runBulk('${esc(cc)}', document.getElementById('bulkQtyIn').value)">Buy Bulk</button>
    </div>
    <div id="bulkStatus" style="margin-top:10px;font-size:13px"></div>
  `);
}

async function runBulk(cc, qty) {
  const st = document.getElementById("bulkStatus");
  st.textContent = "⏳ Purchasing bulk accounts...";
  try {
    const res = await api("/api/bulk_buy", {
      method: "POST",
      body: { cc, tier: state.tier, qty: Number(qty), filters: state.filters },
    });
    await refreshMeta();
    st.innerHTML = `<div class="badge green">✅ Bought ${res.count} (${money(res.total)})</div>
      <pre class="mono" style="background:var(--bg2);padding:10px;border-radius:10px;overflow:auto;font-size:11px">${esc((res.lines || []).join("\n"))}</pre>`;
    renderCurrentTab();
  } catch (e) {
    st.innerHTML = `<span style="color:#fca5a5">${esc(e.message)}</span>`;
  }
}

// ── Wallet & Deposits ───────────────────────────────────────────────────────

async function renderWallet() {
  const el = document.getElementById("mainContent");
  if (!state.user) {
    el.innerHTML = `<div class="card"><div class="card-title">💰 Wallet</div><p style="color:var(--muted);font-size:13px">Sign in with Telegram to manage wallet balance and deposits.</p><button class="btn primary" onclick="openLoginModal()">Login with Telegram</button></div>`;
    return;
  }
  el.innerHTML = `<div class="skeleton"></div><div class="skeleton"></div>`;
  try {
    const w = await api("/api/wallet");
    state.walletData = w;
    el.innerHTML = `
      <div class="card">
        <div class="card-header">
          <div class="card-title">💰 Wallet Summary</div>
          <span class="badge ${w.direct_api_payments ? "green" : "blue"}">${w.direct_api_payments ? "⚡️ Direct Auto-Pay ON" : "🔑 Store Payments"}</span>
        </div>
        <div class="grid-3">
          <div class="stat-box"><div class="stat-lbl">Available</div><div class="stat-val" style="color:#6ee7b7">${money(w.balance)}</div></div>
          <div class="stat-box"><div class="stat-lbl">Deposited</div><div class="stat-val">${money(w.deposited)}</div></div>
          <div class="stat-box"><div class="stat-lbl">Spent</div><div class="stat-val">${money(w.spent)}</div></div>
        </div>
        <div class="grid-3" style="margin-top:12px">
          <button class="btn primary" ${w.rails.upi.enabled ? "" : "disabled"} onclick="openDepositModal('upi')">⚡️ UPI Instant</button>
          <button class="btn success" ${w.rails.crypto.enabled ? "" : "disabled"} onclick="openDepositModal('crypto')">🪙 Crypto USDT</button>
          <button class="btn" ${w.rails.binance.enabled ? "" : "disabled"} onclick="openDepositModal('binance')">💵 Binance Pay</button>
        </div>
      </div>

      <div class="card">
        <div class="card-header"><div class="card-title">📝 Recent Ledger</div></div>
        <div class="kv-list">
          ${w.transactions.length
            ? w.transactions
                .map(
                  (t) => `<div class="kv-row">
              <div><div style="font-weight:600">${esc(t.type)} <span class="badge">${esc(t.method)}</span></div>
              <div style="font-size:11px;color:var(--muted)">${new Date(t.created_at * 1000).toLocaleString()}</div></div>
              <div class="kv-v mono" style="color:${t.sign === "+" ? "#6ee7b7" : "#fca5a5"}">${t.sign}${money(t.amount)}</div>
            </div>`
                )
                .join("")
            : `<div style="color:var(--muted);font-size:13px">No transactions yet.</div>`
          }
        </div>
      </div>
    `;
  } catch (e) {
    el.innerHTML = `<div class="card" style="color:#fca5a5">${esc(e.message)}</div>`;
  }
}

function openDepositModal(method) {
  const w = state.walletData;
  const isUsd = method !== "upi" && state.currency === "USD";
  const sym = isUsd ? "$" : "₹";
  const defAmt = isUsd ? "5" : String(Math.max(50, w?.rails?.upi?.min_inr || 50));
  const title = method === "upi" ? "⚡️ UPI Deposit" : method === "crypto" ? "🪙 Crypto USDT Deposit" : "💵 Binance Pay Deposit";
  openModal(`
    <div class="card-header">
      <div class="card-title">${title}</div>
      <button class="pill-btn" onclick="closeModal()">✕</button>
    </div>
    <div style="display:flex;flex-direction:column;gap:10px">
      <label style="font-size:12px;color:var(--muted)">Amount (${sym})</label>
      <input id="depAmt" class="input" type="number" step="0.01" value="${defAmt}" />
      <button class="btn primary full" onclick="createDepositInvoice('${method}','${isUsd ? "USD" : "INR"}')">Generate Payment Details</button>
      <div id="depInvoiceBox"></div>
    </div>
  `);
}

async function createDepositInvoice(method, curr) {
  const amt = document.getElementById("depAmt").value;
  const box = document.getElementById("depInvoiceBox");
  box.innerHTML = `<div class="skeleton"></div>`;
  try {
    const res = await api("/api/deposit/create", { method: "POST", body: { method, amount: Number(amt), currency: curr } });
    let detailsHtml = `<div class="kv-list">
      <div class="kv-row"><span class="kv-k">Amount</span><span class="kv-v" style="color:#6ee7b7">${money(res.amount)}</span></div>`;
    if (res.vpa) detailsHtml += `<div class="kv-row"><span class="kv-k">UPI ID</span><span class="kv-v mono" onclick="copyText('${esc(res.vpa)}')">${esc(res.vpa)} 📋</span></div>`;
    if (res.address) detailsHtml += `<div class="kv-row"><span class="kv-k">Address (${esc(res.network)})</span><span class="kv-v mono" onclick="copyText('${esc(res.address)}')">${esc(res.address)} 📋</span></div>`;
    if (res.crypto_amount) detailsHtml += `<div class="kv-row"><span class="kv-k">Send Exact</span><span class="kv-v mono">${esc(res.crypto_amount)} USDT</span></div>`;
    if (res.binance_id) detailsHtml += `<div class="kv-row"><span class="kv-k">Binance Pay ID</span><span class="kv-v mono" onclick="copyText('${esc(res.binance_id)}')">${esc(res.binance_id)} 📋</span></div>`;
    if (res.ref) detailsHtml += `<div class="kv-row"><span class="kv-k">Ref</span><span class="kv-v mono">${esc(res.ref)}</span></div>`;
    detailsHtml += `</div>`;

    if (res.qr_url) {
      detailsHtml += `<div class="qr-box"><img src="${esc(res.qr_url)}" alt="UPI QR" /></div>`;
    }
    if (res.upi_intent) {
      detailsHtml += `<a class="btn primary full" href="${esc(res.upi_intent)}" style="text-decoration:none;margin-bottom:8px">Open UPI App</a>`;
    }
    if (res.dep_id && res.tid) {
      detailsHtml += `<button class="btn success full" style="margin-bottom:8px" onclick="checkApiDeposit(${res.dep_id}, ${res.tid})">✓ Verify / Check Payment</button>`;
    }
    detailsHtml += `
      <div class="toolbar">
        <input id="depRefInput" class="input" placeholder="Paste UTR / TXID / Order ID" />
        <button class="btn primary" onclick="submitDepRef('${esc(res.mode)}', ${res.dep_id || 0}, ${res.tid || 0}, ${res.amount.inr}, '${esc(res.gateway_ref || "")}')">Submit</button>
      </div>
      <div id="depMsg" style="margin-top:8px;font-size:12px"></div>
    `;
    box.innerHTML = detailsHtml;
  } catch (e) {
    box.innerHTML = `<div style="color:#fca5a5;font-size:13px">${esc(e.message)}</div>`;
  }
}

async function checkApiDeposit(depId, tid) {
  const m = document.getElementById("depMsg");
  m.textContent = "⏳ Checking payment...";
  try {
    const res = await api("/api/deposit/check", { method: "POST", body: { dep_id: depId, tid } });
    if (res.paid) {
      await refreshMeta();
      closeModal();
      renderWallet();
      toast("Payment verified & credited!");
    } else {
      m.innerHTML = `<span style="color:#fcd34d">${esc(res.message)}</span>`;
    }
  } catch (e) {
    m.innerHTML = `<span style="color:#fca5a5">${esc(e.message)}</span>`;
  }
}

async function submitDepRef(mode, depId, tid, amtInr, gatewayRef) {
  const ref = document.getElementById("depRefInput").value.trim();
  const m = document.getElementById("depMsg");
  try {
    const res = await api("/api/deposit/submit_ref", {
      method: "POST",
      body: { mode, dep_id: depId, tid, amount_inr: amtInr, gateway_ref: gatewayRef, ref },
    });
    if (res.paid) {
      await refreshMeta();
      closeModal();
      renderWallet();
      toast("Payment verified & credited!");
    } else {
      m.innerHTML = `<span style="color:#6ee7b7">${esc(res.message)}</span>`;
    }
  } catch (e) {
    m.innerHTML = `<span style="color:#fca5a5">${esc(e.message)}</span>`;
  }
}

// ── Orders & OTP ────────────────────────────────────────────────────────────

async function renderOrders() {
  const el = document.getElementById("mainContent");
  if (!state.user) {
    el.innerHTML = `<div class="card"><div class="card-title">📦 Orders</div><p style="color:var(--muted);font-size:13px">Sign in with Telegram to view your orders and OTP reader.</p><button class="btn primary" onclick="openLoginModal()">Login with Telegram</button></div>`;
    return;
  }
  el.innerHTML = `<div class="skeleton"></div><div class="skeleton"></div>`;
  try {
    const res = await api("/api/orders");
    if (!res.orders.length) {
      el.innerHTML = `<div class="card"><div class="card-title">📦 Orders</div><p style="color:var(--muted);font-size:13px">No orders yet.</p></div>`;
      return;
    }
    el.innerHTML = res.orders
      .map(
        (o) => `
      <div class="card">
        <div class="card-header">
          <div class="card-title">📦 Order #${o.id} · ${esc(o.country_name)}</div>
          <span class="badge green">${money(o.price)}</span>
        </div>
        <pre class="mono" style="background:var(--bg2);padding:9px;border-radius:10px;font-size:12px;margin:0 0 10px;white-space:pre-wrap">${esc(o.delivery_data)}</pre>
        <div id="otpBox_${o.id}" style="margin-bottom:8px"></div>
        <div class="chip-row">
          ${o.phone ? `<button class="btn" onclick="copyText('${esc(o.phone)}', 'Phone copied!')">Copy Phone</button>` : ""}
          ${o.can_otp ? `<button class="btn success" onclick="fetchOrderOtp(${o.id}, 'otpBox_${o.id}')">🔑 Get OTP Code</button>` : ""}
          ${o.can_session ? `<button class="btn primary" onclick="downloadSession(${o.id})">📁 Session File</button>` : ""}
        </div>
      </div>
    `
      )
      .join("");
  } catch (e) {
    el.innerHTML = `<div class="card" style="color:#fca5a5">${esc(e.message)}</div>`;
  }
}

async function fetchOrderOtp(orderId, targetId) {
  const box = document.getElementById(targetId);
  box.innerHTML = `<span class="badge blue">⏳ Listening for Telegram OTP (up to 25s)...</span>`;
  try {
    const res = await api(`/api/orders/${orderId}/otp`, { method: "POST" });
    if (res.ok) {
      box.innerHTML = `<div class="badge green" style="font-size:14px;padding:7px 12px;cursor:pointer" onclick="copyText('${esc(res.code)}', 'OTP copied!')">🔑 OTP: <span class="mono">${esc(res.code)}</span> 📋</div>`;
    } else {
      box.innerHTML = `<span style="font-size:12px;color:#fcd34d">${esc(res.message)}</span>`;
    }
  } catch (e) {
    box.innerHTML = `<span style="font-size:12px;color:#fca5a5">${esc(e.message)}</span>`;
  }
}

async function downloadSession(orderId) {
  try {
    const url = `/api/orders/${orderId}/session?token=${encodeURIComponent(state.token)}`;
    if (window.Telegram?.WebApp?.openLink) {
      window.Telegram.WebApp.openLink(window.location.origin + url);
      return;
    }
    const resp = await fetch(url, { credentials: "include" });
    if (!resp.ok) throw new Error("Session unavailable");
    const blob = await resp.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `order_${orderId}.session`;
    a.click();
  } catch (e) {
    toast(e.message);
  }
}

// ── Admin Panel ─────────────────────────────────────────────────────────────

async function renderAdmin() {
  const el = document.getElementById("mainContent");
  if (!state.user?.is_admin) return nav("catalog");
  el.innerHTML = `<div class="skeleton"></div><div class="skeleton"></div>`;
  try {
    const ov = await api("/api/admin/overview");
    state.adminOverview = ov;
    const tabs = [
      ["overview", "Overview"],
      ["deposits", `Deposits (${ov.stats.pending_deposits})`],
      ["users", "Users"],
    ];
    if (ov.is_owner) {
      tabs.push(["supplier", "Supplier Top-Up"], ["settings", "Settings"], ["vault", "Vault"]);
    }
    el.innerHTML = `
      <div class="chip-row">
        ${tabs.map(([k, lbl]) => `<button class="chip ${state.adminSubTab === k ? "active" : ""}" onclick="state.adminSubTab='${k}';renderAdmin()">${esc(lbl)}</button>`).join("")}
      </div>
      <div id="adminBody"></div>
    `;
    const body = document.getElementById("adminBody");
    if (state.adminSubTab === "overview") return renderAdminOverview(body, ov);
    if (state.adminSubTab === "deposits") return renderAdminDeposits(body);
    if (state.adminSubTab === "users") return renderAdminUsers(body);
    if (state.adminSubTab === "supplier") return renderAdminSupplier(body);
    if (state.adminSubTab === "settings") return renderAdminSettings(body);
    if (state.adminSubTab === "vault") return renderAdminVault(body);
  } catch (e) {
    el.innerHTML = `<div class="card" style="color:#fca5a5">${esc(e.message)}</div>`;
  }
}

function renderAdminOverview(body, ov) {
  const s = ov.stats;
  body.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div class="card-title">⚙️ Control Center</div>
        <span class="badge blue">${ov.is_root_owner ? "ROOT OWNER" : ov.is_owner ? "OWNER" : "ADMIN"}</span>
      </div>
      <div class="grid-3">
        <div class="stat-box"><div class="stat-lbl">Users</div><div class="stat-val">${s.users}</div></div>
        <div class="stat-box"><div class="stat-lbl">Orders</div><div class="stat-val">${s.orders}</div></div>
        <div class="stat-box"><div class="stat-lbl">Supplier Wallet</div><div class="stat-val" style="color:#6ee7b7">${esc(s.supplier_balance)}</div></div>
        <div class="stat-box"><div class="stat-lbl">Pending Deposits</div><div class="stat-val">${s.pending_deposits}</div></div>
        <div class="stat-box"><div class="stat-lbl">Vault Stock</div><div class="stat-val">${s.vault_stock}</div></div>
        <div class="stat-box"><div class="stat-lbl">Staff Team</div><div class="stat-val">${s.team_count}</div></div>
      </div>
      ${ov.is_owner ? `
        <button class="btn ${s.direct_api_payments ? "success" : "danger"} full" style="margin-top:12px" onclick="toggleDirectApiPay()">
          ⚡️ Direct API Pay: ${s.direct_api_payments ? "ON (Routes to Supplier API)" : "OFF (Routes to Store Credentials)"}
        </button>
      ` : ""}
    </div>
  `;
}

async function toggleDirectApiPay() {
  const res = await api("/api/admin/toggle_direct_pay", { method: "POST" });
  toast(res.direct_api_payments ? "Direct API Pay ON" : "Direct API Pay OFF");
  renderAdmin();
}

async function renderAdminDeposits(body) {
  const res = await api("/api/admin/deposits");
  if (!res.deposits.length) {
    body.innerHTML = `<div class="card" style="color:var(--muted)">No pending manual deposits.</div>`;
    return;
  }
  body.innerHTML = res.deposits
    .map(
      (d) => `
    <div class="card" style="margin-bottom:10px">
      <div class="card-header">
        <div class="card-title">Deposit #${d.id} · ${esc(d.method.toUpperCase())}</div>
        <span class="badge green">${money(d.amount)}</span>
      </div>
      <div style="font-size:13px;margin-bottom:8px">User: ${esc(d.username ? "@" + d.username : d.first_name)} (<code>${d.user_id}</code>) · Ref: <code>${esc(d.ref)}</code></div>
      <div class="grid-2">
        <button class="btn success" onclick="adminDepAction(${d.id}, 'approve')">✓ Approve</button>
        <button class="btn danger" onclick="adminDepAction(${d.id}, 'reject')">✕ Reject</button>
      </div>
    </div>
  `
    )
    .join("");
}

async function adminDepAction(depId, action) {
  await api("/api/admin/deposit_action", { method: "POST", body: { dep_id: depId, action } });
  toast("Deposit " + action + "d!");
  renderAdmin();
}

function renderAdminUsers(body) {
  body.innerHTML = `
    <div class="card">
      <div class="toolbar">
        <input id="admUserQ" class="input" placeholder="Search @username or User ID" />
        <button class="btn primary" onclick="lookupAdminUser()">Lookup</button>
      </div>
      <div id="admUserCard" style="margin-top:12px"></div>
    </div>
  `;
}

async function lookupAdminUser() {
  const q = document.getElementById("admUserQ").value.trim();
  const box = document.getElementById("admUserCard");
  try {
    const res = await api(`/api/admin/user?q=${encodeURIComponent(q)}`);
    const u = res.user;
    box.innerHTML = `
      <div class="kv-list">
        <div class="kv-row"><span class="kv-k">User</span><span class="kv-v">${esc(u.first_name)} ${u.username ? "(@" + esc(u.username) + ")" : ""} · <code>${u.user_id}</code></span></div>
        <div class="kv-row"><span class="kv-k">Balance</span><span class="kv-v" style="color:#6ee7b7">${money(u.balance)}</span></div>
        <div class="kv-row"><span class="kv-k">Orders / Role</span><span class="kv-v">${u.orders_count} / ${esc(u.role)}</span></div>
      </div>
      <div class="toolbar" style="margin-top:10px">
        <input id="adjDelta" class="input" type="number" step="0.01" placeholder="Delta INR (+100 or -50)" />
        <button class="btn success" onclick="adjustUserBal(${u.user_id})">Apply</button>
        <button class="btn danger" onclick="toggleBanUser(${u.user_id})">${u.is_banned ? "Unban" : "Ban"}</button>
      </div>
    `;
  } catch (e) {
    box.innerHTML = `<span style="color:#fca5a5">${esc(e.message)}</span>`;
  }
}

async function adjustUserBal(uid) {
  const delta = Number(document.getElementById("adjDelta").value);
  await api("/api/admin/user_action", { method: "POST", body: { user_id: uid, action: "adjust_balance", delta_inr: delta } });
  toast("Balance updated!");
  lookupAdminUser();
}

async function toggleBanUser(uid) {
  await api("/api/admin/user_action", { method: "POST", body: { user_id: uid, action: "toggle_ban" } });
  toast("Ban status updated!");
  lookupAdminUser();
}

async function renderAdminSupplier(body) {
  const res = await api("/api/admin/supplier");
  body.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div class="card-title">💰 Supplier Wallet</div>
        <span class="badge green">${esc(res.balance_display)}</span>
      </div>
      <div class="toolbar" style="margin-bottom:10px">
        <input id="supAmtIn" class="input" type="number" value="100" />
        <button class="btn success" onclick="createSupTopup('fampay')">+ UPI Auto-Pay (INR)</button>
        <button class="btn primary" onclick="createSupTopup('crypto')">+ Crypto USDT ($)</button>
      </div>
      <div id="supActiveBox"></div>
      <div class="kv-list" style="margin-top:10px">
        ${res.topups
          .map(
            (t) => `<div class="kv-row">
          <div><code>#${t.topup_id}</code> ${esc(t.amount_display)} · <b>${esc(t.status.toUpperCase())}</b> (${esc(t.provider.toUpperCase())})</div>
          ${t.status === "pending" ? `<div class="chip-row">
            <button class="pill-btn" onclick="supAction('check', ${t.topup_id})">Check</button>
            <button class="pill-btn" style="color:#fca5a5" onclick="supAction('cancel', ${t.topup_id})">Cancel</button>
          </div>` : ""}
        </div>`
          )
          .join("")}
      </div>
    </div>
  `;
}

async function createSupTopup(method) {
  const amt = Number(document.getElementById("supAmtIn").value);
  const res = await api("/api/admin/supplier_topup", {
    method: "POST",
    body: { action: "create", method, amount: amt, currency: method === "crypto" ? "USD" : "INR" },
  });
  const t = res.topup;
  const tid = t.topup_id || t.id;
  document.getElementById("supActiveBox").innerHTML = `
    <div class="card" style="background:var(--bg2)">
      <div><b>Top-Up #${tid}</b> · ${esc(t.amount_display || "")}</div>
      ${t.crypto_address ? `<div class="mono" style="font-size:12px;margin:6px 0">Send ${esc(t.crypto_amount)} USDT (${esc(t.network)}) to:<br>${esc(t.crypto_address)}</div>` : ""}
      ${t.upi_intent ? `<div style="margin:6px 0"><a class="btn primary" href="${esc(t.upi_intent)}">Open UPI App</a></div>` : ""}
      <div class="toolbar">
        <input id="supRefIn" class="input" placeholder="${t.crypto_address ? "TXID" : "UTR"}" />
        <button class="btn success" onclick="supAction('${t.crypto_address ? "txid" : "utr"}', ${tid}, document.getElementById('supRefIn').value)">Submit</button>
      </div>
    </div>
  `;
}

async function supAction(action, tid, ref = "") {
  await api("/api/admin/supplier_topup", { method: "POST", body: { action, tid, ref } });
  toast("Updated!");
  renderAdmin();
}

async function renderAdminSettings(body) {
  const res = await api("/api/admin/settings");
  const rows = Object.entries(res.settings)
    .map(
      ([k, v]) => `
    <div style="display:flex;flex-direction:column;gap:4px">
      <label class="mono" style="font-size:11px;color:var(--muted)">${esc(k)}</label>
      <input class="input" data-cfg-key="${esc(k)}" value="${esc(v)}" />
    </div>
  `
    )
    .join("");
  body.innerHTML = `
    <div class="card">
      <div class="card-header">
        <div class="card-title">🔑 Store & API Settings</div>
        <button class="btn success" onclick="saveAdminSettings()">Save Changes</button>
      </div>
      <div class="grid-2">${rows}</div>
    </div>
  `;
}

async function saveAdminSettings() {
  const updates = {};
  document.querySelectorAll("[data-cfg-key]").forEach((el) => {
    updates[el.dataset.cfgKey] = el.value;
  });
  await api("/api/admin/settings", { method: "POST", body: { updates } });
  await refreshMeta();
  toast("Settings saved!");
}

async function renderAdminVault(body) {
  const res = await api("/api/admin/vault");
  body.innerHTML = `
    <div class="card">
      <div class="card-header"><div class="card-title">📦 Add Vault Account</div></div>
      <div class="grid-3" style="margin-bottom:8px">
        <input id="vCc" class="input" placeholder="Country (IN)" value="IN" />
        <input id="vPrice" class="input" type="number" placeholder="Price INR" />
        <input id="vOrigin" class="input" placeholder="Origin" value="Manual" />
      </div>
      <textarea id="vData" class="input" rows="2" placeholder="Phone: +91... | 2FA: ... | StringSession..."></textarea>
      <button class="btn success full" style="margin-top:8px" onclick="addVaultAcc()">+ Add Account</button>
    </div>
    <div class="card">
      <div class="card-title" style="margin-bottom:8px">Available Vault Stock (${res.items.length})</div>
      <div class="kv-list">
        ${res.items.map((i) => `<div class="kv-row"><span>${esc(i.flag)} ${esc(i.country_name)} (#${i.id})</span><span>₹${Number(i.price_inr).toFixed(2)}</span></div>`).join("") || `<span style="color:var(--muted)">Empty</span>`}
      </div>
    </div>
  `;
}

async function addVaultAcc() {
  await api("/api/admin/vault_add", {
    method: "POST",
    body: {
      country_code: document.getElementById("vCc").value,
      price_inr: Number(document.getElementById("vPrice").value),
      origin: document.getElementById("vOrigin").value,
      login_data: document.getElementById("vData").value,
    },
  });
  toast("Added to Vault!");
  renderAdmin();
}

// ── Boot ────────────────────────────────────────────────────────────────────

async function boot() {
  const tg = window.Telegram?.WebApp;
  if (tg) {
    tg.ready();
    tg.expand();
    if (tg.initData && !state.token) {
      try {
        const res = await api("/api/auth/webapp", { method: "POST", body: { init_data: tg.initData } });
        if (res.token) {
          state.token = res.token;
          localStorage.setItem("blz_tok", res.token);
        }
      } catch {}
    } else if (tg.initData) {
      // Refresh Mini App user seamlessly
      try {
        const res = await api("/api/auth/webapp", { method: "POST", body: { init_data: tg.initData } });
        if (res.token) {
          state.token = res.token;
          localStorage.setItem("blz_tok", res.token);
        }
      } catch {}
    }
  }
  await refreshMeta();
  renderCurrentTab();
}

boot();
