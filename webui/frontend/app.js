/* VidConvert frontend */

const API = '';
let ws = null;
let jobs = [];
let selectedFiles = new Set();
let currentBrowsePath = '/data/input';
let settings = {
  codec: 'hevc',
  quality: 'balanced',
  outputDir: '/data/output',
  workers: 2,
  useGpu: true,
};

// ── WebSocket ──────────────────────────────────────────────────────────────

function connectWS() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  ws = new WebSocket(`${proto}//${location.host}/ws`);

  ws.onmessage = (e) => {
    const msg = JSON.parse(e.data);
    if (msg.type === 'update') {
      jobs = msg.jobs;
      renderQueue();
      updateActiveIndicator(msg.active);
    }
  };

  ws.onclose = () => setTimeout(connectWS, 2000);
}

// ── Status polling ─────────────────────────────────────────────────────────

async function pollStatus() {
  try {
    const r = await fetch(`${API}/api/status`);
    if (!r.ok) return;
    const s = await r.json();
    // Sync output dir setting and seed the initial browser path
    if (s.input_dir && currentBrowsePath === '/data/input') {
      currentBrowsePath = s.input_dir;
    }
    if (s.output_dir && document.getElementById('s-output-dir').value === '/data/output') {
      document.getElementById('s-output-dir').value = s.output_dir;
      settings.outputDir = s.output_dir;
    }

    const gpuPill = document.getElementById('pill-gpu');
    const gpuLabel = document.getElementById('gpu-label');
    if (s.has_gpu && s.gpu) {
      gpuPill.classList.add('gpu-on');
      gpuLabel.textContent = `GPU ${s.gpu.utilization_pct}%  ${s.gpu.vram_used_mb}/${s.gpu.vram_total_mb} MB`;
    } else if (s.has_gpu) {
      gpuPill.classList.add('gpu-on');
      gpuLabel.textContent = 'GPU active';
    } else {
      gpuLabel.textContent = 'No GPU';
    }

    document.getElementById('cpu-label').textContent =
      `CPU ${s.cpu_pct}%  (${s.cpu_count} cores)`;
    document.getElementById('disk-label').textContent =
      `${s.disk_free_gb} GB free`;

    document.getElementById('s-workers').value = s.workers;
    settings.workers = s.workers;
  } catch (_) {}
}

function updateActiveIndicator(active) {
  const pill = document.getElementById('pill-jobs');
  const lbl  = document.getElementById('jobs-label');
  lbl.textContent = `${active} active`;
  if (active > 0) pill.classList.add('active');
  else            pill.classList.remove('active');
}

// ── Queue rendering ────────────────────────────────────────────────────────

function fmtBytes(n) {
  if (!n) return '—';
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

function fmtEta(sec) {
  if (sec == null || sec <= 0) return '';
  if (sec < 60) return `${Math.round(sec)}s`;
  if (sec < 3600) return `${Math.floor(sec / 60)}m ${Math.round(sec % 60)}s`;
  return `${Math.floor(sec / 3600)}h ${Math.floor((sec % 3600) / 60)}m`;
}

function savings(job) {
  if (job.status !== 'done' || !job.output_size || !job.input_size) return '';
  const pct = ((1 - job.output_size / job.input_size) * 100).toFixed(1);
  return pct > 0
    ? `<span class="job-savings">↓${pct}%</span>  ${fmtBytes(job.input_size)} → ${fmtBytes(job.output_size)}`
    : `${fmtBytes(job.output_size)} (no reduction)`;
}

function jobIcon(status) {
  return { pending: '⏳', running: '⚙️', done: '✅', error: '❌', cancelled: '🚫' }[status] || '❓';
}

function renderQueue() {
  const list  = document.getElementById('queue-list');
  const empty = document.getElementById('empty-state');
  const badge = document.getElementById('queue-badge');

  badge.textContent = jobs.length;

  if (jobs.length === 0) {
    empty.style.display = 'flex';
    // remove cards
    [...list.querySelectorAll('.job-card')].forEach(n => n.remove());
    return;
  }
  empty.style.display = 'none';

  // Diff render — update existing cards, add new, remove old
  const existing = new Set([...list.querySelectorAll('.job-card')].map(n => n.dataset.id));
  const current  = new Set(jobs.map(j => j.id));

  // Remove stale
  existing.forEach(id => {
    if (!current.has(id)) document.getElementById(`job-${id}`)?.remove();
  });

  // Add / update
  jobs.forEach((job, idx) => {
    let card = document.getElementById(`job-${job.id}`);
    if (!card) {
      card = document.createElement('div');
      card.className = 'job-card';
      card.id = `job-${job.id}`;
      card.dataset.id = job.id;
      list.appendChild(card);
    }

    // Move to correct position
    const children = [...list.querySelectorAll('.job-card')];
    if (children.indexOf(card) !== idx) {
      list.insertBefore(card, children[idx] || null);
    }

    card.className = `job-card ${job.status}`;

    const pct  = job.progress ?? 0;
    const meta = [
      job.codec?.toUpperCase(),
      job.quality,
      job.src_codec ? `from ${job.src_codec}` : null,
      job.skipped_encode ? '(remux only)' : null,
    ].filter(Boolean).join(' · ');

    card.innerHTML = `
      <div class="job-top">
        <div class="job-icon">${jobIcon(job.status)}</div>
        <div class="job-info">
          <div class="job-name" title="${esc(job.input_path)}">${esc(job.filename)}</div>
          <div class="job-meta">${esc(meta)}</div>
        </div>
        <span class="job-status-badge ${job.status}">${job.status}</span>
      </div>

      <div class="job-bar-wrap">
        <div class="job-bar ${job.status}" style="width:${pct}%"></div>
      </div>

      <div class="job-bottom">
        <span>
          ${job.status === 'running'
            ? `${pct.toFixed(1)}%${job.eta ? `  ETA ${fmtEta(job.eta)}` : ''}`
            : job.status === 'done'
              ? savings(job)
              : job.status === 'error'
                ? `<span style="color:var(--red)">${esc(job.error || 'Unknown error')}</span>`
                : fmtBytes(job.input_size)}
        </span>
        <div class="job-controls">
          ${job.status === 'running' || job.status === 'pending'
            ? `<button class="icon-btn" onclick="cancelJob('${job.id}')" title="Cancel">⏹</button>`
            : ''}
          <button class="icon-btn del" onclick="removeJob('${job.id}')" title="Remove">✕</button>
        </div>
      </div>
    `;
  });
}

function esc(str) {
  if (!str) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

// ── Job actions ────────────────────────────────────────────────────────────

async function cancelJob(id) {
  await fetch(`${API}/api/jobs/${id}/cancel`, { method: 'POST' });
}

async function removeJob(id) {
  await fetch(`${API}/api/jobs/${id}`, { method: 'DELETE' });
}

async function clearDone() {
  const done = jobs.filter(j => j.status === 'done' || j.status === 'cancelled' || j.status === 'error');
  await Promise.all(done.map(j => removeJob(j.id)));
}

async function cancelAll() {
  const active = jobs.filter(j => j.status === 'pending' || j.status === 'running');
  await Promise.all(active.map(j => cancelJob(j.id)));
}

async function addJobFromPath(path) {
  const body = {
    input_path: path,
    output_dir: settings.outputDir,
    codec: settings.codec,
    quality: settings.quality,
    use_gpu: settings.useGpu,
  };
  const r = await fetch(`${API}/api/jobs`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!r.ok) {
    const err = await r.json().catch(() => ({ detail: 'Error' }));
    toast(err.detail || 'Failed to add job', 'error');
    return;
  }
  toast(`Added: ${path.split('/').pop()}`);
}

// ── Server browser ─────────────────────────────────────────────────────────

async function browse(path) {
  currentBrowsePath = path;
  document.getElementById('browser-path').textContent = path;
  selectedFiles.clear();
  updateAddSelectedBtn();

  const list = document.getElementById('browser-list');
  list.innerHTML = '<div style="padding:16px;text-align:center;color:var(--muted);font-size:12px">Loading…</div>';

  try {
    const r = await fetch(`${API}/api/browse?path=${encodeURIComponent(path)}`);
    if (!r.ok) throw new Error(await r.text());
    const data = await r.json();

    list.innerHTML = '';

    if (data.parent) {
      const el = document.createElement('div');
      el.className = 'browser-item parent';
      el.innerHTML = `<span>⬆</span> <span>..</span>`;
      el.onclick = () => browse(data.parent);
      list.appendChild(el);
    }

    if (data.entries.length === 0) {
      list.innerHTML = '<div style="padding:16px;text-align:center;color:var(--muted);font-size:12px">Empty directory</div>';
      return;
    }

    data.entries.forEach(entry => {
      const el = document.createElement('div');
      el.className = `browser-item ${entry.is_dir ? 'dir' : entry.is_video ? 'video' : ''}`;

      if (entry.is_dir) {
        el.innerHTML = `<span>📁</span> <span>${esc(entry.name)}</span>`;
        el.onclick = () => browse(entry.path);
      } else {
        const checked = selectedFiles.has(entry.path);
        el.innerHTML = `
          <input type="checkbox" ${checked ? 'checked' : ''} style="accent-color:var(--accent2);cursor:pointer">
          <span>${entry.is_video ? '🎬' : '📄'}</span>
          <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(entry.name)}</span>
          <span class="size">${fmtBytes(entry.size)}</span>
        `;
        const cb = el.querySelector('input');
        cb.onchange = (e) => {
          e.target.checked ? selectedFiles.add(entry.path) : selectedFiles.delete(entry.path);
          updateAddSelectedBtn();
        };
        if (entry.is_video) {
          // Double-click to add immediately
          el.ondblclick = () => { addJobFromPath(entry.path); toast(`Added: ${entry.name}`); };
        }
      }
      list.appendChild(el);
    });
  } catch (err) {
    list.innerHTML = `<div style="padding:16px;color:var(--red);font-size:12px">${esc(err.message)}</div>`;
  }
}

function updateAddSelectedBtn() {
  const btn = document.getElementById('add-selected-btn');
  const n = selectedFiles.size;
  btn.disabled = n === 0;
  btn.textContent = n > 0 ? `Add ${n} File${n > 1 ? 's' : ''} to Queue` : 'Add Selected to Queue';
}

// ── File upload ────────────────────────────────────────────────────────────

async function uploadFiles(files) {
  for (const file of files) {
    const fd = new FormData();
    fd.append('file', file);
    toast(`Uploading ${file.name}…`);
    try {
      const r = await fetch(`${API}/api/upload`, { method: 'POST', body: fd });
      if (!r.ok) throw new Error((await r.json()).detail);
      const { path } = await r.json();
      await addJobFromPath(path);
    } catch (err) {
      toast(`Upload failed: ${err.message}`, 'error');
    }
  }
}

// ── Settings ───────────────────────────────────────────────────────────────

function readSettings() {
  settings.codec     = document.getElementById('s-codec').value;
  settings.quality   = document.getElementById('s-quality').value;
  settings.outputDir = document.getElementById('s-output-dir').value.trim() || '/data/output';
  settings.workers   = parseInt(document.getElementById('s-workers').value) || 2;
  settings.useGpu    = document.getElementById('s-gpu').checked;
}

async function applySettings() {
  readSettings();
  await fetch(`${API}/api/workers`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ count: settings.workers }),
  });
  toast('Settings applied');
}

// ── Toast ──────────────────────────────────────────────────────────────────

function toast(msg, type = 'success') {
  const container = document.getElementById('toast');
  const el = document.createElement('div');
  el.className = `toast-item ${type}`;
  el.textContent = msg;
  container.appendChild(el);
  setTimeout(() => el.remove(), 3500);
}

// ── Tab switching ──────────────────────────────────────────────────────────

function initTabs() {
  document.querySelectorAll('.tab-btn').forEach(btn => {
    btn.onclick = () => {
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
      document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
      btn.classList.add('active');
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add('active');
    };
  });
}

// ── Wire up event listeners ────────────────────────────────────────────────

function init() {
  initTabs();

  // Drop zone
  const zone = document.getElementById('drop-zone');
  const fileInput = document.getElementById('file-input');

  zone.onclick = () => fileInput.click();

  zone.ondragover = (e) => { e.preventDefault(); zone.classList.add('dragover'); };
  zone.ondragleave = () => zone.classList.remove('dragover');
  zone.ondrop = (e) => {
    e.preventDefault();
    zone.classList.remove('dragover');
    if (e.dataTransfer.files.length) uploadFiles([...e.dataTransfer.files]);
  };

  fileInput.onchange = () => {
    if (fileInput.files.length) uploadFiles([...fileInput.files]);
    fileInput.value = '';
  };

  // Browser
  document.getElementById('add-selected-btn').onclick = async () => {
    for (const path of selectedFiles) await addJobFromPath(path);
    selectedFiles.clear();
    updateAddSelectedBtn();
    browse(currentBrowsePath);
  };

  // Queue actions
  document.getElementById('clear-done-btn').onclick = clearDone;
  document.getElementById('cancel-all-btn').onclick = cancelAll;
  document.getElementById('save-settings-btn').onclick = applySettings;

  // Connect WebSocket
  connectWS();

  // Status poll — browse after first poll so we get the real input_dir
  pollStatus().then(() => browse(currentBrowsePath));
  setInterval(pollStatus, 8000);
}

document.addEventListener('DOMContentLoaded', init);
