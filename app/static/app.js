"use strict";

/*
 * DROPI INTELLIGENCE — Frontend Local-First (Vanilla JS)
 * Reglas estrictas:
 *  - Renderizado DOM seguro: todo dato dinámico se inserta vía textContent y createElement.
 *  - CERO cálculos financieros ni reglas del Hard Gatekeeper en JS (todo viene del backend Decimal).
 *  - CERO llamadas directas a MCP ni operaciones de escritura/órdenes.
 */

const state = {
  currentView: "dashboard",
  selectedProductId: null,
  allProductsCache: [],
  lastCompareData: null,
  csrfToken: null,
  selectedMvProductId: null,
};

function clearNode(node) {
  while (node.firstChild) {
    node.removeChild(node.firstChild);
  }
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function makePill(text, variant) {
  return el("span", "pill pill-" + variant, text);
}

function fmtUsd(val) {
  if (val === null || val === undefined || val === "") return "N/A";
  return "$" + String(val) + " USD";
}

function fmtPct(ratioStr) {
  if (ratioStr === null || ratioStr === undefined || ratioStr === "") return "N/A";
  const num = Number(ratioStr);
  if (Number.isNaN(num)) return String(ratioStr);
  return (num * 100).toFixed(2) + "%";
}

function signClass(val) {
  if (val === null || val === undefined || val === "") return "na";
  const num = Number(val);
  if (Number.isNaN(num)) return "na";
  return num > 0 ? "pos" : "neg";
}

function showError(msg) {
  const box = document.getElementById("global-error");
  if (!msg) {
    box.classList.add("hidden");
    box.textContent = "";
    return;
  }
  box.textContent = msg;
  box.classList.remove("hidden");
}

async function ensureCsrfToken() {
  if (state.csrfToken) return state.csrfToken;
  const res = await fetch("/api/v1/session/csrf");
  if (!res.ok) throw new Error("No se pudo obtener token CSRF local.");
  const body = await res.json();
  state.csrfToken = body.csrf_token;
  return state.csrfToken;
}

async function apiFetch(url, options) {
  const opts = options ? Object.assign({}, options) : {};
  const method = (opts.method || "GET").toUpperCase();
  if (method === "POST" || method === "PATCH" || method === "DELETE" || method === "PUT") {
    const token = await ensureCsrfToken();
    opts.headers = Object.assign({}, opts.headers || {}, { "X-Dropi-CSRF": token });
  }
  const res = await fetch(url, opts);
  let data = null;
  try {
    data = await res.json();
  } catch (_) {
    data = null;
  }
  if (!res.ok) {
    const detail = data && data.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : "HTTP " + res.status;
    throw new Error(detail);
  }
  return data;
}

function setView(viewName) {
  state.currentView = viewName;
  const titles = {
    dashboard: ["Dashboard Ejecutivo", "KPIs del último lote ingerido en SQLite WAL"],
    radar: ["Radar de Oportunidades", "Ranking filtrado por Hard Gatekeeper y Unit Economics COD (backend)"],
    compare: ["Comparador Longitudinal", "Comparación entre corridas con comparabilidad por categoría (DECLARED)"],
    watchlist: ["Watchlist y Plan de Cotización", "Seguimiento local Zero-PII (sin notes) y plan declarativo UIO/GYE"],
    "market-validation": ["Validación Externa HITL", "Evidencia externa estructurada (Zero-PII · Sin scraping · dropi_score_v1 congelado)"],
    product: ["Detalle de Producto", "Variantes, cotizaciones COD, historial de stock y reglas del Gatekeeper"],
    simulator: ["Simulador COD What-If", "Simulación stateless ejecutada exclusivamente por scoring.py (Decimal)"],
    audit: ["Historial de Ingestas y Auditoría", "Trazabilidad SHA-256 de snapshot_runs y bloqueos de MCPAllowlistGuard"],
  };
  const [title, sub] = titles[viewName] || titles.dashboard;
  document.getElementById("page-title").textContent = title;
  document.getElementById("page-subtitle").textContent = sub;

  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });
  document.querySelectorAll(".view-section").forEach((sec) => {
    sec.classList.toggle("hidden", sec.id !== "view-" + viewName);
  });

  if (viewName === "dashboard") loadDashboard();
  if (viewName === "radar") loadRadar();
  if (viewName === "compare") loadCompareRuns();
  if (viewName === "watchlist") loadWatchlistView();
  if (viewName === "market-validation") loadMarketValidation();
  if (viewName === "simulator") loadSimulatorOptions();
  if (viewName === "audit") loadRunsAndAudit();
}

function addMetaItem(container, key, value, extraClass) {
  const item = el("div", "meta-item");
  item.appendChild(el("div", "meta-key", key));
  item.appendChild(el("div", "meta-val" + (extraClass ? " " + extraClass : ""), value));
  container.appendChild(item);
}

/* ======================== A. DASHBOARD ======================== */
async function loadDashboard() {
  showError(null);
  try {
    const summary = await apiFetch("/api/v1/dashboard/summary");
    const statusPill = document.getElementById("sqlite-status-pill");
    statusPill.textContent =
      "SQLite " +
      summary.sqlite_journal_mode.toUpperCase() +
      " · " +
      (summary.sqlite_integrity_ok ? "Integrity OK" : "Revisar BD");
    statusPill.className = "pill " + (summary.sqlite_integrity_ok ? "pill-ok" : "pill-danger");

    const kpiGrid = document.getElementById("kpi-grid");
    clearNode(kpiGrid);
    const kpis = [
      ["Productos en Lote", summary.total_products, summary.simple_products + " SIMPLE · " + summary.variable_products + " VARIABLE"],
      ["Elegibles (Gatekeeper)", summary.eligible_products, "Aprobaron todas las reglas COD"],
      ["Descartados", summary.rejected_products, "Rechazados determinísticamente"],
      ["Stock Bajo (<20 u.)", summary.low_stock_products, "Riesgo de quiebre operativo"],
      ["Variantes Agotadas", summary.oos_variants_total, summary.partial_variant_oos_products + " parcial · " + summary.full_product_oos_products + " total OOS"],
      ["Corridas de Ingesta", summary.total_runs, "Estado último: " + (summary.latest_run_status || "Sin ingestas")],
    ];
    kpis.forEach(([label, val, sub]) => {
      const card = el("div", "kpi-card");
      card.appendChild(el("div", "kpi-label", label));
      card.appendChild(el("div", "kpi-value", val));
      card.appendChild(el("div", "kpi-sub", sub));
      kpiGrid.appendChild(card);
    });

    const meta = document.getElementById("dashboard-meta");
    clearNode(meta);
    addMetaItem(meta, "Última Ingesta (UTC)", summary.latest_ingest_at_utc || "Sin ingestas registradas");
    addMetaItem(meta, "Último Run ID", summary.latest_run_id || "N/D", "mono");
    addMetaItem(meta, "Modo SQLite", summary.sqlite_journal_mode.toUpperCase());
    addMetaItem(meta, "Integridad SQLite", summary.sqlite_integrity_ok ? "OK" : "ERROR");
    addMetaItem(meta, "Catálogo Completo", "NO (solo último lote ingerido)");
  } catch (err) {
    showError("Error al cargar el Dashboard: " + err.message);
  }
}

/* ======================== B. RADAR ======================== */
async function loadRadar() {
  showError(null);
  const search = document.getElementById("radar-search").value.trim();
  const reason = document.getElementById("radar-reason").value;
  const sortBy = document.getElementById("radar-sort-by").value;
  const sortDir = document.getElementById("radar-sort-dir").value;
  const includeRejected = document.getElementById("radar-include-rejected").checked;

  const params = new URLSearchParams();
  params.set("include_rejected", String(includeRejected));
  params.set("sort_by", sortBy);
  params.set("sort_dir", sortDir);
  if (search) params.set("search", search);
  if (reason) params.set("rejection_reason", reason);

  try {
    const data = await apiFetch("/api/v1/radar/opportunities?" + params.toString());
    const countBar = document.getElementById("radar-count-bar");
    countBar.textContent =
      "Mostrando " +
      data.opportunities.length +
      " de " +
      data.total_evaluated +
      " evaluados (" +
      data.total_passed_gatekeeper +
      " elegibles). Haz clic en cualquier fila para ver el detalle.";

    const tbody = document.getElementById("radar-tbody");
    const emptyBox = document.getElementById("radar-empty");
    clearNode(tbody);

    if (data.opportunities.length === 0) {
      emptyBox.classList.remove("hidden");
      return;
    }
    emptyBox.classList.add("hidden");

    data.opportunities.forEach((item) => {
      const tr = el("tr", "clickable");
      tr.addEventListener("click", () => openProductDetail(item.product_id));

      const tdName = el("td", "cell-wrap");
      tdName.appendChild(el("div", "mono", "#" + item.product_id));
      tdName.appendChild(el("div", null, item.name));
      tr.appendChild(tdName);

      const tdType = el("td");
      tdType.appendChild(makePill(item.product_type, item.product_type === "VARIABLE" ? "warn" : "neutral"));
      tr.appendChild(tdType);

      tr.appendChild(el("td", "num", fmtUsd(item.financials.projected_sale_price_usd)));
      tr.appendChild(el("td", "num", fmtUsd(item.financials.supplier_price_usd)));

      const fleteTxt =
        item.financials.shipping_source === "UNKNOWN" || item.financials.worst_case_shipping_usd === null
          ? "N/A"
          : fmtUsd(item.financials.worst_case_shipping_usd);
      tr.appendChild(el("td", "num " + (fleteTxt === "N/A" ? "na" : ""), fleteTxt));

      tr.appendChild(
        el("td", "num " + signClass(item.financials.pre_ad_contribution_usd), fmtUsd(item.financials.pre_ad_contribution_usd))
      );
      tr.appendChild(
        el("td", "num " + signClass(item.financials.expected_net_profit_usd), fmtUsd(item.financials.expected_net_profit_usd))
      );
      tr.appendChild(
        el("td", "num " + signClass(item.financials.expected_net_margin_ratio), fmtPct(item.financials.expected_net_margin_ratio))
      );
      tr.appendChild(el("td", "num", item.dropi_score_v1));

      const tdStock = el("td", "num");
      tdStock.appendChild(el("span", null, String(item.computed_total_stock) + " "));
      if (item.availability_status === "PARTIAL_VARIANT_OOS") {
        tdStock.appendChild(makePill("PARTIAL_VARIANT_OOS", "warn"));
      } else if (item.availability_status === "FULL_PRODUCT_OOS") {
        tdStock.appendChild(makePill("FULL_PRODUCT_OOS", "danger"));
      }
      tr.appendChild(tdStock);

      const tdGk = el("td");
      if (item.gatekeeper.passed) {
        tdGk.appendChild(makePill("APROBADO", "ok"));
      } else {
        const primaryCode = item.gatekeeper.rejection_reasons[0]
          ? item.gatekeeper.rejection_reasons[0].split(":")[0]
          : "RECHAZADO";
        tdGk.appendChild(makePill(primaryCode, "danger"));
      }
      tr.appendChild(tdGk);

      tbody.appendChild(tr);
    });
  } catch (err) {
    showError("Error al cargar el Radar: " + err.message);
  }
}

/* ======================== C. DETALLE DE PRODUCTO ======================== */
async function openProductDetail(productId) {
  state.selectedProductId = productId;
  setView("product");
  showError(null);

  const empty = document.getElementById("product-empty");
  const content = document.getElementById("product-content");

  try {
    const p = await apiFetch("/api/v1/products/" + encodeURIComponent(productId));
    empty.classList.add("hidden");
    content.classList.remove("hidden");

    document.getElementById("detail-name").textContent = "#" + p.product_id + " — " + p.name;
    document.getElementById("detail-sub").textContent =
      "SKU: " + (p.sku || "N/D") + " · Categorías: " + (p.categories.join(", ") || "N/D");

    const badges = document.getElementById("detail-badges");
    clearNode(badges);
    badges.appendChild(makePill(p.product_type, p.product_type === "VARIABLE" ? "warn" : "neutral"));
    badges.appendChild(
      makePill(
        p.gatekeeper.passed ? "GATEKEEPER APROBADO · SCORE " + p.dropi_score_v1 : "GATEKEEPER RECHAZADO",
        p.gatekeeper.passed ? "ok" : "danger"
      )
    );
    if (p.availability_status === "PARTIAL_VARIANT_OOS") {
      badges.appendChild(makePill("PARTIAL_VARIANT_OOS", "warn"));
    } else if (p.availability_status === "FULL_PRODUCT_OOS") {
      badges.appendChild(makePill("FULL_PRODUCT_OOS", "danger"));
    } else {
      badges.appendChild(makePill("IN_STOCK", "ok"));
    }
    if (p.inventory_signals.includes("INVENTORY_DECREASE_SIGNAL")) {
      badges.appendChild(makePill("INVENTORY_DECREASE_SIGNAL (NO ES VENTA CONFIRMADA)", "warn"));
    }

    const meta = document.getElementById("detail-meta");
    clearNode(meta);
    addMetaItem(meta, "Stock Operativo Total", String(p.computed_total_stock));
    addMetaItem(meta, "Supplier ID", p.supplier_id !== null ? String(p.supplier_id) : "N/D");
    addMetaItem(meta, "Nombre Proveedor", p.supplier_name);
    addMetaItem(meta, "Warehouse ID (Bodega)", p.warehouse_id);
    addMetaItem(meta, "Ciudad de Origen", p.origin_city);
    addMetaItem(meta, "Bundles Misma Bodega", p.same_warehouse_bundles_enabled ? "Habilitado" : "DESHABILITADO (UNKNOWN)");
    addMetaItem(meta, "Primera Captura UTC", p.first_seen_at);
    addMetaItem(meta, "Última Captura UTC", p.last_seen_at);

    const fin = document.getElementById("detail-financials");
    clearNode(fin);
    addMetaItem(fin, "Precio Proyectado (Sugerido)", fmtUsd(p.financials.projected_sale_price_usd));
    addMetaItem(fin, "Costo Proveedor", fmtUsd(p.financials.supplier_price_usd));
    addMetaItem(fin, "Peor Flete COD (UIO/GYE)", p.financials.shipping_source === "UNKNOWN" ? "UNKNOWN" : fmtUsd(p.financials.worst_case_shipping_usd));
    addMetaItem(fin, "Fuente de Flete", p.financials.shipping_source);
    addMetaItem(fin, "Tasa de Devolución Config.", fmtPct(p.financials.return_rate));
    addMetaItem(fin, "Flete de Devolución Est.", fmtUsd(p.financials.return_shipping_usd));
    addMetaItem(fin, "Comisiones COD (K_COD)", fmtUsd(p.financials.cod_fees_usd));
    addMetaItem(fin, "CPA Estimado", fmtUsd(p.financials.estimated_cpa_usd));
    addMetaItem(fin, "Contribución Pre-Pauta E[MC]", fmtUsd(p.financials.pre_ad_contribution_usd));
    addMetaItem(fin, "Beneficio Neto Esperado", fmtUsd(p.financials.expected_net_profit_usd));
    addMetaItem(fin, "Margen Neto Esperado", fmtPct(p.financials.expected_net_margin_ratio));
    addMetaItem(fin, "CPA Máximo Tolerable", fmtUsd(p.financials.max_tolerable_cpa_usd));

    const gkBox = document.getElementById("detail-gatekeeper");
    clearNode(gkBox);
    if (p.gatekeeper.passed) {
      gkBox.appendChild(makePill("TODAS LAS COMPUERTAS APROBADAS", "ok"));
    } else {
      gkBox.appendChild(makePill("REGLAS INCUMPLIDAS (" + p.gatekeeper.rejection_reasons.length + ")", "danger"));
      const ul = el("ul", "reasons-list");
      p.gatekeeper.rejection_reasons.forEach((r) => ul.appendChild(el("li", null, r)));
      gkBox.appendChild(ul);
    }

    const varCard = document.getElementById("detail-variants-card");
    const varBody = document.getElementById("detail-variants-tbody");
    clearNode(varBody);
    if (p.product_type === "VARIABLE" && p.variants.length > 0) {
      varCard.classList.remove("hidden");
      p.variants.forEach((v) => {
        const tr = el("tr");
        tr.appendChild(el("td", "mono", v.variant_id));
        tr.appendChild(el("td", "mono", v.sku || "N/D"));
        const attrsTxt = v.attributes.map((a) => a.name + ": " + a.value).join(" | ") || "N/D";
        tr.appendChild(el("td", "cell-wrap", attrsTxt));
        tr.appendChild(el("td", "num", fmtUsd(v.sale_price_usd)));
        tr.appendChild(el("td", "num", fmtUsd(v.suggested_price_usd)));
        tr.appendChild(el("td", "num", v.stock_qty));
        tr.appendChild(el("td", "num", v.delta_stock !== null ? String(v.delta_stock) : "—"));
        tr.appendChild(el("td", "mono", v.inventory_signal));
        const tdSt = el("td");
        tdSt.appendChild(makePill(v.is_oos ? "AGOTADA" : "ACTIVA", v.is_oos ? "danger" : "ok"));
        tr.appendChild(tdSt);
        varBody.appendChild(tr);
      });
    } else {
      varCard.classList.add("hidden");
    }

    const qBody = document.getElementById("detail-quotes-tbody");
    const qEmpty = document.getElementById("detail-quotes-empty");
    clearNode(qBody);
    if (p.shipping_quotes.length === 0) {
      qEmpty.classList.remove("hidden");
    } else {
      qEmpty.classList.add("hidden");
      p.shipping_quotes.forEach((q) => {
        const tr = el("tr");
        tr.appendChild(el("td", null, q.city_name + " (" + q.city_id + ")"));
        tr.appendChild(el("td", null, q.carrier));
        tr.appendChild(el("td", null, q.service));
        tr.appendChild(el("td", null, q.cash_on_delivery ? "COD" : "Prepago"));
        tr.appendChild(el("td", "num", fmtUsd(q.shipping_cost_usd)));
        tr.appendChild(el("td", "mono", q.captured_at_utc));
        qBody.appendChild(tr);
      });
    }

    const hBody = document.getElementById("detail-history-tbody");
    clearNode(hBody);
    p.snapshot_history.forEach((h) => {
      const tr = el("tr");
      tr.appendChild(el("td", "mono", h.snapshot_id));
      tr.appendChild(el("td", "mono", h.run_id.slice(0, 8)));
      tr.appendChild(el("td", "mono", h.variant_id !== null ? String(h.variant_id) : "SIMPLE"));
      tr.appendChild(el("td", "num", fmtUsd(h.sale_price_usd)));
      tr.appendChild(el("td", "num", fmtUsd(h.suggested_price_usd)));
      tr.appendChild(el("td", "num", h.stock_qty));
      tr.appendChild(el("td", "num", h.delta_stock !== null ? String(h.delta_stock) : "—"));
      tr.appendChild(el("td", "mono", h.inventory_signal));
      tr.appendChild(el("td", "mono", h.captured_at_utc));
      hBody.appendChild(tr);
    });
  } catch (err) {
    showError("Error al cargar el producto: " + err.message);
  }
}

/* ======================== D. SIMULADOR WHAT-IF ======================== */
async function loadSimulatorOptions(preselectId) {
  showError(null);
  try {
    const data = await apiFetch("/api/v1/radar/opportunities?include_rejected=true");
    state.allProductsCache = data.opportunities;
    const select = document.getElementById("sim-product");
    clearNode(select);

    if (data.opportunities.length === 0) {
      select.appendChild(el("option", null, "Sin productos ingeridos"));
      return;
    }

    data.opportunities.forEach((item) => {
      const opt = el("option", null, "#" + item.product_id + " — " + item.name + " (Sugerido " + fmtUsd(item.financials.projected_sale_price_usd) + ")");
      opt.value = String(item.product_id);
      select.appendChild(opt);
    });

    const targetId = preselectId || state.selectedProductId || data.opportunities[0].product_id;
    select.value = String(targetId);
    syncSimulatorPricePlaceholder();
  } catch (err) {
    showError("Error al cargar lista de productos para el simulador: " + err.message);
  }
}

function syncSimulatorPricePlaceholder() {
  const pid = Number(document.getElementById("sim-product").value);
  const found = state.allProductsCache.find((x) => x.product_id === pid);
  if (found) {
    document.getElementById("sim-price").value = found.financials.projected_sale_price_usd;
  }
}

async function runSimulation(event) {
  event.preventDefault();
  showError(null);

  const pid = document.getElementById("sim-product").value;
  if (!pid) return;

  const body = {};
  const priceVal = document.getElementById("sim-price").value.trim();
  const cpaVal = document.getElementById("sim-cpa").value.trim();
  const retVal = document.getElementById("sim-return").value.trim();
  const feesVal = document.getElementById("sim-fees").value.trim();

  if (priceVal !== "") body.projected_sale_price_usd = priceVal;
  if (cpaVal !== "") body.estimated_cpa_usd = cpaVal;
  if (retVal !== "") body.return_rate = retVal;
  if (feesVal !== "") body.cod_fees_usd = feesVal;

  try {
    const sim = await apiFetch("/api/v1/products/" + encodeURIComponent(pid) + "/simulate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });

    const card = document.getElementById("sim-result-card");
    card.classList.remove("hidden");
    document.getElementById("sim-result-title").textContent =
      "Simulación: #" + sim.product_id + " — " + sim.name + " (Score: " + sim.dropi_score_v1 + ")";
    const badge = document.getElementById("sim-result-badge");
    badge.textContent = sim.gatekeeper.passed ? "APROBADO EN SIMULACIÓN" : "DESCARTADO EN SIMULACIÓN";
    badge.className = "pill " + (sim.gatekeeper.passed ? "pill-ok" : "pill-danger");
    document.getElementById("sim-result-disclaimer").textContent = sim.disclaimer;

    const grid = document.getElementById("sim-result-grid");
    clearNode(grid);
    addMetaItem(grid, "Precio Simulado", fmtUsd(sim.financials.projected_sale_price_usd));
    addMetaItem(grid, "Costo Proveedor", fmtUsd(sim.financials.supplier_price_usd));
    addMetaItem(grid, "Peor Flete COD", sim.financials.shipping_source === "UNKNOWN" ? "UNKNOWN" : fmtUsd(sim.financials.worst_case_shipping_usd));
    addMetaItem(grid, "Tasa Devolución", fmtPct(sim.financials.return_rate));
    addMetaItem(grid, "Comisiones COD (K_COD)", fmtUsd(sim.financials.cod_fees_usd));
    addMetaItem(grid, "CPA Simulado", fmtUsd(sim.financials.estimated_cpa_usd));
    addMetaItem(grid, "Contribución Pre-Pauta", fmtUsd(sim.financials.pre_ad_contribution_usd));
    addMetaItem(grid, "Beneficio Neto Esperado", fmtUsd(sim.financials.expected_net_profit_usd));
    addMetaItem(grid, "Margen Neto Esperado", fmtPct(sim.financials.expected_net_margin_ratio));
    addMetaItem(grid, "CPA Máximo Tolerable", fmtUsd(sim.financials.max_tolerable_cpa_usd));

    const reasonsBox = document.getElementById("sim-result-reasons");
    clearNode(reasonsBox);
    if (!sim.gatekeeper.passed && sim.gatekeeper.rejection_reasons.length > 0) {
      reasonsBox.appendChild(el("strong", null, "Motivos deterministas de descarte:"));
      const ul = el("ul", "reasons-list");
      sim.gatekeeper.rejection_reasons.forEach((r) => ul.appendChild(el("li", null, r)));
      reasonsBox.appendChild(ul);
    }
  } catch (err) {
    showError("Error en simulación backend: " + err.message);
  }
}

/* ======================== E. INGESTAS Y AUDITORÍA ======================== */
async function loadRunsAndAudit() {
  showError(null);
  try {
    const [runsData, auditData] = await Promise.all([
      apiFetch("/api/v1/runs"),
      apiFetch("/api/v1/audit"),
    ]);

    const runsBody = document.getElementById("runs-tbody");
    const runsEmpty = document.getElementById("runs-empty");
    clearNode(runsBody);
    if (runsData.runs.length === 0) {
      runsEmpty.classList.remove("hidden");
    } else {
      runsEmpty.classList.add("hidden");
      runsData.runs.forEach((r) => {
        const tr = el("tr");
        tr.appendChild(el("td", "mono", r.run_id.slice(0, 12) + "..."));
        tr.appendChild(el("td", "mono", r.started_at_utc));
        tr.appendChild(el("td", "num", r.products_count));
        tr.appendChild(el("td", "num", r.variants_count));
        tr.appendChild(el("td", "num", r.quotes_count));
        tr.appendChild(el("td", "mono", r.payload_sha256.slice(0, 16) + "..."));
        const tdSt = el("td");
        tdSt.appendChild(makePill(r.status, r.status === "COMPLETED" ? "ok" : "warn"));
        tr.appendChild(tdSt);
        const tdIdem = el("td");
        tdIdem.appendChild(makePill(r.is_idempotent_repeat ? "HASH REPETIDO (IDEMPOTENTE)" : "NUEVO LOTE", r.is_idempotent_repeat ? "neutral" : "ok"));
        tr.appendChild(tdIdem);
        const tdBtn = el("td");
        const btn = el("button", "btn btn-secondary btn-sm", "Ver snapshot");
        btn.type = "button";
        btn.addEventListener("click", () => inspectRun(r.run_id));
        tdBtn.appendChild(btn);
        tr.appendChild(tdBtn);
        runsBody.appendChild(tr);
      });
    }

    const auditBody = document.getElementById("audit-tbody");
    const auditEmpty = document.getElementById("audit-empty");
    clearNode(auditBody);
    if (auditData.entries.length === 0) {
      auditEmpty.classList.remove("hidden");
    } else {
      auditEmpty.classList.add("hidden");
      auditData.entries.forEach((a) => {
        const tr = el("tr");
        tr.appendChild(el("td", "mono", a.audit_id));
        tr.appendChild(el("td", "mono", a.timestamp_utc));
        tr.appendChild(el("td", "mono", a.actor));
        tr.appendChild(el("td", "mono", a.tool_name));
        const tdDec = el("td");
        tdDec.appendChild(makePill(a.decision, a.decision === "DENIED" ? "danger" : "ok"));
        tr.appendChild(tdDec);
        tr.appendChild(el("td", "cell-wrap", a.reason));
        auditBody.appendChild(tr);
      });
    }
  } catch (err) {
    showError("Error al cargar ingestas/auditoría: " + err.message);
  }
}

async function inspectRun(runId) {
  showError(null);
  try {
    const detail = await apiFetch("/api/v1/runs/" + encodeURIComponent(runId));
    const card = document.getElementById("run-detail-card");
    card.classList.remove("hidden");
    document.getElementById("run-detail-title").textContent =
      "Snapshot Run " + detail.run.run_id + " (" + detail.snapshots.length + " filas)";
    const tbody = document.getElementById("run-detail-tbody");
    clearNode(tbody);
    detail.snapshots.forEach((s) => {
      const tr = el("tr");
      tr.appendChild(el("td", "mono", s.product_id));
      tr.appendChild(el("td", "cell-wrap", s.name));
      tr.appendChild(el("td", null, s.product_type));
      tr.appendChild(el("td", "mono", s.variant_id !== null ? String(s.variant_id) : "SIMPLE"));
      tr.appendChild(el("td", "num", fmtUsd(s.sale_price_usd)));
      tr.appendChild(el("td", "num", fmtUsd(s.suggested_price_usd)));
      tr.appendChild(el("td", "num", s.stock_qty));
      tr.appendChild(el("td", "num", s.delta_stock !== null ? String(s.delta_stock) : "—"));
      tr.appendChild(el("td", "mono", s.inventory_signal));
      tbody.appendChild(tr);
    });
  } catch (err) {
    showError("Error al inspeccionar el snapshot: " + err.message);
  }
}

/* ======================== F. COMPARADOR LONGITUDINAL (FASE 2A) ======================== */
async function loadCompareRuns() {
  showError(null);
  try {
    const runsData = await apiFetch("/api/v1/runs");
    const selBase = document.getElementById("compare-baseline");
    const selTarget = document.getElementById("compare-target");
    clearNode(selBase);
    clearNode(selTarget);

    if (runsData.runs.length < 2) {
      selBase.appendChild(el("option", null, "Se requieren al menos 2 corridas"));
      selTarget.appendChild(el("option", null, "Se requieren al menos 2 corridas"));
      return;
    }

    runsData.runs.forEach((r) => {
      const label = r.run_id.slice(0, 8) + " · " + r.started_at_utc + " (" + r.products_count + " prod)";
      const o1 = el("option", null, label);
      o1.value = r.run_id;
      selBase.appendChild(o1);
      const o2 = el("option", null, label);
      o2.value = r.run_id;
      selTarget.appendChild(o2);
    });

    selTarget.value = runsData.runs[0].run_id;
    selBase.value = runsData.runs[1].run_id;
  } catch (err) {
    showError("Error al cargar corridas para comparar: " + err.message);
  }
}

async function runCompare(event) {
  event.preventDefault();
  showError(null);
  const baseId = document.getElementById("compare-baseline").value;
  const targetId = document.getElementById("compare-target").value;
  if (!baseId || !targetId) return;

  try {
    const params = new URLSearchParams({ baseline_run_id: baseId, target_run_id: targetId });
    const data = await apiFetch("/api/v1/compare?" + params.toString());
    state.lastCompareData = data;

    document.getElementById("compare-results").classList.remove("hidden");
    const badges = document.getElementById("compare-status-badges");
    clearNode(badges);
    const stVariant =
      data.comparability.status === "COMPARABLE"
        ? "ok"
        : data.comparability.status === "COMPARABLE_WITH_WARNINGS"
        ? "warn"
        : "danger";
    badges.appendChild(makePill(data.comparability.status, stVariant));
    badges.appendChild(
      makePill(
        "interpretation_allowed: " + String(data.interpretation_allowed),
        data.interpretation_allowed ? "ok" : "danger"
      )
    );
    badges.appendChild(makePill("metadata_origin: " + data.comparability.metadata_origin, "neutral"));
    badges.appendChild(makePill("external_certified: false", "neutral"));

    document.getElementById("compare-scope-notice").textContent = data.scope_framing_notice;

    const metaGrid = document.getElementById("compare-meta-grid");
    clearNode(metaGrid);
    addMetaItem(metaGrid, "Ventana Real (segundos)", String(data.elapsed_seconds) + " s");
    addMetaItem(metaGrid, "Productos tA / tB", data.total_products_t0 + " / " + data.total_products_t1);
    addMetaItem(metaGrid, "Baseline order_by", String(data.comparability.baseline_metadata.order_by));
    addMetaItem(metaGrid, "Target order_by", String(data.comparability.target_metadata.order_by));

    const warnBox = document.getElementById("compare-warnings");
    clearNode(warnBox);
    if (data.comparability.warnings.length > 0) {
      warnBox.appendChild(el("strong", null, "Advertencias de comparabilidad:"));
      const ul = el("ul", "reasons-list");
      data.comparability.warnings.forEach((w) => ul.appendChild(el("li", null, w.code + ": " + w.detail)));
      warnBox.appendChild(ul);
    }

    const changeGrid = document.getElementById("compare-change-counts");
    clearNode(changeGrid);
    Object.entries(data.counts_by_change_type).forEach(([k, v]) => addMetaItem(changeGrid, k, String(v)));

    const availGrid = document.getElementById("compare-avail-counts");
    clearNode(availGrid);
    Object.entries(data.counts_by_product_availability_state).forEach(([k, v]) => addMetaItem(availGrid, k, String(v)));

    renderCompareList();
  } catch (err) {
    showError("Error al comparar corridas: " + err.message);
  }
}

function renderCompareList() {
  if (!state.lastCompareData) return;
  const key = document.getElementById("compare-list-filter").value;
  const list = state.lastCompareData[key] || [];
  const tbody = document.getElementById("compare-tbody");
  const emptyBox = document.getElementById("compare-empty");
  clearNode(tbody);

  if (list.length === 0) {
    emptyBox.classList.remove("hidden");
    return;
  }
  emptyBox.classList.add("hidden");

  list.forEach((entry) => {
    const tr = el("tr", "clickable");
    tr.addEventListener("click", () => openProductDetail(entry.product_id));
    tr.appendChild(el("td", "mono", entry.product_id));
    tr.appendChild(el("td", "mono", entry.variant_id !== null ? String(entry.variant_id) : "—"));
    tr.appendChild(el("td", "cell-wrap", entry.name));
    tr.appendChild(el("td", null, entry.product_type));
    tr.appendChild(el("td", "num", entry.stock_t0 !== null ? String(entry.stock_t0) : "N/A"));
    tr.appendChild(el("td", "num", entry.stock_t1 !== null ? String(entry.stock_t1) : "N/A"));
    tr.appendChild(el("td", "num", entry.delta_stock !== null ? String(entry.delta_stock) : "—"));
    tr.appendChild(el("td", "mono", entry.classification));
    tr.appendChild(el("td", "cell-wrap", entry.note || "—"));
    tbody.appendChild(tr);
  });
}

/* ======================== G. WATCHLIST Y PLAN DE COTIZACIÓN (FASE 2A) ======================== */
function makeCoveragePill(status) {
  if (status === "OBSERVED") return makePill("OBSERVED (DECLARADA)", "ok");
  if (status === "PINNED_VARIANT_UNOBSERVED") return makePill("PINNED_VARIANT_UNOBSERVED", "danger");
  if (status === "EXPIRED" || status === "FUTURE_TIMESTAMP" || status === "UNVERIFIABLE_TIMESTAMP") {
    return makePill(status, "warn");
  }
  return makePill(status, "neutral");
}

async function loadWatchlistView() {
  showError(null);
  try {
    const [radarData, wlData] = await Promise.all([
      apiFetch("/api/v1/radar/opportunities?include_rejected=true"),
      apiFetch("/api/v1/watchlist"),
    ]);

    const sel = document.getElementById("wl-product");
    clearNode(sel);
    radarData.opportunities.forEach((item) => {
      const opt = el("option", null, "#" + item.product_id + " (" + item.product_type + ") — " + item.name);
      opt.value = String(item.product_id);
      sel.appendChild(opt);
    });
    if (state.selectedProductId) sel.value = String(state.selectedProductId);

    const badges = document.getElementById("wl-summary-badges");
    clearNode(badges);
    badges.appendChild(makePill("Total: " + wlData.total_items, "neutral"));
    badges.appendChild(makePill("Pendientes ejecutables: " + wlData.items_with_pending_quotes, "warn"));
    badges.appendChild(makePill("Bloqueados: " + wlData.items_blocked_for_quoting, "danger"));
    badges.appendChild(makePill("TTL: " + wlData.quote_ttl_hours + "h", "neutral"));

    document.getElementById("wl-freshness-notice").textContent = wlData.freshness_notice;

    const tbody = document.getElementById("wl-tbody");
    const emptyBox = document.getElementById("wl-empty");
    clearNode(tbody);

    if (wlData.items.length === 0) {
      emptyBox.classList.remove("hidden");
    } else {
      emptyBox.classList.add("hidden");
      wlData.items.forEach((it) => {
        const tr = el("tr");

        const tdProd = el("td", "cell-wrap clickable");
        tdProd.addEventListener("click", () => openProductDetail(it.product_id));
        tdProd.appendChild(el("div", "mono", "#" + it.product_id + " · " + it.product_type));
        tdProd.appendChild(el("div", null, it.name));
        tr.appendChild(tdProd);

        const tdMeta = el("td", "cell-wrap");
        tdMeta.appendChild(makePill(it.priority, it.priority === "HIGH" ? "danger" : it.priority === "MEDIUM" ? "warn" : "neutral"));
        tdMeta.appendChild(el("div", "mono", it.watch_reason));
        tr.appendChild(tdMeta);

        const prodStockTxt = it.observed_product_stock_qty !== null ? String(it.observed_product_stock_qty) : "N/A";
        const varStockTxt =
          it.product_type === "VARIABLE"
            ? " / Var(" + (it.evaluated_variant_id || "—") + "): " + (it.observed_target_variant_stock_qty !== null ? String(it.observed_target_variant_stock_qty) : "N/A")
            : "";
        tr.appendChild(el("td", "num", prodStockTxt + varStockTxt));

        const tdAvail = el("td");
        const avVar = it.availability_status === "IN_STOCK" ? "ok" : it.availability_status === "PARTIAL_VARIANT_OOS" ? "warn" : "danger";
        tdAvail.appendChild(makePill(it.availability_status, avVar));
        tr.appendChild(tdAvail);

        const tdUio = el("td");
        tdUio.appendChild(makeCoveragePill(it.quito_802));
        tr.appendChild(tdUio);

        const tdGye = el("td");
        tdGye.appendChild(makeCoveragePill(it.guayaquil_732));
        tr.appendChild(tdGye);

        const tdPlan = el("td");
        if (it.quote_planning_blocked) {
          tdPlan.appendChild(makePill("BLOQUEADO: " + it.quote_planning_block_reason, "danger"));
        } else if (it.needs_shipping_quote) {
          tdPlan.appendChild(makePill("PENDIENTE EJECUTABLE", "warn"));
        } else {
          tdPlan.appendChild(makePill("COBERTURA COMPLETA", "ok"));
        }
        tr.appendChild(tdPlan);

        const tdSnap = el("td", "mono cell-wrap");
        tdSnap.appendChild(el("div", null, it.observed_at_utc || "N/A"));
        tdSnap.appendChild(el("div", null, it.source_run_id ? it.source_run_id.slice(0, 8) : "N/A"));
        tr.appendChild(tdSnap);

        const tdAct = el("td");
        const actWrap = el("div", "action-stack");
        const btnSim = el("button", "btn btn-primary btn-sm", "Simular COD");
        btnSim.type = "button";
        btnSim.addEventListener("click", () => openCodSensitivityModal(it));
        actWrap.appendChild(btnSim);

        const btnDel = el("button", "btn btn-secondary btn-sm", "Quitar");
        btnDel.type = "button";
        btnDel.addEventListener("click", () => removeWatchlistItem(it.product_id));
        actWrap.appendChild(btnDel);
        tdAct.appendChild(actWrap);
        tr.appendChild(tdAct);

        tbody.appendChild(tr);

        if (it.research_links) {
          tbody.appendChild(buildResearchRow(it.product_id, it.research_links, 9));
        }
      });
    }

    await loadQuotePlan();
  } catch (err) {
    showError("Error al cargar Watchlist: " + err.message);
  }
}

function buildResearchRow(productId, initialLinks, colSpan) {
  const tr = el("tr", "research-row");
  const td = el("td");
  td.colSpan = colSpan;

  const box = el("div", "research-box");
  box.appendChild(el("span", "research-label", "Investigación Externa (EC):"));

  const input = document.createElement("input");
  input.type = "text";
  input.className = "input research-query-input";
  input.value = initialLinks.sanitized_query || "";
  input.setAttribute("aria-label", "Término de investigación externa para producto #" + productId);
  input.placeholder = "Ajustar término de búsqueda (solo local)...";
  box.appendChild(input);

  const bar = el("div", "research-links-bar");
  const linkDefs = [
    ["mercadolibre_ec", "Mercado Libre EC"],
    ["meta_ad_library_ec", "Meta Ad Library (EC)"],
    ["tiktok_search", "TikTok"],
    ["tiktok_creative_center", "TikTok Creative Center"],
    ["google_trends_ec_30d", "Google Trends (30d)"],
    ["google_trends_ec_90d", "Google Trends (90d)"],
  ];
  const anchors = {};
  linkDefs.forEach(([key, label]) => {
    const a = el("a", "btn btn-secondary btn-sm research-link", label);
    a.href = initialLinks[key];
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    anchors[key] = a;
    bar.appendChild(a);
  });
  box.appendChild(bar);

  let timerId = null;
  input.addEventListener("input", () => {
    if (timerId !== null) clearTimeout(timerId);
    timerId = setTimeout(async () => {
      try {
        const updated = await apiFetch("/api/v1/research-links?q=" + encodeURIComponent(input.value));
        linkDefs.forEach(([key]) => {
          if (updated && updated[key]) {
            anchors[key].href = updated[key];
          }
        });
      } catch (_) {
        // Silencioso en edición local de término; conserva enlaces previos válidos
      }
    }, 200);
  });

  td.appendChild(box);
  tr.appendChild(td);
  return tr;
}

async function saveWatchlistItem(event) {
  event.preventDefault();
  showError(null);
  const pid = document.getElementById("wl-product").value;
  if (!pid) return;
  const body = {
    priority: document.getElementById("wl-priority").value,
    watch_reason: document.getElementById("wl-reason").value,
  };
  const varVal = document.getElementById("wl-variant").value.trim();
  if (varVal !== "") body.target_variant_id = Number(varVal);

  try {
    await apiFetch("/api/v1/watchlist/" + encodeURIComponent(pid), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    document.getElementById("wl-variant").value = "";
    await loadWatchlistView();
  } catch (err) {
    showError("Error al guardar en Watchlist: " + err.message);
  }
}

async function removeWatchlistItem(productId) {
  showError(null);
  try {
    await apiFetch("/api/v1/watchlist/" + encodeURIComponent(productId), { method: "DELETE" });
    await loadWatchlistView();
  } catch (err) {
    showError("Error al quitar de Watchlist: " + err.message);
  }
}

async function loadQuotePlan() {
  showError(null);
  const batchSize = document.getElementById("plan-batch-size").value;
  try {
    const plan = await apiFetch("/api/v1/watchlist/quote-plan?max_calls_per_batch=" + encodeURIComponent(batchSize));
    document.getElementById("plan-disclaimer").textContent = plan.disclaimer;
    document.getElementById("plan-meta").textContent =
      "Modo: " + plan.execution_mode + " · Llamadas pendientes: " + plan.total_pending_calls + " · Lotes sugeridos: " + plan.total_batches;

    const tbody = document.getElementById("plan-tbody");
    const emptyBox = document.getElementById("plan-empty");
    clearNode(tbody);

    if (plan.items.length === 0) {
      emptyBox.classList.remove("hidden");
    } else {
      emptyBox.classList.add("hidden");
      plan.items.forEach((p) => {
        const tr = el("tr");
        tr.appendChild(el("td", "num", "Lote #" + p.suggested_batch_number));
        tr.appendChild(el("td", "mono", p.pending_quote_id));
        tr.appendChild(el("td", "cell-wrap", "#" + p.product_id + " — " + p.product_name));
        tr.appendChild(el("td", "mono", p.variant_id !== null ? String(p.variant_id) : "SIMPLE"));
        tr.appendChild(el("td", null, p.destination_city_name + " (" + p.destination_city_id + ")"));
        tr.appendChild(el("td", "mono", p.inclusion_reason));
        tr.appendChild(el("td", "mono", p.reference_run_id.slice(0, 8)));
        tbody.appendChild(tr);
      });
    }

    const exBox = document.getElementById("plan-excluded-box");
    clearNode(exBox);
    if (plan.excluded_watchlist_products.length > 0) {
      exBox.appendChild(el("strong", null, "Productos excluidos del plan (" + plan.excluded_watchlist_products.length + "):"));
      const ul = el("ul", "reasons-list");
      plan.excluded_watchlist_products.forEach((e) => {
        ul.appendChild(el("li", null, "#" + e.product_id + " — " + e.exclusion_reason));
      });
      exBox.appendChild(ul);
    }
  } catch (err) {
    showError("Error al generar plan de cotización: " + err.message);
  }
}

/* ======================== H. VALIDACIÓN EXTERNA HITL (FASE 2B) ======================== */
function mvStatusVariant(status) {
  if (status === "PUBLIC_TRANSACTION_SIGNAL_OBSERVED") return "ok";
  if (status === "EXTERNAL_EVIDENCE_OBSERVED") return "info";
  if (status === "CONFLICTING_EVIDENCE") return "danger";
  if (status === "EXPIRED_EVIDENCE") return "warn";
  return "neutral";
}

function syncMvConditionalFields() {
  const obs = document.getElementById("mv-obs-type").value;
  document.getElementById("mv-fields-price").classList.toggle("hidden", obs !== "PUBLISHED_PRICE");
  document.getElementById("mv-fields-comp").classList.toggle("hidden", obs !== "COMPETITION_LISTINGS");
  document.getElementById("mv-fields-tx").classList.toggle("hidden", obs !== "PUBLIC_TRANSACTION_SIGNAL");
  document.getElementById("mv-fields-ads").classList.toggle("hidden", obs !== "AD_ACTIVITY");
  document.getElementById("mv-fields-trends").classList.toggle("hidden", obs !== "SEARCH_INTEREST_OBSERVATION");
}

function syncMvObsOptionsForSource() {
  const src = document.getElementById("mv-source-type").value;
  const obsSel = document.getElementById("mv-obs-type");
  const allowed = {
    MERCADOLIBRE_EC_HITL: ["PUBLISHED_PRICE", "COMPETITION_LISTINGS", "PUBLIC_TRANSACTION_SIGNAL"],
    META_ADS_LIBRARY_HITL: ["AD_ACTIVITY"],
    TIKTOK_PUBLIC_HITL: ["AD_ACTIVITY"],
    GOOGLE_SEARCH_TRENDS_HITL: ["SEARCH_INTEREST_OBSERVATION"],
  }[src] || ["PUBLISHED_PRICE"];
  clearNode(obsSel);
  allowed.forEach((o) => {
    const opt = el("option", null, o);
    opt.value = o;
    obsSel.appendChild(opt);
  });
  syncMvConditionalFields();
}

async function loadMarketValidation() {
  showError(null);
  try {
    const data = await apiFetch("/api/v1/watchlist/market-validation");
    const badges = document.getElementById("mv-badges");
    clearNode(badges);
    badges.appendChild(makePill("Watchlist: " + data.total_watchlist_products, "neutral"));
    badges.appendChild(makePill("TTL ML/Meta/TikTok: " + data.ttl_policy_hours.MERCADOLIBRE_EC_HITL + "h", "info"));
    badges.appendChild(makePill("TTL Trends: " + data.ttl_policy_hours.GOOGLE_SEARCH_TRENDS_HITL + "h", "info"));
    document.getElementById("mv-notice").textContent = data.interpretation_notice;

    const prodSel = document.getElementById("mv-product-id");
    const prevVal = prodSel.value;
    clearNode(prodSel);

    const tbody = document.getElementById("mv-tbody");
    clearNode(tbody);
    const emptyBox = document.getElementById("mv-empty");
    if (data.items.length === 0) {
      emptyBox.classList.remove("hidden");
    } else {
      emptyBox.classList.add("hidden");
      data.items.forEach((it) => {
        const opt = el("option", null, "#" + it.product_id + " — " + it.name);
        opt.value = String(it.product_id);
        prodSel.appendChild(opt);

        const a = it.external_market_assessment;
        const tr = el("tr");
        tr.appendChild(el("td", "mono", "#" + it.product_id));
        tr.appendChild(el("td", "cell-wrap", it.name));

        const tdScore = el("td", "num");
        tdScore.appendChild(makePill(String(it.dropi_score_v1), it.gatekeeper_passed ? "ok" : "danger"));
        tr.appendChild(tdScore);

        const tdVal = el("td");
        tdVal.appendChild(makePill(a.market_validation_status, mvStatusVariant(a.market_validation_status)));
        tr.appendChild(tdVal);

        tr.appendChild(el("td", "mono", a.external_demand_status));
        tr.appendChild(el("td", "mono", a.market_competition_status));
        tr.appendChild(el("td", "mono", a.external_evidence_quality + " / " + a.demand_evidence_quality));

        const revText = a.verified_reviews_summary.has_verified_reviews
          ? "Sí (máx " + a.verified_reviews_summary.max_verified_reviews_count + ")"
          : "Sin reseñas";
        tr.appendChild(el("td", null, revText));

        const tdConf = el("td");
        if (a.active_conflict_reasons.length > 0) {
          tdConf.appendChild(makePill(a.active_conflict_reasons.join(", "), "danger"));
        } else {
          tdConf.appendChild(makePill("Ninguno", "neutral"));
        }
        tr.appendChild(tdConf);

        const tdAct = el("td");
        const btnHist = el("button", "btn btn-secondary", "Historial");
        btnHist.type = "button";
        btnHist.addEventListener("click", () => loadProductExternalEvidence(it.product_id));
        tdAct.appendChild(btnHist);
        tr.appendChild(tdAct);

        tbody.appendChild(tr);
      });
    }
    if (prevVal) prodSel.value = prevVal;
    syncMvObsOptionsForSource();
  } catch (err) {
    showError("Error al cargar Validación Externa HITL: " + err.message);
  }
}

async function loadProductExternalEvidence(productId) {
  showError(null);
  state.selectedMvProductId = productId;
  try {
    const data = await apiFetch("/api/v1/products/" + encodeURIComponent(productId) + "/external-evidence");
    document.getElementById("mv-history-title").textContent =
      "Historial de Evidencia Externa — #" + data.product_id + " " + data.product_name;

    const traceMeta = document.getElementById("mv-trace-meta");
    clearNode(traceMeta);
    const a = data.assessment;
    addMetaItem(traceMeta, "Validación Externa", a.market_validation_status);
    addMetaItem(traceMeta, "Demanda Externa", a.external_demand_status);
    addMetaItem(traceMeta, "Competencia", a.market_competition_status);
    addMetaItem(traceMeta, "Calidad General / Demanda", a.external_evidence_quality + " / " + a.demand_evidence_quality);
    addMetaItem(traceMeta, "Evidencias Activas / Expiradas", a.active_evidence_count + " / " + a.expired_evidence_count);
    addMetaItem(traceMeta, "IDs Activos", a.evidence_traceability.active_evidence_ids.join(", ") || "Ninguno");

    const tbody = document.getElementById("mv-history-tbody");
    clearNode(tbody);
    const emptyBox = document.getElementById("mv-history-empty");
    if (data.history.length === 0) {
      emptyBox.classList.remove("hidden");
    } else {
      emptyBox.classList.add("hidden");
      data.history.forEach((rec) => {
        const tr = el("tr");
        tr.appendChild(el("td", "mono", "#" + rec.evidence_id));
        tr.appendChild(el("td", "mono", rec.source_type));
        tr.appendChild(el("td", "mono", rec.observation_type));
        const tdSt = el("td");
        tdSt.appendChild(makePill(rec.effective_evidence_status, rec.effective_evidence_status === "OBSERVED" ? "ok" : "warn"));
        tr.appendChild(tdSt);
        tr.appendChild(el("td", "mono", rec.product_match_confidence));
        tr.appendChild(el("td", "mono", rec.observed_at_utc));
        tr.appendChild(el("td", "mono", rec.expires_at_utc));
        tr.appendChild(el("td", "mono", rec.superseded_by_evidence_id !== null ? "#" + rec.superseded_by_evidence_id : "—"));

        const tdAct = el("td");
        if (rec.effective_evidence_status === "OBSERVED" || rec.effective_evidence_status === "UNVERIFIED") {
          const btnInv = el("button", "btn btn-secondary", "Invalidar");
          btnInv.type = "button";
          btnInv.addEventListener("click", () => patchExternalEvidenceStatus(rec.evidence_id, "INVALID_SOURCE"));
          tdAct.appendChild(btnInv);
        } else {
          tdAct.appendChild(el("span", "mono", "Terminal"));
        }
        tr.appendChild(tdAct);
        tbody.appendChild(tr);
      });
    }
    document.getElementById("mv-history-card").classList.remove("hidden");
  } catch (err) {
    showError("Error al cargar historial de evidencia: " + err.message);
  }
}

async function submitExternalEvidence(ev) {
  ev.preventDefault();
  showError(null);
  const pid = Number(document.getElementById("mv-product-id").value);
  const sourceType = document.getElementById("mv-source-type").value;
  const obsType = document.getElementById("mv-obs-type").value;
  const nowUtc = new Date().toISOString().replace("Z", "000+00:00");
  const payload = {
    source_type: sourceType,
    observation_type: obsType,
    source_url: document.getElementById("mv-source-url").value.trim(),
    observed_at_utc: nowUtc,
    verification_status: document.getElementById("mv-ver-status").value,
    product_match_confidence: document.getElementById("mv-match-conf").value,
  };

  if (obsType === "PUBLISHED_PRICE") {
    payload.observed_price_amount = document.getElementById("mv-price-amount").value;
    payload.observed_currency = document.getElementById("mv-price-currency").value;
    payload.price_presentation_comparability = document.getElementById("mv-price-comp").value;
  } else if (obsType === "COMPETITION_LISTINGS") {
    payload.observed_listings_count = Number(document.getElementById("mv-listings-count").value);
    const sc = document.getElementById("mv-sellers-count").value.trim();
    if (sc !== "") payload.observed_sellers_count = Number(sc);
  } else if (obsType === "PUBLIC_TRANSACTION_SIGNAL") {
    const tier = document.getElementById("mv-sales-tier").value;
    if (tier !== "") payload.public_sales_signal_tier = tier;
    const rc = document.getElementById("mv-reviews-count").value.trim();
    if (rc !== "") payload.verified_reviews_count = Number(rc);
  } else if (obsType === "AD_ACTIVITY") {
    payload.active_ads_count = Number(document.getElementById("mv-ads-count").value);
  } else if (obsType === "SEARCH_INTEREST_OBSERVATION") {
    payload.search_interest_index = Number(document.getElementById("mv-trends-index").value);
    payload.trends_region = document.getElementById("mv-trends-region").value;
    payload.trends_time_window = document.getElementById("mv-trends-window").value;
    payload.trends_search_type = document.getElementById("mv-trends-stype").value;
    payload.trends_term_match_type = document.getElementById("mv-trends-tmatch").value;
    payload.trends_normalization_context = document.getElementById("mv-trends-norm").value;
  }

  try {
    await apiFetch("/api/v1/products/" + encodeURIComponent(pid) + "/external-evidence", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    document.getElementById("mv-source-url").value = "";
    await loadMarketValidation();
    await loadProductExternalEvidence(pid);
  } catch (err) {
    showError("Error al registrar evidencia HITL: " + err.message);
  }
}

async function patchExternalEvidenceStatus(evidenceId, newStatus) {
  showError(null);
  try {
    await apiFetch("/api/v1/external-evidence/" + encodeURIComponent(evidenceId) + "/status", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ evidence_status: newStatus }),
    });
    await loadMarketValidation();
    if (state.selectedMvProductId !== null) {
      await loadProductExternalEvidence(state.selectedMvProductId);
    }
  } catch (err) {
    showError("Error al actualizar estado de evidencia: " + err.message);
  }
}

/* ======================== I. SIMULADOR DE SENSIBILIDAD COD (MODAL WATCHLIST) ======================== */
async function openCodSensitivityModal(wlItem) {
  const existing = document.getElementById("cod-sensitivity-modal");
  if (existing) existing.remove();

  let uioMin = null;
  let gyeMin = null;
  let worstShip = null;
  let baseUnitPrice = wlItem.projected_sale_price_usd ? String(wlItem.projected_sale_price_usd) : "30.00";
  let baseUnitCost = wlItem.supplier_price_usd ? String(wlItem.supplier_price_usd) : "10.00";

  try {
    const detail = await apiFetch("/api/v1/products/" + encodeURIComponent(wlItem.product_id));
    if (detail && detail.financials) {
      if (detail.financials.projected_sale_price_usd !== null) baseUnitPrice = String(detail.financials.projected_sale_price_usd);
      if (detail.financials.supplier_price_usd !== null) baseUnitCost = String(detail.financials.supplier_price_usd);
      if (detail.financials.worst_case_shipping_usd !== null) worstShip = String(detail.financials.worst_case_shipping_usd);
    }
    if (detail && Array.isArray(detail.shipping_quotes)) {
      detail.shipping_quotes.forEach((q) => {
        if (!q.cash_on_delivery || q.shipping_cost_usd === null) return;
        const c = Number(q.shipping_cost_usd);
        if (Number.isNaN(c) || c <= 0) return;
        if (q.city_id === 802 && (uioMin === null || c < Number(uioMin))) uioMin = String(q.shipping_cost_usd);
        if (q.city_id === 732 && (gyeMin === null || c < Number(gyeMin))) gyeMin = String(q.shipping_cost_usd);
      });
    }
  } catch (_) {
    // Si no se puede precargar detalle, permitir ingreso manual con valores del ítem Watchlist
  }

  const initialShip = worstShip || uioMin || gyeMin || "5.50";

  const backdrop = el("div", "cod-modal-backdrop");
  backdrop.id = "cod-sensitivity-modal";
  backdrop.setAttribute("role", "dialog");
  backdrop.setAttribute("aria-modal", "true");

  const panel = el("div", "cod-modal-panel");
  const header = el("div", "cod-modal-header");
  const titleWrap = el("div");
  titleWrap.appendChild(el("h2", null, "Simulador de Sensibilidad COD — #" + wlItem.product_id));
  titleWrap.appendChild(el("div", "field-note", wlItem.name));
  header.appendChild(titleWrap);

  const btnClose = el("button", "btn btn-secondary btn-sm", "Cerrar");
  btnClose.type = "button";
  btnClose.addEventListener("click", () => backdrop.remove());
  header.appendChild(btnClose);
  panel.appendChild(header);

  const notice = el(
    "div",
    "alert alert-warning",
    "Simulación exploratoria en memoria (Decimal). No se guarda en SQLite y no modifica dropi_score_v1 ni el Hard Gatekeeper."
  );
  panel.appendChild(notice);

  const errBox = el("div", "alert alert-error hidden");
  panel.appendChild(errBox);

  const form = document.createElement("form");
  form.className = "sim-form";

  function addField(labelTxt, inputNode) {
    const wrap = el("label", "form-field");
    wrap.appendChild(el("span", null, labelTxt));
    wrap.appendChild(inputNode);
    form.appendChild(wrap);
  }

  const unitsSel = document.createElement("select");
  unitsSel.className = "select";
  [
    ["1", "1x (Unidad)"],
    ["2", "2x (Combo x2)"],
    ["3", "3x (Combo x3)"],
  ].forEach(([val, txt]) => {
    const o = el("option", null, txt);
    o.value = val;
    unitsSel.appendChild(o);
  });
  addField("Unidades por pedido (Combo)", unitsSel);

  const priceInput = document.createElement("input");
  priceInput.type = "number";
  priceInput.step = "0.01";
  priceInput.min = "0.01";
  priceInput.className = "input";
  priceInput.value = baseUnitPrice;
  addField("Precio de venta total (PVP USD)", priceInput);

  const costInput = document.createElement("input");
  costInput.type = "number";
  costInput.step = "0.01";
  costInput.min = "0";
  costInput.className = "input";
  costInput.value = baseUnitCost;
  addField("Costo unitario Dropi (USD)", costInput);

  const shipInput = document.createElement("input");
  shipInput.type = "number";
  shipInput.step = "0.01";
  shipInput.min = "0";
  shipInput.className = "input";
  shipInput.value = initialShip;
  addField("Flete de envío (USD)", shipInput);

  const retShipInput = document.createElement("input");
  retShipInput.type = "number";
  retShipInput.step = "0.01";
  retShipInput.min = "0";
  retShipInput.className = "input";
  retShipInput.value = initialShip;
  addField("Flete de devolución (USD)", retShipInput);

  const cpaInput = document.createElement("input");
  cpaInput.type = "number";
  cpaInput.step = "0.01";
  cpaInput.min = "0";
  cpaInput.className = "input";
  cpaInput.value = "6.00";
  addField("CPA objetivo (USD)", cpaInput);

  const retPctInput = document.createElement("input");
  retPctInput.type = "number";
  retPctInput.step = "1";
  retPctInput.min = "0";
  retPctInput.max = "95";
  retPctInput.className = "input";
  retPctInput.value = "20";
  addField("Tasa de devolución esperada (%)", retPctInput);

  const actDiv = el("div", "form-actions");
  const btnCalc = el("button", "btn btn-primary", "Calcular Sensibilidad");
  btnCalc.type = "submit";
  actDiv.appendChild(btnCalc);
  form.appendChild(actDiv);
  panel.appendChild(form);

  if (uioMin !== null || gyeMin !== null) {
    const presetBar = el("div", "badge-row");
    presetBar.appendChild(el("span", "research-label", "Flete observado:"));
    if (uioMin !== null) {
      const bUio = el("button", "btn btn-secondary btn-sm", "Quito ($" + uioMin + ")");
      bUio.type = "button";
      bUio.addEventListener("click", () => {
        shipInput.value = uioMin;
        retShipInput.value = uioMin;
        runCodCalc();
      });
      presetBar.appendChild(bUio);
    }
    if (gyeMin !== null) {
      const bGye = el("button", "btn btn-secondary btn-sm", "Guayaquil ($" + gyeMin + ")");
      bGye.type = "button";
      bGye.addEventListener("click", () => {
        shipInput.value = gyeMin;
        retShipInput.value = gyeMin;
        runCodCalc();
      });
      presetBar.appendChild(bGye);
    }
    panel.appendChild(presetBar);
  }

  const kpiWrap = el("div", "cod-modal-kpis");
  panel.appendChild(kpiWrap);

  const tableWrap = el("div", "table-wrap");
  const table = el("table", "data-table");
  const thead = document.createElement("thead");
  const htr = el("tr");
  ["Devolución", "Entrega", "Contribución Pre-Pauta", "Utilidad Neta", "Margen Neto", "CPA Máximo", "Estado"].forEach((h) => {
    htr.appendChild(el("th", null, h));
  });
  thead.appendChild(htr);
  table.appendChild(thead);
  const tbody = document.createElement("tbody");
  table.appendChild(tbody);
  tableWrap.appendChild(table);
  panel.appendChild(tableWrap);

  async function runCodCalc(ev) {
    if (ev) ev.preventDefault();
    errBox.classList.add("hidden");
    errBox.textContent = "";
    const retDecimal = (Number(retPctInput.value || "0") / 100).toFixed(4);
    try {
      const data = await apiFetch("/api/v1/cod-simulator/simulate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          units_per_order: Number(unitsSel.value),
          total_sale_price_usd: priceInput.value,
          unit_supplier_cost_usd: costInput.value,
          shipping_cost_usd: shipInput.value,
          return_shipping_cost_usd: retShipInput.value,
          target_cpa_usd: cpaInput.value,
          return_rate: retDecimal,
        }),
      });

      clearNode(kpiWrap);
      addMetaItem(kpiWrap, "Utilidad Neta Esperada", fmtUsd(data.expected_net_profit_usd), signClass(data.expected_net_profit_usd));
      addMetaItem(kpiWrap, "CPA Máximo (Break-Even)", fmtUsd(data.max_cpa_usd));
      addMetaItem(kpiWrap, "Tasa Límite Devolución", String(data.max_return_rate_pct) + "%");
      addMetaItem(kpiWrap, "Viabilidad (" + data.units_per_order + "x)", data.viability_status, data.is_viable ? "pos" : "neg");

      clearNode(tbody);
      data.stress_matrix.forEach((row) => {
        const tr = el("tr");
        tr.appendChild(el("td", "mono", String(row.return_rate_pct) + "%"));
        tr.appendChild(el("td", "mono", String(row.delivery_rate_pct) + "%"));
        tr.appendChild(el("td", "num", fmtUsd(row.pre_ad_contribution_usd)));
        tr.appendChild(el("td", "num " + signClass(row.expected_net_profit_usd), fmtUsd(row.expected_net_profit_usd)));
        tr.appendChild(el("td", "num", String(row.expected_net_margin_pct) + "%"));
        tr.appendChild(el("td", "num", fmtUsd(row.max_cpa_usd)));
        const tdSt = el("td");
        tdSt.appendChild(makePill(row.is_viable ? "VIABLE" : "NO VIABLE", row.is_viable ? "ok" : "danger"));
        tr.appendChild(tdSt);
        tbody.appendChild(tr);
      });
    } catch (err) {
      errBox.textContent = "Error de simulación: " + err.message;
      errBox.classList.remove("hidden");
    }
  }

  form.addEventListener("submit", runCodCalc);
  backdrop.addEventListener("click", (e) => {
    if (e.target === backdrop) backdrop.remove();
  });

  backdrop.appendChild(panel);
  document.body.appendChild(backdrop);
  await runCodCalc();
}

/* ======================== EVENTOS ======================== */
document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => setView(btn.dataset.view));
  });

  document.getElementById("btn-refresh").addEventListener("click", () => setView(state.currentView));
  document.getElementById("radar-search").addEventListener("input", () => loadRadar());
  document.getElementById("radar-reason").addEventListener("change", () => loadRadar());
  document.getElementById("radar-sort-by").addEventListener("change", () => loadRadar());
  document.getElementById("radar-sort-dir").addEventListener("change", () => loadRadar());
  document.getElementById("radar-include-rejected").addEventListener("change", () => loadRadar());

  document.getElementById("btn-back-radar").addEventListener("click", () => setView("radar"));
  document.getElementById("btn-add-watchlist").addEventListener("click", () => {
    setView("watchlist");
  });
  document.getElementById("btn-open-sim").addEventListener("click", () => {
    setView("simulator");
    loadSimulatorOptions(state.selectedProductId);
  });

  document.getElementById("compare-form").addEventListener("submit", runCompare);
  document.getElementById("compare-list-filter").addEventListener("change", renderCompareList);
  document.getElementById("watchlist-form").addEventListener("submit", saveWatchlistItem);
  document.getElementById("btn-load-plan").addEventListener("click", loadQuotePlan);
  document.getElementById("plan-batch-size").addEventListener("change", loadQuotePlan);

  document.getElementById("mv-source-type").addEventListener("change", syncMvObsOptionsForSource);
  document.getElementById("mv-obs-type").addEventListener("change", syncMvConditionalFields);
  document.getElementById("mv-evidence-form").addEventListener("submit", submitExternalEvidence);
  document.getElementById("btn-close-mv-history").addEventListener("click", () => {
    document.getElementById("mv-history-card").classList.add("hidden");
  });

  document.getElementById("sim-product").addEventListener("change", syncSimulatorPricePlaceholder);
  document.getElementById("sim-form").addEventListener("submit", runSimulation);
  document.getElementById("btn-close-run").addEventListener("click", () => {
    document.getElementById("run-detail-card").classList.add("hidden");
  });

  loadDashboard();
});
