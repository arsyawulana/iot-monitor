(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const S = {
    device: null, cfg: null, snap: null, snapAt: 0, readings: new Map(), // id -> reading (dedup berdasar id)
    lastId: 0, range: 600000, srvOk: false, events: [],
  };
  const LABEL = {
    suhu_tinggi: "Suhu terlalu tinggi", suhu_rendah: "Suhu terlalu rendah",
    kelembapan_tinggi: "Kelembapan terlalu tinggi", kelembapan_rendah: "Kelembapan terlalu rendah",
  };
  const ST = {
    online: ["●", "Online"], delayed: ["◐", "Tertunda (data lambat)"], offline: ["○", "Offline"],
  };

  const store = {
    get: (k) => { try { return sessionStorage.getItem(k); } catch { return null; } },
    set: (k, v) => { try { sessionStorage.setItem(k, v); } catch { /* abaikan */ } },
  };
  const pad2 = (n) => String(n).padStart(2, "0");
  const fmtTime = (ms) => { const d = new Date(ms); return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`; };
  const api = async (path, opt) => {
    const r = await fetch(path, opt);
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign(new Error(body.error || r.statusText), { body, status: r.status });
    return body;
  };

  // ---------- status ----------
  function currentAge() {            // umur data = umur saat snapshot + waktu lokal berlalu (tak bergantung jam klien vs server)
    if (!S.snap || S.snap.age_s == null) return null;
    return S.snap.age_s + (performance.now() - S.snapAt) / 1000;
  }
  function currentStatus() {
    const age = currentAge();
    if (age == null || !S.cfg) return "offline";
    if (age <= S.cfg.delayed_after_s) return "online";
    if (age <= S.cfg.offline_after_s) return "delayed";
    return "offline";
  }
  function setChip(chip, text, cls, icon) {
    chip.className = "chip " + cls;
    chip.querySelector("i").textContent = icon;
    chip.querySelector("b").textContent = text;
  }
  function renderStatus() {
    const st = currentStatus(), age = currentAge();
    const hasData = !!(S.snap && S.snap.latest);
    if (!hasData) setChip($("devChip"), "Menunggu data", "st-offline", "○");
    else setChip($("devChip"), "Perangkat: " + ST[st][1], "st-" + st, ST[st][0]);
    setChip($("srvChip"), S.srvOk ? "Server: terhubung" : "Server: terputus, menyambung ulang…",
      S.srvOk ? "st-online" : "st-bad", S.srvOk ? "●" : "✕");
    $("valAge").textContent = age == null ? "–" : age < 1 ? "baru saja" : `${Math.round(age)} detik lalu`;
    const stale = hasData && st !== "online";
    $("cardT").classList.toggle("stale", stale);
    $("cardH").classList.toggle("stale", stale);
    const b = $("banner");
    if (!S.srvOk && hasData) {
      b.hidden = false; b.className = "banner warn";
      b.textContent = "Koneksi ke server terputus. Nilai yang tampil mungkin sudah usang; data akan dilengkapi otomatis saat tersambung kembali.";
    } else if (hasData && st !== "online") {
      b.hidden = false; b.className = st === "offline" ? "banner" : "banner warn";
      b.textContent = st === "offline"
        ? "Perangkat OFFLINE: tidak ada data baru. Nilai di bawah adalah pembacaan terakhir, bukan kondisi saat ini."
        : "Data perangkat TERTUNDA: pembaruan lebih lambat dari biasanya.";
    } else { b.hidden = true; }
  }

  function renderLatest() {
    const l = S.snap && S.snap.latest, cfg = S.cfg;
    $("valT").textContent = l ? l.temperature_c.toFixed(1) : "–";
    $("valH").textContent = l ? l.humidity_pct.toFixed(1) : "–";
    if (cfg) {
      $("rngT").textContent = `Ambang: ${cfg.temp_min}–${cfg.temp_max} °C`;
      $("rngH").textContent = `Ambang: ${cfg.hum_min}–${cfg.hum_max} %`;
    }
    const al = (l && l.alerts) || [];
    const tA = al.filter((a) => a.startsWith("suhu")), hA = al.filter((a) => a.startsWith("kelembapan"));
    $("flagT").textContent = tA.length ? "⚠ " + LABEL[tA[0]] : "";
    $("flagH").textContent = hA.length ? "⚠ " + LABEL[hA[0]] : "";
    $("cardT").classList.toggle("alert", tA.length > 0);
    $("cardH").classList.toggle("alert", hA.length > 0);
    $("metaTs").textContent = l ? fmtTime(l.ts_ms) : "–";
    $("metaRssi").textContent = l && l.rssi_dbm != null ? l.rssi_dbm + " dBm" : "–";
    $("metaCmd").textContent = S.snap ? S.snap.pending_commands.length : 0;
  }

  // ---------- data ----------
  function sorted() {
    return [...S.readings.values()].sort((a, b) => a.ts_ms - b.ts_ms || a.id - b.id);
  }
  function addReading(r) {
    if (r.device_id !== S.device || S.readings.has(r.id)) return false;   // anti-duplikasi
    S.readings.set(r.id, r);
    if (r.id > S.lastId) S.lastId = r.id;
    return true;
  }
  function trim() {
    const cutoff = Date.now() - S.range - 60000;
    for (const [id, r] of S.readings) if (r.ts_ms < cutoff) S.readings.delete(id);
  }
  async function loadHistory() {
    S.readings.clear(); S.lastId = 0;
    const d = await api(`/api/readings?device_id=${encodeURIComponent(S.device)}&since_ms=${Date.now() - S.range}&limit=1000`);
    d.readings.forEach(addReading);
    renderHistory(); drawCharts();
  }
  async function backfill() {      // setelah SSE tersambung kembali: ambil yang terlewat
    if (!S.device) return;
    const d = await api(`/api/readings?device_id=${encodeURIComponent(S.device)}&after_id=${S.lastId}&limit=1000`);
    let n = 0; d.readings.forEach((r) => { if (addReading(r)) n++; });
    if (n) { renderHistory(); drawCharts(); }
  }
  async function loadState() {
    const st = await api("/api/state");
    S.cfg = st.config;
    const sel = $("deviceSelect"), ids = st.devices.map((d) => d.device_id);
    sel.replaceChildren(...ids.map((id) => Object.assign(document.createElement("option"), { value: id, textContent: id })));
    if (!S.device || !ids.includes(S.device)) S.device = ids[0] || null;
    if (S.device) sel.value = S.device;
    const d = st.devices.find((x) => x.device_id === S.device);
    if (d) setSnap(d);
    fillConfigForm();
    renderLatest(); renderStatus();
  }
  function setSnap(snap) { S.snap = snap; S.snapAt = performance.now(); }

  // ---------- riwayat & log ----------
  function renderHistory() {
    const only = $("onlyAlerts").checked;
    const rows = sorted().reverse().filter((r) => !only || r.alerts.length).slice(0, 200);
    const body = $("histBody");
    body.replaceChildren(...rows.map((r) => {
      const tr = document.createElement("tr");
      const cells = [fmtTime(r.ts_ms), r.temperature_c.toFixed(1), r.humidity_pct.toFixed(1), r.seq,
        r.alerts.length ? "⚠ " + r.alerts.map((a) => LABEL[a]).join(", ") : "Normal"];
      cells.forEach((c, i) => {
        const td = document.createElement("td"); td.textContent = c;
        if (r.alerts.length && i === 4) td.className = "warn";
        tr.appendChild(td);
      });
      return tr;
    }));
    $("histInfo").textContent = `${rows.length} baris ditampilkan dari ${S.readings.size} pembacaan dalam rentang.`;
  }
  function renderLog() {
    $("logList").replaceChildren(...S.events.slice(0, 60).map((e) => {
      const li = document.createElement("li");
      const t = document.createElement("time"); t.textContent = fmtTime(e.ts_ms);
      const m = document.createElement("span"); m.textContent = e.message;
      if (e.level === "warn") m.className = "lv-warn";
      li.append(t, m); return li;
    }));
  }
  async function loadEvents() { S.events = (await api("/api/events?limit=60")).events; renderLog(); }

  // ---------- grafik (canvas) ----------
  function css(v) { return getComputedStyle(document.documentElement).getPropertyValue(v).trim(); }
  function drawChart(canvas, key, lo, hi, color, unit) {
    const dpr = window.devicePixelRatio || 1, w = canvas.clientWidth, h = 170;
    canvas.width = w * dpr; canvas.height = h * dpr;
    const g = canvas.getContext("2d"); g.scale(dpr, dpr); g.clearRect(0, 0, w, h);
    const m = { l: 40, r: 10, t: 8, b: 22 }, pw = w - m.l - m.r, ph = h - m.t - m.b;
    const pts = sorted().filter((r) => r.ts_ms >= Date.now() - S.range);
    const muted = css("--muted"), line = css("--line"), bad = css("--bad");
    g.font = "11px system-ui"; g.fillStyle = muted; g.strokeStyle = line;
    if (!pts.length) { g.fillText("Belum ada data dalam rentang ini", m.l + 8, h / 2); return; }
    const vals = pts.map((p) => p[key]).concat([lo, hi]);
    let vmin = Math.min(...vals), vmax = Math.max(...vals); const pad = (vmax - vmin) * 0.1 || 1;
    vmin -= pad; vmax += pad;
    const t1 = Date.now(), t0 = t1 - S.range;
    const X = (t) => m.l + ((t - t0) / (t1 - t0)) * pw, Y = (v) => m.t + (1 - (v - vmin) / (vmax - vmin)) * ph;
    for (let i = 0; i <= 4; i++) {         // grid + label sumbu Y
      const v = vmin + ((vmax - vmin) * i) / 4, y = Y(v);
      g.beginPath(); g.moveTo(m.l, y); g.lineTo(w - m.r, y); g.stroke();
      g.fillText(v.toFixed(0), 4, y + 4);
    }
    for (let i = 0; i <= 4; i++) {         // label sumbu X
      const t = t0 + ((t1 - t0) * i) / 4;
      const lab = fmtTime(t).slice(0, S.range <= 120000 ? 8 : 5), tw = g.measureText(lab).width;
      g.fillText(lab, Math.min(Math.max(X(t) - tw / 2, m.l - 10), w - tw - 2), h - 6);
    }
    g.setLineDash([5, 4]); g.strokeStyle = bad; g.lineWidth = 1;     // ambang
    [lo, hi].forEach((v) => { g.beginPath(); g.moveTo(m.l, Y(v)); g.lineTo(w - m.r, Y(v)); g.stroke(); });
    g.setLineDash([]); g.strokeStyle = color; g.lineWidth = 2; g.beginPath();
    pts.forEach((p, i) => { const x = X(p.ts_ms), y = Y(p[key]); i ? g.lineTo(x, y) : g.moveTo(x, y); });
    g.stroke();
    pts.forEach((p) => {                   // titik di luar ambang: merah + cincin (tidak hanya warna)
      if (p[key] > hi || p[key] < lo) {
        g.fillStyle = bad; g.beginPath(); g.arc(X(p.ts_ms), Y(p[key]), 3, 0, 7); g.fill();
        g.strokeStyle = bad; g.beginPath(); g.arc(X(p.ts_ms), Y(p[key]), 6, 0, 7); g.stroke();
      }
    });
    const last = pts[pts.length - 1];
    g.fillStyle = color; g.beginPath(); g.arc(X(last.ts_ms), Y(last[key]), 4, 0, 7); g.fill();
    canvas.setAttribute("aria-label", `Grafik ${unit}; nilai terakhir ${last[key].toFixed(1)}`);
  }
  function drawCharts() {
    if (!S.cfg) return;
    drawChart($("chartT"), "temperature_c", S.cfg.temp_min, S.cfg.temp_max, css("--series"), "suhu");
    drawChart($("chartH"), "humidity_pct", S.cfg.hum_min, S.cfg.hum_max, css("--series2"), "kelembapan");
  }

  // ---------- pengaturan ----------
  function fillConfigForm() {
    if (!S.cfg || document.activeElement?.form === $("cfgForm")) return;
    for (const [k, v] of Object.entries(S.cfg)) { const el = $("cfgForm").elements[k]; if (el) el.value = v; }
  }
  function msg(id, text, ok) { const e = $(id); e.textContent = text; e.className = "msg " + (ok ? "ok" : "err"); }
  function authHeaders() { return { "Content-Type": "application/json", "X-Admin-Token": $("adminToken").value }; }
  function errText(e) {
    if (e.status === 401) return "Token operator salah atau kosong.";
    return (e.body && e.body.errors ? e.body.errors.join("; ") : e.message);
  }
  $("cfgForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const body = {};
    for (const el of $("cfgForm").querySelectorAll("input[name]")) body[el.name] = Number(el.value);
    try {
      const r = await api("/api/config", { method: "PUT", headers: authHeaders(), body: JSON.stringify(body) });
      S.cfg = r.config; msg("cfgMsg", "Tersimpan.", true);
      store.set("tok", $("adminToken").value);
      refreshAlertsLocal(); renderLatest(); renderStatus(); drawCharts(); renderHistory();
    } catch (e) { msg("cfgMsg", "Gagal: " + errText(e), false); }
  });
  $("cmdForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!S.device) return msg("cmdMsg", "Belum ada perangkat.", false);
    try {
      await api(`/api/devices/${encodeURIComponent(S.device)}/commands`, { method: "POST", headers: authHeaders(),
        body: JSON.stringify({ type: "set_interval", value: Number($("cmdInterval").value) }) });
      msg("cmdMsg", "Perintah diantrekan; akan diterapkan perangkat pada pengiriman berikutnya.", true);
      await loadState();
    } catch (e) { msg("cmdMsg", "Gagal: " + errText(e), false); }
  });
  function refreshAlertsLocal() {     // ambang berubah -> hitung ulang penanda dari data yang sudah ada
    const c = S.cfg;
    const calc = (r) => { const a = [];
      if (r.temperature_c > c.temp_max) a.push("suhu_tinggi"); if (r.temperature_c < c.temp_min) a.push("suhu_rendah");
      if (r.humidity_pct > c.hum_max) a.push("kelembapan_tinggi"); if (r.humidity_pct < c.hum_min) a.push("kelembapan_rendah"); return a; };
    S.readings.forEach((r) => { r.alerts = calc(r); });
    if (S.snap && S.snap.latest) S.snap.latest.alerts = calc(S.snap.latest);
  }

  // ---------- SSE ----------
  function connect() {
    const es = new EventSource("/api/stream");
    es.onopen = () => { S.srvOk = true; renderStatus(); loadState().then(backfill).then(loadEvents).catch(() => {}); };
    es.onerror = () => { S.srvOk = false; renderStatus(); };   // EventSource menyambung ulang otomatis
    es.addEventListener("reading", (e) => {
      const r = JSON.parse(e.data);
      if (!S.device) { S.device = r.device_id; loadState().then(loadHistory); return; }
      if (addReading(r)) { trim(); renderHistory(); drawCharts(); }
    });
    es.addEventListener("status", (e) => {
      const snap = JSON.parse(e.data);
      if (!S.device) S.device = snap.device_id;
      if (snap.device_id === S.device) { setSnap(snap); renderLatest(); renderStatus(); }
    });
    es.addEventListener("config", (e) => { S.cfg = JSON.parse(e.data); refreshAlertsLocal(); fillConfigForm(); renderLatest(); drawCharts(); renderHistory(); });
    es.addEventListener("event", (e) => { S.events.unshift(JSON.parse(e.data)); renderLog(); });
  }

  // ---------- UI wiring ----------
  document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => {
    document.querySelectorAll(".tabs button").forEach((x) => x.setAttribute("aria-selected", String(x === b)));
    ["hist", "log", "cfg"].forEach((t) => { $("tab-" + t).hidden = t !== b.dataset.tab; });
  }));
  $("rangeSelect").addEventListener("change", (e) => { S.range = Number(e.target.value); loadHistory(); });
  $("onlyAlerts").addEventListener("change", renderHistory);
  $("deviceSelect").addEventListener("change", (e) => { S.device = e.target.value; loadState().then(loadHistory); });
  window.addEventListener("resize", drawCharts);
  $("adminToken").value = store.get("tok") || "";
  setInterval(() => { renderStatus(); }, 1000);      // jam kesegaran bergerak tiap detik
  setInterval(drawCharts, 2000);                     // jendela grafik bergeser walau tak ada data baru

  loadState().then(() => S.device && loadHistory()).then(loadEvents).catch(() => {}).finally(connect);
})();
