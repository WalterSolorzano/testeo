import asyncio
import json
import os
import signal
import subprocess
import time
from pathlib import Path

from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes
import telegram


BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
SERVER_SCRIPT = BASE_DIR / "tvbot_server.py"
SERVER_PID_FILE = BASE_DIR / "tvbot_server.pid"
PENDING_STARTUP_FILE = BASE_DIR / "tvbot_startup_request.json"


def load_env_from_file(path: Path) -> None:
    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False

    try:
        if os.name == "nt":
            subprocess.check_output(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV"], text=True)
            output = subprocess.check_output(["tasklist", "/FI", f"PID eq {pid}"], text=True)
            return str(pid) in output
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def read_server_pid() -> int | None:
    if not SERVER_PID_FILE.exists():
        return None
    try:
        return int(SERVER_PID_FILE.read_text(encoding="utf-8").strip())
    except Exception:
        return None


def server_running() -> bool:
    pid = read_server_pid()
    return bool(pid and is_pid_running(pid))


def launch_server_detached() -> None:
    if not SERVER_SCRIPT.exists():
        raise RuntimeError("No se encontro tvbot_server.py")

    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )

    subprocess.Popen(
        [os.sys.executable, str(SERVER_SCRIPT)],
        cwd=str(BASE_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )


def store_pending_startup_request(action: str, url: str = "") -> None:
    payload = {
        "action": action,
        "url": url,
        "created_at": time.time(),
    }
    PENDING_STARTUP_FILE.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")


def stop_server_process() -> bool:
    pid = read_server_pid()
    if not pid:
        return False

    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], check=False, capture_output=True)
        else:
            os.kill(pid, signal.SIGTERM)
        return True
    except Exception:
        return False


async def stop_after_handoff(application) -> None:
    await asyncio.sleep(1.2)
    await application.stop()


def build_listener_app(token: str, allowed_chat_id: int | None):
    app = ApplicationBuilder().token(token).build()

    def allowed(update: Update) -> bool:
        if allowed_chat_id is None:
            return True
        if not update.effective_chat:
            return False
        return update.effective_chat.id == allowed_chat_id

    async def ensure_auth(update: Update) -> bool:
        if allowed(update):
            return True
        if update.message:
            await update.message.reply_text("Este bot no esta autorizado para este chat.")
        return False

    async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await ensure_auth(update):
            return
        await update.message.reply_text(
            "Listener activo. Comandos: /play /activar /detenerpc /estadopc /off [segundos] /canceloff\n"
            "Cuando ejecutes /activar, este listener cede el control al bot principal."
        )

    async def estado_pc_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await ensure_auth(update):
            return
        running = server_running()
        await update.message.reply_text("Servidor TV: activo" if running else "Servidor TV: detenido")

    async def activar_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await ensure_auth(update):
            return
        if server_running():
            await update.message.reply_text("El servidor ya esta activo.")
            return

        try:
            launch_server_detached()
        except Exception as exc:
            await update.message.reply_text(f"No se pudo activar el servidor: {exc}")
            return

        await update.message.reply_text(
            "Activando servidor TV.\n"
            "Este listener se cerrara para ceder el token al bot principal."
        )
        asyncio.create_task(stop_after_handoff(context.application))

    async def play_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await ensure_auth(update):
            return

        url = ""
        if context.args:
            url = context.args[0].strip()
            if not url.startswith(("http://", "https://")):
                await update.message.reply_text("Uso: /play o /play URL")
                return

        try:
            store_pending_startup_request("play_url" if url else "play_resume", url)
            launch_server_detached()
        except Exception as exc:
            await update.message.reply_text(f"No se pudo iniciar el servidor: {exc}")
            return

        await update.message.reply_text(
            "Activando servidor TV para reproducir el comando play.\n"
            "Este listener se cerrara para ceder el token al bot principal."
        )
        asyncio.create_task(stop_after_handoff(context.application))

    async def detener_pc_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await ensure_auth(update):
            return
        stopped = stop_server_process()
        if stopped:
            await update.message.reply_text("Se envio orden de cierre al servidor TV.")
        else:
            await update.message.reply_text("No habia servidor activo para detener.")

    async def off_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await ensure_auth(update):
            return

        seconds = 5
        if context.args:
            try:
                seconds = max(0, int(context.args[0]))
            except ValueError:
                await update.message.reply_text("Uso: /off [segundos]")
                return

        await update.message.reply_text(f"Apagando PC en {seconds}s...")

        def shutdown_host() -> None:
            try:
                if os.name == "nt":
                    subprocess.Popen(["shutdown", "/s", "/t", str(seconds), "/f"], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                else:
                    minutes = max(0, int((seconds + 59) / 60))
                    subprocess.Popen(["shutdown", "-h", f"+{minutes}"])
            except Exception:
                pass

        asyncio.create_task(stop_after_handoff(context.application))
        shutdown_host()

    async def canceloff_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await ensure_auth(update):
            return
        try:
            if os.name == "nt":
                subprocess.Popen(["shutdown", "/a"], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                await update.message.reply_text("Apagado programado cancelado.")
            else:
                await update.message.reply_text("/canceloff no soportado en este sistema.")
        except Exception as exc:
            await update.message.reply_text(f"No se pudo cancelar apagado: {exc}")

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("activar", activar_cmd))
    app.add_handler(CommandHandler("play", play_cmd))
    app.add_handler(CommandHandler("estadopc", estado_pc_cmd))
    app.add_handler(CommandHandler("detenerpc", detener_pc_cmd))
    app.add_handler(CommandHandler("off", off_cmd))
    app.add_handler(CommandHandler("canceloff", canceloff_cmd))

    return app


def main() -> None:
    load_env_from_file(ENV_FILE)

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("Falta TELEGRAM_BOT_TOKEN en .env")

    allowed_chat_raw = os.getenv("TELEGRAM_ALLOWED_CHAT_ID", "").strip()
    allowed_chat_id = int(allowed_chat_raw) if allowed_chat_raw else None

    print("Listener Telegram activo. Comandos: /activar /play /detenerpc /estadopc /off [segundos] /canceloff")

    while True:
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            app = build_listener_app(token, allowed_chat_id)
            app.run_polling(close_loop=True)
            break
        except telegram.error.Conflict as exc:
            # This means another bot instance is using the same token (webhook/polling conflict).
            print("Listener abortado: conflicto de getUpdates (otro proceso usa este bot token).")
            print("Asegurate de que no haya otra instancia del bot ejecutandose y reintenta.")
            raise SystemExit(1)
        except Exception as exc:
            print(f"Listener fallo: {exc}. Reintentando en 3s...")
            time.sleep(3)


if __name__ == "__main__":
    main()
