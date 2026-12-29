(() => {
  const ICON_VOL_ON = `<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>`;
  const ICON_VOL_OFF = `<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="22" y1="9" x2="16" y2="15"/><line x1="16" y1="9" x2="22" y2="15"/></svg>`;
  const ICON_ROTATE = `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/></svg>`;

  const state = {
    batches: [],
    activeBatchId: localStorage.getItem("stykowka.batchId") || "",
    latestSheet: null,
    status: null,
    lastEventId: -1,
    soundEnabled: localStorage.getItem("stykowka.sound") !== "0",
    selectedDpi: 600,
    wakeRequested: false,
    wakeSentinel: null,
  };

  const $ = (id) => document.getElementById(id);

  // ---- Audio + Haptics ----
  let audioCtx = null;
  function unlockAudio() {
    try {
      audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
      if (audioCtx.state === "suspended") audioCtx.resume();
    } catch (_) {}
  }

  function playFeedback(kind = "ok") {
    if (navigator.vibrate) {
      if (kind === "ok") navigator.vibrate([40, 60, 40]);
      else if (kind === "warn") navigator.vibrate([120, 80, 120]);
      else navigator.vibrate([220, 80, 220]);
    }
    if (!state.soundEnabled) return;
    try {
      unlockAudio();
      const now = audioCtx.currentTime;
      let notes;
      let wave = "sine";
      if (kind === "warn") {
        notes = [440.0, 440.0];
        wave = "triangle";
      } else if (kind === "err") {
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
        gain.gain.exponentialRampToValueAtTime(0.16, now + idx * step + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * step + 0.26);
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start(now + idx * step);
        osc.stop(now + idx * step + 0.28);
      });
    } catch (_) {}
  }

  // ---- Screen Wake Lock ----
  async function syncWakeLock() {
    const btn = $("rm-wake");
    if (!("wakeLock" in navigator)) {
      btn.classList.add("hidden");
      return;
    }
    if (state.wakeRequested && document.visibilityState === "visible") {
      try {
        state.wakeSentinel = await navigator.wakeLock.request("screen");
        state.wakeSentinel.addEventListener("release", () => {
          btn.classList.remove("icon-btn-active");
          btn.setAttribute("aria-pressed", "false");
        });
        btn.classList.add("icon-btn-active");
        btn.setAttribute("aria-pressed", "true");
      } catch (_) {}
    } else if (!state.wakeRequested && state.wakeSentinel) {
      try { await state.wakeSentinel.release(); } catch (_) {}
      state.wakeSentinel = null;
      btn.classList.remove("icon-btn-active");
      btn.setAttribute("aria-pressed", "false");
    }
  }

  document.addEventListener("visibilitychange", () => {
    if (state.wakeRequested && document.visibilityState === "visible") syncWakeLock();
  });

  // ---- API ----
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
    const el = $("rm-toast");
    el.textContent = text;
    el.className = `toast toast-${kind}`;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    if (autoHideMs > 0) {
      toastTimer = setTimeout(() => el.classList.add("hidden"), autoHideMs);
    }
  }

  function pluralPhotos(n) {
    return n === 1 ? "1 photo" : `${n} photos`;
  }

  function getActiveBatch() {
    return state.batches.find((b) => b.id === state.activeBatchId) || null;
  }

  function setDpi(dpi) {
    state.selectedDpi = Number(dpi) || 600;
    document.querySelectorAll("#rm-dpi-segmented .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", Number(btn.dataset.dpi) === state.selectedDpi);
    });
    updateTriggers();
  }

  function renderBatches() {
    const sel = $("rm-batch");
    sel.innerHTML = "";
    if (!state.batches.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "Create a batch on Desk first…";
      sel.appendChild(opt);
      state.activeBatchId = "";
      $("rm-stats").textContent = "0 photos";
      return;
    }
    if (!state.batches.some((b) => b.id === state.activeBatchId)) {
      state.activeBatchId = state.batches[0].id;
    }
    state.batches.forEach((b) => {
      const opt = document.createElement("option");
      opt.value = b.id;
      opt.textContent = `${b.id} · ${b.name} (${b.photo_count})`;
      if (b.id === state.activeBatchId) opt.selected = true;
      sel.appendChild(opt);
    });
    const active = getActiveBatch();
    if (active) {
      localStorage.setItem("stykowka.batchId", active.id);
      setDpi(active.front_dpi || 600);
      $("rm-stats").textContent = `${active.id}: ${pluralPhotos(active.photo_count)}`;
    }
  }

  function renderLatestSheet() {
    const sheet = state.latestSheet;
    const strip = $("rm-strip");
    const badge = $("rm-count-badge");
    strip.innerHTML = "";

    if (!sheet) {
      $("rm-sheet-id").textContent = "Ready to scan";
      $("rm-sheet-meta").textContent = "Place 3–4 prints on the flatbed with black bristol and tap Scan front.";
      badge.classList.add("hidden");
      return;
    }

    const n = sheet.photos ? sheet.photos.length : 0;
    $("rm-sheet-id").textContent = `Sheet ${sheet.id}`;
    $("rm-sheet-meta").textContent =
      `${sheet.front_dpi} DPI` +
      (sheet.back_path ? ` · ${sheet.back_count}/${n} backs` : " · tap a frame to rotate 90°");

    badge.classList.remove("hidden");
    badge.textContent = pluralPhotos(n);
    badge.className = `remote-count-badge ${n === 0 ? "badge-warn" : "badge-ok"}`;

    if (n === 0) {
      strip.innerHTML = `<div class="remote-empty-strip">No photos detected on this sheet — check lid or open Desk to edit crops.</div>`;
      return;
    }

    sheet.photos.forEach((p, idx) => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "remote-frame";
      item.title = `Tap to rotate ${p.id} 90° clockwise`;
      const bust = encodeURIComponent(p.updated_at);
      item.innerHTML = `
        <img src="/media/${p.thumb_path}?v=${bust}" alt="${p.id}">
        <span class="remote-frame-num">${String(idx + 1).padStart(2, "0")}</span>
        <span class="remote-frame-rot" aria-hidden="true">${ICON_ROTATE}</span>
        ${p.back_thumb_path ? `<span class="remote-frame-back">B</span>` : ""}
      `;
      item.addEventListener("click", async () => {
        item.disabled = true;
        try {
          await api(`/api/photos/${p.id}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ quarter_turns: (p.quarter_turns + 1) % 4 }),
          });
          await loadLatestSheet();
        } catch (err) {
          showToast(err.message, "err");
        } finally {
          item.disabled = false;
        }
      });
      strip.appendChild(item);
    });
  }

  function updateTriggers() {
    const st = state.status;
    const busy = Boolean(st && st.phase !== "idle");
    const hasBatch = Boolean(state.activeBatchId);
    const sheet = state.latestSheet;

    $("rm-scan-front").disabled = busy || !hasBatch;
    $("rm-scan-back").disabled = busy || !sheet;

    if (busy) {
      const secs = st.elapsed_s != null ? ` · ${st.elapsed_s} s` : "";
      $("rm-front-title").textContent = st.phase === "scanning_back" ? "Scanning backs…" : "Scanning…";
      $("rm-front-meta").textContent = `${st.phase_message}${secs}`;
    } else {
      $("rm-front-title").textContent = "Scan front";
      $("rm-front-meta").textContent = `${state.selectedDpi} DPI · JPG 4:4:4`;
    }
    $("rm-back-meta").textContent = sheet ? `300 DPI · ${sheet.id}` : "300 DPI · scan front first";
  }

  function renderStatus() {
    const st = state.status;
    if (!st) return;
    const pill = $("rm-scanner-pill");
    const txt = $("rm-scanner-text");
    if (st.phase !== "idle") {
      pill.className = "status-pill status-busy";
      const secs = st.elapsed_s != null ? ` (${st.elapsed_s} s)` : "";
      txt.textContent = `${st.phase_message}${secs}`;
    } else if (st.scanner_found) {
      pill.className = "status-pill status-ok";
      txt.textContent = "Scanner ready";
    } else {
      pill.className = "status-pill status-err";
      txt.textContent = st.scanner_message || "No scanner";
    }
    updateTriggers();
  }

  async function loadLatestSheet() {
    if (!state.activeBatchId) {
      state.latestSheet = null;
      renderLatestSheet();
      updateTriggers();
      return;
    }
    const sheets = await api(`/api/batches/${state.activeBatchId}/sheets`);
    state.latestSheet = sheets.length ? sheets[0] : null;
    renderLatestSheet();
    updateTriggers();
  }

  async function loadBatches() {
    state.batches = await api("/api/batches");
    renderBatches();
    await loadLatestSheet();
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
        playFeedback(kind);
        showToast(st.last_message, kind, kind === "ok" ? 4500 : 0);
        await loadBatches();
      } else if (prevEvent === -1) {
        state.lastEventId = st.last_event_id;
      }
    } catch (_) {}
  }

  // ---- Wire controls ----
  $("rm-batch").addEventListener("change", async (e) => {
    state.activeBatchId = e.target.value;
    renderBatches();
    await loadLatestSheet();
  });

  document.querySelectorAll("#rm-dpi-segmented .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => setDpi(btn.dataset.dpi));
  });

  $("rm-scan-front").addEventListener("click", async () => {
    unlockAudio();
    if (!state.activeBatchId) return;
    try {
      state.status = await api("/api/scan/front", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ batch_id: state.activeBatchId, dpi: state.selectedDpi }),
      });
      renderStatus();
    } catch (err) {
      playFeedback("err");
      showToast(err.message, "err");
    }
  });

  $("rm-scan-back").addEventListener("click", async () => {
    unlockAudio();
    if (!state.latestSheet) return;
    try {
      state.status = await api(`/api/sheets/${state.latestSheet.id}/scan-back`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ flip_axis: "in_place" }),
      });
      renderStatus();
    } catch (err) {
      playFeedback("err");
      showToast(err.message, "err");
    }
  });

  function updateSoundBtn() {
    $("rm-sound").innerHTML = state.soundEnabled ? ICON_VOL_ON : ICON_VOL_OFF;
    $("rm-sound").title = state.soundEnabled ? "Completion chime: on" : "Completion chime: muted";
  }
  updateSoundBtn();
  $("rm-sound").addEventListener("click", () => {
    state.soundEnabled = !state.soundEnabled;
    localStorage.setItem("stykowka.sound", state.soundEnabled ? "1" : "0");
    updateSoundBtn();
    if (state.soundEnabled) playFeedback("ok");
  });

  $("rm-wake").addEventListener("click", () => {
    state.wakeRequested = !state.wakeRequested;
    syncWakeLock();
  });
  if (!("wakeLock" in navigator)) {
    $("rm-wake").classList.add("hidden");
  }

  async function pollLoop() {
    await pollStatus();
    const busy = state.status && state.status.phase !== "idle";
    setTimeout(pollLoop, busy ? 400 : 1200);
  }

  (async () => {
    await loadBatches();
    await pollLoop();
  })();
})();
