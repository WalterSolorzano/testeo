import argparse
import io
import logging
import os
import shutil
import socket
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Literal

from flask import Flask, Response, jsonify, send_from_directory
from mss import mss
from PIL import Image


BASE_DIR = Path(__file__).resolve().parent
LOG_FILE = BASE_DIR / "tvbot.log"


def setup_logging() -> logging.Logger:
    logger = logging.getLogger("stream_mirror")
    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")

    file_handler = RotatingFileHandler(LOG_FILE, maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    logger.addHandler(console)
    return logger


LOGGER = setup_logging()


@dataclass
class StreamConfig:
    host: str = "0.0.0.0"
    port: int = 8080
    mode: Literal["mjpeg", "hls"] = "mjpeg"
    fps: int = 20
    quality: int = 65
    max_width: int = 1280
    max_height: int = 720
    monitor: int = 1
    codec: Literal["jpeg", "webp"] = "jpeg"
    priority: Literal["normal", "high"] = "high"
    frame_buffer_size: int = 2
    adaptive_quality: bool = True


class ScreenMirrorServer:
    def __init__(self, config: StreamConfig) -> None:
        self.config = config
        self.output_mode: Literal["mjpeg", "hls"] = "mjpeg"
        self._running = True
        self._lock = threading.Lock()
        self._frame_ready = threading.Condition(self._lock)
        self._capture_thread: threading.Thread | None = None
        self._ffmpeg_proc: subprocess.Popen | None = None
        self.hls_dir = BASE_DIR / ".mirror_hls"

        self._frame_queue: deque[tuple[float, bytes]] = deque(maxlen=max(1, config.frame_buffer_size))
        self._frames_captured = 0
        self._frames_served = 0
        self._frames_dropped = 0
        self._fps_actual = 0.0
        self._last_fps_tick = time.perf_counter()
        self._fps_tick_frames = 0

        self._quality_dynamic = int(config.quality)
        self._quality_min = 40
        self._quality_max = int(config.quality)

    def stop(self) -> None:
        with self._frame_ready:
            self._running = False
            self._frame_ready.notify_all()

        if self._ffmpeg_proc is not None:
            try:
                self._ffmpeg_proc.terminate()
                self._ffmpeg_proc.wait(timeout=3)
            except Exception:
                try:
                    self._ffmpeg_proc.kill()
                except Exception:
                    pass
            finally:
                self._ffmpeg_proc = None

    def _clean_hls_dir(self) -> None:
        self.hls_dir.mkdir(parents=True, exist_ok=True)
        for item in self.hls_dir.glob("*"):
            try:
                item.unlink()
            except OSError:
                pass

    def _build_ffmpeg_cmd(self) -> list[str]:
        out_file = self.hls_dir / "live.m3u8"
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "warning",
            "-f",
            "gdigrab",
            "-framerate",
            str(self.config.fps),
            "-i",
            "desktop",
            "-vf",
            (
                f"scale=w={self.config.max_width}:h={self.config.max_height}:"
                "force_original_aspect_ratio=decrease"
            ),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            "-pix_fmt",
            "yuv420p",
            "-g",
            str(max(20, self.config.fps * 2)),
            "-keyint_min",
            str(max(10, self.config.fps)),
            "-sc_threshold",
            "0",
            "-b:v",
            "2200k",
            "-maxrate",
            "2800k",
            "-bufsize",
            "1400k",
            "-f",
            "hls",
            "-hls_time",
            "2",
            "-hls_list_size",
            "3",
            "-hls_flags",
            "delete_segments+append_list+omit_endlist+independent_segments",
            str(out_file),
        ]
        return cmd

    def _start_hls(self) -> bool:
        if os.name != "nt":
            LOGGER.warning("HLS no disponible fuera de Windows en esta implementacion; fallback MJPEG")
            return False

        ffmpeg_path = shutil.which("ffmpeg")
        if not ffmpeg_path:
            LOGGER.warning("FFmpeg no encontrado; HLS deshabilitado")
            return False

        self._clean_hls_dir()
        cmd = self._build_ffmpeg_cmd()

        creationflags = 0
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            creationflags = subprocess.CREATE_NO_WINDOW

        try:
            self._ffmpeg_proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except Exception:
            LOGGER.exception("No se pudo iniciar FFmpeg para HLS")
            self._ffmpeg_proc = None
            return False

        playlist = self.hls_dir / "live.m3u8"
        deadline = time.time() + 6.0
        while time.time() < deadline and self._running:
            if self._ffmpeg_proc.poll() is not None:
                self._ffmpeg_proc = None
                LOGGER.warning("FFmpeg termino inesperadamente en modo HLS")
                return False
            if playlist.exists() and playlist.stat().st_size > 0:
                self.output_mode = "hls"
                return True
            time.sleep(0.2)

        if self._ffmpeg_proc and self._ffmpeg_proc.poll() is None:
            try:
                self._ffmpeg_proc.terminate()
            except Exception:
                pass
        self._ffmpeg_proc = None
        LOGGER.warning("Timeout generando playlist HLS, fallback MJPEG")
        return False

    def _start_mjpeg(self) -> None:
        self.output_mode = "mjpeg"
        self._capture_thread = threading.Thread(target=self.capture_loop, daemon=True)
        self._capture_thread.start()

    def start(self) -> None:
        if self.config.mode == "hls" and self._start_hls():
            return
        self._start_mjpeg()

    def _fit_size(self, width: int, height: int) -> tuple[int, int]:
        max_w = max(1, self.config.max_width)
        max_h = max(1, self.config.max_height)
        if width <= max_w and height <= max_h:
            return width, height

        ratio = min(max_w / width, max_h / height)
        return max(1, int(width * ratio)), max(1, int(height * ratio))

    def _adaptive_quality_tick(self, queue_size: int) -> None:
        if not self.config.adaptive_quality:
            self._quality_dynamic = self._quality_max
            return

        if queue_size > 3 and self._quality_dynamic > self._quality_min:
            self._quality_dynamic = max(self._quality_min, self._quality_dynamic - 10)
        elif queue_size <= 1 and self._quality_dynamic < self._quality_max:
            self._quality_dynamic = min(self._quality_max, self._quality_dynamic + 2)

    def _capture_frame(self, shot) -> bytes:
        image = Image.frombytes("RGB", shot.size, shot.rgb)
        width, height = self._fit_size(image.width, image.height)
        if width != image.width or height != image.height:
            image = image.resize((width, height), Image.Resampling.BILINEAR)

        buffer = io.BytesIO()
        if self.config.codec == "webp":
            image.save(buffer, format="WEBP", quality=self._quality_dynamic, method=0)
        else:
            image.save(buffer, format="JPEG", quality=self._quality_dynamic, optimize=True)
        return buffer.getvalue()

    def capture_loop(self) -> None:
        target_interval = 1.0 / max(1, self.config.fps)
        with mss() as screen:
            monitors = screen.monitors
            monitor_index = self.config.monitor
            if monitor_index <= 0 or monitor_index >= len(monitors):
                monitor_index = 1

            monitor = monitors[monitor_index]
            LOGGER.info("Capturando monitor %s: %sx%s", monitor_index, monitor["width"], monitor["height"])

            while self._running:
                start = time.perf_counter()
                shot = screen.grab(monitor)

                with self._lock:
                    queue_size = len(self._frame_queue)
                self._adaptive_quality_tick(queue_size)

                frame_bytes = self._capture_frame(shot)
                created_at = time.perf_counter()

                with self._frame_ready:
                    before = len(self._frame_queue)
                    if before >= self._frame_queue.maxlen:
                        self._frames_dropped += 1
                    self._frame_queue.append((created_at, frame_bytes))
                    self._frames_captured += 1
                    self._fps_tick_frames += 1

                    now = time.perf_counter()
                    elapsed = now - self._last_fps_tick
                    if elapsed >= 1.0:
                        self._fps_actual = self._fps_tick_frames / elapsed
                        self._fps_tick_frames = 0
                        self._last_fps_tick = now

                    self._frame_ready.notify_all()

                elapsed_capture = time.perf_counter() - start
                sleep_time = target_interval - elapsed_capture
                if sleep_time > 0:
                    time.sleep(sleep_time)

    def get_next_frame(self, timeout: float = 1.0) -> tuple[float, bytes] | None:
        with self._frame_ready:
            if not self._frame_queue and self._running:
                self._frame_ready.wait(timeout=timeout)
            if not self._frame_queue:
                return None
            item = self._frame_queue.popleft()
            self._frames_served += 1
            return item

    def stream_generator(self):
        content_type = b"image/webp" if self.config.codec == "webp" else b"image/jpeg"
        boundary = b"--frame\r\nContent-Type: " + content_type + b"\r\n\r\n"
        while self._running:
            item = self.get_next_frame(timeout=1.2)
            if not item:
                continue
            _created_at, frame = item
            yield boundary + frame + b"\r\n"

    def health_snapshot(self) -> dict:
        with self._lock:
            q_size = len(self._frame_queue)
        latency_ms = int((q_size / max(1, self.config.fps)) * 1000)
        return {
            "status": "ok",
            "mode": self.output_mode,
            "fps_actual": round(self._fps_actual, 2),
            "frames_dropped": int(self._frames_dropped),
            "queue_size": q_size,
            "latency_ms": latency_ms,
            "quality_dynamic": int(self._quality_dynamic),
            "adaptive_quality": bool(self.config.adaptive_quality),
        }


def apply_process_priority(priority: str) -> None:
    if priority != "high" or os.name != "nt":
        return
    try:
        import ctypes

        high_priority_class = 0x00000080
        handle = ctypes.windll.kernel32.GetCurrentProcess()
        ctypes.windll.kernel32.SetPriorityClass(handle, high_priority_class)
    except Exception:
        LOGGER.warning("No se pudo aplicar prioridad alta al proceso")


def get_local_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def build_app(server: ScreenMirrorServer) -> Flask:
    app = Flask(__name__)

    @app.get("/")
    def index():
        player_html = '<img class="frame" src="/stream" alt="Transmision en vivo" />'
        if server.output_mode == "hls":
            player_html = '<video class="frame" controls autoplay playsinline muted src="/stream/live.m3u8"></video>'

            return f"""
<!doctype html>
<html lang=\"es\">
<head>
    <meta charset=\"utf-8\" />
    <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />
    <title>PC Screen Mirror</title>
    <style>
        :root {{ color-scheme: dark; --bg:#101114; --panel:#1a1d22; --text:#f3f3f3; --subtle:#b3bcc7; --accent:#2fbf71; }}
        body {{ margin:0; font-family:'Segoe UI',sans-serif; background:radial-gradient(circle at top,#1f242c,var(--bg)); color:var(--text); min-height:100vh; display:grid; place-items:center; }}
        .wrap {{ width:min(96vw,1280px); padding:1rem; }}
        .wrap.fullscreen {{ width:100vw; height:100vh; padding:0; display:grid; grid-template-rows:auto 1fr; }}
        .bar {{ display:flex; justify-content:space-between; align-items:center; margin-bottom:.75rem; background:var(--panel); border:1px solid #2f333a; border-radius:12px; padding:.6rem .8rem; }}
        .wrap.fullscreen .bar {{ margin:0; border-radius:0; border-left:0; border-right:0; }}
        .title {{ font-weight:600; }} .hint {{ color:var(--subtle); font-size:.9rem; }}
        .btn {{ background:var(--accent); color:#04160d; border:0; border-radius:8px; font-weight:700; padding:.45rem .8rem; cursor:pointer; }}
        .player-shell {{ position:relative; }}
        .frame {{ display:block; width:100%; height:min(78vh, calc(100vh - 170px)); border-radius:12px; border:1px solid #2f333a; background:#000; object-fit:contain; }}
        .wrap.fullscreen .frame {{ height:calc(100vh - 56px); border-radius:0; border-left:0; border-right:0; border-bottom:0; }}
        .fs-btn {{ position:absolute; right:12px; bottom:12px; border:1px solid rgba(255,255,255,.28); background:rgba(16,17,20,.56); color:#f3f3f3; border-radius:999px; padding:.4rem .7rem; font-size:.8rem; font-weight:700; backdrop-filter:blur(2px); cursor:pointer; z-index:3; }}
        body.cursor-hidden, body.cursor-hidden * {{ cursor:none !important; }}
    </style>
</head>
<body>
    <div class=\"wrap\" id=\"wrap\">
        <div class=\"bar\">
            <div><div class=\"title\">Screen Mirror Activo</div><div class=\"hint\">Si se congela, pulsa Reconectar</div></div>
            <button class=\"btn\" onclick=\"window.location.reload()\">Reconectar</button>
        </div>
        <div class=\"player-shell\" id=\"playerShell\">{player_html}<button class=\"fs-btn\" id=\"fullscreenBtn\" type=\"button\">Pantalla completa</button></div>
    </div>
    <script>
        const wrapEl = document.getElementById('wrap');
        const shellEl = document.getElementById('playerShell');
        const fullscreenBtn = document.getElementById('fullscreenBtn');
        let idleCursorTimer = null;

        async function enterFullscreen() {{
            try {{
                const target = shellEl || wrapEl || document.documentElement;
                if (!document.fullscreenElement && target.requestFullscreen) {{
                    await target.requestFullscreen();
                }}
            }} catch (_) {{}}
        }}

        function resetCursorIdleTimer() {{
            document.body.classList.remove('cursor-hidden');
            if (idleCursorTimer) {{
                clearTimeout(idleCursorTimer);
            }}
            idleCursorTimer = setTimeout(() => {{
                document.body.classList.add('cursor-hidden');
            }}, 3000);
        }}

        document.addEventListener('fullscreenchange', () => {{
            if (document.fullscreenElement) {{
                wrapEl.classList.add('fullscreen');
            }} else {{
                wrapEl.classList.remove('fullscreen');
            }}
            resetCursorIdleTimer();
        }});

        fullscreenBtn.addEventListener('click', () => {{
            enterFullscreen();
            resetCursorIdleTimer();
        }});
        shellEl.addEventListener('dblclick', () => {{
            enterFullscreen();
            resetCursorIdleTimer();
        }});
        shellEl.addEventListener('touchstart', () => {{
            enterFullscreen();
            resetCursorIdleTimer();
        }}, {{ passive: true }});
        document.addEventListener('mousemove', resetCursorIdleTimer, {{ passive: true }});
        document.addEventListener('touchstart', resetCursorIdleTimer, {{ passive: true }});
        resetCursorIdleTimer();
    </script>
</body>
</html>
"""

    @app.get("/stream")
    def stream():
        if server.output_mode != "mjpeg":
            return jsonify({"status": "hls-active", "hint": "usa /stream/live.m3u8"}), 409
        return Response(server.stream_generator(), mimetype="multipart/x-mixed-replace; boundary=frame")

    @app.get("/stream/<path:filename>")
    def hls_files(filename: str):
        if server.output_mode != "hls":
            return jsonify({"status": "mjpeg-active"}), 404
        return send_from_directory(server.hls_dir, filename, max_age=0)

    @app.get("/health")
    def health():
        return jsonify(server.health_snapshot())

    @app.get("/healthz")
    def healthz():
        return jsonify(server.health_snapshot())

    return app


def parse_args() -> StreamConfig:
    parser = argparse.ArgumentParser(description="Lightweight LAN screen mirror server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--mode", choices=["mjpeg", "hls"], default="mjpeg")
    parser.add_argument("--fps", type=int, default=20)
    parser.add_argument("--quality", type=int, default=65)
    parser.add_argument("--max-width", type=int, default=1280)
    parser.add_argument("--max-height", type=int, default=720)
    parser.add_argument("--monitor", type=int, default=1)
    parser.add_argument("--codec", choices=["jpeg", "webp"], default="jpeg")
    parser.add_argument("--priority", choices=["normal", "high"], default="high")
    parser.add_argument("--frame-buffer-size", type=int, default=2)
    parser.add_argument("--adaptive-quality", action="store_true")
    parser.add_argument("--no-adaptive-quality", action="store_true")

    args = parser.parse_args()

    adaptive_quality = True
    if args.no_adaptive_quality:
        adaptive_quality = False
    elif args.adaptive_quality:
        adaptive_quality = True

    return StreamConfig(
        host=args.host,
        port=args.port,
        mode=args.mode,
        fps=min(30, max(5, args.fps)),
        quality=min(90, max(25, args.quality)),
        max_width=max(320, min(4096, args.max_width)),
        max_height=max(240, min(2160, args.max_height)),
        monitor=args.monitor,
        codec=args.codec,
        priority=args.priority,
        frame_buffer_size=max(1, min(12, args.frame_buffer_size)),
        adaptive_quality=adaptive_quality,
    )


def main() -> None:
    config = parse_args()
    apply_process_priority(config.priority)
    server = ScreenMirrorServer(config)
    server.start()
    app = build_app(server)

    local_ip = get_local_ip()
    LOGGER.info("=== Screen Mirror Listo ===")
    LOGGER.info("TV URL: http://%s:%s", local_ip, config.port)
    LOGGER.info("PC URL: http://127.0.0.1:%s", config.port)
    LOGGER.info("Modo solicitado: %s | Modo activo: %s", config.mode, server.output_mode)
    LOGGER.info(
        "Config: fps=%s quality=%s max=%sx%s codec=%s buffer=%s adaptive=%s",
        config.fps,
        config.quality,
        config.max_width,
        config.max_height,
        config.codec,
        config.frame_buffer_size,
        config.adaptive_quality,
    )

    try:
        app.run(host=config.host, port=config.port, threaded=True, use_reloader=False)
    finally:
        server.stop()


if __name__ == "__main__":
    main()
