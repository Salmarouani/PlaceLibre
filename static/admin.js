/* PlaceLibre — Console d'administration & Création d'événements */
const $ = id => document.getElementById(id);

const money = cents =>
  (Number(cents || 0) / 100).toLocaleString("fr-MA", {
    style: "currency",
    currency: "MAD",
    minimumFractionDigits: Number(cents || 0) % 100 === 0 ? 0 : 2,
    maximumFractionDigits: 2,
  });

const CATEGORY_COVERS = {
  Concert: "/static/covers/concert.svg",
  Sport: "/static/covers/sport.svg",
  "Théâtre": "/static/covers/theatre.svg",
  Festival: "/static/covers/festival.svg",
  "Conférence": "/static/covers/conference.svg",
  Autre: "/static/covers/autre.svg",
};

const STATUS_LABELS = {
  active: "Actif",
  closed: "Fermé",
  archived: "Archivé",
  initializing: "Initialisation",
  init_failed: "Échec init.",
};

let adminEventsCache = [];
let roomsCache = [];
let roomMode = "new";
let sectionDrafts = [
  { name: "VIP", rows: 2, seats_per_row: 8, price_mad: 450 },
  { name: "STANDARD", rows: 5, seats_per_row: 10, price_mad: 200 },
];

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

function toast(text, type = "info") {
  const box = $("toast-container");
  if (!box) return;
  const item = el("div", text, `toast ${type}`);
  box.append(item);
  setTimeout(() => item.remove(), 4800);
}

function setStatus(id, text, type = "error") {
  const node = $(id);
  if (!node) return;
  node.textContent = text || "";
  node.className = text ? `status ${type}` : "status";
}

async function api(path, method = "GET", body) {
  const opts = { method, headers: {} };
  if (body instanceof FormData) {
    opts.body = body;
  } else if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const resp = await fetch("/api" + path, opts);
  let json = {};
  try {
    json = await resp.json();
  } catch (_) {}
  if (!resp.ok) {
    const err = new Error(json.message || json.code || "Erreur serveur");
    err.code = json.code;
    err.status = resp.status;
    throw err;
  }
  return json;
}

function toDatetimeLocal(dateStr) {
  if (!dateStr) return "";
  return String(dateStr).replace(" ", "T").slice(0, 16);
}

function openModal(id) {
  const m = $(id);
  if (m) m.hidden = false;
}

function closeModal(id) {
  const m = $(id);
  if (m) m.hidden = true;
}

document.querySelectorAll("[data-close-modal]").forEach(btn => {
  btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
});

document.querySelectorAll(".modal-backdrop").forEach(backdrop => {
  backdrop.addEventListener("click", e => {
    if (e.target === backdrop) backdrop.hidden = true;
  });
});

/* =========================================================
   PAGE : DASHBOARD ADMINISTRATEUR
   ========================================================= */

function kpiCard(label, value, sub, iconSvg, variant = "") {
  const card = el("div", null, `kpi-card ${variant}`.trim());
  const head = el("div", null, "kpi-head");
  const icon = el("span", null, `kpi-icon ${variant}`.trim());
  icon.innerHTML = iconSvg;
  head.append(el("span", label), icon);
  card.append(head, el("div", value, "kpi-value"));
  if (sub) card.append(el("div", sub, "kpi-sub"));
  return card;
}

async function loadDashboard() {
  const includeTest = $("toggle-test-events")?.checked ? "1" : "0";
  try {
    const data = await api(`/admin/dashboard?include_test=${includeTest}`);
    const k = data.kpis;
    adminEventsCache = data.events || [];

    $("kpi-grid").replaceChildren(
      kpiCard(
        "Total événements",
        String(k.total_events),
        `${k.active_events} actifs · ${k.closed_events} fermés · ${k.archived_events} archivés`,
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/></svg>'
      ),
      kpiCard(
        "Billets vendus",
        String(k.sold_tickets),
        `${k.checked_in} validés à l'entrée`,
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M2 9a3 3 0 0 1 0 6v2a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-2a3 3 0 0 1 0-6V7a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2Z"/></svg>',
        "green"
      ),
      kpiCard(
        "Places disponibles",
        String(k.available_seats),
        `Sur ${k.capacity} places totales`,
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20 6 9 17l-5-5"/></svg>',
        "green"
      ),
      kpiCard(
        "Réservations temp.",
        String(k.held_reservations),
        "En cours de confirmation Redis",
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>',
        "orange"
      ),
      kpiCard(
        "Chiffre d'affaires",
        money(k.revenue_cents),
        "Billets émis MongoDB",
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 2v20M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6"/></svg>',
        "gold"
      ),
      kpiCard(
        "Taux de remplissage",
        `${k.occupancy_pct} %`,
        k.pending_outbox ? `${k.pending_outbox} écritures en attente` : "Outbox synchronisée",
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 3v18h18"/><path d="m7 14 4-4 4 4 5-6"/></svg>',
        "gold"
      ),
      kpiCard(
        "Files d'attente",
        String(k.waiting_people),
        `${k.admitted_people} personne(s) admise(s)`,
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/></svg>'
      )
    );

    renderAdminTable(adminEventsCache);
  } catch (err) {
    if (err.status === 401) {
      $("admin-dashboard-section").hidden = true;
      $("admin-login-section").hidden = false;
      return;
    }
    toast(err.message, "error");
  }
}

function renderAdminTable(events) {
  const tbody = $("admin-events-tbody");
  if (!tbody) return;
  if (!events.length) {
    const tr = el("tr");
    const td = el("td", "Aucun événement trouvé. Créez votre premier événement !");
    td.colSpan = 11;
    td.style.textAlign = "center";
    td.style.color = "var(--text-secondary)";
    tr.append(td);
    tbody.replaceChildren(tr);
    return;
  }

  tbody.replaceChildren(...events.map(ev => {
    const tr = el("tr");

    // Nom + badge test
    const tdName = el("td");
    tdName.append(el("strong", ev.name));
    if (ev.test_only) {
      const wrap = el("div");
      wrap.style.marginTop = "4px";
      wrap.append(el("span", "Test charge", "badge badge-test"));
      tdName.append(wrap);
    }

    const tdKind = el("td");
    tdKind.append(el("span", ev.kind, "badge badge-category"));

    const tdDate = el("td");
    tdDate.append(el("div", ev.date), el("span", `${ev.city} — ${ev.venue || ev.room_name}`, "field-hint"));

    const tdStatus = el("td");
    tdStatus.append(el("span", STATUS_LABELS[ev.status] || ev.status, `badge badge-status-${ev.status}`));
    if (!ev.redis_ready) {
      const warn = el("div", "Redis non prêt", "field-hint");
      warn.style.color = "#ff8ea7";
      tdStatus.append(warn);
    }

    const tdCap = el("td", String(ev.capacity));
    const tdSold = el("td");
    tdSold.append(el("strong", String(ev.sold_count)));
    const pTrack = el("div", null, "progress-track slim");
    const pFill = el("div", null, "progress-fill");
    pFill.style.width = `${Math.min(100, ev.occupancy_pct || 0)}%`;
    pTrack.append(pFill);
    tdSold.append(pTrack);

    const tdAvail = el("td", String(ev.available_count));
    const tdHeld = el("td", String(ev.held_count));
    const tdWait = el("td", String(ev.waiting_count));
    const tdRev = el("td");
    const revStrong = el("strong", money(ev.revenue_cents));
    revStrong.style.color = "var(--accent-gold)";
    tdRev.append(revStrong);

    const tdActions = el("td");
    const actions = el("div", null, "table-actions");

    const statsBtn = el("button", "Stats", "btn btn-secondary btn-sm");
    statsBtn.type = "button";
    statsBtn.addEventListener("click", () => openEventStatsModal(ev._id));

    const editBtn = el("button", "Modifier", "btn btn-secondary btn-sm");
    editBtn.type = "button";
    editBtn.addEventListener("click", () => openEditEventModal(ev));

    actions.append(statsBtn, editBtn);

    if (ev.status === "active") {
      const closeBtn = el("button", "Fermer", "btn btn-secondary btn-sm");
      closeBtn.type = "button";
      closeBtn.addEventListener("click", () => changeEventStatus(ev._id, "closed"));
      actions.append(closeBtn);
    } else if (ev.status === "closed" || ev.status === "archived") {
      if (ev.redis_ready) {
        const reopenBtn = el("button", "Ouvrir", "btn btn-gold btn-sm");
        reopenBtn.type = "button";
        reopenBtn.addEventListener("click", () => changeEventStatus(ev._id, "active"));
        actions.append(reopenBtn);
      }
    }
    if (ev.status !== "archived") {
      const archBtn = el("button", "Archiver", "btn btn-ghost btn-sm");
      archBtn.type = "button";
      archBtn.addEventListener("click", () => changeEventStatus(ev._id, "archived"));
      actions.append(archBtn);
    }

    const delBtn = el("button", "Supprimer", "btn btn-danger btn-sm");
    delBtn.type = "button";
    delBtn.disabled = !ev.can_delete;
    delBtn.title = ev.can_delete
      ? "Supprimer définitivement cet événement"
      : "Impossible : billets, réservations ou file d'attente actifs.";
    delBtn.addEventListener("click", () => deleteEventAction(ev));
    actions.append(delBtn);

    tdActions.append(actions);
    tr.append(tdName, tdKind, tdDate, tdStatus, tdCap, tdSold, tdAvail, tdHeld, tdWait, tdRev, tdActions);
    return tr;
  }));
}

async function openEventStatsModal(eventId) {
  openModal("stats-modal");
  $("stats-modal-body").replaceChildren(el("p", "Chargement des statistiques..."));
  try {
    const data = await api(`/admin/events/${eventId}/stats`);
    const ev = data.event;
    $("stats-modal-title").textContent = ev.name;

    const metrics = el("div", null, "metrics-grid");
    const addM = (lbl, val, cls = "") => {
      const c = el("div", null, `metric-card ${cls}`.trim());
      c.append(el("span", lbl), el("strong", String(val)));
      metrics.append(c);
    };
    addM("Billets vendus", ev.sold_count, "green");
    addM("Recettes", money(ev.revenue_cents), "gold");
    addM("Remplissage", `${ev.occupancy_pct} %`, "gold");
    addM("Entrées validées", ev.checked_in_count);
    addM("Dispo. Redis", ev.available_count, "green");
    addM("Réservés temp.", ev.held_count);
    addM("En file FIFO", ev.waiting_count, "pink");
    addM("Pending outbox", ev.pending_count);

    const wrap = el("div", null, "table-wrap");
    const tbl = el("table");
    const thead = el("thead");
    const hr = el("tr");
    ["Section", "Prix", "Capacité", "Vendus", "Remplissage", "Recettes", "Entrées"].forEach(h => hr.append(el("th", h)));
    thead.append(hr);
    const tb = el("tbody");
    (data.sections || []).forEach(sec => {
      const r = el("tr");
      r.append(
        el("td", sec.section),
        el("td", money(sec.price_cents)),
        el("td", String(sec.capacity)),
        el("td", String(sec.sold)),
        el("td", `${sec.occupancy_pct} %`),
        el("td", money(sec.revenue_cents)),
        el("td", String(sec.checked_in))
      );
      tb.append(r);
    });
    tbl.append(thead, tb);
    wrap.append(tbl);

    $("stats-modal-body").replaceChildren(
      el("p", `${ev.date} · ${ev.city} — ${ev.venue || ev.room_name} · Capacité : ${ev.capacity} places`),
      metrics,
      el("h3", "Répartition par section", "section-subtitle"),
      wrap
    );
  } catch (err) {
    $("stats-modal-body").replaceChildren(el("p", err.message, "status error"));
  }
}

function openEditEventModal(ev) {
  setStatus("edit-error", "");
  $("edit-event-id").value = ev._id;
  $("edit-name").value = ev.name;
  $("edit-kind").value = ev.kind;
  $("edit-date").value = toDatetimeLocal(ev.date);
  $("edit-city").value = ev.city || "";
  $("edit-venue").value = ev.venue || ev.room_name || "";
  $("edit-cover").value = ev.cover_image || "";
  $("edit-description").value = ev.description || "";

  const tGrid = $("edit-tariffs-grid");
  tGrid.replaceChildren();
  const canEditTariffs = Boolean(ev.can_edit_tariffs);
  $("edit-tariffs-note").textContent = canEditTariffs
    ? "Aucune vente ni réservation active : les tarifs peuvent être ajustés de façon atomique dans MongoDB et Redis."
    : "Tarifs verrouillés : des billets ou réservations existent déjà pour cet événement. La capacité et le plan sont également protégés.";

  Object.entries(ev.tariffs || {}).forEach(([sec, cents]) => {
    const field = el("div");
    const lbl = el("label", `Section ${sec} (MAD)`);
    const inp = el("input");
    inp.type = "number";
    inp.step = "0.01";
    inp.min = "0.01";
    inp.value = (Number(cents) / 100).toString();
    inp.dataset.section = sec;
    inp.disabled = !canEditTariffs;
    field.append(lbl, inp);
    tGrid.append(field);
  });

  openModal("edit-modal");
}

$("edit-event-form")?.addEventListener("submit", async e => {
  e.preventDefault();
  const id = $("edit-event-id").value;
  const ev = adminEventsCache.find(x => x._id === id);
  const payload = {
    name: $("edit-name").value.trim(),
    kind: $("edit-kind").value,
    date: $("edit-date").value.replace("T", " "),
    city: $("edit-city").value.trim(),
    venue: $("edit-venue").value.trim(),
    cover_image: $("edit-cover").value.trim(),
    description: $("edit-description").value.trim(),
  };
  if (ev && ev.can_edit_tariffs) {
    const tariffs_mad = {};
    document.querySelectorAll("#edit-tariffs-grid input[data-section]").forEach(inp => {
      tariffs_mad[inp.dataset.section] = inp.value;
    });
    payload.tariffs_mad = tariffs_mad;
  }
  $("edit-save-btn").disabled = true;
  try {
    await api(`/admin/events/${id}`, "PATCH", payload);
    closeModal("edit-modal");
    toast("Événement mis à jour avec succès", "success");
    await loadDashboard();
  } catch (err) {
    setStatus("edit-error", err.message, "error");
  } finally {
    $("edit-save-btn").disabled = false;
  }
});

async function changeEventStatus(eventId, status) {
  const labels = { active: "ouvrir", closed: "fermer", archived: "archiver" };
  try {
    await api(`/admin/events/${eventId}/status`, "POST", { status });
    toast(`Événement mis à jour (${STATUS_LABELS[status]})`, "success");
    await loadDashboard();
  } catch (err) {
    toast(`Impossible de ${labels[status] || "modifier"} : ${err.message}`, "error");
  }
}

async function deleteEventAction(ev) {
  if (!confirm(`Supprimer définitivement l'événement « ${ev.name} » et ses clés Redis vides ?`)) {
    return;
  }
  try {
    await api(`/admin/events/${ev._id}`, "DELETE");
    toast("Événement supprimé", "success");
    await loadDashboard();
  } catch (err) {
    toast(err.message, "error");
  }
}

$("admin-login-form")?.addEventListener("submit", async e => {
  e.preventDefault();
  setStatus("admin-login-error", "");
  $("admin-login-btn").disabled = true;
  try {
    await api("/admin/login", "POST", {
      username: $("admin-username").value.trim(),
      password: $("admin-password").value,
    });
    const nextUrl = new URLSearchParams(location.search).get("next");
    if (nextUrl && nextUrl.startsWith("/admin")) {
      location.href = nextUrl;
      return;
    }
    $("admin-login-section").hidden = true;
    $("admin-dashboard-section").hidden = false;
    $("admin-password").value = "";
    toast("Connexion administrateur réussie", "success");
    await loadDashboard();
  } catch (err) {
    setStatus("admin-login-error", err.message, "error");
  } finally {
    $("admin-login-btn").disabled = false;
  }
});

$("admin-logout-btn")?.addEventListener("click", async () => {
  try {
    await api("/admin/logout", "POST", {});
  } catch (_) {}
  $("admin-dashboard-section").hidden = true;
  $("admin-login-section").hidden = false;
  toast("Déconnecté", "info");
});

$("admin-refresh-btn")?.addEventListener("click", () => {
  loadDashboard();
  toast("Tableau de bord actualisé", "success");
});

$("toggle-test-events")?.addEventListener("change", loadDashboard);

/* =========================================================
   PAGE : CRÉATION D'ÉVÉNEMENT
   ========================================================= */

function renderSectionsBuilder() {
  const container = $("sections-builder");
  if (!container) return;
  container.replaceChildren(...sectionDrafts.map((sec, idx) => {
    const row = el("div", null, "section-builder-row");

    const mkField = (labelText, type, val, onInput, extra = {}) => {
      const wrap = el("div");
      const lbl = el("label", labelText);
      const inp = el("input");
      inp.type = type;
      inp.value = val;
      Object.entries(extra).forEach(([k, v]) => { inp[k] = v; });
      inp.addEventListener("input", () => { onInput(inp.value); updatePreview(); });
      wrap.append(lbl, inp);
      return wrap;
    };

    const nameField = mkField(`Section #${idx + 1}`, "text", sec.name, v => { sec.name = v; }, { placeholder: "VIP, Tribune...", required: true });
    const rowsField = mkField("Rangées", "number", sec.rows, v => { sec.rows = Math.max(0, Number(v) || 0); }, { min: 1, max: 100, required: true });
    const perRowField = mkField("Places / rangée", "number", sec.seats_per_row, v => { sec.seats_per_row = Math.max(0, Number(v) || 0); }, { min: 1, max: 200, required: true });
    const priceField = mkField("Prix (MAD)", "number", sec.price_mad, v => { sec.price_mad = Number(v) || 0; }, { min: 0.01, step: "0.01", required: true });

    const delBtn = el("button", "✕", "btn btn-danger btn-sm");
    delBtn.type = "button";
    delBtn.title = "Retirer cette section";
    delBtn.disabled = sectionDrafts.length <= 1;
    delBtn.addEventListener("click", () => {
      sectionDrafts.splice(idx, 1);
      $("section-count-display").value = String(sectionDrafts.length);
      renderSectionsBuilder();
      updatePreview();
    });

    row.append(nameField, rowsField, perRowField, priceField, delBtn);
    return row;
  }));
}

function renderExistingRoomTariffs() {
  const select = $("existing-room-select");
  const container = $("existing-room-tariffs");
  if (!select || !container) return;
  const room = roomsCache.find(r => r._id === select.value);
  if (!room) {
    container.replaceChildren();
    $("existing-room-info").textContent = "";
    return;
  }
  $("existing-room-info").textContent = `${room.capacity} places · ${room.sections.length} section(s) : ${room.sections.join(", ")}`;
  container.replaceChildren(...room.sections.map((sec, idx) => {
    const wrap = el("div");
    wrap.append(el("label", `Prix section ${sec} (MAD) *`));
    const inp = el("input");
    inp.type = "number";
    inp.min = "0.01";
    inp.step = "0.01";
    inp.value = String(idx === 0 ? 350 : 180);
    inp.dataset.existingSection = sec;
    inp.addEventListener("input", updatePreview);
    wrap.append(inp);
    return wrap;
  }));
}

function getPreviewLayout() {
  if (roomMode === "new") {
    return sectionDrafts.map(s => ({
      name: (s.name || "SECTION").trim().toUpperCase(),
      rows: Number(s.rows) || 0,
      seats_per_row: Number(s.seats_per_row) || 0,
      price_mad: Number(s.price_mad) || 0,
    }));
  }
  const room = roomsCache.find(r => r._id === $("existing-room-select")?.value);
  if (!room) return [];
  const prices = {};
  document.querySelectorAll("[data-existing-section]").forEach(inp => {
    prices[inp.dataset.existingSection] = Number(inp.value) || 0;
  });
  return (room.layout || []).map(l => ({
    name: l.name,
    rows: l.rows,
    seats_per_row: l.seats_per_row,
    price_mad: prices[l.name] || 0,
  }));
}

function updatePreview() {
  if (!$("preview-name")) return;
  const name = $("ev-name").value.trim() || "Nouvel événement";
  const kind = $("ev-kind").value || "Concert";
  const city = $("ev-city").value.trim() || "Ville";
  const dateRaw = $("ev-date").value;
  const coverUrl = $("ev-cover-url").value.trim();

  $("preview-name").textContent = name;
  $("preview-meta").textContent = `${kind} · ${city}${dateRaw ? " · " + dateRaw.replace("T", " ") : ""}`;
  $("preview-cover-img").src = coverUrl || CATEGORY_COVERS[kind] || "/static/covers/autre.svg";
  $("preview-cover-img").onerror = () => {
    $("preview-cover-img").src = CATEGORY_COVERS[kind] || "/static/covers/autre.svg";
  };

  const layout = getPreviewLayout();
  const totalCap = layout.reduce((sum, s) => sum + (s.rows * s.seats_per_row), 0);
  const validPrices = layout.map(s => s.price_mad).filter(p => p > 0);
  $("preview-capacity").textContent = totalCap.toLocaleString("fr-FR");
  $("preview-min-price").textContent = validPrices.length ? money(Math.round(Math.min(...validPrices) * 100)) : "—";
  $("preview-sections-count").textContent = `${layout.length} section${layout.length > 1 ? "s" : ""}`;

  const mapEl = $("preview-seat-map");
  mapEl.replaceChildren();
  layout.forEach(sec => {
    const box = el("div", null, "section-seats");
    box.style.padding = "10px";
    box.style.marginBottom = "10px";
    const head = el("div", null, "section-seats-head");
    head.append(
      el("strong", `${sec.name} (${sec.rows * sec.seats_per_row} pl.)`),
      el("span", sec.price_mad > 0 ? money(Math.round(sec.price_mad * 100)) : "—", "section-price-tag")
    );
    box.append(head);

    const maxRowsShow = Math.min(sec.rows, 6);
    const maxColsShow = Math.min(sec.seats_per_row, 14);
    for (let r = 1; r <= maxRowsShow; r++) {
      const row = el("div", null, "seat-row");
      row.append(el("span", `R${r}`, "row-label"));
      for (let c = 1; c <= maxColsShow; c++) {
        row.append(el("span", null, "seat-preview-dot"));
      }
      if (sec.seats_per_row > maxColsShow) {
        row.append(el("span", `+${sec.seats_per_row - maxColsShow}`, "field-hint"));
      }
      box.append(row);
    }
    if (sec.rows > maxRowsShow) {
      box.append(el("span", `… +${sec.rows - maxRowsShow} rangée(s) supplémentaire(s)`, "field-hint"));
    }
    mapEl.append(box);
  });
}

async function initCreatePage() {
  renderSectionsBuilder();
  // Pré-remplir une date par défaut (+7 jours à 20:00)
  const d = new Date();
  d.setDate(d.getDate() + 7);
  d.setHours(20, 0, 0, 0);
  const isoLocal = new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  $("ev-date").value = isoLocal;

  try {
    const res = await api("/admin/rooms");
    roomsCache = res.rooms || [];
    const select = $("existing-room-select");
    select.replaceChildren(...roomsCache.map(r => {
      const opt = el("option", `${r.name} (${r.capacity} places)`);
      opt.value = r._id;
      return opt;
    }));
    renderExistingRoomTariffs();
  } catch (err) {
    if (err.status === 401) location.href = "/admin?next=/admin/create";
    else toast(err.message, "error");
  }

  updatePreview();

  ["ev-name", "ev-kind", "ev-city", "ev-date", "ev-cover-url"].forEach(id => {
    $(id)?.addEventListener("input", updatePreview);
    $(id)?.addEventListener("change", updatePreview);
  });

  $("existing-room-select")?.addEventListener("change", () => {
    renderExistingRoomTariffs();
    updatePreview();
  });

  $("section-count-display")?.addEventListener("change", e => {
    const target = Math.max(1, Math.min(20, Number(e.target.value) || 1));
    e.target.value = String(target);
    while (sectionDrafts.length < target) {
      sectionDrafts.push({
        name: `SECTION_${sectionDrafts.length + 1}`,
        rows: 4,
        seats_per_row: 10,
        price_mad: 150,
      });
    }
    if (sectionDrafts.length > target) {
      sectionDrafts = sectionDrafts.slice(0, target);
    }
    renderSectionsBuilder();
    updatePreview();
  });

  $("add-section-btn")?.addEventListener("click", () => {
    if (sectionDrafts.length >= 20) return toast("Maximum 20 sections autorisées", "warning");
    sectionDrafts.push({
      name: `TRIBUNE_${sectionDrafts.length + 1}`,
      rows: 4,
      seats_per_row: 10,
      price_mad: 150,
    });
    $("section-count-display").value = String(sectionDrafts.length);
    renderSectionsBuilder();
    updatePreview();
  });

  document.querySelectorAll("[data-room-mode]").forEach(tab => {
    tab.addEventListener("click", () => {
      roomMode = tab.dataset.roomMode;
      document.querySelectorAll("[data-room-mode]").forEach(t => {
        const active = t === tab;
        t.classList.toggle("active", active);
        t.setAttribute("aria-selected", String(active));
      });
      $("room-new-panel").hidden = roomMode !== "new";
      $("room-existing-panel").hidden = roomMode !== "existing";
      updatePreview();
    });
  });

  $("ev-cover-file")?.addEventListener("change", async e => {
    const file = e.target.files?.[0];
    if (!file) return;
    $("upload-status").textContent = "Envoi de l'image en cours...";
    const fd = new FormData();
    fd.append("file", file);
    try {
      const res = await api("/admin/upload", "POST", fd);
      $("ev-cover-url").value = res.url;
      $("upload-status").textContent = `Image importée : ${file.name}`;
      updatePreview();
      toast("Image de couverture importée", "success");
    } catch (err) {
      $("upload-status").textContent = err.message;
      toast(err.message, "error");
    }
  });

  $("create-event-form")?.addEventListener("submit", async e => {
    e.preventDefault();
    setStatus("create-error", "");
    const payload = {
      name: $("ev-name").value.trim(),
      kind: $("ev-kind").value,
      date: $("ev-date").value.replace("T", " "),
      city: $("ev-city").value.trim(),
      venue: $("ev-venue").value.trim(),
      description: $("ev-description").value.trim(),
      cover_image: $("ev-cover-url").value.trim(),
      room_mode: roomMode,
    };

    if (roomMode === "new") {
      payload.new_room = {
        name: $("new-room-name").value.trim(),
        sections: sectionDrafts.map(s => ({
          name: s.name,
          rows: Number(s.rows),
          seats_per_row: Number(s.seats_per_row),
          price_mad: s.price_mad,
        })),
      };
    } else {
      payload.room_id = $("existing-room-select").value;
      const tariffs_mad = {};
      document.querySelectorAll("[data-existing-section]").forEach(inp => {
        tariffs_mad[inp.dataset.existingSection] = inp.value;
      });
      payload.tariffs_mad = tariffs_mad;
    }

    $("create-submit-btn").disabled = true;
    try {
      const res = await api("/admin/events", "POST", payload);
      toast(`Événement « ${res.event.name} » créé (${res.initialized_seats} places initialisées dans Redis) !`, "success");
      setTimeout(() => { location.href = "/admin"; }, 900);
    } catch (err) {
      setStatus("create-error", err.message, "error");
      toast(err.message, "error");
      $("create-submit-btn").disabled = false;
    }
  });
}

/* ---- Init ---- */
(function init() {
  const page = document.body.dataset.page;
  if (page === "admin-dashboard" && document.body.dataset.authenticated === "yes") {
    loadDashboard();
  } else if (page === "admin-create") {
    initCreatePage();
  }
})();
