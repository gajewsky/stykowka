(() => {
  const state = {
    batches: [],
    activeBatchId: localStorage.getItem("pa.batchId") || "",
    sheets: [],
    activeSheetId: "",
    status: null,
    lastEventId: -1,
    soundEnabled: localStorage.getItem("pa.sound") !== "0",
    editingBatchId: null,
  };

  const $ = (id) => document.getElementById(id);

  // ---- WebAudio chime (no external sound files) ----
  let audioCtx = null;
  function playChime(ok = true) {
    if (!state.soundEnabled) return;
    try {
      audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
      if (audioCtx.state === "suspended") audioCtx.resume();
      const now = audioCtx.currentTime;
      const notes = ok ? [659.25, 880.0] : [260.0, 196.0];
      notes.forEach((freq, idx) => {
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.type = "sine";
        osc.frequency.value = freq;
        gain.gain.setValueAtTime(0.0001, now + idx * 0.11);
        gain.gain.exponentialRampToValueAtTime(0.16, now + idx * 0.11 + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.11 + 0.28);
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start(now + idx * 0.11);
        osc.stop(now + idx * 0.11 + 0.3);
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

  function showBanner(text, kind = "ok") {
    const el = $("status-banner");
    el.textContent = text;
    el.className = `banner banner-${kind}`;
    el.classList.remove("hidden");
  }

  function hideBanner() {
    $("status-banner").classList.add("hidden");
  }

  // ---- Renderers ----
  function renderBatches() {
    const sel = $("batch-select");
    sel.innerHTML = "";
    if (!state.batches.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "(utwórz pierwszy wsad)";
      sel.appendChild(opt);
      state.activeBatchId = "";
      $("batch-path-hint").textContent = "";
      return;
    }
    if (!state.batches.some((b) => b.id === state.activeBatchId)) {
      state.activeBatchId = state.batches[0].id;
    }
    state.batches.forEach((b) => {
      const opt = document.createElement("option");
      opt.value = b.id;
      opt.textContent = `${b.id} · ${b.name} (${b.photo_count} zdj.)`;
      if (b.id === state.activeBatchId) opt.selected = true;
      sel.appendChild(opt);
    });
    const active = getActiveBatch();
    if (active) {
      localStorage.setItem("pa.batchId", active.id);
      $("dpi-select").value = String(active.front_dpi || 600);
      $("front-dpi-hint").textContent = `${$("dpi-select").value} DPI · JPG 4:4:4 · [Spacja]`;
      $("stats-batch").textContent = `Wsad ${active.id}: ${active.photo_count} zdjęć · ${active.back_count} rewersów`;
      $("batch-path-hint").textContent = active.slug;
    }
  }

  function getActiveBatch() {
    return state.batches.find((b) => b.id === state.activeBatchId) || null;
  }

  function getActiveSheet() {
    return state.sheets.find((s) => s.id === state.activeSheetId) || null;
  }

  function renderSheetsList() {
    const container = $("sheets-list");
    container.innerHTML = "";
    if (!state.sheets.length) {
      container.innerHTML = `<p class="muted small">Brak arkuszy w tym wsadzie.</p>`;
      return;
    }
    state.sheets.forEach((s) => {
      const div = document.createElement("div");
      div.className = `sheet-item ${s.id === state.activeSheetId ? "active" : ""}`;
      div.innerHTML = `
        <img src="/media/${s.front_preview_path}?v=${encodeURIComponent(s.created_at)}" alt="${s.id}" loading="lazy">
        <div>
          <div class="sheet-item-id">${s.id}</div>
          <div class="sheet-item-sub">${s.photos.length} zdjęć · ${s.front_dpi} DPI</div>
          <div class="sheet-item-sub">${s.back_path ? `✓ rewers (${s.back_count})` : "bez rewersu"}</div>
        </div>
      `;
      div.addEventListener("click", () => {
        state.activeSheetId = s.id;
        renderSheetsList();
        renderActiveSheet();
        updateActionButtons();
      });
      container.appendChild(div);
    });
  }

  function renderActiveSheet() {
    const sheet = getActiveSheet();
    const grid = $("photos-grid");
    grid.innerHTML = "";

    if (!sheet) {
      $("sheet-title").textContent = "Brak zeskanowanych arkuszy";
      $("sheet-meta").textContent = "Połóż 3–4 zdjęcia na szybie (z czarnym brystolem pod pokrywą) i naciśnij Spację.";
      $("sheet-actions").classList.add("hidden");
      return;
    }

    $("sheet-title").textContent = `Arkusz ${sheet.id} (${sheet.photos.length} zdjęć)`;
    $("sheet-meta").textContent =
      `Awers: ${sheet.front_width}×${sheet.front_height} px @ ${sheet.front_dpi} DPI` +
      (sheet.back_path ? ` · Rewers sparowany (${sheet.back_count}/${sheet.photos.length})` : " · Rewers: brak (naciśnij R aby zeskanować)");
    $("sheet-actions").classList.remove("hidden");

    if (!sheet.photos.length) {
      grid.innerHTML = `<p class="muted">Nie wykryto automatycznie żadnych zdjęć — kliknij „✎ Edytuj ramki”, aby zaznaczyć je ręcznie.</p>`;
      return;
    }

    sheet.photos.forEach((p) => {
      const card = document.createElement("div");
      card.className = "photo-card";
      const bust = encodeURIComponent(p.updated_at);
      const hasBack = Boolean(p.back_thumb_path);
      const dims = `${Math.round(p.width)}×${Math.round(p.height)} · ${p.angle_deg.toFixed(1)}°`;
      card.innerHTML = `
        <div class="photo-media ${hasBack ? "split" : ""}">
          <a href="/media/${p.crop_path}?v=${bust}" target="_blank" title="Otwórz pełną rozdzielczość">
            <img src="/media/${p.thumb_path}?v=${bust}" alt="${p.id}">
          </a>
          ${hasBack ? `
            <a href="/media/${p.back_crop_path}?v=${bust}" target="_blank" title="Otwórz rewers w pełnej rozdzielczości">
              <img src="/media/${p.back_thumb_path}?v=${bust}" alt="${p.id} rewers">
            </a>
            <span class="badge-back">REWERS</span>
          ` : ""}
        </div>
        <div class="photo-foot">
          <div>
            <div class="photo-id">${p.id}.jpg</div>
            <div class="photo-dims">${dims}</div>
          </div>
          <div class="photo-btns">
            <button class="btn" data-rot="${p.id}" title="Obróć 90° w prawo">↻ 90°</button>
            <button class="btn" data-edit="${p.id}" title="Popraw ramkę">✎</button>
            <button class="btn btn-danger-ghost" data-del="${p.id}" title="Usuń wycinek">🗑</button>
          </div>
        </div>
      `;
      card.querySelector(`[data-rot]`).addEventListener("click", () => rotatePhoto(p));
      card.querySelector(`[data-edit]`).addEventListener("click", () => openCropEditor(sheet, p.id));
      card.querySelector(`[data-del]`).addEventListener("click", () => deletePhoto(p.id));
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
      ? `300 DPI · dla ${activeSheet.id} · [R]`
      : "300 DPI · najpierw zeskanuj awers · [R]";
  }

  function renderStatus() {
    const st = state.status;
    if (!st) return;
    const pill = $("scanner-pill");
    const txt = $("scanner-text");
    if (st.phase !== "idle") {
      pill.className = "pill pill-busy";
      txt.textContent = `${st.phase_message} ${st.elapsed_s != null ? `(${st.elapsed_s}s)` : ""}`;
      showBanner(`${st.phase_message} ${st.elapsed_s != null ? `${st.elapsed_s} s` : ""}`, "busy");
    } else if (st.scanner_found) {
      pill.className = "pill pill-ok";
      txt.textContent = st.scanner_message;
    } else {
      pill.className = "pill pill-err";
      txt.textContent = st.scanner_message || "Brak skanera";
    }
    if (st.stats) {
      $("stats-total").textContent = `Razem: ${st.stats.photos} zdjęć (${st.stats.sheets} ark.)`;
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
  }

  async function pollStatus() {
    try {
      const st = await api("/api/status");
      const prevEvent = state.lastEventId;
      state.status = st;
      renderStatus();
      if (prevEvent !== -1 && st.last_event_id > prevEvent) {
        state.lastEventId = st.last_event_id;
        playChime(Boolean(st.last_ok));
        showBanner(st.last_message, st.last_ok ? "ok" : "err");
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
      const dpi = parseInt($("dpi-select").value, 10) || 600;
      state.status = await api("/api/scan/front", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ batch_id: state.activeBatchId, dpi }),
      });
      renderStatus();
    } catch (err) {
      showBanner(err.message, "err");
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
      showBanner(err.message, "err");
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
      showBanner(err.message, "err");
    }
  }

  async function deletePhoto(photoId) {
    if (!confirm(`Usunąć wycinek ${photoId}?`)) return;
    await api(`/api/photos/${photoId}`, { method: "DELETE" });
    await loadBatches();
    await loadSheets(state.activeBatchId, state.activeSheetId);
  }

  async function redetect(trimMargins) {
    const sheet = getActiveSheet();
    if (!sheet) return;
    showBanner("Ponowne wykrywanie zdjęć...", "busy");
    try {
      await api(`/api/sheets/${sheet.id}/redetect`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ trim_margins: trimMargins }),
      });
      await loadBatches();
      await loadSheets(state.activeBatchId, sheet.id);
      showBanner(`Ponownie wykryto zdjęcia dla ${sheet.id}`, "ok");
    } catch (err) {
      showBanner(err.message, "err");
    }
  }

  async function deleteActiveSheet() {
    const sheet = getActiveSheet();
    if (!sheet) return;
    if (!confirm(`Usunąć cały arkusz ${sheet.id} wraz ze wszystkimi wyciętymi zdjęciami?`)) return;
    await api(`/api/sheets/${sheet.id}`, { method: "DELETE" });
    state.activeSheetId = "";
    await loadBatches();
    showBanner(`Usunięto arkusz ${sheet.id}`, "ok");
  }

  async function importSheetFile(file) {
    if (!state.activeBatchId) {
      showBanner("Najpierw utwórz wsad.", "err");
      return;
    }
    showBanner(`Importuję i dzielę ${file.name}...`, "busy");
    try {
      const form = new FormData();
      form.append("file", file);
      const detail = await api(`/api/batches/${state.activeBatchId}/import-sheet`, {
        method: "POST",
        body: form,
      });
      playChime(true);
      await loadBatches();
      await loadSheets(state.activeBatchId, detail.id);
      showBanner(`Zaimportowano ${detail.id} — wykryto ${detail.photos.length} zdjęć`, "ok");
    } catch (err) {
      playChime(false);
      showBanner(err.message, "err");
    }
  }

  // ---- Batch modal ----
  function openBatchModal(batch = null) {
    state.editingBatchId = batch ? batch.id : null;
    $("modal-batch-title").textContent = batch ? `Edytuj wsad ${batch.id}` : "Nowy wsad (album / pudełko)";
    $("f-batch-name").value = batch ? batch.name : "";
    $("f-batch-desc").value = batch ? batch.description : "";
    $("f-batch-era").value = batch ? batch.era_hint : "";
    $("f-batch-loc").value = batch ? batch.location_hint : "";
    $("f-batch-dpi").value = String(batch ? batch.front_dpi : 600);
    $("f-batch-trim").checked = batch ? Boolean(batch.trim_margins) : true;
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
      description: $("f-batch-desc").value.trim(),
      era_hint: $("f-batch-era").value.trim(),
      location_hint: $("f-batch-loc").value.trim(),
      front_dpi: parseInt($("f-batch-dpi").value, 10) || 600,
      trim_margins: $("f-batch-trim").checked,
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
      showBanner(err.message, "err");
    }
  });

  // ---- Interactive Rotated-Rect Crop Editor ----
  const editor = {
    sheet: null,
    img: null,
    scale: 1,
    boxes: [], // { id, isNew, deleted, center_x, center_y, width, height, angle_deg, quarter_turns }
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
    return { pts, rotHandle, cx, cy };
  }

  function drawEditor() {
    const canvas = $("editor-canvas");
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    if (editor.img) ctx.drawImage(editor.img, 0, 0, canvas.width, canvas.height);

    editor.boxes.forEach((b, idx) => {
      if (b.deleted) return;
      const sel = idx === editor.selectedIdx;
      const { pts, rotHandle, cx, cy } = boxCornersCanvas(b);

      ctx.save();
      ctx.beginPath();
      ctx.moveTo(pts[0].x, pts[0].y);
      pts.slice(1).forEach((p) => ctx.lineTo(p.x, p.y));
      ctx.closePath();
      ctx.fillStyle = sel ? "rgba(16, 185, 129, 0.16)" : "rgba(59, 130, 246, 0.12)";
      ctx.fill();
      ctx.lineWidth = sel ? 2.5 : 1.8;
      ctx.strokeStyle = sel ? "#10b981" : "#60a5fa";
      ctx.stroke();

      // Label
      ctx.fillStyle = sel ? "#10b981" : "#3b82f6";
      ctx.fillRect(pts[0].x, pts[0].y - 20, 96, 20);
      ctx.fillStyle = "#fff";
      ctx.font = "bold 11px ui-monospace, monospace";
      ctx.fillText(b.id || "NOWE", pts[0].x + 5, pts[0].y - 6);

      if (sel) {
        // Rotation handle
        const topMid = { x: (pts[0].x + pts[1].x) / 2, y: (pts[0].y + pts[1].y) / 2 };
        ctx.beginPath();
        ctx.moveTo(topMid.x, topMid.y);
        ctx.lineTo(rotHandle.x, rotHandle.y);
        ctx.strokeStyle = "#f59e0b";
        ctx.lineWidth = 2;
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(rotHandle.x, rotHandle.y, 7, 0, Math.PI * 2);
        ctx.fillStyle = "#f59e0b";
        ctx.fill();

        // Corner handles
        pts.forEach((p) => {
          ctx.beginPath();
          ctx.arc(p.x, p.y, 6, 0, Math.PI * 2);
          ctx.fillStyle = "#10b981";
          ctx.fill();
          ctx.strokeStyle = "#fff";
          ctx.lineWidth = 1.5;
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

    $("editor-title").textContent = `Edycja ramek — ${sheet.id}`;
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
    // Check handles of selected box first
    if (editor.selectedIdx >= 0 && !editor.boxes[editor.selectedIdx].deleted) {
      const b = editor.boxes[editor.selectedIdx];
      const { pts, rotHandle } = boxCornersCanvas(b);
      if (Math.hypot(x - rotHandle.x, y - rotHandle.y) <= 13) {
        editor.drag = { mode: "rotate", idx: editor.selectedIdx };
        $("editor-canvas").setPointerCapture(evt.pointerId);
        return;
      }
      for (let c = 0; c < 4; c++) {
        if (Math.hypot(x - pts[c].x, y - pts[c].y) <= 12) {
          editor.drag = { mode: "corner", idx: editor.selectedIdx, corner: c, startBox: { ...b } };
          $("editor-canvas").setPointerCapture(evt.pointerId);
          return;
        }
      }
    }
    // Hit test any box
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
      // Opposite corner stays fixed while dragged corner defines new width/height in local axes.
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
    const w = editor.sheet.front_width * 0.55;
    const h = editor.sheet.front_height * 0.28;
    editor.boxes.push({
      id: null,
      isNew: true,
      deleted: false,
      dirty: true,
      center_x: editor.sheet.front_width / 2,
      center_y: editor.sheet.front_height / 2,
      width: w,
      height: h,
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

  $("btn-editor-close").addEventListener("click", () => {
    $("modal-editor").classList.add("hidden");
  });

  $("btn-editor-save").addEventListener("click", async () => {
    const btn = $("btn-editor-save");
    btn.disabled = true;
    btn.textContent = "Zapisuję...";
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
      showBanner(`Zapisano ramki dla ${editor.sheet.id}`, "ok");
    } catch (err) {
      showBanner(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "Zapisz ramki";
    }
  });

  // ---- Wire up controls ----
  $("batch-select").addEventListener("change", async (e) => {
    state.activeBatchId = e.target.value;
    state.activeSheetId = "";
    renderBatches();
    if (state.activeBatchId) await loadSheets(state.activeBatchId);
  });
  $("dpi-select").addEventListener("change", () => {
    $("front-dpi-hint").textContent = `${$("dpi-select").value} DPI · JPG 4:4:4 · [Spacja]`;
  });
  $("btn-new-batch").addEventListener("click", () => openBatchModal(null));
  $("btn-edit-batch").addEventListener("click", () => {
    const b = getActiveBatch();
    if (b) openBatchModal(b);
  });
  $("btn-cancel-batch").addEventListener("click", closeBatchModal);
  $("btn-scan-front").addEventListener("click", triggerScanFront);
  $("btn-scan-back").addEventListener("click", triggerScanBack);
  $("btn-edit-crops").addEventListener("click", () => {
    const s = getActiveSheet();
    if (s) openCropEditor(s);
  });
  $("btn-redetect-trim").addEventListener("click", () => redetect(true));
  $("btn-redetect-keep").addEventListener("click", () => redetect(false));
  $("btn-delete-sheet").addEventListener("click", deleteActiveSheet);
  $("import-input").addEventListener("change", (e) => {
    const file = e.target.files && e.target.files[0];
    if (file) importSheetFile(file);
    e.target.value = "";
  });

  function updateSoundIcon() {
    $("btn-sound").textContent = state.soundEnabled ? "🔔" : "🔕";
  }
  updateSoundIcon();
  $("btn-sound").addEventListener("click", () => {
    state.soundEnabled = !state.soundEnabled;
    localStorage.setItem("pa.sound", state.soundEnabled ? "1" : "0");
    updateSoundIcon();
    if (state.soundEnabled) playChime(true);
  });

  // ---- Keyboard shortcuts ----
  window.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) || "";
    const inModal = !$("modal-batch").classList.contains("hidden") || !$("modal-editor").classList.contains("hidden");
    if (e.key === "Escape") {
      closeBatchModal();
      $("modal-editor").classList.add("hidden");
      return;
    }
    if (inModal || tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    if (e.code === "Space") {
      e.preventDefault();
      if (!$("btn-scan-front").disabled) triggerScanFront();
    } else if (e.key === "r" || e.key === "R") {
      e.preventDefault();
      if (!$("btn-scan-back").disabled) triggerScanBack();
    }
  });

  // ---- Boot ----
  (async () => {
    await loadBatches();
    await pollStatus();
    setInterval(pollStatus, 1500);
  })();
})();
