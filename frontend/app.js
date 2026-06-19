"use strict";

const $ = (sel) => document.querySelector(sel);

// --- API helper -------------------------------------------------------------
async function api(path, { method = "GET", body } = {}) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (_) { /* non-JSON */ }
  if (!res.ok) {
    const detail = (data && (data.detail || data.message)) || res.statusText;
    const err = new Error(detail);
    err.status = res.status;  // lets callers react to e.g. 429 / 401
    throw err;
  }
  return data;
}

// --- Small UI helpers -------------------------------------------------------
function showMessage(html, type = "info") {
  const el = $("#message");
  el.className = `message ${type}`;
  el.innerHTML = html;
  el.classList.remove("hidden");
}
function hideMessage() { $("#message").classList.add("hidden"); }

function setBusy(btn, busy, label) {
  btn.disabled = busy;
  if (label !== undefined) {
    btn.innerHTML = busy ? `<span class="spinner"></span>${label}` : label;
  }
}

const escapeHtml = (s) =>
  String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);

function fmtDate(iso) {
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleString(undefined,
    { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

// --- Session / auth ---------------------------------------------------------
async function refreshSession() {
  try {
    const resp = await api("/api/session");
    setSessionUI(resp);
  } catch (e) {
    setSessionUI({ ok: false, user: null, status: "error" });
  }
}

function setSessionUI(resp) {
  const status = $("#session-status");
  const loggedIn = resp && resp.ok && resp.user;
  if (loggedIn) {
    status.textContent = `Logged in: ${resp.user}`;
    status.className = "pill pill-ok";
    $("#btn-logout").classList.remove("hidden");
    $("#login-pass").value = "";
  } else {
    status.textContent = "Not logged in";
    status.className = "pill pill-off";
    $("#btn-logout").classList.add("hidden");
  }
  $("#twofa-form").classList.add("hidden");
}

function handleAuthResp(resp) {
  if (resp.status === "2fa_required") {
    $("#twofa-form").classList.remove("hidden");
    showMessage("Two-factor enabled — enter the 6-digit code from your authenticator/SMS.", "info");
    return;
  }
  showMessage(escapeHtml(resp.message), resp.ok ? "info" : "error");
  refreshSession();
}

async function doLogin() {
  const username = $("#login-user").value.trim();
  const password = $("#login-pass").value;
  if (!username) return showMessage("Enter your Instagram username.", "error");
  const btn = $("#btn-login");
  setBusy(btn, true, "Logging in…");
  try {
    const resp = await api("/api/login", { method: "POST", body: { username, password: password || null } });
    handleAuthResp(resp);
  } catch (e) { showMessage(escapeHtml(e.message), "error"); }
  finally { setBusy(btn, false, "Log in"); }
}

async function do2fa() {
  const code = $("#twofa-code").value.trim();
  if (!code) return showMessage("Enter the 2FA code.", "error");
  const btn = $("#btn-2fa");
  setBusy(btn, true, "Verifying…");
  try {
    const resp = await api("/api/login/2fa", { method: "POST", body: { code } });
    handleAuthResp(resp);
  } catch (e) { showMessage(escapeHtml(e.message), "error"); }
  finally { setBusy(btn, false, "Verify code"); }
}

async function doCookies() {
  const browser = (prompt("Import your logged-in session from which browser?\n(firefox / chrome / edge / brave)", "firefox") || "").trim().toLowerCase();
  if (!browser) return;
  const btn = $("#btn-cookies");
  setBusy(btn, true, "Importing…");
  try {
    const resp = await api(`/api/login/cookies?browser=${encodeURIComponent(browser)}`, { method: "POST" });
    handleAuthResp(resp);
  } catch (e) { showMessage(escapeHtml(e.message), "error"); }
  finally { setBusy(btn, false, "Import from browser"); }
}

async function doLogout() {
  try {
    const resp = await api("/api/logout", { method: "POST" });
    showMessage(escapeHtml(resp.message), "info");
  } catch (e) { showMessage(escapeHtml(e.message), "error"); }
  refreshSession();
}

// --- Crawl ------------------------------------------------------------------
// Fetch the FULL (unfiltered) post list once, then filter Posts/Videos/Reels
// in the browser — so toggling a checkbox never re-hits Instagram. The backend
// also disk-caches the list, so a repeat Crawl of the same profile is free.
let lastResult = null;      // most recent full crawl: {username, blocks}
let crawlInFlight = false;  // single-flight guard against double-clicks / parallel crawls
let cooldownTimer = null;   // 429 cooldown interval id

async function doCrawl() {
  if (crawlInFlight || cooldownTimer) return;  // don't pile on during/after a throttle
  const target = $("#target").value.trim();
  if (!target) return showMessage("Enter a profile URL, @handle, username, or post URL.", "error");
  const maxPosts = parseInt($("#max-posts").value, 10) || null;
  if (![...document.querySelectorAll(".type-filter:checked")].length) {
    return showMessage("Select at least one type to show.", "error");
  }

  const btn = $("#btn-crawl");
  crawlInFlight = true;
  setBusy(btn, true, "Crawling…");
  showMessage('<span class="spinner"></span>Talking to Instagram… (a repeat crawl is served from cache.)', "info");
  try {
    // No `types`: ask for everything and filter client-side.
    const resp = await api("/api/crawl", { method: "POST", body: { target, max_posts: maxPosts } });
    lastResult = resp;
    renderFiltered();
    hideMessage();
    setBusy(btn, false, "Crawl");
  } catch (e) {
    $("#results").innerHTML = "";
    if (e.status === 429) {
      showMessage(
        escapeHtml(e.message) +
        "<br><br>Instagram is throttling this session — repeated attempts only extend the block. " +
        "The Crawl button is paused briefly; wait a few minutes before retrying, or " +
        "<b>Import from browser</b> for a more trusted session.",
        "error");
      startCooldown(60);
    } else {
      showMessage(escapeHtml(e.message), "error");
      setBusy(btn, false, "Crawl");
    }
  } finally {
    crawlInFlight = false;
  }
}

// Re-render lastResult filtered by the current Posts/Videos/Reels checkboxes.
function renderFiltered() {
  if (!lastResult) return;
  const types = [...document.querySelectorAll(".type-filter:checked")].map((c) => c.value);
  const view = { ...lastResult, blocks: lastResult.blocks.filter((b) => types.includes(b.type)) };
  renderBlocks(view);
}

// Temporarily disable Crawl after a 429 so the user can't keep hammering Instagram.
function startCooldown(seconds) {
  const btn = $("#btn-crawl");
  if (cooldownTimer) clearInterval(cooldownTimer);
  let remaining = seconds;
  const tick = () => {
    if (remaining <= 0) {
      clearInterval(cooldownTimer);
      cooldownTimer = null;
      setBusy(btn, false, "Crawl");
      return;
    }
    btn.disabled = true;
    btn.innerHTML = `⏳ Wait ${remaining}s`;
    remaining -= 1;
  };
  tick();
  cooldownTimer = setInterval(tick, 1000);
}

function renderBlocks(resp) {
  const results = $("#results");
  results.innerHTML = "";
  if (!resp.blocks.length) {
    results.innerHTML = `<div class="empty">No matching posts found for @${escapeHtml(resp.username)}.</div>`;
    return;
  }
  for (const block of resp.blocks) {
    const card = document.createElement("div");
    card.className = "card";

    const img = document.createElement("img");
    img.className = "thumb";
    img.loading = "lazy";
    img.alt = block.type;
    img.src = `/api/thumbnail/${block.shortcode}/0`;

    const badges = document.createElement("div");
    badges.className = "badges";
    const typeBadge = document.createElement("span");
    typeBadge.className = `badge ${block.type}`;
    typeBadge.textContent = block.type;
    badges.appendChild(typeBadge);

    card.append(img, badges);

    if (block.item_count > 1) {
      const count = document.createElement("span");
      count.className = "badge count";
      count.textContent = `▦ ${block.item_count}`;
      card.appendChild(count);
    }

    const body = document.createElement("div");
    body.className = "card-body";
    const date = document.createElement("div");
    date.className = "card-date";
    date.textContent = fmtDate(block.date);
    const capEl = document.createElement("div");
    capEl.className = "card-caption";
    capEl.textContent = block.caption || "(no caption)";
    body.append(date, capEl);
    card.appendChild(body);

    card.addEventListener("click", () => openModal(block, resp.username));
    results.appendChild(card);
  }
}

// --- Modal ------------------------------------------------------------------
function openModal(block, username) {
  $("#modal-title").textContent =
    `${cap(block.type)} • ${block.item_count} item${block.item_count > 1 ? "s" : ""}`;
  $("#modal-meta").textContent = `@${username} · ${fmtDate(block.date)} · ${block.shortcode}`;
  $("#modal-caption").textContent = block.caption || "";
  $("#modal-zip").href = `/api/download-block/${block.shortcode}`;

  const grid = $("#modal-items");
  grid.innerHTML = "";
  for (const item of block.items) {
    const wrap = document.createElement("div");
    wrap.className = "item";

    let media;
    if (item.kind === "video") {
      media = document.createElement("video");
      media.controls = true;
      media.preload = "metadata";
      media.poster = `/api/thumbnail/${block.shortcode}/${item.index}`;
      media.src = `/api/download/${block.shortcode}/${item.index}?inline=1`;
    } else {
      media = document.createElement("img");
      media.loading = "lazy";
      media.src = `/api/thumbnail/${block.shortcode}/${item.index}`;
    }

    const bar = document.createElement("div");
    bar.className = "item-bar";
    const kind = document.createElement("span");
    kind.className = "item-kind";
    kind.textContent = item.width
      ? `${item.kind} · ${item.width}×${item.height}`
      : item.kind;
    const dl = document.createElement("a");
    dl.className = "btn dl";
    dl.textContent = "⬇ Download";
    dl.href = `/api/download/${block.shortcode}/${item.index}`;
    dl.setAttribute("download", "");

    bar.append(kind, dl);
    wrap.append(media, bar);
    grid.appendChild(wrap);
  }
  $("#modal").classList.remove("hidden");
}

function closeModal() {
  $("#modal").classList.add("hidden");
  $("#modal-items").innerHTML = ""; // stop any playing video
}

// --- Wire up ----------------------------------------------------------------
window.addEventListener("DOMContentLoaded", () => {
  $("#btn-login").addEventListener("click", doLogin);
  $("#btn-2fa").addEventListener("click", do2fa);
  $("#btn-cookies").addEventListener("click", doCookies);
  $("#btn-logout").addEventListener("click", doLogout);
  $("#btn-crawl").addEventListener("click", doCrawl);
  document.querySelectorAll(".type-filter").forEach((c) => c.addEventListener("change", renderFiltered));
  $("#modal-close").addEventListener("click", closeModal);

  $("#target").addEventListener("keydown", (e) => { if (e.key === "Enter") doCrawl(); });
  $("#login-pass").addEventListener("keydown", (e) => { if (e.key === "Enter") doLogin(); });
  $("#twofa-code").addEventListener("keydown", (e) => { if (e.key === "Enter") do2fa(); });

  $("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });

  refreshSession();
});
