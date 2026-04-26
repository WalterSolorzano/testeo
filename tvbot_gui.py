import json
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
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


BASE_DIR = Path(__file__).resolve().parent
SERVER_SCRIPT = BASE_DIR / "tvbot_server.py"
ENV_FILE = BASE_DIR / ".env"
ENV_EXAMPLE_FILE = BASE_DIR / ".env.example"
LOG_FILE = BASE_DIR / "tvbot.log"

COLORS = {
    "bg": "#0F172A",
    "panel": "#1E293B",
    "primary": "#3B82F6",
    "danger": "#EF4444",
    "success": "#10B981",
    "text": "#F8FAFC",
    "muted": "#94A3B8",
    "line": "#2A3A50",
    "secondary_btn": "#2A3A50",
}


class TvBotStudioApp(ctk.CTk):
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

    def __init__(self) -> None:
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        self.title("TV Bot Studio")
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

        self._build_layout()
        self._load_env_to_form()
        self._ensure_env_dialog_if_needed()

        self.after(1000, self._poll_state)
        self.after(5000, self._poll_mirror_health)

    # ---------- UI ----------
    def _build_layout(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=0)

        self.sidebar = ctk.CTkFrame(self, width=220, fg_color=COLORS["panel"], corner_radius=0)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)

        title = ctk.CTkLabel(
            self.sidebar,
            text="TV BOT STUDIO",
            font=("Segoe UI", 16, "bold"),
            text_color=COLORS["text"],
        )
        title.pack(padx=18, pady=(18, 10), anchor="w")

        self._sidebar_button("◉ Dashboard", "dashboard")
        self._sidebar_button("▣ Mirroring", "mirroring")
        self._sidebar_button("▶ Reproductor y Cola", "player")
        self._sidebar_button("⚙ Configuración", "config")

        self.banner = ctk.CTkLabel(
            self,
            textvariable=self.status_banner,
            text_color=COLORS["text"],
            fg_color=COLORS["danger"],
            corner_radius=8,
            height=32,
        )
        self.banner.grid(row=1, column=1, sticky="ew", padx=14, pady=(8, 0))
        self.banner.grid_remove()

        self.content_host = ctk.CTkFrame(self, fg_color=COLORS["bg"])
        self.content_host.grid(row=0, column=1, sticky="nsew", padx=14, pady=(14, 8))
        self.content_host.grid_columnconfigure(0, weight=1)
        self.content_host.grid_rowconfigure(0, weight=1)

        self.sections: dict[str, ctk.CTkFrame] = {}
        self.sections["dashboard"] = self._build_dashboard_section()
        self.sections["mirroring"] = self._build_mirroring_section()
        self.sections["player"] = self._build_player_section()
        self.sections["config"] = self._build_config_section()

        for frame in self.sections.values():
            frame.grid(row=0, column=0, sticky="nsew")
            frame.grid_remove()

        self._show_section("dashboard")

    def _sidebar_button(self, label: str, section: str) -> None:
        btn = ctk.CTkButton(
            self.sidebar,
            text=label,
            height=36,
            corner_radius=8,
            fg_color=COLORS["secondary_btn"],
            hover_color=COLORS["line"],
            text_color=COLORS["text"],
            command=lambda s=section: self._show_section(s),
            font=("Segoe UI", 13),
        )
        btn.pack(fill="x", padx=14, pady=6)

    def _section_label(self, parent, text: str) -> None:
        ctk.CTkLabel(
            parent,
            text=text.upper(),
            font=("Segoe UI", 11, "bold"),
            text_color=COLORS["muted"],
        ).pack(anchor="w", pady=(8, 6))

    def _pill(self, parent, text_var: ctk.StringVar, color: str):
        return ctk.CTkLabel(
            parent,
            textvariable=text_var,
            fg_color=color,
            corner_radius=999,
            text_color=COLORS["text"],
            font=("Segoe UI", 12, "bold"),
            padx=12,
            pady=6,
        )

    def _build_dashboard_section(self) -> ctk.CTkFrame:
        frame = ctk.CTkScrollableFrame(self.content_host, fg_color=COLORS["bg"])

        self._section_label(frame, "estado")
        cards = ctk.CTkFrame(frame, fg_color=COLORS["bg"])
        cards.pack(fill="x", pady=(0, 12))
        for i in range(3):
            cards.grid_columnconfigure(i, weight=1)

        service_card, self.service_pill_label = self._status_card(cards, "SERVICIO TV", self.status_service, COLORS["primary"], is_status=True)
        service_card.grid(row=0, column=0, padx=6, sticky="ew")
        mirror_card, self.mirror_pill_label = self._status_card(cards, "MIRROR", self.status_mirror, COLORS["success"], is_status=True)
        mirror_card.grid(row=0, column=1, padx=6, sticky="ew")
        url_card, _ = self._status_card(cards, "URL ACTIVA", self.status_url, COLORS["muted"], is_status=False)
        url_card.grid(row=0, column=2, padx=6, sticky="ew")

        self._section_label(frame, "envio rapido")
        quick = ctk.CTkFrame(frame, fg_color=COLORS["panel"], corner_radius=12)
        quick.pack(fill="x", pady=(0, 12))
        quick.grid_columnconfigure(0, weight=1)

        ctk.CTkEntry(
            quick,
            textvariable=self.url_var,
            height=36,
            corner_radius=8,
            fg_color=COLORS["bg"],
            border_width=1,
            border_color=COLORS["line"],
            text_color=COLORS["text"],
            placeholder_text="Pega aquí la URL de video",
        ).grid(row=0, column=0, padx=12, pady=12, sticky="ew")

        btns = ctk.CTkFrame(quick, fg_color=COLORS["panel"])
        btns.grid(row=1, column=0, padx=12, pady=(0, 12), sticky="ew")
        for i in range(4):
            btns.grid_columnconfigure(i, weight=1)

        self._btn(btns, "Enviar a TV ahora", COLORS["primary"], self.send_now).grid(row=0, column=0, padx=4, sticky="ew")
        self._btn_small(btns, "Auto Smart", COLORS["secondary_btn"], self.auto_smart_only).grid(row=0, column=1, padx=4, sticky="ew")
        self._btn_small(btns, "Agregar a cola", COLORS["secondary_btn"], self.send_now).grid(row=0, column=2, padx=4, sticky="ew")
        self._btn_small(btns, "Fallback Mirror", COLORS["secondary_btn"], self.fallback_mirror).grid(row=0, column=3, padx=4, sticky="ew")

        self._section_label(frame, "playlist")
        playlist = ctk.CTkFrame(frame, fg_color=COLORS["panel"], corner_radius=12)
        playlist.pack(fill="x")
        playlist.grid_columnconfigure(0, weight=1)
        ctk.CTkEntry(
            playlist,
            textvariable=self.playlist_url_var,
            height=36,
            corner_radius=8,
            fg_color=COLORS["bg"],
            border_width=1,
            border_color=COLORS["line"],
            text_color=COLORS["text"],
            placeholder_text="URL de playlist de YouTube",
        ).grid(row=0, column=0, padx=12, pady=12, sticky="ew")

        row = ctk.CTkFrame(playlist, fg_color=COLORS["panel"])
        row.grid(row=1, column=0, padx=12, pady=(0, 12), sticky="ew")
        ctk.CTkLabel(row, text="Inicio", text_color=COLORS["muted"], font=("Segoe UI", 13)).pack(side="left")
        ctk.CTkEntry(row, textvariable=self.playlist_start_var, width=80, height=36, corner_radius=8).pack(side="left", padx=8)
        self._btn(row, "Importar", COLORS["primary"], self.import_playlist).pack(side="left", padx=6)

        self.playwright_banner = ctk.CTkFrame(frame, fg_color=COLORS["line"], corner_radius=10)
        ctk.CTkLabel(
            self.playwright_banner,
            textvariable=self.playwright_banner_var,
            text_color=COLORS["text"],
            font=("Segoe UI", 12),
        ).pack(side="left", padx=12, pady=10)
        self._btn(self.playwright_banner, "Instalar ahora", COLORS["primary"], self.install_playwright).pack(side="right", padx=10, pady=8)

        self._section_label(frame, "diagnostico autosmart")
        self.auto_diag_box = ctk.CTkTextbox(
            frame,
            height=170,
            corner_radius=12,
            fg_color=COLORS["panel"],
            text_color=COLORS["text"],
            border_color=COLORS["line"],
            border_width=1,
            font=("Segoe UI", 12),
        )
        self.auto_diag_box.pack(fill="x", pady=(0, 12))
        self.auto_diag_box.insert("1.0", "Diagnóstico pendiente.\n")
        self.auto_diag_box.configure(state="disabled")

        self._section_label(frame, "control movil")
        qr_box = ctk.CTkFrame(frame, fg_color=COLORS["panel"], corner_radius=12)
        qr_box.pack(fill="x", pady=(0, 12))

        ctk.CTkLabel(
            qr_box,
            text="Escanea para abrir /remote en tu teléfono",
            text_color=COLORS["muted"],
            font=("Segoe UI", 12),
        ).pack(anchor="w", padx=12, pady=(12, 6))
        ctk.CTkLabel(
            qr_box,
            textvariable=self.remote_url_var,
            text_color=COLORS["text"],
            font=("Segoe UI", 12, "bold"),
            wraplength=900,
            justify="left",
        ).pack(anchor="w", padx=12)

        self.remote_qr_label = ctk.CTkLabel(qr_box, text="")
        self.remote_qr_label.pack(anchor="w", padx=12, pady=(10, 6))

        ctk.CTkLabel(
            qr_box,
            textvariable=self.remote_qr_status_var,
            text_color=COLORS["muted"],
            font=("Segoe UI", 11),
        ).pack(anchor="w", padx=12, pady=(0, 12))

        self._refresh_remote_qr()

        return frame

    def _status_card(self, parent, title: str, value_var: ctk.StringVar, accent: str, is_status: bool = True) -> tuple[ctk.CTkFrame, ctk.CTkLabel | None]:
        card = ctk.CTkFrame(parent, fg_color=COLORS["panel"], corner_radius=12)
        ctk.CTkLabel(card, text=title, text_color=COLORS["muted"], font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=12, pady=(10, 4))
        if is_status:
            label = ctk.CTkLabel(
                card,
                textvariable=value_var,
                text_color=COLORS["text"],
                fg_color="#1d4ed8",
                corner_radius=999,
                font=("Segoe UI", 12, "bold"),
                padx=10,
                pady=5,
            )
            label.pack(anchor="w", padx=12, pady=(0, 10))
            return card, label

        ctk.CTkLabel(card, textvariable=value_var, text_color=accent, font=("Segoe UI", 13, "bold"), wraplength=280, justify="left").pack(anchor="w", padx=12, pady=(0, 10))
        return card, None

    def _build_mirroring_section(self) -> ctk.CTkFrame:
        frame = ctk.CTkScrollableFrame(self.content_host, fg_color=COLORS["bg"])

        self._section_label(frame, "control")
        control = ctk.CTkFrame(frame, fg_color=COLORS["panel"], corner_radius=12)
        control.pack(fill="x", pady=(0, 12))

        top = ctk.CTkFrame(control, fg_color=COLORS["panel"])
        top.pack(fill="x", padx=12, pady=12)
        self._btn(top, "Iniciar mirror", COLORS["primary"], self.start_mirror).pack(side="left", padx=(0, 8))
        self._btn(top, "Detener mirror", COLORS["danger"], self.stop_mirror).pack(side="left")

        settings = ctk.CTkFrame(control, fg_color=COLORS["panel"])
        settings.pack(fill="x", padx=12, pady=(0, 12))
        ctk.CTkLabel(settings, text="Modo", text_color=COLORS["muted"]).grid(row=0, column=0, sticky="w", padx=(0, 6), pady=6)
        ctk.CTkOptionMenu(settings, values=["MJPEG", "HLS"], variable=self.mirror_mode_var, height=36).grid(row=0, column=1, sticky="w", pady=6)

        ctk.CTkLabel(settings, text="Monitor", text_color=COLORS["muted"]).grid(row=1, column=0, sticky="w", padx=(0, 6), pady=6)
        ctk.CTkOptionMenu(settings, values=["1", "2", "3", "4"], variable=self.mirror_monitor_var, height=36).grid(row=1, column=1, sticky="w", pady=6)

        ctk.CTkLabel(settings, text="FPS", text_color=COLORS["muted"]).grid(row=2, column=0, sticky="w", padx=(0, 6), pady=6)
        ctk.CTkSlider(settings, from_=5, to=30, variable=self.mirror_fps_var, height=16, progress_color=COLORS["primary"]).grid(row=2, column=1, sticky="ew", pady=6)

        ctk.CTkLabel(settings, text="Calidad", text_color=COLORS["muted"]).grid(row=3, column=0, sticky="w", padx=(0, 6), pady=6)
        ctk.CTkSlider(settings, from_=40, to=90, variable=self.mirror_quality_var, height=16, progress_color=COLORS["primary"]).grid(row=3, column=1, sticky="ew", pady=6)

        settings.grid_columnconfigure(1, weight=1)

        self._section_label(frame, "metricas")
        metrics = ctk.CTkFrame(frame, fg_color=COLORS["panel"], corner_radius=12)
        metrics.pack(fill="x")
        ctk.CTkLabel(metrics, textvariable=self.mirror_health_var, text_color=COLORS["text"], font=("Segoe UI", 13)).pack(anchor="w", padx=12, pady=12)

        return frame

    def _build_player_section(self) -> ctk.CTkFrame:
        frame = ctk.CTkScrollableFrame(self.content_host, fg_color=COLORS["bg"])

        self._section_label(frame, "reproduccion actual")
        now = ctk.CTkFrame(frame, fg_color=COLORS["panel"], corner_radius=12)
        now.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(now, textvariable=self.now_var, text_color=COLORS["text"], font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=12, pady=(10, 6))
        ctk.CTkLabel(now, textvariable=self.next_var, text_color=COLORS["muted"], font=("Segoe UI", 13)).pack(anchor="w", padx=12, pady=2)
        ctk.CTkLabel(now, textvariable=self.after_var, text_color=COLORS["muted"], font=("Segoe UI", 13)).pack(anchor="w", padx=12, pady=(2, 10))

        self._section_label(frame, "controles")
        controls = ctk.CTkFrame(frame, fg_color=COLORS["panel"], corner_radius=12)
        controls.pack(fill="x", pady=(0, 12))

        row1 = ctk.CTkFrame(controls, fg_color=COLORS["panel"])
        row1.pack(fill="x", padx=12, pady=(12, 8))
        self._btn(row1, "Play", COLORS["primary"], lambda: self._post("/api/control/play", {})).pack(side="left", padx=4)
        self._btn_small(row1, "Pausa", COLORS["secondary_btn"], lambda: self._post("/api/control/pause", {})).pack(side="left", padx=4)
        self._btn_small(row1, "Siguiente", COLORS["secondary_btn"], lambda: self._post("/api/control/next", {})).pack(side="left", padx=4)
        self._btn(row1, "Limpiar", COLORS["danger"], lambda: self._post("/api/control/clear", {})).pack(side="left", padx=4)

        row2 = ctk.CTkFrame(controls, fg_color=COLORS["panel"])
        row2.pack(fill="x", padx=12, pady=(0, 12))
        ctk.CTkLabel(row2, text="Volumen", text_color=COLORS["muted"]).pack(side="left")
        ctk.CTkSlider(row2, from_=0, to=100, variable=self.volume_var, height=16, progress_color=COLORS["primary"]).pack(side="left", fill="x", expand=True, padx=8)
        self._btn_small(row2, "Aplicar", COLORS["secondary_btn"], self.apply_volume).pack(side="left", padx=4)

        ctk.CTkLabel(row2, text="Calidad", text_color=COLORS["muted"]).pack(side="left", padx=(16, 6))
        ctk.CTkOptionMenu(row2, values=["auto", "baja", "media", "alta"], variable=self.quality_var, height=36).pack(side="left")
        self._btn_small(row2, "Aplicar", COLORS["secondary_btn"], self.apply_quality).pack(side="left", padx=4)

        self._section_label(frame, "cola")
        queue_container = ctk.CTkFrame(frame, fg_color=COLORS["panel"], corner_radius=12)
        queue_container.pack(fill="both", expand=True)

        self.queue_frame = ctk.CTkScrollableFrame(queue_container, fg_color=COLORS["panel"])
        self.queue_frame.pack(fill="both", expand=True, padx=12, pady=12)

        return frame

    def _build_config_section(self) -> ctk.CTkFrame:
        frame = ctk.CTkScrollableFrame(self.content_host, fg_color=COLORS["bg"])

        self._section_label(frame, "entorno")
        env_container = ctk.CTkFrame(frame, fg_color=COLORS["bg"])
        env_container.pack(fill="x", pady=(0, 12))

        env_top = ctk.CTkFrame(env_container, fg_color=COLORS["bg"])
        env_top.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(env_top, textvariable=self.env_status_hint_var, text_color=COLORS["muted"], font=("Segoe UI", 12)).pack(side="left")
        self.env_visibility_btn = self._btn_small(env_top, "", COLORS["secondary_btn"], self.toggle_env_visibility)
        self.env_visibility_btn.pack(side="right")

        env_box = ctk.CTkFrame(env_container, fg_color=COLORS["panel"], corner_radius=12)
        env_box.pack(fill="x")
        self.env_box = env_box

        env_header = ctk.CTkFrame(env_box, fg_color=COLORS["panel"])
        env_header.pack(fill="x", padx=12, pady=(12, 8))
        ctk.CTkLabel(env_header, text="Configuración inicial (.env)", text_color=COLORS["muted"], font=("Segoe UI", 12, "bold")).pack(side="left")
        self.toggle_env_btn = self._btn_small(env_header, "Mostrar", COLORS["secondary_btn"], self.toggle_env_panel)
        self.toggle_env_btn.pack(side="right")

        self.env_body = ctk.CTkFrame(env_box, fg_color=COLORS["panel"])
        self.env_body.pack(fill="x", padx=0, pady=(0, 8))

        self._env_row(self.env_body, "TELEGRAM_BOT_TOKEN", self.env_token_var, masked=True)
        self._env_row(self.env_body, "TELEGRAM_ALLOWED_CHAT_ID", self.env_chat_var)
        self._env_row(self.env_body, "TV_WEB_PORT", self.env_port_var)
        self._env_row(self.env_body, "TV_QUALITY_MODE", self.env_quality_var)

        env_actions = ctk.CTkFrame(self.env_body, fg_color=COLORS["panel"])
        env_actions.pack(fill="x", padx=12, pady=(0, 12))
        self._btn(env_actions, "Guardar .env", COLORS["primary"], self.save_env).pack(side="left", padx=4)
        self._btn_small(env_actions, "Exportar config", COLORS["secondary_btn"], self.export_config).pack(side="left", padx=4)
        self._btn_small(env_actions, "Importar config", COLORS["secondary_btn"], self.import_config).pack(side="left", padx=4)

        if self.env_collapsed:
            self.env_body.pack_forget()

        self._apply_env_visibility_policy()

        self._section_label(frame, "updates")
        upd = ctk.CTkFrame(frame, fg_color=COLORS["panel"], corner_radius=12)
        upd.pack(fill="x", pady=(0, 12))
        row = ctk.CTkFrame(upd, fg_color=COLORS["panel"])
        row.pack(fill="x", padx=12, pady=12)
        self._btn(row, "Buscar updates", COLORS["secondary_btn"], self.check_updates).pack(side="left", padx=4)
        self._btn(row, "Instalar updates", COLORS["primary"], self.apply_updates).pack(side="left", padx=4)

        self._section_label(frame, "logs")
        logs = ctk.CTkFrame(frame, fg_color=COLORS["panel"], corner_radius=12)
        logs.pack(fill="both", expand=True)

        logs_header = ctk.CTkFrame(logs, fg_color=COLORS["panel"])
        logs_header.pack(fill="x", padx=12, pady=(12, 0))
        ctk.CTkLabel(logs_header, text="Últimas 50 líneas", text_color=COLORS["muted"], font=("Segoe UI", 12, "bold")).pack(side="left")
        self.toggle_logs_btn = self._btn(logs_header, "Ocultar", COLORS["secondary_btn"], self.toggle_logs_panel)
        self.toggle_logs_btn.pack(side="right")

        self.logs_body = ctk.CTkFrame(logs, fg_color=COLORS["panel"])
        self.logs_body.pack(fill="both", expand=True, padx=12, pady=(8, 12))

        self.logs_text = Text(self.logs_body, height=16, bg=COLORS["bg"], fg=COLORS["text"], insertbackground=COLORS["text"], relief="flat")
        self.logs_text.pack(fill="both", expand=True, padx=0, pady=0)
        self.logs_text.tag_config("INFO", foreground="#34D399")
        self.logs_text.tag_config("WARNING", foreground="#F59E0B")
        self.logs_text.tag_config("ERROR", foreground="#EF4444")
        self._btn(logs, "Refrescar logs", COLORS["secondary_btn"], self.refresh_logs).pack(anchor="e", padx=12, pady=(0, 12))

        return frame

    def _env_row(self, parent, label: str, var: ctk.StringVar, masked: bool = False) -> None:
        row = ctk.CTkFrame(parent, fg_color=COLORS["panel"])
        row.pack(fill="x", padx=12, pady=(10, 0))
        ctk.CTkLabel(row, text=label, text_color=COLORS["muted"], width=220, anchor="w").pack(side="left")
        ctk.CTkEntry(
            row,
            textvariable=var,
            show="*" if masked else "",
            height=36,
            corner_radius=8,
            fg_color=COLORS["bg"],
            border_color=COLORS["line"],
            border_width=1,
            text_color=COLORS["text"],
        ).pack(side="left", fill="x", expand=True)

    def _btn(self, parent, text: str, color: str, command):
        return ctk.CTkButton(
            parent,
            text=text,
            command=command,
            height=36,
            corner_radius=8,
            fg_color=color,
            hover_color=COLORS["line"] if color != COLORS["danger"] else "#b91c1c",
            text_color=COLORS["text"],
            border_width=0,
            font=("Segoe UI", 13, "bold"),
        )

    def _btn_small(self, parent, text: str, color: str, command):
        return ctk.CTkButton(
            parent,
            text=text,
            command=command,
            height=32,
            corner_radius=8,
            fg_color=color,
            hover_color=COLORS["line"] if color != COLORS["danger"] else "#b91c1c",
            text_color=COLORS["text"],
            border_width=0,
            font=("Segoe UI", 12, "bold"),
        )

    def _show_section(self, section: str) -> None:
        self.active_section = section
        for key, current_frame in self.sections.items():
            if key == section:
                current_frame.grid()
                current_frame.lift()
            else:
                current_frame.grid_remove()
        frame = self.sections.get(section)
        if frame:
            frame.focus_set()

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
                self.service_pill_label.configure(fg_color="#0f766e")
            else:
                self.service_pill_label.configure(fg_color="#7f1d1d")

        if self.mirror_pill_label is not None:
            mirror = self.status_mirror.get().strip().lower()
            if "ejecut" in mirror:
                self.mirror_pill_label.configure(fg_color="#059669")
            else:
                self.mirror_pill_label.configure(fg_color="#475569")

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
        # --- Unified Restart Button ---
        restart_row = ctk.CTkFrame(frame, fg_color=COLORS["bg"])
        restart_row.pack(fill="x", pady=(0, 12))
        self._btn(
            restart_row,
            "Reiniciar sistema",
            COLORS["danger"],
            self._on_restart_system
        ).pack(side="left", padx=12, pady=8)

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
        url = self.url_var.get().strip()
        if not url:
            self._show_banner("Pega una URL primero")
            return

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
            except Exception:
                self.after(0, lambda: self._show_banner("Error inesperado en Auto Smart"))

        threading.Thread(target=worker, daemon=True).start()

    def auto_smart_only(self) -> None:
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
            self._show_banner(f"Playlist falló: {data.get('error', 'error')}")
            return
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
                self.last_state = data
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

                self._update_status_pills()
            else:
                if self.server_process is None or self.server_process.poll() is not None:
                    self.status_service.set("Detenido")
                    self._update_status_pills()
        except Exception:
            self._show_banner("Error leyendo estado")

    def _render_queue(self, queue: list) -> None:
        for child in self.queue_frame.winfo_children():
            child.destroy()

        if not queue:
            ctk.CTkLabel(self.queue_frame, text="(cola vacía)", text_color=COLORS["muted"], font=("Segoe UI", 13)).pack(anchor="w", padx=8, pady=8)
            return

        idx = 1
        for item in queue:
            title = str(item.get("title", "Video"))
            card = ctk.CTkFrame(self.queue_frame, fg_color=COLORS["bg"], corner_radius=10)
            card.pack(fill="x", pady=5, padx=2)
            card.queue_index = idx

            top = ctk.CTkFrame(card, fg_color=COLORS["bg"])
            top.pack(fill="x", padx=10, pady=(8, 4))

            ctk.CTkLabel(
                top,
                text=f"#{idx}",
                text_color=COLORS["text"],
                fg_color=COLORS["line"],
                corner_radius=999,
                font=("Segoe UI", 11, "bold"),
                padx=9,
                pady=3,
            ).pack(side="left")

            badge_text = "SIGUIENTE" if idx == 1 else "EN COLA"
            badge_color = "#0f766e" if idx == 1 else "#334155"
            ctk.CTkLabel(
                top,
                text=badge_text,
                text_color=COLORS["text"],
                fg_color=badge_color,
                corner_radius=999,
                font=("Segoe UI", 10, "bold"),
                padx=8,
                pady=3,
            ).pack(side="left", padx=(8, 0))

            ctk.CTkLabel(
                card,
                text=title[:120],
                text_color=COLORS["text"],
                anchor="w",
                justify="left",
                wraplength=930,
                font=("Segoe UI", 13),
            ).pack(fill="x", padx=10, pady=(0, 8))

            self._bind_queue_drag(card, idx)
            for w in card.winfo_children():
                w.queue_index = idx
                self._bind_queue_drag(w, idx)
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
                        data = json.loads(raw) if raw else {}
                        text = "fps_actual: {fps} | dropped: {drop} | queue: {queue} | latency: {lat}ms".format(
                            fps=data.get("fps_actual", "-"),
                            drop=data.get("frames_dropped", "-"),
                            queue=data.get("queue_size", "-"),
                            lat=data.get("latency_ms", "-"),
                        )
                except Exception:
                    text = None
                self.after(0, lambda t=text: self._apply_mirror_health_result(t))

            threading.Thread(target=worker, daemon=True).start()

        self.after(5000, self._poll_mirror_health)

    def _apply_mirror_health_result(self, text: str | None) -> None:
        self.mirror_poll_inflight = False
        if text:
            self.mirror_health_var.set(text)


def main() -> None:
    try:
        app = TvBotStudioApp()
        app.mainloop()
    except Exception:
        err = traceback.format_exc(limit=10)
        messagebox.showerror("TV Bot Studio", f"Error fatal iniciando GUI:\n{err}")


if __name__ == "__main__":
    main()
