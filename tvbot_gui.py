import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import uuid
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from tkinter import Text, Toplevel, filedialog, messagebox

import customtkinter as ctk
from PIL import Image

try:
    import qrcode
except Exception:
    qrcode = None

from smart_resolver import resolve_auto_smart


BASE_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
SERVER_SCRIPT = BASE_DIR / "tvbot_server.py"
MEDIA_LIBRARY_DIR = BASE_DIR / "media_library"
ENV_FILE = BASE_DIR / ".env"
ENV_EXAMPLE_FILE = BASE_DIR / ".env.example"
LOG_FILE = BASE_DIR / "tvbot.log"
UI_STATE_FILE = BASE_DIR / "tvbot_ui_state.json"
FAVORITES_FILE = BASE_DIR / "tvbot_favorites.json"
PROFILE_STORE_FILE = BASE_DIR / "tvbot_profiles.json"

COLORS = {
    # Backgrounds (neutrals, not blue)
    "bg":               "#0C0C0F",
    "bg2":              "#0C0C0F",
    "panel":            "#161618",
    "panel2":           "#1C1C1F",
    "card":             "#1A1A1E",
    # ONE accent: indigo
    "primary":          "#6366F1",
    "primary_hover":    "#4F46E5",
    "primary_dim":      "#312E81",
    "accent":           "#8B5CF6",
    "accent_hover":     "#7C3AED",
    "accent_dim":       "#4C1D95",
    # States
    "success":          "#22C55E",
    "success_hover":    "#16A34A",
    "success_dim":      "#14291E",
    "danger":           "#EF4444",
    "danger_hover":     "#DC2626",
    "danger_dim":       "#2D1515",
    "warning":          "#F59E0B",
    "warning_dim":      "#292008",
    # Typography
    "text":             "#FAFAFA",
    "text2":            "#A1A1AA",
    "muted":            "#71717A",
    "muted2":           "#52525B",
    # Borders / dividers
    "line":             "#27272A",
    "line2":            "#3F3F46",
    "border":           "#27272A",
    # Secondary interactive
    "secondary_btn":    "#27272A",
    "secondary_hover":  "#3F3F46",
    # Sidebar
    "sidebar":          "#0A0A0D",
    "sidebar_hover":    "#1A1A1E",
    "sidebar_active":   "#1A1A1E",
}


def _default_profile_store() -> dict:
    return {
        "selected_profile_id": "user-1",
        "profiles": [
            {
                "id": "user-1",
                "name": "Usuario 1",
                "emoji": "⭐",
                "accent": "primary",
                "home_section": "dashboard",
            },
            {
                "id": "user-2",
                "name": "Usuario 2",
                "emoji": "🎬",
                "accent": "accent",
                "home_section": "library",
            },
            {
                "id": "user-3",
                "name": "Invitado",
                "emoji": "🕹️",
                "accent": "success",
                "home_section": "player",
            },
        ],
    }


def _load_profile_store() -> dict:
    defaults = _default_profile_store()
    if not PROFILE_STORE_FILE.exists():
        _save_profile_store(defaults)
        return defaults
    try:
        payload = json.loads(PROFILE_STORE_FILE.read_text(encoding="utf-8"))
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    profiles = payload.get("profiles") if isinstance(payload.get("profiles"), list) else []
    normalized_profiles = []
    for index, raw in enumerate(profiles):
        if not isinstance(raw, dict):
            continue
        normalized_profiles.append(
            {
                "id": str(raw.get("id") or f"user-{index + 1}").strip() or f"user-{index + 1}",
                "name": str(raw.get("name") or f"Usuario {index + 1}").strip() or f"Usuario {index + 1}",
                "emoji": str(raw.get("emoji") or defaults["profiles"][index % len(defaults["profiles"])] ["emoji"]),
                "accent": str(raw.get("accent") or defaults["profiles"][index % len(defaults["profiles"])] ["accent"]),
                "home_section": str(raw.get("home_section") or "dashboard"),
            }
        )

    if not normalized_profiles:
        normalized_profiles = defaults["profiles"]

    selected_profile_id = str(payload.get("selected_profile_id") or normalized_profiles[0]["id"])
    if not any(profile["id"] == selected_profile_id for profile in normalized_profiles):
        selected_profile_id = normalized_profiles[0]["id"]

    store = {"selected_profile_id": selected_profile_id, "profiles": normalized_profiles}
    _save_profile_store(store)
    return store


def _save_profile_store(store: dict) -> None:
    try:
        PROFILE_STORE_FILE.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass



class StartupScreen(ctk.CTk):
    def __init__(self, on_success):
        super().__init__()
        self.title("TV Bot Studio - Iniciando...")
        self.geometry("920x720")
        self.minsize(860, 680)
        self.configure(fg_color=COLORS["bg"])
        self.resizable(False, False)
        self.status_vars = {}
        self.status_labels = {}
        self.on_success = on_success
        self.profile_store = _load_profile_store()
        self.selected_profile_id = self.profile_store.get("selected_profile_id") or "user-1"
        self.selected_profile_var = ctk.StringVar(value=self.selected_profile_id)
        self.selected_profile_name_var = ctk.StringVar(value=self._selected_profile().get("name", "Usuario 1"))
        self.start_server_var = ctk.StringVar(value="1")
        self.server_hint_var = ctk.StringVar(value="")
        self.intro_var = ctk.StringVar(value="Hola")
        self.launch_ready = False
        self.profile_cards = {}
        self._build_ui()
        self._animate_intro()
        threading.Thread(target=self._run_checks, daemon=True).start()

    def _selected_profile(self) -> dict:
        for profile in self.profile_store.get("profiles", []):
            if str(profile.get("id")) == str(self.selected_profile_id):
                return profile
        profiles = self.profile_store.get("profiles", [])
        return profiles[0] if profiles else {"id": "user-1", "name": "Usuario 1", "emoji": "⭐"}

    def _animate_intro(self):
        message = "Hola, vamos a encender y ajustar tu usuario"

        def step(index: int = 0):
            self.intro_var.set(message[:index])
            if index <= len(message):
                self.after(28, lambda: step(index + 1))

        step(1)

    def _build_ui(self):
        outer = ctk.CTkFrame(self, fg_color=COLORS["bg"])
        outer.pack(fill="both", expand=True, padx=26, pady=20)

        header = ctk.CTkFrame(outer, fg_color=COLORS["panel"], corner_radius=24)
        header.pack(fill="x", pady=(0, 14))
        header.grid_columnconfigure((0, 1), weight=1)

        left = ctk.CTkFrame(header, fg_color=COLORS["panel"])
        left.grid(row=0, column=0, sticky="nsew", padx=22, pady=18)
        ctk.CTkLabel(left, text="📺", font=("Segoe UI", 40)).pack(anchor="w")
        ctk.CTkLabel(left, textvariable=self.intro_var, font=("Segoe UI", 24, "bold"), text_color=COLORS["text"], wraplength=360, justify="left").pack(anchor="w", pady=(8, 4))
        ctk.CTkLabel(left, text="Elige un usuario, enciende el servidor y entra directo al panel que quieres ajustar.", font=("Segoe UI", 12), text_color=COLORS["text2"], wraplength=360, justify="left").pack(anchor="w")
        self.server_hint_label = ctk.CTkLabel(left, textvariable=self.server_hint_var, font=("Segoe UI", 12, "bold"), text_color=COLORS["warning"], anchor="w")
        self.server_hint_label.pack(anchor="w", pady=(12, 0))

        right = ctk.CTkFrame(header, fg_color=COLORS["panel"], corner_radius=20)
        right.grid(row=0, column=1, sticky="nsew", padx=(0, 22), pady=18)
        right.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(right, text="Usuario elegido", font=("Segoe UI", 14, "bold"), text_color=COLORS["muted"]).pack(anchor="w", padx=16, pady=(16, 6))
        ctk.CTkLabel(right, textvariable=self.selected_profile_name_var, height=38, text_color=COLORS["text"], font=("Segoe UI", 18, "bold"), anchor="w").pack(fill="x", padx=16)
        ctk.CTkLabel(right, text="No se edita aquí. Solo eliges el perfil y entras.", font=("Segoe UI", 11), text_color=COLORS["text2"]).pack(anchor="w", padx=16, pady=(6, 10))

        auto_row = ctk.CTkFrame(right, fg_color=COLORS["panel"])
        auto_row.pack(fill="x", padx=16, pady=(0, 10))
        ctk.CTkCheckBox(auto_row, text="Encender servidor al entrar", variable=self.start_server_var, onvalue="1", offvalue="0", font=("Segoe UI", 12)).pack(side="left")
        self.enter_btn = ctk.CTkButton(auto_row, text="Entrar al panel", height=40, corner_radius=12, fg_color=COLORS["primary"], hover_color=COLORS["primary_hover"], command=self._launch_selected_profile)
        self.enter_btn.pack(side="right")

        card = ctk.CTkFrame(outer, fg_color=COLORS["panel"], corner_radius=20)
        card.pack(fill="both", expand=True, pady=(0, 14))
        card.grid_columnconfigure(0, weight=1)

        checks = ["Base de datos", "IP libre", "Puerto libre", "Conexión backend"]
        icons = ["🗄️", "🌐", "🔌", "🔗"]
        for i, (label, icon) in enumerate(zip(checks, icons)):
            var = ctk.StringVar(value="Verificando...")
            self.status_vars[label] = var

            row = ctk.CTkFrame(card, fg_color=COLORS["panel"])
            row.pack(fill="x", padx=18, pady=(10 if i == 0 else 6, 0))

            ctk.CTkLabel(
                row,
                text=icon,
                font=("Segoe UI", 15),
                width=28,
                anchor="w",
            ).pack(side="left")
            ctk.CTkLabel(
                row,
                text=label,
                font=("Segoe UI", 14),
                text_color=COLORS["text2"],
                width=170,
                anchor="w",
            ).pack(side="left", padx=(4, 0))
            lbl = ctk.CTkLabel(
                row,
                textvariable=var,
                font=("Segoe UI", 13, "bold"),
                text_color=COLORS["muted"],
                anchor="w",
            )
            lbl.pack(side="left", padx=(8, 0))
            self.status_labels[label] = lbl

        # Separador
        sep = ctk.CTkFrame(card, fg_color=COLORS["line"], height=1, corner_radius=0)
        sep.pack(fill="x", padx=18, pady=(16, 10))

        self.profile_picker = ctk.CTkFrame(card, fg_color=COLORS["panel"])
        self.profile_picker.pack(fill="x", padx=18, pady=(0, 12))
        ctk.CTkLabel(self.profile_picker, text="¿Qué usuario quieres ajustar?", font=("Segoe UI", 15, "bold"), text_color=COLORS["text"]).pack(anchor="w", pady=(8, 8))
        self.profile_grid = ctk.CTkFrame(self.profile_picker, fg_color=COLORS["panel"])
        self.profile_grid.pack(fill="x")
        self._render_profile_cards()

        self.fix_btn = ctk.CTkButton(
            card,
            text="⚡  Intentar arreglar automáticamente",
            command=self._fix_issues,
            height=40,
            corner_radius=10,
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            text_color=COLORS["text"],
            font=("Segoe UI", 13, "bold"),
        )
        self.fix_btn.pack(fill="x", padx=18, pady=(0, 16))
        self.fix_btn.configure(state="disabled")

    def _render_profile_cards(self):
        for child in self.profile_grid.winfo_children():
            child.destroy()
        profiles = self.profile_store.get("profiles", [])
        for index, profile in enumerate(profiles):
            active = str(profile.get("id")) == str(self.selected_profile_id)
            card = ctk.CTkFrame(
                self.profile_grid,
                fg_color=COLORS["card"] if not active else COLORS["primary_dim"],
                corner_radius=16,
                border_width=2 if active else 1,
                border_color=COLORS["primary"] if active else COLORS["line"],
            )
            card.grid(row=index // 3, column=index % 3, sticky="nsew", padx=8, pady=8)
            card.grid_columnconfigure(0, weight=1)
            self.profile_grid.grid_columnconfigure(index % 3, weight=1)

            btn = ctk.CTkButton(
                card,
                text=f"{profile.get('emoji', '👤')}  {profile.get('name', 'Usuario')}",
                fg_color="transparent",
                hover_color=COLORS["sidebar_hover"],
                text_color=COLORS["text"],
                corner_radius=14,
                height=42,
                anchor="w",
                font=("Segoe UI", 13, "bold"),
                command=lambda p=profile: self._select_profile(p),
            )
            btn.pack(fill="x", padx=12, pady=(12, 8))
            ctk.CTkLabel(card, text=f"Se abrirá {profile.get('home_section', 'dashboard')} como base.", text_color=COLORS["text2"], font=("Segoe UI", 11), wraplength=180, justify="left").pack(anchor="w", padx=12, pady=(0, 12))
            self.profile_cards[str(profile.get("id"))] = card

    def _select_profile(self, profile: dict) -> None:
        self.selected_profile_id = str(profile.get("id") or "user-1")
        self.selected_profile_name_var.set(str(profile.get("name") or "Usuario"))
        self.selected_profile_var.set(self.selected_profile_id)
        self.profile_store["selected_profile_id"] = self.selected_profile_id
        self.server_hint_var.set(f"Usuario listo: {self.selected_profile_name_var.get()}")
        self._render_profile_cards()

    def _launch_selected_profile(self) -> None:
        profile = self._selected_profile()
        self.profile_store["selected_profile_id"] = self.selected_profile_id
        _save_profile_store(self.profile_store)
        self.on_success(profile, self.start_server_var.get() == "1")


    def _run_checks(self):
        def _set_ok(key, msg="OK"):
            self.status_vars[key].set(f"✓ {msg}")
            if key in self.status_labels:
                self.status_labels[key].configure(text_color=COLORS["success"])

        def _set_error(key, msg):
            self.status_vars[key].set(f"✕ {msg}")
            if key in self.status_labels:
                self.status_labels[key].configure(text_color=COLORS["danger"])

        def _set_warning(key, msg):
            self.status_vars[key].set(f"⚠ {msg}")
            if key in self.status_labels:
                self.status_labels[key].configure(text_color=COLORS["warning"])

        # 1. Base de datos
        db_path = BASE_DIR / "tvbot_history.json"
        if db_path.exists():
            _set_ok("Base de datos")
        else:
            try:
                with open(db_path, "w", encoding="utf-8") as f:
                    json.dump([], f)
                _set_ok("Base de datos", "Creada")
            except Exception as e:
                _set_error("Base de datos", str(e))

        # 2. IP libre (127.0.0.1)
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(1)
            s.bind(("127.0.0.1", 0))
            s.close()
            _set_ok("IP libre")
        except Exception as e:
            _set_error("IP libre", str(e))

        # 3. Puerto libre
        port = 8081
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(1)
            s.bind(("127.0.0.1", port))
            s.close()
            _set_ok("Puerto libre")
        except Exception as e:
            _set_error("Puerto libre", str(e))

        # 4. Conexión backend (no debe estar corriendo aún)
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=2) as res:
                if res.status == 200:
                    _set_warning("Conexión backend", "Servidor ya está activo")
        except Exception:
            _set_ok("Conexión backend")

        # Habilitar botón si hay errores
        if any("✕" in v.get() or "⚠" in v.get() for v in self.status_vars.values()):
            self.fix_btn.configure(state="normal")
        else:
            self.server_hint_var.set("Todo listo. Elige un usuario y entra.")

    def _fix_issues(self):
        # Intentar arreglar problemas comunes
        # Puerto ocupado: matar proceso
        port = 8081
        fixed = False
        if "✕" in self.status_vars["Puerto libre"].get() or "⚠" in self.status_vars["Conexión backend"].get():
            # Intentar matar proceso en puerto
            try:
                if os.name == "nt":
                    out = subprocess.check_output(f'netstat -ano | findstr :{port}', shell=True, text=True)
                    for line in out.splitlines():
                        parts = line.split()
                        if len(parts) >= 5 and parts[1].endswith(f':{port}'):
                            pid = int(parts[-1])
                            subprocess.run(["taskkill", "/PID", str(pid), "/F"], check=False)
                            fixed = True
                else:
                    out = subprocess.check_output(["lsof", "-i", f":{port}"])
                    for line in out.decode().splitlines()[1:]:
                        parts = line.split()
                        if len(parts) >= 2:
                            pid = int(parts[1])
                            os.kill(pid, 9)
                            fixed = True
            except Exception:
                pass
        # Reintentar chequeos
        self.fix_btn.configure(state="disabled")
        self._run_checks()

    def _launch_main(self):
        self.destroy()
        self.on_success(self._selected_profile(), self.auto_start_var.get() == "1")

def run_with_startup():
    def launch(profile: dict, auto_start_server: bool):
        app = TvBotStudioApp(profile=profile, auto_start_server=auto_start_server)
        app.mainloop()
    splash = StartupScreen(on_success=launch)
    splash.mainloop()

class TvBotStudioApp(ctk.CTk):
    def _load_history(self):
        try:
            with open(BASE_DIR / "tvbot_history.json", "r", encoding="utf-8") as f:
                raw = json.load(f)
                if not isinstance(raw, list):
                    return []
                history = []
                for item in raw:
                    if isinstance(item, str):
                        history.append({"url": item, "label": item, "playlist_index": 0, "playlist_resume_index": 0, "updated_at": 0.0})
                    elif isinstance(item, dict):
                        history.append(item)
                return history
        except Exception:
            return []

    def _save_history(self):
        try:
            with open(BASE_DIR / "tvbot_history.json", "w", encoding="utf-8") as f:
                json.dump(self.history, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _apply_history_defaults(self) -> None:
        for item in self.history:
            if not isinstance(item, dict):
                continue
            playlist_url = str(item.get("playlist_url") or item.get("url") or "").strip()
            if not playlist_url:
                continue
            self.playlist_url_var.set(playlist_url)
            resume_index = int(item.get("playlist_resume_index") or 0)
            if not resume_index:
                playlist_index = int(item.get("playlist_index") or 0)
                resume_index = playlist_index + 1 if playlist_index else 0
            if resume_index:
                self.playlist_start_var.set(str(resume_index))
            break

    def _history_key(self, entry) -> str:
        if isinstance(entry, dict):
            return str(entry.get("url") or entry.get("label") or "").strip()
        return str(entry or "").strip()

    def _history_label(self, entry) -> str:
        if not isinstance(entry, dict):
            return str(entry or "")
        label = str(entry.get("label") or entry.get("url") or "")
        playlist_index = int(entry.get("playlist_index") or 0)
        playlist_resume_index = int(entry.get("playlist_resume_index") or 0)
        if playlist_index or playlist_resume_index:
            marker = playlist_resume_index or (playlist_index + 1)
            return f"{label} [seguir en #{marker}]"
        return label

    def _add_to_history(self, entry):
        if not entry:
            return

        if isinstance(entry, str):
            entry = {"url": entry, "label": entry}
        if not isinstance(entry, dict):
            return

        url = str(entry.get("url") or entry.get("label") or "").strip()
        if not url:
            return

        merged = {
            "url": url,
            "label": str(entry.get("label") or url).strip(),
            "playlist_index": int(entry.get("playlist_index") or 0),
            "playlist_resume_index": int(entry.get("playlist_resume_index") or 0),
            "playlist_url": str(entry.get("playlist_url") or url).strip(),
            "updated_at": float(entry.get("updated_at") or time.time()),
        }

        existing_index = None
        for idx, item in enumerate(self.history):
            if self._history_key(item) == url:
                existing_index = idx
                break

        if existing_index is not None:
            current = self.history.pop(existing_index)
            if isinstance(current, dict):
                current.update({k: v for k, v in merged.items() if v not in (None, "", 0, 0.0)})
                merged = current

        self.history.insert(0, merged)
        self.history = self.history[:100]
        self._save_history()
        self._refresh_history_box()

    def _sync_history_from_state(self, state: dict) -> None:
        playlist_url = str(state.get("playlist_url") or "").strip()
        if not playlist_url:
            return

        playlist_index = int(state.get("playlist_current_index") or 0)
        playlist_resume_index = int(state.get("playlist_resume_index") or 0)
        if playlist_index <= 0 and playlist_resume_index <= 0:
            return

        title = str(state.get("playlist_last_title") or state.get("status_message") or playlist_url).strip()
        self._add_to_history(
            {
                "url": playlist_url,
                "label": title,
                "playlist_index": playlist_index,
                "playlist_resume_index": playlist_resume_index,
                "playlist_url": playlist_url,
                "updated_at": float(state.get("playlist_last_updated_at") or time.time()),
            }
        )

    def _remove_selected_history(self):
        self.history = [h for i, h in enumerate(self.history) if i not in self._history_selected]
        self._save_history()
        self._refresh_history_box()
        self._history_selected.clear()

    def _refresh_history_box(self):
        if not hasattr(self, "history_box"): return
        self.history_box.configure(state="normal")
        self.history_box.delete("1.0", "end")
        # Apply search filter
        query = ""
        if hasattr(self, "_history_search_var"):
            query = self._history_search_var.get().strip().lower()
        for idx, item in enumerate(self.history):
            label = self._history_label(item)
            if query and query not in label.lower():
                continue
            mark = "[X] " if idx in self._history_selected else "[ ] "
            self.history_box.insert("end", f"{mark}{label}\n")
        self.history_box.configure(state="disabled")

    def _on_history_click(self, event):
        idx = int(self.history_box.index(f"@{event.x},{event.y}").split(".")[0]) - 1
        if 0 <= idx < len(self.history):
            if idx in self._history_selected:
                self._history_selected.remove(idx)
            else:
                self._history_selected.add(idx)
                item = self.history[idx]
                if isinstance(item, dict):
                    self.playlist_url_var.set(str(item.get("playlist_url") or item.get("url") or ""))
                    resume_index = int(item.get("playlist_resume_index") or 0)
                    if resume_index:
                        self.playlist_start_var.set(str(resume_index))
            self._refresh_history_box()

    def _find_process_using_port(self, port: int) -> int | None:
        """Return the PID of the process using the given port, or None if not found."""
        try:
            if os.name == "nt":
                # Windows: use netstat and findstr
                cmd = f'netstat -ano | findstr :{port}'
                output = subprocess.check_output(cmd, shell=True, text=True, timeout=3)
                for line in output.splitlines():
                    parts = line.split()
                    if len(parts) >= 5 and parts[1].endswith(f':{port}'):
                        return int(parts[-1])
            else:
                # Unix: use lsof
                cmd = ["lsof", "-i", f":{port}"]
                output = subprocess.check_output(cmd, text=True, timeout=3)
                for line in output.splitlines()[1:]:
                    parts = line.split()
                    if len(parts) >= 2:
                        return int(parts[1])
        except Exception:
            pass
        return None

    def _kill_process(self, pid: int) -> None:
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], check=False, timeout=5)
            else:
                os.kill(pid, 9)
        except Exception:
            pass

    def stop_service(self) -> None:
        """Stop the backend service and clean up the process."""
        if self.server_process is not None and self.server_process.poll() is None:
            try:
                # Try to shut down gracefully via API
                self._post("/api/control/shutdown", {}, timeout=2.0)
            except Exception:
                pass
            try:
                self.server_process.terminate()
            except Exception:
                pass
            try:
                self.server_process.kill()
            except Exception:
                pass
            self.server_process = None
        # Also check for port and kill residual process if needed
        port = int(self.env_port_var.get().strip() or "8081")
        pid = self._find_process_using_port(port)
        if pid:
            self._kill_process(pid)
        self.status_service.set("Detenido")
        self._update_status_pills()

    def restart_service(self) -> None:
        self.stop_service()
        time.sleep(1.0)
        self.start_service()

    def __init__(self, profile: dict | None = None, auto_start_server: bool = True) -> None:
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")
        self.history = self._load_history()
        self._history_selected = set()
        self.profile_store = _load_profile_store()
        self.profile = profile or self._selected_profile_from_store()
        self.profile_name = str(self.profile.get("name") or "Usuario")
        self.auto_start_server = bool(auto_start_server)
        self.ui_state_file = BASE_DIR / f"tvbot_ui_state_{self._profile_slug(self.profile_name)}.json"
        self.profile_name_var = ctk.StringVar(value=self.profile_name)
        self.profile_emoji_var = ctk.StringVar(value=str(self.profile.get("emoji") or "👤"))
        self.profile_home_var = ctk.StringVar(value=str(self.profile.get("home_section") or "dashboard"))
        self.profile_status_var = ctk.StringVar(value="Servidor listo para encender")

        self.title(f"TV Bot Studio - {self.profile_name}")
        self.geometry("1320x860")
        self.minsize(1080, 700)
        self.configure(fg_color=COLORS["bg"])

        self.server_process: subprocess.Popen | None = None
        self.active_section = "dashboard"
        self.last_state: dict = {}

        self.status_service = ctk.StringVar(value="Detenido")
        self.status_mirror = ctk.StringVar(value="Detenido")
        self.status_url = ctk.StringVar(value=self._build_tv_url())
        self.status_banner = ctk.StringVar(value="")
        self.remote_url_var = ctk.StringVar(value=f"{self.status_url.get()}/remote")

        self.url_var = ctk.StringVar(value="")
        self.playlist_url_var = ctk.StringVar(value="")
        self.playlist_start_var = ctk.StringVar(value="1")
        self.quality_var = ctk.StringVar(value="auto")
        self.volume_var = ctk.IntVar(value=80)

        self.library_series_name_var = ctk.StringVar(value="Peliculas")
        self.library_title_var = ctk.StringVar(value="")
        self.library_youtube_var = ctk.StringVar(value="")
        self.library_status_var = ctk.StringVar(value="Selecciona una serie y agrega un episodio sin escribir rutas.")
        self.library_count_var = ctk.StringVar(value="0 series")
        self.library_series_options: list[dict] = []
        self.library_selected_series_id = ctk.StringVar(value="")
        self.library_detail_title_var = ctk.StringVar(value="Selecciona una serie")
        self.library_detail_meta_var = ctk.StringVar(value="Los episodios y las acciones aparecerán aquí.")
        self.library_detail_hint_var = ctk.StringVar(value="Haz clic en una card para entrar.")

        self.mirror_mode_var = ctk.StringVar(value="MJPEG")
        self.mirror_monitor_var = ctk.StringVar(value="1")
        self.mirror_fps_var = ctk.IntVar(value=15)
        self.mirror_quality_var = ctk.IntVar(value=65)
        self.mirror_health_var = ctk.StringVar(value="fps_actual: - | dropped: - | queue: - | latency: -")
        self.playwright_banner_var = ctk.StringVar(value="Playwright no instalado. El nivel 3 de extracción no está disponible.")

        self.now_var = ctk.StringVar(value="Ahora: -")
        self.next_var = ctk.StringVar(value="Siguiente: -")
        self.after_var = ctk.StringVar(value="Después: -")

        self.env_token_var = ctk.StringVar(value="")
        self.env_chat_var = ctk.StringVar(value="")
        self.env_port_var = ctk.StringVar(value="8081")
        self.env_quality_var = ctk.StringVar(value="auto")
        initial_env = self._read_env_values()
        self.first_setup_done = bool(initial_env.get("TELEGRAM_BOT_TOKEN", "").strip()) and initial_env.get("TV_FIRST_SETUP_DONE", "").strip() == "1"
        self.logs_collapsed = False
        self.env_collapsed = True

        self.state_poll_inflight = False
        self.mirror_poll_inflight = False
        self.last_queue_signature: tuple = ()
        self.drag_source_index: int | None = None

        self.service_pill_label = None
        self.mirror_pill_label = None
        self.env_visibility_btn = None
        self.env_box = None
        self.env_status_hint_var = ctk.StringVar(value="")
        self.remote_qr_image = None
        self.remote_qr_label = None
        self.remote_qr_status_var = ctk.StringVar(value="")
        self.last_remote_qr_url = ""

        # ── New feature state ───────────────────────────────
        # Queue badge (shows item count on nav button)
        self._queue_badge_var = ctk.StringVar(value="")
        self._queue_count = 0

        # Favorites
        self.favorites: list[dict] = self._load_favorites()

        # History search
        self._history_search_var = ctk.StringVar(value="")
        self._history_search_var.trace_add("write", lambda *_: self._refresh_history_box())

        # Reconnect tracking
        self._consecutive_poll_failures = 0
        self._auto_reconnect_tried = False

        # Live logs
        self._logs_live = False
        self._logs_live_job = None

        # Toast stack
        self._toast_label: ctk.CTkLabel | None = None
        self._toast_after_id = None

        self._build_layout()
        self._load_env_to_form()
        self._apply_history_defaults()
        self._ensure_env_dialog_if_needed()
        self._load_ui_state()   # restore last section/settings
        self._bind_shortcuts()  # keyboard shortcuts
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._apply_profile_context()
        if self.auto_start_server:
            self.after(600, self.start_service)

        self.after(1000, self._poll_state)
        self.after(5000, self._poll_mirror_health)

    def _selected_profile_from_store(self) -> dict:
        selected_id = str(self.profile_store.get("selected_profile_id") or "")
        for profile in self.profile_store.get("profiles", []):
            if str(profile.get("id")) == selected_id:
                return profile
        profiles = self.profile_store.get("profiles", [])
        return profiles[0] if profiles else {"id": "user-1", "name": "Usuario 1", "emoji": "⭐"}

    def _profile_slug(self, value: str) -> str:
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", str(value or "").strip()).strip("_").lower()
        return slug or "usuario"

    def _apply_profile_context(self) -> None:
        if hasattr(self, "profile_name_var"):
            self.profile_name_var.set(self.profile_name)
        if hasattr(self, "profile_emoji_var"):
            self.profile_emoji_var.set(str(self.profile.get("emoji") or "👤"))
        if hasattr(self, "profile_home_var"):
            self.profile_home_var.set(str(self.profile.get("home_section") or "dashboard"))
        if hasattr(self, "status_url"):
            self.status_url.set(self._build_tv_url())
            self.remote_url_var.set(f"{self.status_url.get()}/remote")
        self._load_profile_ui_state()
        self._sync_profile_sidebar()

    def _sync_profile_sidebar(self) -> None:
        if hasattr(self, "profile_mode_label"):
            self.profile_mode_label.configure(text=f"Base: {self.profile_home_var.get()}")
        if hasattr(self, "profile_name_label"):
            self.profile_name_label.configure(text=self.profile_name_var.get())
        if hasattr(self, "profile_status_var"):
            self.profile_status_var.set(
                "Servidor encendido" if self.status_service.get().strip().lower() == "ejecutando" else "Servidor apagado"
            )

    def _set_profile(self, profile: dict) -> None:
        self.profile = profile
        self.profile_name = str(profile.get("name") or "Usuario")
        self.ui_state_file = BASE_DIR / f"tvbot_ui_state_{self._profile_slug(self.profile_name)}.json"
        self.title(f"TV Bot Studio - {self.profile_name}")
        self.profile_name_var.set(self.profile_name)
        self.profile_emoji_var.set(str(profile.get("emoji") or "👤"))
        self.profile_home_var.set(str(profile.get("home_section") or "dashboard"))
        self.profile_store["selected_profile_id"] = str(profile.get("id") or self.profile_store.get("selected_profile_id") or "user-1")
        _save_profile_store(self.profile_store)
        self._load_profile_ui_state()
        self._sync_profile_sidebar()

    def _toggle_server_from_ui(self) -> None:
        if self.status_service.get().strip().lower() == "ejecutando":
            self.stop_service()
        else:
            self.start_service()

    def _focus_video_entry(self) -> None:
        self._show_section("dashboard")
        if hasattr(self, "dashboard_url_entry") and self.dashboard_url_entry is not None:
            try:
                self.dashboard_url_entry.focus_set()
            except Exception:
                pass

    def _clipboard_url(self) -> str:
        try:
            value = self.clipboard_get().strip()
        except Exception:
            return ""
        return value if value.startswith(("http://", "https://")) else ""

    def _resolve_send_url(self) -> str:
        for candidate in (self.url_var.get().strip(), self._clipboard_url()):
            if candidate.startswith(("http://", "https://")):
                return candidate
        return ""

    def _open_profile_switcher(self) -> None:
        dialog = Toplevel(self)
        dialog.title("Elegir usuario")
        dialog.geometry("680x460")
        dialog.configure(bg=COLORS["panel"])
        dialog.transient(self)
        dialog.grab_set()

        selected_id = ctk.StringVar(value=self.profile_store.get("selected_profile_id") or self.profile.get("id") or "user-1")
        info_var = ctk.StringVar(value="Selecciona un usuario y entra. No se editan ajustes aquí.")

        body = ctk.CTkFrame(dialog, fg_color=COLORS["panel"], corner_radius=18)
        body.pack(fill="both", expand=True, padx=18, pady=18)
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=1)

        left = ctk.CTkFrame(body, fg_color=COLORS["panel"], corner_radius=16)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10), pady=0)
        right = ctk.CTkFrame(body, fg_color=COLORS["card"], corner_radius=16)
        right.grid(row=0, column=1, sticky="nsew", padx=(10, 0), pady=0)

        ctk.CTkLabel(left, text="Usuarios", text_color=COLORS["text"], font=("Segoe UI", 18, "bold")).pack(anchor="w", padx=16, pady=(16, 10))
        list_box = ctk.CTkFrame(left, fg_color=COLORS["panel"])
        list_box.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        def pick_profile(profile_item: dict) -> None:
            selected_id.set(str(profile_item.get("id") or "user-1"))
            info_var.set(f"Listo para entrar: {profile_item.get('name', 'Usuario')}")
            for child in list_box.winfo_children():
                try:
                    child.configure(fg_color=COLORS["secondary_btn"])
                except Exception:
                    pass
            try:
                selected_button = self.profile_cards.get(str(profile_item.get("id")))
                if selected_button is not None:
                    selected_button.configure(fg_color=COLORS["primary"])
            except Exception:
                pass

        for profile_item in self.profile_store.get("profiles", []):
            active = str(profile_item.get("id")) == str(selected_id.get())
            button = ctk.CTkButton(
                list_box,
                text=f"{profile_item.get('emoji', '👤')}  {profile_item.get('name', 'Usuario')}",
                height=42,
                corner_radius=12,
                fg_color=COLORS["primary"] if active else COLORS["secondary_btn"],
                hover_color=COLORS["primary_hover"] if active else COLORS["secondary_hover"],
                text_color=COLORS["text"],
                anchor="w",
                command=lambda p=profile_item: pick_profile(p),
            )
            button.pack(fill="x", padx=4, pady=4)
            self.profile_cards[str(profile_item.get("id"))] = button

        ctk.CTkLabel(right, text="Cambiar usuario", text_color=COLORS["text"], font=("Segoe UI", 18, "bold")).pack(anchor="w", padx=16, pady=(16, 10))
        ctk.CTkLabel(right, textvariable=info_var, text_color=COLORS["text2"], font=("Segoe UI", 11), wraplength=250, justify="left").pack(anchor="w", padx=16, pady=(0, 12))
        ctk.CTkLabel(right, text="Solo se cambia el perfil activo.", text_color=COLORS["muted"], font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=16, pady=(0, 10))

        actions = ctk.CTkFrame(right, fg_color=COLORS["card"])
        actions.pack(fill="x", padx=16, pady=(10, 16))

        def apply_and_close() -> None:
            chosen = None
            for item in self.profile_store.get("profiles", []):
                if str(item.get("id")) == str(selected_id.get()):
                    chosen = item
                    break
            if chosen is None:
                chosen = self.profile_store.get("profiles", [self.profile])[0]
            self.profile_store["selected_profile_id"] = str(chosen.get("id") or selected_id.get() or "user-1")
            _save_profile_store(self.profile_store)
            self._set_profile(chosen)
            if self.status_service.get().strip().lower() != "ejecutando":
                self.start_service()
            self._show_section(str(self.profile.get("home_section") or "dashboard"))
            dialog.destroy()

        self._btn(actions, "Aplicar usuario", COLORS["primary"], apply_and_close).pack(side="left", padx=(0, 8))
        self._btn_small(actions, "Cerrar", COLORS["secondary_btn"], dialog.destroy).pack(side="left")

    def _load_profile_ui_state(self) -> None:
        try:
            if not self.ui_state_file.exists():
                return
            state = json.loads(self.ui_state_file.read_text(encoding="utf-8"))
            section = state.get("section", "dashboard")
            if section in self.sections:
                self._show_section(section)
            vol = int(state.get("volume", 80))
            self.volume_var.set(max(0, min(100, vol)))
            quality = state.get("quality", "auto")
            if quality in ("auto", "baja", "media", "alta"):
                self.quality_var.set(quality)
            mode = state.get("mirror_mode", "MJPEG")
            if mode in ("MJPEG", "HLS"):
                self.mirror_mode_var.set(mode)
            mon = str(state.get("mirror_monitor", "1"))
            if mon in ("1", "2", "3", "4"):
                self.mirror_monitor_var.set(mon)
            fps = int(state.get("mirror_fps", 15))
            self.mirror_fps_var.set(max(5, min(30, fps)))
            qual = int(state.get("mirror_quality", 65))
            self.mirror_quality_var.set(max(40, min(90, qual)))
        except Exception:
            pass

    # ---------- UI ----------
    def _build_layout(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=0)

        # ── SIDEBAR ─────────────────────────────────────────────
        self.sidebar = ctk.CTkFrame(self, width=220, fg_color=COLORS["sidebar"], corner_radius=0)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)

        # Logo area
        logo_row = ctk.CTkFrame(self.sidebar, fg_color=COLORS["sidebar"])
        logo_row.pack(fill="x", padx=20, pady=(28, 0))
        ctk.CTkLabel(logo_row, text="📺", font=("Segoe UI", 24)).pack(side="left")
        lbl_col = ctk.CTkFrame(logo_row, fg_color=COLORS["sidebar"])
        lbl_col.pack(side="left", padx=(10, 0))
        ctk.CTkLabel(
            lbl_col, text="TV Bot",
            font=("Segoe UI", 15, "bold"), text_color=COLORS["text"], anchor="w",
        ).pack(anchor="w")
        ctk.CTkLabel(
            lbl_col, text="Studio",
            font=("Segoe UI", 11), text_color=COLORS["muted"], anchor="w",
        ).pack(anchor="w")

        ctk.CTkFrame(self.sidebar, fg_color=COLORS["line"], height=1).pack(fill="x", padx=16, pady=20)

        profile_box = ctk.CTkFrame(self.sidebar, fg_color=COLORS["panel"], corner_radius=16)
        profile_box.pack(fill="x", padx=14, pady=(0, 14))
        ctk.CTkLabel(profile_box, text="Usuario activo", text_color=COLORS["muted2"], font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=14, pady=(12, 6))
        ctk.CTkLabel(profile_box, textvariable=self.profile_emoji_var, text_color=COLORS["text"], font=("Segoe UI", 22)).pack(anchor="w", padx=14)
        self.profile_name_label = ctk.CTkLabel(profile_box, textvariable=self.profile_name_var, text_color=COLORS["text"], font=("Segoe UI", 14, "bold"), anchor="w")
        self.profile_name_label.pack(fill="x", padx=14, pady=(2, 0))
        self.profile_mode_label = ctk.CTkLabel(profile_box, text=f"Base: {self.profile_home_var.get()}", text_color=COLORS["text2"], font=("Segoe UI", 11), anchor="w")
        self.profile_mode_label.pack(fill="x", padx=14, pady=(0, 10))
        self._btn_small(profile_box, "Cambiar usuario", COLORS["secondary_btn"], self._open_profile_switcher).pack(fill="x", padx=14, pady=(0, 6))
        self._btn_small(profile_box, "Servidor", COLORS["primary"], self._toggle_server_from_ui).pack(fill="x", padx=14, pady=(0, 14))
        self.profile_server_state_label = ctk.CTkLabel(profile_box, textvariable=self.profile_status_var, text_color=COLORS["success"], font=("Segoe UI", 10, "bold"), anchor="w")
        self.profile_server_state_label.pack(fill="x", padx=14, pady=(0, 12))

        # Nav label
        ctk.CTkLabel(
            self.sidebar, text="NAVEGACIÓN",
            font=("Segoe UI", 9, "bold"), text_color=COLORS["muted2"], anchor="w",
        ).pack(fill="x", padx=20, pady=(0, 8))

        self._nav_buttons = {}
        self._nav_badge_labels = {}
        nav_items = [
            ("dashboard",  "🗒",  "Dashboard",        None),
            ("mirroring",  "📹",  "Mirroring",        None),
            ("player",     "▶️",  "Reproductor",      self._queue_badge_var),
            ("library",    "📚",  "Biblioteca",       None),
            ("config",     "⚙️",  "Configuración",    None),
        ]
        for section, icon, label, badge_var in nav_items:
            self._sidebar_button(icon, label, section, badge_var)

        # Footer
        ctk.CTkLabel(
            self.sidebar, text="v2.0",
            font=("Segoe UI", 10), text_color=COLORS["muted2"], anchor="w",
        ).pack(fill="x", padx=20, pady=(0, 16), side="bottom")
        ctk.CTkFrame(self.sidebar, fg_color=COLORS["line"], height=1).pack(
            fill="x", padx=16, pady=(0, 8), side="bottom"
        )

        # ── NOTIFICATION BANNER ─────────────────────────────────
        self.banner = ctk.CTkLabel(
            self,
            textvariable=self.status_banner,
            text_color=COLORS["text"],
            fg_color=COLORS["danger"],
            corner_radius=8,
            height=36,
            font=("Segoe UI", 12, "bold"),
        )
        self.banner.grid(row=1, column=1, sticky="ew", padx=16, pady=(0, 8))
        self.banner.grid_remove()

        # ── CONTENT AREA ────────────────────────────────────────
        self.content_host = ctk.CTkFrame(self, fg_color=COLORS["bg"])
        self.content_host.grid(row=0, column=1, sticky="nsew")
        self.content_host.grid_columnconfigure(0, weight=1)
        self.content_host.grid_rowconfigure(0, weight=1)

        self.sections: dict[str, ctk.CTkFrame] = {}
        self.sections["dashboard"] = self._build_dashboard_section()
        self.sections["mirroring"] = self._build_mirroring_section()
        self.sections["player"] = self._build_player_section()
        self.sections["library"] = self._build_library_section()
        self.sections["config"] = self._build_config_section()

        for frame in self.sections.values():
            frame.grid(row=0, column=0, sticky="nsew")
            frame.grid_remove()

        self._show_section("dashboard")

    def _sidebar_button(self, icon: str, label: str, section: str,
                        badge_var: ctk.StringVar | None = None) -> None:
        row = ctk.CTkFrame(self.sidebar, fg_color=COLORS["sidebar"])
        row.pack(fill="x", padx=12, pady=2)
        btn = ctk.CTkButton(
            row,
            text=f"{icon}  {label}",
            height=40,
            corner_radius=8,
            fg_color="transparent",
            hover_color=COLORS["sidebar_hover"],
            text_color=COLORS["muted"],
            anchor="w",
            command=lambda s=section: self._show_section(s),
            font=("Segoe UI", 13),
        )
        btn.pack(side="left", fill="x", expand=True)
        if badge_var is not None:
            badge = ctk.CTkLabel(
                row,
                textvariable=badge_var,
                fg_color=COLORS["primary"],
                text_color=COLORS["text"],
                corner_radius=999,
                font=("Segoe UI", 9, "bold"),
                padx=6, pady=1,
                width=0,
            )
            badge.pack(side="right", padx=(0, 4))
            self._nav_badge_labels[section] = badge
        self._nav_buttons[section] = btn


    def _card(self, parent, title: str = "") -> ctk.CTkFrame:
        """Standard bordered card with optional title label."""
        outer = ctk.CTkFrame(
            parent,
            fg_color=COLORS["card"],
            corner_radius=10,
            border_width=1,
            border_color=COLORS["line"],
        )
        outer.pack(fill="x", pady=(0, 12))
        if title:
            ctk.CTkLabel(
                outer,
                text=title,
                font=("Segoe UI", 11, "bold"),
                text_color=COLORS["muted"],
                anchor="w",
            ).pack(fill="x", padx=16, pady=(12, 0))
            ctk.CTkFrame(outer, fg_color=COLORS["line"], height=1).pack(fill="x", padx=16, pady=(10, 0))
        return outer

    def _section_label(self, parent, text: str) -> None:
        ctk.CTkLabel(
            parent,
            text=text.upper(),
            font=("Segoe UI", 9, "bold"),
            text_color=COLORS["muted2"],
            anchor="w",
        ).pack(fill="x", pady=(20, 6))

    def _pill(self, parent, text_var: ctk.StringVar, color: str):
        return ctk.CTkLabel(
            parent,
            textvariable=text_var,
            fg_color=color,
            corner_radius=999,
            text_color=COLORS["text"],
            font=("Segoe UI", 12, "bold"),
            padx=12,
            pady=4,
        )

    def _build_dashboard_section(self) -> ctk.CTkFrame:
        frame = ctk.CTkScrollableFrame(
            self.content_host,
            fg_color=COLORS["bg"],
            scrollbar_button_color=COLORS["line"],
            scrollbar_button_hover_color=COLORS["line2"],
        )
        # Inner padding wrapper
        inner = ctk.CTkFrame(frame, fg_color=COLORS["bg"])
        inner.pack(fill="both", expand=True, padx=24, pady=16)

        # ── Page header ─────────────────────────────────────────
        hdr = ctk.CTkFrame(inner, fg_color=COLORS["bg"])
        hdr.pack(fill="x", pady=(0, 20))
        hero = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=16, border_width=1, border_color=COLORS["line"])
        hero.pack(fill="x", pady=(0, 16))
        hero.grid_columnconfigure((0, 1), weight=1)

        hero_left = ctk.CTkFrame(hero, fg_color=COLORS["card"])
        hero_left.grid(row=0, column=0, sticky="nsew", padx=16, pady=16)
        ctk.CTkLabel(hero_left, text=f"Hola, {self.profile_name}", font=("Segoe UI", 24, "bold"), text_color=COLORS["text"]).pack(anchor="w")
        ctk.CTkLabel(hero_left, text="Esta es la base local para ajustar tu usuario, encender el servidor y entrar a series, películas o programación.", font=("Segoe UI", 12), text_color=COLORS["text2"], wraplength=520, justify="left").pack(anchor="w", pady=(6, 10))
        hero_buttons = ctk.CTkFrame(hero_left, fg_color=COLORS["card"])
        hero_buttons.pack(fill="x")
        self.service_toggle_btn = self._btn(hero_buttons, "⚡ Encender servidor", COLORS["primary"], self._toggle_server_from_ui)
        self.service_toggle_btn.pack(side="left", padx=(0, 8))
        self._btn_small(hero_buttons, "🎬 Series y películas", COLORS["secondary_btn"], lambda: self._show_section("library")).pack(side="left", padx=(0, 8))
        self._btn_small(hero_buttons, "⏯ Reproducir", COLORS["secondary_btn"], lambda: self._show_section("player")).pack(side="left", padx=(0, 8))
        self._btn_small(hero_buttons, "➕ Agregar contenido", COLORS["secondary_btn"], lambda: self._show_section("library")).pack(side="left", padx=(0, 8))
        self._btn_small(hero_buttons, "👤 Cambiar usuario", COLORS["secondary_btn"], self._open_profile_switcher).pack(side="left")

        hero_right = ctk.CTkFrame(hero, fg_color=COLORS["panel"], corner_radius=16)
        hero_right.grid(row=0, column=1, sticky="nsew", padx=(0, 16), pady=16)
        ctk.CTkLabel(hero_right, text="Base actual", text_color=COLORS["muted2"], font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=16, pady=(14, 4))
        ctk.CTkLabel(hero_right, textvariable=self.profile_name_var, text_color=COLORS["text"], font=("Segoe UI", 18, "bold")).pack(anchor="w", padx=16)
        ctk.CTkLabel(hero_right, textvariable=self.profile_status_var, text_color=COLORS["text2"], font=("Segoe UI", 11), wraplength=280, justify="left").pack(anchor="w", padx=16, pady=(6, 10))

        def update_service_btn(*_):
            if self.status_service.get().strip().lower() == "ejecutando":
                self.service_toggle_btn.configure(text="■ Detener servidor", fg_color=COLORS["danger"], hover_color=COLORS["danger_hover"])
            else:
                self.service_toggle_btn.configure(text="⚡ Encender servidor", fg_color=COLORS["primary"], hover_color=COLORS["primary_hover"])
            self._sync_profile_sidebar()
        self.status_service.trace_add("write", update_service_btn)
        update_service_btn()

        # ── Estado (status bar) ──────────────────────────────────
        status_card = ctk.CTkFrame(
            inner, fg_color=COLORS["card"], corner_radius=10,
            border_width=1, border_color=COLORS["line"],
        )
        status_card.pack(fill="x", pady=(0, 16))

        status_inner = ctk.CTkFrame(status_card, fg_color=COLORS["card"])
        status_inner.pack(fill="x", padx=16, pady=12)
        status_inner.grid_columnconfigure((0, 1, 2), weight=1)

        def _mini_stat(col, icon, label, var, pill_attr):
            cell = ctk.CTkFrame(status_inner, fg_color=COLORS["card"])
            cell.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 8, 0))
            ctk.CTkLabel(cell, text=f"{icon}  {label}", font=("Segoe UI", 10, "bold"),
                         text_color=COLORS["muted"], anchor="w").pack(fill="x")
            pill = ctk.CTkLabel(
                cell, textvariable=var,
                font=("Segoe UI", 12, "bold"),
                text_color=COLORS["text2"],
                fg_color=COLORS["secondary_btn"],
                corner_radius=6, padx=8, pady=2,
            )
            pill.pack(anchor="w", pady=(4, 0))
            setattr(self, pill_attr, pill)

        _mini_stat(0, "📶", "Servicio TV", self.status_service, "service_pill_label")
        _mini_stat(1, "📹", "Mirror", self.status_mirror, "mirror_pill_label")
        _mini_stat(2, "🌐", "URL", self.status_url, "_url_pill")

        # Status card: URL row with copy + open buttons
        url_row = ctk.CTkFrame(status_card, fg_color=COLORS["card"])
        url_row.pack(fill="x", padx=16, pady=(0, 12))
        ctk.CTkLabel(url_row, text="🌐", font=("Segoe UI", 13)).pack(side="left")
        ctk.CTkLabel(
            url_row, textvariable=self.status_url,
            text_color=COLORS["primary"], font=("Segoe UI", 11),
            cursor="hand2",
        ).pack(side="left", padx=(4, 0))
        self._btn_small(url_row, "📋", COLORS["secondary_btn"], self._copy_active_url).pack(side="right", padx=(0, 4))
        self._btn_small(url_row, "🔗", COLORS["secondary_btn"], self._open_active_url_browser).pack(side="right", padx=(0, 4))

        # Subir MP4
        self.upload_progress = ctk.StringVar(value="")
        up_row = ctk.CTkFrame(status_card, fg_color=COLORS["card"])
        up_row.pack(fill="x", padx=16, pady=(0, 14))
        self._btn_small(up_row, "📂 Subir MP4", COLORS["secondary_btn"], self._on_upload_mp4).pack(side="left")
        ctk.CTkLabel(up_row, textvariable=self.upload_progress,
                     text_color=COLORS["success"], font=("Segoe UI", 11)).pack(side="left", padx=8)

        # ── Enviar URL ───────────────────────────────────────────
        self._section_label(inner, "Enviar video a la TV")
        url_card = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=10,
                                border_width=1, border_color=COLORS["line"])
        url_card.pack(fill="x", pady=(0, 16))

        url_entry = ctk.CTkEntry(
            url_card, textvariable=self.url_var,
            height=40, corner_radius=8,
            fg_color=COLORS["panel"], border_width=1, border_color=COLORS["border"],
            text_color=COLORS["text"],
            placeholder_text="Pega aquí la URL del video…",
            font=("Segoe UI", 12),
        )
        url_entry.pack(fill="x", padx=16, pady=(14, 10))
        self.dashboard_url_entry = url_entry

        url_btns = ctk.CTkFrame(url_card, fg_color=COLORS["card"])
        url_btns.pack(fill="x", padx=16, pady=(0, 14))
        url_btns.grid_columnconfigure((0, 1, 2, 3), weight=1)

        self._btn(url_btns, "🚀 Enviar", COLORS["primary"], self.send_now).grid(
            row=0, column=0, sticky="ew", padx=(0, 6))
        self._btn_small(url_btns, "✨ Auto Smart", COLORS["accent"], self.auto_smart_only).grid(
            row=0, column=1, sticky="ew", padx=(0, 6))
        self._btn_small(url_btns, "📋 Pegar y enviar", COLORS["secondary_btn"], self.send_from_clipboard).grid(
            row=0, column=2, sticky="ew", padx=(0, 6))
        self._btn_small(url_btns, "🔗 Abrir en web", COLORS["secondary_btn"], self.fallback_mirror).grid(
            row=0, column=3, sticky="ew")

        # Playwright banner (oculto por defecto)
        self.playwright_banner = ctk.CTkFrame(
            inner, fg_color=COLORS["warning_dim"], corner_radius=8,
            border_width=1, border_color=COLORS["warning"],
        )
        ctk.CTkLabel(self.playwright_banner, textvariable=self.playwright_banner_var,
                     text_color=COLORS["warning"], font=("Segoe UI", 11)).pack(
            side="left", padx=12, pady=8)
        self._btn_small(self.playwright_banner, "Instalar", COLORS["primary"],
                        self.install_playwright).pack(side="right", padx=12, pady=8)

        # ── Playlist ─────────────────────────────────────────────
        self._section_label(inner, "Importar Playlist")
        pl_card = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=10,
                               border_width=1, border_color=COLORS["line"])
        pl_card.pack(fill="x", pady=(0, 16))

        playlist_entry = ctk.CTkEntry(
            pl_card, textvariable=self.playlist_url_var,
            height=40, corner_radius=8,
            fg_color=COLORS["panel"], border_width=1, border_color=COLORS["border"],
            text_color=COLORS["text"],
            placeholder_text="URL de playlist de YouTube…",
            font=("Segoe UI", 12),
        )
        playlist_entry.pack(fill="x", padx=16, pady=(14, 8))
        self.dashboard_playlist_entry = playlist_entry

        pl_row = ctk.CTkFrame(pl_card, fg_color=COLORS["card"])
        pl_row.pack(fill="x", padx=16, pady=(0, 14))
        ctk.CTkLabel(pl_row, text="Desde:", text_color=COLORS["muted"],
                     font=("Segoe UI", 12)).pack(side="left")
        ctk.CTkEntry(pl_row, textvariable=self.playlist_start_var,
                     width=60, height=32, corner_radius=6,
                     fg_color=COLORS["panel"], border_color=COLORS["border"], border_width=1,
                     text_color=COLORS["text"]).pack(side="left", padx=8)
        self._btn(pl_row, "📥 Importar", COLORS["primary"], self.import_playlist).pack(side="left")

        # ── Historial ────────────────────────────────────────────
        self._section_label(inner, "Historial")
        hist_card = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=10,
                                 border_width=1, border_color=COLORS["line"])
        hist_card.pack(fill="x", pady=(0, 16))

        hist_hdr = ctk.CTkFrame(hist_card, fg_color=COLORS["card"])
        hist_hdr.pack(fill="x", padx=16, pady=(12, 6))
        ctk.CTkLabel(hist_hdr, text="Recientes", font=("Segoe UI", 11, "bold"),
                     text_color=COLORS["muted"]).pack(side="left")
        self._btn_small(hist_hdr, "🗑 Borrar", COLORS["secondary_btn"],
                        self._remove_selected_history).pack(side="right")

        # Search bar
        ctk.CTkEntry(
            hist_card, textvariable=self._history_search_var,
            height=32, corner_radius=6,
            fg_color=COLORS["panel"], border_width=1, border_color=COLORS["border"],
            text_color=COLORS["text"], placeholder_text="🔍 Buscar en historial…",
            font=("Segoe UI", 11),
        ).pack(fill="x", padx=16, pady=(0, 6))

        self.history_box = ctk.CTkTextbox(
            hist_card, height=100, corner_radius=8,
            fg_color=COLORS["panel"], text_color=COLORS["text2"],
            font=("Segoe UI", 11), border_color=COLORS["border"], border_width=1,
        )
        self.history_box.pack(fill="x", padx=16, pady=(0, 14))
        self.history_box.bind("<Button-1>", self._on_history_click)
        self._refresh_history_box()

        # ── Favoritos ────────────────────────────────────────────
        self._section_label(inner, "Favoritos")
        fav_card = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=10,
                                border_width=1, border_color=COLORS["line"])
        fav_card.pack(fill="x", pady=(0, 16))

        fav_hdr = ctk.CTkFrame(fav_card, fg_color=COLORS["card"])
        fav_hdr.pack(fill="x", padx=16, pady=(12, 6))
        self._fav_name_var = ctk.StringVar(value="")
        ctk.CTkEntry(
            fav_hdr, textvariable=self._fav_name_var,
            height=30, corner_radius=6, width=180,
            fg_color=COLORS["panel"], border_width=1, border_color=COLORS["border"],
            text_color=COLORS["text"], placeholder_text="Nombre (opcional)…",
            font=("Segoe UI", 11),
        ).pack(side="left", padx=(0, 6))
        self._btn_small(
            fav_hdr, "⭐ Guardar URL actual", COLORS["secondary_btn"],
            lambda: self._add_favorite(self._fav_name_var.get(), self.url_var.get()),
        ).pack(side="left")

        self._fav_list_frame = ctk.CTkFrame(fav_card, fg_color=COLORS["card"])
        self._fav_list_frame.pack(fill="x", padx=16, pady=(0, 12))
        self._refresh_favorites_ui()

        # ── Diagnóstico ──────────────────────────────────────────
        self._section_label(inner, "Diagnóstico Auto Smart")
        self.auto_diag_box = ctk.CTkTextbox(
            inner, height=120, corner_radius=8,
            fg_color=COLORS["panel"], text_color=COLORS["text2"],
            border_color=COLORS["line"], border_width=1,
            font=("Consolas", 10),
        )
        self.auto_diag_box.pack(fill="x", pady=(0, 16))
        self.auto_diag_box.insert("1.0", "Diagnóstico pendiente.\n")
        self.auto_diag_box.configure(state="disabled")

        # ── Control móvil / QR ───────────────────────────────────
        self._section_label(inner, "Control Móvil")
        qr_card = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=10,
                               border_width=1, border_color=COLORS["line"])
        qr_card.pack(fill="x", pady=(0, 16))

        qr_inner = ctk.CTkFrame(qr_card, fg_color=COLORS["card"])
        qr_inner.pack(fill="x", padx=16, pady=16)

        qr_left = ctk.CTkFrame(qr_inner, fg_color=COLORS["card"])
        qr_left.pack(side="left", fill="both", expand=True)

        ctk.CTkLabel(qr_left, text="📱 Control remoto",
                     font=("Segoe UI", 13, "bold"), text_color=COLORS["text"], anchor="w").pack(anchor="w")
        ctk.CTkLabel(qr_left, text="Abre en tu teléfono:",
                     font=("Segoe UI", 11), text_color=COLORS["muted"], anchor="w").pack(anchor="w", pady=(4, 2))
        ctk.CTkLabel(qr_left, textvariable=self.remote_url_var,
                     font=("Segoe UI", 11), text_color=COLORS["primary"],
                     wraplength=500, justify="left", anchor="w").pack(anchor="w")
        ctk.CTkLabel(qr_left, textvariable=self.remote_qr_status_var,
                     font=("Segoe UI", 10), text_color=COLORS["success"], anchor="w").pack(anchor="w", pady=(4, 0))

        self.remote_qr_label = ctk.CTkLabel(qr_inner, text="")
        self.remote_qr_label.pack(side="right")

        self._refresh_remote_qr()

        return frame

    def _on_upload_mp4(self):
        file_path = filedialog.askopenfilename(filetypes=[("MP4 files", "*.mp4")])
        if not file_path:
            return
        threading.Thread(target=self._upload_mp4_worker, args=(file_path,), daemon=True).start()

    def _upload_mp4_worker(self, file_path):
        import requests
        self.upload_progress.set("Subiendo...")
        url = "http://127.0.0.1:8081/api/upload_mp4"
        try:
            with open(file_path, "rb") as f:
                files = {"file": (os.path.basename(file_path), f, "video/mp4")}
                response = requests.post(url, files=files, timeout=120)
            if response.status_code == 200 and response.json().get("ok"):
                self.upload_progress.set("¡Listo! Agregado a la cola.")
                self._show_banner("MP4 subido y en cola", error=False)
            else:
                err = response.json().get("error", "Error")
                self.upload_progress.set(f"Error: {err}")
                self._show_banner(f"Error al subir MP4: {err}")
        except Exception as exc:
            self.upload_progress.set(f"Error: {exc}")
            self._show_banner(f"Error al subir MP4: {exc}")
        # Limpiar mensaje después de unos segundos
        self.after(6000, lambda: self.upload_progress.set(""))

    def _status_card(self, parent, title: str, value_var: ctk.StringVar, accent: str, is_status: bool = True) -> tuple[ctk.CTkFrame, ctk.CTkLabel | None]:
        card = ctk.CTkFrame(
            parent, fg_color=COLORS["card"], corner_radius=10,
            border_width=1, border_color=COLORS["line"],
        )
        ctk.CTkLabel(
            card, text=title,
            text_color=COLORS["muted"],
            font=("Segoe UI", 10, "bold"), anchor="w",
        ).pack(fill="x", padx=12, pady=(12, 4))
        if is_status:
            label = ctk.CTkLabel(
                card, textvariable=value_var,
                text_color=COLORS["text"],
                fg_color=COLORS["secondary_btn"],
                corner_radius=6,
                font=("Segoe UI", 12, "bold"),
                padx=10, pady=3,
            )
            label.pack(anchor="w", padx=12, pady=(0, 12))
            return card, label

        ctk.CTkLabel(
            card, textvariable=value_var,
            text_color=COLORS["primary"],
            font=("Segoe UI", 11),
            wraplength=260, justify="left", anchor="w",
        ).pack(fill="x", padx=12, pady=(0, 12))
        return card, None

    def _build_mirroring_section(self) -> ctk.CTkFrame:
        frame = ctk.CTkScrollableFrame(
            self.content_host, fg_color=COLORS["bg"],
            scrollbar_button_color=COLORS["line"],
            scrollbar_button_hover_color=COLORS["line2"],
        )
        inner = ctk.CTkFrame(frame, fg_color=COLORS["bg"])
        inner.pack(fill="both", expand=True, padx=24, pady=16)

        # Page header
        ctk.CTkLabel(inner, text="Mirroring", font=("Segoe UI", 20, "bold"),
                     text_color=COLORS["text"]).pack(anchor="w", pady=(0, 20))

        # ── Control ──────────────────────────────────────────────
        self._section_label(inner, "Control")
        control = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=10,
                               border_width=1, border_color=COLORS["line"])
        control.pack(fill="x", pady=(0, 16))

        btn_row = ctk.CTkFrame(control, fg_color=COLORS["card"])
        btn_row.pack(fill="x", padx=16, pady=(16, 12))
        self._btn(btn_row, "▶ Iniciar mirror", COLORS["success"], self.start_mirror).pack(side="left", padx=(0, 8))
        self._btn(btn_row, "■ Detener mirror", COLORS["danger"], self.stop_mirror).pack(side="left")

        ctk.CTkFrame(control, fg_color=COLORS["line"], height=1).pack(fill="x", padx=16)

        settings = ctk.CTkFrame(control, fg_color=COLORS["card"])
        settings.pack(fill="x", padx=16, pady=(8, 16))
        settings.grid_columnconfigure(2, weight=1)

        ctk.CTkLabel(settings, text="Modo", text_color=COLORS["muted"],
                     font=("Segoe UI", 12), width=80, anchor="w").grid(row=0, column=0, sticky="w", pady=6)
        ctk.CTkOptionMenu(
            settings, values=["MJPEG", "HLS"],
            variable=self.mirror_mode_var, height=32,
            fg_color=COLORS["secondary_btn"], button_color=COLORS["line2"],
            button_hover_color=COLORS["primary"], text_color=COLORS["text"],
            font=("Segoe UI", 12),
        ).grid(row=0, column=1, sticky="w", pady=6, padx=(0, 16))

        ctk.CTkLabel(settings, text="Monitor", text_color=COLORS["muted"],
                     font=("Segoe UI", 12), width=80, anchor="w").grid(row=1, column=0, sticky="w", pady=6)
        ctk.CTkOptionMenu(
            settings, values=["1", "2", "3", "4"],
            variable=self.mirror_monitor_var, height=32,
            fg_color=COLORS["secondary_btn"], button_color=COLORS["line2"],
            button_hover_color=COLORS["primary"], text_color=COLORS["text"],
            font=("Segoe UI", 12),
        ).grid(row=1, column=1, sticky="w", pady=6, padx=(0, 16))

        self.mirror_fps_display = ctk.StringVar(value=str(self.mirror_fps_var.get()))
        ctk.CTkLabel(settings, text="FPS", text_color=COLORS["muted"],
                     font=("Segoe UI", 12), width=80, anchor="w").grid(row=2, column=0, sticky="w", pady=6)
        fps_slider = ctk.CTkSlider(
            settings, from_=5, to=30, variable=self.mirror_fps_var,
            height=16, progress_color=COLORS["primary"], button_color=COLORS["primary"],
        )
        fps_slider.grid(row=2, column=2, sticky="ew", pady=6)
        ctk.CTkLabel(settings, textvariable=self.mirror_fps_display,
                     text_color=COLORS["text"], font=("Segoe UI", 11), width=30).grid(row=2, column=3, padx=(8, 0))
        def _on_fps(v): self.mirror_fps_display.set(str(int(float(v))))
        fps_slider.configure(command=_on_fps)

        self.mirror_quality_display = ctk.StringVar(value=str(self.mirror_quality_var.get()))
        ctk.CTkLabel(settings, text="Calidad", text_color=COLORS["muted"],
                     font=("Segoe UI", 12), width=80, anchor="w").grid(row=3, column=0, sticky="w", pady=6)
        q_slider = ctk.CTkSlider(
            settings, from_=40, to=90, variable=self.mirror_quality_var,
            height=16, progress_color=COLORS["accent"], button_color=COLORS["accent"],
        )
        q_slider.grid(row=3, column=2, sticky="ew", pady=6)
        ctk.CTkLabel(settings, textvariable=self.mirror_quality_display,
                     text_color=COLORS["text"], font=("Segoe UI", 11), width=30).grid(row=3, column=3, padx=(8, 0))
        def _on_quality(v): self.mirror_quality_display.set(str(int(float(v))))
        q_slider.configure(command=_on_quality)

        # ── Métricas ─────────────────────────────────────────────
        self._section_label(inner, "Métricas en vivo")
        metrics_outer = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=10,
                                     border_width=1, border_color=COLORS["line"])
        metrics_outer.pack(fill="x")

        metrics_chips = ctk.CTkFrame(metrics_outer, fg_color=COLORS["card"])
        metrics_chips.pack(fill="x", padx=16, pady=14)

        self.mirror_fps_chip_var = ctk.StringVar(value="-")
        self.mirror_dropped_chip_var = ctk.StringVar(value="-")
        self.mirror_queue_chip_var = ctk.StringVar(value="-")
        self.mirror_latency_chip_var = ctk.StringVar(value="-")

        for i, (label, var, color) in enumerate([
            ("FPS actual", self.mirror_fps_chip_var, COLORS["success"]),
            ("Dropped", self.mirror_dropped_chip_var, COLORS["warning"]),
            ("Queue", self.mirror_queue_chip_var, COLORS["primary"]),
            ("Latencia ms", self.mirror_latency_chip_var, COLORS["accent"]),
        ]):
            chip = ctk.CTkFrame(
                metrics_chips,
                fg_color=COLORS["panel"],
                corner_radius=8,
                border_width=1,
                border_color=COLORS["line"],
            )
            chip.pack(side="left", padx=(0 if i == 0 else 8, 0), fill="x", expand=True)
            ctk.CTkLabel(chip, text=label, text_color=COLORS["muted2"],
                         font=("Segoe UI", 9, "bold")).pack(pady=(10, 2))
            ctk.CTkLabel(chip, textvariable=var, text_color=color,
                         font=("Segoe UI", 18, "bold")).pack(pady=(0, 10))

        return frame

    def _build_player_section(self) -> ctk.CTkFrame:
        frame = ctk.CTkScrollableFrame(
            self.content_host, fg_color=COLORS["bg"],
            scrollbar_button_color=COLORS["line"],
            scrollbar_button_hover_color=COLORS["line2"],
        )
        inner = ctk.CTkFrame(frame, fg_color=COLORS["bg"])
        inner.pack(fill="both", expand=True, padx=24, pady=16)

        ctk.CTkLabel(inner, text="Reproductor", font=("Segoe UI", 20, "bold"),
                     text_color=COLORS["text"]).pack(anchor="w", pady=(0, 20))

        # ── Reproduciendo ahora ───────────────────────────────
        self._section_label(inner, "Reproduciendo ahora")
        now = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=10,
                           border_width=1, border_color=COLORS["line"])
        now.pack(fill="x", pady=(0, 16))

        now_inner = ctk.CTkFrame(now, fg_color=COLORS["card"])
        now_inner.pack(fill="x", padx=16, pady=14)

        ctk.CTkLabel(now_inner, text="🎵", font=("Segoe UI", 20)).pack(side="left", padx=(0, 12))

        info_col = ctk.CTkFrame(now_inner, fg_color=COLORS["card"])
        info_col.pack(side="left", fill="both", expand=True)
        ctk.CTkLabel(info_col, textvariable=self.now_var,
                     text_color=COLORS["text"], font=("Segoe UI", 14, "bold"), anchor="w").pack(fill="x")
        ctk.CTkLabel(info_col, textvariable=self.next_var,
                     text_color=COLORS["text2"], font=("Segoe UI", 12), anchor="w").pack(fill="x", pady=(4, 0))
        ctk.CTkLabel(info_col, textvariable=self.after_var,
                     text_color=COLORS["muted"], font=("Segoe UI", 11), anchor="w").pack(fill="x", pady=(2, 0))

        # ── Controles ───────────────────────────────────────
        self._section_label(inner, "Controles")
        controls = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=10,
                                border_width=1, border_color=COLORS["line"])
        controls.pack(fill="x", pady=(0, 16))

        row1 = ctk.CTkFrame(controls, fg_color=COLORS["card"])
        row1.pack(fill="x", padx=16, pady=16)
        self._btn(row1, "▶ Play", COLORS["success"],
                  lambda: self._post("/api/control/play", {})).pack(side="left", padx=(0, 6))
        self._btn_small(row1, "⏸ Pausa", COLORS["secondary_btn"],
                        lambda: self._post("/api/control/pause", {})).pack(side="left", padx=(0, 6))
        self._btn_small(row1, "⏭ Siguiente", COLORS["secondary_btn"],
                        lambda: self._post("/api/control/next", {})).pack(side="left", padx=(0, 12))
        self._btn_small(row1, "🗑 Limpiar cola", COLORS["danger"],
                        self._confirm_clear_queue).pack(side="left")   # ← now asks confirmation

        ctk.CTkFrame(controls, fg_color=COLORS["line"], height=1).pack(fill="x", padx=16)

        row2 = ctk.CTkFrame(controls, fg_color=COLORS["card"])
        row2.pack(fill="x", padx=16, pady=14)
        ctk.CTkLabel(row2, text="🔊", font=("Segoe UI", 14)).pack(side="left", padx=(0, 4))
        ctk.CTkLabel(row2, text="Volumen", text_color=COLORS["muted"],
                     font=("Segoe UI", 12)).pack(side="left")
        ctk.CTkSlider(
            row2, from_=0, to=100, variable=self.volume_var,
            height=16, progress_color=COLORS["primary"], button_color=COLORS["primary"],
        ).pack(side="left", fill="x", expand=True, padx=8)
        self._btn_small(row2, "Aplicar", COLORS["primary"], self.apply_volume).pack(side="left", padx=(0, 16))

        ctk.CTkLabel(row2, text="Calidad", text_color=COLORS["muted"],
                     font=("Segoe UI", 12)).pack(side="left", padx=(0, 6))
        ctk.CTkOptionMenu(
            row2, values=["auto", "baja", "media", "alta"],
            variable=self.quality_var, height=30,
            fg_color=COLORS["secondary_btn"], button_color=COLORS["line2"],
            button_hover_color=COLORS["primary"], text_color=COLORS["text"],
            font=("Segoe UI", 11),
        ).pack(side="left")
        self._btn_small(row2, "Aplicar", COLORS["primary"], self.apply_quality).pack(side="left", padx=(6, 0))

        # ── Cola ──────────────────────────────────────────
        self._section_label(inner, "Cola de reproducción")
        queue_container = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=10,
                                       border_width=1, border_color=COLORS["line"])
        queue_container.pack(fill="both", expand=True, pady=(0, 16))

        self.queue_frame = ctk.CTkScrollableFrame(
            queue_container, fg_color=COLORS["card"],
            scrollbar_button_color=COLORS["line"],
        )
        self.queue_frame.pack(fill="both", expand=True, padx=12, pady=12)

        return frame

    def _build_library_section(self) -> ctk.CTkFrame:
        frame = ctk.CTkScrollableFrame(
            self.content_host, fg_color=COLORS["bg"],
            scrollbar_button_color=COLORS["line"],
            scrollbar_button_hover_color=COLORS["line2"],
        )
        inner = ctk.CTkFrame(frame, fg_color=COLORS["bg"])
        inner.pack(fill="both", expand=True, padx=24, pady=16)

        header = ctk.CTkFrame(inner, fg_color=COLORS["bg"])
        header.pack(fill="x", pady=(0, 16))
        ctk.CTkLabel(header, text="Biblioteca", font=("Segoe UI", 20, "bold"),
                     text_color=COLORS["text"]).pack(side="left")
        self._btn_small(header, "↻ Recargar", COLORS["secondary_btn"], self.refresh_library_catalog).pack(side="right", padx=(6, 0))
        self._btn_small(header, "🌐 Abrir web", COLORS["secondary_btn"], lambda: webbrowser.open(f"{self._build_tv_url()}/home")).pack(side="right", padx=(6, 0))

        overview = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=10, border_width=1, border_color=COLORS["line"])
        overview.pack(fill="x", pady=(0, 16))
        overview_left = ctk.CTkFrame(overview, fg_color=COLORS["card"])
        overview_left.pack(side="left", fill="both", expand=True, padx=16, pady=14)
        ctk.CTkLabel(overview_left, text="Tus cards", text_color=COLORS["muted2"], font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ctk.CTkLabel(overview_left, textvariable=self.library_count_var, text_color=COLORS["text"], font=("Segoe UI", 18, "bold")).pack(anchor="w", pady=(2, 0))
        ctk.CTkLabel(overview_left, textvariable=self.library_detail_hint_var, text_color=COLORS["text2"], font=("Segoe UI", 11), wraplength=620, justify="left").pack(anchor="w", pady=(4, 0))

        overview_right = ctk.CTkFrame(overview, fg_color=COLORS["panel"], corner_radius=10)
        overview_right.pack(side="right", fill="y", padx=16, pady=14)
        ctk.CTkLabel(overview_right, text="Seleccionada", text_color=COLORS["muted2"], font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=14, pady=(12, 2))
        ctk.CTkLabel(overview_right, textvariable=self.library_detail_title_var, text_color=COLORS["text"], font=("Segoe UI", 14, "bold"), wraplength=260, justify="left").pack(anchor="w", padx=14)
        ctk.CTkLabel(overview_right, textvariable=self.library_detail_meta_var, text_color=COLORS["text2"], font=("Segoe UI", 10), wraplength=260, justify="left").pack(anchor="w", padx=14, pady=(4, 12))

        self._section_label(inner, "Series y películas")
        self.library_cards_frame = ctk.CTkFrame(inner, fg_color=COLORS["bg"])
        self.library_cards_frame.pack(fill="x", pady=(0, 16))

        self._section_label(inner, "Crear serie")
        create_card = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=10,
                                   border_width=1, border_color=COLORS["line"])
        create_card.pack(fill="x", pady=(0, 16))

        create_row = ctk.CTkFrame(create_card, fg_color=COLORS["card"])
        create_row.pack(fill="x", padx=16, pady=14)
        ctk.CTkEntry(
            create_row,
            textvariable=self.library_series_name_var,
            height=40,
            corner_radius=8,
            fg_color=COLORS["panel"],
            border_width=1,
            border_color=COLORS["border"],
            text_color=COLORS["text"],
            placeholder_text="Ej. Peliculas, Serie nueva...",
            font=("Segoe UI", 12),
        ).pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._btn(create_row, "Crear card", COLORS["primary"], self._create_library_series_from_field).pack(side="left")

        self._section_label(inner, "Detalle")
        detail_card = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=10,
                                   border_width=1, border_color=COLORS["line"])
        detail_card.pack(fill="x", pady=(0, 16))
        detail_top = ctk.CTkFrame(detail_card, fg_color=COLORS["card"])
        detail_top.pack(fill="x", padx=16, pady=(14, 8))
        ctk.CTkLabel(detail_top, textvariable=self.library_detail_title_var, font=("Segoe UI", 18, "bold"), text_color=COLORS["text"], anchor="w").pack(fill="x")
        ctk.CTkLabel(detail_top, textvariable=self.library_detail_meta_var, font=("Segoe UI", 11), text_color=COLORS["text2"], anchor="w", wraplength=980, justify="left").pack(fill="x", pady=(4, 0))

        detail_actions = ctk.CTkFrame(detail_card, fg_color=COLORS["card"])
        detail_actions.pack(fill="x", padx=16, pady=(0, 8))
        self.detail_planned_btn = self._btn_small(detail_actions, "Marcar plan", COLORS["secondary_btn"], self._toggle_selected_series_planned)
        self.detail_planned_btn.pack(side="left", padx=(0, 8))
        self.detail_delete_btn = self._btn_small(detail_actions, "Borrar", COLORS["danger"], self._delete_selected_library_series)
        self.detail_delete_btn.pack(side="left", padx=(0, 8))
        self.detail_play_btn = self._btn_small(detail_actions, "Play primero", COLORS["primary"], self._play_selected_library_first)
        self.detail_play_btn.pack(side="left")

        add_frame = ctk.CTkFrame(detail_card, fg_color=COLORS["card"])
        add_frame.pack(fill="x", padx=16, pady=(8, 12))
        ctk.CTkLabel(add_frame, text="Agregar episodio / MP4 / link", text_color=COLORS["muted"], font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=(0, 8))
        ctk.CTkEntry(
            add_frame,
            textvariable=self.library_youtube_var,
            height=38,
            corner_radius=8,
            fg_color=COLORS["panel"],
            border_width=1,
            border_color=COLORS["border"],
            text_color=COLORS["text"],
            placeholder_text="Pega aquí el link de YouTube",
            font=("Segoe UI", 12),
        ).pack(fill="x", pady=(0, 10))
        ctk.CTkEntry(
            add_frame,
            textvariable=self.library_title_var,
            height=38,
            corner_radius=8,
            fg_color=COLORS["panel"],
            border_width=1,
            border_color=COLORS["border"],
            text_color=COLORS["text"],
            placeholder_text="Título del episodio o película",
            font=("Segoe UI", 12),
        ).pack(fill="x", pady=(0, 10))

        add_buttons = ctk.CTkFrame(add_frame, fg_color=COLORS["card"])
        add_buttons.pack(fill="x")
        self._btn(add_buttons, "📂 MP4 local", COLORS["primary"], self._pick_library_mp4).pack(side="left", padx=(0, 8))
        self._btn_small(add_buttons, "➕ YouTube", COLORS["secondary_btn"], self._add_library_youtube).pack(side="left", padx=(0, 8))
        self._btn_small(add_buttons, "🔄 Recargar", COLORS["secondary_btn"], self.refresh_library_catalog).pack(side="left")

        self.library_detail_hint_label = ctk.CTkLabel(detail_card, textvariable=self.library_detail_hint_var, text_color=COLORS["success"], font=("Segoe UI", 11), anchor="w")
        self.library_detail_hint_label.pack(fill="x", padx=16, pady=(0, 10))

        self.library_episode_list_frame = ctk.CTkFrame(detail_card, fg_color=COLORS["card"])
        self.library_episode_list_frame.pack(fill="x", padx=16, pady=(0, 16))

        self._section_label(inner, "Agregar episodio")
        self._section_label(inner, "Estado")
        self.library_status_label = ctk.CTkLabel(inner, textvariable=self.library_status_var,
                 text_color=COLORS["success"], font=("Segoe UI", 11), anchor="w")
        self.library_status_label.pack(fill="x", pady=(0, 8))

        self.refresh_library_catalog()
        return frame

    def _safe_library_slug(self, value: str) -> str:
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", str(value or "").strip()).strip("_").lower()
        return slug or "peliculas"

    def _selected_library_series(self) -> dict | None:
        current_id = self.library_selected_series_id.get().strip()
        for item in self.library_series_options:
            if str(item.get("id") or "").strip() == current_id:
                return item
        return self.library_series_options[0] if self.library_series_options else None

    def _select_library_series(self, series_id: str) -> None:
        self.library_selected_series_id.set(str(series_id or ""))
        self.refresh_library_catalog()

    def _render_library_cards(self) -> None:
        if not hasattr(self, "library_cards_frame"):
            return
        for child in self.library_cards_frame.winfo_children():
            child.destroy()
        if not self.library_series_options:
            empty = ctk.CTkFrame(self.library_cards_frame, fg_color=COLORS["card"], corner_radius=12, border_width=1, border_color=COLORS["line"])
            empty.pack(fill="x")
            ctk.CTkLabel(empty, text="Todavía no hay series creadas.", text_color=COLORS["text2"], font=("Segoe UI", 12)).pack(anchor="w", padx=16, pady=14)
            return
        title_counts: dict[str, int] = {}
        title_seen: dict[str, int] = {}
        for series in self.library_series_options:
            title_key = str(series.get("title") or "Serie").strip().casefold()
            title_counts[title_key] = title_counts.get(title_key, 0) + 1
        columns = 3
        for index, series in enumerate(self.library_series_options):
            row = index // columns
            col = index % columns
            self.library_cards_frame.grid_columnconfigure(col, weight=1)
            episodes = series.get("episodes") if isinstance(series.get("episodes"), list) else []
            active = str(series.get("id") or "") == self.library_selected_series_id.get().strip()
            title_key = str(series.get("title") or "Serie").strip().casefold()
            title_seen[title_key] = title_seen.get(title_key, 0) + 1
            display_title = str(series.get("title") or "Serie").strip() or "Serie"
            if title_counts.get(title_key, 0) > 1:
                display_title = f"{display_title} · #{title_seen[title_key]}"
            card = ctk.CTkFrame(
                self.library_cards_frame,
                fg_color=COLORS["primary_dim"] if active else COLORS["card"],
                corner_radius=14,
                border_width=2 if active else 1,
                border_color=COLORS["primary"] if active else COLORS["line"],
            )
            card.grid(row=row, column=col, sticky="nsew", padx=8, pady=8)
            card.bind("<Button-1>", lambda _e, sid=str(series.get("id") or ""): self._select_library_series(sid))
            badge = "Por ver" if series.get("planned") else "Biblioteca"
            ctk.CTkLabel(card, text=badge, fg_color=COLORS["success_dim"] if series.get("planned") else COLORS["secondary_btn"], text_color=COLORS["success"] if series.get("planned") else COLORS["muted"], corner_radius=999, font=("Segoe UI", 10, "bold"), padx=8, pady=2).pack(anchor="w", padx=14, pady=(14, 8))
            ctk.CTkLabel(card, text=display_title, text_color=COLORS["text"], font=("Segoe UI", 16, "bold"), anchor="w", wraplength=220, justify="left").pack(fill="x", padx=14)
            ctk.CTkLabel(card, text=f"{len(episodes)} episodio(s)", text_color=COLORS["text2"], font=("Segoe UI", 11), anchor="w").pack(fill="x", padx=14, pady=(6, 12))
            ctk.CTkLabel(card, text="Entrar para agregar o reproducir", text_color=COLORS["muted"], font=("Segoe UI", 10), anchor="w").pack(fill="x", padx=14, pady=(0, 14))

    def _render_library_detail(self) -> None:
        series = self._selected_library_series()
        if not hasattr(self, "library_episode_list_frame"):
            return
        for child in self.library_episode_list_frame.winfo_children():
            child.destroy()
        if not series:
            self.library_detail_title_var.set("Selecciona una serie")
            self.library_detail_meta_var.set("Las películas y episodios aparecerán aquí como cards.")
            self.library_detail_hint_var.set("Haz clic en una card para empezar.")
            return
        episodes = series.get("episodes") if isinstance(series.get("episodes"), list) else []
        self.library_detail_title_var.set(str(series.get("title") or "Serie"))
        self.library_detail_meta_var.set(f"{'Por ver' if series.get('planned') else 'Biblioteca'} · {len(episodes)} episodio(s)")
        self.library_detail_hint_var.set(f"Entraste a {series.get('title') or 'Serie'}. Ahora agrega MP4 o links aquí abajo.")
        if hasattr(self, "detail_planned_btn"):
            self.detail_planned_btn.configure(text="Quitar plan" if series.get("planned") else "Marcar plan")

        if not episodes:
            empty = ctk.CTkFrame(self.library_episode_list_frame, fg_color=COLORS["panel"], corner_radius=12, border_width=1, border_color=COLORS["line"])
            empty.pack(fill="x")
            ctk.CTkLabel(empty, text="Todavía no hay episodios o películas dentro de esta card.", text_color=COLORS["text2"], font=("Segoe UI", 11), wraplength=880, justify="left").pack(anchor="w", padx=14, pady=12)
            return

        for episode in episodes:
            row = ctk.CTkFrame(self.library_episode_list_frame, fg_color=COLORS["panel"], corner_radius=12, border_width=1, border_color=COLORS["line"])
            row.pack(fill="x", pady=(0, 8))
            title = str(episode.get("title") or "Episodio").strip() or "Episodio"
            source = "MP4 local" if episode.get("source_type") == "file" else "YouTube"
            ctk.CTkLabel(row, text=title, text_color=COLORS["text"], font=("Segoe UI", 13, "bold"), anchor="w").pack(anchor="w", padx=14, pady=(10, 0))
            ctk.CTkLabel(row, text=f"{source} · {str(episode.get('source_value') or '')}", text_color=COLORS["text2"], font=("Segoe UI", 10), anchor="w", wraplength=900, justify="left").pack(anchor="w", padx=14, pady=(2, 8))
            actions = ctk.CTkFrame(row, fg_color=COLORS["panel"])
            actions.pack(fill="x", padx=14, pady=(0, 10))
            self._btn_small(actions, "▶ Reproducir", COLORS["primary"], lambda s=series, e=episode: self._play_library_episode(s, e)).pack(side="left", padx=(0, 6))
            self._btn_small(actions, "🗑 Borrar", COLORS["danger"], lambda e=episode: self._delete_library_episode(e)).pack(side="left")

    def _set_library_status(self, text: str, error: bool = False) -> None:
        self.library_status_var.set(text)
        if hasattr(self, "library_status_label"):
            self.library_status_label.configure(text_color=COLORS["danger"] if error else COLORS["success"])

    def _play_library_episode(self, series: dict, episode: dict) -> None:
        room = self._selected_library_series()
        if series and episode:
            self._set_library_status(f"Preparando reproducción: {episode.get('title') or 'Episodio'}")
            try:
                webbrowser.open(f"{self._build_tv_url()}/home")
            except Exception:
                pass

    def _delete_library_episode(self, episode: dict) -> None:
        episode_id = str(episode.get("id") or "")
        if not episode_id:
            return
        try:
            self._post(f"/api/library/episodes/{episode_id}", {}, timeout=8.0)
            self.refresh_library_catalog()
            self._set_library_status("Episodio eliminado.")
        except Exception as exc:
            self._set_library_status(f"Error: {exc}", error=True)

    def _toggle_selected_series_planned(self) -> None:
        series = self._selected_library_series()
        if not series:
            return
        try:
            self._post(f"/api/library/series/{series['id']}", {"planned": not bool(series.get("planned"))}, timeout=8.0)
            self.refresh_library_catalog()
            self._set_library_status("Serie actualizada.")
        except Exception as exc:
            self._set_library_status(f"Error: {exc}", error=True)

    def _delete_selected_library_series(self) -> None:
        series = self._selected_library_series()
        if not series:
            return
        try:
            self._request(f"/api/library/series/{series['id']}", method="DELETE", timeout=8.0)
            self.library_selected_series_id.set("")
            self.refresh_library_catalog()
            self._set_library_status("Serie eliminada.")
        except Exception as exc:
            self._set_library_status(f"Error: {exc}", error=True)

    def _play_selected_library_first(self) -> None:
        """Compatibility wrapper used by the UI: play the first episode
        of the currently selected series."""
        try:
            self._play_library_first()
        except Exception:
            # Fallback: attempt to open the web home so user can play manually
            try:
                webbrowser.open(f"{self._build_tv_url()}/home")
            except Exception:
                pass

    def _play_library_first(self) -> None:
        series = self._selected_library_series()
        if not series:
            return
        episodes = series.get("episodes") if isinstance(series.get("episodes"), list) else []
        if not episodes:
            return
        self._play_library_episode(series, episodes[0])

    def _set_library_status(self, text: str, error: bool = False) -> None:
        self.library_status_var.set(text)
        if hasattr(self, "library_status_label"):
            self.library_status_label.configure(text_color=COLORS["danger"] if error else COLORS["success"])

    def refresh_library_catalog(self) -> None:
        ok, data = self._request("/api/library/state", method="GET", timeout=6.0)
        if not ok or not data.get("ok"):
            self._set_library_status("No se pudo leer la biblioteca del backend.", error=True)
            self.library_series_options = []
            self.library_count_var.set("0 series")
            self._render_library_cards()
            self._render_library_detail()
            return

        state = data.get("state") or {}
        series_list = state.get("series") if isinstance(state.get("series"), list) else []
        self.library_series_options = [item for item in series_list if isinstance(item, dict)]
        self.library_count_var.set(f"{len(self.library_series_options)} series")
        current_id = self.library_selected_series_id.get().strip()
        if current_id and not any(str(item.get("id") or "") == current_id for item in self.library_series_options):
            current_id = ""
        if not current_id and self.library_series_options:
            current_id = str(self.library_series_options[0].get("id") or "")
        self.library_selected_series_id.set(current_id)
        self._render_library_cards()
        self._render_library_detail()
        self._set_library_status("Catálogo actualizado.")

    def _create_library_series_from_field(self) -> None:
        title = self.library_series_name_var.get().strip()
        if not title:
            self._set_library_status("Escribe o selecciona un nombre de serie.", error=True)
            return
        ok, data = self._post("/api/library/series", {"title": title, "planned": False}, timeout=8.0)
        if ok and data.get("ok"):
            self._set_library_status(f"Serie '{title}' creada.")
            created = data.get("series") or {}
            if isinstance(created, dict):
                self.library_selected_series_id.set(str(created.get("id") or ""))
            self.refresh_library_catalog()
        else:
            self._set_library_status(data.get("error", "No se pudo crear la serie."), error=True)

    def _copy_mp4_to_library(self, file_path: str, series_title: str, episode_title: str) -> str:
        source = Path(file_path)
        if not source.exists():
            raise FileNotFoundError(source)
        MEDIA_LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
        series_folder = MEDIA_LIBRARY_DIR / self._safe_library_slug(series_title)
        series_folder.mkdir(parents=True, exist_ok=True)
        title_slug = self._safe_library_slug(episode_title or source.stem)
        destination = series_folder / f"{title_slug}_{uuid.uuid4().hex[:8]}{source.suffix.lower()}"
        shutil.copy2(source, destination)
        try:
            return str(destination.relative_to(BASE_DIR)).replace("\\", "/")
        except Exception:
            return str(destination).replace("\\", "/")

    def _post_library_episode(self, payload: dict) -> tuple[bool, dict]:
        return self._post("/api/library/add_episode", payload, timeout=20.0)

    def _pick_library_mp4(self) -> None:
        file_path = filedialog.askopenfilename(filetypes=[("MP4 files", "*.mp4")])
        if not file_path:
            return
        threading.Thread(target=self._pick_library_mp4_worker, args=(file_path,), daemon=True).start()

    def _pick_library_mp4_worker(self, file_path: str) -> None:
        series = self._selected_library_series()
        series_title = str(series.get("title") or self.library_series_name_var.get().strip() or "Peliculas").strip() if series else self.library_series_name_var.get().strip() or "Peliculas"
        episode_title = self.library_title_var.get().strip() or Path(file_path).stem
        self._set_library_status("Copiando archivo a media_library...")
        try:
            relative_path = self._copy_mp4_to_library(file_path, series_title, episode_title)
            ok, data = self._post_library_episode(
                {
                    "title": episode_title,
                    "series_id": str(series.get("id") or "") if series else "",
                    "series_title": series_title,
                    "source_type": "file",
                    "source_value": relative_path,
                }
            )
            if ok and data.get("ok"):
                self._set_library_status(f"MP4 agregado en {series_title}: {relative_path}")
                self.library_youtube_var.set("")
                self.refresh_library_catalog()
                return
            self._set_library_status(f"Error: {data.get('error', 'No se pudo agregar el MP4')}", error=True)
        except Exception as exc:
            self._set_library_status(f"Error: {exc}", error=True)

    def _add_library_youtube(self) -> None:
        threading.Thread(target=self._add_library_youtube_worker, daemon=True).start()

    def _add_library_youtube_worker(self) -> None:
        series = self._selected_library_series()
        series_title = str(series.get("title") or self.library_series_name_var.get().strip() or "Peliculas").strip() if series else self.library_series_name_var.get().strip() or "Peliculas"
        title = self.library_title_var.get().strip() or "Episodio YouTube"
        url = self.library_youtube_var.get().strip()
        if not url:
            self._set_library_status("Pega primero el link de YouTube.", error=True)
            return
        self._set_library_status("Enviando enlace de YouTube al backend...")
        ok, data = self._post_library_episode(
            {
                "title": title,
                "series_id": str(series.get("id") or "") if series else "",
                "series_title": series_title,
                "source_type": "youtube",
                "source_value": url,
            }
        )
        if ok and data.get("ok"):
            self._set_library_status(f"YouTube agregado en {series_title}.")
            self.library_youtube_var.set("")
            self.refresh_library_catalog()
        else:
            self._set_library_status(f"Error: {data.get('error', 'No se pudo agregar el video')}", error=True)


    # ─────────────────────────────────────────────────────────────────
    #  ADMIN / CONFIG SECTION  — rediseño premium
    # ─────────────────────────────────────────────────────────────────
    def _build_config_section(self) -> ctk.CTkFrame:
        frame = ctk.CTkScrollableFrame(
            self.content_host, fg_color=COLORS["bg"],
            scrollbar_button_color=COLORS["line"],
            scrollbar_button_hover_color=COLORS["line2"],
        )
        inner = ctk.CTkFrame(frame, fg_color=COLORS["bg"])
        inner.pack(fill="both", expand=True, padx=28, pady=20)

        # ── PAGE HERO ────────────────────────────────────────────────
        hero = ctk.CTkFrame(
            inner, fg_color=COLORS["panel"], corner_radius=20,
            border_width=1, border_color=COLORS["line2"],
        )
        hero.pack(fill="x", pady=(0, 24))
        hero.grid_columnconfigure(1, weight=1)

        accent_strip = ctk.CTkFrame(hero, fg_color=COLORS["primary"], width=5, corner_radius=0)
        accent_strip.grid(row=0, column=0, sticky="ns", pady=0)

        hero_body = ctk.CTkFrame(hero, fg_color=COLORS["panel"])
        hero_body.grid(row=0, column=1, sticky="nsew", padx=(18, 18), pady=18)
        hero_body.grid_columnconfigure(0, weight=1)

        title_row = ctk.CTkFrame(hero_body, fg_color=COLORS["panel"])
        title_row.grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(title_row, text="⚙️", font=("Segoe UI", 28)).pack(side="left")
        title_col = ctk.CTkFrame(title_row, fg_color=COLORS["panel"])
        title_col.pack(side="left", padx=(12, 0))
        ctk.CTkLabel(
            title_col, text="Panel de Administración",
            font=("Segoe UI", 22, "bold"), text_color=COLORS["text"], anchor="w",
        ).pack(anchor="w")
        ctk.CTkLabel(
            title_col,
            text="Configura tu bot, gestiona el entorno, actualiza el sistema y revisa logs en tiempo real.",
            font=("Segoe UI", 11), text_color=COLORS["text2"], anchor="w",
        ).pack(anchor="w", pady=(2, 0))

        status_row = ctk.CTkFrame(hero_body, fg_color=COLORS["panel"])
        status_row.grid(row=1, column=0, sticky="ew", pady=(14, 0))

        def _hero_pill(parent, icon, label, var, pill_attr):
            pf = ctk.CTkFrame(parent, fg_color=COLORS["card"], corner_radius=10,
                              border_width=1, border_color=COLORS["line"])
            pf.pack(side="left", padx=(0, 10))
            ctk.CTkLabel(pf, text=f"{icon} {label}", font=("Segoe UI", 9, "bold"),
                         text_color=COLORS["muted"]).pack(anchor="w", padx=12, pady=(8, 2))
            lbl = ctk.CTkLabel(pf, textvariable=var, font=("Segoe UI", 13, "bold"),
                               text_color=COLORS["text2"])
            lbl.pack(anchor="w", padx=12, pady=(0, 8))
            setattr(self, pill_attr, lbl)

        _hero_pill(status_row, "📶", "Servicio", self.status_service, "_cfg_service_pill")
        _hero_pill(status_row, "📹", "Mirror", self.status_mirror, "_cfg_mirror_pill")

        hero_btns = ctk.CTkFrame(hero_body, fg_color=COLORS["panel"])
        hero_btns.grid(row=2, column=0, sticky="w", pady=(14, 0))
        self._btn(hero_btns, "⚡ Servidor", COLORS["primary"], self._toggle_server_from_ui).pack(side="left", padx=(0, 8))
        self._btn_small(hero_btns, "🔄 Reiniciar", COLORS["accent"], self._on_restart_system).pack(side="left", padx=(0, 8))
        self._btn_small(hero_btns, "🌐 Abrir TV", COLORS["secondary_btn"],
                        lambda: webbrowser.open(self._build_tv_url())).pack(side="left")

        # ── PERFIL ───────────────────────────────────────────────────
        self._cfg_section_header(inner, "👤", "Perfil de usuario", "Usuario activo y sección de inicio")
        profile_card = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=16,
                                    border_width=1, border_color=COLORS["line"])
        profile_card.pack(fill="x", pady=(0, 20))
        profile_card.grid_columnconfigure(0, weight=1)
        profile_card.grid_columnconfigure(1, weight=0)

        prof_left = ctk.CTkFrame(profile_card, fg_color=COLORS["card"])
        prof_left.grid(row=0, column=0, sticky="nsew", padx=20, pady=18)
        avatar_row = ctk.CTkFrame(prof_left, fg_color=COLORS["card"])
        avatar_row.pack(anchor="w")
        ctk.CTkLabel(avatar_row, textvariable=self.profile_emoji_var, font=("Segoe UI", 36)).pack(side="left")
        info_col = ctk.CTkFrame(avatar_row, fg_color=COLORS["card"])
        info_col.pack(side="left", padx=(14, 0))
        ctk.CTkLabel(info_col, textvariable=self.profile_name_var,
                     font=("Segoe UI", 18, "bold"), text_color=COLORS["text"], anchor="w").pack(anchor="w")
        ctk.CTkLabel(info_col, text="Usuario activo", font=("Segoe UI", 11),
                     text_color=COLORS["muted"], anchor="w").pack(anchor="w", pady=(2, 0))
        home_row = ctk.CTkFrame(prof_left, fg_color=COLORS["card"])
        home_row.pack(anchor="w", pady=(10, 0))
        ctk.CTkLabel(home_row, text="Sección base:", font=("Segoe UI", 11),
                     text_color=COLORS["muted"]).pack(side="left")
        ctk.CTkLabel(home_row, textvariable=self.profile_home_var, font=("Segoe UI", 11, "bold"),
                     text_color=COLORS["primary"]).pack(side="left", padx=(6, 0))

        prof_right = ctk.CTkFrame(profile_card, fg_color=COLORS["panel"], corner_radius=12)
        prof_right.grid(row=0, column=1, sticky="nsew", padx=(0, 20), pady=18)
        ctk.CTkLabel(prof_right, text="Acciones rápidas", font=("Segoe UI", 10, "bold"),
                     text_color=COLORS["muted"]).pack(padx=16, pady=(14, 8), anchor="w")
        self._btn(prof_right, "👤 Cambiar usuario", COLORS["primary"],
                  self._open_profile_switcher).pack(fill="x", padx=16, pady=(0, 6))
        self._btn_small(prof_right, "🏠 Ir al dashboard", COLORS["secondary_btn"],
                        lambda: self._show_section("dashboard")).pack(fill="x", padx=16, pady=(0, 14))

        # ── VARIABLES DE ENTORNO ─────────────────────────────────────
        self._cfg_section_header(inner, "🔐", "Variables de entorno", "Token de Telegram, puerto y calidad del servidor")

        env_hint_row = ctk.CTkFrame(inner, fg_color=COLORS["bg"])
        env_hint_row.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(env_hint_row, textvariable=self.env_status_hint_var,
                     text_color=COLORS["muted"], font=("Segoe UI", 11)).pack(side="left")
        self.env_visibility_btn = self._btn_small(
            env_hint_row, "", COLORS["secondary_btn"], self.toggle_env_visibility)
        self.env_visibility_btn.pack(side="right")

        env_box = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=16,
                               border_width=1, border_color=COLORS["line"])
        env_box.pack(fill="x", pady=(0, 20))
        self.env_box = env_box

        env_header = ctk.CTkFrame(env_box, fg_color=COLORS["card"])
        env_header.pack(fill="x", padx=18, pady=(16, 10))
        ctk.CTkLabel(env_header, text="🔐  Variables de entorno (.env)",
                     text_color=COLORS["text"], font=("Segoe UI", 13, "bold")).pack(side="left")
        self.toggle_env_btn = self._btn_small(
            env_header, "▼ Mostrar", COLORS["secondary_btn"], self.toggle_env_panel)
        self.toggle_env_btn.pack(side="right")

        self.env_body = ctk.CTkFrame(env_box, fg_color=COLORS["card"])
        self.env_body.pack(fill="x", pady=(0, 8))

        self._env_row_premium(self.env_body, "🤖", "TELEGRAM_BOT_TOKEN",
                              "Token del bot de Telegram", self.env_token_var, masked=True)
        self._env_row_premium(self.env_body, "💬", "TELEGRAM_ALLOWED_CHAT_ID",
                              "ID del chat autorizado", self.env_chat_var)
        self._env_row_premium(self.env_body, "🔌", "TV_WEB_PORT",
                              "Puerto del servidor web (default: 8081)", self.env_port_var)
        self._env_row_premium(self.env_body, "🎨", "TV_QUALITY_MODE",
                              "Calidad: auto, baja, media, alta", self.env_quality_var)

        ctk.CTkFrame(self.env_body, fg_color=COLORS["line"], height=1).pack(fill="x", padx=18, pady=(14, 8))

        env_actions = ctk.CTkFrame(self.env_body, fg_color=COLORS["card"])
        env_actions.pack(fill="x", padx=18, pady=(0, 16))
        self._btn(env_actions, "💾 Guardar .env", COLORS["primary"], self.save_env).pack(side="left", padx=(0, 8))
        self._btn_small(env_actions, "⬆ Exportar", COLORS["secondary_btn"], self.export_config).pack(side="left", padx=(0, 6))
        self._btn_small(env_actions, "⬇ Importar", COLORS["secondary_btn"], self.import_config).pack(side="left")

        if self.env_collapsed:
            self.env_body.pack_forget()

        self._apply_env_visibility_policy()

        # ── SISTEMA ──────────────────────────────────────────────────
        self._cfg_section_header(inner, "🔧", "Sistema", "Actualizaciones y acciones de mantenimiento")

        sys_grid = ctk.CTkFrame(inner, fg_color=COLORS["bg"])
        sys_grid.pack(fill="x", pady=(0, 20))
        sys_grid.grid_columnconfigure((0, 1), weight=1)

        upd_card = self._cfg_action_card(
            sys_grid, "🔄", "Actualizaciones",
            "Verifica e instala actualizaciones del sistema desde el repositorio.",
            COLORS["primary_dim"], COLORS["primary"],
        )
        upd_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        upd_btns = ctk.CTkFrame(upd_card, fg_color="transparent")
        upd_btns.pack(fill="x", padx=16, pady=(0, 16))
        self._btn_small(upd_btns, "🔍 Verificar", COLORS["secondary_btn"], self.check_updates).pack(side="left", padx=(0, 6))
        self._btn(upd_btns, "⬇️ Instalar", COLORS["primary"], self.apply_updates).pack(side="left")

        srv_card = self._cfg_action_card(
            sys_grid, "⚡", "Gestión del servidor",
            "Enciende, apaga o reinicia el servidor de TV Bot desde aquí.",
            COLORS["accent_dim"], COLORS["accent"],
        )
        srv_card.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        srv_btns = ctk.CTkFrame(srv_card, fg_color="transparent")
        srv_btns.pack(fill="x", padx=16, pady=(0, 16))
        self._btn(srv_btns, "⚡ Encender/Apagar", COLORS["primary"], self._toggle_server_from_ui).pack(side="left", padx=(0, 6))
        self._btn_small(srv_btns, "🔄 Reiniciar", COLORS["accent"], self._on_restart_system).pack(side="left")

        # ── LOGS ─────────────────────────────────────────────────────
        self._cfg_section_header(inner, "📋", "Logs del sistema", "Monitorea errores y actividad en tiempo real")

        logs_card = ctk.CTkFrame(inner, fg_color=COLORS["card"], corner_radius=16,
                                 border_width=1, border_color=COLORS["line"])
        logs_card.pack(fill="both", expand=True, pady=(0, 20))

        logs_toolbar = ctk.CTkFrame(logs_card, fg_color=COLORS["panel"], corner_radius=0)
        logs_toolbar.pack(fill="x")
        logs_tb_inner = ctk.CTkFrame(logs_toolbar, fg_color=COLORS["panel"])
        logs_tb_inner.pack(fill="x", padx=18, pady=12)
        ctk.CTkLabel(logs_tb_inner, text="📋 Logs del sistema",
                     font=("Segoe UI", 13, "bold"), text_color=COLORS["text"]).pack(side="left")
        self._live_logs_btn = self._btn_small(
            logs_tb_inner, "● En vivo", COLORS["secondary_btn"], self._toggle_live_logs)
        self._live_logs_btn.pack(side="right", padx=(6, 0))
        self._btn_small(logs_tb_inner, "↻ Refrescar",
                        COLORS["secondary_btn"], self.refresh_logs).pack(side="right", padx=(6, 0))
        self.toggle_logs_btn = self._btn_small(
            logs_tb_inner, "▼ Ocultar", COLORS["secondary_btn"], self.toggle_logs_panel)
        self.toggle_logs_btn.pack(side="right", padx=(6, 0))

        legend = ctk.CTkFrame(logs_card, fg_color=COLORS["card"])
        legend.pack(fill="x", padx=18, pady=(10, 4))
        for lbl_text, lbl_color in [("● INFO", COLORS["success"]), ("● WARN", COLORS["warning"]), ("● ERROR", COLORS["danger"])]:
            ctk.CTkLabel(legend, text=lbl_text, font=("Segoe UI", 10, "bold"),
                         text_color=lbl_color).pack(side="left", padx=(0, 14))

        self.logs_body = ctk.CTkFrame(logs_card, fg_color=COLORS["card"])
        self.logs_body.pack(fill="both", expand=True, padx=18, pady=(0, 0))

        self.logs_text = Text(
            self.logs_body,
            height=20,
            bg=COLORS["bg"],
            fg=COLORS["text2"],
            insertbackground=COLORS["text"],
            relief="flat",
            font=("Consolas", 10),
            padx=12,
            pady=10,
        )
        self.logs_text.pack(fill="both", expand=True)
        self.logs_text.tag_config("INFO", foreground=COLORS["success"])
        self.logs_text.tag_config("WARNING", foreground=COLORS["warning"])
        self.logs_text.tag_config("ERROR", foreground=COLORS["danger"])

        logs_footer = ctk.CTkFrame(logs_card, fg_color=COLORS["card"])
        logs_footer.pack(fill="x", padx=18, pady=(8, 16))
        self._btn_small(logs_footer, "🔄 Refrescar logs", COLORS["secondary_btn"], self.refresh_logs).pack(side="right")
        ctk.CTkLabel(logs_footer, text="Últimas 50 líneas del archivo tvbot.log",
                     font=("Segoe UI", 10), text_color=COLORS["muted"]).pack(side="left")

        self.after(200, self.refresh_logs)
        return frame

    # ── Config section helpers ───────────────────────────────────────
    def _cfg_section_header(self, parent, icon: str, title: str, subtitle: str) -> None:
        hdr = ctk.CTkFrame(parent, fg_color=COLORS["bg"])
        hdr.pack(fill="x", pady=(6, 8))
        row = ctk.CTkFrame(hdr, fg_color=COLORS["bg"])
        row.pack(anchor="w")
        ctk.CTkLabel(row, text=icon, font=("Segoe UI", 18)).pack(side="left")
        col = ctk.CTkFrame(row, fg_color=COLORS["bg"])
        col.pack(side="left", padx=(10, 0))
        ctk.CTkLabel(col, text=title, font=("Segoe UI", 14, "bold"),
                     text_color=COLORS["text"], anchor="w").pack(anchor="w")
        ctk.CTkLabel(col, text=subtitle, font=("Segoe UI", 10),
                     text_color=COLORS["muted"], anchor="w").pack(anchor="w")
        ctk.CTkFrame(hdr, fg_color=COLORS["line"], height=1).pack(fill="x", pady=(8, 0))

    def _cfg_action_card(self, parent, icon: str, title: str, desc: str,
                         bg_dim: str, accent: str) -> ctk.CTkFrame:
        card = ctk.CTkFrame(parent, fg_color=COLORS["card"], corner_radius=16,
                            border_width=1, border_color=COLORS["line"])
        icon_frame = ctk.CTkFrame(card, fg_color=bg_dim, corner_radius=12, width=46, height=46)
        icon_frame.pack(anchor="w", padx=16, pady=(16, 8))
        icon_frame.pack_propagate(False)
        ctk.CTkLabel(icon_frame, text=icon, font=("Segoe UI", 20)).place(relx=0.5, rely=0.5, anchor="center")
        ctk.CTkLabel(card, text=title, font=("Segoe UI", 13, "bold"),
                     text_color=COLORS["text"], anchor="w").pack(anchor="w", padx=16)
        ctk.CTkLabel(card, text=desc, font=("Segoe UI", 10), text_color=COLORS["muted"],
                     wraplength=280, justify="left", anchor="w").pack(anchor="w", padx=16, pady=(4, 12))
        ctk.CTkFrame(card, fg_color=COLORS["line"], height=1).pack(fill="x", padx=16, pady=(0, 12))
        return card

    def _env_row_premium(self, parent, icon: str, key: str, hint: str,
                         var: ctk.StringVar, masked: bool = False) -> None:
        row = ctk.CTkFrame(parent, fg_color=COLORS["panel"], corner_radius=10)
        row.pack(fill="x", padx=18, pady=(0, 8))
        label_col = ctk.CTkFrame(row, fg_color=COLORS["panel"], width=260)
        label_col.pack(side="left", padx=(14, 0), pady=14)
        label_col.pack_propagate(False)
        key_row = ctk.CTkFrame(label_col, fg_color=COLORS["panel"])
        key_row.pack(anchor="w")
        ctk.CTkLabel(key_row, text=icon, font=("Segoe UI", 13)).pack(side="left")
        ctk.CTkLabel(key_row, text=f"  {key}", font=("Segoe UI", 11, "bold"),
                     text_color=COLORS["text"], anchor="w").pack(side="left")
        ctk.CTkLabel(label_col, text=hint, font=("Segoe UI", 9),
                     text_color=COLORS["muted"], anchor="w").pack(anchor="w", pady=(2, 0))
        ctk.CTkEntry(
            row, textvariable=var,
            show="*" if masked else "",
            height=36, corner_radius=8,
            fg_color=COLORS["bg"],
            border_color=COLORS["border"],
            border_width=1,
            text_color=COLORS["text"],
            font=("Segoe UI", 12),
        ).pack(side="left", fill="x", expand=True, padx=(10, 14), pady=10)

    def _env_row(self, parent, label: str, var: ctk.StringVar, masked: bool = False) -> None:

        row = ctk.CTkFrame(parent, fg_color=COLORS["panel"], corner_radius=8)
        row.pack(fill="x", padx=14, pady=(8, 0))
        ctk.CTkLabel(
            row,
            text=label,
            text_color=COLORS["muted"],
            width=240,
            anchor="w",
            font=("Segoe UI", 12),
        ).pack(side="left", padx=(10, 0), pady=6)
        ctk.CTkEntry(
            row,
            textvariable=var,
            show="*" if masked else "",
            height=34,
            corner_radius=8,
            fg_color=COLORS["bg"],
            border_color=COLORS["border"],
            border_width=1,
            text_color=COLORS["text"],
            font=("Segoe UI", 12),
        ).pack(side="left", fill="x", expand=True, padx=(6, 10), pady=6)

    def _btn(self, parent, text: str, color: str, command):
        _hover_map = {
            COLORS["primary"]: COLORS["primary_hover"],
            COLORS["danger"]: COLORS["danger_hover"],
            COLORS["success"]: COLORS["success_hover"],
            COLORS["accent"]: COLORS["accent_hover"],
            COLORS["secondary_btn"]: COLORS["secondary_hover"],
        }
        hover = _hover_map.get(color, COLORS["secondary_hover"])
        return ctk.CTkButton(
            parent,
            text=text,
            command=command,
            height=36,
            corner_radius=8,
            fg_color=color,
            hover_color=hover,
            text_color=COLORS["text"],
            border_width=0,
            font=("Segoe UI", 12, "bold"),
        )

    def _btn_small(self, parent, text: str, color: str, command):
        _hover_map = {
            COLORS["primary"]: COLORS["primary_hover"],
            COLORS["danger"]: COLORS["danger_hover"],
            COLORS["success"]: COLORS["success_hover"],
            COLORS["accent"]: COLORS["accent_hover"],
            COLORS["secondary_btn"]: COLORS["secondary_hover"],
        }
        hover = _hover_map.get(color, COLORS["secondary_hover"])
        return ctk.CTkButton(
            parent,
            text=text,
            command=command,
            height=30,
            corner_radius=6,
            fg_color=color,
            hover_color=hover,
            text_color=COLORS["text"],
            border_width=0,
            font=("Segoe UI", 11, "bold"),
        )

    def _show_section(self, section: str) -> None:
        self.active_section = section
        for key, current_frame in self.sections.items():
            if key == section:
                current_frame.grid()
                current_frame.lift()
            else:
                current_frame.grid_remove()
        # Update sidebar active state
        for key, btn in self._nav_buttons.items():
            if key == section:
                btn.configure(
                    fg_color=COLORS["sidebar_active"],
                    text_color=COLORS["text"],
                    font=("Segoe UI", 13, "bold"),
                )
            else:
                btn.configure(
                    fg_color="transparent",
                    text_color=COLORS["muted"],
                    font=("Segoe UI", 13),
                )
        frame = self.sections.get(section)
        if frame:
            frame.focus_set()
        if section == "dashboard" and hasattr(self, "dashboard_url_entry") and self.dashboard_url_entry is not None:
            try:
                self.dashboard_url_entry.focus_set()
            except Exception:
                pass

    def _refresh_remote_qr(self) -> None:
        remote_url = f"{self._build_tv_url()}/remote"
        self.remote_url_var.set(remote_url)

        if remote_url == self.last_remote_qr_url and self.remote_qr_image is not None:
            return

        if self.remote_qr_label is None:
            return

        if qrcode is None:
            self.remote_qr_label.configure(image=None, text="QR no disponible")
            self.remote_qr_status_var.set("Instala dependencia: qrcode[pil]")
            return

        try:
            qr = qrcode.QRCode(version=2, box_size=6, border=2)
            qr.add_data(remote_url)
            qr.make(fit=True)
            img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
            img = img.resize((180, 180), Image.Resampling.NEAREST)
            self.remote_qr_image = ctk.CTkImage(light_image=img, dark_image=img, size=(180, 180))
            self.remote_qr_label.configure(image=self.remote_qr_image, text="")
            self.last_remote_qr_url = remote_url
            self.remote_qr_status_var.set("Listo para escanear")
        except Exception as exc:
            self.remote_qr_label.configure(image=None, text="QR no disponible")
            self.remote_qr_status_var.set(f"No se pudo generar QR: {exc}")

    def toggle_env_panel(self) -> None:
        self.env_collapsed = not self.env_collapsed
        if self.env_collapsed:
            self.env_body.pack_forget()
            self.toggle_env_btn.configure(text="Mostrar")
        else:
            self.env_body.pack(fill="x", padx=0, pady=(0, 8))
            self.toggle_env_btn.configure(text="Ocultar")

    def _apply_env_visibility_policy(self) -> None:
        if self.env_box is None or self.env_visibility_btn is None:
            return

        if self.first_setup_done:
            if self.env_box.winfo_manager():
                self.env_box.pack_forget()
            self.env_visibility_btn.configure(text="Mostrar entorno inicial")
            self.env_status_hint_var.set("Configuración inicial completada. Entorno oculto.")
        else:
            if not self.env_box.winfo_manager():
                self.env_box.pack(fill="x")
            self.env_visibility_btn.configure(text="Ocultar entorno")
            self.env_status_hint_var.set("Completa la configuración inicial una sola vez.")

    def toggle_env_visibility(self) -> None:
        if self.env_box is None or self.env_visibility_btn is None:
            return

        if self.env_box.winfo_manager():
            self.env_box.pack_forget()
            self.env_visibility_btn.configure(text="Mostrar entorno inicial")
        else:
            self.env_box.pack(fill="x")
            self.env_visibility_btn.configure(text="Ocultar entorno")

    def _update_status_pills(self) -> None:
        if self.service_pill_label is not None:
            service = self.status_service.get().strip().lower()
            if "ejecut" in service:
                self.service_pill_label.configure(
                    fg_color=COLORS["success_dim"],
                    text_color=COLORS["success"],
                )
            else:
                self.service_pill_label.configure(
                    fg_color=COLORS["danger_dim"],
                    text_color=COLORS["danger"],
                )

        if self.mirror_pill_label is not None:
            mirror = self.status_mirror.get().strip().lower()
            if "ejecut" in mirror:
                self.mirror_pill_label.configure(
                    fg_color=COLORS["success_dim"],
                    text_color=COLORS["success"],
                )
            else:
                self.mirror_pill_label.configure(
                    fg_color=COLORS["secondary_btn"],
                    text_color=COLORS["muted"],
                )

    def toggle_logs_panel(self) -> None:
        self.logs_collapsed = not self.logs_collapsed
        if self.logs_collapsed:
            self.logs_body.pack_forget()
            self.toggle_logs_btn.configure(text="Mostrar")
        else:
            self.logs_body.pack(fill="both", expand=True, padx=12, pady=(8, 12))
            self.toggle_logs_btn.configure(text="Ocultar")

    # ---------- Operations ----------
    def _build_tv_url(self) -> str:
        host = self._get_local_ip()
        port = "8081"
        env = self._read_env_values()
        if env.get("TV_WEB_PORT"):
            port = env["TV_WEB_PORT"]
        return f"http://{host}:{port}"

    def _get_local_ip(self) -> str:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
        except OSError:
            return "127.0.0.1"
        finally:
            sock.close()

    def _read_env_values(self) -> dict[str, str]:
        if not ENV_FILE.exists():
            return {}
        data: dict[str, str] = {}
        for raw_line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            data[key.strip()] = value.strip().strip('"').strip("'")
        return data

    def _write_env_values(self, data: dict[str, str]) -> None:
        lines = []
        for key, value in data.items():
            if str(value).strip() == "":
                continue
            lines.append(f"{key}={value}")
        ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _load_env_to_form(self) -> None:
        env = self._read_env_values()
        self.env_token_var.set(env.get("TELEGRAM_BOT_TOKEN", ""))
        self.env_chat_var.set(env.get("TELEGRAM_ALLOWED_CHAT_ID", ""))
        self.env_port_var.set(env.get("TV_WEB_PORT", "8081"))
        self.env_quality_var.set(env.get("TV_QUALITY_MODE", "auto"))

    def _ensure_env_dialog_if_needed(self) -> None:
        env = self._read_env_values()
        token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
        if token:
            return
        self.after(200, self._open_token_setup_dialog)

    def _open_token_setup_dialog(self) -> None:
        dialog = Toplevel(self)
        dialog.title("Configuración inicial")
        dialog.configure(bg=COLORS["panel"])
        dialog.geometry("560x180")
        dialog.transient(self)
        dialog.grab_set()

        ctk.CTkLabel(dialog, text="Falta TELEGRAM_BOT_TOKEN", text_color=COLORS["text"], font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=18, pady=(18, 8))
        entry_var = ctk.StringVar(value=self.env_token_var.get())
        ctk.CTkEntry(dialog, textvariable=entry_var, height=36, corner_radius=8, fg_color=COLORS["bg"], text_color=COLORS["text"], border_color=COLORS["line"], border_width=1).pack(fill="x", padx=18)

        def save_and_close() -> None:
            value = entry_var.get().strip()
            if not value:
                messagebox.showwarning("Token", "El token no puede quedar vacío.")
                return
            self.env_token_var.set(value)
            self.save_env()
            dialog.destroy()

        ctk.CTkButton(dialog, text="Guardar", command=save_and_close, height=36, corner_radius=8, fg_color=COLORS["primary"]).pack(anchor="e", padx=18, pady=18)

    def _show_banner(self, text: str, error: bool = True) -> None:
        self.status_banner.set(text)
        self.banner.configure(fg_color=COLORS["danger"] if error else COLORS["success"])
        self.banner.grid()
        self.after(5000, lambda: self.banner.grid_remove())

    def _set_auto_diag(self, text: str) -> None:
        self.auto_diag_box.configure(state="normal")
        self.auto_diag_box.delete("1.0", "end")
        self.auto_diag_box.insert("1.0", text.strip() + "\n")
        self.auto_diag_box.configure(state="disabled")

    def _show_playwright_banner(self, show: bool) -> None:
        if show:
            self.playwright_banner.pack(fill="x", pady=(0, 12))
        else:
            self.playwright_banner.pack_forget()

    def _request(self, endpoint: str, method: str = "GET", payload: dict | None = None, timeout: float = 6.0) -> tuple[bool, dict]:
        url = f"http://127.0.0.1:8081{endpoint}"
        body = None
        headers = {}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as res:
                raw = res.read().decode("utf-8", errors="replace")
                return True, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            try:
                data = json.loads(exc.read().decode("utf-8", errors="replace"))
            except Exception:
                data = {"error": f"HTTP {exc.code}"}
            return False, data
        except Exception as exc:
            return False, {"error": str(exc)}

    def _post(self, endpoint: str, payload: dict, timeout: float = 6.0) -> tuple[bool, dict]:
        return self._request(endpoint, method="POST", payload=payload, timeout=timeout)

    def start_service(self) -> None:
        # Check if port is in use and kill residual process if needed
        port = int(self.env_port_var.get().strip() or "8081")
        pid = self._find_process_using_port(port)
        if pid:
            self._kill_process(pid)
            time.sleep(1.0)
        if self.server_process is not None and self.server_process.poll() is None:
            return
        if not SERVER_SCRIPT.exists():
            self._show_banner("No existe tvbot_server.py")
            return

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            self.server_process = subprocess.Popen(
                [sys.executable, str(SERVER_SCRIPT)],
                cwd=str(BASE_DIR),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            self.status_service.set("Ejecutando")
        except Exception as exc:
            self._show_banner(f"No se pudo iniciar servicio: {exc}")

    def _on_restart_system(self):
        self._show_banner("Reiniciando sistema...", error=False)
        threading.Thread(target=self._restart_system_worker, daemon=True).start()

    def _restart_system_worker(self):
        try:
            self.restart_service()
            self._show_banner("Sistema reiniciado", error=False)
        except Exception as exc:
            self._show_banner(f"Error al reiniciar: {exc}")

    def send_now(self) -> None:
        url = self._resolve_send_url()
        if not url:
            self._show_banner("Pega una URL primero en el campo de video o en el portapapeles")
            return
        self.url_var.set(url)

        def worker() -> None:
            try:
                self.start_service()
                result = resolve_auto_smart(url, timeout_per_level=15.0)
                if not result.ok:
                    diagnostics = result.diagnostics or {}
                    diag_text = (
                        "Nivel 1 (yt-dlp): {l1}\n"
                        "Nivel 2 (requests+BS4): {l2}\n"
                        "Nivel 3 (Playwright): {l3}\n"
                        "\nCategoría: {cat}\n"
                        "Sugerencia: {act}\n"
                        "Error final: {err}"
                    ).format(
                        l1=(diagnostics.get("level1", {}).get("error") or "OK"),
                        l2=(diagnostics.get("level2", {}).get("error") or "OK"),
                        l3=(diagnostics.get("level3", {}).get("error") or "OK"),
                        cat=result.category or "unknown",
                        act=result.action or "sin recomendación",
                        err=result.error,
                    )
                    self.after(0, lambda t=diag_text: self._set_auto_diag(t))

                    msg = f"Auto Smart falló: {result.error}"
                    self.after(0, lambda: self._show_banner(msg))
                    level3_error = str(result.diagnostics.get("level3", {}).get("error", "")).lower()
                    self.after(0, lambda e=level3_error: self._show_playwright_banner("playwright no instalado" in e))
                    return

                ok, data = self._post(
                    "/api/control/ingest",
                    {
                        "original_url": url,
                        "direct_url": result.direct_url,
                        "title": result.title or "Video",
                    },
                    timeout=8.0,
                )
                if not ok:
                    self.after(0, lambda: self._show_banner(f"No se pudo inyectar stream: {data.get('error', 'error')}"))
                    return
                self.after(0, lambda: self._set_auto_diag("Resolución exitosa.\nEstrategia aplicada correctamente."))
                self.after(0, lambda: self._show_playwright_banner(False))
                self.after(0, lambda: self._show_banner("Stream enviado correctamente", error=False))
                self.after(0, lambda: self._add_to_history(url))
            except Exception:
                self.after(0, lambda: self._show_banner("Error inesperado en Auto Smart"))

        threading.Thread(target=worker, daemon=True).start()

    def auto_smart_only(self) -> None:
        self.send_now()

    def send_from_clipboard(self) -> None:
        url = self._clipboard_url()
        if not url:
            self._show_banner("No encuentro una URL valida en el portapapeles")
            return
        self.url_var.set(url)
        self.send_now()

    def install_playwright(self) -> None:
        def worker() -> None:
            try:
                cmd = [sys.executable, "-m", "pip", "install", "playwright"]
                subprocess.run(cmd, cwd=str(BASE_DIR), check=False, timeout=300)
                install_cmd = [sys.executable, "-m", "playwright", "install", "chromium"]
                subprocess.run(install_cmd, cwd=str(BASE_DIR), check=False, timeout=300)
                self.after(0, lambda: self._show_banner("Playwright instalado (si no hubo errores en consola).", error=False))
                self.after(0, lambda: self._show_playwright_banner(False))
            except Exception as exc:
                self.after(0, lambda: self._show_banner(f"No se pudo instalar Playwright: {exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def fallback_mirror(self) -> None:
        url = self.url_var.get().strip()
        if not url:
            self._show_banner("Pega una URL para fallback")
            return
        webbrowser.open(url)
        self._add_to_history(url)
        self._show_banner("Fallback abierto en navegador", error=False)

    def import_playlist(self) -> None:
        url = self.playlist_url_var.get().strip()
        if not url:
            self._show_banner("Pega una URL de playlist")
            return
        try:
            start = max(1, int(self.playlist_start_var.get().strip() or "1"))
        except ValueError:
            self._show_banner("Inicio de playlist inválido")
            return

        ok, data = self._post("/api/control/playlist/import", {"url": url, "start": start, "replace": False}, timeout=120.0)
        if not ok:
            err = str(data.get('error', 'error'))
            if "WinError 10061" in err or "Connection refused" in err or "No se puede establecer una conexión" in err:
                self._show_banner("El servicio TV no está encendido. Por favor, enciéndelo antes de importar la playlist.")
            else:
                self._show_banner(f"Playlist falló: {err}")
            return
        state = data.get("state") or {}
        self._add_to_history({
            "url": url,
            "label": url,
            "playlist_url": url,
            "playlist_index": int(state.get("playlist_current_index") or 0),
            "playlist_resume_index": int(state.get("playlist_resume_index") or start),
            "updated_at": time.time(),
        })
        self._sync_history_from_state(state)
        self._show_banner("Playlist importada", error=False)

    def apply_volume(self) -> None:
        self._post("/api/control/volume", {"value": int(self.volume_var.get())})

    def apply_quality(self) -> None:
        self._post("/api/control/quality", {"mode": self.quality_var.get().strip().lower()})

    def start_mirror(self) -> None:
        payload = {
            "mode": self.mirror_mode_var.get().strip().lower(),
            "monitor": int(self.mirror_monitor_var.get().strip() or "1"),
            "fps": int(self.mirror_fps_var.get()),
            "quality": int(self.mirror_quality_var.get()),
        }

        def worker() -> None:
            self.start_service()
            last_error = "error"
            for _ in range(7):
                ok, data = self._post("/api/control/mirror/start", payload)
                if ok:
                    self.after(0, lambda: self.status_mirror.set("Ejecutando"))
                    self.after(0, self._update_status_pills)
                    self.after(0, lambda: self._show_banner("Mirror iniciado", error=False))
                    return
                last_error = str(data.get("error", "error"))
                time.sleep(0.25)

            self.after(0, lambda e=last_error: self._show_banner(f"No se pudo iniciar mirror: {e}"))

        threading.Thread(target=worker, daemon=True).start()

    def stop_mirror(self) -> None:
        ok, data = self._post("/api/control/mirror/stop", {})
        if not ok:
            self._show_banner(f"No se pudo detener mirror: {data.get('error', 'error')}")
            return
        self.status_mirror.set("Detenido")

    def save_env(self) -> None:
        token = self.env_token_var.get().strip()
        data = {
            "TELEGRAM_BOT_TOKEN": token,
            "TELEGRAM_ALLOWED_CHAT_ID": self.env_chat_var.get().strip(),
            "TV_WEB_PORT": self.env_port_var.get().strip() or "8081",
            "TV_QUALITY_MODE": self.env_quality_var.get().strip() or "auto",
        }
        if token:
            data["TV_FIRST_SETUP_DONE"] = "1"

        self._write_env_values(data)
        if token:
            self.first_setup_done = True
            self._apply_env_visibility_policy()
        self.status_url.set(self._build_tv_url())
        self._refresh_remote_qr()
        self._show_banner(".env guardado", error=False)

    def export_config(self) -> None:
        ok, data = self._post("/api/control/export_config", {}, timeout=10.0)
        if not ok:
            self._show_banner(f"No se pudo exportar: {data.get('error', 'error')}")
            return
        payload = data.get("export", {})
        target = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("JSON", "*.json")])
        if not target:
            return
        Path(target).write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")
        self._show_banner("Configuración exportada", error=False)

    def import_config(self) -> None:
        source = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if not source:
            return
        try:
            payload = json.loads(Path(source).read_text(encoding="utf-8"))
        except Exception:
            self._show_banner("Archivo de configuración inválido")
            return
        ok, data = self._post("/api/control/import_config", payload, timeout=10.0)
        if not ok:
            self._show_banner(f"No se pudo importar: {data.get('error', 'error')}")
            return
        self._load_env_to_form()
        self._show_banner("Configuración importada", error=False)

    def check_updates(self) -> None:
        ok, data = self._post("/api/control/update/check", {}, timeout=40.0)
        if not ok:
            self._show_banner(f"No se pudo verificar update: {data.get('error', 'error')}")
            return
        if data.get("update_available"):
            self._show_banner(f"Hay updates disponibles ({data.get('behind', 1)} commits)", error=False)
        else:
            self._show_banner("No hay updates pendientes", error=False)

    def apply_updates(self) -> None:
        ok, data = self._post("/api/control/update/apply", {}, timeout=180.0)
        if not ok:
            self._show_banner(f"Update falló: {data.get('error', 'error')}")
            return
        self._show_banner("Update aplicado. Reinicia servicio.", error=False)

    def refresh_logs(self) -> None:
        self.logs_text.delete("1.0", "end")
        if not LOG_FILE.exists():
            self.logs_text.insert("end", "No existe tvbot.log todavía.\n")
            return

        try:
            lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-50:]
        except Exception as exc:
            self.logs_text.insert("end", f"No se pudo leer log: {exc}\n")
            return

        for line in lines:
            tag = "INFO"
            if " ERROR " in line:
                tag = "ERROR"
            elif " WARNING " in line:
                tag = "WARNING"
            self.logs_text.insert("end", line + "\n", tag)

    # ---------- Polling ----------
    def _poll_state(self) -> None:
        if not self.state_poll_inflight:
            self.state_poll_inflight = True

            def worker() -> None:
                try:
                    ok, data = self._request("/api/state", timeout=1.2)
                except Exception:
                    ok, data = False, {}
                self.after(0, lambda o=ok, d=data: self._apply_state_poll_result(o, d))

            threading.Thread(target=worker, daemon=True).start()

        self.after(2000, self._poll_state)

    def _apply_state_poll_result(self, ok: bool, data: dict) -> None:
        self.state_poll_inflight = False
        try:
            if ok:
                # Reset reconnect counters on success
                self._consecutive_poll_failures = 0
                self._auto_reconnect_tried = False

                self.last_state = data
                self._sync_history_from_state(data)
                self.status_service.set("Ejecutando")
                self.status_url.set(self._build_tv_url())
                self._refresh_remote_qr()
                self.status_mirror.set("Ejecutando" if data.get("mirror_active") else "Detenido")

                current = data.get("current") or {}
                queue = data.get("queue", []) or []
                self.now_var.set(f"Ahora: {current.get('title', '-')}" if current else "Ahora: -")
                self.next_var.set(f"Siguiente: {queue[0].get('title', '-')}" if len(queue) >= 1 else "Siguiente: -")
                self.after_var.set(f"Después: {queue[1].get('title', '-')}" if len(queue) >= 2 else "Después: -")

                try:
                    vol = int(round(float(data.get("volume", 0.8)) * 100))
                    self.volume_var.set(max(0, min(100, vol)))
                except Exception:
                    pass

                quality = str(data.get("quality_mode", "auto")).lower()
                if quality in ("auto", "baja", "media", "alta"):
                    self.quality_var.set(quality)

                queue_signature = tuple((str(item.get("title", "")), str(item.get("url", ""))) for item in queue)
                if queue_signature != self.last_queue_signature:
                    self.last_queue_signature = queue_signature
                    self._render_queue(queue)
                    self._update_queue_badge(len(queue))  # ← badge

                self._update_status_pills()
            else:
                self._check_auto_reconnect()  # ← auto-reconnect
                if self.server_process is None or self.server_process.poll() is not None:
                    self.status_service.set("Detenido")
                    self._update_status_pills()
        except Exception:
            self._show_banner("Error leyendo estado")

    def _render_queue(self, queue: list) -> None:
        for child in self.queue_frame.winfo_children():
            child.destroy()

        if not queue:
            empty_frame = ctk.CTkFrame(self.queue_frame, fg_color=COLORS["panel"], corner_radius=12)
            empty_frame.pack(fill="x", pady=8, padx=2)
            ctk.CTkLabel(
                empty_frame,
                text="📡  Cola vacía — Envía un video para comenzar",
                text_color=COLORS["muted"],
                font=("Segoe UI", 13),
            ).pack(anchor="w", padx=16, pady=14)
            return

        idx = 1
        for item in queue:
            title = str(item.get("title", "Video"))
            is_next = (idx == 1)

            card = ctk.CTkFrame(
                self.queue_frame,
                fg_color=COLORS["panel"] if is_next else COLORS["bg"],
                corner_radius=12,
            )
            card.pack(fill="x", pady=(0 if idx == 1 else 6), padx=2)
            card.queue_index = idx

            # Left accent bar for "siguiente"
            if is_next:
                accent_bar = ctk.CTkFrame(card, fg_color=COLORS["success"], width=4, corner_radius=4)
                accent_bar.pack(side="left", fill="y", padx=(2, 0))
                accent_bar.queue_index = idx

            inner = ctk.CTkFrame(card, fg_color=COLORS["panel"] if is_next else COLORS["bg"])
            inner.pack(side="left", fill="both", expand=True, padx=(8 if is_next else 4, 10), pady=10)
            inner.queue_index = idx

            # Top row: number pill + badge + drag handle
            top = ctk.CTkFrame(inner, fg_color=COLORS["panel"] if is_next else COLORS["bg"])
            top.pack(fill="x", pady=(0, 6))
            top.queue_index = idx

            # Number pill
            num_color = COLORS["success_dim"] if is_next else COLORS["secondary_btn"]
            num_text_color = COLORS["success"] if is_next else COLORS["muted"]
            ctk.CTkLabel(
                top,
                text=f"#{idx}",
                text_color=num_text_color,
                fg_color=num_color,
                corner_radius=999,
                font=("Segoe UI", 11, "bold"),
                padx=10,
                pady=3,
            ).pack(side="left")

            # Status badge
            badge_text = "▶  SIGUIENTE" if is_next else f"#{idx}  EN COLA"
            badge_color = COLORS["success_dim"] if is_next else COLORS["secondary_btn"]
            badge_text_color = COLORS["success"] if is_next else COLORS["muted2"]
            ctk.CTkLabel(
                top,
                text=badge_text,
                text_color=badge_text_color,
                fg_color=badge_color,
                corner_radius=999,
                font=("Segoe UI", 10, "bold"),
                padx=10,
                pady=3,
            ).pack(side="left", padx=(8, 0))

            # Drag handle hint
            ctk.CTkLabel(
                top,
                text="☰  arrastrar",
                text_color=COLORS["muted2"],
                font=("Segoe UI", 10),
            ).pack(side="right")

            # Title
            ctk.CTkLabel(
                inner,
                text=title[:130],
                text_color=COLORS["text"] if is_next else COLORS["text2"],
                anchor="w",
                justify="left",
                wraplength=980,
                font=("Segoe UI", 13, "bold" if is_next else "normal"),
            ).pack(fill="x")

            self._bind_queue_drag(card, idx)
            for w in card.winfo_children():
                w.queue_index = idx
                self._bind_queue_drag(w, idx)
                for ww in (w.winfo_children() if hasattr(w, 'winfo_children') else []):
                    ww.queue_index = idx
                    self._bind_queue_drag(ww, idx)
            idx += 1

    def _bind_queue_drag(self, widget, index_1_based: int) -> None:
        widget.bind("<ButtonPress-1>", lambda _e, i=index_1_based: self._queue_drag_start(i), add="+")
        widget.bind("<ButtonRelease-1>", lambda e, i=index_1_based: self._queue_drag_drop(e, i), add="+")

    def _queue_drag_start(self, index_1_based: int) -> None:
        self.drag_source_index = index_1_based

    def _queue_drag_drop(self, event, fallback_target_index: int) -> None:
        source = self.drag_source_index
        self.drag_source_index = None
        if source is None:
            return

        target = fallback_target_index
        try:
            target_widget = event.widget.winfo_containing(event.x_root, event.y_root)
            while target_widget is not None:
                idx = getattr(target_widget, "queue_index", None)
                if isinstance(idx, int):
                    target = idx
                    break
                target_widget = target_widget.master
        except Exception:
            pass

        if source == target:
            return

        ok, data = self._post("/api/control/queue/move", {"from": source, "to": target}, timeout=4.0)
        if not ok:
            self._show_banner(f"No se pudo mover en cola: {data.get('error', 'error')}")
            return

        self._show_banner(f"Cola reordenada: {source} -> {target}", error=False)
        self.last_queue_signature = ()

    def _poll_mirror_health(self) -> None:
        if not self.mirror_poll_inflight:
            self.mirror_poll_inflight = True

            def worker() -> None:
                text = None
                try:
                    req = urllib.request.Request("http://127.0.0.1:8080/health", method="GET")
                    with urllib.request.urlopen(req, timeout=1.2) as res:
                        raw = res.read().decode("utf-8", errors="replace")
                        data_raw = json.loads(raw) if raw else {}
                        text = data_raw
                except Exception:
                    text = None
                self.after(0, lambda t=text: self._apply_mirror_health_result(t))

            threading.Thread(target=worker, daemon=True).start()

        self.after(5000, self._poll_mirror_health)

    def _apply_mirror_health_result(self, data: dict | None) -> None:
        self.mirror_poll_inflight = False
        if data:
            fps = str(data.get("fps_actual", "-"))
            dropped = str(data.get("frames_dropped", "-"))
            queue = str(data.get("queue_size", "-"))
            latency = str(data.get("latency_ms", "-"))
            # Update legacy var (may still be used by some code path)
            self.mirror_health_var.set(
                f"fps_actual: {fps} | dropped: {dropped} | queue: {queue} | latency: {latency}ms"
            )
            # Update individual chips if they exist
            if hasattr(self, "mirror_fps_chip_var"):
                self.mirror_fps_chip_var.set(fps)
                self.mirror_dropped_chip_var.set(dropped)
                self.mirror_queue_chip_var.set(queue)
                self.mirror_latency_chip_var.set(latency)


    # =========================================================
    # \u2500\u2500 TOAST NOTIFICATIONS ────────────────────────────────────
    # =========================================================
    def _toast(self, text: str, color: str = "", duration: int = 3500) -> None:
        """Show a floating toast notification in the bottom-right corner."""
        if color == "":
            color = COLORS["danger"]
        # cancel previous
        if self._toast_after_id is not None:
            try:
                self.after_cancel(self._toast_after_id)
            except Exception:
                pass
        if self._toast_label is not None:
            try:
                self._toast_label.destroy()
            except Exception:
                pass

        toast = ctk.CTkLabel(
            self,
            text=f"  {text}  ",
            fg_color=color,
            text_color=COLORS["text"],
            corner_radius=8,
            font=("Segoe UI", 12, "bold"),
            padx=8, pady=6,
        )
        toast.place(relx=1.0, rely=1.0, anchor="se", x=-16, y=-16)
        self._toast_label = toast

        def _dismiss():
            try:
                toast.destroy()
            except Exception:
                pass
            if self._toast_label is toast:
                self._toast_label = None

        self._toast_after_id = self.after(duration, _dismiss)

    def _show_banner(self, text: str, error: bool = True) -> None:
        """Redirect banners to toast so the fixed banner bar is kept for critical errors only."""
        color = COLORS["danger"] if error else COLORS["success"]
        self._toast(text, color=color)
        # Also update the status_banner var in case other code reads it
        self.status_banner.set(text)

    # =========================================================
    # \u2500\u2500 UI STATE PERSISTENCE ────────────────────────────────────
    # =========================================================
    def _save_ui_state(self) -> None:
        try:
            state = {
                "section": self.active_section,
                "volume": int(self.volume_var.get()),
                "quality": self.quality_var.get(),
                "mirror_mode": self.mirror_mode_var.get(),
                "mirror_monitor": self.mirror_monitor_var.get(),
                "mirror_fps": int(self.mirror_fps_var.get()),
                "mirror_quality": int(self.mirror_quality_var.get()),
            }
            self.ui_state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _load_ui_state(self) -> None:
        self._load_profile_ui_state()

    def _on_close(self) -> None:
        self._save_ui_state()
        self.profile_store["selected_profile_id"] = self.profile.get("id", self.profile_store.get("selected_profile_id", "user-1"))
        _save_profile_store(self.profile_store)
        self.destroy()

    # =========================================================
    # \u2500\u2500 KEYBOARD SHORTCUTS ──────────────────────────────────────
    # =========================================================
    def _bind_shortcuts(self) -> None:
        # Section navigation
        self.bind("<Control-Key-1>", lambda _: self._show_section("dashboard"))
        self.bind("<Control-Key-2>", lambda _: self._show_section("mirroring"))
        self.bind("<Control-Key-3>", lambda _: self._show_section("player"))
        self.bind("<Control-Key-4>", lambda _: self._show_section("library"))
        self.bind("<Control-Key-5>", lambda _: self._show_section("config"))
        # Send URL
        self.bind("<Control-Return>", lambda _: self.send_now())
        # Play/Pause from anywhere
        self.bind("<space>", self._on_space_key)
        # Copy active URL
        self.bind("<Control-c>", self._on_ctrl_c_url)

    def _on_space_key(self, event) -> None:
        # Only if not typing in an entry
        focused = self.focus_get()
        if focused and focused.winfo_class() in ("Entry", "CTkEntry"):
            return
        self._post("/api/control/pause", {})

    def _on_ctrl_c_url(self, event) -> None:
        focused = self.focus_get()
        if focused and focused.winfo_class() in ("Entry", "CTkEntry", "Text"):
            return  # let normal copy work
        url = self.status_url.get().strip()
        if url:
            self.clipboard_clear()
            self.clipboard_append(url)
            self._toast("URL copiada al portapapeles", color=COLORS["success"])

    # =========================================================
    # \u2500\u2500 COPY URL + OPEN IN BROWSER ─────────────────────────────
    # =========================================================
    def _copy_active_url(self) -> None:
        url = self.status_url.get().strip()
        if not url:
            self._toast("No hay URL activa", color=COLORS["warning"])
            return
        self.clipboard_clear()
        self.clipboard_append(url)
        self._toast("URL copiada", color=COLORS["success"])

    def _open_active_url_browser(self) -> None:
        url = self.status_url.get().strip()
        if url:
            webbrowser.open(url)

    # =========================================================
    # \u2500\u2500 FAVORITES ──────────────────────────────────────────────
    # =========================================================
    def _load_favorites(self) -> list[dict]:
        try:
            if FAVORITES_FILE.exists():
                data = json.loads(FAVORITES_FILE.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data
        except Exception:
            pass
        return []

    def _save_favorites(self) -> None:
        try:
            FAVORITES_FILE.write_text(
                json.dumps(self.favorites, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _add_favorite(self, name: str, url: str) -> None:
        name = name.strip()
        url = url.strip()
        if not url:
            self._toast("URL vacía", color=COLORS["warning"])
            return
        if not name:
            name = url[:60]
        # avoid duplicates
        for fav in self.favorites:
            if fav.get("url") == url:
                self._toast("Ya está en favoritos", color=COLORS["warning"])
                return
        self.favorites.insert(0, {"name": name, "url": url})
        self._save_favorites()
        self._refresh_favorites_ui()
        self._toast("Guardado en favoritos", color=COLORS["success"])

    def _remove_favorite(self, url: str) -> None:
        self.favorites = [f for f in self.favorites if f.get("url") != url]
        self._save_favorites()
        self._refresh_favorites_ui()

    def _refresh_favorites_ui(self) -> None:
        if not hasattr(self, "_fav_list_frame"):
            return
        for child in self._fav_list_frame.winfo_children():
            child.destroy()
        if not self.favorites:
            ctk.CTkLabel(
                self._fav_list_frame,
                text="Sin favoritos a\u00fan",
                text_color=COLORS["muted"],
                font=("Segoe UI", 11),
            ).pack(anchor="w", padx=12, pady=8)
            return
        for fav in self.favorites:
            name = fav.get("name", fav.get("url", ""))[:80]
            url = fav.get("url", "")
            row = ctk.CTkFrame(self._fav_list_frame, fg_color=COLORS["panel"],
                               corner_radius=6, border_width=1, border_color=COLORS["line"])
            row.pack(fill="x", pady=(0, 4))
            ctk.CTkLabel(row, text=name, text_color=COLORS["text2"],
                         font=("Segoe UI", 11), anchor="w").pack(
                side="left", fill="x", expand=True, padx=10, pady=6)
            def _send(u=url):
                self.url_var.set(u)
                self.send_now()
            def _del(u=url):
                self._remove_favorite(u)
            self._btn_small(row, "\u25b6", COLORS["primary"], _send).pack(side="right", padx=(0, 4), pady=4)
            self._btn_small(row, "\ud83d\uddd1", COLORS["secondary_btn"], _del).pack(side="right", padx=(0, 4), pady=4)

    # =========================================================
    # \u2500\u2500 DRAG & DROP URL ────────────────────────────────────────
    # =========================================================
    def _setup_drag_drop(self) -> None:
        """Attempt to enable system-level drag & drop via tkinterdnd2."""
        try:
            from tkinterdnd2 import DND_FILES, DND_TEXT  # type: ignore
            self.drop_target_register(DND_TEXT)
            self.dnd_bind("<<Drop>>", self._on_dnd_drop)
        except ImportError:
            pass  # Library not installed — silently skip

    def _on_dnd_drop(self, event) -> None:
        data = event.data.strip().strip("{}")
        if data.startswith("http"):
            self.url_var.set(data)
            self._show_section("dashboard")
            self._toast("URL recibida por drag & drop", color=COLORS["success"])

    # =========================================================
    # \u2500\u2500 LIVE LOGS ──────────────────────────────────────────────
    # =========================================================
    def _toggle_live_logs(self) -> None:
        self._logs_live = not self._logs_live
        if hasattr(self, "_live_logs_btn"):
            self._live_logs_btn.configure(
                text="\u23f8 Pausar en vivo" if self._logs_live else "\u25b6 En vivo",
                fg_color=COLORS["danger"] if self._logs_live else COLORS["secondary_btn"],
            )
        if self._logs_live:
            self._auto_refresh_logs()

    def _auto_refresh_logs(self) -> None:
        if not self._logs_live:
            return
        self.refresh_logs()
        self._logs_live_job = self.after(3000, self._auto_refresh_logs)

    # =========================================================
    # \u2500\u2500 QUEUE BADGE UPDATE ─────────────────────────────────────
    # =========================================================
    def _update_queue_badge(self, count: int) -> None:
        self._queue_count = count
        self._queue_badge_var.set(str(count) if count > 0 else "")

    # =========================================================
    # \u2500\u2500 CLEAR QUEUE WITH CONFIRMATION ───────────────────────────
    # =========================================================
    def _confirm_clear_queue(self) -> None:
        dialog = Toplevel(self)
        dialog.title("Confirmar")
        dialog.configure(bg=COLORS["panel"])
        dialog.geometry("360x140")
        dialog.transient(self)
        dialog.grab_set()
        dialog.resizable(False, False)

        ctk.CTkLabel(
            dialog, text="\u00bfLimpiar toda la cola?",
            text_color=COLORS["text"], font=("Segoe UI", 14, "bold"),
        ).pack(padx=20, pady=(20, 6))
        ctk.CTkLabel(
            dialog, text="Esta acci\u00f3n no se puede deshacer.",
            text_color=COLORS["muted"], font=("Segoe UI", 11),
        ).pack(padx=20)

        btn_row = ctk.CTkFrame(dialog, fg_color=COLORS["panel"])
        btn_row.pack(pady=16)

        def _do_clear():
            dialog.destroy()
            self._post("/api/control/clear", {})
            self._toast("Cola limpiada", color=COLORS["success"])

        ctk.CTkButton(btn_row, text="S\u00ed, limpiar", command=_do_clear,
                      fg_color=COLORS["danger"], hover_color=COLORS["danger_hover"],
                      height=34, corner_radius=8, font=("Segoe UI", 12, "bold")).pack(side="left", padx=(0, 8))
        ctk.CTkButton(btn_row, text="Cancelar", command=dialog.destroy,
                      fg_color=COLORS["secondary_btn"], hover_color=COLORS["secondary_hover"],
                      height=34, corner_radius=8, font=("Segoe UI", 12, "bold")).pack(side="left")

    # =========================================================
    # \u2500\u2500 AUTO-RECONNECT ──────────────────────────────────────────
    # =========================================================
    def _check_auto_reconnect(self) -> None:
        """Called when poll fails. Tries to restart service if it was running."""
        self._consecutive_poll_failures += 1
        if (
            self._consecutive_poll_failures >= 3
            and not self._auto_reconnect_tried
            and self.server_process is not None
        ):
            self._auto_reconnect_tried = True
            self._toast("Servicio no responde \u2014 reconectando...", color=COLORS["warning"])
            threading.Thread(target=self._auto_reconnect_worker, daemon=True).start()

    def _auto_reconnect_worker(self) -> None:
        time.sleep(1.0)
        try:
            self.restart_service()
            self.after(0, lambda: self._toast("Servicio reconectado", color=COLORS["success"]))
        except Exception:
            self.after(0, lambda: self._toast("No se pudo reconectar", color=COLORS["danger"]))

def main() -> None:
    try:
        run_with_startup()
    except Exception:
        err = traceback.format_exc(limit=10)
        messagebox.showerror("TV Bot Studio", f"Error fatal iniciando GUI:\n{err}")


if __name__ == "__main__":
    main()
