from __future__ import annotations

import json
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from flask import Blueprint, abort, jsonify, redirect, render_template, request, send_file, url_for

try:
    from smart_resolver import resolve_auto_smart
except Exception:  # pragma: no cover - optional at runtime
    resolve_auto_smart = None


BASE_DIR = Path(__file__).resolve().parent
MEDIA_LIBRARY_DIR = BASE_DIR / "media_library"
LIBRARY_FILE = BASE_DIR / "my_library.json"
LIBRARY_LOCK = threading.RLock()
ROOM_DEFS = (
    ("room1", "Sala 1", "TV"),
    ("room2", "Sala 2", "Cel"),
    ("room3", "Sala 3", "PC"),
)

library_bp = Blueprint("personal_library", __name__)


def _default_rooms() -> dict[str, dict[str, Any]]:
    now = time.time()
    return {
        room_id: {
            "id": room_id,
            "label": label,
            "device": device,
            "series_id": "",
            "series_title": "",
            "episode_id": "",
            "episode_title": "",
            "current_time": 0.0,
            "duration": 0.0,
            "updated_at": now,
            "last_played_at": 0.0,
        }
        for room_id, label, device in ROOM_DEFS
    }


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "series": [],
        "rooms": _default_rooms(),
        "selected_room": "room1",
        "last_updated_at": time.time(),
    }


def _read_json(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")


def _normalize_episode(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title") or "Episodio").strip()
    source_type = str(raw.get("source_type") or "").strip().lower()
    source_value = str(raw.get("source_value") or raw.get("source") or "").strip()
    if source_type not in {"file", "youtube"} or not source_value:
        return None
    return {
        "id": str(raw.get("id") or uuid.uuid4()),
        "title": title,
        "source_type": source_type,
        "source_value": source_value,
        "stream_url": str(raw.get("stream_url") or "").strip(),
        "resolved_at": float(raw.get("resolved_at") or 0.0),
        "created_at": float(raw.get("created_at") or time.time()),
        "updated_at": float(raw.get("updated_at") or time.time()),
    }


def _normalize_series(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title") or "Nueva serie").strip()
    episodes = [episode for episode in (_normalize_episode(item) for item in (raw.get("episodes") or [])) if episode]
    return {
        "id": str(raw.get("id") or uuid.uuid4()),
        "title": title,
        "planned": bool(raw.get("planned", False)),
        "created_at": float(raw.get("created_at") or time.time()),
        "updated_at": float(raw.get("updated_at") or time.time()),
        "episodes": episodes,
    }


def load_library_state() -> dict[str, Any]:
    state = _default_state()
    payload = _read_json(LIBRARY_FILE)
    if not isinstance(payload, dict):
        _write_json(LIBRARY_FILE, state)
        return state

    series = [item for item in (_normalize_series(raw) for raw in (payload.get("series") or [])) if item]
    rooms = _default_rooms()
    raw_rooms = payload.get("rooms") if isinstance(payload.get("rooms"), dict) else {}
    for room_id, room in raw_rooms.items():
        if room_id not in rooms or not isinstance(room, dict):
            continue
        rooms[room_id].update(
            {
                "series_id": str(room.get("series_id") or ""),
                "series_title": str(room.get("series_title") or ""),
                "episode_id": str(room.get("episode_id") or ""),
                "episode_title": str(room.get("episode_title") or ""),
                "current_time": float(room.get("current_time") or 0.0),
                "duration": float(room.get("duration") or 0.0),
                "updated_at": float(room.get("updated_at") or 0.0),
                "last_played_at": float(room.get("last_played_at") or 0.0),
            }
        )

    state.update(
        {
            "version": int(payload.get("version") or 1),
            "series": series,
            "rooms": rooms,
            "selected_room": str(payload.get("selected_room") or "room1"),
            "last_updated_at": float(payload.get("last_updated_at") or time.time()),
        }
    )
    return state


def save_library_state(state: dict[str, Any]) -> None:
    with LIBRARY_LOCK:
        state["last_updated_at"] = time.time()
        _write_json(LIBRARY_FILE, state)


def _find_series(state: dict[str, Any], series_id: str) -> dict[str, Any] | None:
    for series in state.get("series", []):
        if str(series.get("id")) == series_id:
            return series
    return None


def _find_series_by_title(state: dict[str, Any], series_title: str) -> dict[str, Any] | None:
    target = str(series_title or "").strip().casefold()
    if not target:
        return None
    for series in state.get("series", []):
        if str(series.get("title") or "").strip().casefold() == target:
            return series
    return None


def _ensure_series(state: dict[str, Any], series_id: str = "", series_title: str = "") -> dict[str, Any]:
    if series_id:
        found = _find_series(state, series_id)
        if found:
            return found
        raise LookupError("series not found")

    title = str(series_title or "").strip()
    if title:
        found = _find_series_by_title(state, title)
        if found:
            return found

    if state.get("series"):
        return state["series"][0]

    series = {
        "id": str(uuid.uuid4()),
        "title": title or "Peliculas",
        "planned": False,
        "created_at": time.time(),
        "updated_at": time.time(),
        "episodes": [],
    }
    state["series"].append(series)
    return series


def _find_episode(state: dict[str, Any], episode_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    for series in state.get("series", []):
        for episode in series.get("episodes", []):
            if str(episode.get("id")) == episode_id:
                return series, episode
    return None, None


def _resolve_episode_stream(state: dict[str, Any], episode: dict[str, Any]) -> dict[str, Any]:
    if episode.get("source_type") == "file":
        file_path = Path(str(episode.get("source_value") or "")).expanduser()
        if not file_path.is_absolute():
            file_path = (BASE_DIR / file_path).resolve()
        episode["stream_url"] = url_for("personal_library.stream_local_file", episode_id=episode["id"])
        episode["resolved_at"] = time.time()
        return episode

    if episode.get("source_type") == "youtube":
        current_stream = str(episode.get("stream_url") or "").strip()
        if current_stream and episode.get("resolved_at", 0.0) and (time.time() - float(episode.get("resolved_at") or 0.0) < 1800):
            return episode
        if resolve_auto_smart is None:
            raise RuntimeError("No hay resolutor disponible para enlaces de YouTube")
        result = resolve_auto_smart(str(episode.get("source_value") or ""), timeout_per_level=8.0)
        if not result.ok or not result.direct_url:
            raise RuntimeError(result.error or "No se pudo resolver el enlace")
        episode["stream_url"] = result.direct_url
        episode["resolved_at"] = time.time()
        if result.title and not episode.get("title"):
            episode["title"] = result.title
        return episode

    raise RuntimeError("Tipo de fuente no soportado")


def _store_uploaded_media(file_storage, series_title: str, episode_title: str) -> str:
    original_name = Path(str(getattr(file_storage, "filename", "") or "episode.mp4")).name
    suffix = Path(original_name).suffix.lower() or ".mp4"
    MEDIA_LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    series_folder = MEDIA_LIBRARY_DIR / _safe_slug(series_title or "Peliculas")
    series_folder.mkdir(parents=True, exist_ok=True)
    episode_slug = _safe_slug(episode_title or Path(original_name).stem)
    destination = series_folder / f"{episode_slug}_{uuid.uuid4().hex[:8]}{suffix}"
    file_storage.save(destination)
    try:
        return str(destination.relative_to(BASE_DIR)).replace("\\", "/")
    except Exception:
        return str(destination).replace("\\", "/")


def _safe_slug(value: str) -> str:
    slug = "".join(char.lower() if char.isalnum() else "_" for char in str(value or "").strip())
    slug = "_".join(part for part in slug.split("_") if part)
    return slug or "peliculas"


def _library_payload() -> dict[str, Any]:
    with LIBRARY_LOCK:
        return load_library_state()


@library_bp.get("/home")
def home_page():
    return render_template("library_home.html")


@library_bp.get("/admin_library")
def admin_page():
    return redirect("/admin?section=library")


@library_bp.get("/library")
def library_root():
    return redirect(url_for("personal_library.home_page"))


@library_bp.get("/api/library/state")
def api_state():
    return jsonify({"ok": True, "state": _library_payload()})


@library_bp.post("/api/library/series")
def api_create_series():
    payload = request.get_json(silent=True) or {}
    title = str(payload.get("title") or "Nueva serie").strip()
    if not title:
        return jsonify({"ok": False, "error": "missing title"}), 400

    with LIBRARY_LOCK:
        state = load_library_state()
        series = {
            "id": str(uuid.uuid4()),
            "title": title,
            "planned": bool(payload.get("planned", False)),
            "created_at": time.time(),
            "updated_at": time.time(),
            "episodes": [],
        }
        state["series"].append(series)
        save_library_state(state)
    return jsonify({"ok": True, "series": series, "state": state})


@library_bp.patch("/api/library/series/<series_id>")
def api_update_series(series_id: str):
    payload = request.get_json(silent=True) or {}
    with LIBRARY_LOCK:
        state = load_library_state()
        series = _find_series(state, series_id)
        if not series:
            return jsonify({"ok": False, "error": "not found"}), 404
        if "title" in payload:
            title = str(payload.get("title") or "").strip()
            if title:
                series["title"] = title
        if "planned" in payload:
            series["planned"] = bool(payload.get("planned"))
        series["updated_at"] = time.time()
        save_library_state(state)
    return jsonify({"ok": True, "series": series, "state": state})


@library_bp.delete("/api/library/series/<series_id>")
def api_delete_series(series_id: str):
    with LIBRARY_LOCK:
        state = load_library_state()
        before = len(state["series"])
        state["series"] = [series for series in state["series"] if str(series.get("id")) != series_id]
        if len(state["series"]) == before:
            return jsonify({"ok": False, "error": "not found"}), 404
        save_library_state(state)
    return jsonify({"ok": True, "state": state})


@library_bp.post("/api/library/series/<series_id>/episodes")
def api_add_episode(series_id: str):
    payload = request.get_json(silent=True) or {}
    title = str(payload.get("title") or "Episodio").strip()
    source_type = str(payload.get("source_type") or "").strip().lower()
    source_value = str(payload.get("source_value") or "").strip()
    if source_type not in {"file", "youtube"} or not source_value:
        return jsonify({"ok": False, "error": "invalid source"}), 400

    with LIBRARY_LOCK:
        state = load_library_state()
        series = _find_series(state, series_id)
        if not series:
            return jsonify({"ok": False, "error": "not found"}), 404
        episode = {
            "id": str(uuid.uuid4()),
            "title": title or "Episodio",
            "source_type": source_type,
            "source_value": source_value,
            "stream_url": "",
            "resolved_at": 0.0,
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        series.setdefault("episodes", []).append(episode)
        series["updated_at"] = time.time()
        save_library_state(state)
    return jsonify({"ok": True, "episode": episode, "state": state})


@library_bp.post("/api/library/add_episode")
def api_add_episode_manual():
    payload = request.get_json(silent=True) or {}
    title = str(payload.get("title") or "Episodio").strip()
    source_value = str(
        payload.get("source_value")
        or payload.get("relative_path")
        or payload.get("path")
        or payload.get("source")
        or ""
    ).strip()
    source_type = str(payload.get("source_type") or "").strip().lower()
    if not source_type:
        source_type = "youtube" if source_value.startswith(("http://", "https://")) else "file"
    if source_type not in {"file", "youtube"} or not source_value:
        return jsonify({"ok": False, "error": "invalid source"}), 400

    with LIBRARY_LOCK:
        state = load_library_state()
        try:
            series = _ensure_series(
                state,
                str(payload.get("series_id") or "").strip(),
                str(payload.get("series_title") or payload.get("series") or "").strip(),
            )
        except LookupError:
            return jsonify({"ok": False, "error": "series not found"}), 404

        episode = {
            "id": str(uuid.uuid4()),
            "title": title or "Episodio",
            "source_type": source_type,
            "source_value": source_value,
            "stream_url": "",
            "resolved_at": 0.0,
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        series.setdefault("episodes", []).append(episode)
        series["updated_at"] = time.time()
        save_library_state(state)

    return jsonify({"ok": True, "series": series, "episode": episode, "state": state})


@library_bp.post("/api/library/series/<series_id>/episodes/upload")
def api_upload_episode(series_id: str):
    title = str(request.form.get("title") or "Episodio").strip()
    upload = request.files.get("file")
    if not upload or not getattr(upload, "filename", ""):
        return jsonify({"ok": False, "error": "missing file"}), 400

    with LIBRARY_LOCK:
        state = load_library_state()
        series = _find_series(state, series_id)
        if not series:
            return jsonify({"ok": False, "error": "not found"}), 404

        try:
            relative_path = _store_uploaded_media(upload, str(series.get("title") or "Peliculas"), title or upload.filename)
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

        episode = {
            "id": str(uuid.uuid4()),
            "title": title or Path(str(upload.filename)).stem or "Episodio",
            "source_type": "file",
            "source_value": relative_path,
            "stream_url": "",
            "resolved_at": 0.0,
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        series.setdefault("episodes", []).append(episode)
        series["updated_at"] = time.time()
        save_library_state(state)

    return jsonify({"ok": True, "series": series, "episode": episode, "state": state})


@library_bp.delete("/api/library/episodes/<episode_id>")
def api_delete_episode(episode_id: str):
    with LIBRARY_LOCK:
        state = load_library_state()
        removed = False
        for series in state.get("series", []):
            episodes = list(series.get("episodes") or [])
            filtered = [episode for episode in episodes if str(episode.get("id")) != episode_id]
            if len(filtered) != len(episodes):
                series["episodes"] = filtered
                series["updated_at"] = time.time()
                removed = True
                break
        if not removed:
            return jsonify({"ok": False, "error": "not found"}), 404
        save_library_state(state)
    return jsonify({"ok": True, "state": state})


@library_bp.post("/api/library/rooms/<room_id>/select")
def api_select_room(room_id: str):
    payload = request.get_json(silent=True) or {}
    with LIBRARY_LOCK:
        state = load_library_state()
        room = state.get("rooms", {}).get(room_id)
        if not room:
            return jsonify({"ok": False, "error": "room not found"}), 404
        state["selected_room"] = room_id
        series_id = str(payload.get("series_id") or room.get("series_id") or "").strip()
        episode_id = str(payload.get("episode_id") or room.get("episode_id") or "").strip()
        if series_id:
            series = _find_series(state, series_id)
            if not series:
                return jsonify({"ok": False, "error": "series not found"}), 404
            room["series_id"] = series_id
            room["series_title"] = str(series.get("title") or "")
            if episode_id:
                _, episode = _find_episode(state, episode_id)
                if not episode:
                    return jsonify({"ok": False, "error": "episode not found"}), 404
                room["episode_id"] = episode_id
                room["episode_title"] = str(episode.get("title") or "")
            elif series.get("episodes"):
                first_episode = series["episodes"][0]
                room["episode_id"] = str(first_episode.get("id") or "")
                room["episode_title"] = str(first_episode.get("title") or "")
        room["updated_at"] = time.time()
        save_library_state(state)
    return jsonify({"ok": True, "room": room, "state": state})


@library_bp.post("/api/library/rooms/<room_id>/progress")
def api_update_progress(room_id: str):
    payload = request.get_json(silent=True) or {}
    with LIBRARY_LOCK:
        state = load_library_state()
        room = state.get("rooms", {}).get(room_id)
        if not room:
            return jsonify({"ok": False, "error": "room not found"}), 404
        room["series_id"] = str(payload.get("series_id") or room.get("series_id") or "")
        room["series_title"] = str(payload.get("series_title") or room.get("series_title") or "")
        room["episode_id"] = str(payload.get("episode_id") or room.get("episode_id") or "")
        room["episode_title"] = str(payload.get("episode_title") or room.get("episode_title") or "")
        try:
            room["current_time"] = max(0.0, float(payload.get("current_time") or 0.0))
        except Exception:
            room["current_time"] = 0.0
        try:
            room["duration"] = max(0.0, float(payload.get("duration") or room.get("duration") or 0.0))
        except Exception:
            pass
        room["updated_at"] = time.time()
        room["last_played_at"] = time.time()
        save_library_state(state)
    return jsonify({"ok": True, "room": room})


@library_bp.post("/api/library/rooms/<room_id>/clear")
def api_clear_room(room_id: str):
    with LIBRARY_LOCK:
        state = load_library_state()
        room = state.get("rooms", {}).get(room_id)
        if not room:
            return jsonify({"ok": False, "error": "room not found"}), 404
        room.update(
            {
                "series_id": "",
                "series_title": "",
                "episode_id": "",
                "episode_title": "",
                "current_time": 0.0,
                "duration": 0.0,
                "updated_at": time.time(),
            }
        )
        save_library_state(state)
    return jsonify({"ok": True, "room": room, "state": state})


@library_bp.post("/api/library/rooms/<room_id>/play")
def api_room_play(room_id: str):
    payload = request.get_json(silent=True) or {}
    series_id = str(payload.get("series_id") or "").strip()
    episode_id = str(payload.get("episode_id") or "").strip()
    resume_time = float(payload.get("resume_time") or 0.0)
    with LIBRARY_LOCK:
        state = load_library_state()
        room = state.get("rooms", {}).get(room_id)
        if not room:
            return jsonify({"ok": False, "error": "room not found"}), 404
        if not series_id:
            series_id = str(room.get("series_id") or "").strip()
        series = _find_series(state, series_id)
        if not series:
            return jsonify({"ok": False, "error": "series not found"}), 404
        if not episode_id:
            episode_id = str(room.get("episode_id") or "").strip() or str((series.get("episodes") or [{}])[0].get("id") or "")
        _, episode = _find_episode(state, episode_id)
        if not episode:
            return jsonify({"ok": False, "error": "episode not found"}), 404

        try:
            episode = _resolve_episode_stream(state, episode)
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

        room.update(
            {
                "series_id": series_id,
                "series_title": str(series.get("title") or ""),
                "episode_id": episode_id,
                "episode_title": str(episode.get("title") or ""),
                "current_time": max(0.0, resume_time),
                "updated_at": time.time(),
                "last_played_at": time.time(),
            }
        )
        state["selected_room"] = room_id
        save_library_state(state)

        return jsonify(
            {
                "ok": True,
                "room": room,
                "series": series,
                "episode": episode,
                "stream_url": url_for("personal_library.library_episode_stream", episode_id=episode_id),
                "resume_time": room["current_time"],
            }
        )


@library_bp.get("/library/stream/<episode_id>")
def library_episode_stream(episode_id: str):
    with LIBRARY_LOCK:
        state = load_library_state()
        _, episode = _find_episode(state, episode_id)
        if not episode:
            abort(404)
        try:
            episode = _resolve_episode_stream(state, episode)
            save_library_state(state)
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    if episode["source_type"] == "file":
        file_path = Path(str(episode.get("source_value") or "")).expanduser()
        if not file_path.is_absolute():
            file_path = (BASE_DIR / file_path).resolve()
        if not file_path.exists():
            abort(404)
        return send_file(file_path, mimetype="video/mp4", conditional=True)

    direct_url = str(episode.get("stream_url") or "").strip()
    if not direct_url:
        abort(404)
    return redirect(direct_url, code=302)


@library_bp.get("/library/file/<episode_id>")
def stream_local_file(episode_id: str):
    with LIBRARY_LOCK:
        state = load_library_state()
        _, episode = _find_episode(state, episode_id)
        if not episode or episode.get("source_type") != "file":
            abort(404)
        file_path = Path(str(episode.get("source_value") or "")).expanduser()
        if not file_path.is_absolute():
            file_path = (BASE_DIR / file_path).resolve()
    if not file_path.exists():
        abort(404)
    return send_file(file_path, mimetype="video/mp4", conditional=True)


def register_library_routes(app) -> None:
    app.register_blueprint(library_bp)
