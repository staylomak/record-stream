"""
core/utils.py
Funciones auxiliares compartidas por todo el proyecto:
- Logging centralizado
- Sanitizado de nombres de archivo
- Chequeo de espacio en disco
- Chequeo de estado "en vivo" usando streamlink como subproceso (--json)
"""

import json
import logging
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
def setup_logger(name: str) -> logging.Logger:
    """Crea un logger consistente para todos los módulos."""
    logger = logging.getLogger(name)
    if logger.handlers:  # evita handlers duplicados si se llama varias veces
        return logger
    logger.setLevel(logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    fmt = logging.Formatter(
        "[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    handler.setFormatter(fmt)
    logger.addHandler(handler)
    return logger


log = setup_logger("utils")


# ---------------------------------------------------------------------------
# Nombres de archivo
# ---------------------------------------------------------------------------
def sanitize_filename(name: str) -> str:
    """Elimina caracteres no válidos para nombres de archivo multiplataforma."""
    name = re.sub(r'[\\/*?:"<>|]', "", name)
    name = name.strip().replace(" ", "_")
    return name[:150] if name else "sin_titulo"


def build_filename(platform: str, channel: str, title: str, ext: str = "mkv") -> str:
    """
    Genera el nombre de archivo según la plantilla:
    {fecha}_{plataforma}_{canal}_{titulo_stream}.mkv
    """
    fecha = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    titulo = sanitize_filename(title or "sin_titulo")
    canal = sanitize_filename(channel)
    return f"{fecha}_{platform}_{canal}_{titulo}.{ext}"


# ---------------------------------------------------------------------------
# Espacio en disco
# ---------------------------------------------------------------------------
def check_disk_space(path: str, min_free_gb: float = 5.0) -> bool:
    """
    Verifica que haya al menos `min_free_gb` GB libres en el disco
    donde se ubica `path`. Devuelve True si hay espacio suficiente.
    """
    Path(path).mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(path)
    free_gb = usage.free / (1024 ** 3)
    if free_gb < min_free_gb:
        log.warning(
            f"Espacio en disco insuficiente: {free_gb:.2f} GB libres "
            f"(mínimo requerido: {min_free_gb} GB) en {path}"
        )
        return False
    return True


# ---------------------------------------------------------------------------
# Estado en vivo / metadata del stream
# ---------------------------------------------------------------------------
PLATFORM_URLS = {
    "twitch": "https://twitch.tv/{channel}",
    "kick": "https://kick.com/{channel}",
}


def get_channel_url(platform: str, channel: str) -> str:
    if platform not in PLATFORM_URLS:
        raise ValueError(f"Plataforma no soportada: {platform}")
    return PLATFORM_URLS[platform].format(channel=channel)


def get_stream_status(platform: str, channel: str, timeout: int = 15) -> dict:
    """
    Usa `streamlink --json <url>` para saber si el canal está en vivo y
    obtener metadata básica (título si está disponible).
    Devuelve dict: {"live": bool, "title": str}
    """
    url = get_channel_url(platform, channel)
    try:
        result = subprocess.run(
            ["streamlink", "--json", url],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if result.returncode != 0 or not result.stdout.strip():
            return {"live": False, "title": ""}

        data = json.loads(result.stdout)
        # Si streamlink devuelve streams disponibles, está en vivo
        streams = data.get("streams", {})
        if not streams:
            return {"live": False, "title": ""}

        # El título no siempre viene en el JSON de streamlink; se intenta
        # extraer de metadata.title si el plugin lo expone.
        title = data.get("metadata", {}).get("title", "") or ""
        return {"live": True, "title": title}

    except subprocess.TimeoutExpired:
        log.warning(f"Timeout consultando estado de {channel} ({platform})")
        return {"live": False, "title": ""}
    except (json.JSONDecodeError, FileNotFoundError) as e:
        log.error(f"Error consultando streamlink para {channel}: {e}")
        return {"live": False, "title": ""}


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def streamlink_available() -> bool:
    return shutil.which("streamlink") is not None
