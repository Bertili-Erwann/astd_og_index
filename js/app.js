(() => {
  "use strict";

  const STORAGE_KEY = "astd_og_index_owned_v1";
  const FALLBACK_SVG =
    "data:image/svg+xml;utf8," +
    encodeURIComponent(
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">` +
        `<rect width="100" height="100" fill="#131822"/>` +
        `<text x="50" y="55" text-anchor="middle" fill="#64748b" font-family="sans-serif" font-size="22">★</text>` +
      `</svg>`
    );

  const RARITY_ORDER = { "3★": 3, "4★": 4, "5★": 5, "6★": 6, "7★": 7, "?": 99 };

  const state = {
    units: [],
    unitsById: new Map(),
    lineages: new Map(), // lineage_id -> sorted unit[]
    owned: new Set(),
    activeTab: "available", // "available" | "exclusive"
    searchQuery: "",
    selectedRarities: new Set(),
    statusFilter: "all", // "all" | "missing" | "owned" | "incomplete"
    quickCheck: false,
    modalUnitId: null,
  };

  // DOM refs
  const els = {
    metaInfo: document.getElementById("meta-info"),
    tabAvailable: document.getElementById("tab-available"),
    tabExclusive: document.getElementById("tab-exclusive"),
    statsAvailable: document.getElementById("stats-available"),
    statsExclusive: document.getElementById("stats-exclusive"),
    progressAvailable: document.getElementById("progress-available"),
    progressExclusive: document.getElementById("progress-exclusive"),
    searchInput: document.getElementById("search-input"),
    rarityFilters: document.getElementById("rarity-filters"),
    statusFilters: document.getElementById("status-filters"),
    quickCheckToggle: document.getElementById("quick-check-toggle"),
    resultCount: document.getElementById("result-count"),
    btnResetFilters: document.getElementById("btn-reset-filters"),
    unitsGrid: document.getElementById("units-grid"),
    emptyState: document.getElementById("empty-state"),
    errorBanner: document.getElementById("error-banner"),
    modal: document.getElementById("unit-modal"),
    modalTitle: document.getElementById("modal-title"),
    modalSubtitle: document.getElementById("modal-subtitle"),
    modalClose: document.getElementById("modal-close"),
    modalLineageContainer: document.getElementById("modal-lineage-container"),
    btnFullEvo: document.getElementById("btn-full-evo"),
    btnUncheckAll: document.getElementById("btn-uncheck-all"),
    modalWikiLink: document.getElementById("modal-wiki-link"),
    btnExport: document.getElementById("btn-export"),
    inputImport: document.getElementById("input-import"),
    toast: document.getElementById("toast"),
  };

  let toastTimer = null;
  function showToast(message) {
    els.toast.textContent = message;
    els.toast.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => els.toast.classList.add("hidden"), 2600);
  }

  function loadOwnedFromStorage() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      const arr = JSON.parse(raw);
      if (Array.isArray(arr)) {
        state.owned = new Set(arr.filter((id) => typeof id === "string" && state.unitsById.has(id)));
      }
    } catch {
      // Ignore corrupted localStorage
    }
  }

  function saveOwnedToStorage() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(Array.from(state.owned)));
    } catch {
      showToast("Impossible d'enregistrer dans localStorage.");
    }
  }

  function rarityClass(rarity) {
    const m = /^([3-7])★$/.exec(rarity || "");
    return m ? `rarity-${m[1]}` : "rarity-unknown";
  }

  function getLineageUnits(unit) {
    return state.lineages.get(unit.lineage_id) || [unit];
  }

  function buildLineagesIndex() {
    state.lineages.clear();
    const groups = new Map();
    for (const u of state.units) {
      const key = u.lineage_id || u.id;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(u);
    }

    for (const [lid, list] of groups.entries()) {
      // Topological / BFS sort from roots so chain order is intuitive
      const inGroup = new Set(list.map((u) => u.id));
      const roots = list
        .filter((u) => !u.evolves_from || !inGroup.has(u.evolves_from))
        .sort((a, b) => (RARITY_ORDER[a.rarity] || 99) - (RARITY_ORDER[b.rarity] || 99) || a.name.localeCompare(b.name));

      const ordered = [];
      const visited = new Set();
      const queue = [...roots];

      while (queue.length > 0) {
        const cur = queue.shift();
        if (visited.has(cur.id)) continue;
        visited.add(cur.id);
        ordered.push(cur);
        for (const nxtId of cur.evolves_to || []) {
          const nxt = state.unitsById.get(nxtId);
          if (nxt && inGroup.has(nxt.id) && !visited.has(nxt.id)) {
            queue.push(nxt);
          }
        }
      }

      for (const u of list) {
        if (!visited.has(u.id)) ordered.push(u);
      }
      state.lineages.set(lid, ordered);
    }
  }

  function updateProgressBars() {
    for (const cat of ["available", "exclusive"]) {
      const subset = state.units.filter((u) => u.category === cat);
      const total = subset.length;
      let ownedCount = 0;
      for (const u of subset) {
        if (state.owned.has(u.id)) ownedCount++;
      }
      const pct = total > 0 ? Math.round((ownedCount / total) * 1000) / 10 : 0;
      const statsEl = cat === "available" ? els.statsAvailable : els.statsExclusive;
      const barEl = cat === "available" ? els.progressAvailable : els.progressExclusive;
      statsEl.textContent = `${ownedCount} / ${total} (${pct}%)`;
      barEl.style.width = `${pct}%`;
    }
  }

  function getFilteredUnits() {
    const query = state.searchQuery.trim().toLowerCase();
    const tabUnits = state.units.filter((u) => u.category === state.activeTab);

    // If searching, match by name AND pull in every unit sharing the same lineage_id
    let matchingLineageIds = null;
    if (query) {
      matchingLineageIds = new Set();
      for (const u of tabUnits) {
        if (u.name.toLowerCase().includes(query)) {
          matchingLineageIds.add(u.lineage_id || u.id);
        }
      }
    }

    return tabUnits.filter((u) => {
      if (matchingLineageIds && !matchingLineageIds.has(u.lineage_id || u.id)) {
        return false;
      }

      if (state.selectedRarities.size > 0 && !state.selectedRarities.has(u.rarity)) {
        return false;
      }

      const isOwned = state.owned.has(u.id);
      if (state.statusFilter === "owned" && !isOwned) return false;
      if (state.statusFilter === "missing" && isOwned) return false;
      if (state.statusFilter === "incomplete") {
        const lineage = getLineageUnits(u);
        if (lineage.length <= 1) return false;
        let ownedInLin = 0;
        for (const lu of lineage) {
          if (state.owned.has(lu.id)) ownedInLin++;
        }
        if (ownedInLin === 0 || ownedInLin === lineage.length) return false;
      }

      return true;
    });
  }

  function renderGrid() {
    const filtered = getFilteredUnits();
    els.resultCount.textContent = `${filtered.length} unité${filtered.length > 1 ? "s" : ""}`;

    if (filtered.length === 0) {
      els.unitsGrid.innerHTML = "";
      els.emptyState.classList.remove("hidden");
      return;
    }

    els.emptyState.classList.add("hidden");
    const frag = document.createDocumentFragment();

    for (const u of filtered) {
      const isOwned = state.owned.has(u.id);
      const lineage = getLineageUnits(u);
      const card = document.createElement("article");
      card.className = `unit-card${isOwned ? " owned" : ""}`;
      card.dataset.id = u.id;
      card.tabIndex = 0;
      card.setAttribute("role", "button");
      card.setAttribute("aria-label", `${u.name} (${u.rarity})`);

      const thumb = document.createElement("div");
      thumb.className = "unit-thumb";

      const img = document.createElement("img");
      img.src = u.image_url || FALLBACK_SVG;
      img.alt = u.name;
      img.loading = "lazy";
      img.decoding = "async";
      img.onerror = () => {
        if (img.src !== FALLBACK_SVG) img.src = FALLBACK_SVG;
      };
      thumb.appendChild(img);

      const rarBadge = document.createElement("span");
      rarBadge.className = `rarity-badge ${rarityClass(u.rarity)}`;
      rarBadge.textContent = u.rarity;
      thumb.appendChild(rarBadge);

      const chkBadge = document.createElement("span");
      chkBadge.className = "check-badge";
      chkBadge.textContent = "✓";
      chkBadge.setAttribute("aria-hidden", "true");
      thumb.appendChild(chkBadge);

      if (lineage.length > 1) {
        let ownedCount = 0;
        for (const lu of lineage) {
          if (state.owned.has(lu.id)) ownedCount++;
        }
        const linBadge = document.createElement("span");
        linBadge.className = "lineage-badge";
        linBadge.title = "Progression de la lignée évolutive";
        linBadge.textContent = `${ownedCount}/${lineage.length}`;
        thumb.appendChild(linBadge);
      }

      const infoBtn = document.createElement("button");
      infoBtn.type = "button";
      infoBtn.className = "card-info-btn";
      infoBtn.dataset.action = "open-modal";
      infoBtn.dataset.id = u.id;
      infoBtn.title = "Voir la lignée évolutive";
      infoBtn.textContent = "i";
      thumb.appendChild(infoBtn);

      const nameEl = document.createElement("div");
      nameEl.className = "unit-name";
      nameEl.textContent = u.name;

      card.appendChild(thumb);
      card.appendChild(nameEl);
      frag.appendChild(card);
    }

    els.unitsGrid.innerHTML = "";
    els.unitsGrid.appendChild(frag);
  }

  function renderModal() {
    if (!state.modalUnitId) return;
    const unit = state.unitsById.get(state.modalUnitId);
    if (!unit) return closeModal();

    const lineage = getLineageUnits(unit);
    els.modalTitle.textContent = unit.name;
    els.modalSubtitle.textContent =
      lineage.length > 1
        ? `Lignée évolutive (${lineage.length} stades)`
        : "Unité sans évolution liée";
    els.modalWikiLink.href = unit.wiki_url || "#";

    const container = els.modalLineageContainer;
    container.innerHTML = "";

    // Visual chain summary: 3★ → 4★ → 5★ → 6★
    const chainSummary = document.createElement("div");
    chainSummary.className = "evo-chain-summary";
    lineage.forEach((stage, idx) => {
      if (idx > 0) {
        const arrow = document.createElement("span");
        arrow.className = "evo-arrow";
        arrow.textContent = "→";
        chainSummary.appendChild(arrow);
      }
      const span = document.createElement("span");
      span.textContent = `${stage.rarity} ${stage.name}`;
      if (stage.id === unit.id) {
        span.style.color = "#fff";
        span.style.fontWeight = "700";
      }
      chainSummary.appendChild(span);
    });
    container.appendChild(chainSummary);

    // Individual stage rows
    for (const stage of lineage) {
      const isOwned = state.owned.has(stage.id);
      const row = document.createElement("div");
      row.className = `evo-stage-row${stage.id === unit.id ? " is-current" : ""}${isOwned ? " is-owned" : ""}`;

      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.className = "evo-stage-check";
      cb.checked = isOwned;
      cb.dataset.stageId = stage.id;
      cb.setAttribute("aria-label", `Marquer ${stage.name} comme possédé`);

      const img = document.createElement("img");
      img.className = "evo-stage-img";
      img.src = stage.image_url || FALLBACK_SVG;
      img.alt = stage.name;
      img.loading = "lazy";
      img.onerror = () => {
        if (img.src !== FALLBACK_SVG) img.src = FALLBACK_SVG;
      };

      const info = document.createElement("div");
      info.className = "evo-stage-info";

      const top = document.createElement("div");
      top.className = "evo-stage-top";

      const badge = document.createElement("span");
      badge.className = `stage-pill ${rarityClass(stage.rarity)}`;
      badge.textContent = stage.rarity;

      const name = document.createElement("span");
      name.className = "evo-stage-name";
      name.textContent = stage.name;

      const catBadge = document.createElement("span");
      const isExcl = stage.category === "exclusive";
      catBadge.className = `cat-pill ${isExcl ? "cat-exclusive" : "cat-available"}`;
      catBadge.textContent = isExcl ? "Exclusif / Retired" : "Disponible";

      top.appendChild(badge);
      top.appendChild(name);
      top.appendChild(catBadge);

      const obt = document.createElement("p");
      obt.className = "evo-stage-obt";
      obt.textContent = stage.obtention || "Méthode d'obtention non renseignée.";

      info.appendChild(top);
      info.appendChild(obt);

      const wikiLink = document.createElement("a");
      wikiLink.className = "evo-stage-wiki";
      wikiLink.href = stage.wiki_url || "#";
      wikiLink.target = "_blank";
      wikiLink.rel = "noopener noreferrer";
      wikiLink.textContent = "Wiki ↗";

      row.appendChild(cb);
      row.appendChild(img);
      row.appendChild(info);
      row.appendChild(wikiLink);
      container.appendChild(row);
    }
  }

  function openModal(unitId) {
    state.modalUnitId = unitId;
    renderModal();
    els.modal.classList.remove("hidden");
  }

  function closeModal() {
    state.modalUnitId = null;
    els.modal.classList.add("hidden");
  }

  function toggleUnitOwned(unitId) {
    if (state.owned.has(unitId)) {
      state.owned.delete(unitId);
    } else {
      state.owned.add(unitId);
    }
    saveOwnedToStorage();
    updateProgressBars();
    renderGrid();
    if (state.modalUnitId) renderModal();
  }

  function setLineageOwned(unitId, value) {
    const unit = state.unitsById.get(unitId);
    if (!unit) return;
    const lineage = getLineageUnits(unit);
    for (const stage of lineage) {
      if (value) state.owned.add(stage.id);
      else state.owned.delete(stage.id);
    }
    saveOwnedToStorage();
    updateProgressBars();
    renderGrid();
    renderModal();
  }

  function bindEvents() {
    // Tabs
    [els.tabAvailable, els.tabExclusive].forEach((btn) => {
      btn.addEventListener("click", () => {
        const tab = btn.dataset.tab;
        if (tab === state.activeTab) return;
        state.activeTab = tab;
        els.tabAvailable.classList.toggle("active", tab === "available");
        els.tabExclusive.classList.toggle("active", tab === "exclusive");
        renderGrid();
      });
    });

    // Search (debounced 100ms)
    let searchTimer = null;
    els.searchInput.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.searchQuery = els.searchInput.value;
        renderGrid();
      }, 100);
    });

    // Rarity filters (stackable)
    els.rarityFilters.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-rarity]");
      if (!btn) return;
      const rar = btn.dataset.rarity;
      if (state.selectedRarities.has(rar)) {
        state.selectedRarities.delete(rar);
        btn.classList.remove("active");
      } else {
        state.selectedRarities.add(rar);
        btn.classList.add("active");
      }
      renderGrid();
    });

    // Status filters
    els.statusFilters.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-status]");
      if (!btn) return;
      state.statusFilter = btn.dataset.status;
      for (const pill of els.statusFilters.querySelectorAll("[data-status]")) {
        pill.classList.toggle("active", pill.dataset.status === state.statusFilter);
      }
      renderGrid();
    });

    // Quick-check toggle
    els.quickCheckToggle.addEventListener("change", () => {
      state.quickCheck = els.quickCheckToggle.checked;
      showToast(state.quickCheck ? "Mode cochage rapide activé" : "Mode cochage rapide désactivé");
    });

    // Reset filters
    els.btnResetFilters.addEventListener("click", () => {
      state.searchQuery = "";
      els.searchInput.value = "";
      state.selectedRarities.clear();
      for (const pill of els.rarityFilters.querySelectorAll("[data-rarity]")) {
        pill.classList.remove("active");
      }
      state.statusFilter = "all";
      for (const pill of els.statusFilters.querySelectorAll("[data-status]")) {
        pill.classList.toggle("active", pill.dataset.status === "all");
      }
      renderGrid();
    });

    // Grid event delegation
    els.unitsGrid.addEventListener("click", (e) => {
      const infoBtn = e.target.closest("[data-action='open-modal']");
      if (infoBtn) {
        e.stopPropagation();
        openModal(infoBtn.dataset.id);
        return;
      }
      const card = e.target.closest(".unit-card");
      if (!card) return;
      const id = card.dataset.id;
      if (state.quickCheck) {
        toggleUnitOwned(id);
      } else {
        openModal(id);
      }
    });

    els.unitsGrid.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" && e.key !== " ") return;
      const card = e.target.closest(".unit-card");
      if (!card) return;
      e.preventDefault();
      const id = card.dataset.id;
      if (state.quickCheck) toggleUnitOwned(id);
      else openModal(id);
    });

    // Modal controls
    els.modalClose.addEventListener("click", closeModal);
    els.modal.addEventListener("click", (e) => {
      if (e.target === els.modal) closeModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && state.modalUnitId) closeModal();
    });

    els.modalLineageContainer.addEventListener("change", (e) => {
      const cb = e.target.closest(".evo-stage-check");
      if (!cb) return;
      const stageId = cb.dataset.stageId;
      if (cb.checked) state.owned.add(stageId);
      else state.owned.delete(stageId);
      saveOwnedToStorage();
      updateProgressBars();
      renderGrid();
      renderModal();
    });

    els.btnFullEvo.addEventListener("click", () => {
      if (state.modalUnitId) setLineageOwned(state.modalUnitId, true);
    });

    els.btnUncheckAll.addEventListener("click", () => {
      if (state.modalUnitId) setLineageOwned(state.modalUnitId, false);
    });

    // Export / Import JSON
    els.btnExport.addEventListener("click", () => {
      const payload = {
        app: "astd-og-index",
        exported_at: new Date().toISOString(),
        owned: Array.from(state.owned).sort(),
      };
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `astd-og-index-${new Date().toISOString().slice(0, 10)}.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      showToast(`Progression exportée (${state.owned.size} unités).`);
    });

    els.inputImport.addEventListener("change", async (e) => {
      const file = e.target.files?.[0];
      e.target.value = "";
      if (!file) return;
      try {
        const text = await file.text();
        const parsed = JSON.parse(text);
        const list = Array.isArray(parsed) ? parsed : Array.isArray(parsed?.owned) ? parsed.owned : null;
        if (!list) throw new Error("Format JSON invalide.");
        const validIds = list.filter((id) => typeof id === "string" && state.unitsById.has(id));
        state.owned = new Set(validIds);
        saveOwnedToStorage();
        updateProgressBars();
        renderGrid();
        if (state.modalUnitId) renderModal();
        showToast(`Import réussi : ${validIds.length} unités cochées.`);
      } catch (err) {
        showToast(`Erreur d'import : ${err.message || "fichier invalide"}`);
      }
    });
  }

  async function init() {
    bindEvents();
    try {
      const resp = await fetch("data/units.json", { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      const units = Array.isArray(data) ? data : data.units || [];

      state.units = units;
      state.unitsById = new Map(units.map((u) => [u.id, u]));
      buildLineagesIndex();
      loadOwnedFromStorage();

      const genDate = data?.meta?.generated_at ? new Date(data.meta.generated_at).toLocaleDateString("fr-FR") : "";
      els.metaInfo.textContent = `${units.length} unités indexées${genDate ? ` • MàJ ${genDate}` : ""}`;

      updateProgressBars();
      renderGrid();
    } catch (err) {
      els.metaInfo.textContent = "Erreur de chargement";
      els.errorBanner.classList.remove("hidden");
      els.errorBanner.innerHTML =
        `<strong>Impossible de charger <code>data/units.json</code> (${err.message}).</strong><br>` +
        `Si vous avez ouvert <code>index.html</code> directement en <code>file://</code>, lancez un serveur local : ` +
        `<code>python -m http.server 8000</code> puis ouvrez <code>http://localhost:8000</code>.`;
    }
  }

  init();
})();
