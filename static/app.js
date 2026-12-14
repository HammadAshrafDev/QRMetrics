const $ = id => document.getElementById(id);
const canvas = $('canvas');           // image + finished regions (redrawn only when they change)
const ctx = canvas.getContext('2d');
const overlay = $('overlay');         // the box or polygon being drawn (cheap to redraw)
const octx = overlay.getContext('2d');
const state = {
  image: null, imageId: null, filename: '', mode: 'box', runs: [], activeRun: null,
  dragging: false, start: null, cursor: null, polygon: [], autoPrompted: false,
  pendingFormat: null, baseScale: 1, zoom: 1, internalDrag: false,
  decoders: loadDecoderChoice(), decoderInfo: [],
  standard: { mode: 'auto' }, standards: { active: 'auto', items: [] }, history: [], overlayQueued: false,
};
// Every change request carries this header; the server refuses cross-site posts without it.
const nativeFetch = window.fetch.bind(window);
window.fetch = async (url, options = {}) => {
  const method = (options.method || 'GET').toUpperCase();
  if (method !== 'GET') options.headers = { ...(options.headers || {}), 'X-QRMetrics': '1' };
  const res = await nativeFetch(url, options);
  if (res.status === 401) { window.location.href = '/login?next=/'; }
  return res;
};
function loadDecoderChoice() {
  try { const v = JSON.parse(localStorage.getItem('qrmetrics.decoders')); return Array.isArray(v) && v.length ? v : ['zxingcpp']; } catch { return ['zxingcpp']; }
}
const post = (url, body) => fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

// ------------------------------------------------------------------ helpers
function toast(message) {
  const el = $('toast');
  el.textContent = message;
  el.classList.add('show');
  setTimeout(() => el.classList.remove('show'), 2600);
}
function setWorking(on, text) {
  $('workingText').textContent = text || 'Running barcode tests…';
  $('working').classList.toggle('hidden', !on);
}
function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>'"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));
}
function formatNumber(value) { return Number(value || 0).toFixed(value >= 100 ? 1 : 3).replace(/\.0+$/, ''); }
function formatSigned(value) { const n = Number(value || 0); return `${n > 0 ? '+' : ''}${formatNumber(n)}`; }
function num(value, digits = 2) { return value === null || value === undefined ? '–' : Number(value).toFixed(digits); }
function pct(value) { return value === null || value === undefined ? '–' : `${Math.round(value * 100)}%`; }

function setMode(mode) {
  state.mode = mode; state.dragging = false; state.polygon = []; state.cursor = null;
  $('boxBtn').classList.toggle('active', mode === 'box');
  $('polygonBtn').classList.toggle('active', mode === 'polygon');
  $('hint').textContent = mode === 'box'
    ? 'Box mode: drag a box around the barcode, with a little white margin. Drop a new image anywhere to replace this one.'
    : 'Polygon mode: click the four corners of the barcode region.';
  draw();
}
function canvasPoint(event) {
  const r = overlay.getBoundingClientRect();
  return [Math.round((event.clientX - r.left) * canvas.width / r.width), Math.round((event.clientY - r.top) * canvas.height / r.height)];
}

// ------------------------------------------------------------------ canvas
const STATUS_COLOR = { good: '#43c983', warn: '#f0a23c', bad: '#ff6b60' };
function draw() {
  if (!state.image) return;
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(state.image, 0, 0);
  ctx.font = `bold ${Math.max(14, canvas.width / 90)}px sans-serif`;
  const width = Math.max(2, canvas.width / 700);
  regions().forEach((group, i) => {
    const active = group.runs.find(r => r.id === state.activeRun?.id);
    const run = active || group.runs[group.runs.length - 1];
    const color = STATUS_COLOR[run.verdict?.status] || '#f0a23c';
    ctx.strokeStyle = color; ctx.fillStyle = color;
    ctx.lineWidth = active ? width * 1.8 : width;
    if (run.kind === 'box') {
      const [a, b] = run.points;
      ctx.strokeRect(a[0], a[1], b[0] - a[0], b[1] - a[1]);
      ctx.fillText(String(i + 1), Math.min(a[0], b[0]) + 5, Math.min(a[1], b[1]) + 18);
    } else {
      path(ctx, run.points, true);
      ctx.fillText(String(i + 1), run.points[0][0] + 5, run.points[0][1] + 18);
    }
  });
  drawOverlay();
}
function drawOverlay() {
  state.overlayQueued = false;
  octx.clearRect(0, 0, overlay.width, overlay.height);
  octx.strokeStyle = '#ffe14d'; octx.fillStyle = '#ffe14d'; octx.lineWidth = Math.max(2, overlay.width / 700);
  if (state.dragging && state.cursor) octx.strokeRect(state.start[0], state.start[1], state.cursor[0] - state.start[0], state.cursor[1] - state.start[1]);
  if (state.polygon.length) {
    path(octx, state.cursor ? [...state.polygon, state.cursor] : state.polygon, false);
    state.polygon.forEach(p => { octx.beginPath(); octx.arc(p[0], p[1], 5, 0, Math.PI * 2); octx.fill(); });
  }
}
function queueOverlay() {
  if (state.overlayQueued) return;
  state.overlayQueued = true;
  requestAnimationFrame(drawOverlay);
}
function path(c, points, close) {
  c.beginPath(); c.moveTo(...points[0]);
  points.slice(1).forEach(p => c.lineTo(...p));
  if (close) c.closePath();
  c.stroke();
}
function applyZoom() {
  const shell = $('canvasShell');
  const width = Math.round(canvas.width * state.baseScale * state.zoom), height = Math.round(canvas.height * state.baseScale * state.zoom);
  const stage = $('stage');
  stage.style.width = width + 'px'; stage.style.height = height + 'px';
  stage.style.marginTop = Math.max(0, Math.round((shell.clientHeight - height - 32) / 2)) + 'px';
  $('zoomLabel').textContent = Math.round(state.zoom * 100) + '%';
}
function fitCanvas() {
  if (!state.image) return;
  const shell = $('canvasShell');
  const maxW = Math.max(300, shell.clientWidth - 32), maxH = Math.max(280, shell.clientHeight - 32);
  state.baseScale = Math.min(4, maxW / canvas.width, maxH / canvas.height);  // small crops are enlarged to fit
  state.zoom = 1; applyZoom(); shell.scrollLeft = 0; shell.scrollTop = 0;
}

// ------------------------------------------------------------------ loading images
function prepRun(data) {
  data.id = data.run_id; data.region_id = data.region_id || data.run_id;
  return data;
}
function loadUploaded(data, savedRuns = [], openRunId = null) {
  const image = new Image();
  image.onload = () => {
    const runs = savedRuns.map(prepRun);
    Object.assign(state, { image, imageId: data.image_id, filename: data.filename, runs, activeRun: runs.find(r => r.id === openRunId) || null, polygon: [], autoPrompted: false, pendingFormat: null, zoom: 1 });
    canvas.width = overlay.width = data.width; canvas.height = overlay.height = data.height;
    $('canvasShell').classList.remove('empty');
    fitCanvas();
    $('results').classList.add('hidden'); $('rerunBtn').disabled = true;
    renderRunList(); draw(); setWorking(false);
    if (state.activeRun) { showTab('regions'); renderResults(state.activeRun); }
    else toast('Image ready. Scroll to zoom, then draw a box around the barcode.');
  };
  image.onerror = () => { setWorking(false); toast('The image was fetched but could not be displayed.'); };
  image.src = data.image_url + '?v=' + Date.now();
}
async function upload(file) {
  if (!file || !(file.type.startsWith('image/') || /\.(png|jpe?g|bmp|tiff?|webp)$/i.test(file.name))) { toast('Please choose an image file.'); return; }
  const form = new FormData(); form.append('image', file);
  setWorking(true, 'Loading image…');
  try {
    const res = await fetch('/api/upload', { method: 'POST', body: form });
    const data = await res.json();
    if (!res.ok) throw Error(data.error);
    loadUploaded(data);
  } catch (error) { setWorking(false); toast(error.message); }
}
async function uploadUrl(url) {
  if (!/^https?:\/\//i.test(url || '')) { toast('The dropped item is not an image file or a public image URL.'); return; }
  setWorking(true, 'Fetching image…');
  try {
    const res = await fetch('/api/upload-url', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url }) });
    const data = await res.json();
    if (!res.ok) throw Error(data.error);
    loadUploaded(data);
  } catch (error) { setWorking(false); toast(error.message); }
}
function remoteUrlFromDrop(dt) {
  const html = dt.getData('text/html');
  if (html) {
    const image = new DOMParser().parseFromString(html, 'text/html').querySelector('img');
    if (image?.src?.startsWith('http')) return image.src;
  }
  const uri = dt.getData('text/uri-list').split('\n').find(line => line && !line.startsWith('#'));
  if (uri?.startsWith('http')) return uri.trim();
  const text = dt.getData('text/plain').trim();
  return text.startsWith('http') ? text : '';
}
function handleDrop(dt) {
  const file = [...(dt?.files || [])].find(f => f.type.startsWith('image/') || /\.(png|jpe?g|bmp|tiff?|webp)$/i.test(f.name));
  if (file) upload(file); else uploadUrl(remoteUrlFromDrop(dt));
}

// Drop anywhere: the browser must never open a dropped file itself.
let dragDepth = 0;
function isFileDrag(e) { return !state.internalDrag && [...(e.dataTransfer?.types || [])].some(t => t === 'Files' || t === 'text/uri-list' || t === 'text/html'); }
window.addEventListener('dragstart', () => { state.internalDrag = true; });
window.addEventListener('dragend', () => { state.internalDrag = false; });
window.addEventListener('dragenter', e => {
  e.preventDefault();
  if (!isFileDrag(e)) return;
  dragDepth++; document.body.classList.add('dragging');
});
window.addEventListener('dragover', e => {
  e.preventDefault();
  if (e.dataTransfer) e.dataTransfer.dropEffect = state.internalDrag ? 'none' : 'copy';
});
window.addEventListener('dragleave', e => {
  e.preventDefault();
  dragDepth = Math.max(0, dragDepth - 1);
  if (!dragDepth) document.body.classList.remove('dragging');
});
window.addEventListener('drop', e => {
  e.preventDefault();
  dragDepth = 0; document.body.classList.remove('dragging');
  if (state.internalDrag) { state.internalDrag = false; return; }
  handleDrop(e.dataTransfer);
});

// ------------------------------------------------------------------ drawing regions
overlay.addEventListener('mousedown', e => { if (!state.image || state.mode !== 'box') return; state.dragging = true; state.start = canvasPoint(e); state.cursor = state.start; });
overlay.addEventListener('mousemove', e => {
  if (state.dragging || (state.mode === 'polygon' && state.polygon.length)) { state.cursor = canvasPoint(e); queueOverlay(); }
});
window.addEventListener('mouseup', e => {
  if (!state.dragging) return;
  state.dragging = false;
  const end = canvasPoint(e);
  end[0] = Math.max(0, Math.min(canvas.width, end[0])); end[1] = Math.max(0, Math.min(canvas.height, end[1]));
  state.cursor = null; queueOverlay();
  if (Math.abs(end[0] - state.start[0]) < 3 || Math.abs(end[1] - state.start[1]) < 3) return;
  analyze('box', [state.start, end]);
});
overlay.addEventListener('click', e => {
  if (!state.image || state.mode !== 'polygon') return;
  state.polygon.push(canvasPoint(e)); queueOverlay();
  if (state.polygon.length === 4) { const points = [...state.polygon]; state.polygon = []; state.cursor = null; queueOverlay(); analyze('polygon', points); }
});
overlay.addEventListener('wheel', e => {
  if (!state.image) return;
  e.preventDefault();
  const shell = $('canvasShell'), before = overlay.getBoundingClientRect();
  const imageX = (e.clientX - before.left) / before.width, imageY = (e.clientY - before.top) / before.height;
  const oldZoom = state.zoom;
  state.zoom = Math.min(8, Math.max(1, state.zoom * (e.deltaY < 0 ? 1.2 : 1 / 1.2)));
  if (Math.abs(state.zoom - oldZoom) < 0.001) return;
  applyZoom();
  const after = overlay.getBoundingClientRect();
  shell.scrollLeft += after.left + imageX * after.width - e.clientX;
  shell.scrollTop += after.top + imageY * after.height - e.clientY;
}, { passive: false });

async function analyze(kind, points, opts = {}) {
  const settings = {
    barcode_format: opts.format ?? $('formatSelect').value,
    is_pure: opts.pure ?? $('pureToggle').checked,
    try_harder: opts.harder ?? $('harderToggle').checked,
    orientation: opts.orientation ?? $('orientationSelect').value,
    decoders: opts.decoders ?? state.decoders,
  };
  setWorking(true, settings.orientation === 'straighten' ? 'Straightening and running barcode tests…' : 'Running barcode tests…');
  try {
    const res = await post('/api/analyze', { image_id: state.imageId, kind, points, region_id: opts.region_id, standard: state.standard, ...settings });
    const data = await res.json();
    if (!res.ok) throw Error(data.error);
    prepRun(data); data.points = points;
    state.runs.push(data); state.activeRun = data;
    showTab('regions'); renderRunList(); renderResults(data); draw(); loadHistory();
    if (!opts.region_id) maybeOfferDetectedFormat(data);
  } catch (error) { toast(error.message); } finally { setWorking(false); }
}

// ------------------------------------------------------------------ regions and runs
function regions() {
  const groups = [];
  state.runs.forEach(run => {
    let g = groups.find(x => x.id === run.region_id);
    if (!g) { g = { id: run.region_id, runs: [] }; groups.push(g); }
    g.runs.push(run);
  });
  return groups;
}
function runPosition(run) {
  const groups = regions(), gi = groups.findIndex(g => g.id === run.region_id);
  return { region: gi + 1, run: gi < 0 ? 1 : groups[gi].runs.indexOf(run) + 1, runs: gi < 0 ? 1 : groups[gi].runs.length };
}
function settingsLabel(run) {
  const type = run.barcode_format === 'auto' ? 'Auto' : (run.barcode_format_label || run.barcode_format);
  return [type, run.orientation === 'straighten' ? `straighten only${run.straighten_deg ? ` (${run.straighten_deg}°)` : ''}` : '4 rotations',
    libLabel(run.decoders), run.try_harder ? 'try harder' : 'normal search', run.is_pure ? 'pure' : ''].filter(Boolean).join(' · ');
}
function libLabel(keys) {
  if (!keys || (keys.length === 1 && keys[0] === 'zxingcpp')) return '';
  return keys.map(k => (state.decoderInfo.find(d => d.key === k)?.label || k).split(' (')[0]).join(' + ');
}

// ------------------------------------------------------------------ run list
function renderRunList() {
  const list = $('runList'), groups = regions();
  $('runCount').textContent = groups.length;
  if (!groups.length) { list.innerHTML = '<p class="muted">Each region you draw appears here. Select one, change the settings at the top, then press “Run again” to test the same box again.</p>'; return; }
  list.innerHTML = '';
  groups.forEach((g, gi) => {
    const box = document.createElement('div');
    box.className = 'region-group';
    const q = g.runs[g.runs.length - 1].quality || {};
    box.innerHTML = `<div class="region-head"><b>Region ${gi + 1}</b><span>${escapeHtml(q.format || (q.kind === '1d' ? '1D barcode' : '2D code'))}${q.ppm ? ' · ' + num(q.ppm) + ' px/module' : ''}</span></div>`;
    g.runs.forEach((run, ri) => {
      const v = run.verdict || {};
      const button = document.createElement('button');
      button.className = 'run-item' + (run.id === state.activeRun?.id ? ' active' : '');
      const value = run.decoded_values?.[0];
      button.innerHTML = `<strong><i class="dot ${v.status || ''}"></i>Run ${ri + 1}: ${escapeHtml(v.title || '')}</strong>
        <div class="run-meta"><span>${escapeHtml(settingsLabel(run))}</span><span>${run.success_count}/${run.attempts.length}</span></div>
        ${value ? `<div class="run-formats">${escapeHtml(value.text).slice(0, 60)}</div>` : ''}`;
      button.onclick = () => { state.activeRun = run; renderRunList(); renderResults(run); draw(); };
      box.appendChild(button);
    });
    list.appendChild(box);
  });
}

// ------------------------------------------------------------------ history (saved on disk by the server)
function showTab(which) {
  $('tabRegions').classList.toggle('active', which === 'regions');
  $('tabHistory').classList.toggle('active', which === 'history');
  $('runList').classList.toggle('hidden', which !== 'regions');
  $('historyList').classList.toggle('hidden', which !== 'history');
}
async function loadHistory() {
  try { state.history = (await (await fetch('/api/history')).json()).items || []; } catch { state.history = []; }
  renderHistory();
}
function renderHistory() {
  const list = $('historyList'), byImage = [];
  state.history.forEach(item => {
    let g = byImage.find(x => x.image_id === item.image_id);
    if (!g) { g = { image_id: item.image_id, filename: item.filename, items: [], exists: item.image_exists }; byImage.push(g); }
    g.items.push(item);
  });
  $('historyCount').textContent = byImage.length;
  if (!byImage.length) { list.innerHTML = '<p class="muted">Saved runs appear here, also after you close the app.</p>'; return; }
  list.innerHTML = '';
  byImage.forEach(g => {
    const box = document.createElement('div');
    box.className = 'region-group';
    const when = new Date(g.items[0].created);
    box.innerHTML = `<div class="region-head"><b title="${escapeHtml(g.filename)}">${escapeHtml(g.filename || 'image')}</b><span>${when.toLocaleDateString(undefined, { day: 'numeric', month: 'short' })} ${when.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })} · ${g.items.length} run${g.items.length === 1 ? '' : 's'}</span><button class="link-btn" title="Remove this image's runs from history">Remove</button></div>`;
    box.querySelector('.link-btn').onclick = async () => {
      if (!confirm(`Remove ${g.items.length} saved run(s) for ${g.filename || 'this image'} from history? Their images are deleted.`)) return;
      await post('/api/reset', { run_ids: g.items.map(i => i.run_id) });
      if (state.imageId === g.image_id) { state.runs = state.runs.filter(r => !g.items.some(i => i.run_id === r.id)); if (!state.runs.includes(state.activeRun)) { state.activeRun = null; $('results').classList.add('hidden'); } renderRunList(); draw(); }
      loadHistory();
    };
    g.items.slice().reverse().forEach(item => {
      const button = document.createElement('button');
      button.className = 'run-item' + (item.run_id === state.activeRun?.id ? ' active' : '');
      button.innerHTML = `<strong><i class="dot ${item.status || ''}"></i>${escapeHtml(item.title || '')}</strong>
        <div class="run-meta"><span>${escapeHtml(item.settings)}</span><span>${item.ppm ? num(item.ppm) + ' px/module' : ''}</span></div>
        ${item.value ? `<div class="run-formats">${escapeHtml(item.value).slice(0, 60)}</div>` : ''}`;
      button.onclick = () => openSaved(item.image_id, item.run_id);
      box.appendChild(button);
    });
    list.appendChild(box);
  });
}
async function openSaved(imageId, runId) {
  if (state.imageId === imageId) {
    const run = state.runs.find(r => r.id === runId);
    if (run) { state.activeRun = run; showTab('regions'); renderRunList(); renderResults(run); draw(); return; }
  }
  setWorking(true, 'Opening saved runs…');
  try {
    const res = await fetch(`/api/image-info/${imageId}`), data = await res.json();
    if (!res.ok) throw Error(data.error);
    loadUploaded(data, data.runs, runId);
  } catch (error) { setWorking(false); toast(error.message); }
}

// ------------------------------------------------------------------ results
function renderResults(run) {
  $('results').classList.remove('hidden');
  const q = run.quality || {}, v = run.verdict || {};
  const pos = runPosition(run);
  $('resultTitle').textContent = `Region ${pos.region} · run ${pos.run}${pos.runs > 1 ? ' of ' + pos.runs : ''} · ${run.kind === 'box' ? 'box' : 'polygon'}`;
  $('resultMeta').textContent = `${settingsLabel(run)} · ${run.success_count} of ${run.attempts.length} decode tests passed · ${formatNumber(run.run_performance.elapsed_ms)} ms`;
  $('rerunBtn').disabled = false;
  renderVerdict(run, q, v);
  renderMeasurements(q, v);
  renderTreatments(run);
  renderLibraries(run);
  $('libraryFilter').innerHTML = '<option value="all">All libraries</option>' + (run.libraries || []).map(l => `<option value="${escapeHtml(l.key)}">${escapeHtml(l.label)}</option>`).join('');

  $('successCount').textContent = run.success_count; $('maxBarcodeCount').textContent = run.max_barcodes_found || 0; $('failureCount').textContent = run.failure_count;
  $('runTime').textContent = formatNumber(run.run_performance.elapsed_ms); $('runMemory').textContent = formatSigned(run.run_performance.rss_delta_mb);
  $('detectedFormats').innerHTML = run.detected_formats.length ? run.detected_formats.map(f => `<span class="format-pill">${escapeHtml(f)}</span>`).join('') : '<span class="format-pill none">None detected</span>';
  $('detectedFormatFilter').innerHTML = '<option value="all">All formats</option>' + run.detected_formats.map(f => `<option value="${escapeHtml(f)}">${escapeHtml(f)}</option>`).join('');
  $('attemptSummary').textContent = `${run.success_count} succeeded, ${run.failure_count} failed`;
  $('dlSuccessBtn').textContent = `Download all ${run.success_count} successful images`; $('dlSuccessBtn').disabled = !run.success_count;
  $('dlFailedBtn').textContent = `Download all ${run.failure_count} failed images`; $('dlFailedBtn').disabled = !run.failure_count;
  // the matrix and the 120 attempt cards are heavy: build them only when their section is opened
  state.lazy = { matrix: false, attempts: false };
  $('matrixSection').open && renderLazy('matrix');
  $('attemptSection').open && renderLazy('attempts');
  $('results').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

const STATUS_ICON = { good: '✓', warn: '!', bad: '✕', info: 'i' };

function renderVerdict(run, q, v) {
  const values = run.decoded_values || [];
  const decoded = values.length
    ? values.map(d => `<div class="decoded-value"><span>${escapeHtml(d.format)}</span><b>${escapeHtml(d.text || '(binary data)')}</b>${run.verdict?.status === 'warn' ? '<em>read only after processing: check the value</em>' : ''}${window.EXPECTED_VALUE ? (d.text === window.EXPECTED_VALUE ? '<em class="match">matches expected</em>' : '<em class="mismatch">does not match expected</em>') : ''}</div>`).join('')
    : '';
  const checks = (v.checks || []).map(c => `
    <div class="check ${c.status}">
      <span class="check-icon">${STATUS_ICON[c.status] || ''}</span>
      <div class="check-main"><b>${escapeHtml(c.label)}</b><span>${escapeHtml(c.explain)}</span></div>
      <div class="check-value"><b>${escapeHtml(c.value)}</b>${c.need ? `<span>target ${escapeHtml(c.need)}</span>` : ''}</div>
    </div>`).join('');
  const fixes = (v.fixes || []).length
    ? `<div class="fixes"><b>What to try</b><ul>${v.fixes.map(f => `<li>${escapeHtml(f)}</li>`).join('')}</ul></div>` : '';
  const kind = q.kind === '1d' ? '1D barcode' : '2D code';
  const source = { decoded: 'from the decoded result', selected: 'from the selected type', guessed: 'guessed from the image' }[q.kind_source] || '';
  const std = v.standard || {};
  const stdLine = `<p class="standard-line">Standard: <b>${escapeHtml(v.target_set || 'Auto')}</b> · ${v.meets_standard ? '<span class="pass">meets it</span>' : '<span class="fail">below it</span>'}${std.mode === 'custom' ? ` (≥ ${std.min_ppm} px/module, σ ≤ ${std.max_sigma})` : ''}</p>`;
  $('verdict').className = `verdict ${v.status || ''}`;
  $('verdict').innerHTML = `
    <div class="verdict-head">
      <span class="verdict-icon">${STATUS_ICON[v.status] || ''}</span>
      <div><h3>${escapeHtml(v.title || 'No result')}</h3><p>${escapeHtml(v.reason || '')}</p>
      <small>${escapeHtml(q.format || kind)}${source ? ' · type ' + escapeHtml(source) : ''}</small></div>
    </div>
    ${decoded ? `<div class="decoded-values">${decoded}</div>` : ''}
    ${stdLine}
    <div class="checks">${checks}</div>
    ${fixes}
    ${rulesHtml(run, v)}`;
}

function rulesHtml(run, v) {
  const r = v.rules || {};
  const rows = (v.checks || []).filter(c => c.rule).map(c => `<tr><td><b>${escapeHtml(c.label)}</b></td><td>${escapeHtml(c.rule)}</td><td class="r-${c.status}">${{ good: 'PASS', warn: 'MARGINAL', bad: 'FAIL', info: 'INFO' }[c.status] || ''}</td></tr>`).join('');
  return `<details class="rules"><summary>How this result was decided</summary>
    <ol>
      <li><b>Verdict.</b> ${escapeHtml(r.title || '')} This run: ${run.success_count} of ${run.attempts.length} decode tests read a code.</li>
      <li><b>Pass.</b> ${escapeHtml(r.pass || '')}</li>
      <li><b>Standard.</b> ${escapeHtml(r.meets || '')} Judged against “${escapeHtml(v.target_set || '')}”.</li>
    </ol>
    <table class="rule-table"><thead><tr><th>Check</th><th>Rule</th><th>Result</th></tr></thead><tbody>${rows}</tbody></table>
  </details>`;
}

function renderMeasurements(q, v) {
  if (!q.ok) { $('measurements').innerHTML = `<p class="muted">${escapeHtml(q.error || 'No measurements.')}</p>`; $('measureSummary').textContent = ''; return; }
  const passed = (v.targets || []).filter(t => t.pass).map(t => t.name);
  $('measureSummary').textContent = v.targets?.length ? (passed.length ? `meets target ${passed.join(', ')}` : 'meets no target') : '';
  const rows = [];
  const add = (label, value, note) => rows.push(`<div class="m-row"><b>${escapeHtml(label)}</b><span>${escapeHtml(value)}</span>${note ? `<small>${escapeHtml(note)}</small>` : ''}</div>`);
  add('Symbology', `${q.format || (q.kind === '1d' ? '1D barcode' : '2D code')}${q.modules ? ` (${q.modules} modules)` : ''}`, { decoded: 'from the decoded result', selected: 'from the selected type', guessed: 'guessed from the image structure' }[q.kind_source]);
  if (q.width_px) add('Barcode width', `${q.width_px} px`);
  add('Pixels per module', q.ppm ? `${num(q.ppm)} px` : 'not measurable', q.method?.ppm);
  add('Blur sigma', q.sigma !== null && q.sigma !== undefined ? `${num(q.sigma)} px` : 'not measurable', q.method?.sigma);
  if (q.sigma_fit !== null && q.sigma_fit !== undefined && q.sigma_edge !== null && q.sigma_edge !== undefined) add('Blur sigma (edge method)', `${num(q.sigma_edge)} px`, 'cross-check of the model fit');
  add('Edge width 10–90%', q.edge_width_px ? `${num(q.edge_width_px, 1)} px` : '–', 'edge width = 2.563 × sigma');
  add('Grey levels', `dark ~${q.bar_level ?? q.dark_level}, light ~${q.space_level ?? q.white_level} of 255`, `region contrast ${pct(q.contrast)}`);
  if (q.narrow_min !== null && q.narrow_min !== undefined) add(q.kind === '1d' ? 'Narrow spaces' : 'Single modules', `weakest ${pct(q.narrow_min)}, median ${pct(q.narrow_median)} of full contrast`, 'below 50% the gap falls under the black/white threshold');
  if (q.quiet_zone) add('Quiet zone', `left ${num(q.quiet_zone.left_modules, 1)}, right ${num(q.quiet_zone.right_modules, 1)} modules`, `needs ${q.quiet_zone.needed_modules}${q.quiet_zone.left_hits_box || q.quiet_zone.right_hits_box ? '; a side reached your box edge' : ''}`);
  add('Rotation', `${num(q.rotation_deg, 1)}°`);
  add('Glare', `${(q.glare_fraction * 100).toFixed(1)}% of pixels saturated`);
  add('Decode (region)', (q.decoded || []).length ? q.decoded.map(d => `${d.format}: ${d.text}`).join('; ') : 'no decode', 'ZXing on the original region, all rotations');
  if (q.decoded_upright) add('Decode (upright)', q.decoded_upright.length ? q.decoded_upright.map(d => `${d.format}: ${d.text}`).join('; ') : 'no decode', 'deskewed crop, like the production OBB path');
  const targets = (v.targets || []).length ? `
    <h4>Targets · ${escapeHtml(v.target_set)}</h4>
    <table class="targets"><thead><tr><th></th><th>Target</th><th>Pixels per module</th><th>Blur sigma</th></tr></thead><tbody>
    ${v.targets.map(t => `<tr class="${t.pass ? 'pass' : 'fail'}"><td><b>${t.pass ? 'PASS' : 'FAIL'}</b></td><td>${t.name}: ${escapeHtml(t.label)}</td>
      <td class="${t.ppm_ok ? '' : 'x'}">≥ ${t.min_ppm} (have ${num(q.ppm)})</td><td class="${t.sigma_ok ? '' : 'x'}">≤ ${t.max_sigma} (have ${num(q.sigma)})</td></tr>`).join('')}
    </tbody></table>` : '<p class="muted">Targets need both pixels per module and blur to be measurable.</p>';
  $('measurements').innerHTML = `<div class="m-grid">${rows.join('')}</div>${targets}`;
}

function renderTreatments(run) {
  const list = run.working_treatments || [];
  $('treatmentSummary').textContent = list.length ? `${list.length} of ${run.table.length} treatments` : 'none';
  $('treatments').innerHTML = list.length
    ? `<p class="muted">Fastest first. If only heavy treatments work, the image is marginal and will fail on the line.</p><ul class="treatment-list">${list.map(t => `<li><b>${escapeHtml(t.name)}</b><span>${escapeHtml(t.angles.join(', '))}</span></li>`).join('')}</ul>`
    : '<p class="muted">No image treatment made this region decode.</p>';
}

function renderLibraries(run) {
  const libs = run.libraries || [];
  const skipped = run.skipped_decoders || [];
  if (!libs.length) { $('libCompare').innerHTML = '<p class="muted">This run was made before library comparison existed.</p>'; $('libCompareSummary').textContent = ''; return; }
  const best = Math.max(...libs.map(l => l.passed));
  $('libCompareSummary').textContent = libs.length > 1 ? `${libs.length} libraries · best ${best}/${libs[0].tests}` : `${libs[0].label} only · choose more under Libraries at the top`;
  const rows = libs.map(l => `<tr class="${l.passed === best && best > 0 ? 'best' : ''}">
    <td><b>${escapeHtml(l.label)}</b></td>
    <td><div class="lib-bar"><i style="width:${l.tests ? l.passed / l.tests * 100 : 0}%"></i></div><span class="mono">${l.passed}/${l.tests}</span></td>
    <td>${l.raw ? '<span class="pass">read it</span>' : '<span class="fail">no</span>'}</td>
    <td class="mono">${num(l.median_ms, 1)} ms</td><td class="mono">${l.fastest_ok_ms === null ? '–' : num(l.fastest_ok_ms, 1) + ' ms'}</td><td class="mono">${num(l.total_ms / 1000, 2)} s</td>
    <td>${l.values.length ? l.values.map(v => escapeHtml(v)).join('<br>') : '<span class="muted">nothing</span>'}</td></tr>`).join('');
  $('libCompare').innerHTML = `<div class="table-wrap"><table class="lib-table"><thead><tr><th>Library</th><th>Tests passed</th><th>Original image</th><th>Median decode</th><th>Fastest success</th><th>Total decode time</th><th>Values read</th></tr></thead><tbody>${rows}</tbody></table></div>
    ${skipped.length ? `<p class="muted">Not run: ${skipped.map(s => `${escapeHtml(s.label)} (${escapeHtml(s.reason)})`).join('; ')}.</p>` : ''}
    <p class="muted">Same image treatments and turns for every library. Try harder and Pure barcode only change ZXing-C++. Libraries can report the same code differently: for example OpenCV reads an EAN-13 that starts with 0 as a 12-digit UPC-A.</p>`;
}

// ------------------------------------------------------------------ decoder libraries
async function loadDecoders() {
  try { state.decoderInfo = (await (await fetch('/api/decoders')).json()).items || []; } catch { state.decoderInfo = []; }
  state.decoders = state.decoders.filter(k => state.decoderInfo.some(d => d.key === k && d.available));
  if (!state.decoders.length) state.decoders = ['zxingcpp'];
  renderDecoderPicker();
}
function renderDecoderPicker() {
  $('libList').innerHTML = state.decoderInfo.map(d => `<label class="lib-option ${d.available ? '' : 'off'}" title="${escapeHtml(d.available ? d.note : 'Not installed: ' + d.reason)}">
    <input type="checkbox" value="${escapeHtml(d.key)}" ${state.decoders.includes(d.key) ? 'checked' : ''} ${d.available ? '' : 'disabled'}>
    <span><b>${escapeHtml(d.label)}</b><small>${escapeHtml(d.available ? d.note : 'Not installed on this computer. See the README.')}</small><small>Reads: ${escapeHtml(d.formats)} · ${escapeHtml(d.license)}</small></span></label>`).join('');
  $('libSummary').textContent = state.decoders.length === 1 ? (state.decoderInfo.find(d => d.key === state.decoders[0])?.label || 'ZXing-C++') : `${state.decoders.length} libraries`;
  $('libList').querySelectorAll('input').forEach(box => box.onchange = () => {
    const keys = [...$('libList').querySelectorAll('input:checked')].map(b => b.value);
    if (!keys.length) { box.checked = true; toast('Keep at least one library.'); return; }
    state.decoders = keys; localStorage.setItem('qrmetrics.decoders', JSON.stringify(keys)); renderDecoderPicker();
  });
}
document.addEventListener('click', e => { const p = $('libPicker'); if (p.open && !p.contains(e.target)) p.open = false; });

function renderLazy(which) {
  const run = state.activeRun;
  if (!run || state.lazy?.[which]) return;
  state.lazy[which] = true;
  if (which === 'matrix') renderMatrix(run); else renderAttemptLists(run);
}
function renderMatrix(run) {
  const table = $('matrix');
  const angles = (run.table[0]?.cells || []).map(c => `<th>${escapeHtml(c.angle)}</th>`).join('');
  table.innerHTML = `<thead><tr><th>Preprocessing configuration</th><th>Prep time</th><th>Prep RSS Δ</th><th>Output</th>${angles}</tr></thead>`;
  const body = document.createElement('tbody');
  run.table.forEach(row => {
    const p = row.preprocessing, tr = document.createElement('tr');
    tr.innerHTML = `<td>${escapeHtml(row.stage)}</td><td>${formatNumber(p.preprocess_ms)} ms</td><td>${formatSigned(p.rss_delta_mb)} MB</td><td>${formatNumber(p.output_mb)} MB</td>` +
      row.cells.map(cell => `<td class="${cell.success ? 'ok' : 'fail'}">${cell.success ? `✓ ${cell.barcode_count} found` : '✕ Failed'}<small>ZXing ${formatNumber(cell.performance.decode_ms)} ms<br>Total ${formatNumber(cell.performance.total_ms)} ms<br>${formatSigned(cell.performance.configuration_rss_delta_mb)} MB RSS Δ</small></td>`).join('');
    body.appendChild(tr);
  });
  table.appendChild(body);
}

function filteredAttempts(run, success) {
  const terms = $('stepFilter').value.toLowerCase().split(/[\s,]+/).filter(Boolean), status = $('statusFilter').value, format = $('detectedFormatFilter').value, minBarcodes = Math.max(0, Number($('minimumBarcodeFilter').value) || 0);
  if ((status === 'success' && !success) || (status === 'failure' && success)) return [];
  return run.attempts.filter(a => a.success === success).filter(a => {
    const text = (a.stage + ' ' + a.angle + ' ' + a.flags['Image treatment']).toLowerCase();
    const lib = $('libraryFilter').value;
    if (lib !== 'all' && (a.decoder || 'zxingcpp') !== lib) return false;
    return terms.every(term => text.includes(term)) && (format === 'all' || a.results.some(r => r.format === format)) && a.barcode_count >= minBarcodes;
  });
}
function renderAttemptLists(run) {
  const successful = filteredAttempts(run, true), failed = filteredAttempts(run, false), sort = $('successSort').value;
  successful.sort(sort === 'time' ? (a, b) => a.performance.total_ms - b.performance.total_ms : (a, b) => b.barcode_count - a.barcode_count || a.performance.total_ms - b.performance.total_ms);
  $('successBadge').textContent = `${successful.length} · ${sort === 'time' ? 'fastest first' : 'most complete first'}`;
  $('failureBadge').textContent = failed.length;
  renderAttempts(successful, $('successGrid'), true);
  renderAttempts(failed, $('failureGrid'), false);
}
function renderAttempts(attempts, container, success) {
  container.innerHTML = '';
  if (!attempts.length) { container.innerHTML = `<p class="muted">No ${success ? 'successful' : 'failed'} attempts match the filters.</p>`; return; }
  attempts.forEach((a, index) => {
    const card = document.createElement('details');
    card.className = 'attempt-card';
    const p = a.performance, formats = [...new Set(a.results.map(r => r.format))], barcodeCount = a.barcode_count ?? a.results.length;
    const decoded = a.results.map(r => `<div class="decoded"><b>${escapeHtml(r.text || '(binary data)')}</b><br>Detected: ${escapeHtml(r.format)} · orientation: ${r.orientation}°<br>Raw bytes: ${escapeHtml(r.raw_hex)}</div>`).join('');
    const performance = `<div class="performance"><b>${formatNumber(p.total_ms)} ms total</b><span>Preprocess ${formatNumber(p.preprocess_ms)} ms</span><span>Rotate ${formatNumber(p.rotation_ms)} ms</span><span>ZXing ${formatNumber(p.decode_ms)} ms</span><span>Prep RSS Δ ${formatSigned(p.preprocess_rss_delta_mb)} MB</span><span>Decode RSS Δ ${formatSigned(p.configuration_rss_delta_mb)} MB</span><span>Process RSS ${formatNumber(p.rss_after_mb)} MB</span><span>Image buffer ${formatNumber(p.output_mb)} MB</span></div>`;
    const flags = Object.entries(a.flags).map(([k, v]) => `<div class="config-row"><b>${escapeHtml(k)}</b><span>${escapeHtml(String(v))}</span></div>`).join('');
    const rank = success ? `<span class="rank">${index + 1}</span>` : '';
    card.innerHTML = `<summary><img loading="lazy" draggable="false" src="${a.image_url}" alt="${escapeHtml(a.stage)}"><div class="card-summary"><div class="summary-heading"><h3>${rank}${escapeHtml(a.stage)}</h3><span class="barcode-count ${success ? 'found' : 'none'}">${barcodeCount} barcode${barcodeCount === 1 ? '' : 's'}</span></div><p class="summary-time">${formatNumber(p.total_ms)} ms total · ZXing ${formatNumber(p.decode_ms)} ms</p><p>${escapeHtml(a.flags['Image treatment'])}</p><p>${formats.length ? 'Detected: ' + escapeHtml(formats.join(', ')) : 'No barcode detected'} · ${escapeHtml(a.angle)}</p><a class="tool small dl" href="${a.image_url}" download="${escapeHtml(a.filename)}" title="Download this image">⬇ Download image</a></div></summary><div class="attempt-body"><img loading="lazy" draggable="false" src="${a.image_url}" alt="Expanded ${escapeHtml(a.stage)}">${decoded}${performance}<div class="flags">${flags}</div></div>`;
    container.appendChild(card);
  });
}

function maybeOfferDetectedFormat(run) {
  if (run.barcode_format !== 'auto' || state.autoPrompted || !run.success_count) return;
  const detected = run.attempts.flatMap(a => a.results).find(r => r.format_key);
  if (!detected) return;
  state.autoPrompted = true; state.pendingFormat = detected.format_key;
  $('formatDialogTitle').textContent = `ZXing found ${detected.format}`;
  $('formatDialogText').textContent = `Would you like future regions to search only for ${detected.format}? This is faster and makes the recommendation more specific. The completed run will remain unchanged.`;
  $('useFormatBtn').textContent = `Use ${detected.format}`;
  $('formatDialog').showModal();
}

// ------------------------------------------------------------------ actions
async function downloadImages(run, only) {
  if (!run) return;
  const pos = runPosition(run), base = (state.filename || 'image').replace(/\.[^.]+$/, '');
  const name = `${base}_region${pos.region}_run${pos.run}_${only}`;
  const res = await post('/api/download', { run_ids: [run.id], only, name });
  if (!res.ok) { const data = await res.json(); toast(data.error); return; }
  const blob = await res.blob(), url = URL.createObjectURL(blob), a = document.createElement('a');
  a.href = url; a.download = name + '.zip'; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function reset() {
  if (!state.runs.length) return;
  state.runs = []; state.activeRun = null; state.polygon = [];
  $('rerunBtn').disabled = true;
  renderRunList(); $('results').classList.add('hidden'); draw(); toast('Cleared from the screen. Earlier runs are still in History.');
}
function updateReaderControls() { $('pureState').textContent = $('pureToggle').checked ? 'ON' : 'OFF'; $('harderState').textContent = $('harderToggle').checked ? 'ON' : 'OFF'; }

$('openBtn').onclick = () => $('fileInput').click();
$('emptyState').onclick = () => $('fileInput').click();
$('fileInput').onchange = e => { upload(e.target.files[0]); e.target.value = ''; };
$('boxBtn').onclick = () => setMode('box');
$('polygonBtn').onclick = () => setMode('polygon');
$('fitBtn').onclick = fitCanvas;
$('dlSuccessBtn').onclick = () => downloadImages(state.activeRun, 'success');
$('dlFailedBtn').onclick = () => downloadImages(state.activeRun, 'failed');
$('rerunBtn').onclick = () => {
  const run = state.activeRun;
  if (!run) return;
  analyze(run.kind, run.points, { region_id: run.region_id });
};
$('tabRegions').onclick = () => showTab('regions');
document.addEventListener('click', e => { if (e.target.closest('a.dl')) e.stopPropagation(); }, true);
$('standardForm').addEventListener('submit', e => e.preventDefault());
if ($('logoutBtn')) $('logoutBtn').onclick = async () => { await post('/logout', {}); window.location.href = '/login'; };
$('tabHistory').onclick = () => { showTab('history'); loadHistory(); };
$('helpBtn').onclick = () => $('helpDialog').showModal();
$('helpClose').onclick = () => $('helpDialog').close();
$('helpDialog').querySelectorAll('.help-nav a').forEach(a => a.onclick = e => { e.preventDefault(); $('helpDialog').querySelector(a.getAttribute('href')).scrollIntoView({ behavior: 'smooth', block: 'start' }); });
$('resetBtn').onclick = reset;
$('keepAutoBtn').onclick = () => $('formatDialog').close();
$('useFormatBtn').onclick = () => { if (state.pendingFormat) $('formatSelect').value = state.pendingFormat; $('formatDialog').close(); toast('Future runs will use the detected barcode type.'); };
['pureToggle', 'harderToggle'].forEach(id => $(id).addEventListener('change', updateReaderControls));
['stepFilter', 'statusFilter', 'libraryFilter', 'detectedFormatFilter', 'minimumBarcodeFilter', 'successSort'].forEach(id => $(id).addEventListener('input', () => { if (state.activeRun) renderAttemptLists(state.activeRun); }));
$('clearFiltersBtn').onclick = () => { $('stepFilter').value = ''; $('libraryFilter').value = 'all'; $('statusFilter').value = 'all'; $('detectedFormatFilter').value = 'all'; $('minimumBarcodeFilter').value = '0'; $('successSort').value = 'count'; if (state.activeRun) renderAttemptLists(state.activeRun); };
updateReaderControls();
let resizeTimer;
window.addEventListener('resize', () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => { if (state.image) fitCanvas(); }, 120); });
$('matrixSection').addEventListener('toggle', e => { if (e.target.open) renderLazy('matrix'); });
$('attemptSection').addEventListener('toggle', e => { if (e.target.open) renderLazy('attempts'); });
$('exportBtn').onclick = () => { if (state.activeRun) window.open(`/api/report/${state.activeRun.id}`, '_blank'); };

// ------------------------------------------------------------------ standards (saved on disk by the server)
const STD_FIELDS = { stdName: 'name', stdNotes: 'notes', stdType: 'code_type', stdText: 'expected_text', stdPpm: 'min_ppm', stdSigma: 'max_sigma', stdContrast: 'min_contrast', stdWhite: 'min_white', stdNarrow: 'min_narrow', stdQuiet: 'min_quiet' };
const NUMERIC = new Set(['min_ppm', 'max_sigma', 'min_contrast', 'min_white', 'min_narrow', 'min_quiet']);
const NEW_STANDARD = { mode: 'custom', name: '', notes: '', code_type: 'any', expected_text: '', min_ppm: 2.0, max_sigma: 0.9, min_contrast: 40, min_white: 170, min_narrow: 50, min_quiet: 7 };
let editingId = null;
function activeStandard() { return state.standards.items.find(s => s.id === state.standards.active) || { id: 'auto', mode: 'auto', name: 'Auto' }; }
function showStandardName() { $('standardName').textContent = activeStandard().name; }
async function loadStandards() {
  try { state.standards = await (await fetch('/api/standards')).json(); } catch { /* keep Auto */ }
  state.standard = activeStandard(); showStandardName();
}
async function saveStandards() {
  const res = await fetch('/api/standards', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(state.standards) });
  if (res.ok) state.standards = await res.json();
}
function stdSummary(s) {
  if (s.mode !== 'custom') return 'targets for the detected code type';
  const type = s.code_type && s.code_type !== 'any' ? $('stdType').querySelector(`option[value="${s.code_type}"]`)?.textContent + ' · ' : '';
  return `${type}≥ ${s.min_ppm} px/module · σ ≤ ${s.max_sigma}`;
}
function renderStdList() {
  $('stdList').innerHTML = '';
  state.standards.items.forEach(s => {
    const li = document.createElement('li');
    li.className = (s.id === editingId ? 'editing ' : '') + (s.id === state.standards.active ? 'active' : '');
    li.innerHTML = `<b>${escapeHtml(s.name)}</b>${s.id === state.standards.active ? '<em>in use</em>' : ''}<span>${escapeHtml(stdSummary(s))}</span>`;
    li.onclick = () => { if (s.id !== editingId) editStandard(s.id); };
    $('stdList').appendChild(li);
  });
}
function editStandard(id) {
  editingId = id;
  const s = state.standards.items.find(x => x.id === id) || {};
  const auto = s.mode !== 'custom';
  Object.entries(STD_FIELDS).forEach(([field, key]) => {
    $(field).value = auto && key !== 'name' && key !== 'notes' ? '' : (s[key] ?? (key === 'code_type' ? 'any' : ''));
    $(field).disabled = auto;
  });
  $('stdAutoNote').classList.toggle('hidden', !auto);
  $('stdDelete').disabled = auto; $('stdSave').disabled = auto;
  renderStdList();
}
function readForm() {
  const s = state.standards.items.find(x => x.id === editingId);
  if (!s || s.mode !== 'custom') return s;
  if (!$('standardForm').reportValidity()) return null;
  Object.entries(STD_FIELDS).forEach(([field, key]) => { s[key] = NUMERIC.has(key) ? ($(field).value === '' ? null : Number($(field).value)) : $(field).value.trim(); });
  s.name = s.name || 'Untitled standard';
  return s;
}
async function rejudgeAll() {
  await Promise.all(state.runs.map(async run => {
    const res = await post('/api/verdict', { run_id: run.id, standard: state.standard });
    if (res.ok) run.verdict = (await res.json()).verdict;
  }));
  renderRunList(); draw(); loadHistory();
  if (state.activeRun) { renderVerdict(state.activeRun, state.activeRun.quality || {}, state.activeRun.verdict || {}); renderMeasurements(state.activeRun.quality || {}, state.activeRun.verdict || {}); }
}
$('standardBtn').onclick = async () => { await loadStandards(); editStandard(state.standards.active); $('standardDialog').showModal(); };
$('stdClose').onclick = () => $('standardDialog').close();
$('stdNew').onclick = () => {
  const s = { ...NEW_STANDARD, id: 'std-' + Date.now().toString(36), name: 'New standard' };
  state.standards.items.push(s); editStandard(s.id); $('stdName').select();
};
$('stdDuplicate').onclick = () => {
  const src = readForm(); if (!src) return;
  const copy = src.mode === 'custom' ? { ...src } : { ...NEW_STANDARD };
  Object.assign(copy, { id: 'std-' + Date.now().toString(36), name: `${src.name} (copy)`, builtin: false });
  state.standards.items.push(copy); editStandard(copy.id);
};
$('stdDelete').onclick = async () => {
  const s = state.standards.items.find(x => x.id === editingId);
  if (!s || s.mode !== 'custom' || !confirm(`Delete the standard “${s.name}”?`)) return;
  state.standards.items = state.standards.items.filter(x => x.id !== s.id);
  const wasActive = state.standards.active === s.id;
  if (wasActive) state.standards.active = 'auto';
  await saveStandards(); editStandard(state.standards.active);
  if (wasActive) { state.standard = activeStandard(); showStandardName(); rejudgeAll(); }
};
$('stdSave').onclick = async () => {
  if (!readForm()) return;
  await saveStandards(); renderStdList(); toast('Standard saved.');
  if (editingId === state.standards.active) { state.standard = activeStandard(); showStandardName(); rejudgeAll(); }
};
$('stdUse').onclick = async () => {
  if (!readForm()) return;
  state.standards.active = editingId;
  await saveStandards();
  state.standard = activeStandard(); showStandardName();
  $('standardDialog').close();
  await rejudgeAll();
  toast(`Now judging against “${state.standard.name}”.`);
};
['stdName', 'stdPpm', 'stdSigma'].forEach(id => $(id).addEventListener('input', () => {
  const li = $('stdList').querySelector('li.editing span'); if (li && id !== 'stdName') return;
  const b = $('stdList').querySelector('li.editing b'); if (b && id === 'stdName') b.textContent = $('stdName').value || 'Untitled standard';
}));
loadDecoders(); loadStandards(); loadHistory();
window.addEventListener('keydown', e => {
  if (['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName) || e.ctrlKey || e.metaKey || e.altKey) return;
  const key = e.key.toLowerCase();
  if (key === 'b') setMode('box');
  if (key === 'p') setMode('polygon');
  if (key === 'r') reset();
});
