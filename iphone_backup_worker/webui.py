"""Self-contained local Web UI for onboarding and managing iOS backup devices."""
# ruff: noqa: E501

from __future__ import annotations

_INDEX_HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>iPhone Backup Worker — Device Onboarding &amp; Status</title>
  <style>
    :root {
      color-scheme: dark;
      --bg: #0b1120;
      --surface: #111827;
      --surface-2: #1e293b;
      --border: rgba(148, 163, 184, 0.18);
      --text: #f1f5f9;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-hover: #0ea5e9;
      --ok: #22c55e;
      --warn: #f59e0b;
      --err: #ef4444;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: radial-gradient(ellipse at top, rgba(56, 189, 248, 0.12), var(--bg) 55%);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      line-height: 1.5;
      min-height: 100vh;
    }
    .wrap {
      max-width: 1040px;
      margin: 0 auto;
      padding: 1.5rem 1.25rem 3rem;
    }
    header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 1rem;
      margin-bottom: 1.5rem;
    }
    h1 { margin: 0; font-size: 1.5rem; font-weight: 700; letter-spacing: -0.02em; }
    h2 { margin: 0 0 0.85rem; font-size: 1.05rem; font-weight: 650; }
    h3 { margin: 0 0 0.5rem; font-size: 0.95rem; font-weight: 600; color: #cbd5e1; }
    .sub { color: var(--muted); font-size: 0.9rem; margin: 0.2rem 0 0; }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 1.25rem;
      margin-bottom: 1rem;
      box-shadow: 0 10px 30px rgba(0, 0, 0, 0.28);
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(310px, 1fr));
      gap: 1rem;
    }
    .row {
      display: flex;
      flex-wrap: wrap;
      gap: 0.6rem;
      align-items: center;
    }
    .field {
      display: flex;
      flex-direction: column;
      gap: 0.3rem;
      margin-bottom: 0.75rem;
      flex: 1 1 180px;
    }
    label {
      font-size: 0.82rem;
      color: var(--muted);
      font-weight: 500;
    }
    input, select {
      background: var(--surface-2);
      border: 1px solid var(--border);
      border-radius: 8px;
      color: var(--text);
      padding: 0.55rem 0.75rem;
      font-size: 0.92rem;
      width: 100%;
    }
    input:focus, select:focus {
      outline: 2px solid rgba(56, 189, 248, 0.45);
      border-color: var(--accent);
    }
    button {
      background: var(--accent);
      color: #082f49;
      border: none;
      border-radius: 8px;
      padding: 0.55rem 0.95rem;
      font-size: 0.88rem;
      font-weight: 650;
      cursor: pointer;
      transition: background 0.15s ease, opacity 0.15s ease;
    }
    button:hover:not(:disabled) { background: var(--accent-hover); }
    button:disabled { opacity: 0.5; cursor: not-allowed; }
    button.secondary {
      background: var(--surface-2);
      color: var(--text);
      border: 1px solid var(--border);
    }
    button.secondary:hover:not(:disabled) { background: #334155; }
    button.danger {
      background: rgba(239, 68, 68, 0.16);
      color: #fca5a5;
      border: 1px solid rgba(239, 68, 68, 0.35);
    }
    button.danger:hover:not(:disabled) { background: rgba(239, 68, 68, 0.28); }
    .pill {
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      padding: 0.2rem 0.6rem;
      border-radius: 999px;
      font-size: 0.78rem;
      font-weight: 600;
      background: rgba(148, 163, 184, 0.14);
      color: #cbd5e1;
      border: 1px solid var(--border);
    }
    .pill.ok {
      background: rgba(34, 197, 94, 0.14);
      color: #86efac;
      border-color: rgba(34, 197, 94, 0.35);
    }
    .pill.warn {
      background: rgba(245, 158, 11, 0.14);
      color: #fcd34d;
      border-color: rgba(245, 158, 11, 0.35);
    }
    .pill.err {
      background: rgba(239, 68, 68, 0.15);
      color: #fca5a5;
      border-color: rgba(239, 68, 68, 0.35);
    }
    .pill.info {
      background: rgba(56, 189, 248, 0.14);
      color: #7dd3fc;
      border-color: rgba(56, 189, 248, 0.35);
    }
    .banner {
      padding: 0.75rem 1rem;
      border-radius: 10px;
      font-size: 0.88rem;
      margin-bottom: 1rem;
      display: none;
    }
    .banner.show { display: block; }
    .banner.ok { background: rgba(34, 197, 94, 0.14); border: 1px solid rgba(34, 197, 94, 0.35); color: #bbf7d0; }
    .banner.err { background: rgba(239, 68, 68, 0.14); border: 1px solid rgba(239, 68, 68, 0.35); color: #fecaca; }
    .banner.info { background: rgba(56, 189, 248, 0.14); border: 1px solid rgba(56, 189, 248, 0.35); color: #bae6fd; }
    .device-card {
      background: var(--surface-2);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 0.9rem 1rem;
      margin-bottom: 0.75rem;
    }
    .device-top {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 0.5rem;
      margin-bottom: 0.5rem;
    }
    .mono {
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 0.82rem;
    }
    pre {
      background: #020617;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.8rem;
      overflow-x: auto;
      font-size: 0.8rem;
      margin: 0.4rem 0 0;
      color: #e2e8f0;
    }
    .usb-chip {
      display: inline-flex;
      align-items: center;
      gap: 0.4rem;
      padding: 0.35rem 0.7rem;
      border-radius: 8px;
      background: rgba(56, 189, 248, 0.12);
      border: 1px solid rgba(56, 189, 248, 0.35);
      color: #bae6fd;
      cursor: pointer;
      font-size: 0.82rem;
    }
    .usb-chip:hover { background: rgba(56, 189, 248, 0.24); }
    .hidden { display: none !important; }
    .hint { font-size: 0.82rem; color: var(--muted); margin: 0.25rem 0 0.75rem; }
    .job-progress { margin-top: 0.65rem; }
    .stage-steps {
      display: flex;
      flex-wrap: wrap;
      gap: 0.4rem;
      margin-top: 0.6rem;
    }
    .stage-step {
      font-size: 0.75rem;
      font-weight: 600;
      padding: 0.16rem 0.55rem;
      border-radius: 999px;
      border: 1px solid var(--border);
      color: var(--muted);
      background: rgba(148, 163, 184, 0.08);
    }
    .stage-step.done {
      color: #86efac;
      border-color: rgba(34, 197, 94, 0.35);
      background: rgba(34, 197, 94, 0.12);
    }
    .stage-step.active {
      color: #7dd3fc;
      border-color: rgba(56, 189, 248, 0.5);
      background: rgba(56, 189, 248, 0.16);
    }
    .progress-meta {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      gap: 0.75rem;
      font-size: 0.84rem;
      color: var(--text);
      margin: 0.6rem 0 0.35rem;
    }
    .progress-track {
      width: 100%;
      height: 10px;
      border-radius: 999px;
      background: var(--surface-2);
      border: 1px solid var(--border);
      overflow: hidden;
      position: relative;
    }
    .progress-fill {
      height: 100%;
      border-radius: 999px;
      background: linear-gradient(90deg, #0ea5e9, #38bdf8, #7dd3fc);
      transition: width 0.35s ease;
    }
    .progress-fill.indeterminate {
      width: 35%;
      position: absolute;
      animation: progress-indeterminate 1.4s ease-in-out infinite;
    }
    @keyframes progress-indeterminate {
      0% { left: -35%; }
      100% { left: 100%; }
    }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <h1>iPhone Backup Worker</h1>
        <p class="sub">Local Unraid onboarding &amp; encrypted iOS backup manager</p>
      </div>
      <div class="row">
        <span id="health-pill" class="pill">Checking health…</span>
        <span id="inhibit-pill" class="pill hidden">Sleep Inhibit</span>
        <button id="lock-btn" class="secondary hidden" type="button">Lock</button>
      </div>
    </header>

    <div id="toast" class="banner"></div>

    <section id="auth-card" class="card hidden">
      <h2>Unlock with Worker Auth Token</h2>
      <p class="hint">
        Paste your <code>WORKER_AUTH_TOKEN</code> (stored only in this browser tab's
        <code>sessionStorage</code> and sent as an <code>Authorization: Bearer</code> header).
      </p>
      <form id="auth-form" class="row">
        <input id="token-input" type="password" placeholder="Paste WORKER_AUTH_TOKEN…" autocomplete="off" required style="flex:1 1 280px;">
        <button type="submit">Unlock</button>
      </form>
    </section>

    <div id="app" class="hidden">
      <section class="card">
        <div class="row" style="justify-content:space-between;margin-bottom:0.5rem;">
          <h2 style="margin:0;">Worker Status</h2>
          <div class="row">
            <button id="refresh-btn" class="secondary" type="button">Refresh</button>
            <button id="cancel-btn" class="danger hidden" type="button">Cancel Active Job</button>
          </div>
        </div>
        <div id="job-status" class="hint" style="margin:0;">Loading…</div>
      </section>

      <section id="restic-card" class="card">
        <div class="row" style="justify-content:space-between;">
          <div>
            <h2 style="margin:0;">Restic Repository Passphrase (One-Time Setup)</h2>
            <p class="hint" style="margin:0.2rem 0 0;">
              Encrypts local point-in-time snapshots under <code>/mnt/user/backups/iphone/&lt;device&gt;/restic-repo</code>.
            </p>
          </div>
          <span id="restic-pill" class="pill">Checking…</span>
        </div>
        <form id="restic-form" class="row" style="margin-top:0.85rem;">
          <input id="restic-pw" type="password" placeholder="New restic passphrase" autocomplete="new-password" required style="flex:1 1 200px;">
          <input id="restic-pw-confirm" type="password" placeholder="Confirm passphrase" autocomplete="new-password" required style="flex:1 1 200px;">
          <button type="submit">Save Restic Password</button>
        </form>
      </section>

      <div class="grid">
        <section class="card">
          <h2>Step 1 — Pair New Device over USB</h2>
          <p class="hint">
            Plug the iPhone/iPad into Unraid via USB, unlock it, and tap <strong>Trust This Computer</strong>.
          </p>
          <div class="row" style="margin-bottom:0.75rem;">
            <button id="scan-usb-btn" class="secondary" type="button">Scan USB Devices</button>
            <span id="usb-scan-status" class="hint" style="margin:0;"></span>
          </div>
          <div id="usb-list" class="row" style="margin-bottom:0.75rem;"></div>
          <form id="pair-form">
            <div class="field">
              <label for="pair-name">Device Name (letters, numbers, dashes)</label>
              <input id="pair-name" type="text" placeholder="willy-iphone" pattern="[A-Za-z0-9][A-Za-z0-9._-]{0,63}" required>
            </div>
            <div class="field">
              <label for="pair-ip">Static LAN IP on Pikachu (optional now, recommended)</label>
              <input id="pair-ip" type="text" placeholder="192.168.1.50">
            </div>
            <div class="field">
              <label for="pair-udid">UDID (leave blank to auto-detect single USB device)</label>
              <input id="pair-udid" type="text" class="mono" placeholder="Auto-detected on pair">
            </div>
            <button id="pair-submit" type="submit">Pair &amp; Enable Wi-Fi Sync</button>
          </form>
        </section>

        <section class="card">
          <h2>Step 2 — Enable Encrypted Backups</h2>
          <p class="hint">
            Saves <code>0600 /config/secrets/&lt;device&gt;.pass</code> and turns on iOS backup encryption over USB.
            Keep a copy in your password manager.
          </p>
          <form id="enc-form">
            <div class="field">
              <label for="enc-device">Paired Device</label>
              <select id="enc-device" required></select>
            </div>
            <div class="field">
              <label for="enc-pw">iOS Backup Encryption Password</label>
              <input id="enc-pw" type="password" autocomplete="new-password" placeholder="Choose or enter existing device backup password" required>
            </div>
            <div class="field">
              <label for="enc-pw-confirm">Confirm Password</label>
              <input id="enc-pw-confirm" type="password" autocomplete="new-password" placeholder="Confirm password" required>
            </div>
            <button id="enc-submit" type="submit">Save Password &amp; Enable Encryption</button>
          </form>
        </section>
      </div>

      <section class="card">
        <h2>Step 3 — Configured Devices &amp; Backups</h2>
        <div id="devices-list"><p class="hint">No devices paired yet.</p></div>
      </section>

      <section class="card">
        <h2>Homelab Config Snippets (Copy-Paste)</h2>
        <p class="hint">Use these after pairing to register your devices on <code>kir-pi-primary</code>, <code>kir-pi-secondary</code>, and <code>kir-router</code>.</p>
        <h3>Pi Coordinator (<code>sudo rpi-set-iphone-backup</code>)</h3>
        <pre id="snippet-pis" class="mono"># Pair a device with a static IP above to generate DEVICES=...</pre>
        <h3 style="margin-top:0.9rem;">OpenWrt Static Leases (<code>openwrt/hosts/kir-router/dhcp.nix</code>)</h3>
        <pre id="snippet-dhcp" class="mono"># Pair a device with a static IP above to generate dhcp.nix snippets</pre>
      </section>
    </div>
  </div>

  <script>
    (function () {
      const TOKEN_KEY = "iphone_backup_worker_token";
      let token = sessionStorage.getItem(TOKEN_KEY) || "";
      let authRequired = true;
      let pollTimer = null;
      let lastDevicesData = null;
      let lastBusy = null;
      let devicesInFlight = false;

      const $ = (id) => document.getElementById(id);

      function showToast(msg, kind = "info") {
        const el = $("toast");
        el.textContent = msg;
        el.className = "banner show " + kind;
      }

      function clearToast() {
        $("toast").className = "banner";
      }

      function fmtBytes(n) {
        if (!n || n <= 0) return "0 B";
        const units = ["B", "KB", "MB", "GB", "TB"];
        let i = 0;
        let v = n;
        while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
        return v.toFixed(i === 0 ? 0 : 1) + " " + units[i];
      }

      function fmtDuration(sec) {
        const s = Math.max(0, Math.floor(sec || 0));
        const h = Math.floor(s / 3600);
        const m = Math.floor((s % 3600) / 60);
        const rem = s % 60;
        if (h > 0) return h + "h " + String(m).padStart(2, "0") + "m " + String(rem).padStart(2, "0") + "s";
        if (m > 0) return m + "m " + String(rem).padStart(2, "0") + "s";
        return rem + "s";
      }

      async function api(method, path, body) {
        const headers = {};
        if (token) headers["Authorization"] = "Bearer " + token;
        const opts = {
          method,
          headers,
          cache: "no-store",
        };
        if (body !== undefined) {
          opts.headers["Content-Type"] = "application/json";
          opts.body = JSON.stringify(body);
        }
        const res = await fetch(path, opts);
        let data = {};
        try { data = await res.json(); } catch (_) {}
        if (res.status === 401) {
          lockUI("Token rejected (401). Please unlock again.");
          throw new Error("Unauthorized");
        }
        if (!res.ok) {
          throw new Error(data.message || data.error || ("HTTP " + res.status));
        }
        return data;
      }

      function lockUI(msg) {
        authRequired = true;
        token = "";
        lastDevicesData = null;
        lastBusy = null;
        sessionStorage.removeItem(TOKEN_KEY);
        if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
        $("app").classList.add("hidden");
        $("lock-btn").classList.add("hidden");
        $("auth-card").classList.remove("hidden");
        $("token-input").value = "";
        if (msg) showToast(msg, "err");
      }

      async function checkHealth() {
        try {
          const res = await fetch("/health", { cache: "no-store" });
          if (res.ok) {
            $("health-pill").textContent = "Worker Online";
            $("health-pill").className = "pill ok";
            return;
          }
        } catch (_) {}
        $("health-pill").textContent = "Worker Unreachable";
        $("health-pill").className = "pill err";
      }

      function renderStatus(st) {
        const inhibit = $("inhibit-pill");
        inhibit.classList.remove("hidden");
        if (st.inhibit_active) {
          inhibit.textContent = "Sleep Inhibit Active";
          inhibit.className = "pill warn";
        } else {
          inhibit.textContent = "Sleep Inhibit Idle";
          inhibit.className = "pill";
        }

        const cancelBtn = $("cancel-btn");
        const box = $("job-status");
        if (st.busy && st.current_job) {
          cancelBtn.classList.remove("hidden");
          const j = st.current_job;
          const elapsed = (typeof j.duration_seconds === "number" && j.duration_seconds > 0)
            ? j.duration_seconds
            : Math.max(0, Math.floor((Date.now() - Date.parse(j.started_at || "")) / 1000) || 0);
          const stageOrder = j.stage === "tunnel"
            ? ["tunnel", "backup", "export", "restic", "cleanup"]
            : ["backup", "export", "restic", "cleanup"];
          const stageLabels = {
            tunnel: "Tunnel",
            backup: "iOS Backup",
            export: "iMessage Export",
            restic: "Restic",
            cleanup: "Cleanup",
          };
          const activeIdx = stageOrder.indexOf(j.stage);
          const stepsHtml = stageOrder.map((key, idx) => {
            let cls = "stage-step";
            if (activeIdx >= 0 && idx < activeIdx) cls += " done";
            else if (idx === activeIdx) cls += " active";
            return '<span class="' + cls + '">' + escapeHtml(stageLabels[key] || key) + '</span>';
          }).join("");
          const hasPct = typeof j.progress_percent === "number" && !Number.isNaN(j.progress_percent);
          const pct = hasPct ? Math.max(0, Math.min(100, j.progress_percent)) : null;
          const pctLabel = hasPct ? pct.toFixed(pct % 1 === 0 ? 0 : 1) + "%" : "Working…";
          const detailText = j.progress_detail || ("Stage: " + (j.stage || "running"));
          const fillHtml = hasPct
            ? '<div class="progress-fill" style="width:' + pct + '%"></div>'
            : '<div class="progress-fill indeterminate"></div>';
          box.innerHTML =
            '<div><span class="pill info">Running</span> ' +
            '<strong>' + escapeHtml(j.device) + '</strong> — elapsed <code>' +
            escapeHtml(fmtDuration(elapsed)) + '</code></div>' +
            '<div class="job-progress">' +
            '<div class="stage-steps">' + stepsHtml + '</div>' +
            '<div class="progress-meta"><span>' + escapeHtml(detailText) + '</span>' +
            '<span class="mono">' + escapeHtml(pctLabel) + '</span></div>' +
            '<div class="progress-track">' + fillHtml + '</div>' +
            '<div class="hint" style="margin:0.35rem 0 0;">Started ' +
            escapeHtml(j.started_at || "") + '</div></div>';
        } else if (st.busy) {
          cancelBtn.classList.add("hidden");
          box.innerHTML =
            '<div><span class="pill info">Busy</span> Onboarding action in progress…</div>' +
            '<div class="job-progress"><div class="progress-track">' +
            '<div class="progress-fill indeterminate"></div></div></div>';
        } else {
          cancelBtn.classList.add("hidden");
          if (st.last_job) {
            const j = st.last_job;
            const cls = j.status === "succeeded" ? "ok" : (j.status === "cancelled" ? "warn" : "err");
            const extra = j.status === "succeeded"
              ? fmtBytes(j.backup_bytes) + " in " + j.duration_seconds + "s"
              : (j.error_code || "error") + (j.error_message ? ": " + j.error_message : "");
            box.innerHTML =
              '<span class="pill">Idle</span> Last job: <span class="pill ' + cls + '">' +
              escapeHtml(j.status) + '</span> <strong>' + escapeHtml(j.device) +
              '</strong> — ' + escapeHtml(extra) + ' (finished ' + escapeHtml(j.finished_at || "") + ')';
          } else {
            box.innerHTML = '<span class="pill ok">Idle</span> Ready for onboarding or backups.';
          }
        }
      }

      function escapeHtml(s) {
        return String(s == null ? "" : s)
          .replace(/&/g, "&amp;").replace(/</g, "&lt;")
          .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
      }

      function renderDevices(data, busy) {
        const rp = $("restic-pill");
        if (data.restic_password_configured) {
          rp.textContent = "Configured";
          rp.className = "pill ok";
          $("restic-form").classList.add("hidden");
        } else {
          rp.textContent = "Not Set";
          rp.className = "pill warn";
          $("restic-form").classList.remove("hidden");
        }

        const sel = $("enc-device");
        const prev = sel.value;
        sel.innerHTML = "";
        if (!data.devices.length) {
          const opt = document.createElement("option");
          opt.value = "";
          opt.textContent = "Pair a device in Step 1 first";
          sel.appendChild(opt);
          $("enc-submit").disabled = true;
        } else {
          $("enc-submit").disabled = busy;
          for (const d of data.devices) {
            const opt = document.createElement("option");
            opt.value = d.name;
            opt.textContent = d.name + (d.has_backup_password ? " (password saved)" : " (needs password)");
            sel.appendChild(opt);
          }
          if (prev && data.devices.some((d) => d.name === prev)) sel.value = prev;
        }

        const list = $("devices-list");
        if (!data.devices.length) {
          list.innerHTML = '<p class="hint">No devices paired yet. Plug a device in via USB and use Step 1 above.</p>';
        } else {
          list.innerHTML = "";
          for (const d of data.devices) {
            const card = document.createElement("div");
            card.className = "device-card";
            const ready = d.has_backup_password && data.restic_password_configured;
            card.innerHTML = `
              <div class="device-top">
                <div>
                  <strong>${escapeHtml(d.name)}</strong>
                  <span class="mono" style="color:var(--muted);margin-left:0.5rem;">${escapeHtml(d.udid)}</span>
                </div>
                <div class="row">
                  <span class="pill ${d.has_backup_password ? "ok" : "warn"}">${d.has_backup_password ? "Backup Pass ✓" : "Needs Encryption"}</span>
                  <span class="pill ${d.has_latest_backup ? "ok" : ""}">${d.has_latest_backup ? "Backup: " + fmtBytes(d.latest_bytes) : "No Backup Yet"}</span>
                  <span class="pill ${d.has_imessage_archive ? "ok" : ""}">${d.has_imessage_archive ? "iMessage HTML ✓" : "No HTML Yet"}</span>
                  <span class="pill ${d.has_restic_repo ? "ok" : ""}">${d.has_restic_repo ? "Restic ✓" : "No Restic Yet"}</span>
                </div>
              </div>
              <div class="row" style="justify-content:space-between;">
                <div class="row">
                  <input type="text" class="ip-edit" value="${escapeHtml(d.ip || "")}" placeholder="Static IP (e.g. 192.168.1.50)" style="width:180px;">
                  <button type="button" class="secondary save-ip-btn">Save IP</button>
                </div>
                <div class="row">
                  <button type="button" class="usb-btn" ${busy || !ready ? "disabled" : ""}>USB Backup</button>
                  <button type="button" class="secondary wifi-btn" ${busy || !ready ? "disabled" : ""}>Wi-Fi Backup</button>
                  <button type="button" class="secondary export-btn" ${busy || !d.has_latest_backup || !d.has_backup_password ? "disabled" : ""}>Export HTML</button>
                  <button type="button" class="danger del-btn" ${busy ? "disabled" : ""}>Remove</button>
                </div>
              </div>
            `;
            card.querySelector(".save-ip-btn").onclick = async () => {
              const newIp = card.querySelector(".ip-edit").value.trim();
              try {
                await api("POST", "/api/devices/update-ip", { name: d.name, ip: newIp });
                showToast("Updated IP for " + d.name, "ok");
                await refreshAll();
              } catch (e) { showToast(e.message, "err"); }
            };
            card.querySelector(".usb-btn").onclick = async () => {
              try {
                const res = await api("POST", "/backup", { device: d.name, usb_mode: true });
                showToast("Started USB backup (" + res.job_id + "). Unlock iPhone if prompted.", "info");
                await refreshAll();
              } catch (e) { showToast(e.message, "err"); }
            };
            card.querySelector(".wifi-btn").onclick = async () => {
              try {
                const res = await api("POST", "/backup", { device: d.name, usb_mode: false });
                showToast("Started Wi-Fi backup (" + res.job_id + "). Enter passcode on iPhone when prompted.", "info");
                await refreshAll();
              } catch (e) { showToast(e.message, "err"); }
            };
            card.querySelector(".export-btn").onclick = async () => {
              try {
                const res = await api("POST", "/backup", { device: d.name, export_only: true, with_restic: false });
                showToast("Started iMessage HTML export (" + res.job_id + ").", "info");
                await refreshAll();
              } catch (e) { showToast(e.message, "err"); }
            };
            card.querySelector(".del-btn").onclick = async () => {
              if (!confirm("Remove '" + d.name + "' from devices.json? (Backup files on disk are kept.)")) return;
              try {
                await api("DELETE", "/api/devices/" + encodeURIComponent(d.name));
                showToast("Removed " + d.name + " from registry.", "ok");
                await refreshAll();
              } catch (e) { showToast(e.message, "err"); }
            };
            list.appendChild(card);
          }
        }

        const withIp = data.devices.filter((d) => d.ip);
        if (!withIp.length) {
          $("snippet-pis").textContent = "# Pair a device with a static IP above to generate DEVICES=...";
          $("snippet-dhcp").textContent = "# Pair a device with a static IP above to generate dhcp.nix snippets";
        } else {
          const devStr = withIp.map((d) => d.name + "=" + d.ip).join(",");
          $("snippet-pis").textContent = 'DEVICES="' + devStr + '"\n# Run on both 192.168.1.12 and 192.168.1.11:\nsudo rpi-set-iphone-backup "' + devStr + '"';
          $("snippet-dhcp").textContent = withIp.map((d) => {
            const macVar = "MAC_" + d.name.toUpperCase().replace(/[^A-Z0-9]+/g, "_");
            return '  (uci.mkHost {\n    name = "' + d.name + '";\n    dns = 1;\n    mac = "@' + macVar + '@";\n    ip = "' + d.ip + '";\n  })';
          }).join("\n");
        }
      }

      async function refreshDevices() {
        if ((authRequired && !token) || devicesInFlight) return;
        devicesInFlight = true;
        try {
          const devs = await api("GET", "/api/devices");
          lastDevicesData = devs;
          renderDevices(devs, Boolean(lastBusy));
        } catch (_) {
        } finally {
          devicesInFlight = false;
        }
      }

      async function pollStatus() {
        if (authRequired && !token) return;
        try {
          const st = await api("GET", "/status");
          const wasBusy = lastBusy;
          lastBusy = Boolean(st.busy);
          renderStatus(st);
          if (lastDevicesData && wasBusy !== lastBusy) {
            renderDevices(lastDevicesData, lastBusy);
          }
          if (wasBusy === true && !lastBusy) {
            refreshDevices();
          }
          if (pollTimer) clearTimeout(pollTimer);
          pollTimer = setTimeout(pollStatus, lastBusy ? 2000 : 10000);
        } catch (_) {}
      }

      async function refreshAll() {
        if (authRequired && !token) return;
        refreshDevices();
        await pollStatus();
      }

      $("auth-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        clearToast();
        token = $("token-input").value.trim();
        if (!token) return;
        try {
          await api("GET", "/status");
          sessionStorage.setItem(TOKEN_KEY, token);
          $("auth-card").classList.add("hidden");
          $("app").classList.remove("hidden");
          $("lock-btn").classList.remove("hidden");
          await refreshAll();
        } catch (_) {}
      });

      $("lock-btn").addEventListener("click", () => lockUI("Locked. Token cleared from browser session."));
      $("refresh-btn").addEventListener("click", () => refreshAll());

      $("cancel-btn").addEventListener("click", async () => {
        try {
          await api("POST", "/cancel");
          showToast("Cancellation requested.", "info");
          await refreshAll();
        } catch (e) { showToast(e.message, "err"); }
      });

      $("restic-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const pw = $("restic-pw").value;
        const cf = $("restic-pw-confirm").value;
        if (pw !== cf) { showToast("Restic passwords do not match.", "err"); return; }
        try {
          await api("POST", "/api/restic-password", { password: pw });
          $("restic-pw").value = "";
          $("restic-pw-confirm").value = "";
          showToast("Saved /config/secrets/restic.pass (0600).", "ok");
          await refreshAll();
        } catch (e) { showToast(e.message, "err"); }
      });

      $("scan-usb-btn").addEventListener("click", async () => {
        $("usb-scan-status").textContent = "Scanning USB…";
        $("usb-list").innerHTML = "";
        try {
          const res = await api("GET", "/api/usb-devices");
          const devs = res.devices || [];
          $("usb-scan-status").textContent = devs.length ? ("Found " + devs.length + " device(s) — click to fill UDID:") : "No USB iOS devices found. Check cable & unlock phone.";
          for (const d of devs) {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "usb-chip mono";
            btn.textContent = (d.device_name ? d.device_name + " · " : "") + d.udid + " (" + d.connection_type + ")";
            btn.onclick = () => { $("pair-udid").value = d.udid; };
            $("usb-list").appendChild(btn);
          }
        } catch (e) {
          $("usb-scan-status").textContent = "";
          showToast(e.message, "err");
        }
      });

      $("pair-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const name = $("pair-name").value.trim();
        const ip = $("pair-ip").value.trim();
        const udid = $("pair-udid").value.trim();
        $("pair-submit").disabled = true;
        showToast("Pairing '" + name + "' over USB… Unlock the phone and tap Trust if prompted.", "info");
        try {
          const res = await api("POST", "/api/pair", { name, ip: ip || null, udid: udid || null });
          showToast("Paired '" + res.device.name + "' (UDID " + res.device.udid + ") and enabled Wi-Fi sync!", "ok");
          $("pair-name").value = "";
          $("pair-ip").value = "";
          $("pair-udid").value = "";
          await refreshAll();
          $("enc-device").value = res.device.name;
        } catch (e) {
          showToast(e.message, "err");
        } finally {
          $("pair-submit").disabled = false;
        }
      });

      $("enc-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const name = $("enc-device").value;
        const pw = $("enc-pw").value;
        const cf = $("enc-pw-confirm").value;
        if (!name) { showToast("Select a paired device first.", "err"); return; }
        if (pw !== cf) { showToast("Backup encryption passwords do not match.", "err"); return; }
        $("enc-submit").disabled = true;
        showToast("Enabling encrypted backups on '" + name + "' over USB… Unlock phone if prompted.", "info");
        try {
          const res = await api("POST", "/api/enable-encryption", { name, password: pw });
          $("enc-pw").value = "";
          $("enc-pw-confirm").value = "";
          const msg = res.newly_enabled
            ? "Enabled encrypted backups on '" + name + "' and saved 0600 secret."
            : "Encrypted backups were already enabled on '" + name + "'; password verified/saved.";
          showToast(msg, "ok");
          await refreshAll();
        } catch (e) {
          showToast(e.message, "err");
        } finally {
          $("enc-submit").disabled = false;
        }
      });

      checkHealth();
      setInterval(checkHealth, 15000);
      fetch("/api/auth-info", { cache: "no-store" })
        .then((res) => (res.ok ? res.json() : { auth_required: true }))
        .catch(() => ({ auth_required: true }))
        .then((info) => {
          authRequired = info.auth_required !== false;
          if (!authRequired) {
            $("auth-card").classList.add("hidden");
            $("lock-btn").classList.add("hidden");
            $("app").classList.remove("hidden");
            refreshAll();
          } else if (token) {
            api("GET", "/status")
              .then(() => {
                $("auth-card").classList.add("hidden");
                $("app").classList.remove("hidden");
                $("lock-btn").classList.remove("hidden");
                refreshAll();
              })
              .catch(() => {
                $("auth-card").classList.remove("hidden");
              });
          } else {
            $("auth-card").classList.remove("hidden");
          }
        });
    })();
  </script>
</body>
</html>
"""


def render_index_html() -> str:
    """Return the self-contained local Web UI HTML."""
    return _INDEX_HTML
