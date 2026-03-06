/**
 * app.js — tecnobot frontend (vanilla JS + Socket.IO, sin Alpine)
 */

// ── Dark mode ─────────────────────────────────────────────────────────────────
(function initTheme() {
  const dark = localStorage.getItem('tecnobot-dark') === 'true';
  document.documentElement.setAttribute('data-bs-theme', dark ? 'dark' : 'light');
  document.addEventListener('DOMContentLoaded', () => {
    const btn = document.getElementById('theme-btn');
    if (btn) btn.textContent = dark ? '☀️' : '🌙';
  });
})();

function toggleTheme() {
  const html = document.documentElement;
  const isDark = html.getAttribute('data-bs-theme') === 'dark';
  html.setAttribute('data-bs-theme', isDark ? 'light' : 'dark');
  localStorage.setItem('tecnobot-dark', !isDark);
  const btn = document.getElementById('theme-btn');
  if (btn) btn.textContent = isDark ? '🌙' : '☀️';
}


// ── Socket.IO ─────────────────────────────────────────────────────────────────
let _socket = null;
try {
  _socket = io();
  _socket.on('log_line',   onLogLine);
  _socket.on('cycle_done', onCycleDone);
  _socket.on('job_found',  (d) => onLogLine({
    source: d.source, level: 'INFO',
    msg: `💼 Oferta encontrada: [${d.score}/10] ${d.title}`,
    ts: new Date().toISOString(),
  }));
  _socket.on('connect',    () => updateConnectionStatus(true));
  _socket.on('disconnect', () => updateConnectionStatus(false));
} catch(e) {
  console.warn('Socket.IO no disponible:', e);
}


// ── Dashboard stats polling ───────────────────────────────────────────────────
let _statsInterval = null;

function initDashboard() {
  fetchStats();
  _statsInterval = setInterval(fetchStats, 30_000);
}

async function fetchStats() {
  try {
    const r = await fetch('/api/stats');
    const data = await r.json();

    // Today stats
    if (data.today) {
      _setText('stat-found',    data.today.found);
      _setText('stat-notified', data.today.notified);
      _setText('stat-applied',  data.today.applied);
    }

    // Topbar status badges
    const badgesEl = document.getElementById('status-badges');
    if (badgesEl) {
      badgesEl.innerHTML = '';
      for (const [sid, info] of Object.entries(data)) {
        if (sid === 'today') continue;
        const span = document.createElement('span');
        span.className = `status-badge status-${info.status}`;
        span.textContent = `${sid} · ${info.status}`;
        badgesEl.appendChild(span);
      }
    }

    // Per-provider: badge, next_run, button state
    for (const [sid, info] of Object.entries(data)) {
      if (sid === 'today') continue;
      const badge = document.getElementById(`badge-${sid}`);
      if (badge) {
        badge.className = `status-badge status-${info.status}`;
        badge.textContent = info.status;
      }
      if (info.next_run) {
        const el = document.getElementById(`next-run-${sid}`);
        if (el) {
          const t = new Date(info.next_run).toLocaleTimeString('es-ES', {hour:'2-digit', minute:'2-digit'});
          el.textContent = t;
        }
      }
      const btn = document.getElementById(`btn-run-${sid}`);
      if (btn) {
        const running = info.status === 'running';
        btn.disabled = running;
        if (!btn._triggered) btn.textContent = running ? '⏳ Corriendo…' : '▶ Ejecutar';
      }
    }
  } catch(e) {
    console.warn('fetchStats error:', e);
  }
}

function onCycleDone(data) {
  const btn = document.getElementById(`btn-run-${data.source}`);
  if (btn) { btn._triggered = false; btn.disabled = false; btn.textContent = '▶ Ejecutar'; }
  fetchStats();
}

function _setText(id, val) {
  const el = document.getElementById(id);
  if (el) el.textContent = val;
}


// ── Trigger run ───────────────────────────────────────────────────────────────
async function triggerRun(source) {
  const btn = document.getElementById(`btn-run-${source}`);
  if (btn) { btn._triggered = true; btn.disabled = true; btn.textContent = '⏳ Iniciando…'; }
  try {
    const r = await fetch(`/api/trigger/${source}`, { method: 'POST' });
    const d = await r.json();
    if (d.ok) {
      if (btn) btn.textContent = '⏳ Corriendo…';
    } else {
      alert(d.message || 'Error al iniciar el ciclo');
      if (btn) { btn._triggered = false; btn.disabled = false; btn.textContent = '▶ Ejecutar'; }
    }
  } catch(e) {
    alert(`Error de red: ${e.message}`);
    if (btn) { btn._triggered = false; btn.disabled = false; btn.textContent = '▶ Ejecutar'; }
  }
}


// ── Scheduler pause/resume ────────────────────────────────────────────────────
async function schedulerAction(source, action) {
  try {
    const r = await fetch(`/api/scheduler/${source}/${action}`, { method: 'POST' });
    const d = await r.json();
    if (d.ok) location.reload();
  } catch(e) {
    alert(`Error: ${e.message}`);
  }
}


// ── Log terminal ──────────────────────────────────────────────────────────────
const _allLines = [];

function onLogLine(data) {
  const line = {
    source: data.source || '',
    level:  data.level  || 'INFO',
    msg:    data.msg    || '',
    ts:     data.ts ? new Date(data.ts).toLocaleTimeString('es-ES') : '',
  };
  _allLines.push(line);
  if (_allLines.length > 500) _allLines.shift();

  const filter = document.getElementById('filter-source')?.value ?? 'all';
  if (filter === 'all' || filter === line.source) {
    appendLogLine(line);
  }
}

function appendLogLine(line) {
  const terminal = document.getElementById('log-terminal');
  if (!terminal) return;

  const empty = document.getElementById('log-empty');
  if (empty) empty.remove();

  const srcColor = line.source === 'tecnoempleo'
    ? 'background:#1e3a8a;color:#93c5fd;'
    : line.source === 'linkedin'
      ? 'background:#0c4a6e;color:#7dd3fc;'
      : line.source === 'infojobs'
        ? 'background:#065f46;color:#6ee7b7;'
        : 'background:#374151;color:#d1d5db;';

  const lvlColor = line.level === 'ERROR'   ? 'color:#f87171;'
                 : line.level === 'WARNING' ? 'color:#fbbf24;'
                 :                            'color:#4ade80;';

  const row = document.createElement('div');
  row.style.cssText = 'display:flex;gap:.5rem;padding:.1rem 0;';
  row.innerHTML = `
    <span style="color:#6b7280;flex-shrink:0;width:4.5rem;">${_esc(line.ts)}</span>
    <span style="flex-shrink:0;padding:.1rem .4rem;border-radius:3px;font-weight:700;font-size:.72rem;${srcColor}">${_esc(line.source)}</span>
    <span style="flex-shrink:0;width:4.5rem;text-align:right;font-weight:600;${lvlColor}">${_esc(line.level)}</span>
    <span style="color:#e5e7eb;word-break:break-all;">${_esc(line.msg)}</span>
  `;
  terminal.appendChild(row);

  const autoScroll = document.getElementById('auto-scroll');
  if (!autoScroll || autoScroll.checked) terminal.scrollTop = terminal.scrollHeight;
}

function filterLogs() {
  const terminal = document.getElementById('log-terminal');
  if (!terminal) return;
  terminal.innerHTML = '';
  const filter = document.getElementById('filter-source')?.value ?? 'all';
  const filtered = filter === 'all' ? _allLines : _allLines.filter(l => l.source === filter);
  if (filtered.length === 0) {
    terminal.innerHTML = '<div id="log-empty" style="color:#6b7280;text-align:center;padding:2rem;">Esperando logs… Ejecuta un ciclo desde el Dashboard.</div>';
  } else {
    filtered.forEach(appendLogLine);
  }
}

function clearLogs() {
  _allLines.length = 0;
  const terminal = document.getElementById('log-terminal');
  if (terminal) terminal.innerHTML = '<div id="log-empty" style="color:#6b7280;text-align:center;padding:2rem;">Pantalla limpiada.</div>';
}

function updateConnectionStatus(connected) {
  const el = document.getElementById('connection-status');
  if (!el) return;
  el.textContent = connected ? '🟢 Conectado' : '🔴 Desconectado';
  el.className = `badge ${connected ? 'bg-success' : 'bg-danger'} ms-1`;
}

function _esc(str) {
  return String(str ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}


// ── Init on page load ─────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  // Dashboard: poll stats if provider IDs are present
  if (typeof PROVIDER_IDS !== 'undefined' && PROVIDER_IDS.length > 0) {
    initDashboard();
  }
  // All pages: update topbar badges
  if (document.getElementById('status-badges')) {
    fetchStats();
    setInterval(fetchStats, 30_000);
  }
});
