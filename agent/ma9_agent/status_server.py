"""Read-only local MP dashboard. No external binds or third-party resources."""
from __future__ import annotations
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from .ma9_log import log

HTML = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MA9 · 当前任务</title>
<style>body{margin:6vh auto;max-width:680px;padding:16px;background:#102035;color:#eff6ff;font:16px system-ui}
h1{font-size:23px;color:#7de9c1}div{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}
section{padding:18px;border-radius:12px;background:#20344d}b{display:block;font-size:22px;overflow-wrap:anywhere}
small{color:#c5d7eb}p{line-height:1.7}</style><h1>MA9 · 经典多人</h1><div></div><p></p>
<script>
async function update(){
try{const s=await (await fetch('/status',{cache:'no-store'})).json();
const grid=document.querySelector('div');grid.replaceChildren();
for(const [k,v] of Object.entries({阶段:s.phase,赛道:s.track,完成局数:s.completed,连胜:s.win_streak,
运行秒数:s.elapsed_s,最近弹窗:s.popup})){
 const box=document.createElement('section'),a=document.createElement('small'),b=document.createElement('b');
 a.textContent=k;b.textContent=v??'—';box.append(a,b);grid.append(box)}
 document.querySelector('p').textContent='最近快照 '+(s.updated_at??'暂无');
}catch{document.querySelector('p').textContent='服务未连接，当前显示上次快照'}}
update();setInterval(update,3000)
</script></html>"""


def project(stats):
    wins = 0
    for rank in reversed(stats.get("finish_ranks", [])):
        if rank != 1:
            break
        wins += 1
    if len(stats.get("finish_ranks", [])) != stats.get("matches_completed", 0):
        wins = None
    return dict(phase=stats.get("phase", "idle"), track=stats.get("track"),
                completed=stats.get("matches_completed", 0), win_streak=wins,
                elapsed_s=stats.get("elapsed_s", 0), popup=stats.get("popup"),
                updated_at=stats.get("updated_at_iso"))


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
    current = Path(root) / "debug/mp_status.json"

    def read():
        try:
            return json.loads(current.read_bytes())
        except (OSError, ValueError):
            return {}

    try:
        return start_server(json.loads(path.read_bytes()), read) if path.is_file() else None
    except (OSError, ValueError, AttributeError, TypeError, OverflowError):
        log("SRV", 1, "disabled")
        return None
