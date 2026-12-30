"""Self-contained offline dual-theme (Light / Dark / System) HTML/CSS/JS console.

Design constraints:
- Solid layered surfaces + crisp 1px borders + tabular monospace numbers (zero radial neon glows,
  zero heavy backdrop-filter stacks, zero ALL-CAPS English kickers, zero redundant subtitles).
- Plain-Chinese visible copy: green diagnostic rows show only ``dot + name + <=8-char conclusion``;
  yellow/red rows show 1 short fix line; technical codes stay solely inside clipboard feedback export.
- 100% offline & strict-CSP compatible.
"""
from __future__ import annotations

DASHBOARD_HTML = """<!doctype html>
<html lang="zh-CN" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>MA9 控制台</title>
<style>
:root, html[data-theme="dark"] {
  --bg-page: #111418;
  --bg-card: #181c22;
  --bg-tile: #1f242c;
  --bg-seg: #13171c;
  --border: #2b333e;
  --border-hi: #3a4656;
  --text: #edf2f7;
  --text-sub: #c6d0dc;
  --muted: #8b98a9;
  --accent: #2b88d8;
  --accent-soft: #172a3d;
  --accent-fg: #8cc8ff;
  --emerald: #10b981;
  --emerald-bg: #102820;
  --emerald-fg: #6ee7b7;
  --emerald-bd: #1d4d3e;
  --amber: #f59e0b;
  --amber-bg: #2a2010;
  --amber-fg: #fcd34d;
  --amber-bd: #573f16;
  --rose: #ef4444;
  --rose-bg: #2b1519;
  --rose-fg: #fca5a5;
  --rose-bd: #5c232b;
  --gold-num: #f6c453;
  --mono: 'JetBrains Mono', 'Cascadia Mono', 'SF Mono', Consolas, ui-monospace, monospace;
  --sans: 'HarmonyOS Sans SC', 'MiSans', 'PingFang SC', 'Microsoft YaHei UI', system-ui, -apple-system, sans-serif;
}
html[data-theme="light"] {
  --bg-page: #f4f6f9;
  --bg-card: #ffffff;
  --bg-tile: #f7f9fc;
  --bg-seg: #eef2f6;
  --border: #dce3ec;
  --border-hi: #c5d0de;
  --text: #111827;
  --text-sub: #334155;
  --muted: #64748b;
  --accent: #0f6cbd;
  --accent-soft: #e6f2fc;
  --accent-fg: #0c5696;
  --emerald: #0d9468;
  --emerald-bg: #ecfdf5;
  --emerald-fg: #065f46;
  --emerald-bd: #a7f3d0;
  --amber: #d97706;
  --amber-bg: #fffbeb;
  --amber-fg: #92400e;
  --amber-bd: #fde68a;
  --rose: #dc2626;
  --rose-bg: #fef2f2;
  --rose-fg: #991b1b;
  --rose-bd: #fecaca;
  --gold-num: #b45309;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  min-height: 100vh;
  padding: 16px 14px 28px;
  font-family: var(--sans);
  color: var(--text);
  background: var(--bg-page);
  line-height: 1.45;
}
body.embed { padding: 8px 6px 14px; }
body.embed .topbar { display: none; }
.shell { max-width: 1080px; margin: 0 auto; }

.topbar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 10px; margin-bottom: 14px; padding: 11px 15px;
  border-radius: 12px; background: var(--bg-card); border: 1px solid var(--border);
}
.brand { display: flex; align-items: center; gap: 10px; }
.brand-mark {
  width: 32px; height: 32px; border-radius: 8px;
  display: grid; place-items: center; font-weight: 800; font-size: 13px; font-family: var(--mono);
  background: var(--accent-soft); border: 1px solid var(--border-hi); color: var(--accent-fg);
}
.brand-title { font-size: 16px; font-weight: 700; margin: 0; }
.top-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }

.theme-seg {
  display: inline-flex; padding: 2px; border-radius: 8px;
  background: var(--bg-seg); border: 1px solid var(--border);
}
.theme-btn {
  cursor: pointer; border: 0; background: transparent; color: var(--muted);
  font: 600 12px var(--sans); padding: 5px 10px; border-radius: 6px;
}
.theme-btn.active {
  background: var(--bg-card); color: var(--text);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.08);
}

.conn-pill {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 5px 10px; border-radius: 999px; font-size: 12px; font-weight: 600;
  background: var(--bg-tile); border: 1px solid var(--border); color: var(--muted);
}
.dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; flex-shrink: 0; }
.dot.green { background: var(--emerald); }
.dot.yellow { background: var(--amber); }
.dot.red { background: var(--rose); }

.btn-copy {
  cursor: pointer; border: 1px solid var(--border-hi);
  background: var(--accent-soft); color: var(--accent-fg);
  font: 600 12.5px var(--sans); padding: 6px 12px; border-radius: 8px; min-height: 32px;
}
.btn-copy:hover { border-color: var(--accent); }

.embed-bar {
  display: none; align-items: center; justify-content: space-between;
  gap: 8px; margin-bottom: 10px;
}
body.embed .embed-bar { display: flex; }

.bento {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.card {
  background: var(--bg-card); border: 1px solid var(--border); border-radius: 12px;
  padding: 15px 16px; display: flex; flex-direction: column; gap: 11px;
}
.card-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
.card-title { font-size: 15.5px; font-weight: 700; margin: 0; }

.shield-badge {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 700;
  background: var(--emerald-bg); color: var(--emerald-fg); border: 1px solid var(--emerald-bd);
}
.shield-badge.warn {
  background: var(--rose-bg); color: var(--rose-fg); border-color: var(--rose-bd);
}
.hero-stage {
  display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap;
  gap: 8px; padding: 11px 13px; border-radius: 10px; background: var(--bg-tile); border: 1px solid var(--border);
}
.stage-main { font-size: 20px; font-weight: 800; }
.stage-mode { font-size: 12.5px; color: var(--muted); font-weight: 600; }
.meta-strip { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.mini-stat {
  padding: 8px 10px; border-radius: 9px; background: var(--bg-tile); border: 1px solid var(--border);
}
.mini-stat small { display: block; font-size: 11.5px; color: var(--muted); }
.mini-stat b {
  display: block; margin-top: 2px; font-size: 15px; font-family: var(--mono);
  font-variant-numeric: tabular-nums;
}
.advice-box {
  padding: 10px 12px; border-radius: 9px; background: var(--accent-soft);
  border: 1px solid var(--border-hi); font-size: 12.5px;
}
.advice-box.warn { background: var(--amber-bg); border-color: var(--amber-bd); }
.advice-box.err { background: var(--rose-bg); border-color: var(--rose-bd); }
.advice-head { font-weight: 700; color: var(--text); }
.advice-step { color: var(--text-sub); font-size: 12px; margin-top: 2px; }

.kpi-row { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.kpi-tile {
  padding: 11px 13px; border-radius: 10px; background: var(--bg-tile); border: 1px solid var(--border);
}
.kpi-tile small { font-size: 11.5px; color: var(--muted); display: block; }
.kpi-num {
  font-family: var(--mono); font-variant-numeric: tabular-nums;
  font-size: 22px; font-weight: 800; color: var(--gold-num); margin-top: 3px; display: block;
}
.kpi-num.blue { color: var(--accent); }
.mode-list { display: flex; flex-direction: column; gap: 6px; }
.mode-row {
  display: grid; grid-template-columns: 88px 1fr auto; align-items: center; gap: 10px;
  padding: 7px 11px; border-radius: 8px; background: var(--bg-tile); border: 1px solid var(--border);
  font-size: 12.5px;
}
.mode-name { font-weight: 600; color: var(--text-sub); }
.bar-track { height: 6px; border-radius: 999px; background: var(--border); overflow: hidden; }
.bar-fill {
  height: 100%; border-radius: 999px; background: var(--accent); width: 0%; transition: width 0.25s ease;
}
.mode-val { font-family: var(--mono); font-variant-numeric: tabular-nums; font-size: 12px; color: var(--text); }

.diag-list { display: flex; flex-direction: column; gap: 6px; }
.diag-item {
  padding: 8px 11px; border-radius: 8px; background: var(--bg-tile); border: 1px solid var(--border);
  display: flex; flex-direction: column; gap: 3px;
}
.diag-item.warn { border-color: var(--amber-bd); background: var(--amber-bg); }
.diag-item.err { border-color: var(--rose-bd); background: var(--rose-bg); }
.diag-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.diag-name { display: inline-flex; align-items: center; gap: 7px; font-weight: 600; font-size: 13px; }
.diag-val {
  font-family: var(--mono); font-variant-numeric: tabular-nums;
  font-size: 12px; font-weight: 600; color: var(--text-sub);
}
.diag-adv { font-size: 12px; color: var(--text-sub); padding-left: 15px; }

.pack-banner {
  display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px;
  padding: 9px 12px; border-radius: 8px; background: var(--bg-tile); border: 1px solid var(--border);
  font-size: 12.5px;
}
.pack-ver { font-family: var(--mono); font-weight: 700; color: var(--emerald-fg); }
.timeline { display: flex; flex-direction: column; gap: 6px; max-height: 260px; overflow-y: auto; }
.tl-row {
  display: grid; grid-template-columns: 62px 1fr; gap: 8px; align-items: baseline;
  padding: 7px 10px; border-radius: 8px; background: var(--bg-tile); border: 1px solid var(--border);
  font-size: 12px;
}
.tl-time { font-family: var(--mono); font-variant-numeric: tabular-nums; color: var(--muted); font-size: 11.5px; }
.tl-title { font-weight: 650; color: var(--text); }
.tl-title.booked { color: var(--emerald-fg); }
.tl-title.veto { color: var(--rose-fg); }
.tl-title.recover { color: var(--amber-fg); }
.tl-detail { color: var(--muted); font-size: 11.5px; margin-top: 1px; }

@media (max-width: 820px) {
  .bento { grid-template-columns: 1fr; }
}
@media (max-width: 480px) {
  body { padding: 10px 8px 20px; }
  .card { padding: 12px; }
  .kpi-num { font-size: 19px; }
}
</style>
</head>
<body>
<div class="shell">
  <header class="topbar">
    <div class="brand">
      <div class="brand-mark">M9</div>
      <h1 class="brand-title">MA9 控制台</h1>
    </div>
    <div class="top-actions">
      <div class="theme-seg" role="group" aria-label="主题切换">
        <button type="button" class="theme-btn" data-mode="light">浅色</button>
        <button type="button" class="theme-btn" data-mode="dark">深色</button>
        <button type="button" class="theme-btn" data-mode="system">跟随系统</button>
      </div>
      <span class="conn-pill"><span class="dot green" id="conn-dot"></span><span id="conn-text">同步中</span></span>
      <button type="button" class="btn-copy" id="btn-copy">复制脱敏诊断摘要</button>
    </div>
  </header>

  <div class="embed-bar">
    <span class="conn-pill"><span class="dot green" id="emb-dot"></span><span id="emb-text">同步中</span></span>
    <button type="button" class="btn-copy" id="btn-copy-embed">复制脱敏诊断摘要</button>
  </div>

  <main class="bento">
    <section class="card" aria-labelledby="c1-title">
      <div class="card-head">
        <h2 class="card-title" id="c1-title">运行状态</h2>
        <div class="shield-badge" id="blue-badge">
          <span class="dot green" id="blue-dot"></span>
          <span id="blue-text">蓝币 0 消耗已核账</span>
        </div>
      </div>
      <div class="hero-stage">
        <div class="stage-main" id="phase-zh">待命就绪</div>
        <div class="stage-mode" id="active-mode">暂无运行任务</div>
      </div>
      <div class="meta-strip">
        <div class="mini-stat"><small>本批局数</small><b id="batch-rounds">0</b></div>
        <div class="mini-stat"><small>今日局数</small><b id="today-rounds">0</b></div>
        <div class="mini-stat"><small>省电跳帧</small><b id="ocr-skip">0%</b></div>
      </div>
      <div class="advice-box" id="advice-box">
        <div class="advice-head" id="advice-reason">安全保护待命中</div>
        <div class="advice-step" id="advice-next">点「连续挂多人中（2 小时）」或战利品即可开始。</div>
      </div>
    </section>

    <section class="card" aria-labelledby="c2-title">
      <div class="card-head">
        <h2 class="card-title" id="c2-title">今日战绩</h2>
        <span style="font-size:12px;color:var(--muted);font-family:var(--mono)" id="game-day">--</span>
      </div>
      <div class="kpi-row">
        <div class="kpi-tile">
          <small>今日净增金币</small>
          <span class="kpi-num" id="coins-net">+0</span>
        </div>
        <div class="kpi-tile">
          <small>金币效率</small>
          <span class="kpi-num blue" id="coins-hr">0 /时</span>
          <small id="active-time">有效运行 00:00:00</small>
        </div>
      </div>
      <div class="mode-list" id="mode-list"></div>
    </section>

    <section class="card" aria-labelledby="c3-title">
      <div class="card-head">
        <h2 class="card-title" id="c3-title">环境体检</h2>
        <span style="font-size:12px;color:var(--muted)" id="diag-summary">7 项正常</span>
      </div>
      <div class="diag-list" id="diag-list"></div>
    </section>

    <section class="card" aria-labelledby="c4-title">
      <div class="card-head">
        <h2 class="card-title" id="c4-title">规则版本与动态</h2>
      </div>
      <div class="pack-banner">
        <span>当前规则：<span class="pack-ver" id="pack-ver">内置默认</span></span>
        <span style="font-size:12px;color:var(--muted)" id="pack-files">免重装热更就绪</span>
      </div>
      <div class="timeline" id="timeline"></div>
    </section>
  </main>
</div>

<script>
let latestDashboard = null;
const THEME_KEY = 'ma9_theme_mode';
const sysLight = window.matchMedia ? window.matchMedia('(prefers-color-scheme: light)') : null;

function applyThemeMode(mode, persist) {
  const clean = ['light', 'dark', 'system'].includes(mode) ? mode : 'system';
  if (persist) {
    try { localStorage.setItem(THEME_KEY, clean); } catch (_) {}
  }
  const resolved = clean === 'system' ? ((sysLight && sysLight.matches) ? 'light' : 'dark') : clean;
  document.documentElement.setAttribute('data-theme', resolved);
  for (const btn of document.querySelectorAll('.theme-btn')) {
    btn.classList.toggle('active', btn.dataset.mode === clean);
  }
}

(function initThemeAndEmbed() {
  const params = new URLSearchParams(window.location.search || '');
  if (params.get('embed') === '1') {
    document.body.classList.add('embed');
  }
  const urlTheme = params.get('theme');
  let saved = 'system';
  try { saved = localStorage.getItem(THEME_KEY) || 'system'; } catch (_) {}
  applyThemeMode(urlTheme || saved, Boolean(urlTheme));
  if (sysLight && sysLight.addEventListener) {
    sysLight.addEventListener('change', () => {
      let cur = 'system';
      try { cur = localStorage.getItem(THEME_KEY) || 'system'; } catch (_) {}
      if (cur === 'system') applyThemeMode('system', false);
    });
  }
  for (const btn of document.querySelectorAll('.theme-btn')) {
    btn.addEventListener('click', () => applyThemeMode(btn.dataset.mode, true));
  }
})();

window.ma9SetTheme = function(mode) { applyThemeMode(mode, true); };

function fmtInt(n) { return Number(n || 0).toLocaleString('zh-CN'); }
function activeTime(s) {
  const n = Math.floor(s.active_run_s || 0);
  return '有效运行 ' + [Math.floor(n/3600), Math.floor(n/60)%60, n%60].map(v => String(v).padStart(2, '0')).join(':');
}

function renderModes(byMode) {
  const host = document.getElementById('mode-list');
  host.replaceChildren();
  const entries = Object.values(byMode || {});
  const maxRounds = Math.max(1, ...entries.map(e => Number(e.rounds || 0)));
  for (const item of entries) {
    const row = document.createElement('div');
    row.className = 'mode-row';
    const name = document.createElement('span');
    name.className = 'mode-name';
    name.textContent = item.label_zh || '模式';
    const track = document.createElement('div');
    track.className = 'bar-track';
    const fill = document.createElement('div');
    fill.className = 'bar-fill';
    const r = Number(item.rounds || 0);
    fill.style.width = (r > 0 ? Math.max(8, Math.round((r / maxRounds) * 100)) : 0) + '%';
    track.append(fill);
    const val = document.createElement('span');
    val.className = 'mode-val';
    val.textContent = r + ' 局 · +' + fmtInt(item.coins || 0);
    row.append(name, track, val);
    host.append(row);
  }
}

function renderDiagnostics(items) {
  const host = document.getElementById('diag-list');
  host.replaceChildren();
  let greens = 0;
  for (const d of (items || [])) {
    const lamp = ['green', 'yellow', 'red'].includes(d.lamp) ? d.lamp : 'yellow';
    if (lamp === 'green') greens += 1;
    const box = document.createElement('div');
    box.className = 'diag-item' + (lamp === 'red' ? ' err' : (lamp === 'yellow' ? ' warn' : ''));
    const top = document.createElement('div');
    top.className = 'diag-top';
    const name = document.createElement('span');
    name.className = 'diag-name';
    const dot = document.createElement('span');
    dot.className = 'dot ' + lamp;
    const label = document.createElement('span');
    label.textContent = d.label_zh || '';
    name.append(dot, label);
    const val = document.createElement('span');
    val.className = 'diag-val';
    val.textContent = d.value_zh || '';
    top.append(name, val);
    box.append(top);
    if (lamp !== 'green' && d.advice_zh) {
      const adv = document.createElement('div');
      adv.className = 'diag-adv';
      adv.textContent = d.advice_zh;
      box.append(adv);
    }
    host.append(box);
  }
  const total = (items || []).length;
  document.getElementById('diag-summary').textContent =
    greens === total ? (total + ' 项全部正常') : (greens + ' / ' + total + ' 项正常');
}

function renderTimeline(events) {
  const host = document.getElementById('timeline');
  host.replaceChildren();
  if (!events || events.length === 0) {
    const empty = document.createElement('div');
    empty.className = 'tl-row';
    const t = document.createElement('span');
    t.className = 'tl-time';
    t.textContent = '--:--:--';
    const body = document.createElement('div');
    body.className = 'tl-detail';
    body.textContent = '暂无运行记录，开始任务后实时更新。';
    empty.append(t, body);
    host.append(empty);
    return;
  }
  for (const ev of events) {
    const row = document.createElement('div');
    row.className = 'tl-row';
    const t = document.createElement('span');
    t.className = 'tl-time';
    t.textContent = ev.at || '--:--:--';
    const wrap = document.createElement('div');
    const title = document.createElement('div');
    const kind = ['booked', 'veto', 'recover'].includes(ev.kind) ? (' ' + ev.kind) : '';
    title.className = 'tl-title' + kind;
    title.textContent = ev.title_zh || '';
    const detail = document.createElement('div');
    detail.className = 'tl-detail';
    detail.textContent = ev.detail_zh || '';
    wrap.append(title, detail);
    row.append(t, wrap);
    host.append(row);
  }
}

function renderDashboard(d) {
  latestDashboard = d;
  const s = d.summary || {};
  document.getElementById('active-mode').textContent = s.active_mode_zh || '暂无运行任务';
  document.getElementById('phase-zh').textContent = s.phase_zh || '待命就绪';
  document.getElementById('batch-rounds').textContent = fmtInt(s.batch_rounds || 0);
  document.getElementById('today-rounds').textContent = fmtInt(s.today_rounds || 0);

  const ocr = d.ocr_perf || {};
  const pct = Math.round(Number(ocr.skip_ratio || 0) * 100);
  document.getElementById('ocr-skip').textContent = pct + '%';

  const okBlue = s.zero_spend_verified !== false;
  document.getElementById('blue-badge').className = okBlue ? 'shield-badge' : 'shield-badge warn';
  document.getElementById('blue-dot').className = okBlue ? 'dot green' : 'dot red';
  document.getElementById('blue-text').textContent = '蓝币 ' + (s.blue_badge_zh || '0 消耗已核账');

  const stop = s.last_stop || {};
  const lvl = stop.level_zh || '就绪';
  document.getElementById('advice-box').className =
    'advice-box' + (lvl === '出现异常' ? ' err' : (lvl === '自愈中' ? ' warn' : ''));
  document.getElementById('advice-reason').textContent = '[' + lvl + '] ' + (stop.reason_zh || '');
  document.getElementById('advice-next').textContent = stop.next_step_zh || '';

  document.getElementById('game-day').textContent = d.game_day || '--';
  document.getElementById('coins-net').textContent = '+' + fmtInt(s.today_coins_net || 0);
  document.getElementById('coins-hr').textContent = fmtInt(s.coins_per_hour || 0) + ' /时';
  document.getElementById('active-time').textContent = activeTime(s);
  renderModes(s.by_mode);
  renderDiagnostics(d.diagnostics);

  const ov = d.overrides || {};
  const ver = ov.pack_version || 'builtin';
  document.getElementById('pack-ver').textContent = ver === 'builtin' ? '内置默认' : ver;
  if (!ov.valid) {
    document.getElementById('pack-files').textContent = '外部包异常，已回退默认';
  } else if (ov.active) {
    document.getElementById('pack-files').textContent = '已生效 ' + fmtInt(ov.file_count || 0) + ' 项';
  } else {
    document.getElementById('pack-files').textContent = '免重装热更就绪';
  }
  renderTimeline(d.timeline);
}

function buildDesensitizedSummary(d) {
  if (!d) return 'MA9 诊断摘要：暂无快照';
  const s = d.summary || {};
  const stop = s.last_stop || {};
  const ov = d.overrides || {};
  const ocr = d.ocr_perf || {};
  const diags = (d.diagnostics || []).map(x => {
    const icon = x.lamp === 'green' ? 'OK' : (x.lamp === 'yellow' ? 'WARN' : 'ERR');
    return '[' + icon + '] ' + x.label_zh + ': ' + x.value_zh + (x.advice_zh ? (' (' + x.advice_zh + ')') : '');
  }).join('\\n');
  return [
    '=== MA9 脱敏诊断摘要 ===',
    '时间: ' + (d.generated_at || '--') + ' | 游戏日: ' + (d.game_day || '--'),
    '阶段: ' + (s.active_mode_zh || '--') + ' / ' + (s.phase_zh || '--') + ' [state=' + (s.state_name || 'idle') + ']',
    '蓝币核账: ' + (s.blue_badge_zh || '--') + ' (delta=' + (s.blue_tokens_delta ?? 0) + ')',
    '战绩: ' + (s.today_rounds || 0) + ' 局 | 金币 +' + (s.today_coins_net || 0),
    '金币效率 ' + fmtInt(s.coins_per_hour) + '/时 · ' + fmtInt(s.coins_per_min) + '/分 | ' + activeTime(s),
    'OCR省电: calls=' + (ocr.calls || 0) + ' skips=' + (ocr.skips || 0),
    '规则包: ' + (ov.pack_version || 'builtin') + ' (valid=' + Boolean(ov.valid) + ', files=' + (ov.file_count || 0) + ')',
    '状态码: [' + (stop.level_zh || '--') + '] code=' + (stop.code || 'ready') + ' | ' + (stop.reason_zh || '--'),
    '--- 体检明细 ---',
    diags
  ].join('\\n');
}

async function copyDiagnosticSummary(ev) {
  const text = buildDesensitizedSummary(latestDashboard);
  const btn = ev.currentTarget;
  let ok = false;
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try { await navigator.clipboard.writeText(text); ok = true; } catch (_) {}
  }
  if (!ok) {
    const area = document.createElement('textarea');
    area.value = text;
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.append(area);
    area.select();
    try { ok = document.execCommand('copy'); } catch (_) {}
    area.remove();
  }
  btn.textContent = ok ? '已复制摘要' : '复制失败';
  setTimeout(() => { btn.textContent = '复制脱敏诊断摘要'; }, 1800);
}

async function refresh() {
  try {
    const resp = await fetch('/api/dashboard', { cache: 'no-store' });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const data = await resp.json();
    renderDashboard(data);
    const stamp = '已更新 ' + (data.generated_at ? data.generated_at.slice(11) : '');
    document.getElementById('conn-dot').className = 'dot green';
    document.getElementById('conn-text').textContent = stamp;
    document.getElementById('emb-dot').className = 'dot green';
    document.getElementById('emb-text').textContent = stamp;
  } catch (_) {
    document.getElementById('conn-dot').className = 'dot yellow';
    document.getElementById('conn-text').textContent = '未连接';
    document.getElementById('emb-dot').className = 'dot yellow';
    document.getElementById('emb-text').textContent = '未连接';
  }
}

document.getElementById('btn-copy').addEventListener('click', copyDiagnosticSummary);
document.getElementById('btn-copy-embed').addEventListener('click', copyDiagnosticSummary);
refresh();
setInterval(refresh, 3000);
</script>
</body>
</html>
"""

__all__ = ["DASHBOARD_HTML"]
