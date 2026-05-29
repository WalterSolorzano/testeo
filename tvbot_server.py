"""Stateful TV bot backend used by the listener and GUI.

The original stub only exposed ping/state/shutdown, which left the listener,
queue controls and playlist import paths returning 404. This version keeps the
backend intentionally small, but it now persists state, supports the control
surface expected by the GUI, and skips broken playlist entries instead of
aborting the whole import.
"""

import atexit
import json
import logging
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, redirect, render_template, request

from my_library_module import register_library_routes

try:
    import yt_dlp
except Exception:  # pragma: no cover - optional dependency is installed in requirements
    yt_dlp = None

try:
    from smart_resolver import resolve_auto_smart
except Exception:  # pragma: no cover - fallback if the resolver cannot be imported
    resolve_auto_smart = None


BASE_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
SERVER_PID_FILE = BASE_DIR / "tvbot_server.pid"
PENDING_STARTUP_FILE = BASE_DIR / "tvbot_startup_request.json"
STATE_FILE = BASE_DIR / "tvbot_state.json"
LOG_FILE = BASE_DIR / "tvbot.log"
ENV_FILE = BASE_DIR / ".env"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s: %(message)s",
    handlers=[logging.FileHandler(LOG_FILE, encoding="utf-8"), logging.StreamHandler()],
)
logger = logging.getLogger("tvbot_server")

STATE_LOCK = threading.RLock()
VALID_QUALITY = {"auto", "baja", "media", "alta"}


def read_env_values(path: Path = ENV_FILE) -> dict[str, str]:
    result: dict[str, str] = {}
    if not path.exists():
        return result
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        result[key.strip()] = value.strip().strip('"').strip("'")
    return result


def read_json_file(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def write_json_file(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")


def read_pending_startup() -> dict | None:
    payload = read_json_file(PENDING_STARTUP_FILE)
    return payload if isinstance(payload, dict) else None


def consume_pending_startup() -> dict | None:
    payload = read_pending_startup()
    try:
        if PENDING_STARTUP_FILE.exists():
            PENDING_STARTUP_FILE.unlink()
    except Exception:
        pass
    return payload


def write_pid_file() -> None:
    try:
        SERVER_PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass


def remove_pid_file() -> None:
    try:
        if SERVER_PID_FILE.exists():
            SERVER_PID_FILE.unlink()
    except Exception:
        pass


def default_state() -> dict[str, Any]:
    env = read_env_values()
    return {
        "paused": False,
        "volume": 1.0,
        "quality_mode": env.get("TV_QUALITY_MODE", "auto") or "auto",
        "max_queue": 30,
        "last_error": "",
        "status_message": "",
        "mirror_active": False,
        "playlist_url": "",
        "playlist_start_index": 1,
        "playlist_current_index": 0,
        "playlist_resume_index": 0,
        "playlist_last_title": "",
        "playlist_last_updated_at": 0.0,
        "current": None,
        "queue": [],
        "saved_at": time.time(),
    }


def normalize_item(item: Any) -> dict | None:
    if not isinstance(item, dict):
        return None

    original_url = str(
        item.get("original_url")
        or item.get("webpage_url")
        or item.get("url")
        or ""
    ).strip()
    direct_url = str(item.get("direct_url") or original_url).strip()
    title = str(item.get("title") or item.get("fulltitle") or "Video").strip()
    if not original_url and not direct_url:
        return None

    normalized = {
        "id": str(item.get("id") or uuid.uuid4()),
        "original_url": original_url or direct_url,
        "direct_url": direct_url or original_url,
        "title": title,
        "created_at": float(item.get("created_at") or time.time()),
    }

    if item.get("playlist_url"):
        normalized["playlist_url"] = str(item.get("playlist_url") or "").strip()
    if item.get("playlist_index") is not None:
        try:
            normalized["playlist_index"] = int(item.get("playlist_index") or 0)
        except Exception:
            normalized["playlist_index"] = 0

    return normalized


def load_state(rehydrate: bool = False) -> dict[str, Any]:
    state = default_state()
    payload = read_json_file(STATE_FILE)
    if not isinstance(payload, dict):
        return state

    for key in (
        "paused",
        "volume",
        "quality_mode",
        "max_queue",
        "last_error",
        "status_message",
        "mirror_active",
        "playlist_url",
        "playlist_start_index",
        "playlist_current_index",
        "playlist_resume_index",
        "playlist_last_title",
        "playlist_last_updated_at",
    ):
        if key in payload:
            state[key] = payload[key]

    current = normalize_item(payload.get("current"))
    queue = [normalize_item(item) for item in (payload.get("queue") or [])]
    state["current"] = current
    state["queue"] = [item for item in queue if item is not None][: max(1, int(state.get("max_queue", 30)))]
    state["saved_at"] = float(payload.get("saved_at") or time.time())

    if rehydrate:
        if state["current"]:
            state["current"] = resolve_stream_item(state["current"])
        state["queue"] = [resolved for resolved in (resolve_stream_item(item) for item in state["queue"]) if resolved]

    return state


def save_state(state: dict[str, Any]) -> None:
    with STATE_LOCK:
        state["saved_at"] = time.time()
        write_json_file(STATE_FILE, state)


def is_local_request() -> bool:
    remote = (request.remote_addr or "").strip()
    return remote in ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def resolve_stream_item(item: dict | None) -> dict | None:
    normalized = normalize_item(item)
    if not normalized:
        return None

    source_url = normalized.get("original_url") or normalized.get("direct_url") or ""
    resolved_url = normalized.get("direct_url") or source_url

    if source_url and resolve_auto_smart:
        try:
            result = resolve_auto_smart(source_url, timeout_per_level=8.0)
            if result.ok and result.direct_url:
                resolved_url = result.direct_url
                if result.title:
                    normalized["title"] = result.title
        except Exception as exc:
            logger.warning("No se pudo resolver URL para %s: %s", source_url, exc)

    normalized["direct_url"] = resolved_url or source_url
    return normalized


def make_queue_entry(url: str, title: str = "Video") -> dict:
    return {
        "id": str(uuid.uuid4()),
        "original_url": url,
        "direct_url": url,
        "title": title,
        "created_at": time.time(),
    }


def extract_playlist_entries(url: str, start: int, limit: int) -> list[dict]:
    if yt_dlp is None:
        raise RuntimeError("yt-dlp no esta disponible")

    ydl_opts = {
        "quiet": True,
        "noplaylist": False,
        "ignoreerrors": True,
        "skip_download": True,
        "extract_flat": True,
        "socket_timeout": 20,
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)

    entries = []
    raw_entries = []
    if isinstance(info, dict):
        raw_entries = list(info.get("entries") or [])

    start_index = max(1, int(start))
    end_index = min(len(raw_entries), start_index - 1 + max(1, int(limit)))

    for playlist_index, raw_entry in enumerate(raw_entries[start_index - 1 : end_index], start=start_index):
        if not raw_entry or not isinstance(raw_entry, dict):
            continue

        entry_id = str(raw_entry.get("id") or raw_entry.get("url") or "").strip()
        if not entry_id:
            continue

        original_url = str(raw_entry.get("webpage_url") or raw_entry.get("url") or "").strip()
        if not original_url:
            if entry_id.startswith("http://") or entry_id.startswith("https://"):
                original_url = entry_id
            else:
                original_url = f"https://www.youtube.com/watch?v={entry_id}"

        title = str(raw_entry.get("title") or raw_entry.get("fulltitle") or f"Video {entry_id}").strip()
        normalized = normalize_item({"original_url": original_url, "title": title, "id": entry_id})
        if normalized:
            normalized["playlist_url"] = url
            normalized["playlist_index"] = playlist_index
            entries.append(normalized)

    return entries


def set_current(state: dict[str, Any], item: dict | None) -> None:
    normalized = resolve_stream_item(item)
    state["current"] = normalized
    state["paused"] = False
    state["last_error"] = ""

    if normalized and normalized.get("playlist_url"):
        playlist_index = int(normalized.get("playlist_index") or 0)
        state["playlist_url"] = str(normalized.get("playlist_url") or state.get("playlist_url") or "")
        state["playlist_current_index"] = playlist_index
        state["playlist_resume_index"] = playlist_index + 1 if playlist_index else 0
        state["playlist_last_title"] = str(normalized.get("title") or "")
        state["playlist_last_updated_at"] = time.time()
    else:
        state["playlist_current_index"] = 0
        state["playlist_resume_index"] = 0
        state["playlist_last_title"] = ""
        state["playlist_last_updated_at"] = 0.0


def pop_next(state: dict[str, Any]) -> None:
    queue = state.get("queue") or []
    if not queue:
        state["current"] = None
        return
    set_current(state, queue.pop(0))
    state["queue"] = queue


def build_state_payload() -> dict[str, Any]:
    with STATE_LOCK:
        state = load_state()

    pending = read_pending_startup()
    return {
        "ok": True,
        "paused": bool(state.get("paused", False)),
        "volume": float(state.get("volume", 1.0)),
        "quality_mode": str(state.get("quality_mode", "auto")),
        "max_queue": int(state.get("max_queue", 30)),
        "last_error": str(state.get("last_error", "")),
        "status_message": str(state.get("status_message", "")),
        "mirror_active": bool(state.get("mirror_active", False)),
        "playlist_url": str(state.get("playlist_url", "")),
        "playlist_start_index": int(state.get("playlist_start_index", 1)),
        "playlist_current_index": int(state.get("playlist_current_index", 0)),
        "playlist_resume_index": int(state.get("playlist_resume_index", 0)),
        "playlist_last_title": str(state.get("playlist_last_title", "")),
        "playlist_last_updated_at": float(state.get("playlist_last_updated_at", 0.0)),
        "current": state.get("current"),
        "queue": state.get("queue", []),
        "pending_startup": pending,
        "queue_size": len(state.get("queue", [])),
    }


def apply_pending_startup(state: dict[str, Any]) -> None:
    pending = consume_pending_startup()
    if not pending:
        return

    action = str(pending.get("action", "")).strip()
    url = str(pending.get("url", "")).strip()

    if action == "play_url" and url:
        set_current(state, make_queue_entry(url, "Video solicitado por Telegram"))
        state["status_message"] = "Reproduccion solicitada desde listener"
        save_state(state)
        logger.info("Startup handoff: play_url %s", url)
        return

    if action == "play_resume":
        state["paused"] = False
        if state.get("current"):
            state["current"] = resolve_stream_item(state.get("current"))
        elif state.get("queue"):
            pop_next(state)
        state["status_message"] = "Reanudado desde listener"
        save_state(state)
        logger.info("Startup handoff: play_resume")
        return

    logger.info("Pending startup request ignorada: %s", pending)


def build_web_app() -> Flask:
    app = Flask(__name__)
    register_library_routes(app)

    @app.get("/")
    def root_page():
        return redirect("/home")

    @app.get("/dashboard")
    def dashboard_alias():
        return redirect("/admin")

    @app.get("/admin")
    def admin_page():
        return render_template("tvbot_admin.html")

    @app.get("/watch")
    def player_page():
        return """
<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>TV Bot Studio - TV</title>
  <style>
        :root { color-scheme: dark; --bg:#06101f; --panel:#0f172a; --line:#223047; --text:#f8fafc; --muted:#94a3b8; --accent:#22c55e; }
        * { box-sizing:border-box; }
        body { margin:0; font-family:Segoe UI, sans-serif; background:radial-gradient(circle at top, #1d3557 0%, var(--bg) 52%); color:var(--text); min-height:100vh; }
        .wrap { width:min(1400px, 96vw); margin:0 auto; padding:18px; }
        .top { display:flex; justify-content:space-between; gap:12px; align-items:center; background:rgba(15,23,42,.92); border:1px solid var(--line); border-radius:18px; padding:14px 16px; margin-bottom:14px; }
        .title { font-size:22px; font-weight:800; margin:0; }
        .meta { color:var(--muted); margin-top:4px; font-size:14px; }
        .pill { display:inline-block; padding:6px 12px; border-radius:999px; background:rgba(34,197,94,.16); color:#bbf7d0; font-size:12px; font-weight:700; white-space:nowrap; }
        .nowcard { display:grid; grid-template-columns:minmax(0, 1fr) auto; gap:12px; align-items:center; background:rgba(15,23,42,.86); border:1px solid var(--line); border-radius:18px; padding:14px 16px; margin-bottom:14px; }
        .nowtitle { margin:0; font-size:18px; font-weight:800; }
        .nowurl { color:var(--muted); font-size:13px; word-break:break-word; margin-top:4px; }
        .nowstat { text-align:right; }
        .nowstat .label { margin-bottom:6px; }
        .shell { display:grid; gap:14px; grid-template-columns:minmax(0, 2.2fr) minmax(280px, 1fr); align-items:start; }
        .player { position:relative; background:#000; border:1px solid var(--line); border-radius:18px; overflow:hidden; min-height:62vh; }
        video { width:100%; height:62vh; display:block; background:#000; object-fit:contain; }
        .empty { position:absolute; inset:0; display:grid; place-items:center; padding:24px; text-align:center; color:var(--muted); background:linear-gradient(180deg, rgba(2,6,23,.28), rgba(2,6,23,.75)); }
        .side { display:grid; gap:14px; }
        .card { background:rgba(15,23,42,.92); border:1px solid var(--line); border-radius:18px; padding:14px; }
        .label { color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.08em; margin-bottom:8px; }
        .value { font-size:16px; font-weight:700; word-break:break-word; }
        .queue { margin:0; padding-left:18px; max-height:46vh; overflow:auto; }
        .queue li { margin:0 0 8px; color:var(--text); }
        .queue li.active { color:#86efac; font-weight:700; }
        .links { display:flex; gap:10px; flex-wrap:wrap; margin-top:10px; }
        .btn { appearance:none; border:1px solid var(--line); border-radius:10px; background:var(--accent); color:#052e16; padding:10px 14px; font-weight:800; text-decoration:none; }
        .btn.secondary { background:transparent; color:var(--text); }
        @media (max-width: 980px) { .shell { grid-template-columns:1fr; } video { height:52vh; } .player { min-height:auto; } }
  </style>
</head>
<body>
  <div class="wrap">
        <div class="top">
            <div>
                <h1 class="title">TV Bot Studio</h1>
                <div class="meta" id="meta">Esperando contenido...</div>
      </div>
            <div class="pill" id="status">Cargando...</div>
    </div>

        <div class="nowcard">
            <div>
                <h2 class="nowtitle" id="currentTitle">Esperando video...</h2>
                <div class="nowurl" id="currentUrl">Manda una playlist o un link al bot.</div>
            </div>
            <div class="nowstat">
                <div class="label">Cola</div>
                <div class="value" id="queueSize">0</div>
            </div>
        </div>

        <div class="shell">
            <div class="player">
                <video id="videoPlayer" controls autoplay playsinline preload="metadata"></video>
                <div class="empty" id="emptyState">No hay video en reproduccion.</div>
            </div>

            <div class="side">
                <div class="card">
                    <div class="label">Siguiente en cola</div>
                    <div class="value" id="nextTitle">-</div>
                    <div class="meta" id="nextUrl"></div>
                </div>
                <div class="card">
                    <div class="label">Cola completa</div>
                    <ol class="queue" id="queueList"></ol>
                    <div class="links">
                        <a class="btn" href="/remote" target="_blank" rel="noreferrer">Abrir control</a>
                        <a class="btn secondary" href="/api/state" target="_blank" rel="noreferrer">Ver JSON</a>
                    </div>
                </div>
      </div>
    </div>
  </div>
  <script>
        const videoPlayer = document.getElementById('videoPlayer');
        const emptyState = document.getElementById('emptyState');
        const currentTitle = document.getElementById('currentTitle');
        const currentUrl = document.getElementById('currentUrl');
        const nextTitle = document.getElementById('nextTitle');
        const nextUrl = document.getElementById('nextUrl');
        const queueList = document.getElementById('queueList');
        const status = document.getElementById('status');
        const meta = document.getElementById('meta');

        let lastCurrentId = null;

    async function refresh() {
      try {
        const res = await fetch('/api/state', { cache: 'no-store' });
                if (!res.ok) return;
        const data = await res.json();
                const rawQueue = Array.isArray(data.queue) ? data.queue : [];
                let current = data.current || null;
                const queue = current ? rawQueue : rawQueue.slice(current ? 1 : (rawQueue.length ? 1 : 0));
                if (!current && rawQueue.length) {
                    current = rawQueue[0];
                }
                const nextItem = queue[0] || null;

                status.textContent = data.paused ? 'Pausado' : 'Ejecutando';
                meta.textContent = data.status_message || (current ? 'Reproduciendo contenido' : 'Esperando contenido');
                document.title = current ? `${current.title || 'TV Bot Studio'} - TV` : 'TV Bot Studio - TV';
                document.getElementById('queueSize').textContent = String(rawQueue.length);

                currentTitle.textContent = current ? (current.title || 'Reproduciendo') : 'Esperando video...';
                currentUrl.textContent = current ? (current.original_url || current.direct_url || '') : 'Manda una playlist o un link al bot.';
                nextTitle.textContent = nextItem ? (nextItem.title || 'Video') : '-';
                nextUrl.textContent = nextItem ? (nextItem.original_url || '') : '';

        queueList.innerHTML = '';
        queue.forEach((item, index) => {
          const li = document.createElement('li');
                    li.textContent = item.title || item.original_url || 'Video';
                    if (index === 0) li.className = 'active';
          queueList.appendChild(li);
        });

                if (current && current.direct_url) {
                    emptyState.style.display = 'none';
                    const currentId = String(current.id || current.direct_url || '');
                    if (currentId !== lastCurrentId || videoPlayer.src !== current.direct_url) {
                        lastCurrentId = currentId;
                        videoPlayer.src = current.direct_url;
                        videoPlayer.load();
                        videoPlayer.play().catch(() => {});
                    }
                } else {
                    lastCurrentId = null;
                    videoPlayer.removeAttribute('src');
                    videoPlayer.load();
                    emptyState.style.display = 'grid';
                }

                if (data.paused) {
                    if (!videoPlayer.paused) videoPlayer.pause();
                } else if (current && current.direct_url) {
                    videoPlayer.play().catch(() => {});
                }
      } catch (error) {
                status.textContent = 'Error leyendo estado';
      }
    }

                videoPlayer.addEventListener('ended', async () => {
                        try {
                                await fetch('/api/control/next', { method: 'POST' });
                        } catch (error) {}
                        refresh();
                });

    refresh();
    setInterval(refresh, 2500);
  </script>
</body>
</html>
"""

    @app.get("/remote")
    def remote_page():
        return """
<!doctype html>
<html lang="es">
<head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>TV Bot Studio - Control</title>
    <style>
        :root { color-scheme: dark; --bg:#0f172a; --panel:#111827; --line:#243247; --text:#f8fafc; --muted:#94a3b8; --accent:#3b82f6; }
        body { margin:0; font-family:Segoe UI, sans-serif; background:radial-gradient(circle at top, #1f2937, var(--bg)); color:var(--text); min-height:100vh; }
        .wrap { max-width:960px; margin:0 auto; padding:24px; }
        .hero { background:linear-gradient(180deg, rgba(59,130,246,.16), rgba(17,24,39,.9)); border:1px solid var(--line); border-radius:18px; padding:24px; }
        .title { font-size:28px; font-weight:800; margin:0 0 8px; }
        .sub { color:var(--muted); margin:0 0 18px; }
        .grid { display:grid; gap:14px; grid-template-columns:repeat(auto-fit, minmax(220px, 1fr)); margin-top:18px; }
        .card { background:rgba(17,24,39,.92); border:1px solid var(--line); border-radius:14px; padding:14px; }
        .label { color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.08em; margin-bottom:8px; }
        .value { font-size:16px; font-weight:700; word-break:break-word; }
        .queue li { margin:0 0 10px; color:var(--text); }
        .pill { display:inline-block; margin-top:8px; padding:4px 10px; border-radius:999px; background:rgba(59,130,246,.18); color:#bfdbfe; font-size:12px; font-weight:700; }
        .actions { margin-top:18px; display:flex; gap:10px; flex-wrap:wrap; }
        .btn { appearance:none; border:1px solid var(--line); border-radius:10px; background:var(--accent); color:white; padding:10px 14px; font-weight:700; text-decoration:none; }
        .btn.secondary { background:transparent; }
    </style>
</head>
<body>
    <div class="wrap">
        <div class="hero">
            <h1 class="title">TV Bot Studio</h1>
            <p class="sub">Panel remoto para la PC. La pantalla de TV real vive en la raíz <code>/</code> o en <code>/watch</code>.</p>
            <div class="grid">
                <div class="card"><div class="label">Estado</div><div class="value" id="status">Cargando...</div></div>
                <div class="card"><div class="label">Actual</div><div class="value" id="current">-</div></div>
                <div class="card"><div class="label">Siguiente</div><div class="value" id="next">-</div></div>
                <div class="card"><div class="label">Cola</div><div class="value" id="queueSize">0</div></div>
            </div>
            <div class="actions">
                <a class="btn" href="/" target="_blank" rel="noreferrer">Abrir TV</a>
                <a class="btn secondary" href="/api/state" target="_blank" rel="noreferrer">Ver JSON</a>
            </div>
            <div class="pill" id="pending">Sin comando pendiente</div>
        </div>
        <div class="grid" style="margin-top:18px;">
            <div class="card queue" style="grid-column:1 / -1;">
                <div class="label">Cola</div>
                <ul id="queueList" style="padding-left:18px; margin:0;"></ul>
            </div>
        </div>
    </div>
    <script>
        async function refresh() {
            try {
                const res = await fetch('/api/state', { cache: 'no-store' });
                const data = await res.json();
                const rawQueue = Array.isArray(data.queue) ? data.queue : [];
                const current = data.current || rawQueue[0] || {};
                const queue = data.current ? rawQueue : rawQueue.slice(rawQueue.length ? 1 : 0);
                document.getElementById('status').textContent = data.paused ? 'Pausado' : 'Activo';
                document.getElementById('current').textContent = current.title || '-';
                document.getElementById('next').textContent = queue[0] ? queue[0].title || '-' : '-';
                document.getElementById('queueSize').textContent = String(rawQueue.length);
                document.getElementById('pending').textContent = data.pending_startup ? ('Pendiente: ' + data.pending_startup.action) : 'Sin comando pendiente';
                const queueList = document.getElementById('queueList');
                queueList.innerHTML = '';
                queue.forEach((item, index) => {
                    const li = document.createElement('li');
                    li.textContent = `${index + 1}. ${item.title || item.original_url || 'Video'}`;
                    queueList.appendChild(li);
                });
            } catch (error) {
                document.getElementById('status').textContent = 'Error leyendo estado';
            }
        }
        refresh();
        setInterval(refresh, 2500);
    </script>
</body>
</html>
"""

    @app.get("/metrics")
    def metrics():
        payload = build_state_payload()
        return jsonify(
            {
                "ok": True,
                "paused": payload["paused"],
                "queue_size": payload["queue_size"],
                "mirror_active": payload["mirror_active"],
                "quality_mode": payload["quality_mode"],
                "volume": payload["volume"],
                "current": payload["current"],
            }
        )

    @app.get("/health")
    @app.get("/healthz")
    def health():
        return jsonify(build_state_payload())

    @app.get("/api/ping")
    def ping():
        return jsonify({"ok": True})

    @app.get("/api/state")
    def state():
        return jsonify(build_state_payload())

    @app.get("/api/diagnostic")
    def diagnostic():
        payload = build_state_payload()
        payload["env"] = {
            "TV_WEB_PORT": read_env_values().get("TV_WEB_PORT", "8081"),
            "TV_QUALITY_MODE": read_env_values().get("TV_QUALITY_MODE", "auto"),
        }
        return jsonify(payload)

    @app.post("/api/control/shutdown")
    def shutdown():
        if not is_local_request():
            return jsonify({"ok": False, "error": "forbidden"}), 403

        def _shutdown_server() -> None:
            func = request.environ.get("werkzeug.server.shutdown")
            if func:
                func()

        threading.Thread(target=_shutdown_server, daemon=True).start()
        return jsonify({"ok": True})

    @app.post("/api/control/play")
    def control_play():
        payload = request.get_json(silent=True) or {}
        with STATE_LOCK:
            state = load_state()
            url = str(payload.get("url") or "").strip()

            if url:
                item = resolve_stream_item(make_queue_entry(url, payload.get("title") or "Video"))
                set_current(state, item)
                state["status_message"] = "Reproduciendo URL enviada"
            elif state.get("current"):
                state["current"] = resolve_stream_item(state.get("current"))
                state["paused"] = False
                state["status_message"] = "Reanudado"
            elif state.get("queue"):
                pop_next(state)
                state["status_message"] = "Siguiente item cargado"
            else:
                state["status_message"] = "Nada para reproducir"

            save_state(state)
            return jsonify({"ok": True, "state": build_state_payload()})

    @app.post("/api/control/pause")
    def control_pause():
        with STATE_LOCK:
            state = load_state()
            state["paused"] = True
            state["status_message"] = "Pausado"
            save_state(state)
        return jsonify({"ok": True, "state": build_state_payload()})

    @app.post("/api/control/next")
    def control_next():
        with STATE_LOCK:
            state = load_state()
            pop_next(state)
            state["status_message"] = "Avanzado a siguiente"
            save_state(state)
        return jsonify({"ok": True, "state": build_state_payload()})

    @app.post("/api/control/clear")
    def control_clear():
        with STATE_LOCK:
            state = load_state()
            state["current"] = None
            state["queue"] = []
            state["playlist_url"] = ""
            state["playlist_start_index"] = 1
            state["playlist_current_index"] = 0
            state["playlist_resume_index"] = 0
            state["playlist_last_title"] = ""
            state["playlist_last_updated_at"] = 0.0
            state["status_message"] = "Cola limpiada"
            save_state(state)
        return jsonify({"ok": True, "state": build_state_payload()})

    @app.post("/api/control/ingest")
    def control_ingest():
        payload = request.get_json(silent=True) or {}
        original_url = str(payload.get("original_url") or "").strip()
        direct_url = str(payload.get("direct_url") or original_url).strip()
        title = str(payload.get("title") or "Video").strip()

        if not original_url and not direct_url:
            return jsonify({"ok": False, "error": "missing url"}), 400

        with STATE_LOCK:
            state = load_state()
            item = normalize_item(
                {
                    "original_url": original_url or direct_url,
                    "direct_url": direct_url or original_url,
                    "title": title,
                }
            )
            set_current(state, item)
            state["status_message"] = "Stream enviado"
            save_state(state)
        return jsonify({"ok": True, "state": build_state_payload()})

    @app.post("/api/control/volume")
    def control_volume():
        payload = request.get_json(silent=True) or {}
        value = payload.get("value", 80)
        try:
            value = float(value)
        except Exception:
            return jsonify({"ok": False, "error": "invalid volume"}), 400

        if value > 1.0:
            value /= 100.0
        value = max(0.0, min(1.0, value))

        with STATE_LOCK:
            state = load_state()
            state["volume"] = value
            state["status_message"] = f"Volumen {int(round(value * 100))}%"
            save_state(state)
        return jsonify({"ok": True, "state": build_state_payload()})

    @app.post("/api/control/quality")
    def control_quality():
        payload = request.get_json(silent=True) or {}
        mode = str(payload.get("mode") or "auto").strip().lower()
        if mode not in VALID_QUALITY:
            return jsonify({"ok": False, "error": "invalid quality"}), 400

        with STATE_LOCK:
            state = load_state()
            state["quality_mode"] = mode
            state["status_message"] = f"Calidad {mode}"
            save_state(state)
        return jsonify({"ok": True, "state": build_state_payload()})

    @app.post("/api/control/mirror/start")
    def mirror_start():
        with STATE_LOCK:
            state = load_state()
            state["mirror_active"] = True
            state["status_message"] = "Mirror activo"
            save_state(state)
        return jsonify({"ok": True, "state": build_state_payload()})

    @app.post("/api/control/mirror/stop")
    def mirror_stop():
        with STATE_LOCK:
            state = load_state()
            state["mirror_active"] = False
            state["status_message"] = "Mirror detenido"
            save_state(state)
        return jsonify({"ok": True, "state": build_state_payload()})

    @app.post("/api/control/queue/move")
    def queue_move():
        payload = request.get_json(silent=True) or {}
        try:
            source = int(payload.get("from"))
            target = int(payload.get("to"))
        except Exception:
            return jsonify({"ok": False, "error": "invalid indexes"}), 400

        with STATE_LOCK:
            state = load_state()
            queue = list(state.get("queue") or [])
            if source < 1 or target < 1 or source > len(queue) or target > len(queue):
                return jsonify({"ok": False, "error": "index out of range"}), 400

            item = queue.pop(source - 1)
            queue.insert(target - 1, item)
            state["queue"] = queue
            state["status_message"] = f"Cola reordenada {source}->{target}"
            save_state(state)
        return jsonify({"ok": True, "state": build_state_payload()})

    @app.post("/api/control/playlist/import")
    def playlist_import():
        payload = request.get_json(silent=True) or {}
        playlist_url = str(payload.get("url") or "").strip()
        if not playlist_url:
            return jsonify({"ok": False, "error": "missing url"}), 400

        try:
            start = max(1, int(payload.get("start", 1)))
        except Exception:
            return jsonify({"ok": False, "error": "invalid start"}), 400

        replace = bool(payload.get("replace", False))
        try:
            entries = extract_playlist_entries(playlist_url, start=start, limit=25)
        except Exception as exc:
            logger.exception("Error importando playlist")
            return jsonify({"ok": False, "error": str(exc)}), 500

        if not entries:
            return jsonify({"ok": False, "error": "no se encontraron videos validos"}), 400

        with STATE_LOCK:
            state = load_state()
            state["playlist_url"] = playlist_url
            state["playlist_start_index"] = start
            state["playlist_last_updated_at"] = time.time()
            if replace:
                state["current"] = None
                state["queue"] = []
            queue = list(state.get("queue") or [])
            max_queue = max(1, int(state.get("max_queue", 30)))
            for item in entries:
                if len(queue) >= max_queue:
                    break
                resolved_item = resolve_stream_item(item)
                if resolved_item:
                    queue.append(resolved_item)

            state["queue"] = queue
            state["status_message"] = f"Playlist importada: {len(queue)} items en cola"
            state["last_error"] = ""
            if queue:
                first_item = queue[0]
                first_index = int(first_item.get("playlist_index") or start)
                state["playlist_resume_index"] = first_index if not state.get("current") else first_index + 1
                state["playlist_current_index"] = int(state.get("current", {}).get("playlist_index") or 0) if isinstance(state.get("current"), dict) else 0
                state["playlist_last_title"] = str(first_item.get("title") or "")
            save_state(state)

        return jsonify({"ok": True, "imported": len(entries), "state": build_state_payload()})

    @app.post("/api/control/export_config")
    def export_config():
        env = read_env_values()
        return jsonify(
            {
                "ok": True,
                "export": {
                    "TELEGRAM_BOT_TOKEN": env.get("TELEGRAM_BOT_TOKEN", ""),
                    "TELEGRAM_ALLOWED_CHAT_ID": env.get("TELEGRAM_ALLOWED_CHAT_ID", ""),
                    "TV_WEB_PORT": env.get("TV_WEB_PORT", "8081"),
                    "TV_QUALITY_MODE": env.get("TV_QUALITY_MODE", "auto"),
                },
            }
        )

    @app.post("/api/control/import_config")
    def import_config():
        payload = request.get_json(silent=True) or {}
        lines = []
        for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_CHAT_ID", "TV_WEB_PORT", "TV_QUALITY_MODE"):
            value = str(payload.get(key, "")).strip()
            if value:
                lines.append(f"{key}={value}")

        if not lines:
            return jsonify({"ok": False, "error": "empty config"}), 400

        try:
            ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

        return jsonify({"ok": True})

    @app.post("/api/control/update/check")
    def update_check():
        return jsonify({"ok": True, "update_available": False, "behind": 0})

    @app.post("/api/control/update/apply")
    def update_apply():
        return jsonify({"ok": False, "error": "actualizacion no implementada en este backend"}), 501

    return app


def main() -> None:
    env = read_env_values()
    port = int(env.get("TV_WEB_PORT", os.getenv("TV_WEB_PORT", "8081")))
    host = env.get("TV_WEB_HOST", os.getenv("TV_WEB_HOST", "0.0.0.0")) or "0.0.0.0"

    write_pid_file()
    atexit.register(remove_pid_file)

    state = load_state(rehydrate=True)
    pending = read_pending_startup()
    if pending:
        logger.info("Detected pending startup request: %s", pending)
        apply_pending_startup(state)
    else:
        save_state(state)

    app = build_web_app()
    logger.info("Starting tvbot_server on %s:%s", host, port)
    try:
        app.run(host=host, port=port)
    except Exception as exc:
        logger.exception("Server stopped with error: %s", exc)


if __name__ == "__main__":
    main()
