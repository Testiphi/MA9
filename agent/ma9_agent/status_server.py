"""Read-only local MP dashboard. No external binds or third-party resources."""
from __future__ import annotations
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from .ma9_log import log
from .mp_event_pool import Event

HTML = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MA9 · 当前任务</title>
<style>
body{margin:5vh auto;max-width:680px;padding:18px;background:#f4f7fb;color:#172d46;font:16px system-ui}
h1{margin:.25em 0;font-size:26px}header{font-size:14px;color:#146bb0;font-weight:650}
main{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin-top:18px}
section{padding:16px;border:1px solid #dae4ef;border-radius:12px;background:white}
b{display:block;font-size:20px;overflow-wrap:anywhere;font-variant-numeric:tabular-nums;margin-top:4px}
small,p{color:#536a82}p{line-height:1.7;font-size:14px}
progress{accent-color:#117fc3;width:100%;margin-top:12px;height:10px}
@media(max-width:520px){
 section{padding:10px}b{font-size:17px}
 section:nth-child(3),section:nth-child(4){grid-column:1/-1}
 section:nth-child(3){display:flex;align-items:center;justify-content:space-between;gap:12px}
 section:nth-child(3) b{margin:0}
}
</style>
<header>MA9　/　本机进度</header><h1>等待多人任务</h1><aside></aside>
<progress hidden aria-label="系列赛分数"></progress><main></main><p role="status"></p>
<script>
const stages={idle:'暂无记录',begin:'准备中',start_attempt:'确认发车',start_sent:'正在匹配',
 slipstream_tip:'滑流说明',race_entered:'比赛中',finished_race:'等待结算',popup:'检查弹窗',
 return_candidate:'核对返回页面',balance:'核对余额',stopped:'已停止',
 stopped_target_reached:'已达目标',completed:'本批已完成',stopped_popup_guard:'弹窗保护停机'};
async function update(){
try{const s=await (await fetch('/status',{cache:'no-store'})).json();
document.querySelector('h1').textContent=s.event??'等待多人任务';
document.querySelector('aside').textContent=s.goal??'';
const bar=document.querySelector('progress'),score=s.score,limit=s.limit;
bar.hidden=!(Number.isInteger(score)&&Number.isInteger(limit)&&limit>0);
if(!bar.hidden){bar.max=limit;bar.value=score}
const grid=document.querySelector('main');grid.replaceChildren();
for(const [k,v] of Object.entries({系列赛分数:bar.hidden?score:score+' / '+limit,本次完成局数:s.total_completed,
 最近阶段:stages[s.phase]??s.phase,赛道:s.track,联赛或赛事:s.league,评级:s.rating,
 本批完成局数:s.completed,本批连胜:s.win_streak,本批运行秒数:s.elapsed_s,最近弹窗:s.popup})){
 const box=document.createElement('section'),a=document.createElement('small'),b=document.createElement('b');
 a.textContent=k;b.textContent=v??'—';box.append(a,b);grid.append(box)}
 document.querySelector('p').textContent='最近快照 '+(s.updated_at??'暂无')+'　·　仅显示最后一次检查结果';
}catch{document.querySelector('p').textContent='服务未连接，当前显示上次快照'}}
update();setInterval(update,3000)
</script></html>"""


def project(stats):
    wins = 0
    ranks = stats.get("finish_ranks", [])
    for rank in reversed(ranks if isinstance(ranks, list) else []):
        if rank != 1:
            break
        wins += 1
    if not isinstance(ranks, list) or len(ranks) != stats.get("matches_completed", 0):
        wins = None
    return dict(phase=stats.get("phase", "idle"), track=stats.get("track"),
                event=stats.get("event_name"), goal=stats.get("run_goal"),
                league=stats.get("league_latest"), rating=stats.get("rating_latest"),
                score=stats.get("milestone_score_latest"), limit=stats.get("series_limit"),
                total_completed=stats.get("workflow_completed", stats.get("matches_completed", 0)),
                completed=stats.get("matches_completed", 0), win_streak=wins,
                elapsed_s=stats.get("elapsed_s", 0), popup=stats.get("popup"),
                updated_at=stats.get("updated_at_iso"))


def latest_snapshot(debug):
    """Choose one known journal. Never merge counters, or fall back to an older race on error."""
    sources = {debug / "mp_status.json": "经典多人"}
    sources.update({debug / ("mp_" + e.name.lower()) / "mp_status.json": e.value for e in Event})
    try:
        available = [(p.stat().st_mtime_ns, p) for p in sources if p.is_file()]
        if not available:
            return {}
        available.sort(reverse=True)
        if len(available) > 1 and available[0][0] == available[1][0]:
            return {}
        path = available[0][1]
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict) or not data or data.get("event_name", sources[path]) != sources[path]:
            return {}
        return dict(data, event_name=sources[path])
    except (OSError, ValueError):
        return {}


def start_server(config, snapshot):
    if config.get("enabled") is not True:
        return None
    if config.get("host", "127.0.0.1") != "127.0.0.1":
        raise ValueError("Only loopback is supported")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.headers.get("Host", "").split(":")[0] not in ("127.0.0.1", "localhost"):
                return self.send_error(403)
            if self.path not in ("/", "/status", "/stats"):
                return self.send_error(404)
            data = snapshot()
            html = self.path == "/"
            raw = HTML.encode() if html else json.dumps(
                project(data) if self.path == "/status" else data, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", ("text/html" if html else "application/json") + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; connect-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", int(config.get("port", 18391))), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
    log("SRV", 1, "listener", port=server.server_port)
    return server


def start_local(root):
    path = Path(root) / "config/status_server.json"

    def read():
        return latest_snapshot(Path(root) / "debug")

    try:
        return start_server(json.loads(path.read_bytes()), read) if path.is_file() else None
    except (OSError, ValueError, AttributeError, TypeError, OverflowError):
        log("SRV", 1, "disabled")
        return None
