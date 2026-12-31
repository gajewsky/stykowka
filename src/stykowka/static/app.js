(() => {
  const ICON_VOL_ON = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>`;
  const ICON_VOL_OFF = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="22" y1="9" x2="16" y2="15"/><line x1="16" y1="9" x2="22" y2="15"/></svg>`;
  const ICON_ROTATE = `<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/></svg>`;
  const ICON_NOTE = `<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>`;
  const ICON_CROP = `<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M6 2v14a2 2 0 0 0 2 2h14"/><path d="M18 22V8a2 2 0 0 0-2-2H2"/></svg>`;
  const ICON_TRASH = `<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/></svg>`;

  const state = {
    batches: [],
    activeBatchId: localStorage.getItem("stykowka.batchId") || "",
    sheets: [],
    activeSheetId: "",
    status: null,
    lastEventId: -1,
    soundEnabled: localStorage.getItem("stykowka.sound") !== "0",
    selectedDpi: 600,
    trimMargins: false,
    editingBatchId: null,
    editingPhotoId: null,
    lightboxPhotoId: null,
    lightboxSide: "front",
  };

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function photoHasContext(p) {
    return Boolean(
      (p.note && p.note.trim()) ||
      (p.people_hint && p.people_hint.trim()) ||
      (p.date_hint && p.date_hint.trim()) ||
      (p.location_hint && p.location_hint.trim())
    );
  }

  function formatPhotoContextSummary(p) {
    const parts = [];
    if (p.date_hint && p.date_hint.trim()) parts.push(p.date_hint.trim());
    if (p.location_hint && p.location_hint.trim()) parts.push(p.location_hint.trim());
    if (p.people_hint && p.people_hint.trim()) parts.push(p.people_hint.trim());
    const prefix = parts.join(" · ");
    const note = (p.note || "").trim();
    if (prefix && note) return `${prefix} — ${note}`;
    return prefix || note;
  }

  const $ = (id) => document.getElementById(id);

  // ---- WebAudio 3-tier chime (ok | warn | err) ----
  let audioCtx = null;
  function playChime(kind = "ok") {
    if (!state.soundEnabled) return;
    try {
      audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
      if (audioCtx.state === "suspended") audioCtx.resume();
      const now = audioCtx.currentTime;
      let notes;
      let wave = "sine";
      if (kind === "warn") {
        notes = [440.0, 440.0];
        wave = "triangle";
      } else if (kind === "err" || kind === false) {
        notes = [246.94, 196.0];
      } else {
        notes = [587.33, 880.0];
      }
      notes.forEach((freq, idx) => {
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.type = wave;
        osc.frequency.value = freq;
        const step = kind === "warn" ? 0.16 : 0.11;
        gain.gain.setValueAtTime(0.0001, now + idx * step);
        gain.gain.exponentialRampToValueAtTime(0.14, now + idx * step + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * step + 0.26);
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start(now + idx * step);
        osc.stop(now + idx * step + 0.28);
      });
    } catch (_) {}
  }

  // ---- API helper ----
  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const body = await res.json();
        detail = body.detail || detail;
      } catch (_) {}
      throw new Error(detail);
    }
    if (res.status === 204) return null;
    return res.json();
  }

  let toastTimer = null;
  function showToast(text, kind = "ok", autoHideMs = 0) {
    const el = $("status-banner");
    el.textContent = text;
    el.className = `toast toast-${kind}`;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    if (autoHideMs > 0) {
      toastTimer = setTimeout(() => el.classList.add("hidden"), autoHideMs);
    }
  }

  // ---- Helpers ----
  function getActiveBatch() {
    return state.batches.find((b) => b.id === state.activeBatchId) || null;
  }

  function getActiveSheet() {
    return state.sheets.find((s) => s.id === state.activeSheetId) || null;
  }

  function pluralPhotos(n) {
    return n === 1 ? "1 photo" : `${n} photos`;
  }

  function setDpi(dpi) {
    state.selectedDpi = Number(dpi) || 600;
    document.querySelectorAll("#dpi-segmented .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", Number(btn.dataset.dpi) === state.selectedDpi);
    });
    $("front-dpi-hint").textContent = `${state.selectedDpi} DPI · JPG 4:4:4`;
  }

  function setTrimToggle(enabled) {
    state.trimMargins = Boolean(enabled);
    document.querySelectorAll("#trim-segmented .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", (btn.dataset.trim === "1") === state.trimMargins);
    });
  }

  // ---- Renderers ----
  function renderBatches() {
    const sel = $("batch-select");
    sel.innerHTML = "";
    if (!state.batches.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "Create your first batch…";
      sel.appendChild(opt);
      state.activeBatchId = "";
      $("stats-batch").textContent = "0 photos";
      $("batch-path-hint").textContent = "";
      return;
    }
    if (!state.batches.some((b) => b.id === state.activeBatchId)) {
      state.activeBatchId = state.batches[0].id;
    }
    state.batches.forEach((b) => {
      const opt = document.createElement("option");
      opt.value = b.id;
      const typeTag = b.batch_type === "loose" ? " [loose]" : "";
      opt.textContent = `${b.id} · ${b.name}${typeTag} (${b.photo_count})`;
      if (b.id === state.activeBatchId) opt.selected = true;
      sel.appendChild(opt);
    });
    const active = getActiveBatch();
    if (active) {
      localStorage.setItem("stykowka.batchId", active.id);
      setDpi(active.front_dpi || 600);
      setTrimToggle(Boolean(active.trim_margins));
      $("stats-batch").textContent =
        `${active.id}: ${pluralPhotos(active.photo_count)}` +
        (active.back_count ? ` · ${active.back_count} back` : "");
      $("batch-path-hint").textContent = active.slug;
      renderBatchContext(active);
    } else {
      $("batch-context-box").classList.add("hidden");
    }
  }

  function renderBatchContext(batch) {
    const box = $("batch-context-box");
    const people = (batch.people_hint || "")
      .split(/[\n,]/)
      .map((s) => s.trim())
      .filter(Boolean);
    const metaParts = [
      batch.batch_type === "loose" ? "Loose photos" : "Album",
      batch.era_hint,
      batch.location_hint,
    ].filter(Boolean);
    if (!people.length && !metaParts.length && !batch.description) {
      box.classList.add("hidden");
      box.innerHTML = "";
      return;
    }
    box.classList.remove("hidden");
    box.innerHTML = "";
    if (metaParts.length) {
      const m = document.createElement("div");
      m.className = "batch-context-meta";
      m.textContent = metaParts.join(" · ");
      box.appendChild(m);
    }
    if (people.length) {
      const wrap = document.createElement("div");
      wrap.className = "people-tags";
      people.forEach((name) => {
        const tag = document.createElement("span");
        tag.className = "person-tag";
        tag.textContent = name;
        wrap.appendChild(tag);
      });
      box.appendChild(wrap);
    }
  }

  function renderSheetsList() {
    const list = $("sheets-list");
    list.innerHTML = "";
    if (!state.sheets.length) {
      list.innerHTML = `<p class="sheet-sub">No sheets in this batch yet.</p>`;
      return;
    }
    state.sheets.forEach((s) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `roll-item ${s.id === state.activeSheetId ? "active" : ""}`;
      btn.innerHTML = `
        <img class="roll-thumb" src="/media/${s.front_preview_path}?v=${encodeURIComponent(s.created_at)}" alt="${s.id}" loading="lazy">
        <div>
          <div class="roll-id">${s.id}</div>
          <div class="roll-sub">${pluralPhotos(s.photos.length)} · ${s.front_dpi} DPI</div>
          <div class="roll-sub ${s.back_path ? "roll-back-ok" : ""}">${s.back_path ? `Backs (${s.back_count})` : "No backs"}</div>
        </div>
      `;
      btn.addEventListener("click", () => {
        state.activeSheetId = s.id;
        renderSheetsList();
        renderActiveSheet();
        updateActionButtons();
      });
      list.appendChild(btn);
    });
  }

  function renderActiveSheet() {
    const sheet = getActiveSheet();
    const grid = $("photos-grid");
    grid.innerHTML = "";

    if (!sheet) {
      $("sheet-title").textContent = "Light table ready";
      $("sheet-meta").textContent =
        "Place 3–4 prints on the bed with the black bristol backdrop and press Space — or drop a sheet image onto the table.";
      $("sheet-actions").classList.add("hidden");
      grid.innerHTML = `
        <div class="empty-mat">
          <p class="empty-mat-title">No sheets in this batch</p>
          <p class="empty-mat-sub">Arrange prints with ~5 mm spacing, close the lid with the black bristol sheet, and press Space. Straightened JPG 4:4:4 crops appear here automatically.</p>
        </div>
      `;
      return;
    }

    $("sheet-title").textContent = `Sheet ${sheet.id}`;
    $("sheet-meta").textContent =
      `${pluralPhotos(sheet.photos.length)} · ${sheet.front_width}×${sheet.front_height} px @ ${sheet.front_dpi} DPI` +
      (sheet.back_path
        ? ` · paired backs: ${sheet.back_count}/${sheet.photos.length}`
        : " · no backs (press R to scan reverse side)");
    $("sheet-actions").classList.remove("hidden");
    const isTrimmed = Boolean(sheet.trim_margins);
    $("btn-redetect-keep").classList.toggle("active", !isTrimmed);
    $("btn-redetect-trim").classList.toggle("active", isTrimmed);

    if (!sheet.photos.length) {
      grid.innerHTML = `
        <div class="empty-mat">
          <p class="empty-mat-title">No prints detected automatically</p>
          <p class="empty-mat-sub">Click “Edit crops” to draw frames manually on the bed preview.</p>
        </div>
      `;
      return;
    }

    sheet.photos.forEach((p, idx) => {
      const card = document.createElement("article");
      card.className = "print-card";
      const bust = encodeURIComponent(p.updated_at);
      const hasBack = Boolean(p.back_thumb_path);
      const frameNo = String(idx + 1).padStart(2, "0");
      const dispW = p.quarter_turns % 2 ? p.height : p.width;
      const dispH = p.quarter_turns % 2 ? p.width : p.height;
      const sizeLabel = p.print_width_mm && p.print_height_mm
        ? `${p.print_format} (${Math.round(p.print_width_mm)}×${Math.round(p.print_height_mm)} mm) · `
        : "";
      const dims = `${sizeLabel}${Math.round(dispW)}×${Math.round(dispH)} px`;
      const hasNote = photoHasContext(p);
      const noteSummary = hasNote ? formatPhotoContextSummary(p) : "";

      card.innerHTML = `
        <div class="print-stage ${hasBack ? "has-back" : ""}" data-zoom="${p.id}">
          <span class="frame-num">${frameNo}</span>
          <img src="/media/${p.thumb_path}?v=${bust}" alt="${p.id}">
          ${hasBack ? `<img src="/media/${p.back_thumb_path}?v=${bust}" alt="${p.id} back"><span class="back-tag">Back</span>` : ""}
        </div>
        <div class="print-meta">
          <div class="print-id-block">
            <div class="mono-id">${p.id}.jpg</div>
            <div class="print-dims">${dims}</div>
          </div>
          <div class="print-actions">
            <button type="button" class="icon-btn ${hasNote ? "has-note" : ""}" data-note="${p.id}" title="${hasNote ? "Edit photo context" : "Add photo context"}" aria-label="Photo context">${ICON_NOTE}</button>
            <button type="button" class="icon-btn" data-rot="${p.id}" title="Rotate 90° clockwise" aria-label="Rotate 90 degrees">${ICON_ROTATE}</button>
            <button type="button" class="icon-btn" data-edit="${p.id}" title="Edit crop" aria-label="Edit crop">${ICON_CROP}</button>
            <button type="button" class="icon-btn icon-btn-danger" data-del="${p.id}" title="Delete crop" aria-label="Delete crop">${ICON_TRASH}</button>
          </div>
        </div>
        ${hasNote ? `<button type="button" class="print-note-strip" data-note-strip="${p.id}" title="${escapeHtml(noteSummary)}">${escapeHtml(noteSummary)}</button>` : ""}
      `;

      card.querySelector("[data-zoom]").addEventListener("click", () => openLightbox(p.id));
      card.querySelector("[data-note]").addEventListener("click", () => openPhotoContextModal(p));
      const strip = card.querySelector("[data-note-strip]");
      if (strip) strip.addEventListener("click", () => openPhotoContextModal(p));
      card.querySelector("[data-rot]").addEventListener("click", () => rotatePhoto(p));
      card.querySelector("[data-edit]").addEventListener("click", () => openCropEditor(sheet, p.id));
      card.querySelector("[data-del]").addEventListener("click", () => deletePhoto(p.id));
      grid.appendChild(card);
    });
  }

  function updateActionButtons() {
    const busy = state.status && state.status.phase !== "idle";
    const hasBatch = Boolean(state.activeBatchId);
    const activeSheet = getActiveSheet();
    $("btn-scan-front").disabled = busy || !hasBatch;
    $("btn-scan-back").disabled = busy || !activeSheet;
    $("back-sheet-hint").textContent = activeSheet
      ? `300 DPI · for ${activeSheet.id}`
      : "300 DPI · scan front first";
  }

  function renderStatus() {
    const st = state.status;
    if (!st) return;
    const pill = $("scanner-pill");
    const txt = $("scanner-text");
    if (st.phase !== "idle") {
      pill.className = "status-pill status-busy";
      const secs = st.elapsed_s != null ? ` (${st.elapsed_s} s)` : "";
      txt.textContent = `${st.phase_message}${secs}`;
      showToast(`${st.phase_message}${secs}`, "busy");
    } else if (st.scanner_found) {
      pill.className = "status-pill status-ok";
      txt.textContent = st.scanner_message;
    } else {
      pill.className = "status-pill status-err";
      txt.textContent = st.scanner_message || "No scanner";
    }
    if (st.stats) {
      $("stats-total").textContent = `Total ${st.stats.photos}`;
    }
    const orientBtn = $("btn-auto-orient");
    if (orientBtn) {
      orientBtn.classList.toggle("hidden", st.auto_orient_available === false);
    }
    updateActionButtons();
  }

  // ---- Data loading ----
  async function loadBatches() {
    state.batches = await api("/api/batches");
    renderBatches();
    if (state.activeBatchId) {
      await loadSheets(state.activeBatchId);
    } else {
      state.sheets = [];
      state.activeSheetId = "";
      renderSheetsList();
      renderActiveSheet();
    }
    updateActionButtons();
  }

  async function loadSheets(batchId, selectSheetId = null) {
    state.sheets = await api(`/api/batches/${batchId}/sheets`);
    if (selectSheetId && state.sheets.some((s) => s.id === selectSheetId)) {
      state.activeSheetId = selectSheetId;
    } else if (!state.sheets.some((s) => s.id === state.activeSheetId)) {
      state.activeSheetId = state.sheets.length ? state.sheets[0].id : "";
    }
    renderSheetsList();
    renderActiveSheet();
    updateActionButtons();
    if (state.lightboxPhotoId) renderLightbox();
  }

  async function pollStatus() {
    try {
      const st = await api("/api/status");
      const prevEvent = state.lastEventId;
      state.status = st;
      renderStatus();
      if (prevEvent !== -1 && st.last_event_id > prevEvent) {
        state.lastEventId = st.last_event_id;
        const kind = !st.last_ok ? "err" : st.last_warning ? "warn" : "ok";
        playChime(kind);
        showToast(st.last_message, kind, kind === "ok" ? 5000 : 0);
        await loadBatches();
        if (st.last_sheet_id && state.activeBatchId) {
          await loadSheets(state.activeBatchId, st.last_sheet_id);
        }
      } else if (prevEvent === -1) {
        state.lastEventId = st.last_event_id;
      }
    } catch (_) {}
  }

  // ---- Actions ----
  async function triggerScanFront() {
    if (!state.activeBatchId) {
      openBatchModal(null);
      return;
    }
    try {
      state.status = await api("/api/scan/front", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          batch_id: state.activeBatchId,
          dpi: state.selectedDpi,
          trim_margins: state.trimMargins,
        }),
      });
      renderStatus();
    } catch (err) {
      showToast(err.message, "err");
    }
  }

  async function triggerScanBack() {
    const sheet = getActiveSheet();
    if (!sheet) return;
    try {
      const flip_axis = $("flip-select").value;
      state.status = await api(`/api/sheets/${sheet.id}/scan-back`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ flip_axis }),
      });
      renderStatus();
    } catch (err) {
      showToast(err.message, "err");
    }
  }

  async function rotatePhoto(photo) {
    try {
      await api(`/api/photos/${photo.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ quarter_turns: (photo.quarter_turns + 1) % 4 }),
      });
      await loadSheets(state.activeBatchId, state.activeSheetId);
    } catch (err) {
      showToast(err.message, "err");
    }
  }

  async function rotateAllOnSheet() {
    const sheet = getActiveSheet();
    if (!sheet) return;
    showToast("Rotating all photos on sheet…", "busy");
    try {
      await api(`/api/sheets/${sheet.id}/rotate-all?delta=1`, { method: "POST" });
      await loadSheets(state.activeBatchId, sheet.id);
      showToast(`Rotated all photos on ${sheet.id}`, "ok", 3000);
    } catch (err) {
      showToast(err.message, "err");
    }
  }

  async function autoOrientSheet() {
    const sheet = getActiveSheet();
    if (!sheet) return;
    showToast("Auto-orienting photos on sheet…", "busy");
    try {
      const res = await api(`/api/sheets/${sheet.id}/auto-orient`, { method: "POST" });
      await loadSheets(state.activeBatchId, sheet.id);
      const n = res.rotated_count || 0;
      showToast(
        n > 0
          ? `Auto-oriented ${pluralPhotos(n)} on ${sheet.id}`
          : `All photos on ${sheet.id} are already upright`,
        "ok",
        3500
      );
    } catch (err) {
      showToast(err.message, "err");
    }
  }

  async function deletePhoto(photoId) {
    if (!confirm(`Delete crop ${photoId}?`)) return;
    await api(`/api/photos/${photoId}`, { method: "DELETE" });
    await loadBatches();
    await loadSheets(state.activeBatchId, state.activeSheetId);
  }

  async function setSheetTrim(trimMargins) {
    const sheet = getActiveSheet();
    if (!sheet) return;
    showToast(trimMargins ? "Trimming edges on current crops…" : "Restoring borders on current crops…", "busy");
    try {
      await api(`/api/sheets/${sheet.id}/trim`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ trim_margins: Boolean(trimMargins) }),
      });
      await loadBatches();
      await loadSheets(state.activeBatchId, sheet.id);
      showToast(
        trimMargins ? `Trimmed edges on ${sheet.id}` : `Restored borders on ${sheet.id}`,
        "ok",
        3000
      );
    } catch (err) {
      showToast(err.message, "err");
    }
  }

  async function deleteActiveSheet() {
    const sheet = getActiveSheet();
    if (!sheet) return;
    if (!confirm(`Delete entire sheet ${sheet.id} and all its cropped photos?`)) return;
    await api(`/api/sheets/${sheet.id}`, { method: "DELETE" });
    state.activeSheetId = "";
    await loadBatches();
    showToast(`Deleted sheet ${sheet.id}`, "ok", 3500);
  }

  async function importSheetFile(file) {
    if (!state.activeBatchId) {
      showToast("Create a batch first.", "err");
      return;
    }
    showToast(`Importing and splitting ${file.name}…`, "busy");
    try {
      const form = new FormData();
      form.append("file", file);
      const detail = await api(`/api/batches/${state.activeBatchId}/import-sheet`, {
        method: "POST",
        body: form,
      });
      const warn = !detail.photos || detail.photos.length === 0;
      playChime(warn ? "warn" : "ok");
      await loadBatches();
      await loadSheets(state.activeBatchId, detail.id);
      showToast(
        warn
          ? `Imported ${detail.id} — no photos detected! Use Edit crops.`
          : `Imported ${detail.id} — detected ${pluralPhotos(detail.photos.length)}`,
        warn ? "warn" : "ok",
        warn ? 0 : 5000
      );
    } catch (err) {
      playChime("err");
      showToast(err.message, "err");
    }
  }

  // ---- Batch modal ----
  function openBatchModal(batch = null) {
    state.editingBatchId = batch ? batch.id : null;
    $("modal-batch-title").textContent = batch ? `Edit batch ${batch.id}` : "New batch";
    $("f-batch-name").value = batch ? batch.name : "";
    $("f-batch-type").value = batch && batch.batch_type === "loose" ? "loose" : "album";
    $("f-batch-desc").value = batch ? batch.description : "";
    $("f-batch-people").value = batch ? (batch.people_hint || "") : "";
    $("f-batch-era").value = batch ? batch.era_hint : "";
    $("f-batch-loc").value = batch ? batch.location_hint : "";
    $("f-batch-dpi").value = String(batch ? batch.front_dpi : 600);
    $("f-batch-trim").checked = batch ? Boolean(batch.trim_margins) : false;
    $("f-batch-orient").checked = batch ? batch.auto_orient !== 0 : true;
    $("modal-batch").classList.remove("hidden");
    $("f-batch-name").focus();
  }

  function closeBatchModal() {
    $("modal-batch").classList.add("hidden");
  }

  $("form-batch").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      name: $("f-batch-name").value.trim(),
      batch_type: $("f-batch-type").value === "loose" ? "loose" : "album",
      description: $("f-batch-desc").value.trim(),
      people_hint: $("f-batch-people").value.trim(),
      era_hint: $("f-batch-era").value.trim(),
      location_hint: $("f-batch-loc").value.trim(),
      front_dpi: parseInt($("f-batch-dpi").value, 10) || 600,
      trim_margins: $("f-batch-trim").checked,
      auto_orient: $("f-batch-orient").checked,
    };
    try {
      if (state.editingBatchId) {
        await api(`/api/batches/${state.editingBatchId}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
      } else {
        const created = await api("/api/batches", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        state.activeBatchId = created.id;
      }
      closeBatchModal();
      await loadBatches();
    } catch (err) {
      showToast(err.message, "err");
    }
  });

  // ---- Photo Context modal ----
  function openPhotoContextModal(photo) {
    state.editingPhotoId = photo.id;
    $("modal-photo-ctx-title").textContent = `Context · ${photo.id}`;
    $("f-photo-note").value = photo.note || "";
    $("f-photo-people").value = photo.people_hint || "";
    $("f-photo-date").value = photo.date_hint || "";
    $("f-photo-loc").value = photo.location_hint || "";
    $("btn-clear-photo-ctx").classList.toggle("hidden", !photoHasContext(photo));
    $("modal-photo-context").classList.remove("hidden");
    $("f-photo-note").focus();
  }

  function closePhotoContextModal() {
    state.editingPhotoId = null;
    $("modal-photo-context").classList.add("hidden");
  }

  async function savePhotoContext(payload) {
    const id = state.editingPhotoId;
    if (!id) return;
    try {
      await api(`/api/photos/${id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      closePhotoContextModal();
      await loadSheets(state.activeBatchId, state.activeSheetId);
      showToast(`Saved context for ${id}`, "ok", 2500);
    } catch (err) {
      showToast(err.message, "err");
    }
  }

  $("form-photo-ctx").addEventListener("submit", async (e) => {
    e.preventDefault();
    await savePhotoContext({
      note: $("f-photo-note").value.trim(),
      people_hint: $("f-photo-people").value.trim(),
      date_hint: $("f-photo-date").value.trim(),
      location_hint: $("f-photo-loc").value.trim(),
    });
  });

  $("f-photo-note").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      $("form-photo-ctx").requestSubmit();
    }
  });

  $("btn-clear-photo-ctx").addEventListener("click", async () => {
    await savePhotoContext({ note: "", people_hint: "", date_hint: "", location_hint: "" });
  });
  $("btn-cancel-photo-ctx").addEventListener("click", closePhotoContextModal);
  $("btn-cancel-photo-ctx-x").addEventListener("click", closePhotoContextModal);
  $("modal-photo-context").addEventListener("click", (e) => {
    if (e.target === $("modal-photo-context")) closePhotoContextModal();
  });

  // ---- Lightbox (Loupe) ----
  function openLightbox(photoId) {
    state.lightboxPhotoId = photoId;
    state.lightboxSide = "front";
    $("modal-lightbox").classList.remove("hidden");
    renderLightbox();
  }

  function closeLightbox() {
    state.lightboxPhotoId = null;
    $("modal-lightbox").classList.add("hidden");
  }

  function renderLightbox() {
    const sheet = getActiveSheet();
    if (!sheet || !state.lightboxPhotoId) return;
    const idx = sheet.photos.findIndex((p) => p.id === state.lightboxPhotoId);
    if (idx < 0) {
      closeLightbox();
      return;
    }
    const p = sheet.photos[idx];
    const hasBack = Boolean(p.back_crop_path);
    if (!hasBack) state.lightboxSide = "front";
    const bust = encodeURIComponent(p.updated_at);
    const showingBack = state.lightboxSide === "back" && hasBack;
    const imgPath = showingBack ? p.back_crop_path : p.crop_path;

    const dispW = p.quarter_turns % 2 ? p.height : p.width;
    const dispH = p.quarter_turns % 2 ? p.width : p.height;
    const sizeLabel = p.print_width_mm && p.print_height_mm
      ? `${p.print_format} (${p.print_width_mm.toFixed(1)}×${p.print_height_mm.toFixed(1)} mm) · `
      : "";
    $("lb-id").textContent = `${p.id}.jpg${showingBack ? " · BACK" : ""}`;
    $("lb-dims").textContent = `${sizeLabel}${Math.round(dispW)}×${Math.round(dispH)} px · ${p.angle_deg.toFixed(1)}° · ${idx + 1}/${sheet.photos.length}`;
    $("lb-img").src = `/media/${imgPath}?v=${bust}`;
    $("lb-open-raw").href = `/media/${imgPath}?v=${bust}`;

    const toggleBtn = $("lb-toggle-side");
    if (hasBack) {
      toggleBtn.classList.remove("hidden");
      toggleBtn.textContent = showingBack ? "Show front" : "Show back";
    } else {
      toggleBtn.classList.add("hidden");
    }
    $("lb-prev").disabled = idx <= 0;
    $("lb-next").disabled = idx >= sheet.photos.length - 1;

    const hasNote = photoHasContext(p);
    const lbNoteBtn = $("lb-note");
    lbNoteBtn.classList.toggle("btn-note-active", hasNote);
    const lbNoteBar = $("lb-note-bar");
    if (hasNote) {
      lbNoteBar.textContent = formatPhotoContextSummary(p);
      lbNoteBar.classList.remove("hidden");
    } else {
      lbNoteBar.textContent = "";
      lbNoteBar.classList.add("hidden");
    }
  }

  function stepLightbox(delta) {
    const sheet = getActiveSheet();
    if (!sheet || !state.lightboxPhotoId) return;
    const idx = sheet.photos.findIndex((p) => p.id === state.lightboxPhotoId);
    const nextIdx = idx + delta;
    if (nextIdx >= 0 && nextIdx < sheet.photos.length) {
      state.lightboxPhotoId = sheet.photos[nextIdx].id;
      state.lightboxSide = "front";
      renderLightbox();
    }
  }

  $("lb-close").addEventListener("click", closeLightbox);
  $("lb-prev").addEventListener("click", () => stepLightbox(-1));
  $("lb-next").addEventListener("click", () => stepLightbox(1));
  $("lb-toggle-side").addEventListener("click", () => {
    state.lightboxSide = state.lightboxSide === "front" ? "back" : "front";
    renderLightbox();
  });
  $("lb-note").addEventListener("click", () => {
    const sheet = getActiveSheet();
    const p = sheet && sheet.photos.find((x) => x.id === state.lightboxPhotoId);
    if (p) openPhotoContextModal(p);
  });
  $("lb-note-bar").addEventListener("click", () => {
    const sheet = getActiveSheet();
    const p = sheet && sheet.photos.find((x) => x.id === state.lightboxPhotoId);
    if (p) openPhotoContextModal(p);
  });
  $("lb-rotate").addEventListener("click", async () => {
    const sheet = getActiveSheet();
    const p = sheet && sheet.photos.find((x) => x.id === state.lightboxPhotoId);
    if (p) await rotatePhoto(p);
  });
  $("lb-edit").addEventListener("click", () => {
    const sheet = getActiveSheet();
    const id = state.lightboxPhotoId;
    closeLightbox();
    if (sheet && id) openCropEditor(sheet, id);
  });
  $("modal-lightbox").addEventListener("click", (e) => {
    if (e.target === $("modal-lightbox")) closeLightbox();
  });

  // ---- Interactive Rotated-Rect Crop Editor ----
  const editor = {
    sheet: null,
    img: null,
    scale: 1,
    boxes: [],
    selectedIdx: -1,
    drag: null,
  };

  function boxCornersCanvas(b) {
    const s = editor.scale;
    const rad = (b.angle_deg * Math.PI) / 180;
    const cos = Math.cos(rad), sin = Math.sin(rad);
    const hw = (b.width * s) / 2, hh = (b.height * s) / 2;
    const cx = b.center_x * s, cy = b.center_y * s;
    const pts = [[-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh]].map(([lx, ly]) => ({
      x: cx + lx * cos - ly * sin,
      y: cy + lx * sin + ly * cos,
    }));
    const rotHandle = {
      x: cx - (-hh - 26) * sin,
      y: cy + (-hh - 26) * cos,
    };
    return { pts, rotHandle };
  }

  function drawEditor() {
    const canvas = $("editor-canvas");
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    if (editor.img) ctx.drawImage(editor.img, 0, 0, canvas.width, canvas.height);

    editor.boxes.forEach((b, idx) => {
      if (b.deleted) return;
      const sel = idx === editor.selectedIdx;
      const { pts, rotHandle } = boxCornersCanvas(b);

      ctx.save();
      ctx.beginPath();
      ctx.moveTo(pts[0].x, pts[0].y);
      pts.slice(1).forEach((p) => ctx.lineTo(p.x, p.y));
      ctx.closePath();
      ctx.fillStyle = sel ? "rgba(226, 149, 55, 0.16)" : "rgba(243, 238, 229, 0.08)";
      ctx.fill();
      ctx.lineWidth = sel ? 2.4 : 1.5;
      ctx.strokeStyle = sel ? "#e29537" : "#b9b0a1";
      ctx.stroke();

      ctx.fillStyle = sel ? "#e29537" : "#29251f";
      ctx.fillRect(pts[0].x, pts[0].y - 20, 102, 20);
      ctx.fillStyle = sel ? "#16120c" : "#f3eee5";
      ctx.font = "600 11px 'JetBrains Mono', monospace";
      ctx.fillText(b.id ? b.id.slice(-7) : "NEW", pts[0].x + 6, pts[0].y - 6);

      if (sel) {
        const topMid = { x: (pts[0].x + pts[1].x) / 2, y: (pts[0].y + pts[1].y) / 2 };
        ctx.beginPath();
        ctx.moveTo(topMid.x, topMid.y);
        ctx.lineTo(rotHandle.x, rotHandle.y);
        ctx.strokeStyle = "#e29537";
        ctx.lineWidth = 2;
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(rotHandle.x, rotHandle.y, 7, 0, Math.PI * 2);
        ctx.fillStyle = "#e29537";
        ctx.fill();

        pts.forEach((p) => {
          ctx.beginPath();
          ctx.arc(p.x, p.y, 6, 0, Math.PI * 2);
          ctx.fillStyle = "#f3eee5";
          ctx.fill();
          ctx.strokeStyle = "#16120c";
          ctx.lineWidth = 1.8;
          ctx.stroke();
        });
      }
      ctx.restore();
    });
  }

  function pointInRotatedBox(b, x, y) {
    const s = editor.scale;
    const dx = x - b.center_x * s;
    const dy = y - b.center_y * s;
    const rad = (-b.angle_deg * Math.PI) / 180;
    const lx = dx * Math.cos(rad) - dy * Math.sin(rad);
    const ly = dx * Math.sin(rad) + dy * Math.cos(rad);
    return Math.abs(lx) <= (b.width * s) / 2 && Math.abs(ly) <= (b.height * s) / 2;
  }

  function openCropEditor(sheet, focusPhotoId = null) {
    editor.sheet = sheet;
    editor.boxes = sheet.photos.map((p) => ({
      id: p.id,
      isNew: false,
      deleted: false,
      dirty: false,
      center_x: p.center_x,
      center_y: p.center_y,
      width: p.width,
      height: p.height,
      angle_deg: p.angle_deg,
      quarter_turns: p.quarter_turns,
    }));
    editor.selectedIdx = focusPhotoId
      ? editor.boxes.findIndex((b) => b.id === focusPhotoId)
      : (editor.boxes.length ? 0 : -1);

    $("editor-title").textContent = `Edit crops — ${sheet.id}`;
    $("modal-editor").classList.remove("hidden");

    const img = new Image();
    img.onload = () => {
      editor.img = img;
      const maxH = Math.min(window.innerHeight * 0.72, 900);
      const maxW = Math.min(window.innerWidth * 0.88, 980);
      const scale = Math.min(maxW / sheet.front_width, maxH / sheet.front_height);
      editor.scale = scale;
      const canvas = $("editor-canvas");
      canvas.width = Math.round(sheet.front_width * scale);
      canvas.height = Math.round(sheet.front_height * scale);
      drawEditor();
    };
    img.src = `/media/${sheet.front_preview_path}?v=${Date.now()}`;
  }

  function canvasCoords(evt) {
    const rect = $("editor-canvas").getBoundingClientRect();
    return { x: evt.clientX - rect.left, y: evt.clientY - rect.top };
  }

  $("editor-canvas").addEventListener("pointerdown", (evt) => {
    const { x, y } = canvasCoords(evt);
    if (editor.selectedIdx >= 0 && !editor.boxes[editor.selectedIdx].deleted) {
      const b = editor.boxes[editor.selectedIdx];
      const { pts, rotHandle } = boxCornersCanvas(b);
      if (Math.hypot(x - rotHandle.x, y - rotHandle.y) <= 14) {
        editor.drag = { mode: "rotate", idx: editor.selectedIdx };
        $("editor-canvas").setPointerCapture(evt.pointerId);
        return;
      }
      for (let c = 0; c < 4; c++) {
        if (Math.hypot(x - pts[c].x, y - pts[c].y) <= 13) {
          editor.drag = { mode: "corner", idx: editor.selectedIdx, corner: c, startBox: { ...b } };
          $("editor-canvas").setPointerCapture(evt.pointerId);
          return;
        }
      }
    }
    for (let i = editor.boxes.length - 1; i >= 0; i--) {
      const b = editor.boxes[i];
      if (!b.deleted && pointInRotatedBox(b, x, y)) {
        editor.selectedIdx = i;
        editor.drag = { mode: "move", idx: i, startX: x, startY: y, origCx: b.center_x, origCy: b.center_y };
        $("editor-canvas").setPointerCapture(evt.pointerId);
        drawEditor();
        return;
      }
    }
    editor.selectedIdx = -1;
    drawEditor();
  });

  $("editor-canvas").addEventListener("pointermove", (evt) => {
    if (!editor.drag) return;
    const { x, y } = canvasCoords(evt);
    const b = editor.boxes[editor.drag.idx];
    const s = editor.scale;

    if (editor.drag.mode === "move") {
      b.center_x = editor.drag.origCx + (x - editor.drag.startX) / s;
      b.center_y = editor.drag.origCy + (y - editor.drag.startY) / s;
      b.dirty = true;
    } else if (editor.drag.mode === "rotate") {
      const dx = x - b.center_x * s;
      const dy = y - b.center_y * s;
      let deg = (Math.atan2(dy, dx) * 180) / Math.PI + 90;
      while (deg > 45) deg -= 90;
      while (deg <= -45) deg += 90;
      b.angle_deg = deg;
      b.dirty = true;
    } else if (editor.drag.mode === "corner") {
      const sb = editor.drag.startBox;
      const rad = (sb.angle_deg * Math.PI) / 180;
      const cos = Math.cos(rad), sin = Math.sin(rad);
      const signs = [[-1, -1], [1, -1], [1, 1], [-1, 1]];
      const [sx, sy] = signs[editor.drag.corner];
      const oppX = sb.center_x - sx * (sb.width / 2) * cos + sy * (sb.height / 2) * sin;
      const oppY = sb.center_y - sx * (sb.width / 2) * sin - sy * (sb.height / 2) * cos;
      const curX = x / s, curY = y / s;
      const dx = curX - oppX, dy = curY - oppY;
      const localW = (dx * cos + dy * sin) * sx;
      const localH = (-dx * sin + dy * cos) * sy;
      if (localW > 60 && localH > 60) {
        b.width = localW;
        b.height = localH;
        b.center_x = (oppX + curX) / 2;
        b.center_y = (oppY + curY) / 2;
        b.dirty = true;
      }
    }
    drawEditor();
  });

  $("editor-canvas").addEventListener("pointerup", () => { editor.drag = null; });

  $("btn-editor-add").addEventListener("click", () => {
    if (!editor.sheet) return;
    editor.boxes.push({
      id: null,
      isNew: true,
      deleted: false,
      dirty: true,
      center_x: editor.sheet.front_width / 2,
      center_y: editor.sheet.front_height / 2,
      width: editor.sheet.front_width * 0.55,
      height: editor.sheet.front_height * 0.28,
      angle_deg: 0,
      quarter_turns: 0,
    });
    editor.selectedIdx = editor.boxes.length - 1;
    drawEditor();
  });

  $("btn-editor-delete").addEventListener("click", () => {
    if (editor.selectedIdx < 0) return;
    editor.boxes[editor.selectedIdx].deleted = true;
    editor.selectedIdx = editor.boxes.findIndex((b) => !b.deleted);
    drawEditor();
  });

  $("btn-editor-close").addEventListener("click", () => $("modal-editor").classList.add("hidden"));

  $("btn-editor-save").addEventListener("click", async () => {
    const btn = $("btn-editor-save");
    btn.disabled = true;
    btn.textContent = "Saving…";
    try {
      for (const b of editor.boxes) {
        if (b.deleted && b.id) {
          await api(`/api/photos/${b.id}`, { method: "DELETE" });
        } else if (!b.deleted && b.isNew) {
          await api(`/api/sheets/${editor.sheet.id}/photos`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              center_x: b.center_x,
              center_y: b.center_y,
              width: b.width,
              height: b.height,
              angle_deg: b.angle_deg,
            }),
          });
        } else if (!b.deleted && b.dirty && b.id) {
          await api(`/api/photos/${b.id}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              center_x: b.center_x,
              center_y: b.center_y,
              width: b.width,
              height: b.height,
              angle_deg: b.angle_deg,
              quarter_turns: b.quarter_turns,
            }),
          });
        }
      }
      $("modal-editor").classList.add("hidden");
      await loadBatches();
      await loadSheets(state.activeBatchId, editor.sheet.id);
      showToast(`Saved crops for ${editor.sheet.id}`, "ok", 3500);
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "Save crops";
    }
  });

  // ---- Drag-and-drop sheet import ----
  const dropzone = $("dropzone");
  dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzone.classList.add("drag-over");
  });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("drag-over"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("drag-over");
    const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (file) importSheetFile(file);
  });

  // ---- Wire up controls ----
  $("batch-select").addEventListener("change", async (e) => {
    state.activeBatchId = e.target.value;
    state.activeSheetId = "";
    renderBatches();
    if (state.activeBatchId) await loadSheets(state.activeBatchId);
  });
  document.querySelectorAll("#dpi-segmented .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => setDpi(btn.dataset.dpi));
  });
  document.querySelectorAll("#trim-segmented .seg-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const enabled = btn.dataset.trim === "1";
      setTrimToggle(enabled);
      if (state.activeBatchId) {
        try {
          await api(`/api/batches/${state.activeBatchId}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ trim_margins: enabled }),
          });
          const b = getActiveBatch();
          if (b) b.trim_margins = enabled ? 1 : 0;
        } catch (err) {
          showToast(err.message, "err");
        }
      }
    });
  });
  $("btn-new-batch").addEventListener("click", () => openBatchModal(null));
  $("btn-edit-batch").addEventListener("click", () => {
    const b = getActiveBatch();
    if (b) openBatchModal(b);
  });
  $("btn-cancel-batch").addEventListener("click", closeBatchModal);
  $("btn-cancel-batch-x").addEventListener("click", closeBatchModal);
  $("btn-scan-front").addEventListener("click", triggerScanFront);
  $("btn-scan-back").addEventListener("click", triggerScanBack);
  $("btn-auto-orient").addEventListener("click", autoOrientSheet);
  $("btn-rotate-all").addEventListener("click", rotateAllOnSheet);

  // ---- Phone remote QR modal ----
  function openRemoteModal() {
    const remoteUrl = `${window.location.origin}/remote`;
    $("remote-url-text").textContent = remoteUrl;
    $("link-open-remote").href = remoteUrl;
    $("remote-qr-img").src = `/api/remote-qr.svg?url=${encodeURIComponent(remoteUrl)}`;
    $("modal-remote").classList.remove("hidden");
  }
  function closeRemoteModal() {
    $("modal-remote").classList.add("hidden");
  }
  $("btn-remote").addEventListener("click", openRemoteModal);
  $("btn-close-remote").addEventListener("click", closeRemoteModal);
  $("modal-remote").addEventListener("click", (e) => {
    if (e.target === $("modal-remote")) closeRemoteModal();
  });
  $("btn-copy-remote-url").addEventListener("click", async () => {
    const url = $("remote-url-text").textContent;
    try {
      await navigator.clipboard.writeText(url);
      const btn = $("btn-copy-remote-url");
      btn.textContent = "Copied";
      setTimeout(() => { btn.textContent = "Copy"; }, 1800);
    } catch (_) {}
  });
  $("btn-edit-crops").addEventListener("click", () => {
    const s = getActiveSheet();
    if (s) openCropEditor(s);
  });
  $("btn-redetect-trim").addEventListener("click", () => setSheetTrim(true));
  $("btn-redetect-keep").addEventListener("click", () => setSheetTrim(false));
  $("btn-delete-sheet").addEventListener("click", deleteActiveSheet);
  $("import-input").addEventListener("change", (e) => {
    const file = e.target.files && e.target.files[0];
    if (file) importSheetFile(file);
    e.target.value = "";
  });

  function updateSoundBtn() {
    $("btn-sound").innerHTML = state.soundEnabled ? ICON_VOL_ON : ICON_VOL_OFF;
    $("btn-sound").title = state.soundEnabled ? "Completion chime: on" : "Completion chime: muted";
  }
  updateSoundBtn();
  $("btn-sound").addEventListener("click", () => {
    state.soundEnabled = !state.soundEnabled;
    localStorage.setItem("stykowka.sound", state.soundEnabled ? "1" : "0");
    updateSoundBtn();
    if (state.soundEnabled) playChime("ok");
  });

  // ---- Keyboard shortcuts (zero animation, instant response) ----
  window.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) || "";
    const lightboxOpen = !$("modal-lightbox").classList.contains("hidden");
    const photoCtxOpen = !$("modal-photo-context").classList.contains("hidden");
    const batchOpen = !$("modal-batch").classList.contains("hidden");
    const editorOpen = !$("modal-editor").classList.contains("hidden");
    const remoteOpen = !$("modal-remote").classList.contains("hidden");

    if (e.key === "Escape") {
      if (photoCtxOpen) closePhotoContextModal();
      else if (lightboxOpen) closeLightbox();
      else if (remoteOpen) closeRemoteModal();
      else if (editorOpen) $("modal-editor").classList.add("hidden");
      else if (batchOpen) closeBatchModal();
      return;
    }

    if (photoCtxOpen) return;

    if (lightboxOpen) {
      if (e.key === "ArrowLeft") { e.preventDefault(); stepLightbox(-1); }
      else if (e.key === "ArrowRight") { e.preventDefault(); stepLightbox(1); }
      else if (e.key === "b" || e.key === "B") { $("lb-toggle-side").click(); }
      else if (e.key === "n" || e.key === "N") { e.preventDefault(); $("lb-note").click(); }
      return;
    }

    if (batchOpen || editorOpen || remoteOpen || tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;

    if (e.code === "Space") {
      e.preventDefault();
      if (!$("btn-scan-front").disabled) triggerScanFront();
    } else if (e.key === "r" || e.key === "R") {
      e.preventDefault();
      if (!$("btn-scan-back").disabled) triggerScanBack();
    } else if (e.key === "e" || e.key === "E") {
      const s = getActiveSheet();
      if (s) { e.preventDefault(); openCropEditor(s); }
    } else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      if (!state.sheets.length) return;
      const idx = state.sheets.findIndex((s) => s.id === state.activeSheetId);
      const next = idx + (e.key === "ArrowRight" ? 1 : -1);
      if (next >= 0 && next < state.sheets.length) {
        e.preventDefault();
        state.activeSheetId = state.sheets[next].id;
        renderSheetsList();
        renderActiveSheet();
        updateActionButtons();
      }
    }
  });

  // ---- Boot (adaptive polling: 400ms while scanning, 1500ms idle) ----
  async function pollLoop() {
    await pollStatus();
    const busy = state.status && state.status.phase !== "idle";
    setTimeout(pollLoop, busy ? 400 : 1500);
  }

  (async () => {
    await loadBatches();
    await pollLoop();
  })();
})();
