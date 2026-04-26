import json
import re
import threading
import time
import traceback
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import requests
import yt_dlp
from bs4 import BeautifulSoup


BASE_DIR = Path(__file__).resolve().parent
DOMAIN_PROFILE_FILE = BASE_DIR / "resolver_domain_profiles.json"
_PROFILE_LOCK = threading.Lock()
_DOMAIN_PROFILES: dict[str, dict] = {}

KNOWN_YTDLP_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "vimeo.com",
    "dailymotion.com",
    "twitch.tv",
)

CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/135.0.0.0 Safari/537.36"
)


@dataclass
class ResolveResult:
    ok: bool
    direct_url: str = ""
    title: str = ""
    strategy: str = ""
    error: str = ""
    elapsed_ms: int = 0
    category: str = ""
    action: str = ""
    diagnostics: dict = field(default_factory=dict)


def _load_domain_profiles() -> None:
    global _DOMAIN_PROFILES
    with _PROFILE_LOCK:
        if _DOMAIN_PROFILES:
            return
        if not DOMAIN_PROFILE_FILE.exists():
            _DOMAIN_PROFILES = {}
            return
        try:
            raw = DOMAIN_PROFILE_FILE.read_text(encoding="utf-8")
            data = json.loads(raw)
            _DOMAIN_PROFILES = data if isinstance(data, dict) else {}
        except Exception:
            _DOMAIN_PROFILES = {}


def _save_domain_profiles() -> None:
    with _PROFILE_LOCK:
        payload = json.dumps(_DOMAIN_PROFILES, ensure_ascii=True, indent=2)
    tmp = DOMAIN_PROFILE_FILE.with_suffix(".json.tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(DOMAIN_PROFILE_FILE)


def _extract_domain(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower().strip()
    except Exception:
        return ""


def _ensure_profile(domain: str) -> dict:
    if not domain:
        return {"success": 0, "fail": 0, "strategies": {}, "updated_at": time.time(), "last_error": ""}
    _load_domain_profiles()
    with _PROFILE_LOCK:
        profile = _DOMAIN_PROFILES.get(domain)
        if isinstance(profile, dict):
            return profile
        profile = {"success": 0, "fail": 0, "strategies": {}, "updated_at": time.time(), "last_error": ""}
        _DOMAIN_PROFILES[domain] = profile
        return profile


def _record_outcome(domain: str, strategy: str, ok: bool, error: str = "") -> None:
    if not domain:
        return
    profile = _ensure_profile(domain)
    with _PROFILE_LOCK:
        if ok:
            profile["success"] = int(profile.get("success", 0)) + 1
        else:
            profile["fail"] = int(profile.get("fail", 0)) + 1
            profile["last_error"] = str(error)[:240]

        strategies = profile.get("strategies")
        if not isinstance(strategies, dict):
            strategies = {}
            profile["strategies"] = strategies

        stat = strategies.get(strategy)
        if not isinstance(stat, dict):
            stat = {"ok": 0, "fail": 0}
            strategies[strategy] = stat
        stat["ok" if ok else "fail"] = int(stat.get("ok" if ok else "fail", 0)) + 1
        profile["updated_at"] = time.time()

    try:
        _save_domain_profiles()
    except Exception:
        pass


def get_domain_profiles_snapshot(limit: int = 20) -> dict:
    _load_domain_profiles()
    rows = []
    with _PROFILE_LOCK:
        for domain, profile in _DOMAIN_PROFILES.items():
            if not isinstance(profile, dict):
                continue
            success = int(profile.get("success", 0))
            fail = int(profile.get("fail", 0))
            total = success + fail
            ratio = round((success / total) * 100.0, 1) if total else 0.0
            rows.append(
                {
                    "domain": domain,
                    "success": success,
                    "fail": fail,
                    "success_ratio": ratio,
                    "last_error": str(profile.get("last_error", "")),
                    "updated_at": float(profile.get("updated_at", 0.0)),
                    "strategies": profile.get("strategies", {}),
                }
            )
    rows.sort(key=lambda x: x.get("updated_at", 0.0), reverse=True)
    return {"domains": rows[: max(1, limit)]}


def classify_resolver_error(message: str) -> tuple[str, str]:
    text = (message or "").lower()
    if "drm" in text or "widevine" in text or "eme" in text:
        return "drm", "Contenido protegido por DRM. Usa Fallback Mirror."
    if "403" in text or "429" in text or "forbidden" in text:
        return "rate_limited", "Bloqueo temporal del proveedor. Reintenta en unos minutos."
    if "timeout" in text or "timed out" in text:
        return "timeout", "Tiempo de espera agotado. Reintenta o usa Fallback Mirror."
    if "geo" in text or "country" in text or "region" in text:
        return "geo_block", "Bloqueo regional detectado."
    if "playwright" in text:
        return "playwright_missing", "Instala Playwright para habilitar el nivel 3."
    if "no video" in text or "stream" in text:
        return "extraction", "No se pudo extraer URL de video válida."
    return "unknown", "Fallo no clasificado. Prueba Fallback Mirror."


def _is_known_ytdlp_domain(url: str) -> bool:
    host = _extract_domain(url)
    return any(d in host for d in KNOWN_YTDLP_DOMAINS)


def _requests_session(timeout_sec: float) -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": CHROME_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "es-ES,es;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": "https://www.google.com/",
            "Connection": "keep-alive",
        }
    )
    session.request = _wrap_timeout(session.request, timeout_sec)
    return session


def _wrap_timeout(fn, timeout_sec: float):
    def wrapped(method, url, **kwargs):
        kwargs.setdefault("timeout", timeout_sec)
        return fn(method, url, **kwargs)

    return wrapped


def _extract_urls_from_text(text: str) -> list[str]:
    pattern = r"https?://[^\s\"'<>]+"
    found = re.findall(pattern, text, flags=re.IGNORECASE)
    cleaned: list[str] = []
    seen: set[str] = set()
    for candidate in found:
        c = candidate.strip().rstrip("'\",)]\n\r")
        if c in seen:
            continue
        seen.add(c)
        cleaned.append(c)
    return cleaned


def _is_video_candidate(url: str) -> bool:
    low = url.lower()
    return ".m3u8" in low or ".mp4" in low or ".webm" in low


def _level1_ytdlp(url: str, timeout_sec: float) -> ResolveResult:
    start = time.perf_counter()
    browser_attempts = ["chrome", "firefox"]
    last_error = ""

    for browser in browser_attempts:
        ydl_opts = {
            "format": "best[ext=mp4]/best",
            "quiet": True,
            "noplaylist": True,
            "nocheckcertificate": True,
            "socket_timeout": timeout_sec,
            "user_agent": CHROME_UA,
            "extractor_args": {"youtube": {"player_client": ["android"]}},
            "cookiesfrombrowser": (browser,),
        }
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
            direct_url = str(info.get("url", "")).strip()
            if direct_url:
                return ResolveResult(
                    ok=True,
                    direct_url=direct_url,
                    title=str(info.get("title", "Video")),
                    strategy=f"level1_yt_dlp_{browser}",
                    elapsed_ms=int((time.perf_counter() - start) * 1000),
                )
            last_error = "yt-dlp sin URL directa"
        except Exception as exc:
            last_error = str(exc)

    return ResolveResult(
        ok=False,
        strategy="level1_yt_dlp",
        error=last_error or "yt-dlp fallo",
        elapsed_ms=int((time.perf_counter() - start) * 1000),
    )


def _level2_requests_bs4(url: str, timeout_sec: float) -> ResolveResult:
    start = time.perf_counter()
    try:
        session = _requests_session(timeout_sec)
        response = session.get(url)
        response.raise_for_status()
        html_text = response.text
        soup = BeautifulSoup(html_text, "html.parser")

        candidates: list[str] = []

        for video in soup.find_all("video"):
            for attr in ("src", "data-src", "data-video-url", "data-stream"):
                value = video.get(attr)
                if value:
                    full = urllib.parse.urljoin(url, str(value))
                    candidates.append(full)
            for source in video.find_all("source"):
                src = source.get("src") or source.get("data-src")
                if src:
                    candidates.append(urllib.parse.urljoin(url, str(src)))

        for tag in soup.find_all(True):
            for attr in ("data-src", "data-video-url", "data-stream"):
                value = tag.get(attr)
                if value:
                    candidates.append(urllib.parse.urljoin(url, str(value)))

        for script in soup.find_all("script"):
            text = script.string or script.get_text(" ", strip=False) or ""
            if not text:
                continue
            for found in _extract_urls_from_text(text):
                if _is_video_candidate(found):
                    candidates.append(found)

        dedup: list[str] = []
        seen: set[str] = set()
        for candidate in candidates:
            if candidate in seen:
                continue
            seen.add(candidate)
            dedup.append(candidate)

        for candidate in dedup:
            if _is_video_candidate(candidate):
                return ResolveResult(
                    ok=True,
                    direct_url=candidate,
                    title="Video (level2)",
                    strategy="level2_requests_bs4",
                    elapsed_ms=int((time.perf_counter() - start) * 1000),
                )

        return ResolveResult(
            ok=False,
            strategy="level2_requests_bs4",
            error="No video URL encontrada en HTML/scripts",
            elapsed_ms=int((time.perf_counter() - start) * 1000),
        )
    except Exception as exc:
        return ResolveResult(
            ok=False,
            strategy="level2_requests_bs4",
            error=str(exc),
            elapsed_ms=int((time.perf_counter() - start) * 1000),
        )


def _level3_playwright(url: str, timeout_sec: float) -> ResolveResult:
    start = time.perf_counter()
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return ResolveResult(
            ok=False,
            strategy="level3_playwright",
            error="playwright no instalado",
            elapsed_ms=int((time.perf_counter() - start) * 1000),
        )

    try:
        captured: list[str] = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(user_agent=CHROME_UA)
            page = context.new_page()

            def on_response(resp):
                try:
                    resp_url = resp.url
                    if not _is_video_candidate(resp_url):
                        return
                    headers = resp.headers or {}
                    length = int(headers.get("content-length", "0") or "0")
                    if length >= 100 * 1024:
                        captured.append(resp_url)
                except Exception:
                    return

            page.on("response", on_response)
            page.goto(url, wait_until="domcontentloaded", timeout=int(timeout_sec * 1000))
            page.wait_for_timeout(4000)
            context.close()
            browser.close()

        if captured:
            return ResolveResult(
                ok=True,
                direct_url=captured[0],
                title="Video (level3)",
                strategy="level3_playwright",
                elapsed_ms=int((time.perf_counter() - start) * 1000),
            )

        return ResolveResult(
            ok=False,
            strategy="level3_playwright",
            error="No se capturo stream valido en red",
            elapsed_ms=int((time.perf_counter() - start) * 1000),
        )
    except Exception as exc:
        return ResolveResult(
            ok=False,
            strategy="level3_playwright",
            error=str(exc),
            elapsed_ms=int((time.perf_counter() - start) * 1000),
        )


def resolve_auto_smart(url: str, timeout_per_level: float = 15.0) -> ResolveResult:
    start = time.perf_counter()
    diagnostics = {"level1": {}, "level2": {}, "level3": {}, "known_platform": False}
    domain = _extract_domain(url)

    try:
        level1 = _level1_ytdlp(url, timeout_sec=timeout_per_level)
        diagnostics["level1"] = {
            "ok": level1.ok,
            "strategy": level1.strategy,
            "error": level1.error,
            "elapsed_ms": level1.elapsed_ms,
        }
        if level1.ok:
            level1.elapsed_ms = int((time.perf_counter() - start) * 1000)
            level1.diagnostics = diagnostics
            _record_outcome(domain, level1.strategy, True)
            return level1
        _record_outcome(domain, level1.strategy, False, level1.error)

        if _is_known_ytdlp_domain(url):
            diagnostics["known_platform"] = True
            fail = ResolveResult(
                ok=False,
                strategy="auto_smart",
                error=f"Nivel 1 falló en plataforma conocida: {level1.error}",
                elapsed_ms=int((time.perf_counter() - start) * 1000),
                diagnostics=diagnostics,
            )
            fail.category, fail.action = classify_resolver_error(fail.error)
            return fail

        level2 = _level2_requests_bs4(url, timeout_sec=timeout_per_level)
        diagnostics["level2"] = {
            "ok": level2.ok,
            "strategy": level2.strategy,
            "error": level2.error,
            "elapsed_ms": level2.elapsed_ms,
        }
        if level2.ok:
            level2.elapsed_ms = int((time.perf_counter() - start) * 1000)
            level2.diagnostics = diagnostics
            _record_outcome(domain, level2.strategy, True)
            return level2
        _record_outcome(domain, level2.strategy, False, level2.error)

        level3 = _level3_playwright(url, timeout_sec=timeout_per_level)
        diagnostics["level3"] = {
            "ok": level3.ok,
            "strategy": level3.strategy,
            "error": level3.error,
            "elapsed_ms": level3.elapsed_ms,
        }
        if level3.ok:
            level3.elapsed_ms = int((time.perf_counter() - start) * 1000)
            level3.diagnostics = diagnostics
            _record_outcome(domain, level3.strategy, True)
            return level3
        _record_outcome(domain, level3.strategy, False, level3.error)

        combined_error = (
            f"Nivel1: {level1.error} | "
            f"Nivel2: {level2.error} | "
            f"Nivel3: {level3.error}"
        )
        result = ResolveResult(
            ok=False,
            strategy="auto_smart",
            error=combined_error,
            elapsed_ms=int((time.perf_counter() - start) * 1000),
            diagnostics=diagnostics,
        )
        result.category, result.action = classify_resolver_error(combined_error)
        return result
    except Exception as exc:
        tb = traceback.format_exc(limit=6)
        result = ResolveResult(
            ok=False,
            strategy="auto_smart",
            error=f"Excepcion: {exc}",
            elapsed_ms=int((time.perf_counter() - start) * 1000),
            diagnostics={**diagnostics, "traceback": tb},
        )
        result.category, result.action = classify_resolver_error(str(exc))
        return result


# Compatibilidad con el resto del proyecto

def resolve_direct_parallel(url: str, timeout_sec: float = 12.0) -> ResolveResult:
    return resolve_auto_smart(url, timeout_per_level=max(8.0, timeout_sec))


def resolve_direct_sequential(url: str) -> ResolveResult:
    return resolve_auto_smart(url, timeout_per_level=15.0)
