from contextlib import closing, contextmanager
import datetime
import hmac
import json
import math
import os
import re
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

try:
    import resource
except ImportError:
    resource = None


MAX_BODY_BYTES = 4096
DEFAULT_EVENTS_LIMIT = 50
MAX_EVENTS_LIMIT = 200
DEFAULT_ROUTES_LIMIT = 50
MAX_ROUTES_LIMIT = 200
DEFAULT_CACHE_SECONDS = 120
DEFAULT_DAILY_GOOGLE_CAP = 500
MAX_CACHE_ENTRIES = 100
MAX_WAYPOINT_LEN = 200
ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,32}")
LAT_LNG_PATTERN = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")

_traffic_cache = {}
_traffic_lock = threading.Lock()

_initialized_dbs = set()
_db_init_lock = threading.Lock()


class DailyLimitExceededError(RuntimeError):
    pass


DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>LoRa Traffic Receiver</title>
  <style>
    :root {
      --bg: #0f172a;
      --card: #1e293b;
      --border: #334155;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --ok: #22c55e;
      --warn: #f59e0b;
      --bad: #ef4444;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 20px;
    }
    .wrap { max-width: 1060px; margin: 0 auto; }
    header {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      margin-bottom: 18px;
    }
    h1 { margin: 0; font-size: 1.35rem; }
    h2 {
      margin: 0;
      font-size: 0.85rem;
      color: var(--muted);
      text-transform: uppercase;
      letter-spacing: 0.05em;
    }
    .section-head {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin-bottom: 10px;
    }
    .pill {
      font-size: 0.8rem;
      padding: 4px 10px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--card);
      color: var(--muted);
    }
    .pill.ok { color: var(--ok); border-color: rgba(34, 197, 94, 0.4); }
    .pill.err { color: var(--bad); border-color: rgba(239, 68, 68, 0.4); }
    .controls, .checker, .panel {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px 14px;
      margin-bottom: 16px;
    }
    .controls {
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      align-items: center;
    }
    .row {
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      align-items: center;
    }
    input, select, button {
      background: #0f172a;
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 8px 10px;
      font-size: 0.9rem;
    }
    input[type="password"] { flex: 1 1 220px; }
    .route-input { flex: 1 1 210px; }
    button {
      background: var(--accent);
      color: #082f49;
      font-weight: 600;
      border: none;
      cursor: pointer;
    }
    button.secondary {
      background: #0f172a;
      color: var(--text);
      border: 1px solid var(--border);
      font-weight: 500;
    }
    button.small {
      font-size: 0.78rem;
      padding: 4px 8px;
    }
    button:hover { opacity: 0.9; }
    button:disabled { opacity: 0.5; cursor: not-allowed; }
    label.toggle {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font-size: 0.85rem;
      color: var(--muted);
    }
    .presets {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-top: 10px;
    }
    .preset-btn {
      font-size: 0.78rem;
      padding: 5px 9px;
      border-radius: 999px;
      background: #0f172a;
      color: var(--muted);
      border: 1px solid var(--border);
      font-weight: 500;
    }
    .preset-btn:hover { color: var(--text); border-color: var(--accent); }
    .check-result {
      margin-top: 12px;
      padding: 10px 12px;
      border-radius: 8px;
      background: #0f172a;
      border: 1px solid var(--border);
      display: none;
      flex-wrap: wrap;
      gap: 16px;
      align-items: center;
      justify-content: space-between;
      font-size: 0.88rem;
    }
    .check-result.show { display: flex; }
    .check-metrics { display: flex; flex-wrap: wrap; gap: 16px; align-items: baseline; }
    .check-meta { font-size: 0.78rem; color: var(--muted); }
    .cards {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
      gap: 12px;
      margin-bottom: 16px;
    }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px;
    }
    .card .label { font-size: 0.78rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }
    .card .value { font-size: 1.5rem; font-weight: 700; margin-top: 6px; }
    .card .sub { font-size: 0.8rem; color: var(--muted); margin-top: 4px; }
    .table-wrap {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 10px;
      overflow-x: auto;
      margin-bottom: 16px;
    }
    .table-header {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      padding: 11px 14px;
      border-bottom: 1px solid var(--border);
    }
    table { width: 100%; border-collapse: collapse; font-size: 0.88rem; }
    th, td {
      padding: 10px 12px;
      border-bottom: 1px solid var(--border);
      text-align: left;
      white-space: nowrap;
    }
    td.route-col { white-space: normal; min-width: 220px; }
    th { color: var(--muted); font-weight: 600; font-size: 0.78rem; text-transform: uppercase; }
    tr:last-child td { border-bottom: none; }
    .actions-cell { display: flex; gap: 6px; }
    .tag {
      font-size: 0.74rem;
      padding: 2px 7px;
      border-radius: 999px;
      border: 1px solid var(--border);
      color: var(--muted);
    }
    .tag.fresh { color: var(--accent); border-color: rgba(56, 189, 248, 0.4); }
    .delay-ok { color: var(--ok); }
    .delay-warn { color: var(--warn); }
    .delay-bad { color: var(--bad); }
    .empty { padding: 20px; text-align: center; color: var(--muted); }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>LoRa Traffic Receiver</h1>
      <span id="status" class="pill">Enter token to connect</span>
    </header>

    <div class="controls">
      <input id="token" type="password" placeholder="Bearer API token" autocomplete="off" />
      <input id="receiverFilter" type="text" placeholder="Receiver ID (optional)" style="width: 170px;" />
      <select id="limit">
        <option value="25">Last 25</option>
        <option value="50" selected>Last 50</option>
        <option value="100">Last 100</option>
      </select>
      <button id="refreshBtn" type="button">Refresh</button>
      <label class="toggle">
        <input id="autoRefresh" type="checkbox" checked />
        Auto (5s)
      </label>
    </div>

    <div class="checker">
      <div class="section-head">
        <h2>Live Area Traffic Checker (No Restart Needed)</h2>
        <span id="quotaBadge" class="check-meta"></span>
      </div>
      <div class="row">
        <input id="originInput" class="route-input" type="text" placeholder="From (place name or lat,lng — blank for default)" />
        <input id="destInput" class="route-input" type="text" placeholder="To (place name or lat,lng — blank for default)" />
        <button id="checkRouteBtn" type="button">Check Traffic</button>
      </div>
      <div class="presets">
        <button class="preset-btn" type="button" data-o="" data-d="">Server Default</button>
        <button class="preset-btn" type="button" data-o="Police Bazar, Shillong, Meghalaya" data-d="Laitumkhrah, Shillong, Meghalaya">Police Bazar → Laitumkhrah</button>
        <button class="preset-btn" type="button" data-o="Polo Ground, Shillong, Meghalaya" data-d="Dhankheti, Shillong, Meghalaya">Polo → Dhankheti</button>
        <button class="preset-btn" type="button" data-o="Nongthymmai, Shillong, Meghalaya" data-d="Motphran, Shillong, Meghalaya">Nongthymmai → Motphran</button>
        <button class="preset-btn" type="button" data-o="Barik Point, Shillong, Meghalaya" data-d="Rynjah, Shillong, Meghalaya">Barik → Rynjah</button>
      </div>
      <div id="checkResult" class="check-result">
        <div class="check-metrics">
          <span><strong>Travel:</strong> <span id="chkTravel">--</span></span>
          <span><strong>Normal:</strong> <span id="chkNormal">--</span></span>
          <span><strong>Delay:</strong> <span id="chkDelay">--</span></span>
          <span id="chkMeta" class="check-meta"></span>
        </div>
        <button id="simLogBtn" class="secondary" type="button">Log to Receiver Table</button>
      </div>
    </div>

    <div class="table-wrap">
      <div class="table-header">
        <h2>Checked Routes History</h2>
        <div class="row">
          <span id="routesCount" class="check-meta">0 routes saved</span>
          <button id="clearRoutesBtn" class="secondary small" type="button">Clear History</button>
        </div>
      </div>
      <table>
        <thead>
          <tr>
            <th>Checked</th>
            <th>Route (From → To)</th>
            <th>Travel</th>
            <th>Normal</th>
            <th>Delay</th>
            <th>Source</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody id="routesTbody">
          <tr><td colspan="7" class="empty">No checked routes yet. Click any preset or Check Traffic above.</td></tr>
        </tbody>
      </table>
    </div>

    <div class="cards">
      <div class="card">
        <div class="label">Travel Time</div>
        <div id="kpiTravel" class="value">--</div>
        <div id="kpiNormal" class="sub">Normal: --</div>
      </div>
      <div class="card">
        <div class="label">Traffic Delay</div>
        <div id="kpiDelay" class="value">--</div>
        <div id="kpiDelaySec" class="sub">--</div>
      </div>
      <div class="card">
        <div class="label">RF Link Quality</div>
        <div id="kpiRssi" class="value">--</div>
        <div id="kpiSnr" class="sub">SNR: --</div>
      </div>
      <div class="card">
        <div class="label">Latest Packet</div>
        <div id="kpiNode" class="value">--</div>
        <div id="kpiTime" class="sub">--</div>
      </div>
    </div>

    <div class="table-wrap">
      <div class="table-header">
        <h2>LoRa Receiver Events</h2>
      </div>
      <table>
        <thead>
          <tr>
            <th>Received</th>
            <th>Receiver</th>
            <th>Packet ID</th>
            <th>Travel</th>
            <th>Normal</th>
            <th>Delay</th>
            <th>RSSI</th>
            <th>SNR</th>
          </tr>
        </thead>
        <tbody id="tbody">
          <tr><td colspan="8" class="empty">No events loaded yet.</td></tr>
        </tbody>
      </table>
    </div>
  </div>

  <script>
    const tokenInput = document.getElementById("token");
    const receiverInput = document.getElementById("receiverFilter");
    const limitSelect = document.getElementById("limit");
    const autoCheckbox = document.getElementById("autoRefresh");
    const statusPill = document.getElementById("status");
    const tbody = document.getElementById("tbody");
    const routesTbody = document.getElementById("routesTbody");
    const routesCount = document.getElementById("routesCount");
    const quotaBadge = document.getElementById("quotaBadge");

    const originInput = document.getElementById("originInput");
    const destInput = document.getElementById("destInput");
    const checkRouteBtn = document.getElementById("checkRouteBtn");
    const checkResult = document.getElementById("checkResult");
    const simLogBtn = document.getElementById("simLogBtn");
    const clearRoutesBtn = document.getElementById("clearRoutesBtn");

    let lastCheckedPacket = null;

    tokenInput.value = sessionStorage.getItem("lora_api_token") || "";

    function fmtDuration(sec) {
      const m = Math.floor(sec / 60);
      const s = sec % 60;
      return m > 0 ? `${m}m ${s}s` : `${s}s`;
    }

    function fmtTime(unixSec) {
      if (!unixSec) return "--";
      return new Date(unixSec * 1000).toLocaleString();
    }

    function delayClass(delaySec) {
      if (delaySec >= 300) return "delay-bad";
      if (delaySec >= 60) return "delay-warn";
      return "delay-ok";
    }

    function setStatus(text, kind) {
      statusPill.textContent = text;
      statusPill.className = "pill" + (kind ? " " + kind : "");
    }

    function cell(text, cls) {
      const td = document.createElement("td");
      td.textContent = text;
      if (cls) td.className = cls;
      return td;
    }

    function renderEvents(events) {
      tbody.textContent = "";
      if (!events.length) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = 8;
        td.className = "empty";
        td.textContent = "No receiver events stored yet.";
        tr.appendChild(td);
        tbody.appendChild(tr);
        return;
      }

      const latest = events[0];
      const lp = latest.packet;
      document.getElementById("kpiTravel").textContent = fmtDuration(lp.travel_s);
      document.getElementById("kpiNormal").textContent = `Normal: ${fmtDuration(lp.normal_s)}`;

      const kpiDelay = document.getElementById("kpiDelay");
      kpiDelay.textContent = `+${fmtDuration(lp.delay_s)}`;
      kpiDelay.className = "value " + delayClass(lp.delay_s);
      document.getElementById("kpiDelaySec").textContent = `${lp.delay_s}s over baseline`;

      document.getElementById("kpiRssi").textContent = `${latest.rssi_dbm} dBm`;
      document.getElementById("kpiSnr").textContent = `SNR: ${latest.snr_db} dB`;
      document.getElementById("kpiNode").textContent = latest.receiver_id;
      document.getElementById("kpiTime").textContent = fmtTime(latest.received_at);

      for (const ev of events) {
        const p = ev.packet;
        const tr = document.createElement("tr");
        tr.appendChild(cell(fmtTime(ev.received_at)));
        tr.appendChild(cell(ev.receiver_id));
        tr.appendChild(cell(p.id));
        tr.appendChild(cell(fmtDuration(p.travel_s)));
        tr.appendChild(cell(fmtDuration(p.normal_s)));
        tr.appendChild(cell(`+${fmtDuration(p.delay_s)}`, delayClass(p.delay_s)));
        tr.appendChild(cell(`${ev.rssi_dbm} dBm`));
        tr.appendChild(cell(`${ev.snr_db} dB`));
        tbody.appendChild(tr);
      }
    }

    function renderCheckedRoutes(routes) {
      routesTbody.textContent = "";
      routesCount.textContent = `${routes.length} ${routes.length === 1 ? "route" : "routes"} saved`;
      if (!routes.length) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = 7;
        td.className = "empty";
        td.textContent = "No checked routes yet. Click any preset or Check Traffic above.";
        tr.appendChild(td);
        routesTbody.appendChild(tr);
        return;
      }

      for (const r of routes) {
        const tr = document.createElement("tr");
        tr.appendChild(cell(fmtTime(r.checked_at)));
        tr.appendChild(cell(`${r.origin} → ${r.destination}`, "route-col"));
        tr.appendChild(cell(fmtDuration(r.travel_s)));
        tr.appendChild(cell(fmtDuration(r.normal_s)));
        tr.appendChild(cell(`+${fmtDuration(r.delay_s)}`, delayClass(r.delay_s)));

        const srcTd = document.createElement("td");
        const tag = document.createElement("span");
        tag.className = "tag" + (r.cache_hit ? "" : " fresh");
        tag.textContent = r.cache_hit ? "Cached" : "Fresh";
        srcTd.appendChild(tag);
        tr.appendChild(srcTd);

        const actTd = document.createElement("td");
        const actWrap = document.createElement("div");
        actWrap.className = "actions-cell";

        const recheckBtn = document.createElement("button");
        recheckBtn.type = "button";
        recheckBtn.className = "secondary small";
        recheckBtn.textContent = "Re-check";
        recheckBtn.addEventListener("click", () => {
          originInput.value = r.origin;
          destInput.value = r.destination;
          checkTraffic();
        });

        const logBtn = document.createElement("button");
        logBtn.type = "button";
        logBtn.className = "secondary small";
        logBtn.textContent = "Log";
        logBtn.addEventListener("click", () => {
          logPacketToReceiver({
            v: 1,
            id: r.packet_id,
            ts: r.packet_ts,
            travel_s: r.travel_s,
            normal_s: r.normal_s,
            delay_s: r.delay_s,
          });
        });

        actWrap.appendChild(recheckBtn);
        actWrap.appendChild(logBtn);
        actTd.appendChild(actWrap);
        tr.appendChild(actTd);

        routesTbody.appendChild(tr);
      }
    }

    async function fetchCheckedRoutes() {
      const token = tokenInput.value.trim();
      if (!token) return;
      try {
        const res = await fetch(`/api/routes?limit=${encodeURIComponent(limitSelect.value)}`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        const data = await res.json();
        if (!res.ok) return;
        renderCheckedRoutes(data.routes || []);
        if (data.daily_usage) {
          quotaBadge.textContent = `Today: ${data.daily_usage} Google calls`;
        }
      } catch (err) {
        // Handled by main status refresh
      }
    }

    async function fetchEvents() {
      const token = tokenInput.value.trim();
      if (!token) {
        setStatus("Enter token to connect", "");
        return;
      }
      sessionStorage.setItem("lora_api_token", token);

      const params = new URLSearchParams({ limit: limitSelect.value });
      const rec = receiverInput.value.trim();
      if (rec) params.set("receiver_id", rec);

      try {
        const res = await fetch(`/api/events?${params.toString()}`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        const data = await res.json();
        if (!res.ok) {
          setStatus(data.error || `HTTP ${res.status}`, "err");
          return;
        }
        renderEvents(data.events || []);
        setStatus(`Live (${data.count} shown) • ${new Date().toLocaleTimeString()}`, "ok");
      } catch (err) {
        setStatus("Connection failed", "err");
      }
    }

    async function refreshAll() {
      await Promise.all([fetchEvents(), fetchCheckedRoutes()]);
    }

    async function checkTraffic() {
      const token = tokenInput.value.trim();
      if (!token) {
        setStatus("Enter token first", "err");
        return;
      }
      sessionStorage.setItem("lora_api_token", token);

      const origin = originInput.value.trim();
      const dest = destInput.value.trim();
      if ((origin && !dest) || (!origin && dest)) {
        setStatus("Fill both From and To (or leave both blank)", "err");
        return;
      }

      const params = new URLSearchParams();
      if (origin && dest) {
        params.set("origin", origin);
        params.set("destination", dest);
      }
      const url = params.toString() ? `/api/traffic?${params.toString()}` : "/api/traffic";

      checkRouteBtn.disabled = true;
      checkRouteBtn.textContent = "Checking...";
      try {
        const res = await fetch(url, {
          headers: { Authorization: `Bearer ${token}` },
        });
        const data = await res.json();
        if (!res.ok) {
          setStatus(data.error || `HTTP ${res.status}`, "err");
          return;
        }
        lastCheckedPacket = data;
        document.getElementById("chkTravel").textContent = fmtDuration(data.travel_s);
        document.getElementById("chkNormal").textContent = fmtDuration(data.normal_s);
        const chkDelay = document.getElementById("chkDelay");
        chkDelay.textContent = `+${fmtDuration(data.delay_s)}`;
        chkDelay.className = delayClass(data.delay_s);

        const cacheState = res.headers.get("X-Traffic-Cache") || "LIVE";
        const dailyUsage = res.headers.get("X-Daily-Api-Calls") || "";
        const metaParts = [cacheState === "HIT" ? "Cached" : "Fresh from Google"];
        if (dailyUsage) {
          metaParts.push(`Today: ${dailyUsage} calls`);
          quotaBadge.textContent = `Today: ${dailyUsage} Google calls`;
        }
        document.getElementById("chkMeta").textContent = metaParts.join(" • ");
        checkResult.classList.add("show");
        setStatus("Route checked & saved", "ok");
        await fetchCheckedRoutes();
      } catch (err) {
        setStatus("Route check failed", "err");
      } finally {
        checkRouteBtn.disabled = false;
        checkRouteBtn.textContent = "Check Traffic";
      }
    }

    async function logPacketToReceiver(packet) {
      const token = tokenInput.value.trim();
      if (!token || !packet) return;
      const receiverId = (receiverInput.value.trim() || "web_check").replace(/[^A-Za-z0-9_-]/g, "_").slice(0, 32) || "web_check";
      simLogBtn.disabled = true;
      try {
        const res = await fetch("/api/receiver", {
          method: "POST",
          headers: {
            Authorization: `Bearer ${token}`,
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            receiver_id: receiverId,
            received_at: Math.floor(Date.now() / 1000),
            rssi_dbm: -75.0,
            snr_db: 9.5,
            packet: packet,
          }),
        });
        const data = await res.json();
        if (!res.ok) {
          setStatus(data.error || `HTTP ${res.status}`, "err");
          return;
        }
        await fetchEvents();
      } catch (err) {
        setStatus("Failed to store packet", "err");
      } finally {
        simLogBtn.disabled = false;
      }
    }

    async function clearCheckedRoutes() {
      const token = tokenInput.value.trim();
      if (!token) {
        setStatus("Enter token first", "err");
        return;
      }
      clearRoutesBtn.disabled = true;
      try {
        const res = await fetch("/api/routes", {
          method: "DELETE",
          headers: { Authorization: `Bearer ${token}` },
        });
        if (!res.ok) {
          const data = await res.json();
          setStatus(data.error || `HTTP ${res.status}`, "err");
          return;
        }
        await fetchCheckedRoutes();
        setStatus("Checked routes cleared", "ok");
      } catch (err) {
        setStatus("Failed to clear routes", "err");
      } finally {
        clearRoutesBtn.disabled = false;
      }
    }

    document.querySelectorAll(".preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        originInput.value = btn.dataset.o || "";
        destInput.value = btn.dataset.d || "";
        if (tokenInput.value.trim()) checkTraffic();
      });
    });

    document.getElementById("refreshBtn").addEventListener("click", refreshAll);
    checkRouteBtn.addEventListener("click", checkTraffic);
    simLogBtn.addEventListener("click", () => logPacketToReceiver(lastCheckedPacket));
    clearRoutesBtn.addEventListener("click", clearCheckedRoutes);
    tokenInput.addEventListener("change", refreshAll);
    limitSelect.addEventListener("change", refreshAll);
    receiverInput.addEventListener("change", fetchEvents);

    if (tokenInput.value) refreshAll();
    setInterval(() => {
      if (autoCheckbox.checked && tokenInput.value.trim()) refreshAll();
    }, 5000);
  </script>
</body>
</html>
"""


def _required_env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError("Missing required environment variable: " + name)
    return value


def _parse_positive_int_env(name, default):
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as error:
        raise RuntimeError(f"{name} must be an integer") from error
    if value < 1:
        raise RuntimeError(f"{name} must be at least 1")
    return value


def _parse_waypoint(value, name):
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValueError(f"{name} cannot be empty")
    if len(cleaned) > MAX_WAYPOINT_LEN:
        raise ValueError(f"{name} is too long (max {MAX_WAYPOINT_LEN} characters)")
    match = LAT_LNG_PATTERN.fullmatch(cleaned)
    if match:
        latitude, longitude = map(float, match.groups())
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise ValueError(name + " is outside valid coordinate bounds")
        waypoint = {"location": {"latLng": {"latitude": latitude, "longitude": longitude}}}
        cache_key = f"latlng:{latitude:.6f},{longitude:.6f}"
        label = f"{latitude:.4f},{longitude:.4f}"
        return waypoint, cache_key, label
    waypoint = {"address": cleaned}
    cache_key = "addr:" + re.sub(r"\s+", " ", cleaned.lower())
    return waypoint, cache_key, cleaned


def _duration_seconds(value):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)s", value or "")
    if not match:
        raise ValueError("Google Routes returned an invalid duration")
    return int(round(float(match.group(1))))


def _today_key():
    return datetime.date.today().isoformat()


@contextmanager
def _db_connect(database_path):
    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        connection.execute("PRAGMA busy_timeout=5000")
        with connection:
            yield connection


def _get_daily_usage(database_path):
    _ensure_db_initialized(database_path)
    today = _today_key()
    with _db_connect(database_path) as connection:
        row = connection.execute(
            "SELECT count FROM google_api_usage WHERE usage_date = ?",
            (today,),
        ).fetchone()
    return row[0] if row else 0


def _consume_daily_quota(database_path, daily_cap):
    _ensure_db_initialized(database_path)
    today = _today_key()
    with _db_connect(database_path) as connection:
        connection.execute(
            "INSERT OR IGNORE INTO google_api_usage (usage_date, count) VALUES (?, 0)",
            (today,),
        )
        row = connection.execute(
            "SELECT count FROM google_api_usage WHERE usage_date = ?",
            (today,),
        ).fetchone()
        current = row[0] if row else 0
        if current >= daily_cap:
            raise DailyLimitExceededError(
                f"Daily Google API cap reached ({current}/{daily_cap}). Try again tomorrow or raise MAX_DAILY_GOOGLE_CALLS."
            )
        new_count = current + 1
        connection.execute(
            "UPDATE google_api_usage SET count = ? WHERE usage_date = ?",
            (new_count, today),
        )
        return new_count


def _store_checked_route(database_path, origin_label, dest_label, packet, cache_hit):
    _ensure_db_initialized(database_path)
    checked_at = int(time.time())
    with _db_connect(database_path) as connection:
        connection.execute(
            """INSERT INTO checked_routes (
                   checked_at, origin_label, destination_label,
                   packet_id, packet_ts, travel_s, normal_s, delay_s, cache_hit
               )
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(origin_label, destination_label, packet_id)
               DO UPDATE SET checked_at = excluded.checked_at,
                             cache_hit = excluded.cache_hit""",
            (
                checked_at,
                origin_label,
                dest_label,
                packet["id"],
                packet["ts"],
                packet["travel_s"],
                packet["normal_s"],
                packet["delay_s"],
                1 if cache_hit else 0,
            ),
        )


def _list_checked_routes_and_usage(database_path, limit=DEFAULT_ROUTES_LIMIT):
    _ensure_db_initialized(database_path)
    today = _today_key()
    with _db_connect(database_path) as connection:
        rows = connection.execute(
            """SELECT checked_at, origin_label, destination_label,
                      packet_id, packet_ts, travel_s, normal_s, delay_s, cache_hit
               FROM checked_routes
               ORDER BY checked_at DESC, id DESC
               LIMIT ?""",
            (limit,),
        ).fetchall()
        usage_row = connection.execute(
            "SELECT count FROM google_api_usage WHERE usage_date = ?",
            (today,),
        ).fetchone()
    routes = [
        {
            "checked_at": row[0],
            "origin": row[1],
            "destination": row[2],
            "packet_id": row[3],
            "packet_ts": row[4],
            "travel_s": row[5],
            "normal_s": row[6],
            "delay_s": row[7],
            "cache_hit": bool(row[8]),
        }
        for row in rows
    ]
    used = usage_row[0] if usage_row else 0
    return routes, used


def _clear_checked_routes(database_path):
    _ensure_db_initialized(database_path)
    with _db_connect(database_path) as connection:
        cursor = connection.execute("DELETE FROM checked_routes")
        return cursor.rowcount


def _fetch_google_route(origin_waypoint, dest_waypoint):
    api_key = _required_env("GOOGLE_MAPS_API_KEY")
    body = json.dumps({
        "origin": origin_waypoint,
        "destination": dest_waypoint,
        "travelMode": "DRIVE",
        "routingPreference": "TRAFFIC_AWARE",
    }).encode("utf-8")
    request = Request(
        "https://routes.googleapis.com/directions/v2:computeRoutes",
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-Goog-Api-Key": api_key,
            "X-Goog-FieldMask": "routes.duration,routes.staticDuration",
        },
        method="POST",
    )
    with urlopen(request, timeout=8) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not isinstance(result, dict):
        raise ValueError("Google Routes returned an invalid response")
    routes = result.get("routes", [])
    if not isinstance(routes, list) or not routes or not isinstance(routes[0], dict):
        raise ValueError("Google Routes returned no route")
    travel = _duration_seconds(routes[0].get("duration"))
    normal = _duration_seconds(routes[0].get("staticDuration"))
    now = int(time.time())
    packet = {
        "v": 1,
        "id": str(now),
        "ts": now,
        "travel_s": travel,
        "normal_s": normal,
        "delay_s": max(0, travel - normal),
    }
    if len(json.dumps(packet, separators=(",", ":")).encode("utf-8")) > 220:
        raise ValueError("Traffic packet exceeds the configured LoRa payload budget")
    return packet


def get_traffic_packet(origin_str=None, destination_str=None):
    if origin_str is None and destination_str is None:
        origin_raw = _required_env("ROUTE_ORIGIN_LAT_LNG")
        dest_raw = _required_env("ROUTE_DESTINATION_LAT_LNG")
    elif origin_str is not None and destination_str is not None:
        origin_raw = origin_str
        dest_raw = destination_str
    else:
        raise ValueError("Provide both origin and destination, or neither for the default route")

    origin_wp, origin_key, origin_label = _parse_waypoint(origin_raw, "origin")
    dest_wp, dest_key, dest_label = _parse_waypoint(dest_raw, "destination")
    cache_key = (origin_key, dest_key)

    with _traffic_lock:
        cache_seconds = _parse_positive_int_env("TRAFFIC_CACHE_SECONDS", DEFAULT_CACHE_SECONDS)
        daily_cap = _parse_positive_int_env("MAX_DAILY_GOOGLE_CALLS", DEFAULT_DAILY_GOOGLE_CAP)
        db_path = _get_db_path()
        now_mono = time.monotonic()

        cached = _traffic_cache.get(cache_key)
        if cached is not None and (now_mono - cached[0]) < cache_seconds:
            used = _get_daily_usage(db_path)
            _store_checked_route(db_path, origin_label, dest_label, cached[1], cache_hit=True)
            return cached[1], True, used, daily_cap

        used = _consume_daily_quota(db_path, daily_cap)
        packet = _fetch_google_route(origin_wp, dest_wp)

        if len(_traffic_cache) >= MAX_CACHE_ENTRIES:
            oldest_key = min(_traffic_cache, key=lambda k: _traffic_cache[k][0])
            del _traffic_cache[oldest_key]
        _traffic_cache[cache_key] = (now_mono, packet)
        _store_checked_route(db_path, origin_label, dest_label, packet, cache_hit=False)
        return packet, False, used, daily_cap


def validate_receiver_event(event):
    if not isinstance(event, dict):
        raise ValueError("Event must be a JSON object")
    receiver_id = event.get("receiver_id")
    if not isinstance(receiver_id, str) or not ID_PATTERN.fullmatch(receiver_id):
        raise ValueError("receiver_id must contain 1-32 letters, digits, underscores, or hyphens")
    if type(event.get("received_at")) is not int or event["received_at"] < 0:
        raise ValueError("received_at must be a non-negative integer")
    for field in ("rssi_dbm", "snr_db"):
        value = event.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(field + " must be a finite number")
    packet = event.get("packet")
    if not isinstance(packet, dict):
        raise ValueError("packet must be a JSON object")
    packet_id = packet.get("id")
    if (
        type(packet.get("v")) is not int
        or packet["v"] != 1
        or not isinstance(packet_id, str)
        or not ID_PATTERN.fullmatch(packet_id)
    ):
        raise ValueError("packet must contain v=1 and a string id")
    for field in ("ts", "travel_s", "normal_s", "delay_s"):
        if type(packet.get(field)) is not int or packet[field] < 0:
            raise ValueError("packet." + field + " must be a non-negative integer")
    expected_delay = max(0, packet["travel_s"] - packet["normal_s"])
    if packet["delay_s"] != expected_delay:
        raise ValueError("packet.delay_s must equal max(0, travel_s - normal_s)")
    return receiver_id, packet_id


def _get_db_path():
    return os.environ.get("EVENTS_DB", "receiver_events.sqlite3")


def _ensure_db_initialized(database_path):
    if database_path in _initialized_dbs:
        return
    abs_path = os.path.abspath(database_path)
    if abs_path in _initialized_dbs:
        _initialized_dbs.add(database_path)
        return
    with _db_init_lock:
        if abs_path in _initialized_dbs:
            _initialized_dbs.add(database_path)
            return
        with _db_connect(database_path) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS receiver_events (
                    receiver_id TEXT NOT NULL,
                    packet_id TEXT NOT NULL,
                    received_at INTEGER NOT NULL,
                    event_json TEXT NOT NULL,
                    PRIMARY KEY (receiver_id, packet_id)
                )"""
            )
            connection.execute(
                """CREATE INDEX IF NOT EXISTS idx_receiver_events_received_at
                   ON receiver_events (received_at DESC)"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS google_api_usage (
                    usage_date TEXT PRIMARY KEY,
                    count INTEGER NOT NULL
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS checked_routes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    checked_at INTEGER NOT NULL,
                    origin_label TEXT NOT NULL,
                    destination_label TEXT NOT NULL,
                    packet_id TEXT NOT NULL,
                    packet_ts INTEGER NOT NULL,
                    travel_s INTEGER NOT NULL,
                    normal_s INTEGER NOT NULL,
                    delay_s INTEGER NOT NULL,
                    cache_hit INTEGER NOT NULL,
                    UNIQUE (origin_label, destination_label, packet_id)
                )"""
            )
            connection.execute(
                """CREATE INDEX IF NOT EXISTS idx_checked_routes_checked_at
                   ON checked_routes (checked_at DESC)"""
            )
        _initialized_dbs.add(abs_path)
        _initialized_dbs.add(database_path)


def _store_event(event, database_path):
    receiver_id, packet_id = validate_receiver_event(event)
    _ensure_db_initialized(database_path)
    with _db_connect(database_path) as connection:
        cursor = connection.execute(
            """INSERT OR IGNORE INTO receiver_events
               (receiver_id, packet_id, received_at, event_json)
               VALUES (?, ?, ?, ?)""",
            (
                receiver_id,
                packet_id,
                event["received_at"],
                json.dumps(event, separators=(",", ":"), allow_nan=False),
            ),
        )
        return cursor.rowcount == 1


def _list_events(database_path, limit=DEFAULT_EVENTS_LIMIT, receiver_id=None):
    _ensure_db_initialized(database_path)
    with _db_connect(database_path) as connection:
        if receiver_id:
            rows = connection.execute(
                """SELECT event_json FROM receiver_events
                   WHERE receiver_id = ?
                   ORDER BY received_at DESC, rowid DESC
                   LIMIT ?""",
                (receiver_id, limit),
            ).fetchall()
        else:
            rows = connection.execute(
                """SELECT event_json FROM receiver_events
                   ORDER BY received_at DESC, rowid DESC
                   LIMIT ?""",
                (limit,),
            ).fetchall()
    return [json.loads(row[0]) for row in rows]


class Handler(BaseHTTPRequestHandler):
    server_version = "SmartLifeAI/1.4"

    def _send_bytes(self, status, body, content_type, extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if extra_headers:
            for key, val in extra_headers.items():
                self.send_header(key, str(val))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status, data, extra_headers=None):
        body = json.dumps(data, separators=(",", ":"), allow_nan=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8", extra_headers=extra_headers)

    def _authorized(self):
        token = os.environ.get("SERVER_API_TOKEN", "")
        supplied = self.headers.get("Authorization", "")
        if not token:
            self._send_json(503, {"error": "Server API token is not configured"})
            return False
        expected = "Bearer " + token
        if not hmac.compare_digest(supplied, expected):
            self._send_json(401, {"error": "Unauthorized"})
            return False
        return True

    def do_GET(self):
        parsed = urlsplit(self.path)
        path = parsed.path

        if path in ("/", "/dashboard"):
            self._send_bytes(200, DASHBOARD_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/health":
            self._send_json(200, {"status": "ok"})
            return
        if path == "/api/traffic":
            if not self._authorized():
                return
            query = parse_qs(parsed.query)
            origin = query.get("origin", [None])[0]
            destination = query.get("destination", [None])[0]
            try:
                packet, cache_hit, used, daily_cap = get_traffic_packet(origin, destination)
                self._send_json(
                    200,
                    packet,
                    extra_headers={
                        "X-Traffic-Cache": "HIT" if cache_hit else "MISS",
                        "X-Daily-Api-Calls": f"{used}/{daily_cap}",
                    },
                )
            except DailyLimitExceededError as error:
                self._send_json(429, {"error": str(error)})
            except ValueError as error:
                self._send_json(400, {"error": str(error)})
            except (RuntimeError, URLError, TimeoutError, OSError, json.JSONDecodeError, sqlite3.Error) as error:
                self.log_error("traffic request failed: %s", error)
                self._send_json(502, {"error": "Traffic data is temporarily unavailable"})
            return
        if path == "/api/routes":
            if not self._authorized():
                return
            query = parse_qs(parsed.query)
            raw_limit = query.get("limit", [str(DEFAULT_ROUTES_LIMIT)])[0]
            try:
                limit = int(raw_limit)
            except ValueError:
                self._send_json(400, {"error": "limit must be an integer"})
                return
            if not (1 <= limit <= MAX_ROUTES_LIMIT):
                self._send_json(400, {"error": f"limit must be between 1 and {MAX_ROUTES_LIMIT}"})
                return
            try:
                db_path = _get_db_path()
                routes, used = _list_checked_routes_and_usage(db_path, limit=limit)
                daily_cap = _parse_positive_int_env("MAX_DAILY_GOOGLE_CALLS", DEFAULT_DAILY_GOOGLE_CAP)
                self._send_json(200, {
                    "count": len(routes),
                    "daily_usage": f"{used}/{daily_cap}",
                    "routes": routes,
                })
            except (RuntimeError, sqlite3.Error, OSError) as error:
                self.log_error("checked routes read failed: %s", error)
                self._send_json(500, {"error": "Could not load checked routes"})
            return
        if path == "/api/events":
            if not self._authorized():
                return
            query = parse_qs(parsed.query)
            raw_limit = query.get("limit", [str(DEFAULT_EVENTS_LIMIT)])[0]
            try:
                limit = int(raw_limit)
            except ValueError:
                self._send_json(400, {"error": "limit must be an integer"})
                return
            if not (1 <= limit <= MAX_EVENTS_LIMIT):
                self._send_json(400, {"error": f"limit must be between 1 and {MAX_EVENTS_LIMIT}"})
                return
            receiver_id = query.get("receiver_id", [None])[0]
            if receiver_id is not None and not ID_PATTERN.fullmatch(receiver_id):
                self._send_json(400, {"error": "Invalid receiver_id filter"})
                return
            try:
                events = _list_events(_get_db_path(), limit=limit, receiver_id=receiver_id)
                self._send_json(200, {"count": len(events), "events": events})
            except (sqlite3.Error, OSError, json.JSONDecodeError) as error:
                self.log_error("receiver event read failed: %s", error)
                self._send_json(500, {"error": "Could not load receiver events"})
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        path = urlsplit(self.path).path
        if path != "/api/receiver":
            self._send_json(404, {"error": "Not found"})
            return
        if not self._authorized():
            return
        try:
            raw_length = self.headers.get("Content-Length")
            if raw_length is None:
                raise ValueError("Missing Content-Length header")
            content_length = int(raw_length)
            if content_length <= 0 or content_length > MAX_BODY_BYTES:
                raise ValueError("Invalid request body size")
            event = json.loads(self.rfile.read(content_length).decode("utf-8"))
            inserted = _store_event(event, _get_db_path())
            self._send_json(201 if inserted else 200, {
                "status": "stored" if inserted else "duplicate",
                "packet_id": event["packet"]["id"],
            })
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
            self._send_json(400, {"error": str(error)})
        except (sqlite3.Error, OSError) as error:
            self.log_error("receiver event storage failed: %s", error)
            self._send_json(500, {"error": "Could not store receiver event"})

    def do_DELETE(self):
        path = urlsplit(self.path).path
        if path != "/api/routes":
            self._send_json(404, {"error": "Not found"})
            return
        if not self._authorized():
            return
        try:
            deleted = _clear_checked_routes(_get_db_path())
            self._send_json(200, {"status": "cleared", "deleted": deleted})
        except (sqlite3.Error, OSError) as error:
            self.log_error("checked routes clear failed: %s", error)
            self._send_json(500, {"error": "Could not clear checked routes"})


class TrafficHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _raise_open_file_limit(target=4096):
    if resource is None or not hasattr(resource, "RLIMIT_NOFILE"):
        return
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if hard == resource.RLIM_INFINITY:
            new_soft = max(soft, target)
        else:
            new_soft = min(max(soft, target), hard)
        if new_soft > soft:
            resource.setrlimit(resource.RLIMIT_NOFILE, (new_soft, hard))
    except (OSError, ValueError):
        pass


def main():
    _raise_open_file_limit()
    host = os.environ.get("SERVER_HOST", "0.0.0.0")
    port = _parse_positive_int_env("SERVER_PORT", 8080)
    _required_env("SERVER_API_TOKEN")
    _parse_positive_int_env("TRAFFIC_CACHE_SECONDS", DEFAULT_CACHE_SECONDS)
    _parse_positive_int_env("MAX_DAILY_GOOGLE_CALLS", DEFAULT_DAILY_GOOGLE_CAP)
    _ensure_db_initialized(_get_db_path())

    server = TrafficHTTPServer((host, port), Handler)
    print("SmartLifeAI server listening on %s:%d" % (host, port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()