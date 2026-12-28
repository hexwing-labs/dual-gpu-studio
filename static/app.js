// Dual-GPU Productivity Studio — Frontend
let routerApps = [];

function qs(sel) { return document.querySelector(sel); }
function qsa(sel) { return Array.from(document.querySelectorAll(sel)); }

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// Tabs
qsa(".tab").forEach(btn => {
  btn.addEventListener("click", () => {
    const target = btn.dataset.tab;
    qsa(".tab").forEach(t => t.classList.toggle("active", t === btn));
    qsa(".panel").forEach(p => p.classList.toggle("active", p.id === `tab-${target}`));
    if (target === "boost") pollBoost();
    if (target === "framegen") pollFrameGen();
    if (target === "router") loadRouterApps();
    if (target === "encoder") pollEncoder();
  });
});

// Frame Gen (Open Beta Prototype)
qs("#fgSharpen").addEventListener("input", () => {
  qs("#fgSharpenVal").textContent = `${qs("#fgSharpen").value}%`;
});
qs("#fgGuard").addEventListener("input", () => {
  qs("#fgGuardVal").textContent = `${qs("#fgGuard").value}%`;
});

async function pollFrameGen() {
  try {
    const res = await fetch("/api/framegen/state");
    const st = await res.json();
    qs("#fgStatusText").textContent = st.running ? "Running" : "Stopped";
    qs("#fgStatusText").style.color = st.running ? "#22c55e" : "";
    qs("#fgInFps").textContent = Number(st.in_fps || 0).toFixed(1);
    qs("#fgOutFps").textContent = Number(st.out_fps || 0).toFixed(1);
    qs("#fgProcMs").textContent = `${Number(st.proc_ms || 0).toFixed(1)} ms`;
    qs("#fgRes").textContent = st.resolution || "--";
    qs("#fgGpuRenderer").textContent = st.gpu_renderer || "Standby";
  } catch (e) {}
}

qs("#btnFgStart").addEventListener("click", async () => {
  const payload = {
    mode: qs("#fgMode").value,
    display_mode: qs("#fgDisplay").value,
    region: qs("#fgRegion").value,
    target_fps: parseInt(qs("#fgFps").value, 10) || 30,
    scale: parseFloat(qs("#fgScale").value) || 0.5,
    sharpen: (parseInt(qs("#fgSharpen").value, 10) || 45) / 100.0,
    motion_guard: (parseInt(qs("#fgGuard").value, 10) || 55) / 100.0,
    gpu_target: qs("#fgGpuTarget").value || "igpu",
  };
  qs("#fgMsg").textContent = "Starting Open Frame Gen worker...";
  const res = await fetch("/api/framegen/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  qs("#fgMsg").textContent = data.ok
    ? `Running (PID ${data.pid}) — press ESC inside the window or click Stop anytime.`
    : (data.message || "Could not start Frame Gen");
  pollFrameGen();
});

qs("#btnFgStop").addEventListener("click", async () => {
  await fetch("/api/framegen/stop", { method: "POST" });
  qs("#fgMsg").textContent = "Stopped Frame Gen worker.";
  pollFrameGen();
});

// Desktop App Shortcut
qs("#btnCreateShortcut").addEventListener("click", async () => {
  const res = await fetch("/api/app/shortcut", { method: "POST" });
  const data = await res.json();
  if (data.ok) {
    qs("#btnCreateShortcut").textContent = "Shortcut Added!";
    setTimeout(() => { qs("#btnCreateShortcut").textContent = "Add Desktop Icon"; }, 3000);
  }
});

// Auto-Boost Orchestrator
async function pollBoost() {
  try {
    const res = await fetch("/api/boost/state");
    const st = await res.json();
    qsa(".profile-card").forEach(c => c.classList.toggle("active", c.dataset.profile === st.profile));
    qs("#chkGuardian").checked = !!st.guardian_enabled;
    qs("#boostDgpuRole").textContent = st.dgpu_role;
    qs("#boostIgpuRole").textContent = st.igpu_role;
    qs("#boostLastScan").textContent = st.last_scan ? `Last scan: ${st.last_scan}` : "Last scan: --";
    pollDaemon();

    const tbody = qs("#boostLogBody");
    if (!st.log || !st.log.length) {
      tbody.innerHTML = `<tr><td colspan="4" class="muted center">Click <strong>Scan &amp; Boost Now</strong> or enable <strong>Auto-Guardian</strong> to automatically assign games and background apps.</td></tr>`;
    } else {
      tbody.innerHTML = st.log.map(e => `
        <tr>
          <td class="muted">${esc(e.time)}</td>
          <td><strong>${esc(e.exe)}</strong></td>
          <td><span class="badge ${e.target.includes("dGPU") ? "badge-dgpu" : "badge-igpu"}">${esc(e.target)}</span></td>
          <td class="muted">${esc(e.reason)}</td>
        </tr>
      `).join("");
    }
  } catch (e) {}
}

qsa(".profile-card").forEach(card => {
  card.addEventListener("click", async () => {
    const profile = card.dataset.profile;
    qs("#boostStatusMsg").textContent = `Applying ${profile} profile...`;
    const res = await fetch("/api/boost/profile", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile }),
    });
    const data = await res.json();
    if (data.ok) {
      const s = data.scan;
      qs("#boostStatusMsg").textContent = `Profile "${profile}" active — updated ${s.changed_count} app rule(s).`;
      pollBoost();
    }
  });
});

qs("#chkGuardian").addEventListener("change", async (e) => {
  const enabled = e.target.checked;
  await fetch("/api/boost/guardian", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
  qs("#boostStatusMsg").textContent = enabled
    ? "Auto-Guardian ON — monitoring new games & light apps every 10s."
    : "Auto-Guardian paused.";
  pollBoost();
});

qs("#btnBoostNow").addEventListener("click", async () => {
  qs("#boostStatusMsg").textContent = "Scanning running apps & games...";
  const res = await fetch("/api/boost/scan", { method: "POST" });
  const data = await res.json();
  if (data.ok) {
    const heavy = data.detected_heavy.length ? `Games/3D detected: ${data.detected_heavy.join(", ")}. ` : "";
    qs("#boostStatusMsg").textContent = `${heavy}Updated ${data.changed_count} GPU assignment(s).`;
    pollBoost();
  }
});

// Hardware info
async function loadHardware() {
  try {
    const res = await fetch("/api/hardware");
    const hw = await res.json();
    qs("#hwSubtitle").textContent = `${hw.dgpu_name}  +  ${hw.igpu_name}`;
    qs("#dgpuName").textContent = hw.dgpu_name;
    qs("#igpuName").textContent = hw.igpu_name;
    qs("#igpuQsvCount").textContent = hw.qsv_encoders.length ? `${hw.qsv_encoders.length} QSV` : "N/A";
  } catch (e) {
    qs("#hwSubtitle").textContent = "Backend unavailable";
  }
}

async function pollDaemon() {
  try {
    const res = await fetch("/api/daemon/state");
    const d = await res.json();
    const el = qs("#daemonStatusText");
    if (!el) return;
    if (d.daemon_running) {
      el.textContent = d.active_game ? `Active: ${d.active_game}` : `Running (PID ${d.pid || "?"})`;
      el.style.color = "#22c55e";
    } else {
      el.textContent = "Stopped";
      el.style.color = "";
    }
  } catch (e) {}
}

qs("#btnDaemonStart").addEventListener("click", async () => {
  await fetch("/api/daemon/start", { method: "POST" });
  qs("#boostStatusMsg").textContent = "Auto-Game Daemon started silently.";
  setTimeout(pollDaemon, 800);
});

qs("#btnDaemonStop").addEventListener("click", async () => {
  await fetch("/api/daemon/stop", { method: "POST" });
  qs("#boostStatusMsg").textContent = "Auto-Game Daemon stopped.";
  setTimeout(pollDaemon, 800);
});

// Live Telemetry
function renderChart(history) {
  const w = 900, h = 200;
  if (!history || history.length < 2) return;
  const step = w / Math.max(history.length - 1, 1);

  const buildPath = (key) => {
    let d = "";
    history.forEach((pt, i) => {
      const x = (i * step).toFixed(1);
      const y = (h - (Math.max(0, Math.min(100, pt[key])) / 100) * (h - 10) - 5).toFixed(1);
      d += i === 0 ? `M ${x} ${y}` : ` L ${x} ${y}`;
    });
    return d;
  };

  const dgpuLine = buildPath("dgpu");
  const igpuLine = buildPath("igpu");
  qs("#dgpuLine").setAttribute("d", dgpuLine);
  qs("#igpuLine").setAttribute("d", igpuLine);
  qs("#dgpuArea").setAttribute("d", `${dgpuLine} L ${w} ${h} L 0 ${h} Z`);
  qs("#igpuArea").setAttribute("d", `${igpuLine} L ${w} ${h} L 0 ${h} Z`);
}

function renderEngineChips(container, engines) {
  const entries = Object.entries(engines || {});
  if (!entries.length) {
    container.innerHTML = `<span class="muted" style="font-size:0.78rem">Idle (no active engines)</span>`;
    return;
  }
  container.innerHTML = entries
    .sort((a, b) => b[1] - a[1])
    .map(([k, v]) => `<span class="chip">${esc(k)}: <strong>${v}%</strong></span>`)
    .join("");
}

async function pollTelemetry() {
  try {
    const res = await fetch("/api/telemetry");
    const data = await res.json();
    const s = data.latest;
    const d = s.dgpu;
    const g = s.igpu;

    qs("#liveTimestamp").textContent = s.time_str || "Live";
    qs("#balanceScore").textContent = `${s.balance_score}%`;

    qs("#dgpuUtil").textContent = `${Math.round(d.util_pct)}%`;
    qs("#dgpuBar").style.width = `${Math.min(100, d.util_pct)}%`;
    qs("#dgpuVram").textContent = `${Math.round(d.vram_used_mb)} / ${Math.round(d.vram_total_mb)} MiB`;
    const tStatus = d.thermal_status || "";
    const tColor = tStatus === "Hot" ? "#f87171" : tStatus === "Warm" ? "#fbbf24" : "#22c55e";
    qs("#dgpuTemp").innerHTML = `${d.temp_c} °C <span style="font-size:0.72rem;color:${tColor}">${esc(tStatus)}</span>`;
    qs("#dgpuPower").textContent = `${d.power_w} W`;
    if (s.system && qs("#sysRam")) {
      qs("#sysRam").textContent = `${s.system.ram_used_gb} / ${s.system.ram_total_gb} GB (${Math.round(s.system.ram_pct)}%)`;
    }
    renderEngineChips(qs("#dgpuEngines"), d.engines);

    qs("#igpuUtil").textContent = `${Math.round(g.util_pct)}%`;
    qs("#igpuBar").style.width = `${Math.min(100, g.util_pct)}%`;
    qs("#igpuSharedMem").textContent = `${g.shared_mem_mb.toFixed(0)} MB`;
    qs("#igpuDedMem").textContent = `${g.dedicated_mem_mb.toFixed(0)} MB`;
    qs("#igpuStatus").textContent = g.util_pct > 0 ? "Working" : "Standby";
    renderEngineChips(qs("#igpuEngines"), g.engines);

    renderChart(data.history);

    const tbody = qs("#procTableBody");
    if (!s.top_processes || !s.top_processes.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="muted center">All GPU engines are currently idle.</td></tr>`;
    } else {
      tbody.innerHTML = s.top_processes.map(p => `
        <tr>
          <td><strong>${esc(p.name)}</strong></td>
          <td class="muted">${p.pid}</td>
          <td><span class="badge ${p.gpu === "dGPU" ? "badge-dgpu" : "badge-igpu"}">${p.gpu}</span></td>
          <td class="muted">${esc(p.engines.join(", "))}</td>
          <td style="text-align:right"><strong>${p.util_pct}%</strong></td>
        </tr>
      `).join("");
    }
  } catch (e) {
    // ignore transient poll errors
  }
}

// Smart App Router
async function loadRouterApps() {
  try {
    const res = await fetch("/api/router/apps");
    const data = await res.json();
    routerApps = data.apps || [];
    renderRouterApps();
  } catch (e) {
    qs("#routerStatusMsg").textContent = "Failed to load apps";
  }
}

function renderRouterApps() {
  const filter = (qs("#appFilter").value || "").toLowerCase();
  const tbody = qs("#routerTableBody");
  const filtered = routerApps.filter(a =>
    a.name.toLowerCase().includes(filter) ||
    a.exe.toLowerCase().includes(filter) ||
    a.path.toLowerCase().includes(filter)
  );
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="4" class="muted center">No matching applications.</td></tr>`;
    return;
  }
  tbody.innerHTML = filtered.map(a => `
    <tr>
      <td>
        <strong>${esc(a.exe)}</strong>
        ${a.running ? `<span class="badge badge-auto" style="margin-left:6px">Running</span>` : ""}
      </td>
      <td class="path-cell" title="${esc(a.path)}">${esc(a.path)}</td>
      <td>${a.recommended_igpu ? `<span class="badge badge-hint">Best on iGPU</span>` : `<span class="muted">—</span>`}</td>
      <td style="text-align:right">
        <div class="seg-group">
          <button class="seg-btn ${a.pref === 0 ? "active-auto" : ""}" data-path="${esc(a.path)}" data-pref="0">Auto</button>
          <button class="seg-btn ${a.pref === 1 ? "active-igpu" : ""}" data-path="${esc(a.path)}" data-pref="1">iGPU</button>
          <button class="seg-btn ${a.pref === 2 ? "active-dgpu" : ""}" data-path="${esc(a.path)}" data-pref="2">dGPU</button>
        </div>
      </td>
    </tr>
  `).join("");

  qsa("#routerTableBody .seg-btn").forEach(btn => {
    btn.addEventListener("click", async () => {
      await setGpuPref(btn.dataset.path, parseInt(btn.dataset.pref, 10));
    });
  });
}

async function setGpuPref(path, pref) {
  const res = await fetch("/api/router/set", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, pref }),
  });
  const data = await res.json();
  if (data.ok) {
    const label = pref === 1 ? "iGPU (Intel UHD)" : pref === 2 ? "dGPU (RTX 4060)" : "Auto";
    qs("#routerStatusMsg").textContent = `Saved rule: ${label} (restart app to apply)`;
    loadRouterApps();
  } else {
    qs("#routerStatusMsg").textContent = `Error: ${data.message}`;
  }
}

qs("#appFilter").addEventListener("input", renderRouterApps);
qs("#btnRefreshApps").addEventListener("click", loadRouterApps);

qs("#btnAddManualExe").addEventListener("click", async () => {
  const path = qs("#manualExePath").value.trim();
  const pref = parseInt(qs("#manualExePref").value, 10);
  if (!path) return;
  await setGpuPref(path, pref);
  qs("#manualExePath").value = "";
});

qs("#btnEfficiencyPreset").addEventListener("click", async () => {
  qs("#routerStatusMsg").textContent = "Applying Free-dGPU preset...";
  const res = await fetch("/api/router/preset/efficiency", { method: "POST" });
  const data = await res.json();
  if (data.ok) {
    qs("#routerStatusMsg").textContent = `Routed ${data.count} light apps to Intel UHD iGPU (backup saved).`;
    loadRouterApps();
  }
});

qs("#btnRestorePrefs").addEventListener("click", async () => {
  const res = await fetch("/api/router/restore", { method: "POST" });
  const data = await res.json();
  if (data.ok) {
    qs("#routerStatusMsg").textContent = `Restored ${data.restored} GPU preferences from backup.`;
    loadRouterApps();
  } else {
    qs("#routerStatusMsg").textContent = data.message || "No backup found.";
  }
});

// Dual-GPU Encoder
async function pollEncoder() {
  try {
    const res = await fetch("/api/encoder/state");
    const st = await res.json();
    qs("#encWallTime").textContent = `${st.wall_time_s.toFixed(1)} s`;
    qs("#encSumTime").textContent = `${st.total_job_time_s.toFixed(1)} s`;
    qs("#encSpeedup").textContent = `${st.parallel_speedup.toFixed(2)}×`;
    qs("#encNvencDone").textContent = st.nvenc_completed;
    qs("#encQsvDone").textContent = st.qsv_completed;

    const tbody = qs("#encoderTableBody");
    if (!st.jobs || !st.jobs.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="muted center">Queue is empty. Add a video folder or click <strong>Run Dual-GPU Benchmark</strong> to test both GPUs live.</td></tr>`;
      return;
    }

    tbody.innerHTML = st.jobs.map(j => {
      const isNvenc = j.encoder && j.encoder.includes("nvenc");
      const isQsv = j.encoder && j.encoder.includes("qsv");
      const badgeClass = isNvenc ? "badge-dgpu" : isQsv ? "badge-igpu" : "badge-auto";
      const fillClass = isNvenc ? "dgpu-bg" : isQsv ? "igpu-bg" : "dgpu-bg";
      const gpuText = j.encoder ? `${isNvenc ? "RTX 4060" : "Intel UHD"} • ${j.encoder}` : "Waiting...";
      return `
        <tr>
          <td>
            <strong>${esc(j.filename)}</strong>
            ${j.error ? `<div class="job-err">${esc(j.error)}</div>` : ""}
          </td>
          <td><span class="badge ${badgeClass}">${esc(gpuText)}</span></td>
          <td>
            <div class="job-bar-wrap">
              <div class="job-bar"><div class="job-bar-fill ${fillClass}" style="width:${j.progress}%"></div></div>
              <span style="min-width:40px;font-size:0.8rem">${j.progress.toFixed(0)}%</span>
            </div>
          </td>
          <td class="muted">${j.speed || "—"} ${j.fps ? `(${j.fps} fps)` : ""}</td>
          <td class="muted">${j.size_in_mb} MB${j.size_out_mb ? ` → ${j.size_out_mb} MB` : ""}</td>
          <td class="muted">${j.elapsed_s ? `${j.elapsed_s}s` : "—"}</td>
        </tr>
      `;
    }).join("");
  } catch (e) {
    // ignore
  }
}

qs("#btnScanFolder").addEventListener("click", async () => {
  const folder = qs("#encFolder").value.trim();
  if (!folder) return;
  const res = await fetch("/api/encoder/add", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ folder }),
  });
  const data = await res.json();
  qs("#encoderStatusMsg").textContent = `Added ${data.added} video file(s) to queue.`;
  pollEncoder();
});

qs("#btnStartEncode").addEventListener("click", async () => {
  const mode = qs("#encMode").value;
  const codec = qs("#encCodec").value;
  const quality = parseInt(qs("#encQuality").value, 10) || 23;
  const res = await fetch("/api/encoder/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode, codec, quality }),
  });
  const data = await res.json();
  qs("#encoderStatusMsg").textContent = data.ok
    ? `Started encoding using: ${data.workers.join(" + ").toUpperCase()}`
    : (data.message || "Could not start encoder");
  pollEncoder();
});

qs("#btnRunBenchmark").addEventListener("click", async () => {
  qs("#encoderStatusMsg").textContent = "Generating 1080p60 test clip and launching parallel NVENC + QSV benchmark...";
  const res = await fetch("/api/encoder/benchmark", { method: "POST" });
  const data = await res.json();
  qs("#encoderStatusMsg").textContent = data.ok
    ? `Benchmark running on: ${data.workers.join(" + ").toUpperCase()} — switch to Live Monitor to watch both GPUs spike!`
    : (data.message || "Benchmark failed");
  pollEncoder();
});

qs("#btnClearJobs").addEventListener("click", async () => {
  await fetch("/api/encoder/clear", { method: "POST" });
  pollEncoder();
});

// Boot
loadHardware();
pollTelemetry();
pollBoost();
pollFrameGen();
setInterval(pollTelemetry, 2000);
setInterval(pollBoost, 5000);
setInterval(pollFrameGen, 1200);
setInterval(pollEncoder, 1200);
