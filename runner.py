"""Local job desk for the transcript engine (same pattern as the X desk at 127.0.0.1:8765).

    python runner.py            serve http://127.0.0.1:8766 (pythonw runner.py at logon: see RUNBOOK.md)

Claude starts runs by opening http://127.0.0.1:8766 in the user's Chrome and calling the API from that page;
no typing into a terminal and no desktop control. The user can use the same page by hand.

  GET  /                  small page: allowed commands, recent runs, live log
  GET  /api/status        {busy, current, runs:[...]}
  GET  /api/log?id=ID     {id, cmd, state, exit, log}
  POST /api/run           body {"cmd": "fetch --tickers NVDA,MU"}  -> {id}
Safety: binds to 127.0.0.1 only; runs only `python run.py <subcommand>` for the subcommands in ALLOWED (no
shell, arguments passed as a list); one run at a time; POSTs must come from this page (Origin check) so other
websites open in the browser cannot start runs.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PORT = 8766
ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}
ALLOWED = {"doctor", "universe", "calendar", "fetch", "inbox", "process", "reparse", "clean", "coverage",
           "report", "deepdive", "v0", "backfill", "quartr-doctor", "quartr-dry-run", "quartr-pull",
           "audio", "preview", "scorecard", "calls", "pip-install", "android-doctor", "android-move"}
LOGS = ROOT / "logs" / "runner"
RUNS: list[dict] = []
LOCK = threading.Lock()


def _argv(cmd: str) -> list[str]:
    parts = shlex.split(cmd.replace("\\", "\\\\"), posix=True)   # keep Windows backslashes (E:\\Android)
    if not parts or parts[0] not in ALLOWED:
        raise ValueError(f"not allowed: {parts[0] if parts else '(empty)'}; allowed: {', '.join(sorted(ALLOWED))}")
    if any(p in ("&", "|", ">", "<", "&&", "||") for p in parts):
        raise ValueError("shell operators are not allowed")
    if parts[0] == "pip-install":
        return [sys.executable, "-m", "pip", "install", "-q", "-r", "requirements.txt"]
    py = sys.executable.replace("pythonw.exe", "python.exe")
    return [py, "run.py", *parts]


def _run(job: dict):
    LOGS.mkdir(parents=True, exist_ok=True)
    path = LOGS / f"{job['id']}.log"
    job["log_path"] = str(path)
    with open(path, "w", encoding="utf-8", errors="replace") as fh:
        fh.write(f"$ {job['cmd']}\n")
        fh.flush()
        try:
            p = subprocess.Popen(job["argv"], cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            job["exit"] = p.wait()
        except Exception as e:  # noqa: BLE001
            fh.write(f"\nrunner error: {e}\n")
            job["exit"] = -1
    job["state"] = "done" if job["exit"] == 0 else "failed"
    job["ended"] = time.strftime("%Y-%m-%d %H:%M:%S")
    (ROOT / "logs").mkdir(exist_ok=True)
    (ROOT / "logs" / "last_run.log").write_text(path.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")


def start(cmd: str) -> dict:
    with LOCK:
        if any(j["state"] == "running" for j in RUNS):
            raise RuntimeError("another run is in progress")
        job = {"id": time.strftime("%Y%m%d-%H%M%S"), "cmd": cmd, "argv": _argv(cmd), "state": "running",
               "exit": None, "started": time.strftime("%Y-%m-%d %H:%M:%S"), "ended": None}
        RUNS.append(job)
        del RUNS[:-50]
    threading.Thread(target=_run, args=(job,), daemon=True).start()
    return job


PAGE = """<!doctype html><meta charset=utf-8><title>Transcript engine desk</title>
<style>body{font:14px system-ui;margin:24px;max-width:900px}pre{background:#f6f8fa;padding:10px;white-space:pre-wrap;
max-height:60vh;overflow:auto}input{width:70%;font:14px monospace}td{padding:2px 8px}</style>
<h2>Transcript engine desk</h2><p>Runs <code>python run.py &lt;command&gt;</code>. Allowed: %ALLOWED%</p>
<input id=c placeholder="fetch --tickers NVDA,MU"> <button onclick=go()>Run</button>
<table id=t></table><pre id=l></pre>
<script>
async function go(){const r=await fetch('/api/run',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({cmd:document.getElementById('c').value})});document.getElementById('l').textContent=JSON.stringify(await r.json())}
async function tick(){const s=await (await fetch('/api/status')).json();document.getElementById('t').innerHTML=
s.runs.slice().reverse().map(j=>`<tr><td>${j.started}</td><td>${j.state}</td><td>${j.exit??''}</td><td><a href="#" onclick="show('${j.id}')">${j.cmd}</a></td></tr>`).join('');
if(s.runs.length&&!window.cur)show(s.runs[s.runs.length-1].id)}
async function show(id){window.cur=id;const j=await (await fetch('/api/log?id='+id)).json();document.getElementById('l').textContent=j.log}
setInterval(()=>{tick();if(window.cur)show(window.cur)},2000);tick()
</script>"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, obj, ctype="application/json"):
        body = obj.encode() if isinstance(obj, str) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):  # quiet
        pass

    def do_GET(self):
        if self.path == "/":
            return self._send(200, PAGE.replace("%ALLOWED%", ", ".join(sorted(ALLOWED))), "text/html; charset=utf-8")
        if self.path == "/api/status":
            return self._send(200, {"busy": any(j["state"] == "running" for j in RUNS),
                                    "runs": [{k: j[k] for k in ("id", "cmd", "state", "exit", "started", "ended")}
                                             for j in RUNS]})
        if self.path.startswith("/api/log"):
            jid = self.path.partition("id=")[2]
            job = next((j for j in RUNS if j["id"] == jid), None)
            if not job:
                return self._send(404, {"error": "unknown id"})
            log = ""
            if job.get("log_path"):
                try:       # the log is open for writing by the run: read the bytes, never fail the request
                    with open(job["log_path"], "rb") as fh:
                        log = fh.read().decode("utf-8", errors="replace")
                except OSError as e:
                    log = f"(log not readable yet: {e})"
            return self._send(200, {"id": jid, "cmd": job["cmd"], "state": job["state"], "exit": job["exit"],
                                    "log": log[-60000:]})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.headers.get("Origin") not in ORIGINS:
            return self._send(403, {"error": "runs can only be started from the desk page"})
        if self.path != "/api/run":
            return self._send(404, {"error": "not found"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0") or 0)) or b"{}")
            job = start(str(body.get("cmd", "")).strip())
            return self._send(200, {"id": job["id"], "cmd": job["cmd"]})
        except (ValueError, RuntimeError) as e:
            return self._send(400, {"error": str(e)})


def main():
    if sys.stderr is None:      # pythonw has no console: keep server errors in a file instead of losing them
        LOGS.mkdir(parents=True, exist_ok=True)
        sys.stderr = sys.stdout = open(LOGS / "desk.log", "a", encoding="utf-8", buffering=1)
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print(f"The desk is already running on http://127.0.0.1:{PORT}")
        return
    print(f"Transcript engine desk on http://127.0.0.1:{PORT}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("desk stopped")


if __name__ == "__main__":
    main()
