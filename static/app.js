/* PlaceLibre — Frontend client sans framework (API REST Flask + MongoDB + Redis) */
const $ = id => document.getElementById(id);

const money = cents =>
  (Number(cents || 0) / 100).toLocaleString("fr-MA", {
    style: "currency",
    currency: "MAD",
    minimumFractionDigits: cents % 100 === 0 ? 0 : 2,
    maximumFractionDigits: 2,
  });

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const STORAGE_KEY = "placelibre_saved_tickets_v1";

let allEvents = [];
let selectedEvent = null;
let selectedEventDetail = null;
let token = null;
let selectedSeat = "";
let hold = null;
let holdTotalMs = 120000;
let serverOffsetMs = 0;
let initialQueuePos = null;
let flow = 0;
let seatRefreshTimer = null;

const messages = {
  NOT_READY: "Inventaire indisponible pour cet événement.",
  EVENT_CLOSED: "Cet événement n'est plus ouvert à la réservation.",
  EVENT_NOT_FOUND: "Événement introuvable.",
  NOT_ADMITTED: "Admission expirée. Rejoignez de nouveau la file d'attente.",
  NO_SEAT: "Plus aucune place disponible pour le moment.",
  SEAT_UNAVAILABLE: "Cette place vient d'être réservée ou vendue. Choisissez-en une autre.",
  NO_RESERVATION: "Réservation absente ou expirée.",
  EXPIRED: "Réservation expirée : la place a été libérée automatiquement.",
  ALREADY_USED: "Billet déjà utilisé : entrée refusée.",
  WRONG_EVENT: "Ce billet est associé à un autre événement.",
  TICKET_NOT_FOUND: "Billet introuvable.",
  UNAUTHORIZED: "Code agent incorrect.",
  INVALID_TOKEN: "Identifiant de billet ou jeton invalide.",
  DATABASE_UNAVAILABLE: "Base de données momentanément indisponible.",
};

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

function toast(text, type = "info") {
  const container = $("toast-container");
  if (!container) return;
  const item = el("div", text, `toast ${type}`);
  container.append(item);
  setTimeout(() => item.remove(), 4600);
}

function setBanner(id, text, type = "") {
  const node = $(id);
  if (!node) return;
  node.textContent = text || "";
  node.className = type ? `status ${type}` : "status";
}

async function api(path, method = "GET", body, headers = {}) {
  const response = await fetch("/api" + path, {
    method,
    headers: { "Content-Type": "application/json", ...headers },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  let json = {};
  try {
    json = await response.json();
  } catch (_) {
    json = {};
  }
  if (!response.ok) {
    const err = new Error(json.message || messages[json.code] || json.code || "Erreur serveur");
    err.code = json.code;
    err.payload = json;
    throw err;
  }
  return json;
}

function formatDate(dateStr) {
  if (!dateStr) return "Date à confirmer";
  const normalized = String(dateStr).replace(" ", "T");
  const d = new Date(normalized);
  if (Number.isNaN(d.getTime())) return dateStr;
  return d.toLocaleDateString("fr-FR", {
    weekday: "short", day: "2-digit", month: "long", year: "numeric",
  }) + " · " + d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
}

function formatDateTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("fr-FR");
}

function metricCard(label, value, variant = "") {
  const card = el("div", null, `metric-card ${variant}`.trim());
  card.append(el("span", label), el("strong", value));
  return card;
}

function setStepper(stepNum) {
  document.querySelectorAll("#booking-stepper .step").forEach(step => {
    const n = Number(step.dataset.step);
    step.classList.toggle("active", n === stepNum);
    step.classList.toggle("done", n < stepNum);
  });
}

/* ---- Local Saved Tickets ---- */

function getSavedTickets() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    const list = raw ? JSON.parse(raw) : [];
    return Array.isArray(list) ? list : [];
  } catch (_) {
    return [];
  }
}

function saveTicketLocally(t) {
  const existing = getSavedTickets().filter(x => x._id !== t._id);
  existing.unshift({
    _id: t._id,
    event_id: t.event_id,
    event_name: t.event_name,
    event_date: t.event_date,
    venue: t.venue || t.room_name || "",
    seat_id: t.seat_id,
    price_cents: t.price_cents,
    qr_url: t.qr_url,
  });
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(existing.slice(0, 30)));
  } catch (_) {}
}

/* ---- Navigation ---- */

function showPage(name) {
  const viewMap = {
    home: "page-events",
    events: "page-events",
    "my-tickets": "page-my-tickets",
    control: "page-control",
  };
  document.querySelectorAll(".page-view").forEach(p => {
    p.hidden = p.id !== viewMap[name];
  });
  if ($("hero-section")) {
    $("hero-section").hidden = name !== "home";
  }
  document.querySelectorAll(".nav-link[data-page]").forEach(btn => {
    btn.classList.toggle("active", btn.dataset.page === name);
  });
  setBanner("global-error", "");
  const nav = $("main-nav");
  if (nav) nav.classList.remove("open");

  if (name === "home" || name === "events") {
    loadEvents();
    if (name === "events") {
      setTimeout(() => $("catalog-section")?.scrollIntoView({ behavior: "smooth" }), 80);
    }
  } else if (name === "my-tickets") {
    renderMyTickets();
  } else if (name === "control") {
    loadControlEvents();
  }
}

document.querySelectorAll("[data-page]").forEach(btn => {
  btn.addEventListener("click", () => showPage(btn.dataset.page));
});

$("mobile-menu-toggle")?.addEventListener("click", () => {
  const nav = $("main-nav");
  const open = nav.classList.toggle("open");
  $("mobile-menu-toggle").setAttribute("aria-expanded", String(open));
});

$("hero-explore-btn")?.addEventListener("click", () => {
  $("catalog-section")?.scrollIntoView({ behavior: "smooth" });
});

/* ---- Catalog & Filters ---- */

function renderSkeletons() {
  const list = $("event-list");
  if (!list) return;
  list.replaceChildren(...Array.from({ length: 3 }, () => el("div", null, "skeleton-card")));
}

function populateCityFilter(events) {
  const select = $("filter-city");
  if (!select) return;
  const current = select.value;
  const cities = [...new Set(events.map(e => e.city).filter(Boolean))].sort((a, b) => a.localeCompare(b, "fr"));
  select.replaceChildren(
    el("option", "Toutes les villes"),
    ...cities.map(c => {
      const opt = el("option", c);
      opt.value = c;
      return opt;
    })
  );
  select.firstChild.value = "";
  if (cities.includes(current)) select.value = current;
}

function renderEvents() {
  const list = $("event-list");
  if (!list) return;
  const q = ($("filter-search")?.value || "").trim().toLowerCase();
  const cat = ($("filter-category")?.value || "").trim().toLowerCase();
  const city = ($("filter-city")?.value || "").trim().toLowerCase();
  const dateFilter = ($("filter-date")?.value || "").trim();

  const filtered = allEvents.filter(e => {
    if (q) {
      const hay = [e.name, e.kind, e.city, e.venue, e.room_name, e.description].join(" ").toLowerCase();
      if (!hay.includes(q)) return false;
    }
    if (cat) {
      const ek = String(e.kind || "").toLowerCase();
      const match = ek === cat || (cat === "sport" && ek === "match") || (cat === "théâtre" && ek === "spectacle");
      if (!match) return false;
    }
    if (city && String(e.city || "").toLowerCase() !== city) return false;
    if (dateFilter && !String(e.date || "").startsWith(dateFilter)) return false;
    return true;
  });

  if (!filtered.length) {
    const empty = el("div", null, "empty-state");
    empty.style.gridColumn = "1 / -1";
    empty.append(
      el("h3", allEvents.length ? "Aucun événement ne correspond à vos filtres" : "Aucun événement disponible pour le moment"),
      el("p", allEvents.length ? "Essayez de modifier ou réinitialiser vos critères de recherche." : "Créez un événement depuis l'espace Administration ou lancez seed.py.")
    );
    list.replaceChildren(empty);
    return;
  }

  list.replaceChildren(...filtered.map(e => {
    const card = el("article", null, "event-card");

    const cover = el("div", null, "event-cover");
    const img = document.createElement("img");
    img.src = e.cover_image || "/static/covers/autre.svg";
    img.alt = e.name;
    img.loading = "lazy";
    img.onerror = () => { img.src = "/static/covers/autre.svg"; };
    const badges = el("div", null, "event-badges");
    badges.append(el("span", e.kind, "badge badge-category"));
    const avail = Number(e.available_count || 0);
    const pillClass = avail === 0 ? "soldout" : (avail <= 15 ? "low" : "");
    badges.append(el("span", avail > 0 ? `${avail} places` : "Complet", `badge badge-gold ${pillClass}`.trim()));
    cover.append(img, badges);

    const body = el("div", null, "event-body");
    body.append(el("h3", e.name, "event-title"));

    const meta = el("div", null, "event-meta");
    meta.innerHTML = "";
    const dateRow = el("div", null, "meta-row");
    dateRow.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/></svg>';
    dateRow.append(el("span", formatDate(e.date)));
    const venueRow = el("div", null, "meta-row");
    venueRow.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20 10c0 6-8 12-8 12s-8-6-8-12a8 8 0 0 1 16 0Z"/><circle cx="12" cy="10" r="3"/></svg>';
    venueRow.append(el("span", [e.city, e.venue || e.room_name].filter(Boolean).join(" — ")));
    meta.append(dateRow, venueRow);

    const footer = el("div", null, "event-footer");
    const priceWrap = el("div", null, "event-price");
    priceWrap.append(el("span", "À partir de"), el("strong", money(e.min_price_cents)));
    const btn = el("button", avail > 0 ? "Réserver maintenant" : "Complet", "btn btn-primary btn-sm");
    btn.type = "button";
    btn.disabled = avail === 0 || !e.redis_ready;
    btn.addEventListener("click", () => openEvent(e._id));
    footer.append(priceWrap, btn);

    body.append(meta, footer);
    card.append(cover, body);
    return card;
  }));
}

async function loadEvents() {
  renderSkeletons();
  try {
    allEvents = await api("/events");
    populateCityFilter(allEvents);
    renderEvents();
    setBanner("global-error", "");
  } catch (err) {
    $("event-list")?.replaceChildren();
    setBanner("global-error", err.message, "error");
  }
}

["filter-search", "filter-category", "filter-city", "filter-date"].forEach(id => {
  $(id)?.addEventListener("input", renderEvents);
  $(id)?.addEventListener("change", renderEvents);
});

$("filter-reset")?.addEventListener("click", () => {
  $("filter-search").value = "";
  $("filter-category").value = "";
  $("filter-city").value = "";
  $("filter-date").value = "";
  renderEvents();
});

$("refresh-events-btn")?.addEventListener("click", () => {
  loadEvents();
  toast("Catalogue actualisé", "success");
});

/* ---- Booking Flow ---- */

function stopSeatAutoRefresh() {
  if (seatRefreshTimer) {
    clearInterval(seatRefreshTimer);
    seatRefreshTimer = null;
  }
}

async function openEvent(id) {
  stopSeatAutoRefresh();
  selectedEvent = id;
  selectedEventDetail = null;
  token = null;
  selectedSeat = "";
  hold = null;
  initialQueuePos = null;
  ++flow;

  $("booking").hidden = false;
  $("step-join").hidden = false;
  $("join").disabled = false;
  $("step-queue").hidden = true;
  $("step-seats").hidden = true;
  $("step-hold").hidden = true;
  $("step-ticket").hidden = true;
  setStepper(1);
  setBanner("booking-status", "");
  $("seat-selected").textContent = "Sélectionnez une place verte ou laissez le choix automatique.";

  try {
    await refreshEvent();
    $("booking").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    setBanner("booking-status", err.message, "error");
  }
}

$("close-booking")?.addEventListener("click", () => {
  stopSeatAutoRefresh();
  ++flow;
  $("booking").hidden = true;
});

async function refreshEvent() {
  const id = selectedEvent;
  if (!id) return;
  const detail = await api(`/events/${id}`);
  if (id !== selectedEvent) return;
  selectedEventDetail = detail;
  if (detail.inventory?.server_time) {
    serverOffsetMs = detail.inventory.server_time - Date.now();
  }
  const e = detail.event;
  const state = detail.inventory;

  $("booking-category").textContent = e.kind || "Événement";
  $("event-name").textContent = e.name;
  $("event-info").textContent = `${formatDate(e.date)} · ${e.city || ""} — ${e.venue || detail.room.name}`;
  $("event-description").textContent = e.description || "";
  $("inventory-metrics").replaceChildren(
    metricCard("Disponibles", state.remaining, "green"),
    metricCard("Réservées", state.held, "gold"),
    metricCard("Vendues", state.sold),
    metricCard("En file d'attente", state.waiting, "pink")
  );
  renderSeats(detail);
}

function renderSeats(detail) {
  const available = new Set(detail.inventory.available || []);
  const heldSet = new Set(detail.inventory.held_seats || []);
  const soldSet = new Set(detail.inventory.sold_seats || []);
  const container = $("seats");
  container.replaceChildren();

  for (const section of detail.room.sections) {
    const box = el("div", null, "section-seats");
    const head = el("div", null, "section-seats-head");
    head.append(
      el("h4", `Section ${section}`),
      el("span", money(detail.event.tariffs[section]), "section-price-tag")
    );
    box.append(head);

    const rows = new Map();
    detail.room.seats
      .filter(s => s.section === section)
      .forEach(s => {
        if (!rows.has(s.row)) {
          const row = el("div", null, "seat-row");
          row.append(el("span", `R${s.row}`, "row-label"));
          box.append(row);
          rows.set(s.row, row);
        }
        const btn = el("button", String(s.number), "seat");
        btn.type = "button";
        btn.setAttribute("aria-label", `Place ${s.id}`);

        if (soldSet.has(s.id)) {
          btn.classList.add("sold");
          btn.disabled = true;
          btn.title = `${s.id} — Place vendue`;
        } else if (heldSet.has(s.id)) {
          btn.classList.add("held");
          btn.disabled = true;
          btn.title = `${s.id} — Temporairement réservée`;
        } else if (!available.has(s.id)) {
          btn.classList.add("sold");
          btn.disabled = true;
          btn.title = `${s.id} — Indisponible`;
        } else {
          btn.title = `${s.id} — Disponible (${money(detail.event.tariffs[section])})`;
          if (s.id === selectedSeat) btn.classList.add("chosen");
          btn.addEventListener("click", () => {
            selectedSeat = s.id;
            document.querySelectorAll("#seats .seat.chosen").forEach(node => node.classList.remove("chosen"));
            btn.classList.add("chosen");
            $("seat-selected").textContent = `Place sélectionnée : ${s.id} — ${money(detail.event.tariffs[section])}`;
          });
        }
        rows.get(s.row).append(btn);
      });
    container.append(box);
  }
}

$("join")?.addEventListener("click", async () => {
  const current = ++flow;
  const id = selectedEvent;
  $("join").disabled = true;
  setStepper(2);
  try {
    const order = await api(`/events/${id}/queue`, "POST", {});
    if (current !== flow) return;
    token = order.token;
    initialQueuePos = Math.max(1, order.position || 1);
    $("step-join").hidden = true;
    $("step-queue").hidden = false;
    $("queue-position-num").textContent = `#${initialQueuePos}`;
    $("queue-progress-bar").style.width = "15%";
    setBanner("booking-status", "Vous êtes dans la file d'attente virtuelle.");

    while (current === flow) {
      const state = await api(`/events/${id}/queue/${token}`);
      if (current !== flow) return;
      if (state.server_time) serverOffsetMs = state.server_time - Date.now();

      if (state.state === "ADMITTED") {
        $("queue-progress-bar").style.width = "100%";
        $("step-queue").hidden = true;
        $("step-seats").hidden = false;
        setStepper(3);
        setBanner("booking-status", "C'est votre tour ! Sélectionnez votre place avant l'expiration de votre accès.", "success");
        toast("Vous êtes admis à choisir votre place !", "success");
        await refreshEvent();
        startAdmissionTimer(current, state.expires_at);
        stopSeatAutoRefresh();
        seatRefreshTimer = setInterval(() => {
          if (current === flow && !$("step-seats").hidden) {
            refreshEvent().catch(() => {});
          }
        }, 3500);
        return;
      }
      if (state.state !== "WAITING") {
        throw new Error(messages.NOT_ADMITTED);
      }
      const pos = Math.max(1, state.position || 1);
      if (pos > initialQueuePos) initialQueuePos = pos;
      const pct = Math.min(92, Math.max(12, Math.round(((initialQueuePos - pos + 1) / initialQueuePos) * 100)));
      $("queue-position-num").textContent = `#${pos}`;
      $("queue-progress-bar").style.width = `${pct}%`;
      $("queue-progress-label").textContent =
        state.waiting ? `${state.waiting} personne(s) en attente · progression ${pct} %` : `Progression ${pct} %`;
      await sleep(750);
    }
  } catch (err) {
    if (current === flow) {
      $("step-queue").hidden = true;
      $("step-join").hidden = false;
      $("join").disabled = false;
      setStepper(1);
      setBanner("booking-status", err.message, "error");
    }
  }
});

async function startAdmissionTimer(current, expiresAt) {
  const badge = $("admission-timer");
  while (current === flow && !$("step-seats").hidden && expiresAt) {
    const serverNow = Date.now() + serverOffsetMs;
    const secs = Math.max(0, Math.ceil((expiresAt - serverNow) / 1000));
    badge.textContent = `Accès : ${String(secs).padStart(2, "0")}s restantes`;
    if (secs === 0) break;
    await sleep(500);
  }
}

$("reserve")?.addEventListener("click", async () => {
  const id = selectedEvent;
  const current = flow;
  $("reserve").disabled = true;
  try {
    const r = await api(`/events/${id}/reserve`, "POST", { token, seat: selectedSeat });
    if (current !== flow) return;
    stopSeatAutoRefresh();
    hold = r.reservation;
    if (r.server_time) serverOffsetMs = r.server_time - Date.now();
    holdTotalMs = Math.max(1000, r.remaining_ms || (hold.expires_at - (Date.now() + serverOffsetMs)));

    $("hold-info").textContent = `Place ${hold.seat} · ${money(hold.price_cents)}`;
    $("step-seats").hidden = true;
    $("step-hold").hidden = false;
    $("confirm").disabled = false;
    setStepper(4);
    setBanner("booking-status", "Place temporairement réservée. Confirmez avant la fin du compte à rebours.", "success");
    toast(`Place ${hold.seat} bloquée temporairement`, "success");
    await refreshEvent();
    runHoldCountdown(current);
  } catch (err) {
    if (current !== flow) return;
    setBanner("booking-status", err.message, "error");
    selectedSeat = "";
    $("seat-selected").textContent = "Sélectionnez une autre place verte ou laissez le choix automatique.";
    if (["NOT_ADMITTED", "NO_SEAT", "EXPIRED", "EVENT_CLOSED"].includes(err.code)) {
      stopSeatAutoRefresh();
      $("step-seats").hidden = true;
      $("step-join").hidden = false;
      $("join").disabled = false;
      setStepper(1);
    }
    try { await refreshEvent(); } catch (_) {}
  } finally {
    $("reserve").disabled = false;
  }
});

async function runHoldCountdown(current) {
  while (current === flow && hold) {
    const serverNow = Date.now() + serverOffsetMs;
    const remainingMs = Math.max(0, hold.expires_at - serverNow);
    const seconds = Math.ceil(remainingMs / 1000);
    const mm = String(Math.floor(seconds / 60)).padStart(2, "0");
    const ss = String(seconds % 60).padStart(2, "0");
    const timerEl = $("countdown");
    timerEl.textContent = `${mm}:${ss}`;
    timerEl.classList.toggle("urgent", seconds <= 20);
    const pct = Math.max(0, Math.min(100, (remainingMs / holdTotalMs) * 100));
    $("hold-progress-bar").style.width = `${pct}%`;

    if (seconds === 0) {
      if ($("confirm").disabled) return;
      ++flow;
      hold = null;
      $("step-hold").hidden = true;
      $("step-join").hidden = false;
      $("join").disabled = false;
      setStepper(1);
      setBanner("booking-status", messages.EXPIRED, "error");
      toast("Réservation expirée : place libérée", "warning");
      try { await refreshEvent(); } catch (_) {}
      return;
    }
    await sleep(250);
  }
}

$("confirm")?.addEventListener("click", async () => {
  const current = flow;
  const id = selectedEvent;
  $("confirm").disabled = true;
  try {
    const r = await api(`/events/${id}/confirm`, "POST", { token });
    if (current !== flow) return;
    hold = null;
    setBanner("booking-status", "Vente acceptée par Redis. Persistance MongoDB et génération du billet QR en cours...");

    let final = null;
    for (let i = 0; i < 60 && current === flow; i++) {
      try {
        final = await api(`/tickets/${r.ticket.id}`);
        break;
      } catch (e) {
        if (!["TICKET_NOT_FOUND", "DATABASE_UNAVAILABLE"].includes(e.code)) throw e;
        await sleep(450);
      }
    }
    if (current !== flow) return;
    if (!final) {
      throw new Error("Billet en cours d'émission. Cliquez de nouveau sur Confirmer (sans double débit).");
    }
    const t = final.ticket;
    saveTicketLocally(t);
    $("step-hold").hidden = true;
    $("step-ticket").hidden = false;
    setStepper(5);
    $("ticket-event-name").textContent = t.event_name;
    $("ticket-date").textContent = formatDate(t.event_date);
    $("ticket-venue").textContent = [t.city, t.venue || t.room_name].filter(Boolean).join(" — ") || "—";
    $("ticket-seat").textContent = t.seat_row && t.seat_number
      ? `${t.seat_section} · R${t.seat_row} · P${t.seat_number} (${t.seat_id})`
      : t.seat_id;
    $("ticket-price").textContent = money(t.price_cents);
    $("ticket-code-display").textContent = `ID Billet : ${t._id}`;
    $("ticket-qr").src = t.qr_url;
    $("qr-download").href = t.qr_url;
    setBanner("booking-status", "Félicitations ! Votre billet électronique a été enregistré avec succès.", "success");
    toast("Billet généré et ajouté à « Mes billets » !", "success");
    await refreshEvent();
  } catch (err) {
    if (current !== flow) return;
    setBanner("booking-status", err.message, "error");
    $("confirm").disabled = false;
    if (["EXPIRED", "NO_RESERVATION"].includes(err.code)) {
      hold = null;
      $("step-hold").hidden = true;
      $("step-join").hidden = false;
      $("join").disabled = false;
      setStepper(1);
      try { await refreshEvent(); } catch (_) {}
    }
  }
});

$("print-ticket")?.addEventListener("click", () => window.print());

/* ---- My Tickets Page ---- */

function renderTicketCardMarkup(t) {
  const wrap = el("div", null, "eticket");
  const main = el("div", null, "eticket-main");
  const brand = el("div", null, "eticket-brand");
  const statusBadge = t.used
    ? el("span", `Utilisé${t.used_at ? " le " + formatDateTime(t.used_at) : ""}`, "badge badge-status-closed")
    : el("span", "Valide", "badge badge-status-active");
  brand.append(statusBadge, el("strong", "PlaceLibre"));

  const grid = el("div", null, "eticket-grid");
  const addField = (lbl, val, gold = false) => {
    const f = el("div", null, `eticket-field ${gold ? "gold" : ""}`.trim());
    f.append(el("span", lbl), el("strong", val));
    grid.append(f);
  };
  addField("Date et heure", formatDate(t.event_date));
  addField("Salle / Lieu", [t.city, t.venue || t.room_name].filter(Boolean).join(" — ") || "—");
  addField("Place", t.seat_id);
  addField("Prix", money(t.price_cents), true);

  main.append(brand, el("h2", t.event_name), grid, el("div", `ID Billet : ${t._id}`, "eticket-id"));

  const qrSide = el("div", null, "eticket-qr-side");
  const frame = el("div", null, "qr-frame");
  const img = document.createElement("img");
  img.src = t.qr_url || `/api/tickets/${t._id}/qr`;
  img.alt = "QR code du billet";
  frame.append(img);
  const dl = el("a", "Télécharger QR", "btn btn-primary btn-sm");
  dl.href = t.qr_url || `/api/tickets/${t._id}/qr`;
  dl.download = `billet-${t._id.slice(0, 8)}.png`;
  qrSide.append(frame, dl);
  wrap.append(main, qrSide);
  return wrap;
}

function renderMyTickets() {
  const list = $("my-tickets-list");
  if (!list) return;
  const saved = getSavedTickets();
  if (!saved.length) {
    const empty = el("div", null, "empty-state");
    empty.append(
      el("h3", "Aucun billet enregistré sur cet appareil"),
      el("p", "Vos billets achetés apparaîtront automatiquement ici. Vous pouvez aussi rechercher un billet ci-dessus par son identifiant.")
    );
    list.replaceChildren(empty);
    return;
  }
  list.replaceChildren(...saved.map(item => {
    const row = el("div", null, "saved-ticket-row");
    const info = el("div");
    info.append(
      el("strong", item.event_name),
      el("p", `${formatDate(item.event_date)} · Place ${item.seat_id} · ${money(item.price_cents)}`),
      el("span", item._id, "field-hint")
    );
    const btn = el("button", "Voir le billet QR", "btn btn-secondary btn-sm");
    btn.type = "button";
    btn.addEventListener("click", async () => {
      try {
        const res = await api(`/tickets/${item._id}`);
        $("lookup-ticket-preview").replaceChildren(renderTicketCardMarkup(res.ticket));
        $("lookup-ticket-preview").scrollIntoView({ behavior: "smooth" });
      } catch (err) {
        toast(err.message, "error");
      }
    });
    row.append(info, btn);
    return row;
  }));
}

$("lookup-ticket-form")?.addEventListener("submit", async e => {
  e.preventDefault();
  let id = $("lookup-ticket-input").value.trim();
  try {
    const url = new URL(id);
    id = url.searchParams.get("ticket") || id;
  } catch (_) {}
  try {
    const res = await api(`/tickets/${id}`);
    $("lookup-ticket-preview").replaceChildren(renderTicketCardMarkup(res.ticket));
    saveTicketLocally(res.ticket);
    renderMyTickets();
  } catch (err) {
    $("lookup-ticket-preview").replaceChildren(el("p", err.message, "status error"));
  }
});

/* ---- Control Page ---- */

async function loadControlEvents() {
  const select = $("check-event");
  if (!select) return;
  try {
    const events = await api("/control/events");
    if (!events.length) {
      select.replaceChildren(el("option", "Aucun événement disponible"));
      return;
    }
    select.replaceChildren(...events.map(e => {
      const opt = el("option", `${e.name} (${e.date})${e.status !== "active" ? " — " + e.status : ""}`);
      opt.value = e._id;
      return opt;
    }));
  } catch (err) {
    toast(err.message, "error");
  }
}

function renderControlResult(type, title, lines) {
  const icons = {
    valid: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><path d="M20 6 9 17l-5-5"/></svg>',
    used: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4M12 17h.01"/></svg>',
    notfound: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><circle cx="12" cy="12" r="10"/><path d="m15 9-6 6M9 9l6 6"/></svg>',
    wrong: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M16 3h5v5M4 20 21 3M21 16v5h-5M15 15l6 6M4 4l5 5"/></svg>',
  };
  const card = el("div", null, `control-result-card ${type}`);
  const icon = el("div", null, "control-result-icon");
  icon.innerHTML = icons[type] || icons.notfound;
  const body = el("div");
  body.append(el("h3", title));
  lines.filter(Boolean).forEach(line => body.append(el("p", line)));
  card.append(icon, body);
  $("control-result-container").replaceChildren(card);
}

$("control-form")?.addEventListener("submit", async e => {
  e.preventDefault();
  let id = $("ticket-id").value.trim();
  try {
    const url = new URL(id);
    id = url.searchParams.get("ticket") || id;
  } catch (_) {}
  try {
    const res = await api(
      "/control",
      "POST",
      { ticket_id: id, event_id: $("check-event").value },
      { "X-Staff-Pin": $("staff-pin").value }
    );
    renderControlResult("valid", "Billet valide — Entrée autorisée", [
      `Événement : ${res.event_name || $("check-event").value}`,
      `Place : ${res.seat_id} · Prix : ${money(res.price_cents)}`,
      `Validé le : ${formatDateTime(res.checked_at)}`,
    ]);
    toast("Entrée autorisée", "success");
  } catch (err) {
    const code = err.code;
    const p = err.payload || {};
    if (code === "ALREADY_USED") {
      renderControlResult("used", "Billet déjà utilisé — Entrée refusée", [
        `Place : ${p.seat_id || "—"}`,
        p.used_at ? `Première validation : ${formatDateTime(p.used_at)}` : "Ce billet a déjà été scanné.",
      ]);
    } else if (code === "WRONG_EVENT") {
      renderControlResult("wrong", "Billet associé à un autre événement", [
        `Événement réel du billet : ${p.actual_event_name || p.actual_event_id || "Autre"}`,
        p.seat_id ? `Place : ${p.seat_id}` : "",
      ]);
    } else if (code === "TICKET_NOT_FOUND") {
      renderControlResult("notfound", "Billet introuvable", [
        "Aucun billet ne correspond à cet identifiant dans MongoDB.",
      ]);
    } else {
      renderControlResult("notfound", err.message, []);
    }
  }
});

$("control-clear-btn")?.addEventListener("click", () => {
  $("ticket-id").value = "";
  $("control-result-container").replaceChildren();
  $("ticket-id").focus();
});

/* ---- Init ---- */

(function init() {
  const initialPage = document.body.dataset.initialPage || "home";
  if (document.body.dataset.control === "yes" || initialPage === "control") {
    const ticketParam = new URLSearchParams(location.search).get("ticket");
    if (ticketParam && $("ticket-id")) $("ticket-id").value = ticketParam;
    showPage("control");
  } else {
    showPage(initialPage);
  }
})();
