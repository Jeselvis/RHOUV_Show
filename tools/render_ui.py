#!/usr/bin/env python3
"""
render_ui.py — web monitor for RHOUV render jobs.

Usage:
    .venv/bin/python tools/render_ui.py
    # Open http://localhost:5111
"""
import json
import os
import signal
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from flask import Flask, jsonify, request, render_template_string

app = Flask(__name__)

WORK_DIR    = Path(".render_work")
EPISODES_DIR = Path("../RHOUV/runs")
OUTPUT_DIR  = Path("output")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _load_progress() -> dict | None:
    p = WORK_DIR / "progress.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except Exception:
        return None


def _pid_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _pid_stopped(pid: int) -> bool:
    """True if process exists but is in T (stopped) state."""
    try:
        r = subprocess.run(
            ["ps", "-p", str(pid), "-o", "stat="],
            capture_output=True, text=True,
        )
        return "T" in r.stdout
    except Exception:
        return False


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

@app.route("/api/status")
def api_status():
    progress = _load_progress()
    if not progress:
        return jsonify({"state": "idle"})

    pid = progress.get("pid")
    is_alive   = _pid_running(pid) if pid else False
    is_stopped = _pid_stopped(pid) if pid and is_alive else False

    if is_stopped:
        state = "paused"
    elif is_alive:
        state = "running"
    else:
        output_path = Path(progress.get("output_path", ""))
        state = "done" if output_path.exists() else "stopped"

    frames_dir  = WORK_DIR / "frames"
    frame_files = sorted(frames_dir.glob("frame_*.jpg")) if frames_dir.exists() else []
    frame_count = len(frame_files)

    fps_render    = 0.0
    last_activity = None
    if frame_files:
        last_mtime    = frame_files[-1].stat().st_mtime
        last_activity = datetime.fromtimestamp(last_mtime).strftime("%H:%M:%S")
        if len(frame_files) >= 50:
            span = last_mtime - frame_files[-50].stat().st_mtime
            fps_render = round(50 / span, 1) if span > 0 else 0.0

    completed    = progress.get("completed_scenes", [])
    total_scenes = progress.get("total_scenes", 0)
    if completed and total_scenes:
        avg_frames = sum(s["frame_count"] for s in completed) / len(completed)
        est_total  = int(avg_frames * total_scenes)
        pct        = min(99, int(100 * frame_count / est_total)) if est_total > 0 else 0
    else:
        est_total = 0
        pct       = 0

    elapsed_s = None
    started_at = progress.get("started_at", "")
    if started_at:
        try:
            elapsed_s = int((datetime.now() - datetime.fromisoformat(started_at)).total_seconds())
        except Exception:
            pass

    return jsonify({
        "state":            state,
        "pid":              pid,
        "episode":          Path(progress.get("episode", "")).name,
        "output_path":      progress.get("output_path", ""),
        "started_at":       progress.get("started_at", "")[:19].replace("T", " "),
        "last_updated":     progress.get("last_updated", "")[:19].replace("T", " "),
        "elapsed_s":        elapsed_s,
        "scenes_done":      len(completed),
        "total_scenes":     total_scenes,
        "frame_count":      frame_count,
        "est_total_frames": est_total,
        "pct":              pct,
        "fps_render":       fps_render,
        "last_activity":    last_activity,
        "completed_scenes": completed,
    })


@app.route("/api/pause", methods=["POST"])
def api_pause():
    progress = _load_progress()
    if not progress:
        return jsonify({"ok": False, "error": "no active job"})
    pid = progress.get("pid")
    if not pid or not _pid_running(pid):
        return jsonify({"ok": False, "error": "process not running"})
    try:
        os.kill(pid, signal.SIGSTOP)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


@app.route("/api/resume", methods=["POST"])
def api_resume():
    progress = _load_progress()
    if not progress:
        return jsonify({"ok": False, "error": "no active job"})
    pid = progress.get("pid")
    if not pid:
        return jsonify({"ok": False, "error": "no pid in progress.json"})
    try:
        os.kill(pid, signal.SIGCONT)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


@app.route("/api/kill", methods=["POST"])
def api_kill():
    progress = _load_progress()
    if not progress:
        return jsonify({"ok": False, "error": "no active job"})
    pid = progress.get("pid")
    if not pid or not _pid_running(pid):
        return jsonify({"ok": False, "error": "process not running"})
    try:
        os.kill(pid, signal.SIGCONT)   # resume first if paused
        os.kill(pid, signal.SIGTERM)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


@app.route("/api/episodes")
def api_episodes():
    if not EPISODES_DIR.exists():
        return jsonify([])
    files = sorted(
        (f for f in EPISODES_DIR.glob("episode_*.jsonl") if not f.name.startswith("._")),
        reverse=True,
    )
    return jsonify([str(f) for f in files])


@app.route("/api/outputs")
def api_outputs():
    if not OUTPUT_DIR.exists():
        return jsonify([])
    files = sorted(
        (f for f in OUTPUT_DIR.glob("*.mp4") if not f.name.startswith("._")),
        key=lambda f: f.stat().st_mtime,
        reverse=True,
    )
    result = []
    for f in files:
        st = f.stat()
        result.append({
            "name":     f.name,
            "size_mb":  round(st.st_size / 1_048_576, 1),
            "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
        })
    return jsonify(result)


@app.route("/api/open", methods=["POST"])
def api_open():
    name = (request.json or {}).get("name", "")
    if not name:
        return jsonify({"ok": False, "error": "no name"})
    path = OUTPUT_DIR / name
    if not path.exists() or not path.suffix == ".mp4":
        return jsonify({"ok": False, "error": "file not found"})
    subprocess.Popen(["open", str(path)])
    return jsonify({"ok": True})


@app.route("/api/start", methods=["POST"])
def api_start():
    data     = request.json or {}
    episode  = data.get("episode", "")
    output   = data.get("output") or f"output/episode_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp4"
    clear    = data.get("clear", False)
    do_resume = data.get("resume", False)

    if not episode or not Path(episode).exists():
        return jsonify({"ok": False, "error": f"episode not found: {episode}"})

    if clear and WORK_DIR.exists():
        shutil.rmtree(WORK_DIR)

    OUTPUT_DIR.mkdir(exist_ok=True)

    cmd = [
        sys.executable, "-m", "renderer.render",
        "--episode", episode,
        "--assets", "assets",
        "--workdir", str(WORK_DIR),
        "--output", output,
    ]
    if do_resume and not clear and (WORK_DIR / "progress.json").exists():
        cmd.append("--resume")

    proc = subprocess.Popen(cmd, cwd=Path("."))
    return jsonify({"ok": True, "pid": proc.pid, "cmd": " ".join(cmd)})


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>RHOUV Render</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#0d1117;color:#e6edf3;font-family:'Courier New',monospace;font-size:14px;padding:28px;min-height:100vh}
h1{color:#58a6ff;font-size:18px;letter-spacing:3px;margin-bottom:24px;display:flex;align-items:center;gap:10px}
h1 span{color:#30363d}

.card{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:20px;margin-bottom:18px}
.card-title{color:#8b949e;font-size:10px;letter-spacing:2px;text-transform:uppercase;margin-bottom:16px}

/* Badge */
.badge{display:inline-block;padding:3px 10px;border-radius:12px;font-size:11px;font-weight:bold;letter-spacing:1px}
.badge.running{background:#0d2b0d;color:#3fb950;border:1px solid #3fb950}
.badge.paused {background:#2b2200;color:#d29922;border:1px solid #d29922}
.badge.stopped{background:#2b0d0d;color:#f85149;border:1px solid #f85149}
.badge.done   {background:#0d1a2b;color:#58a6ff;border:1px solid #58a6ff}
.badge.idle   {background:#1c1c1c;color:#8b949e;border:1px solid #484f58}

/* Dot */
.dot{width:8px;height:8px;border-radius:50%;display:inline-block;flex-shrink:0}
.dot.running{background:#3fb950;animation:pulse 1.5s ease-in-out infinite}
.dot.paused {background:#d29922}
.dot.stopped,.dot.idle{background:#484f58}
.dot.done   {background:#58a6ff}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.35}}

/* Progress */
.prog-wrap{background:#21262d;border-radius:4px;height:10px;margin:10px 0 4px;overflow:hidden}
.prog-bar{height:100%;background:#238636;border-radius:4px;transition:width 1.2s ease;position:relative;overflow:hidden;min-width:4px}
.prog-bar.running::after{content:'';position:absolute;top:0;left:-100%;width:100%;height:100%;
  background:linear-gradient(90deg,transparent,rgba(255,255,255,.18),transparent);animation:shimmer 2s linear infinite}
.prog-bar.paused{background:#9e6a03}
@keyframes shimmer{to{left:200%}}

/* Stats grid */
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:16px 0}
.stat{background:#0d1117;padding:12px;border-radius:6px}
.stat .lbl{color:#8b949e;font-size:10px;text-transform:uppercase;letter-spacing:1px;margin-bottom:4px}
.stat .val{color:#e6edf3;font-size:20px;font-weight:bold}
.stat .unit{color:#8b949e;font-size:11px;font-weight:normal}

/* Buttons */
.btn{padding:7px 16px;border-radius:6px;border:1px solid;cursor:pointer;
  font-family:'Courier New',monospace;font-size:12px;letter-spacing:.5px;transition:filter .15s,transform .1s}
.btn:hover:not(:disabled){filter:brightness(1.25)}
.btn:active:not(:disabled){transform:scale(.97)}
.btn:disabled{opacity:.35;cursor:not-allowed}
.btn.pause {background:#21262d;border-color:#d29922;color:#d29922}
.btn.resume{background:#21262d;border-color:#3fb950;color:#3fb950}
.btn.stop  {background:#21262d;border-color:#f85149;color:#f85149}
.btn.start {background:#238636;border-color:#2ea043;color:#fff;padding:9px 22px;font-size:13px}

/* Scene list */
.scene-list{margin-top:14px;border-top:1px solid #21262d;padding-top:12px}
.scene-row{display:flex;align-items:center;gap:14px;padding:5px 6px;border-radius:4px;transition:background .1s}
.scene-row:hover{background:#21262d}
.scene-row .sc-check{color:#3fb950;width:14px}
.scene-row .sc-idx{color:#8b949e;width:68px;font-size:12px}
.scene-row .sc-frames{color:#e6edf3;flex:1;font-size:13px}
.scene-row .sc-start{color:#8b949e;font-size:11px}

/* Form */
.field{margin-bottom:12px}
.field label{display:block;color:#8b949e;font-size:10px;text-transform:uppercase;letter-spacing:1px;margin-bottom:5px}
select,input[type=text]{background:#21262d;border:1px solid #30363d;color:#e6edf3;
  padding:8px 12px;border-radius:6px;font-family:'Courier New',monospace;font-size:13px;width:100%;outline:none}
select:focus,input:focus{border-color:#58a6ff}
.check-row{display:flex;align-items:center;gap:8px;color:#8b949e;font-size:12px;margin-bottom:14px;cursor:pointer}
input[type=checkbox]{width:14px;height:14px;cursor:pointer;accent-color:#3fb950}

.row{display:flex;align-items:center;gap:10px;margin-bottom:10px}
.ep-name{color:#58a6ff;font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.meta{color:#8b949e;font-size:12px;line-height:1.6}

#log{font-size:12px;margin-top:10px;min-height:16px;color:#3fb950}
#log.err{color:#f85149}

/* Output list */
.out-row{display:flex;align-items:center;gap:14px;padding:7px 6px;border-radius:4px;transition:background .1s}
.out-row:hover{background:#21262d}
.out-name{color:#e6edf3;font-size:13px;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.out-meta{color:#8b949e;font-size:11px;white-space:nowrap}
.btn.play{background:#21262d;border-color:#58a6ff;color:#58a6ff;padding:4px 12px;font-size:11px}
</style>
</head>
<body>
<h1>◈ RHOUV <span>/</span> RENDER MONITOR</h1>

<div class="card" id="job-card">
  <div class="card-title">Current Job</div>
  <div id="job-content" style="color:#8b949e">Loading…</div>
</div>

<div class="card">
  <div class="card-title">Finished Jobs</div>
  <div id="outputs-content" style="color:#8b949e">Loading…</div>
</div>

<div class="card">
  <div class="card-title">Start Render</div>
  <div class="field">
    <label>Episode</label>
    <select id="ep-sel" onchange="updateOutput()"><option value="">Loading episodes…</option></select>
  </div>
  <div class="field">
    <label>Output path</label>
    <input type="text" id="out-path" placeholder="output/episode_auto.mp4">
  </div>
  <label class="check-row">
    <input type="checkbox" id="clear-wd">
    Clear workdir (fresh start, discards resume data)
  </label>
  <button class="btn start" onclick="startRender()">▶ Start Render</button>
  <div id="log"></div>
</div>

<script>
const fmt = n => n != null ? Number(n).toLocaleString() : '—';

function hms(sec) {
  if (!sec) return '—';
  const h = Math.floor(sec/3600), m = Math.floor((sec%3600)/60), s = sec%60;
  if (h) return `${h}h ${String(m).padStart(2,'0')}m`;
  if (m) return `${m}m ${String(s).padStart(2,'0')}s`;
  return `${s}s`;
}

function renderJob(d) {
  const el = document.getElementById('job-content');
  if (d.state === 'idle') {
    el.innerHTML = '<span style="color:#8b949e">No active job. Use the form below to start one.</span>';
    return;
  }

  const cls = d.state;
  const pct = d.pct || 0;
  const canPause  = d.state === 'running';
  const canResume = d.state === 'paused';
  const canStop   = d.state === 'running' || d.state === 'paused';

  const scenes = (d.completed_scenes || []).map(s => `
    <div class="scene-row">
      <span class="sc-check">✓</span>
      <span class="sc-idx">Scene ${String(s.index).padStart(2,'0')}</span>
      <span class="sc-frames">${fmt(s.frame_count)} frames</span>
      <span class="sc-start">@ ${fmt(s.frame_start)}</span>
    </div>`).join('');

  const progCls = d.state === 'paused' ? 'paused' : d.state === 'running' ? 'running' : '';

  el.innerHTML = `
    <div class="row">
      <span class="dot ${cls}"></span>
      <span class="badge ${cls}">${d.state.toUpperCase()}</span>
      <span class="ep-name">${d.episode || '—'}</span>
    </div>
    <div class="meta">
      Output: ${d.output_path || '—'}<br>
      Started: ${d.started_at || '—'} &nbsp;|&nbsp; Elapsed: ${hms(d.elapsed_s)}
      ${d.pid ? ` &nbsp;|&nbsp; PID: ${d.pid}` : ''}
    </div>

    <div style="margin-top:18px">
      <div style="display:flex;justify-content:space-between;font-size:12px;margin-bottom:2px">
        <span>Scenes ${d.scenes_done || 0} / ${d.total_scenes || '?'}</span>
        <span style="color:#58a6ff;font-weight:bold;font-size:15px">${pct}%</span>
      </div>
      <div class="prog-wrap"><div class="prog-bar ${progCls}" style="width:${pct}%"></div></div>
      <div style="color:#8b949e;font-size:11px;text-align:right">${fmt(d.frame_count)} / ~${fmt(d.est_total_frames)} frames</div>
    </div>

    <div class="stats">
      <div class="stat">
        <div class="lbl">Frames written</div>
        <div class="val">${fmt(d.frame_count)}</div>
      </div>
      <div class="stat">
        <div class="lbl">Render rate</div>
        <div class="val">${d.fps_render || 0}<span class="unit"> f/s</span></div>
      </div>
      <div class="stat">
        <div class="lbl">Last scene save</div>
        <div class="val" style="font-size:14px">${(d.last_updated||'—').split(' ')[1]||'—'}</div>
      </div>
    </div>

    <div style="display:flex;gap:10px">
      <button class="btn pause"  onclick="doPause()"  ${canPause  ?'':'disabled'}>⏸ Pause</button>
      <button class="btn resume" onclick="doResume()" ${canResume ?'':'disabled'}>▶ Resume</button>
      <button class="btn stop"   onclick="doStop()"   ${canStop   ?'':'disabled'}>⏹ Stop</button>
    </div>

    ${scenes ? `<div class="scene-list">
      <div style="color:#8b949e;font-size:10px;text-transform:uppercase;letter-spacing:1px;margin-bottom:8px">Completed Scenes</div>
      ${scenes}</div>` : ''}
  `;
}

async function fetchStatus() {
  try {
    const r = await fetch('/api/status');
    renderJob(await r.json());
  } catch(e) {}
}

async function doPause()  { await fetch('/api/pause',  {method:'POST'}); setTimeout(fetchStatus,400); }
async function doResume() { await fetch('/api/resume', {method:'POST'}); setTimeout(fetchStatus,400); }
async function doStop() {
  if (!confirm('Stop render?\n\nProgress up to the last completed scene checkpoint is saved.\nYou can resume later with --resume.')) return;
  await fetch('/api/kill', {method:'POST'});
  setTimeout(fetchStatus, 1200);
}

async function loadEpisodes() {
  try {
    const r   = await fetch('/api/episodes');
    const eps = await r.json();
    const sel = document.getElementById('ep-sel');
    sel.innerHTML = eps.length
      ? eps.map(e => `<option value="${e}">${e.split('/').pop()}</option>`).join('')
      : '<option value="">No episodes found in ../RHOUV/runs/</option>';
    updateOutput();
  } catch(e) {}
}

function updateOutput() {
  const sel = document.getElementById('ep-sel');
  const ep  = (sel.value||'').split('/').pop().replace('.jsonl','');
  const ts  = new Date().toISOString().slice(0,10).replace(/-/g,'');
  document.getElementById('out-path').value = ep ? `output/${ep}_${ts}.mp4` : '';
}

async function startRender() {
  const episode = document.getElementById('ep-sel').value;
  const output  = document.getElementById('out-path').value.trim();
  const clear   = document.getElementById('clear-wd').checked;
  const log     = document.getElementById('log');

  log.className = '';
  if (!episode) { log.className='err'; log.textContent='Select an episode first.'; return; }

  log.textContent = 'Starting…';
  try {
    const r = await fetch('/api/start', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({episode, output: output||undefined, clear}),
    });
    const d = await r.json();
    if (d.ok) {
      log.textContent = `Started — PID ${d.pid}`;
      setTimeout(fetchStatus, 2500);
    } else {
      log.className = 'err';
      log.textContent = `Error: ${d.error}`;
    }
  } catch(e) {
    log.className = 'err';
    log.textContent = `Request failed: ${e}`;
  }
}

    async function loadOutputs() {
      try {
        const r    = await fetch('/api/outputs');
        const list = await r.json();
        const el   = document.getElementById('outputs-content');
        if (!list.length) {
          el.innerHTML = '<span style="color:#8b949e">No MP4s in output/ yet.</span>';
          return;
        }
        el.innerHTML = list.map(f => `
          <div class="out-row">
            <span class="out-name">${f.name}</span>
            <span class="out-meta">${f.size_mb} MB &nbsp;·&nbsp; ${f.modified}</span>
            <button class="btn play" onclick="openFile('${f.name.replace(/'/g,"\\'")}')">▶ Open</button>
          </div>`).join('');
      } catch(e) {}
    }

    async function openFile(name) {
      const r = await fetch('/api/open', {
        method: 'POST',
        headers: {'Content-Type':'application/json'},
        body: JSON.stringify({name}),
      });
      const d = await r.json();
      if (!d.ok) alert('Could not open: ' + d.error);
    }

fetchStatus();
loadEpisodes();
loadOutputs();
setInterval(fetchStatus, 3000);
setInterval(loadOutputs, 15000);
</script>
</body>
</html>"""

@app.route("/")
def index():
    return render_template_string(HTML)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 5111
    print(f"Render monitor: http://localhost:{port}")
    app.run(host="0.0.0.0", port=port, debug=False)
