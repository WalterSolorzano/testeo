
import asyncio
import io
import json
import os
import socket
import subprocess
import threading
import time
import uuid
import struct
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Deque, Optional

import yt_dlp
from flask import Flask, Response, jsonify, request, stream_with_context
from mss import mss
from PIL import Image
from smart_resolver import (
    get_domain_profiles_snapshot,
    resolve_direct_parallel,
    resolve_direct_sequential,
)
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes, MessageHandler, filters

# --- Experimental Audio ---
try:
    import soundcard as sc
except ImportError:
    sc = None

AUDIO_CHUNK_FRAMES = 1024
AUDIO_SAMPLE_RATE = 44100
AUDIO_CHANNELS = 2

def audio_stream_generator():
    if sc is None:
        # soundcard not installed
        yield b''
        return
    speaker = sc.default_speaker()
    with speaker.recorder(samplerate=AUDIO_SAMPLE_RATE, channels=AUDIO_CHANNELS, blocksize=AUDIO_CHUNK_FRAMES, dtype='int16', is_loopback=True) as mic:
        # WAV header (dummy sizes, for browser compatibility)
        wav_header = b'RIFF'
        wav_header += struct.pack('<I', 36 + 2 * AUDIO_CHUNK_FRAMES * AUDIO_CHANNELS)  # Dummy size
        wav_header += b'WAVEfmt ' + struct.pack('<I', 16)
        wav_header += struct.pack('<H', 1)  # PCM
        wav_header += struct.pack('<H', AUDIO_CHANNELS)
        wav_header += struct.pack('<I', AUDIO_SAMPLE_RATE)
        wav_header += struct.pack('<I', AUDIO_SAMPLE_RATE * AUDIO_CHANNELS * 2)
        wav_header += struct.pack('<H', AUDIO_CHANNELS * 2)
        wav_header += struct.pack('<H', 16)
        wav_header += b'data' + struct.pack('<I', 0)
        yield wav_header
        while True:
            try:
                data = mic.record(numframes=AUDIO_CHUNK_FRAMES)
                chunk = data.astype('int16').tobytes()
                yield chunk
            except Exception as e:
                print("Audio stream error:", e)
                break


QUALITY_FORMATS = {
    "auto": "best[ext=mp4]/best",
    "baja": "best[ext=mp4][height<=360]/best[height<=360]/worst",
    "media": "best[ext=mp4][height<=720]/best[height<=720]/best",
    "alta": "best[ext=mp4][height<=1080]/best[height<=1080]/best",
}
MAX_PLAYLIST_IMPORT = 25
EXPORTABLE_ENV_KEYS = (
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_ALLOWED_CHAT_ID",
    "TV_WEB_HOST",
    "TV_WEB_PORT",
    "TV_QUALITY_MODE",
    "TV_MAX_QUEUE",
)

BASE_DIR = Path(__file__).resolve().parent
LISTENER_SCRIPT = BASE_DIR / "bot_listener.py"
SERVER_PID_FILE = BASE_DIR / "tvbot_server.pid"
SESSION_STATE_FILE = BASE_DIR / "tvbot_state.json"
PENDING_STARTUP_FILE = BASE_DIR / "tvbot_startup_request.json"


class MetricsStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.started_at = time.time()
        self.counters: dict[str, int] = {
            "enqueue_success_total": 0,
            "enqueue_failed_total": 0,
            "resolve_success_total": 0,
            "resolve_fail_total": 0,
            "playback_completed_total": 0,
            "playback_error_total": 0,
            "api_request_total": 0,
            "playlist_import_total": 0,
            "playlist_items_added_total": 0,
            "playlist_items_failed_total": 0,
        }
        self.last_resolution: dict[str, str | int | bool] = {
            "ok": False,
            "source": "",
            "strategy": "",
            "error": "",
            "elapsed_ms": 0,
        }

    def increment(self, key: str, amount: int = 1) -> None:
        with self._lock:
            self.counters[key] = self.counters.get(key, 0) + amount

    def set_last_resolution(
        self,
        *,
        ok: bool,
        source: str,
        strategy: str,
        elapsed_ms: int = 0,
        error: str = "",
    ) -> None:
        with self._lock:
            self.last_resolution = {
                "ok": bool(ok),
                "source": source[:60],
                "strategy": strategy[:60],
                "error": error[:240],
                "elapsed_ms": max(0, int(elapsed_ms)),
            }

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "started_at": self.started_at,
                "uptime_sec": int(time.time() - self.started_at),
                "counters": dict(self.counters),
                "last_resolution": dict(self.last_resolution),
            }


METRICS = MetricsStore()


def read_env_values(path: Path = BASE_DIR / ".env") -> dict[str, str]:
    if not path.exists():
        return {}
    data: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        data[key.strip()] = value.strip().strip('"').strip("'")
    return data


def write_env_values(data: dict[str, str], path: Path = BASE_DIR / ".env") -> None:
    existing = read_env_values(path)
    existing.update({k: v for k, v in data.items() if k in EXPORTABLE_ENV_KEYS})
    lines = [f"{k}={existing[k]}" for k in EXPORTABLE_ENV_KEYS if k in existing and existing[k] != ""]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def run_cmd_capture(cmd: list[str], timeout: float = 25.0) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(BASE_DIR),
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except Exception as exc:
        return False, str(exc)

    out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    out = out.strip()
    return proc.returncode == 0, out[:5000]


def is_local_request() -> bool:
    remote = (request.remote_addr or "").strip()
    return remote in ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def build_smart_diagnostic(
    snap: dict,
    runtime_info: Optional[dict] = None,
    shutdown_plan: Optional[dict] = None,
) -> dict:
    metrics = METRICS.snapshot()
    counters = metrics.get("counters", {})
    issues: list[dict[str, str]] = []
    recommendations: list[str] = []

    current = snap.get("current")
    queue_length = int(snap.get("queue_length", 0))
    last_error = str(snap.get("last_error", "")).strip()

    if not current and queue_length <= 0:
        issues.append(
            {
                "cause": "Sin contenido activo",
                "action": "Envia una URL al bot o usa /playlist URL [inicio] para llenar la cola.",
            }
        )

    if bool(snap.get("paused", False)) and current:
        issues.append(
            {
                "cause": "Reproduccion pausada",
                "action": "Usa /play o el boton Play para continuar.",
            }
        )

    if queue_length >= int(snap.get("max_queue", 30)):
        issues.append(
            {
                "cause": "Cola al limite",
                "action": "Usa /borrar N, /mover A B o /limpiar para reorganizar antes de agregar mas.",
            }
        )

    if last_error:
        low = last_error.lower()
        if "403" in low or "429" in low or "signature" in low:
            issues.append(
                {
                    "cause": "Bloqueo temporal de proveedor",
                    "action": "Cambia calidad a media/baja y reintenta. Si persiste, usa /autosmart URL.",
                }
            )
        elif "404" in low or "not found" in low:
            issues.append(
                {
                    "cause": "Recurso no disponible o endpoint antiguo",
                    "action": "Reinicia con start_tvbot.bat para limpiar procesos viejos y reintenta.",
                }
            )
        else:
            issues.append(
                {
                    "cause": "Error reciente de reproduccion",
                    "action": "Usa /siguiente o vuelve a encolar el link para renovar stream.",
                }
            )

    if int(counters.get("playback_error_total", 0)) >= 3:
        recommendations.append("Se detectaron varios errores de reproduccion. Considera fijar /calidad media.")

    if int(counters.get("resolve_fail_total", 0)) > int(counters.get("resolve_success_total", 0)):
        recommendations.append("Las resoluciones fallidas superan a las exitosas. Prioriza /autosmart para sitios complejos.")

    if shutdown_plan:
        mode = str(shutdown_plan.get("mode", "")).strip() or "desconocido"
        recommendations.append(f"Hay apagado programado activo en modo: {mode}.")

    health = "ok"
    if issues:
        health = "warn"
    if issues and (last_error or int(counters.get("playback_error_total", 0)) >= 5):
        health = "critical"

    summary = "Sin alertas relevantes."
    if issues:
        summary = f"{issues[0]['cause']}: {issues[0]['action']}"

    profiles = get_domain_profiles_snapshot(limit=10)
    top_domains = profiles.get("domains", []) if isinstance(profiles, dict) else []

    if top_domains:
        worst = sorted(top_domains, key=lambda x: float(x.get("success_ratio", 0.0)))
        worst_domain = worst[0]
        ratio = float(worst_domain.get("success_ratio", 0.0))
        domain_name = str(worst_domain.get("domain", ""))
        if domain_name and ratio < 45.0:
            recommendations.append(
                f"Dominio inestable detectado: {domain_name} ({ratio:.1f}% exito)."
            )

    result = {
        "health": health,
        "summary": summary,
        "issues": issues,
        "recommendations": recommendations,
        "metrics": metrics,
        "domain_profiles": top_domains,
    }

    if runtime_info:
        result["runtime"] = {
            "url": f"http://{runtime_info.get('local_ip', '127.0.0.1')}:{runtime_info.get('port', 8081)}",
            "started_at": runtime_info.get("started_at", 0),
            "uptime_sec": int(time.time() - float(runtime_info.get("started_at", time.time()))),
        }
    return result


@dataclass
class VideoItem:
    id: str
    original_url: str
    direct_url: str
    title: str
    created_at: float

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "original_url": self.original_url,
            "direct_url": self.direct_url,
            "title": self.title,
            "created_at": self.created_at,
        }

    @staticmethod
    def from_dict(data: dict) -> "VideoItem":
        return VideoItem(
            id=str(data.get("id", uuid.uuid4())),
            original_url=str(data.get("original_url", "")),
            direct_url=str(data.get("direct_url", "")),
            title=str(data.get("title", "Video")),
            created_at=float(data.get("created_at", time.time())),
        )


@dataclass
class MirrorConfig:
    fps: int = 15
    quality: int = 65
    max_width: int = 1280
    max_height: int = 720
    monitor: int = 1


class MirrorState:
    def __init__(self, config: MirrorConfig | None = None) -> None:
        self.config = config or MirrorConfig()
        self._running = False
        self._lock = threading.Lock()
        self._frame_ready = threading.Condition(self._lock)
        self._latest_frame = b""
        self._thread: threading.Thread | None = None
        self._last_error = ""

    def configure(self, *, fps: int, quality: int, monitor: int) -> None:
        with self._lock:
            self.config.fps = max(5, min(30, int(fps)))
            self.config.quality = max(40, min(90, int(quality)))
            self.config.monitor = max(1, int(monitor))

    def get_last_error(self) -> str:
        with self._lock:
            return self._last_error

    def start(self) -> bool:
        with self._lock:
            if self._running:
                return True
            self._running = True
            self._last_error = ""
            self._latest_frame = b""

        self._thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._thread.start()

        deadline = time.time() + 1.8
        while time.time() < deadline:
            with self._frame_ready:
                if self._latest_frame:
                    return True
                if not self._running:
                    return False
                self._frame_ready.wait(timeout=0.15)

        with self._frame_ready:
            self._last_error = self._last_error or "timeout capturando pantalla"
            self._running = False
            self._frame_ready.notify_all()
        return False

    def stop(self) -> None:
        with self._frame_ready:
            self._running = False
            self._frame_ready.notify_all()

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def _fit_size(self, width: int, height: int) -> tuple[int, int]:
        max_w = max(1, self.config.max_width)
        max_h = max(1, self.config.max_height)
        if width <= max_w and height <= max_h:
            return width, height
        ratio = min(max_w / width, max_h / height)
        return max(1, int(width * ratio)), max(1, int(height * ratio))

    def _capture_frame(self, shot) -> bytes:
        image = Image.frombytes("RGB", shot.size, shot.rgb)
        width, height = self._fit_size(image.width, image.height)
        if width != image.width or height != image.height:
            image = image.resize((width, height), Image.Resampling.BILINEAR)
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=self.config.quality, optimize=True)
        return buffer.getvalue()

    def _capture_loop(self) -> None:
        try:
            target_interval = 1.0 / max(1, self.config.fps)
            with mss() as screen:
                monitors = screen.monitors
                monitor_index = self.config.monitor
                if monitor_index <= 0 or monitor_index >= len(monitors):
                    monitor_index = 1
                monitor = monitors[monitor_index]
                while True:
                    with self._lock:
                        if not self._running:
                            break
                    start = time.perf_counter()
                    shot = screen.grab(monitor)
                    frame_bytes = self._capture_frame(shot)
                    with self._frame_ready:
                        self._latest_frame = frame_bytes
                        self._frame_ready.notify_all()
                    elapsed = time.perf_counter() - start
                    sleep_time = target_interval - elapsed
                    if sleep_time > 0:
                        time.sleep(sleep_time)
        except Exception as exc:
            with self._frame_ready:
                self._last_error = str(exc)
                self._running = False
                self._frame_ready.notify_all()

    def get_latest_frame(self, timeout: float = 1.0) -> bytes:
        with self._frame_ready:
            if not self._latest_frame and self._running:
                self._frame_ready.wait(timeout=timeout)
            return self._latest_frame

    def stream_generator(self):
        boundary = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
        while self.is_running():
            frame = self.get_latest_frame(timeout=1.0)
            if frame:
                yield boundary + frame + b"\r\n"


class PlaybackState:
    def __init__(self, quality_mode: str = "auto", max_queue: int = 30) -> None:
        self._lock = threading.Lock()
        self.queue: Deque[VideoItem] = deque()
        self.current: Optional[VideoItem] = None
        self.paused: bool = False
        self.volume: float = 0.8
        self.quality_mode: str = quality_mode
        self.max_queue: int = max_queue
        self.last_error: str = ""
        self.status_message: str = ""
        self.version: int = 0
        self._playback_error_attempts: dict[str, int] = {}

    def _touch(self) -> None:
        self.version += 1

    def _reset_playback_error_attempts_locked(self, video_id: str) -> None:
        self._playback_error_attempts.pop(video_id, None)

    def record_playback_error_attempt(self, video_id: str) -> int:
        with self._lock:
            attempt = self._playback_error_attempts.get(video_id, 0) + 1
            self._playback_error_attempts[video_id] = attempt
            return attempt

    def reset_playback_error_attempts(self, video_id: str) -> None:
        with self._lock:
            self._reset_playback_error_attempts_locked(video_id)

    @staticmethod
    def _is_stream_item(item: VideoItem | None) -> bool:
        return bool(item and item.original_url.startswith("mirror://stream"))

    def enqueue(self, item: VideoItem) -> tuple[bool, int]:
        with self._lock:
            if self.current is None and not self.queue:
                self.current = item
                self.paused = False
                self.last_error = ""
                self._reset_playback_error_attempts_locked(item.id)
                self._touch()
                return True, 0

            if len(self.queue) >= self.max_queue:
                return False, len(self.queue)

            self.queue.append(item)
            self.last_error = ""
            self._touch()
            return True, len(self.queue)

    def next_video(self) -> Optional[VideoItem]:
        with self._lock:
            if self.queue:
                self.current = self.queue.popleft()
                self.paused = False
                self.last_error = ""
            else:
                self.current = None
                self.paused = False
            if self.current is not None:
                self._reset_playback_error_attempts_locked(self.current.id)
            self._touch()
            return self.current

    def activate_stream_priority(self, stream_url: str, title: str) -> bool:
        normalized_url = stream_url.strip()
        if not normalized_url:
            return False

        stream_item = VideoItem(
            id=str(uuid.uuid4()),
            original_url="mirror://stream",
            direct_url=normalized_url,
            title=title.strip() or "STREAM",
            created_at=time.time(),
        )

        with self._lock:
            # Si ya hay stream activo, solo actualiza URL/titulo sin reordenar cola.
            if self._is_stream_item(self.current):
                self.current.direct_url = stream_item.direct_url
                self.current.title = stream_item.title
                self.paused = False
                self.last_error = ""
                self._touch()
                return True

            # Guarda el actual al frente para retomarlo cuando termine el stream temporal.
            if self.current is not None:
                self.queue.appendleft(self.current)

            self.current = stream_item
            self.paused = False
            self.last_error = ""
            self._reset_playback_error_attempts_locked(stream_item.id)
            self._touch()
            return True

    def deactivate_stream_priority(self) -> bool:
        with self._lock:
            # Elimina cualquier stream pendiente residual en la cola.
            filtered = [item for item in self.queue if not self._is_stream_item(item)]
            if len(filtered) != len(self.queue):
                self.queue = deque(filtered)

            if self._is_stream_item(self.current):
                if self.queue:
                    self.current = self.queue.popleft()
                else:
                    self.current = None
                self.paused = False
                self.last_error = ""
                if self.current is not None:
                    self._reset_playback_error_attempts_locked(self.current.id)
                self._touch()
                return True

            # Aunque no haya stream activo, pudo limpiarse alguno residual.
            self._touch()
            return False

    def pause(self) -> None:
        with self._lock:
            self.paused = True
            self._touch()

    def play(self) -> None:
        with self._lock:
            self.paused = False
            self._touch()

    def clear_queue(self) -> None:
        with self._lock:
            self.queue.clear()
            if self.current is not None:
                self._reset_playback_error_attempts_locked(self.current.id)
            self._touch()

    def reset_all(self) -> None:
        with self._lock:
            self.queue.clear()
            self.current = None
            self.paused = False
            self.last_error = ""
            self._touch()

    def set_volume(self, percent: int) -> int:
        clamped = max(0, min(100, percent))
        with self._lock:
            self.volume = clamped / 100.0
            self._touch()
        return clamped

    def mark_ended(self, video_id: str) -> None:
        with self._lock:
            if self.current and self.current.id == video_id:
                self._reset_playback_error_attempts_locked(video_id)
                if self.queue:
                    self.current = self.queue.popleft()
                    self.paused = False
                    self.last_error = ""
                    if self.current is not None:
                        self._reset_playback_error_attempts_locked(self.current.id)
                else:
                    self.current = None
                    self.paused = False
                self._touch()

    def get_current_copy(self) -> Optional[VideoItem]:
        with self._lock:
            if self.current is None:
                return None
            return VideoItem.from_dict(self.current.to_dict())

    def update_current_stream(self, video_id: str, direct_url: str, title: Optional[str] = None) -> bool:
        with self._lock:
            if not self.current or self.current.id != video_id:
                return False
            self.current.direct_url = direct_url
            if title:
                self.current.title = title
            self.last_error = ""
            self._reset_playback_error_attempts_locked(video_id)
            self._touch()
            return True

    def set_last_error(self, error: str) -> None:
        with self._lock:
            self.last_error = error[:240]
            self._touch()

    def set_status_message(self, message: str) -> None:
        with self._lock:
            self.status_message = message[:240]
            self._touch()

    def remove_queue_index(self, index_1_based: int) -> Optional[VideoItem]:
        with self._lock:
            if index_1_based < 1 or index_1_based > len(self.queue):
                return None
            idx = index_1_based - 1
            items = list(self.queue)
            removed = items.pop(idx)
            self.queue = deque(items)
            self._touch()
            return removed

    def move_queue_item(self, from_1_based: int, to_1_based: int) -> bool:
        with self._lock:
            if from_1_based < 1 or to_1_based < 1:
                return False
            if from_1_based > len(self.queue) or to_1_based > len(self.queue):
                return False
            if from_1_based == to_1_based:
                return True
            items = list(self.queue)
            item = items.pop(from_1_based - 1)
            items.insert(to_1_based - 1, item)
            self.queue = deque(items)
            self._touch()
            return True

    def export_state(self) -> dict:
        with self._lock:
            return {
                "paused": self.paused,
                "volume": self.volume,
                "quality_mode": self.quality_mode,
                "max_queue": self.max_queue,
                "last_error": self.last_error,
                "status_message": self.status_message,
                "current": None if self.current is None else self.current.to_dict(),
                "queue": [item.to_dict() for item in self.queue],
            }

    def restore_state(self, data: dict) -> None:
        with self._lock:
            self.paused = bool(data.get("paused", False))
            self.volume = max(0.0, min(1.0, float(data.get("volume", 0.8))))
            self.quality_mode = normalize_quality_mode(str(data.get("quality_mode", self.quality_mode)))
            self.last_error = str(data.get("last_error", ""))[:240]
            self.status_message = str(data.get("status_message", ""))[:240]

            current_data = data.get("current")
            self.current = VideoItem.from_dict(current_data) if isinstance(current_data, dict) else None

            queue_data = data.get("queue", [])
            restored = []
            if isinstance(queue_data, list):
                for item_data in queue_data[: self.max_queue]:
                    if isinstance(item_data, dict):
                        restored.append(VideoItem.from_dict(item_data))
            self.queue = deque(restored)
            self._touch()

    def set_quality_mode(self, mode: str) -> str:
        normalized = normalize_quality_mode(mode)
        with self._lock:
            self.quality_mode = normalized
            self._touch()
        return normalized

    def get_quality_mode(self) -> str:
        with self._lock:
            return self.quality_mode

    def snapshot(self) -> dict:
        with self._lock:
            queue_preview = []
            if self._is_stream_item(self.current):
                queue_preview.append(
                    {
                        "id": self.current.id,
                        "title": f"[STREAM] {self.current.title}",
                        "original_url": self.current.original_url,
                        "stream_priority": True,
                    }
                )
            queue_preview.extend(
                {
                    "id": item.id,
                    "title": item.title,
                    "original_url": item.original_url,
                }
                for item in list(self.queue)[:10]
            )

            return {
                "version": self.version,
                "paused": self.paused,
                "volume": self.volume,
                "quality_mode": self.quality_mode,
                "max_queue": self.max_queue,
                "last_error": self.last_error,
                "status_message": self.status_message,
                "queue_length": len(self.queue) + (1 if self._is_stream_item(self.current) else 0),
                "queue": queue_preview,
                "mirror_active": False,
                "current": None
                if self.current is None
                else {
                    "id": self.current.id,
                    "title": self.current.title,
                    "original_url": self.current.original_url,
                    "direct_url": self.current.direct_url,
                },
            }


def get_local_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def normalize_quality_mode(mode: str) -> str:
    normalized = mode.strip().lower()
    if normalized in QUALITY_FORMATS:
        return normalized
    return "auto"


def get_stream_url(youtube_url: str, quality_mode: str) -> tuple[str, str]:
    selected_mode = normalize_quality_mode(quality_mode)
    ydl_opts = {
        "format": QUALITY_FORMATS[selected_mode],
        "quiet": True,
        "noplaylist": True,
        # Preferir cliente Android reduce casos donde se requiere runtime JS.
        "extractor_args": {"youtube": {"player_client": ["android"]}},
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(youtube_url, download=False)
        return info["url"], info.get("title", "Video")


def get_playlist_entries(playlist_url: str, start_index: int, max_items: int) -> tuple[str, list[tuple[str, str]]]:
    ydl_opts = {
        "extract_flat": True,
        "quiet": True,
        "skip_download": True,
        "lazy_playlist": True,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(playlist_url, download=False)

    playlist_title = str(info.get("title", "Playlist"))
    entries = info.get("entries") or []

    start_idx = max(1, start_index) - 1
    sliced = entries[start_idx : start_idx + max_items]
    result: list[tuple[str, str]] = []

    for entry in sliced:
        if not entry:
            continue
        title = str(entry.get("title", "Video"))
        raw_url = entry.get("url") or entry.get("webpage_url")
        if not raw_url:
            continue
        url = str(raw_url)

        # En playlists de YouTube, extract_flat suele entregar solo el video id.
        if not url.startswith("http"):
            url = f"https://www.youtube.com/watch?v={url}"

        result.append((url, title))

    return playlist_title, result


def save_session_state(state: PlaybackState) -> None:
    payload = state.export_state()
    payload["saved_at"] = time.time()
    temp_path = SESSION_STATE_FILE.with_suffix(".json.tmp")
    temp_path.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")
    temp_path.replace(SESSION_STATE_FILE)


def load_session_state(state: PlaybackState) -> bool:
    if not SESSION_STATE_FILE.exists():
        return False
    try:
        raw = SESSION_STATE_FILE.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            return False
        state.restore_state(data)
        return True
    except Exception:
        return False


def load_env_from_file(path: str = ".env") -> None:
    if not os.path.exists(path):
        return

    with open(path, "r", encoding="utf-8") as file:
        for raw_line in file:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


def write_server_pid_file() -> None:
    SERVER_PID_FILE.write_text(str(os.getpid()), encoding="utf-8")


def remove_server_pid_file() -> None:
    try:
        if SERVER_PID_FILE.exists():
            SERVER_PID_FILE.unlink()
    except OSError:
        pass


def read_pending_startup_request() -> dict | None:
    if not PENDING_STARTUP_FILE.exists():
        return None
    try:
        raw = PENDING_STARTUP_FILE.read_text(encoding="utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def clear_pending_startup_request() -> None:
    try:
        if PENDING_STARTUP_FILE.exists():
            PENDING_STARTUP_FILE.unlink()
    except OSError:
        pass


def store_pending_startup_request(action: str, url: str = "") -> None:
    payload = {
        "action": action,
        "url": url,
        "created_at": time.time(),
    }
    PENDING_STARTUP_FILE.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")


def enqueue_url_sync(state: PlaybackState, original_url: str) -> tuple[bool, str]:
    url = original_url.strip()
    if not url:
        return False, "URL vacia"

    quality_mode = state.get_quality_mode()
    is_youtube = "youtube.com" in url or "youtu.be" in url

    try:
        if is_youtube:
            start = time.perf_counter()
            direct_url, title = get_stream_url(url, quality_mode)
            item = VideoItem(
                id=str(uuid.uuid4()),
                original_url=url,
                direct_url=direct_url,
                title=title or "Video",
                created_at=time.time(),
            )
            accepted, _ = state.enqueue(item)
            if accepted:
                METRICS.increment("enqueue_success_total")
                METRICS.increment("resolve_success_total")
                METRICS.set_last_resolution(
                    ok=True,
                    source="youtube",
                    strategy="youtube",
                    elapsed_ms=int((time.perf_counter() - start) * 1000),
                )
            else:
                METRICS.increment("enqueue_failed_total")
            return accepted, "youtube"

        start = time.perf_counter()
        result = resolve_direct_sequential(url)
        if not result.ok:
            result = resolve_direct_parallel(url)
        if not result.ok:
            METRICS.increment("resolve_fail_total")
            METRICS.increment("enqueue_failed_total")
            METRICS.set_last_resolution(
                ok=False,
                source="direct",
                strategy=result.strategy or "direct",
                elapsed_ms=int((time.perf_counter() - start) * 1000),
                error=result.error,
            )
            return False, result.error

        item = VideoItem(
            id=str(uuid.uuid4()),
            original_url=url,
            direct_url=result.direct_url,
            title=result.title or "Video",
            created_at=time.time(),
        )
        accepted, _ = state.enqueue(item)
        if accepted:
            METRICS.increment("enqueue_success_total")
            METRICS.increment("resolve_success_total")
            METRICS.set_last_resolution(
                ok=True,
                source="direct",
                strategy=result.strategy or "direct",
                elapsed_ms=int((time.perf_counter() - start) * 1000),
            )
        else:
            METRICS.increment("enqueue_failed_total")
        return accepted, result.strategy
    except Exception as exc:
        METRICS.increment("resolve_fail_total")
        METRICS.increment("enqueue_failed_total")
        METRICS.set_last_resolution(ok=False, source="exception", strategy="enqueue_url_sync", error=str(exc))
        return False, str(exc)


def resolve_playlist_entry(url: str, quality_mode: str) -> tuple[bool, str, str, str]:
    normalized_url = url.strip()
    if not normalized_url:
        return False, "", "", "URL vacia"

    try:
        direct_url, title = get_stream_url(normalized_url, quality_mode)
        return True, direct_url, title or "Video", "youtube"
    except Exception as primary_exc:
        fallback = resolve_direct_parallel(normalized_url)
        if fallback.ok:
            return True, fallback.direct_url, fallback.title or "Video", fallback.strategy or "fallback"
        return False, "", "", f"{primary_exc}; fallback: {fallback.error}"


def import_playlist_batch(state: PlaybackState, playlist_url: str, start_index: int, replace_mode: bool) -> dict:
    METRICS.increment("playlist_import_total")
    state.set_status_message("Playlist: leyendo entradas...")
    save_session_state(state)

    if replace_mode:
        state.reset_all()
        state.set_status_message("Playlist: reemplazando cola actual...")
        save_session_state(state)

    playlist_title, entries = get_playlist_entries(playlist_url, start_index, MAX_PLAYLIST_IMPORT)
    if not entries:
        return {
            "ok": False,
            "reason": "no_entries",
            "playlist_title": playlist_title,
            "added": 0,
            "failed": 0,
            "first_error": "",
        }

    added = 0
    failed = 0
    first_error = ""
    quality_mode = state.get_quality_mode()
    total_entries = len(entries)
    next_start_idx = 0

    # Arranque rapido: intenta reproducir lo antes posible el primer item util.
    for position, (video_url, fallback_title) in enumerate(entries, start=1):
        state.set_status_message(f"Playlist {playlist_title}: arranque rapido {position}/{total_entries}")
        try:
            resolved_ok, direct_url, title, resolver_label = resolve_playlist_entry(video_url, quality_mode)
            if not resolved_ok:
                failed += 1
                METRICS.increment("playlist_items_failed_total")
                METRICS.increment("resolve_fail_total")
                if not first_error:
                    first_error = direct_url or title or resolver_label
                next_start_idx = position
                continue

            item = VideoItem(
                id=str(uuid.uuid4()),
                original_url=video_url,
                direct_url=direct_url,
                title=title or fallback_title,
                created_at=time.time(),
            )
            accepted, _ = state.enqueue(item)
            if accepted:
                added += 1
                METRICS.increment("playlist_items_added_total")
                METRICS.increment("enqueue_success_total")
                next_start_idx = position
                break

            # Cola llena: no continua para no bloquear.
            next_start_idx = total_entries
            break
        except Exception as exc:
            failed += 1
            METRICS.increment("playlist_items_failed_total")
            if not first_error:
                first_error = str(exc)
            next_start_idx = position

    pending_entries = entries[next_start_idx:]

    def background_loader() -> None:
        bg_added = 0
        bg_failed = 0
        for offset, (video_url, fallback_title) in enumerate(pending_entries, start=1):
            position = next_start_idx + offset
            state.set_status_message(
                f"Playlist {playlist_title}: fondo {position}/{total_entries} | +{added + bg_added} ok"
            )
            try:
                resolved_ok, direct_url, title, resolver_label = resolve_playlist_entry(video_url, quality_mode)
                if not resolved_ok:
                    bg_failed += 1
                    METRICS.increment("playlist_items_failed_total")
                    METRICS.increment("resolve_fail_total")
                    continue

                item = VideoItem(
                    id=str(uuid.uuid4()),
                    original_url=video_url,
                    direct_url=direct_url,
                    title=title or fallback_title,
                    created_at=time.time(),
                )
                accepted, _ = state.enqueue(item)
                if not accepted:
                    METRICS.increment("enqueue_failed_total")
                    break
                bg_added += 1
                METRICS.increment("playlist_items_added_total")
                METRICS.increment("enqueue_success_total")
            except Exception:
                bg_failed += 1
                METRICS.increment("playlist_items_failed_total")

        state.set_status_message(
            f"Playlist {playlist_title}: lista | agregados {added + bg_added} | fallidos {failed + bg_failed}"
        )
        save_session_state(state)

    if pending_entries:
        threading.Thread(target=background_loader, daemon=True).start()
    else:
        state.set_status_message(f"Playlist {playlist_title}: lista | agregados {added} | fallidos {failed}")
        save_session_state(state)

    return {
        "ok": True,
        "playlist_title": playlist_title,
        "added": added,
        "failed": failed,
        "first_error": first_error,
        "replace_mode": replace_mode,
        "background": bool(pending_entries),
        "pending_background": len(pending_entries),
    }


def apply_pending_startup_request(state: PlaybackState) -> None:
    pending = read_pending_startup_request()
    if not pending:
        return

    action = str(pending.get("action", "")).strip().lower()
    url = str(pending.get("url", "")).strip()

    try:
        if action == "play_url" and url:
            ok, _ = enqueue_url_sync(state, url)
            if ok:
                save_session_state(state)
        elif action == "play_resume":
            state.play()
            save_session_state(state)
    finally:
        clear_pending_startup_request()


def launch_listener_detached() -> None:
    if not LISTENER_SCRIPT.exists():
        print("No se encontro bot_listener.py para volver al modo listener.")
        return

    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )

    subprocess.Popen(
        [os.sys.executable, str(LISTENER_SCRIPT)],
        cwd=str(BASE_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )


def build_web_app(state: PlaybackState, mirror_state: MirrorState) -> Flask:
    app = Flask(__name__)

    @app.get("/")
    @app.get("/watch")
    def watch_page():
        mirror_active = mirror_state.is_running()
        return """
<!doctype html>
<html lang=\"es\">
<head>
  <meta charset=\"utf-8\" />
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />
  <title>TV Link Player</title>
  <style>
    :root { --bg: #0c1014; --panel: #161d25; --text: #eef3f8; --muted: #93a1b1; --accent: #34d399; }
    body { margin: 0; min-height: 100vh; display: grid; place-items: center; color: var(--text); font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: radial-gradient(circle at top, #152131, var(--bg)); }
    .wrap { width: min(96vw, 1200px); padding: 1rem; }
    .wrap.fullscreen { width: 100vw; height: 100vh; padding: 0; display: grid; grid-template-rows: auto 1fr; }
    .top { display: flex; justify-content: space-between; align-items: center; gap: 1rem; background: var(--panel); border: 1px solid #2a3645; border-radius: 12px; padding: 0.75rem 0.9rem; margin-bottom: 0.75rem; }
    .wrap.fullscreen .top { margin: 0; border-radius: 0; border-left: 0; border-right: 0; }
    .title { font-size: 1rem; font-weight: 700; }
    .meta { color: var(--muted); font-size: 0.92rem; }
    .activity { color: #c7d2fe; font-size: 0.84rem; margin-top: 0.2rem; }
    .pill { background: rgba(52, 211, 153, 0.16); color: #87f4ca; border: 1px solid rgba(52, 211, 153, 0.45); border-radius: 999px; padding: 0.22rem 0.65rem; font-size: 0.8rem; white-space: nowrap; }
    .player-shell { position: relative; }
    video { width: 100%; height: min(75vh, calc(100vh - 170px)); border-radius: 12px; border: 1px solid #2a3645; background: #000; object-fit: contain; }
    img { width: 100%; height: min(75vh, calc(100vh - 170px)); border-radius: 12px; border: 1px solid #2a3645; background: #000; display: none; object-fit: contain; }
    .wrap.fullscreen video, .wrap.fullscreen img { height: calc(100vh - 54px); border-radius: 0; border-left: 0; border-right: 0; border-bottom: 0; }
    .fs-btn { position: absolute; right: 12px; bottom: 12px; border: 1px solid rgba(255,255,255,0.28); background: rgba(12,16,20,0.55); color: #eef3f8; border-radius: 999px; padding: 0.42rem 0.72rem; font-size: 0.8rem; font-weight: 700; backdrop-filter: blur(2px); cursor: pointer; z-index: 3; }
    body.cursor-hidden, body.cursor-hidden * { cursor: none !important; }
    .empty { display: none; margin-top: 0.6rem; color: var(--muted); font-size: 0.94rem; }
  </style>
</head>
<body>
    <div class=\"wrap\" id=\"wrap\">
    <div class=\"top\">
      <div>
                <div class=\"title\" id=\"title\">Esperando video...</div>
                <div class=\"meta\" id=\"meta\">Manda un link al bot de Telegram</div>
                <div class=\"activity\" id=\"activity\">Sin actividad</div>
      </div>
      <div class=\"pill\" id=\"queue\">Cola: 0</div>
    </div>

        <div class=\"player-shell\" id=\"playerShell\">
                <video id=\"videoPlayer\" controls autoplay playsinline preload=\"auto\"></video>
                <img id=\"imagePlayer\" alt=\"Transmision en vivo\" />
            <button class=\"fs-btn\" id=\"fullscreenBtn\" type=\"button\">Pantalla completa</button>
        </div>
    <audio id=\"audio-mirror\" autoplay style=\"display:none\"></audio>
    <div class=\"empty\" id=\"empty\">No hay video en reproduccion.</div>
  </div>

  <script>
        const videoPlayer = document.getElementById('videoPlayer');
        const imagePlayer = document.getElementById('imagePlayer');
        const wrapEl = document.getElementById('wrap');
        const shellEl = document.getElementById('playerShell');
        const fullscreenBtn = document.getElementById('fullscreenBtn');
        const titleEl = document.getElementById('title');
        const metaEl = document.getElementById('meta');
        const activityEl = document.getElementById('activity');
        const queueEl = document.getElementById('queue');
        const emptyEl = document.getElementById('empty');
        const audioMirror = document.getElementById('audio-mirror');

    let lastVersion = -1;
    let lastMirrorActive = null;
    let currentVideoId = null;
    let reportedErrorVideoId = null;
    let appliedVolume = null;
        let currentIsImage = false;
        let idleCursorTimer = null;

        // --- Experimental Audio ---
        function connectAudio() {
            audioMirror.src = '/audio/stream';
            audioMirror.load();
            audioMirror.play().catch(()=>{});
            audioMirror.onerror = function() {
                setTimeout(connectAudio, 2000);
            };
        }
        window.addEventListener('DOMContentLoaded', connectAudio);

        async function enterFullscreen() {
            try {
                const target = shellEl || wrapEl || document.documentElement;
                if (document.fullscreenElement) {
                    return;
                }
                if (target.requestFullscreen) {
                    await target.requestFullscreen();
                }
            } catch (_) {}
        }

        function resetCursorIdleTimer() {
            document.body.classList.remove('cursor-hidden');
            if (idleCursorTimer) {
                clearTimeout(idleCursorTimer);
            }
            idleCursorTimer = setTimeout(() => {
                document.body.classList.add('cursor-hidden');
            }, 3000);
        }

        document.addEventListener('fullscreenchange', () => {
            if (document.fullscreenElement) {
                wrapEl.classList.add('fullscreen');
            } else {
                wrapEl.classList.remove('fullscreen');
            }
            resetCursorIdleTimer();
        });

        fullscreenBtn.addEventListener('click', () => {
            enterFullscreen();
            resetCursorIdleTimer();
        });
        shellEl.addEventListener('dblclick', () => {
            enterFullscreen();
            resetCursorIdleTimer();
        });
        shellEl.addEventListener('touchstart', () => {
            enterFullscreen();
            resetCursorIdleTimer();
        }, { passive: true });
        document.addEventListener('mousemove', resetCursorIdleTimer, { passive: true });
        document.addEventListener('touchstart', resetCursorIdleTimer, { passive: true });

        function showVideo() {
            currentIsImage = false;
            imagePlayer.style.display = 'none';
            videoPlayer.style.display = 'block';
        }

        function showImage() {
            currentIsImage = true;
            videoPlayer.pause();
            videoPlayer.removeAttribute('src');
            videoPlayer.load();
            videoPlayer.style.display = 'none';
            imagePlayer.style.display = 'block';
        }

        function applyState(state) {
      queueEl.textContent = `Cola: ${state.queue_length}`;

      if (!state.current) {
        currentVideoId = null;
                reportedErrorVideoId = null;
                currentIsImage = false;
        titleEl.textContent = 'Esperando video...';
        metaEl.textContent = 'Manda un link al bot de Telegram';
        activityEl.textContent = state.status_message || 'Sin actividad';
        emptyEl.style.display = 'block';
                if (!videoPlayer.paused) {
                    videoPlayer.pause();
        }
                videoPlayer.removeAttribute('src');
                videoPlayer.load();
                imagePlayer.removeAttribute('src');
                imagePlayer.style.display = 'none';
      } else {
        emptyEl.style.display = 'none';
        titleEl.textContent = state.current.title || 'Reproduciendo';
        metaEl.textContent = state.current.original_url || '';
                activityEl.textContent = state.status_message || 'Reproduciendo ahora';

                const streamUrl = String(state.current.direct_url || '');
                const mirrorUrl = String(state.mirror_stream_url || '/mirror/stream');
                const isMirrorStream = Boolean(state.mirror_active) || String(state.current.original_url || '').startsWith('mirror://stream');
                const useImage = isMirrorStream;

                if (currentVideoId !== state.current.id || (useImage !== currentIsImage)) {
          currentVideoId = state.current.id;
                    reportedErrorVideoId = null;

                    if (useImage) {
                        showImage();
                        imagePlayer.src = mirrorUrl;
                    } else {
                        showVideo();
                        videoPlayer.src = streamUrl;
                        videoPlayer.load();
                        videoPlayer.play().catch(() => {});
                    }
        }
      }

      const desiredVolume = Math.max(0, Math.min(1, Number(state.volume || 0.8)));
      if (appliedVolume === null || Math.abs(appliedVolume - desiredVolume) > 0.001) {
                videoPlayer.volume = desiredVolume;
        appliedVolume = desiredVolume;
      }

      if (state.paused) {
                if (!videoPlayer.paused && !currentIsImage) {
                    videoPlayer.pause();
        }
            } else if (state.current && !currentIsImage) {
                if (videoPlayer.paused) {
                    videoPlayer.play().catch(() => {});
        }
      }
    }

    async function pollState() {
      try {
        const res = await fetch('/api/state', { cache: 'no-store' });
        if (!res.ok) {
          return;
        }
        const state = await res.json();
                const mirrorActive = Boolean(state.mirror_active);
                if (state.version !== lastVersion || mirrorActive !== lastMirrorActive) {
          lastVersion = state.version;
                    lastMirrorActive = mirrorActive;
          applyState(state);
        }
      } catch (_) {}
    }

        videoPlayer.addEventListener('ended', async () => {
            if (!currentVideoId) {
        return;
      }
      try {
        await fetch('/api/event/ended', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: currentVideoId })
        });
      } catch (_) {}
    });

        videoPlayer.addEventListener('error', async () => {
            if (!currentVideoId || currentIsImage) {
                return;
            }
            if (reportedErrorVideoId === currentVideoId) {
                return;
            }
            reportedErrorVideoId = currentVideoId;
            try {
                await fetch('/api/event/playback_error', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ id: currentVideoId })
                });
            } catch (_) {}
        });

    pollState();
        resetCursorIdleTimer();
    setInterval(pollState, 2500);
  </script>
</body>
</html>
        """

    @app.get("/audio/stream")
    def audio_stream():
        # Experimental audio stream (WAV PCM)
        return Response(
            stream_with_context(audio_stream_generator()),
            mimetype='audio/wav'
        )

        @app.get("/remote")
        def remote_page():
                return """
<!doctype html>
<html lang="es">
<head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>TVBot Remote</title>
    <style>
        :root {
            --bg: #0b1220;
            --panel: #121a2b;
            --line: #2a3647;
            --text: #edf2f7;
            --muted: #9fb0c3;
            --accent: #22d3ee;
            --ok: #34d399;
        }
        * { box-sizing: border-box; }
        body {
            margin: 0;
            font-family: "Segoe UI", Tahoma, sans-serif;
            background: radial-gradient(circle at top, #16233a, var(--bg));
            color: var(--text);
        }
        .wrap {
            width: min(960px, 96vw);
            margin: 18px auto;
            padding: 14px;
        }
        .panel {
            background: rgba(18, 26, 43, 0.95);
            border: 1px solid var(--line);
            border-radius: 14px;
            padding: 12px;
            margin-bottom: 12px;
        }
        .title { font-weight: 700; font-size: 1.02rem; }
        .muted { color: var(--muted); font-size: 0.92rem; }
        .grid {
            display: grid;
            grid-template-columns: repeat(1, minmax(0, 1fr));
            gap: 12px;
        }
        .controls {
            display: grid;
            grid-template-columns: repeat(3, minmax(0, 1fr));
            gap: 8px;
        }
        button {
            appearance: none;
            border: 1px solid #2f4258;
            border-radius: 10px;
            background: #1a2940;
            color: var(--text);
            font-weight: 600;
            min-height: 44px;
        }
        button.primary {
            background: #0f766e;
            border-color: #14b8a6;
        }
        input[type=range] { width: 100%; }
        .row { display: flex; justify-content: space-between; gap: 8px; align-items: center; }
        .kpi { color: var(--ok); font-weight: 700; }
        ul { margin: 8px 0 0; padding-left: 16px; }
        li { margin: 6px 0; }
    </style>
</head>
<body>
    <div class="wrap">
        <div class="panel">
            <div class="row">
                <div>
                    <div class="title">Control Movil</div>
                    <div class="muted" id="activity">Sin actividad</div>
                </div>
                <div class="kpi" id="quality">auto</div>
            </div>
        </div>

        <div class="panel">
            <div class="title">Ahora</div>
            <div id="nowTitle" class="muted">Esperando contenido...</div>
        </div>

        <div class="grid">
            <div class="panel">
                <div class="title">Siguiente</div>
                <ul id="nextList"><li class="muted">Sin items</li></ul>
            </div>
            <div class="panel">
                <div class="title">Despues</div>
                <ul id="laterList"><li class="muted">Sin items</li></ul>
            </div>
        </div>

        <div class="panel">
            <div class="controls">
                <button onclick="send('/api/control/play')" class="primary">Play</button>
                <button onclick="send('/api/control/pause')">Pausa</button>
                <button onclick="send('/api/control/next')">Siguiente</button>
            </div>
            <div style="margin-top:10px;">
                <label for="vol">Volumen: <span id="volText">80</span>%</label>
                <input id="vol" type="range" min="0" max="100" value="80" />
                <button style="margin-top:8px; width:100%;" onclick="applyVolume()">Aplicar Volumen</button>
            </div>
        </div>
    </div>

    <script>
        const nowTitle = document.getElementById('nowTitle');
        const nextList = document.getElementById('nextList');
        const laterList = document.getElementById('laterList');
        const quality = document.getElementById('quality');
        const activity = document.getElementById('activity');
        const vol = document.getElementById('vol');
        const volText = document.getElementById('volText');

        vol.addEventListener('input', () => { volText.textContent = String(vol.value); });

        function listToHtml(items) {
            if (!items.length) return '<li class="muted">Sin items</li>';
            return items.map((it) => `<li>${(it.title || 'Video').slice(0, 120)}</li>`).join('');
        }

        async function send(endpoint, payload = {}) {
            try {
                await fetch(endpoint, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                });
            } catch (_) {}
            await refresh();
        }

        async function applyVolume() {
            await send('/api/control/volume', { value: Number(vol.value || 80) });
        }

        async function refresh() {
            try {
                const res = await fetch('/api/state', { cache: 'no-store' });
                if (!res.ok) return;
                const state = await res.json();
                const queue = Array.isArray(state.queue) ? state.queue : [];
                nowTitle.textContent = state.current ? (state.current.title || 'Reproduciendo') : 'Esperando contenido...';
                nextList.innerHTML = listToHtml(queue.slice(0, 3));
                laterList.innerHTML = listToHtml(queue.slice(3, 9));
                quality.textContent = String(state.quality_mode || 'auto');
                activity.textContent = String(state.status_message || (state.current ? 'Reproduciendo' : 'Sin actividad'));
                const volNow = Math.max(0, Math.min(100, Math.round(Number(state.volume || 0.8) * 100)));
                vol.value = String(volNow);
                volText.textContent = String(volNow);
            } catch (_) {}
        }

        refresh();
        setInterval(refresh, 2500);
    </script>
</body>
</html>
                """

        @app.get("/metrics")
        def metrics_page():
                return """
<!doctype html>
<html lang="es">
<head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>TVBot Metricas</title>
    <style>
        body { margin: 0; font-family: "Segoe UI", Tahoma, sans-serif; background: #0c1220; color: #e5eef7; }
        .wrap { width: min(1000px, 96vw); margin: 18px auto; }
        .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 10px; }
        .card { background: #131d31; border: 1px solid #273553; border-radius: 12px; padding: 10px; }
        .k { color: #9fb0c5; font-size: 0.85rem; }
        .v { font-size: 1.2rem; font-weight: 700; margin-top: 4px; }
        pre { background: #131d31; border: 1px solid #273553; border-radius: 12px; padding: 10px; overflow: auto; }
    </style>
</head>
<body>
    <div class="wrap">
        <h2>Metricas de uso</h2>
        <div class="grid" id="cards"></div>
        <h3>Ultima resolucion</h3>
        <pre id="last">-</pre>
        <h3>Perfiles por dominio</h3>
        <pre id="domains">-</pre>
    </div>
    <script>
        async function refresh() {
            const res = await fetch('/api/metrics', { cache: 'no-store' });
            const data = await res.json();
            const counters = data.counters || {};
            const cards = document.getElementById('cards');
            cards.innerHTML = Object.keys(counters).map((k) => `
                <div class="card">
                    <div class="k">${k}</div>
                    <div class="v">${counters[k]}</div>
                </div>
            `).join('');
            document.getElementById('last').textContent = JSON.stringify(data.last_resolution || {}, null, 2);
            document.getElementById('domains').textContent = JSON.stringify(data.domain_profiles || [], null, 2);
        }
        refresh();
        setInterval(refresh, 3000);
    </script>
</body>
</html>
                """

    @app.get("/api/metrics")
    def api_metrics():
        METRICS.increment("api_request_total")
        payload = METRICS.snapshot()
        payload["domain_profiles"] = get_domain_profiles_snapshot(limit=12).get("domains", [])
        return jsonify(payload)

    @app.get("/api/diagnostic")
    def api_diagnostic():
        METRICS.increment("api_request_total")
        snap = state.snapshot()
        return jsonify(build_smart_diagnostic(snap))

    @app.post("/api/control/export_config")
    def api_export_config():
        METRICS.increment("api_request_total")
        if not is_local_request():
            return jsonify({"ok": False, "error": "forbidden"}), 403
        env_data = {k: v for k, v in read_env_values().items() if k in EXPORTABLE_ENV_KEYS}
        return jsonify(
            {
                "ok": True,
                "export": {
                    "version": 1,
                    "created_at": time.time(),
                    "env": env_data,
                    "state": state.export_state(),
                },
            }
        )

    @app.post("/api/control/import_config")
    def api_import_config():
        METRICS.increment("api_request_total")
        if not is_local_request():
            return jsonify({"ok": False, "error": "forbidden"}), 403
        payload = request.get_json(silent=True) or {}
        container = payload.get("export") if isinstance(payload.get("export"), dict) else payload
        if not isinstance(container, dict):
            return jsonify({"ok": False, "error": "payload invalido"}), 400

        env_data = container.get("env", {})
        if isinstance(env_data, dict):
            cleaned = {k: str(v) for k, v in env_data.items() if k in EXPORTABLE_ENV_KEYS}
            if cleaned:
                write_env_values(cleaned)
                for key, value in cleaned.items():
                    os.environ[key] = value

        state_data = container.get("state", {})
        if isinstance(state_data, dict) and state_data:
            state.restore_state(state_data)
            save_session_state(state)

        return jsonify({"ok": True})

    @app.post("/api/control/update/check")
    def api_update_check():
        METRICS.increment("api_request_total")
        if not is_local_request():
            return jsonify({"ok": False, "error": "forbidden"}), 403

        ok_repo, repo_msg = run_cmd_capture(["git", "rev-parse", "--is-inside-work-tree"])
        if not ok_repo:
            return jsonify({"ok": False, "error": "repositorio git no detectado", "details": repo_msg}), 409

        run_cmd_capture(["git", "remote", "update"], timeout=40.0)
        ok_status, status_msg = run_cmd_capture(["git", "status", "-sb"])
        if not ok_status:
            return jsonify({"ok": False, "error": "no se pudo leer estado git", "details": status_msg}), 500

        behind = 0
        line0 = status_msg.splitlines()[0] if status_msg else ""
        if "behind" in line0:
            try:
                raw = line0.split("behind", 1)[1]
                digits = "".join(ch for ch in raw if ch.isdigit())
                behind = int(digits) if digits else 1
            except Exception:
                behind = 1

        return jsonify({"ok": True, "update_available": behind > 0, "behind": behind, "status": status_msg})

        @app.post("/api/control/update/apply")
        def api_update_apply():
            METRICS.increment("api_request_total")
            if not is_local_request():
                return jsonify({"ok": False, "error": "forbidden"}), 403

            ok_pull, pull_msg = run_cmd_capture(["git", "pull", "--ff-only"], timeout=90.0)
            if not ok_pull:
                return jsonify({"ok": False, "error": "git pull fallo", "details": pull_msg}), 500

            ok_pip, pip_msg = run_cmd_capture(
                [os.sys.executable, "-m", "pip", "install", "-r", "requirements.txt"],
                timeout=120.0,
            )
            if not ok_pip:
                return jsonify(
                    {
                        "ok": False,
                        "error": "dependencias no actualizadas",
                        "details": (pull_msg + "\n\n" + pip_msg)[:6000],
                    }
                ), 500

            return jsonify(
                {
                    "ok": True,
                    "restart_required": True,
                    "details": (pull_msg + "\n\n" + pip_msg)[:6000],
                }
            )

    @app.get("/api/state")
    def api_state():
        METRICS.increment("api_request_total")
        snap = state.snapshot()
        snap["mirror_active"] = mirror_state.is_running()
        snap["mirror_stream_url"] = "/mirror/stream"
        snap["mirror_error"] = mirror_state.get_last_error()
        return jsonify(snap)

    @app.post("/api/control/mirror/start")
    def api_mirror_start():
        payload = request.get_json(silent=True) or {}
        try:
            mirror_state.configure(
                fps=int(payload.get("fps", 15)),
                quality=int(payload.get("quality", 65)),
                monitor=int(payload.get("monitor", 1)),
            )
        except Exception:
            return jsonify({"ok": False, "error": "parámetros mirror inválidos"}), 400

        started = mirror_state.start()
        if not started:
            state.set_status_message("Mirror no pudo iniciar")
            save_session_state(state)
            return jsonify({"ok": False, "error": mirror_state.get_last_error() or "no se pudo iniciar mirror"}), 500

        state.set_status_message("Mirror activo")
        save_session_state(state)
        return jsonify({"ok": True, "mirror_active": True})

    @app.post("/api/control/mirror/stop")
    def api_mirror_stop():
        mirror_state.stop()
        state.set_status_message("Mirror detenido")
        save_session_state(state)
        return jsonify({"ok": True, "mirror_active": False})

    @app.get("/mirror/stream")
    def mirror_stream():
        if not mirror_state.is_running():
            return jsonify({"ok": False, "error": "mirror inactive"}), 409
        return Response(
            mirror_state.stream_generator(),
            mimetype="multipart/x-mixed-replace; boundary=frame",
        )

    @app.post("/api/event/ended")
    def api_ended():
        METRICS.increment("api_request_total")
        payload = request.get_json(silent=True) or {}
        video_id = str(payload.get("id", ""))
        if video_id:
            state.mark_ended(video_id)
            METRICS.increment("playback_completed_total")
            save_session_state(state)
        return jsonify({"ok": True})

    @app.post("/api/event/playback_error")
    def api_playback_error():
        METRICS.increment("api_request_total")
        payload = request.get_json(silent=True) or {}
        video_id = str(payload.get("id", ""))
        if not video_id:
            return jsonify({"ok": False, "reason": "missing id"}), 400

        current = state.get_current_copy()
        if not current or current.id != video_id:
            return jsonify({"ok": False, "reason": "stale"}), 409

        attempt = state.record_playback_error_attempt(video_id)
        METRICS.increment("playback_error_total")

        try:
            mode = state.get_quality_mode()
            direct_url, title = get_stream_url(current.original_url, mode)
            updated = state.update_current_stream(video_id, direct_url, title=title)
            if updated:
                METRICS.increment("resolve_success_total")
                save_session_state(state)
                return jsonify({"ok": True, "action": "refreshed", "attempt": attempt})
            return jsonify({"ok": False, "reason": "stale"}), 409
        except Exception as exc:
            METRICS.increment("resolve_fail_total")
            state.set_last_error(f"Refresh fallo: {exc}")
            if attempt < 2:
                save_session_state(state)
                return jsonify({"ok": True, "action": "retrying", "attempt": attempt})

            state.pause()
            save_session_state(state)
            return jsonify({"ok": True, "action": "paused", "attempt": attempt})

    @app.post("/api/control/pause")
    def api_pause():
        state.pause()
        save_session_state(state)
        return jsonify({"ok": True})

    @app.post("/api/control/play")
    def api_play():
        state.play()
        save_session_state(state)
        return jsonify({"ok": True})

    @app.post("/api/control/next")
    def api_next():
        next_item = state.next_video()
        save_session_state(state)
        return jsonify({"ok": True, "current": None if not next_item else next_item.title})

    @app.post("/api/control/clear")
    def api_clear():
        state.clear_queue()
        save_session_state(state)
        return jsonify({"ok": True})

    @app.post("/api/control/reset_all")
    def api_reset_all():
        state.reset_all()
        save_session_state(state)
        return jsonify({"ok": True})

    @app.post("/api/control/shutdown")
    def api_shutdown():
        # Solo permitir desde loopback para evitar apagados remotos.
        remote = (request.remote_addr or "").strip()
        if remote not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return jsonify({"ok": False, "error": "forbidden"}), 403

        def delayed_exit() -> None:
            time.sleep(0.25)
            remove_server_pid_file()
            os._exit(0)

        threading.Thread(target=delayed_exit, daemon=True).start()
        return jsonify({"ok": True, "action": "shutting_down"})

    @app.post("/api/control/volume")
    def api_volume():
        payload = request.get_json(silent=True) or {}
        value = int(payload.get("value", 80))
        applied = state.set_volume(value)
        save_session_state(state)
        return jsonify({"ok": True, "value": applied})

    @app.post("/api/control/quality")
    def api_quality():
        payload = request.get_json(silent=True) or {}
        mode = str(payload.get("mode", "auto"))
        applied = state.set_quality_mode(mode)
        save_session_state(state)
        return jsonify({"ok": True, "quality_mode": applied})

    @app.post("/api/control/queue/remove")
    def api_queue_remove():
        payload = request.get_json(silent=True) or {}
        try:
            index = int(payload.get("index", 0))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "index invalido"}), 400

        removed = state.remove_queue_index(index)
        if not removed:
            return jsonify({"ok": False, "error": "indice fuera de rango"}), 400

        save_session_state(state)
        return jsonify({"ok": True, "removed": removed.title})

    @app.post("/api/control/queue/move")
    def api_queue_move():
        payload = request.get_json(silent=True) or {}
        try:
            origin = int(payload.get("from", 0))
            destination = int(payload.get("to", 0))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "from/to invalidos"}), 400

        moved = state.move_queue_item(origin, destination)
        if not moved:
            return jsonify({"ok": False, "error": "movimiento invalido"}), 400

        save_session_state(state)
        return jsonify({"ok": True})

    @app.post("/api/control/stream_priority/start")
    def api_stream_priority_start():
        payload = request.get_json(silent=True) or {}
        stream_url = str(payload.get("stream_url", "")).strip()
        title = str(payload.get("title", "STREAM")).strip() or "STREAM"
        if not stream_url:
            return jsonify({"ok": False, "error": "stream_url requerido"}), 400

        ok = state.activate_stream_priority(stream_url=stream_url, title=title)
        if not ok:
            return jsonify({"ok": False, "error": "no se pudo activar stream"}), 400

        save_session_state(state)
        return jsonify({"ok": True, "current": "stream"})

    @app.post("/api/control/stream_priority/stop")
    def api_stream_priority_stop():
        was_active = state.deactivate_stream_priority()
        save_session_state(state)
        return jsonify({"ok": True, "was_active": was_active})

    @app.post("/api/control/ingest")
    def api_ingest_direct():
        METRICS.increment("api_request_total")
        payload = request.get_json(silent=True) or {}
        original_url = str(payload.get("original_url", "")).strip()
        direct_url = str(payload.get("direct_url", "")).strip()
        title = str(payload.get("title", "Video")).strip() or "Video"

        if not direct_url:
            return jsonify({"ok": False, "error": "direct_url requerido"}), 400

        item = VideoItem(
            id=str(uuid.uuid4()),
            original_url=original_url,
            direct_url=direct_url,
            title=title,
            created_at=time.time(),
        )
        accepted, queue_len = state.enqueue(item)
        if not accepted:
            METRICS.increment("enqueue_failed_total")
            return jsonify({"ok": False, "error": "cola llena", "queue_len": queue_len}), 409

        METRICS.increment("enqueue_success_total")
        save_session_state(state)
        return jsonify({"ok": True, "queue_len": queue_len, "title": title})

    @app.post("/api/control/playlist/import")
    def api_import_playlist():
        METRICS.increment("api_request_total")
        payload = request.get_json(silent=True) or {}
        playlist_url = str(payload.get("url", "")).strip()
        if not playlist_url:
            return jsonify({"ok": False, "error": "url requerida"}), 400

        try:
            start_index = max(1, int(payload.get("start", 1)))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "start invalido"}), 400

        replace_mode = bool(payload.get("replace", False))
        if "youtube.com" not in playlist_url and "youtu.be" not in playlist_url:
            return jsonify({"ok": False, "error": "solo playlist de YouTube"}), 400

        try:
            result = import_playlist_batch(state, playlist_url, start_index, replace_mode=replace_mode)
            if not result.get("ok") and result.get("reason") == "no_entries":
                return jsonify({"ok": False, "error": "no se detectaron entradas", **result}), 409
            return jsonify(result)
        except Exception as exc:
            state.set_last_error(f"Playlist API fallo: {exc}")
            save_session_state(state)
            return jsonify({"ok": False, "error": str(exc)}), 500

    return app


def build_telegram_bot(
    token: str,
    allowed_chat_id: Optional[int],
    state: PlaybackState,
    runtime_info: dict,
):
    app = ApplicationBuilder().token(token).build()
    shutdown_lock = threading.Lock()
    shutdown_plan: dict | None = None

    def schedule_windows_shutdown(seconds: int) -> None:
        subprocess.Popen(
            ["shutdown", "/s", "/t", str(max(0, seconds)), "/f"],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def schedule_unix_shutdown(seconds: int) -> None:
        minutes = max(0, int((seconds + 59) / 60))
        subprocess.Popen(["shutdown", "-h", f"+{minutes}"])

    def execute_shutdown_now(reason: str) -> None:
        nonlocal shutdown_plan
        with shutdown_lock:
            shutdown_plan = None

        state.set_status_message(f"Apagado programado: {reason}")
        save_session_state(state)
        try:
            if os.name == "nt":
                schedule_windows_shutdown(5)
            else:
                schedule_unix_shutdown(0)
        except Exception as exc:
            state.set_last_error(f"off fallo: {exc}")
            save_session_state(state)

    def set_shutdown_plan(plan: dict | None) -> None:
        nonlocal shutdown_plan
        with shutdown_lock:
            shutdown_plan = plan

    def get_shutdown_plan() -> dict | None:
        with shutdown_lock:
            return None if shutdown_plan is None else dict(shutdown_plan)

    def clear_scheduled_shutdown() -> bool:
        had_plan = False
        set_shutdown_plan(None)
        try:
            if os.name == "nt":
                subprocess.Popen(
                    ["shutdown", "/a"],
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                had_plan = True
        except Exception:
            pass
        return had_plan

    def shutdown_watchdog() -> None:
        while True:
            time.sleep(1.0)
            plan = get_shutdown_plan()
            if not plan:
                continue

            mode = str(plan.get("mode", ""))
            snap = state.snapshot()
            current = snap.get("current")

            if mode == "delay":
                execute_at = float(plan.get("execute_at", 0.0))
                if time.time() >= execute_at:
                    execute_shutdown_now("temporizador")
            elif mode == "episode":
                target_id = str(plan.get("target_id", ""))
                current_id = "" if not current else str(current.get("id", ""))
                if not current_id or current_id != target_id:
                    execute_shutdown_now("fin de episodio")
            elif mode == "queue":
                queue_length = int(snap.get("queue_length", 0))
                if queue_length <= 0 and not current:
                    execute_shutdown_now("fin de cola")

    threading.Thread(target=shutdown_watchdog, daemon=True).start()

    def chat_allowed(update: Update) -> bool:
        if allowed_chat_id is None:
            return True
        if not update.effective_chat:
            return False
        return update.effective_chat.id == allowed_chat_id

    async def require_auth(update: Update) -> bool:
        if chat_allowed(update):
            return True
        if update.message:
            await update.message.reply_text("Este bot no esta autorizado para este chat.")
        return False

    async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        quality_mode = state.get_quality_mode()
        await update.message.reply_text(
            "Listo. Manda links de YouTube para encolar.\n"
            "Comandos: /estado /cola /pausar /play (o /play URL) /siguiente /volumen 0-100 /calidad auto|baja|media|alta /directo URL /autosmart URL /playlist URL [inicio] /borrar N /mover A B /limpiar /ayuda /diagnostico /detener /off /canceloff\n"
            f"Calidad actual: {quality_mode}"
        )

    async def ayuda_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        await update.message.reply_text(
            "Comandos disponibles:\n"
            "/estado, /cola, /pausar, /play, /play URL, /siguiente\n"
            "/volumen 0-100\n"
            "/calidad auto|baja|media|alta\n"
            "/directo URL (primario->secundario)\n"
            "/autosmart URL (paralelo)\n"
            "/playlist URL [inicio]\n"
            "/borrar N, /mover A B, /limpiar\n"
            "/diagnostico, /detener, /off [segundos|episodio|cola], /canceloff\n"
            "Web: /remote (control movil), /metrics (metricas)\n"
            "Tambien puedes mandar solo una URL: detecta YouTube y aplica fallback automatico."
        )

    async def off_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return

        if not context.args:
            seconds = 5
            set_shutdown_plan({"mode": "delay", "execute_at": time.time() + seconds})
            await update.message.reply_text(f"Apagado programado en {seconds}s.")
            return

        arg = context.args[0].strip().lower()
        if arg in ("episodio", "episode", "actual"):
            snap = state.snapshot()
            current = snap.get("current")
            if not current:
                await update.message.reply_text("No hay episodio en reproduccion. Usa /off 5 o /off cola.")
                return
            target_id = str(current.get("id", ""))
            set_shutdown_plan({"mode": "episode", "target_id": target_id})
            await update.message.reply_text("Apagado programado al terminar este episodio.")
            return

        if arg in ("cola", "queue"):
            set_shutdown_plan({"mode": "queue"})
            await update.message.reply_text("Apagado programado al terminar toda la cola.")
            return

        try:
            seconds = max(0, int(arg))
        except ValueError:
            await update.message.reply_text("Uso: /off [segundos|episodio|cola]")
            return

        set_shutdown_plan({"mode": "delay", "execute_at": time.time() + seconds})
        await update.message.reply_text(f"Apagado programado en {seconds}s.")

    async def canceloff_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        had_plan = bool(get_shutdown_plan())
        aborted = clear_scheduled_shutdown()
        if had_plan or aborted:
            await update.message.reply_text("Apagado programado cancelado.")
        else:
            await update.message.reply_text("No habia apagado programado.")

    async def enqueue_resolved_url(update: Update, original_url: str, mode_label: str, parallel: bool) -> None:
        await update.message.reply_text(f"Resolviendo URL en modo {mode_label}...")

        try:
            resolver = resolve_direct_parallel if parallel else resolve_direct_sequential
            result = await asyncio.to_thread(resolver, original_url)
            if not result.ok:
                state.set_last_error(f"{mode_label} fallo: {result.error}")
                save_session_state(state)
                await update.message.reply_text(
                    f"No se pudo resolver en {mode_label}: {result.error}\n"
                    + (f"Categoria: {result.category}\n" if result.category else "")
                    + (f"Sugerencia: {result.action}\n" if result.action else "")
                    + "Prueba fallback mirroring si sospechas DRM/anti-bot."
                )
                return

            item = VideoItem(
                id=str(uuid.uuid4()),
                original_url=original_url,
                direct_url=result.direct_url,
                title=result.title or "Video",
                created_at=time.time(),
            )
            accepted, queue_len = state.enqueue(item)
            if not accepted:
                await update.message.reply_text(
                    f"Cola llena ({queue_len}/{state.max_queue}). Usa /siguiente, /borrar o /limpiar."
                )
                return

            save_session_state(state)
            await update.message.reply_text(
                f"Encolado: {item.title}\n"
                f"Modo: {mode_label}\n"
                f"Estrategia: {result.strategy}\n"
                f"Tiempo: {result.elapsed_ms} ms\n"
                f"Posiciones en cola pendientes: {queue_len}"
            )
        except Exception as exc:
            state.set_last_error(f"{mode_label} excepcion: {exc}")
            save_session_state(state)
            await update.message.reply_text(f"Error en {mode_label}: {exc}")

    async def enqueue_direct_values(
        update: Update,
        original_url: str,
        direct_url: str,
        title: str,
        mode_label: str,
    ) -> bool:
        item = VideoItem(
            id=str(uuid.uuid4()),
            original_url=original_url,
            direct_url=direct_url,
            title=title or "Video",
            created_at=time.time(),
        )
        accepted, queue_len = state.enqueue(item)
        if not accepted:
            await update.message.reply_text(
                f"Cola llena ({queue_len}/{state.max_queue}). Usa /siguiente, /borrar o /limpiar."
            )
            return False

        save_session_state(state)
        await update.message.reply_text(
            f"Encolado: {item.title}\n"
            f"Modo: {mode_label}\n"
            f"Posiciones en cola pendientes: {queue_len}"
        )
        return True

    async def auto_resolve_and_enqueue(update: Update, url: str) -> None:
        is_youtube = "youtube.com" in url or "youtu.be" in url

        if is_youtube:
            await update.message.reply_text("Detectado YouTube. Probando pipeline primario...")
            try:
                quality_mode = state.get_quality_mode()
                direct_url, title = await asyncio.to_thread(get_stream_url, url, quality_mode)
                ok = await enqueue_direct_values(update, url, direct_url, title, "youtube-primario")
                if ok:
                    return
            except Exception as exc:
                state.set_last_error(f"YouTube primario fallo: {exc}")
                save_session_state(state)
                await update.message.reply_text("Pipeline YouTube primario fallo, probando fallback directo...")

            await enqueue_resolved_url(update, url, mode_label="directo-fallback", parallel=False)
            return

        # Para cualquier otra URL, prueba directo secuencial y luego paralelo.
        await update.message.reply_text("Probando sistema directo (primario->secundario)...")
        result = await asyncio.to_thread(resolve_direct_sequential, url)
        if result.ok:
            await enqueue_direct_values(update, url, result.direct_url, result.title, "directo")
            return

        await update.message.reply_text("Directo no resolvio. Probando AutoSmart paralelo...")
        await enqueue_resolved_url(update, url, mode_label="autosmart", parallel=True)

    async def diagnostico_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        snap = state.snapshot()
        uptime_sec = int(time.time() - runtime_info["started_at"])
        current_title = snap["current"]["title"] if snap["current"] else "ninguno"
        smart = build_smart_diagnostic(snap, runtime_info=runtime_info, shutdown_plan=get_shutdown_plan())
        recs = smart.get("recommendations", [])
        rec_line = "\n".join(f"- {item}" for item in recs[:3]) if recs else "- Sin recomendaciones por ahora"
        await update.message.reply_text(
            "Diagnostico:\n"
            f"IP/URL: http://{runtime_info['local_ip']}:{runtime_info['port']}\n"
            f"PID: {os.getpid()}\n"
            f"Uptime: {uptime_sec}s\n"
            f"Actual: {current_title}\n"
            f"Cola: {snap['queue_length']}/{snap['max_queue']}\n"
            f"Calidad: {snap['quality_mode']}\n"
            f"Volumen: {int(snap['volume'] * 100)}\n"
            f"Ultimo error: {snap['last_error'] or 'ninguno'}\n"
            f"Salud: {smart.get('health', 'ok')}\n"
            f"Resumen: {smart.get('summary', 'sin datos')}\n"
            "Sugerencias:\n"
            f"{rec_line}"
        )

    async def estado_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        snap = state.snapshot()
        current = snap["current"]
        if current:
            text = (
                f"Ahora: {current['title']}\n"
                f"Pausa: {'si' if snap['paused'] else 'no'}\n"
                f"Calidad: {snap['quality_mode']}\n"
                f"Volumen: {int(snap['volume'] * 100)}\n"
                f"En cola: {snap['queue_length']}"
            )
        else:
            text = (
                "No hay video en reproduccion.\n"
                f"Calidad: {snap['quality_mode']}\n"
                f"Volumen: {int(snap['volume'] * 100)}\n"
                f"En cola: {snap['queue_length']}"
            )
        await update.message.reply_text(text)

    async def cola_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        snap = state.snapshot()
        if not snap["queue"]:
            await update.message.reply_text("La cola esta vacia.")
            return

        lines = []
        idx = 1
        for item in snap["queue"]:
            if item.get("stream_priority"):
                lines.append(f"*. {item['title']}")
                continue
            lines.append(f"{idx}. {item['title']}")
            idx += 1

        await update.message.reply_text("Cola:\n" + "\n".join(lines))

    async def pausar_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        state.pause()
        await update.message.reply_text("Pausado.")

    async def play_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return

        # /play URL -> encola link; /play sin URL -> reanuda reproduccion.
        if context.args:
            url = context.args[0].strip()
            if not (url.startswith("http://") or url.startswith("https://")):
                await update.message.reply_text("Uso: /play o /play URL")
                return
            await auto_resolve_and_enqueue(update, url)
            return

        state.play()
        save_session_state(state)
        await update.message.reply_text("Reproduciendo.")

    async def siguiente_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        nxt = state.next_video()
        save_session_state(state)
        if nxt:
            await update.message.reply_text(f"Siguiente: {nxt.title}")
        else:
            await update.message.reply_text("No hay mas videos en cola.")

    async def limpiar_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        state.clear_queue()
        save_session_state(state)
        await update.message.reply_text("Cola limpiada.")

    async def borrar_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        if not context.args:
            await update.message.reply_text("Uso: /borrar N")
            return
        try:
            idx = int(context.args[0])
        except ValueError:
            await update.message.reply_text("N debe ser un numero entero.")
            return
        removed = state.remove_queue_index(idx)
        if not removed:
            await update.message.reply_text("Indice invalido para la cola.")
            return
        save_session_state(state)
        await update.message.reply_text(f"Eliminado de cola: {removed.title}")

    async def mover_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        if len(context.args) < 2:
            await update.message.reply_text("Uso: /mover ORIGEN DESTINO")
            return
        try:
            origin = int(context.args[0])
            destination = int(context.args[1])
        except ValueError:
            await update.message.reply_text("ORIGEN y DESTINO deben ser enteros.")
            return
        moved = state.move_queue_item(origin, destination)
        if not moved:
            await update.message.reply_text("Movimiento invalido. Revisa /cola")
            return
        save_session_state(state)
        await update.message.reply_text(f"Movido: posicion {origin} -> {destination}")

    async def playlist_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return

        if not context.args:
            await update.message.reply_text("Uso: /playlist URL [inicio]")
            return

        playlist_url = context.args[0].strip()
        start_index = 1
        replace_mode = False
        if len(context.args) >= 2:
            try:
                start_index = max(1, int(context.args[1]))
            except ValueError:
                replace_mode = context.args[1].strip().lower() in ("replace", "reset", "forzar")
                if not replace_mode:
                    await update.message.reply_text("El valor de inicio debe ser un numero entero.")
                    return
        if len(context.args) >= 3:
            replace_mode = replace_mode or context.args[2].strip().lower() in ("replace", "reset", "forzar")

        if "youtube.com" not in playlist_url and "youtu.be" not in playlist_url:
            await update.message.reply_text(
                "No parece playlist de YouTube. Lo intento como URL normal para encolar."
            )
            await auto_resolve_and_enqueue(update, playlist_url)
            return

        await update.message.reply_text("Leyendo playlist y preparando videos...")

        try:
            result = await asyncio.to_thread(
                import_playlist_batch,
                state,
                playlist_url,
                start_index,
                replace_mode,
            )
            if not result.get("ok") and result.get("reason") == "no_entries":
                await update.message.reply_text(
                    "No se detectaron entradas de playlist. Lo intento como URL normal."
                )
                await auto_resolve_and_enqueue(update, playlist_url)
                return

            playlist_title = str(result.get("playlist_title", "Playlist"))
            added = int(result.get("added", 0))
            failed = int(result.get("failed", 0))
            first_error = str(result.get("first_error", "")).strip()
            pending_background = int(result.get("pending_background", 0))
            await update.message.reply_text(
                f"Playlist: {playlist_title}\n"
                f"Inicio: {start_index}\n"
                f"Agregados iniciales: {added}\n"
                f"Fallidos: {failed}\n"
                f"Limite por carga: {MAX_PLAYLIST_IMPORT}"
                + ("\nModo: replace" if replace_mode else "")
                + (f"\nCargando en segundo plano: {pending_background}" if pending_background > 0 else "")
                + (f"\nPrimer error: {first_error}" if first_error else "")
            )
        except Exception as exc:
            state.set_last_error(f"Playlist fallo: {exc}")
            save_session_state(state)
            await update.message.reply_text(f"No se pudo cargar playlist: {exc}")

    async def directo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        if not context.args:
            await update.message.reply_text("Uso: /directo URL")
            return
        url = context.args[0].strip()
        await enqueue_resolved_url(update, url, mode_label="directo", parallel=False)

    async def autosmart_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        if not context.args:
            await update.message.reply_text("Uso: /autosmart URL")
            return
        url = context.args[0].strip()
        await enqueue_resolved_url(update, url, mode_label="autosmart", parallel=True)

    async def volumen_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        if not context.args:
            await update.message.reply_text("Uso: /volumen 0-100")
            return
        try:
            value = int(context.args[0])
        except ValueError:
            await update.message.reply_text("El volumen debe ser un numero entero.")
            return
        applied = state.set_volume(value)
        save_session_state(state)
        await update.message.reply_text(f"Volumen ajustado a {applied}.")

    async def calidad_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        if not context.args:
            current = state.get_quality_mode()
            await update.message.reply_text(
                "Uso: /calidad auto|baja|media|alta\n"
                f"Calidad actual: {current}"
            )
            return

        mode = normalize_quality_mode(context.args[0])
        if context.args[0].strip().lower() not in QUALITY_FORMATS:
            await update.message.reply_text("Opcion invalida. Usa: auto, baja, media, alta")
            return

        applied = state.set_quality_mode(mode)
        save_session_state(state)
        await update.message.reply_text(
            f"Calidad cambiada a: {applied}.\n"
            "Se aplicara a los proximos links que envies."
        )

    async def detener_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return

        await update.message.reply_text("Deteniendo servicio y volviendo a modo listener...")

        def handoff() -> None:
            time.sleep(1.5)
            save_session_state(state)
            remove_server_pid_file()
            launch_listener_detached()
            time.sleep(0.8)
            os._exit(0)

        threading.Thread(target=handoff, daemon=True).start()

    async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await require_auth(update):
            return
        if not update.message or not update.message.text:
            return

        text = update.message.text.strip()
        if not (text.startswith("http://") or text.startswith("https://")):
            await update.message.reply_text("Manda una URL valida (http/https).")
            return

        await auto_resolve_and_enqueue(update, text)

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("ayuda", ayuda_cmd))
    app.add_handler(CommandHandler("diagnostico", diagnostico_cmd))
    app.add_handler(CommandHandler("estado", estado_cmd))
    app.add_handler(CommandHandler("cola", cola_cmd))
    app.add_handler(CommandHandler("pausar", pausar_cmd))
    app.add_handler(CommandHandler("play", play_cmd))
    app.add_handler(CommandHandler("siguiente", siguiente_cmd))
    app.add_handler(CommandHandler("directo", directo_cmd))
    app.add_handler(CommandHandler("autosmart", autosmart_cmd))
    app.add_handler(CommandHandler("playlist", playlist_cmd))
    app.add_handler(CommandHandler("borrar", borrar_cmd))
    app.add_handler(CommandHandler("mover", mover_cmd))
    app.add_handler(CommandHandler("limpiar", limpiar_cmd))
    app.add_handler(CommandHandler("volumen", volumen_cmd))
    app.add_handler(CommandHandler("calidad", calidad_cmd))
    app.add_handler(CommandHandler("detener", detener_cmd))
    app.add_handler(CommandHandler("off", off_cmd))
    app.add_handler(CommandHandler("canceloff", canceloff_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))

    return app


def main() -> None:
    load_env_from_file()
    write_server_pid_file()

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("Falta TELEGRAM_BOT_TOKEN en variables de entorno o .env")

    allowed_chat_raw = os.getenv("TELEGRAM_ALLOWED_CHAT_ID", "").strip()
    allowed_chat_id = int(allowed_chat_raw) if allowed_chat_raw else None

    host = os.getenv("TV_WEB_HOST", "0.0.0.0")
    port = int(os.getenv("TV_WEB_PORT", "8081"))
    quality_mode = normalize_quality_mode(os.getenv("TV_QUALITY_MODE", "auto"))
    max_queue = max(1, min(200, int(os.getenv("TV_MAX_QUEUE", "30"))))

    state = PlaybackState(quality_mode=quality_mode, max_queue=max_queue)
    mirror_state = MirrorState()
    restored = load_session_state(state)
    apply_pending_startup_request(state)
    web_app = build_web_app(state, mirror_state)

    local_ip = get_local_ip()
    print("\n=== TV Bot Player ===")
    print(f"URL fija TV:  http://{local_ip}:{port}")
    print(f"Calidad inicial: {state.get_quality_mode()}")
    print(f"Cola maxima: {state.max_queue}")
    print("Comandos Telegram: /estado /cola /pausar /play /siguiente /volumen 80 /calidad auto|baja|media|alta /directo URL /autosmart URL /playlist URL [inicio] /borrar N /mover A B /limpiar /ayuda /diagnostico /detener /off")
    if restored:
        print("Sesion restaurada desde tvbot_state.json")
    else:
        save_session_state(state)
    print("Presiona Ctrl + C para salir.\n")

    server_thread = threading.Thread(
        target=lambda: web_app.run(host=host, port=port, threaded=True, use_reloader=False),
        daemon=True,
    )
    server_thread.start()

    try:
        while True:
            try:
                # Python 3.13 no crea loop por defecto; se define uno antes de run_polling.
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                runtime_info = {
                    "started_at": time.time(),
                    "local_ip": local_ip,
                    "port": port,
                }
                telegram_app = build_telegram_bot(token, allowed_chat_id, state, runtime_info)
                telegram_app.run_polling(close_loop=True)
                break
            except Exception as exc:
                print(f"Telegram polling fallo: {exc}. Reintentando en 3s...")
                time.sleep(3)
    finally:
        mirror_state.stop()
        save_session_state(state)
        remove_server_pid_file()


if __name__ == "__main__":
    main()
