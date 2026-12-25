"""Self-contained offline glassmorphic HTML/CSS/JS console for Desktop & Android WebView.

100% offline: zero external CDNs, zero remote images/fonts, strict CSP compatible
(``default-src 'none'; connect-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'``),
and client-side clipboard export of desensitized diagnostic summaries without disk or network writes.
"""
from __future__ import annotations

DASHBOARD_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>MA9 · 零消费事务状态机控制台</title>
<style>
:root {
  --bg-deep: #060b16;
  --bg-card: rgba(14, 24, 43, 0.78);
  --bg-tile: rgba(9, 17, 32, 0.66);
  --border: rgba(148, 187, 233, 0.14);
  --border-hi: rgba(94, 234, 212, 0.34);
  --text: #e8f0fc;
  --muted: #8ca2c0;
  --accent: #38bdf8;
  --emerald: #10b981;
  --emerald-bg: rgba(16, 185, 129, 0.14);
  --amber: #f59e0b;
  --amber-bg: rgba(245, 158, 11, 0.15);
  --rose: #f43f5e;
  --rose-bg: rgba(244, 63, 94, 0.16);
  --mono: 'JetBrains Mono', 'Cascadia Mono', 'SF Mono', Consolas, ui-monospace, monospace;
  --sans: 'HarmonyOS Sans SC', 'MiSans', 'PingFang SC', 'Microsoft YaHei UI', system-ui, -apple-system, sans-serif;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  min-height: 100vh;
  padding: 20px 16px 36px;
  font-family: var(--sans);
  color: var(--text);
  background-color: var(--bg-deep);
  background-image:
    radial-gradient(circle at 12% 8%, rgba(16, 185, 129, 0.14), transparent 38%),
    radial-gradient(circle at 88% 12%, rgba(56, 189, 248, 0.15), transparent 42%),
    radial-gradient(circle at 50% 95%, rgba(99, 102, 241, 0.10), transparent 48%);
  line-height: 1.5;
}
.shell { max-width: 1140px; margin: 0 auto; }
.topbar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 12px; margin-bottom: 18px; padding: 14px 18px;
  border-radius: 16px; background: var(--bg-card); border: 1px solid var(--border);
  backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.34);
}
.brand { display: flex; align-items: center; gap: 12px; }
.brand-mark {
  width: 38px; height: 38px; border-radius: 11px;
  display: grid; place-items: center; font-weight: 800; font-family: var(--mono);
  background: linear-gradient(135deg, rgba(16, 185, 129, 0.28), rgba(56, 189, 248, 0.28));
  border: 1px solid var(--border-hi); color: #5eead4; letter-spacing: -0.5px;
}
.brand-title { font-size: 18px; font-weight: 700; letter-spacing: 0.2px; margin: 0; }
.brand-sub { font-size: 12px; color: var(--muted); margin: 2px 0 0; }
.top-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.conn-pill {
  display: inline-flex; align-items: center; gap: 7px;
  padding: 6px 12px; border-radius: 999px; font-size: 12px; font-weight: 600;
  background: var(--bg-tile); border: 1px solid var(--border); color: var(--muted);
}
.dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; flex-shrink: 0; }
.dot.green { background: var(--emerald); box-shadow: 0 0 10px var(--emerald); }
.dot.yellow { background: var(--amber); box-shadow: 0 0 10px var(--amber); }
.dot.red { background: var(--rose); box-shadow: 0 0 10px var(--rose); }
.btn-copy {
  cursor: pointer; border: 1px solid rgba(56, 189, 248, 0.36);
  background: linear-gradient(135deg, rgba(56, 189, 248, 0.18), rgba(16, 185, 129, 0.14));
  color: #e0f2fe; font: 600 13px var(--sans); padding: 8px 14px; border-radius: 10px;
  min-height: 38px; transition: transform 0.12s ease, border-color 0.15s ease;
}
.btn-copy:hover { border-color: #7dd3fc; transform: translateY(-1px); }
.btn-copy:active { transform: translateY(0); }

.bento {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}
.card {
  background: var(--bg-card); border: 1px solid var(--border); border-radius: 18px;
  padding: 18px 20px; backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.30), inset 0 1px 0 rgba(255, 255, 255, 0.05);
  display: flex; flex-direction: column; gap: 14px;
}
.card-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.card-kicker { font-size: 12px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.8px; color: var(--accent); }
.card-title { font-size: 17px; font-weight: 700; margin: 2px 0 0; }

.shield-badge {
  display: inline-flex; align-items: center; gap: 7px;
  padding: 6px 13px; border-radius: 999px; font-size: 12.5px; font-weight: 700;
  background: var(--emerald-bg); color: #6ee7b7; border: 1px solid rgba(16, 185, 129, 0.38);
}
.shield-badge.warn {
  background: var(--rose-bg); color: #fda4af; border-color: rgba(244, 63, 94, 0.45);
}
.hero-stage {
  display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap;
  gap: 10px; padding: 14px 16px; border-radius: 14px; background: var(--bg-tile); border: 1px solid var(--border);
}
.stage-main { font-size: 24px; font-weight: 800; letter-spacing: 0.2px; }
.stage-sub { font-size: 13px; color: var(--muted); font-family: var(--mono); }
.meta-strip { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
.mini-stat {
  padding: 10px 12px; border-radius: 12px; background: var(--bg-tile); border: 1px solid var(--border);
}
.mini-stat small { display: block; font-size: 11.5px; color: var(--muted); }
.mini-stat b {
  display: block; margin-top: 3px; font-size: 16px; font-family: var(--mono);
  font-variant-numeric: tabular-nums;
}
.advice-box {
  padding: 12px 14px; border-radius: 13px; background: rgba(56, 189, 248, 0.08);
  border: 1px solid rgba(56, 189, 248, 0.22); font-size: 13px;
}
.advice-box.warn { background: var(--amber-bg); border-color: rgba(245, 158, 11, 0.35); }
.advice-box.err { background: var(--rose-bg); border-color: rgba(244, 63, 94, 0.38); }
.advice-head { font-weight: 700; margin-bottom: 3px; color: #f0f9ff; }
.advice-step { color: #cbd5e1; font-size: 12.5px; }

.kpi-row { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.kpi-tile {
  padding: 13px 15px; border-radius: 14px; background: var(--bg-tile); border: 1px solid var(--border);
}
.kpi-tile small { font-size: 12px; color: var(--muted); display: block; }
.kpi-num {
  font-family: var(--mono); font-variant-numeric: tabular-nums;
  font-size: 25px; font-weight: 800; color: #fde68a; margin-top: 4px; display: block;
}
.kpi-num.cyan { color: #7dd3fc; }
.mode-list { display: flex; flex-direction: column; gap: 8px; }
.mode-row {
  display: grid; grid-template-columns: 96px 1fr auto; align-items: center; gap: 10px;
  padding: 8px 12px; border-radius: 11px; background: var(--bg-tile); border: 1px solid var(--border);
  font-size: 13px;
}
.mode-name { font-weight: 600; color: #dbeafe; }
.bar-track { height: 7px; border-radius: 999px; background: rgba(148, 163, 184, 0.14); overflow: hidden; }
.bar-fill {
  height: 100%; border-radius: 999px;
  background: linear-gradient(90deg, #38bdf8, #10b981); width: 0%; transition: width 0.3s ease;
}
.mode-val { font-family: var(--mono); font-variant-numeric: tabular-nums; font-size: 12.5px; color: #e2e8f0; }

.diag-list { display: flex; flex-direction: column; gap: 9px; }
.diag-item {
  padding: 10px 13px; border-radius: 12px; background: var(--bg-tile); border: 1px solid var(--border);
  display: flex; flex-direction: column; gap: 3px;
}
.diag-top { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.diag-name { display: inline-flex; align-items: center; gap: 8px; font-weight: 650; font-size: 13.5px; }
.diag-val { font-family: var(--mono); font-size: 12px; color: #bae6fd; }
.diag-adv { font-size: 12px; color: var(--muted); padding-left: 16px; }

.pack-banner {
  display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px;
  padding: 11px 14px; border-radius: 12px; background: var(--bg-tile); border: 1px solid var(--border);
  font-size: 13px;
}
.pack-ver { font-family: var(--mono); font-weight: 700; color: #5eead4; }
.timeline { display: flex; flex-direction: column; gap: 8px; max-height: 310px; overflow-y: auto; }
.tl-row {
  display: grid; grid-template-columns: 66px 1fr; gap: 10px; align-items: baseline;
  padding: 9px 12px; border-radius: 11px; background: var(--bg-tile); border: 1px solid var(--border);
  font-size: 12.5px;
}
.tl-time { font-family: var(--mono); font-variant-numeric: tabular-nums; color: var(--muted); font-size: 12px; }
.tl-title { font-weight: 650; color: #f1f5f9; }
.tl-title.booked { color: #6ee7b7; }
.tl-title.veto { color: #fda4af; }
.tl-title.recover { color: #fcd34d; }
.tl-detail { color: var(--muted); font-size: 12px; margin-top: 2px; }
.footer-note {
  margin-top: 16px; text-align: center; font-size: 12px; color: var(--muted);
}

@media (max-width: 860px) {
  .bento { grid-template-columns: 1fr; }
}
@media (max-width: 520px) {
  body { padding: 12px 10px 28px; }
  .card { padding: 14px; }
  .meta-strip { grid-template-columns: 1fr 1fr; }
  .kpi-num { font-size: 21px; }
  .mode-row { grid-template-columns: 82px 1fr auto; }
}
</style>
</head>
<body>
<div class="shell">
  <header class="topbar">
    <div class="brand">
      <div class="brand-mark">M9</div>
      <div>
        <h1 class="brand-title">MA9 状态机控制台</h1>
        <p class="brand-sub">本地只读回环 · 零消费硬件级门禁 · 双端共用视图</p>
      </div>
    </div>
    <div class="top-actions">
      <span class="conn-pill" id="conn-pill"><span class="dot green" id="conn-dot"></span><span id="conn-text">正在同步本机快照...</span></span>
      <button type="button" class="btn-copy" id="btn-copy">复制脱敏诊断摘要</button>
    </div>
  </header>

  <main class="bento">
    <!-- Card 1: Live Posture & Blue-Token Zero-Spend Shield -->
    <section class="card" aria-labelledby="c1-title">
      <div class="card-head">
        <div>
          <div class="card-kicker">01 · 运行态势与安全认证</div>
          <h2 class="card-title" id="c1-title">状态机实时门禁</h2>
        </div>
        <div class="shield-badge" id="blue-badge">
          <span class="dot green" id="blue-dot"></span>
          <span id="blue-text">蓝币 0 消耗已核账</span>
        </div>
      </div>
      <div class="hero-stage">
        <div>
          <div style="font-size:12px;color:var(--muted)" id="active-mode">暂无运行任务</div>
          <div class="stage-main" id="phase-zh">待命就绪</div>
        </div>
        <div class="stage-sub" id="state-code">state: idle</div>
      </div>
      <div class="meta-strip">
        <div class="mini-stat"><small>本批核账局数</small><b id="batch-rounds">0</b></div>
        <div class="mini-stat"><small>今日累计局数</small><b id="today-rounds">0</b></div>
        <div class="mini-stat"><small>静止帧省电跳过率</small><b id="ocr-skip">0%</b></div>
      </div>
      <div class="advice-box" id="advice-box">
        <div class="advice-head" id="advice-reason">[就绪] 当前无停机告警，安全门禁待命中</div>
        <div class="advice-step" id="advice-next">下一步：直接选择车辆战利品或多人模式开始运行即可。</div>
      </div>
    </section>

    <!-- Card 2: Today's Per-Mode Scoreboard & Coins/Hour -->
    <section class="card" aria-labelledby="c2-title">
      <div class="card-head">
        <div>
          <div class="card-kicker">02 · 收益账本与模式拆分</div>
          <h2 class="card-title" id="c2-title">今日已核账战绩</h2>
        </div>
        <span style="font-size:12px;color:var(--muted);font-family:var(--mono)" id="game-day">--</span>
      </div>
      <div class="kpi-row">
        <div class="kpi-tile">
          <small>今日金币净增（已核对双余额）</small>
          <span class="kpi-num" id="coins-net">+0</span>
        </div>
        <div class="kpi-tile">
          <small>折算金币时薪（活跃期）</small>
          <span class="kpi-num cyan" id="coins-hr">0 /h</span>
        </div>
      </div>
      <div class="mode-list" id="mode-list"></div>
    </section>

    <!-- Card 3: 7-Item Traffic-Light Environment Diagnostics -->
    <section class="card" aria-labelledby="c3-title">
      <div class="card-head">
        <div>
          <div class="card-kicker">03 · 环境红绿灯体检</div>
          <h2 class="card-title" id="c3-title">一键自检与修复建议</h2>
        </div>
        <span style="font-size:12px;color:var(--muted)" id="diag-summary">7 项检查</span>
      </div>
      <div class="diag-list" id="diag-list"></div>
    </section>

    <!-- Card 4: Pure-Data Rule Pack & Recent Event Timeline -->
    <section class="card" aria-labelledby="c4-title">
      <div class="card-head">
        <div>
          <div class="card-kicker">04 · 纯数据热更与时间线</div>
          <h2 class="card-title" id="c4-title">规则包版本与最近事件</h2>
        </div>
      </div>
      <div class="pack-banner">
        <span>当前生效规则源：<span class="pack-ver" id="pack-ver">builtin</span></span>
        <span style="font-size:12px;color:var(--muted)" id="pack-files">内置基准资源</span>
      </div>
      <div class="timeline" id="timeline"></div>
    </section>
  </main>

  <footer class="footer-note" id="footer-note">
    仅绑定 127.0.0.1 本机只读接口 · 不写入任何磁盘或网络请求 · 每 3 秒自动刷新
  </footer>
</div>

<script>
let latestDashboard = null;

function fmtInt(n) {
  const v = Number(n || 0);
  return v.toLocaleString('zh-CN');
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
    box.className = 'diag-item';
    const top = document.createElement('div');
    top.className = 'diag-top';
    const name = document.createElement('span');
    name.className = 'diag-name';
    const dot = document.createElement('span');
    dot.className = 'dot ' + lamp;
    const label = document.createElement('span');
    label.textContent = d.label_zh || d.key;
    name.append(dot, label);
    const val = document.createElement('span');
    val.className = 'diag-val';
    val.textContent = d.value_zh || '';
    top.append(name, val);
    const adv = document.createElement('div');
    adv.className = 'diag-adv';
    adv.textContent = d.advice_zh || '';
    box.append(top, adv);
    host.append(box);
  }
  document.getElementById('diag-summary').textContent = greens + ' / ' + (items || []).length + ' 项绿灯';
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
    body.textContent = '暂无近期发车或自愈事件记录，启动任务后将实时滚动展示。';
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
  document.getElementById('active-mode').textContent = '当前模式 · ' + (s.active_mode_zh || '暂无运行任务');
  document.getElementById('phase-zh').textContent = s.phase_zh || '待命就绪';
  document.getElementById('state-code').textContent = 'state: ' + (s.state_name || s.phase || 'idle');
  document.getElementById('batch-rounds').textContent = fmtInt(s.batch_rounds || 0);
  document.getElementById('today-rounds').textContent = fmtInt(s.today_rounds || 0);

  const ocr = d.ocr_perf || {};
  const pct = Math.round(Number(ocr.skip_ratio || 0) * 100);
  document.getElementById('ocr-skip').textContent = pct + '% (' + fmtInt(ocr.skips || 0) + '帧)';

  const badge = document.getElementById('blue-badge');
  const bDot = document.getElementById('blue-dot');
  const okBlue = s.zero_spend_verified !== false;
  badge.className = okBlue ? 'shield-badge' : 'shield-badge warn';
  bDot.className = okBlue ? 'dot green' : 'dot red';
  document.getElementById('blue-text').textContent = '蓝币 ' + (s.blue_badge_zh || '0 消耗已核账');

  const stop = s.last_stop || {};
  const advBox = document.getElementById('advice-box');
  const lvl = stop.level_zh || '就绪';
  advBox.className = 'advice-box' + (lvl === '出现异常' ? ' err' : (lvl === '自愈中' ? ' warn' : ''));
  document.getElementById('advice-reason').textContent = '[' + lvl + '] ' + (stop.reason_zh || '');
  document.getElementById('advice-next').textContent = '下一步：' + (stop.next_step_zh || '');

  document.getElementById('game-day').textContent = '游戏日 ' + (d.game_day || '--');
  document.getElementById('coins-net').textContent = '+' + fmtInt(s.today_coins_net || 0);
  document.getElementById('coins-hr').textContent = fmtInt(s.coins_per_hour || 0) + ' /h';
  renderModes(s.by_mode);
  renderDiagnostics(d.diagnostics);

  const ov = d.overrides || {};
  document.getElementById('pack-ver').textContent = ov.pack_version || 'builtin';
  if (!ov.valid) {
    document.getElementById('pack-files').textContent = '校验异常，已回退内置基准';
  } else if (ov.active) {
    document.getElementById('pack-files').textContent = '热覆盖生效 (' + fmtInt(ov.file_count || 0) + ' 个文件)';
  } else {
    document.getElementById('pack-files').textContent = '内置纯净基准资源';
  }
  renderTimeline(d.timeline);
}

function buildDesensitizedSummary(d) {
  if (!d) return 'MA9 诊断摘要：尚未获取到本机快照';
  const s = d.summary || {};
  const stop = s.last_stop || {};
  const ov = d.overrides || {};
  const ocr = d.ocr_perf || {};
  const diags = (d.diagnostics || []).map(x => {
    const icon = x.lamp === 'green' ? 'OK' : (x.lamp === 'yellow' ? 'WARN' : 'ERR');
    return '[' + icon + '] ' + x.label_zh + ': ' + x.value_zh;
  }).join('\\n');
  return [
    '=== MA9 脱敏诊断摘要（不含账号/会话/路径隐私） ===',
    '时间: ' + (d.generated_at || '--') + ' | 游戏日: ' + (d.game_day || '--'),
    '阶段: ' + (s.active_mode_zh || '--') + ' / ' + (s.phase_zh || '--') + ' (' + (s.state_name || 'idle') + ')',
    '零消费核账: 蓝币 ' + (s.blue_badge_zh || '--') + ' (变动 ' + (s.blue_tokens_delta ?? 0) + ')',
    '今日战绩: ' + (s.today_rounds || 0) + ' 局 | 金币 +' + (s.today_coins_net || 0) + ' | 时薪 ' + (s.coins_per_hour || 0) + '/h',
    '静止帧省电: OCR 调用 ' + (ocr.calls || 0) + ' 次 / 跳过 ' + (ocr.skips || 0) + ' 次',
    '规则包版本: ' + (ov.pack_version || 'builtin') + ' (valid=' + Boolean(ov.valid) + ')',
    '最近结论: [' + (stop.level_zh || '--') + '] ' + (stop.reason_zh || '--'),
    '建议动作: ' + (stop.next_step_zh || '--'),
    '--- 环境体检 ---',
    diags
  ].join('\\n');
}

async function copyDiagnosticSummary() {
  const text = buildDesensitizedSummary(latestDashboard);
  const btn = document.getElementById('btn-copy');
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
  btn.textContent = ok ? '已复制脱敏摘要' : '复制失败，请手动全选';
  setTimeout(() => { btn.textContent = '复制脱敏诊断摘要'; }, 2000);
}

async function refresh() {
  const dot = document.getElementById('conn-dot');
  const txt = document.getElementById('conn-text');
  try {
    const resp = await fetch('/api/dashboard', { cache: 'no-store' });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const data = await resp.json();
    renderDashboard(data);
    dot.className = 'dot green';
    txt.textContent = '本机已同步 ' + (data.generated_at ? data.generated_at.slice(11) : '');
  } catch (_) {
    dot.className = 'dot yellow';
    txt.textContent = '连接断开 · 显示上次快照';
  }
}

document.getElementById('btn-copy').addEventListener('click', copyDiagnosticSummary);
refresh();
setInterval(refresh, 3000);
</script>
</body>
</html>
"""

__all__ = ["DASHBOARD_HTML"]
