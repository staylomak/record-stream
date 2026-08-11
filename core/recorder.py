"""
core/recorder.py
Maneja la descarga de video con streamlink, la reconexión adaptativa ante
caídas de stream, y el post-procesamiento (unión de fragmentos + muxeo
de subtítulos) usando ffmpeg.
"""

import subprocess
import time
from pathlib import Path
from typing import Callable, Optional

from core.utils import (
    build_filename,
    check_disk_space,
    ffmpeg_available,
    get_channel_url,
    setup_logger,
    streamlink_available,
)

log = setup_logger("recorder")


class StreamRecorder:
    """
    Graba un stream usando streamlink como subproceso, reconectando
    automáticamente si el stream se cae y vuelve dentro de una ventana
    de tiempo razonable (pensado para transmisiones IRL con cortes).
    """

    def __init__(
        self,
        platform: str,
        channel: str,
        quality: str = "best",
        output_dir: str = "./grabaciones",
        min_free_gb: float = 5.0,
        reconnect_wait: int = 20,
        max_reconnect_attempts: int = 30,
        on_event: Optional[Callable[[str, str], None]] = None,
    ):
        self.platform = platform
        self.channel = channel
        self.quality = quality
        self.output_dir = Path(output_dir) / platform / channel
        self.min_free_gb = min_free_gb
        self.reconnect_wait = reconnect_wait
        self.max_reconnect_attempts = max_reconnect_attempts
        # callback opcional para notificar eventos: on_event(evento, mensaje)
        self.on_event = on_event or (lambda evento, mensaje: None)

        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.fragments: list[Path] = []
        self._stop_requested = False

    def stop(self):
        """Permite pedir la detención desde otro hilo (ej. señal del daemon)."""
        self._stop_requested = True

    # ------------------------------------------------------------------
    # Grabación principal
    # ------------------------------------------------------------------
    def record(self, stream_title: str = "") -> Optional[Path]:
        """
        Graba el stream completo, incluyendo reconexiones. Devuelve la ruta
        del archivo final (ya unido) o None si no se pudo grabar nada.
        """
        if not streamlink_available():
            log.error("streamlink no está instalado o no está en el PATH.")
            return None

        base_name = build_filename(self.platform, self.channel, stream_title, ext="mkv")
        base_name_no_ext = base_name.rsplit(".", 1)[0]

        attempt = 0
        self.fragments = []

        self.on_event("recording_start", f"Iniciando grabación de {self.channel} ({self.platform})")

        while not self._stop_requested and attempt <= self.max_reconnect_attempts:
            if not check_disk_space(str(self.output_dir), self.min_free_gb):
                self.on_event(
                    "disk_low",
                    f"Espacio en disco insuficiente para {self.channel}, deteniendo grabación.",
                )
                break

            fragment_path = self.output_dir / f"{base_name_no_ext}_part{attempt + 1}.mkv"
            log.info(f"Grabando fragmento {attempt + 1}: {fragment_path.name}")

            exit_code = self._run_streamlink(fragment_path)

            if fragment_path.exists() and fragment_path.stat().st_size > 0:
                self.fragments.append(fragment_path)
            else:
                # No se generó nada útil en este intento; no cuenta como fragmento
                if fragment_path.exists():
                    fragment_path.unlink(missing_ok=True)

            if self._stop_requested:
                break

            if exit_code == 0:
                # streamlink terminó limpio -> el stream finalizó normalmente
                log.info(f"Stream de {self.channel} finalizado normalmente.")
                break

            # Código distinto de 0 => probable caída de stream. Intentamos reconectar.
            attempt += 1
            self.on_event(
                "stream_down",
                f"Stream de {self.channel} caído. Reintentando en {self.reconnect_wait}s "
                f"(intento {attempt}/{self.max_reconnect_attempts})",
            )
            time.sleep(self.reconnect_wait)

        if not self.fragments:
            log.warning(f"No se generó ningún fragmento válido para {self.channel}.")
            return None

        final_path = self.output_dir / base_name
        if len(self.fragments) == 1:
            self.fragments[0].rename(final_path)
        else:
            final_path = self._merge_fragments(self.fragments, self.output_dir / base_name)

        self.on_event("recording_done", f"Descarga completada: {final_path.name}")
        return final_path

    # ------------------------------------------------------------------
    # Subproceso de streamlink
    # ------------------------------------------------------------------
    def _run_streamlink(self, output_path: Path) -> int:
        """Lanza streamlink apuntando a un archivo, espera a que termine."""
        url = get_channel_url(self.platform, self.channel)
        cmd = [
            "streamlink",
            url,
            self.quality,
            "-o", str(output_path),
            "--hls-live-restart",       # intenta comenzar desde el inicio del buffer disponible
            "--retry-streams", "5",     # reintentos internos de streamlink al resolver el stream
            "--retry-max", "3",
            "--stream-timeout", "60",
        ]
        try:
            process = subprocess.run(cmd)
            return process.returncode
        except FileNotFoundError:
            log.error("No se encontró el binario 'streamlink'.")
            return 1
        except KeyboardInterrupt:
            self._stop_requested = True
            return 1

    # ------------------------------------------------------------------
    # Post-procesamiento: unir fragmentos
    # ------------------------------------------------------------------
    def _merge_fragments(self, fragments: list[Path], final_path: Path) -> Path:
        """
        Une varios .mkv generados por reconexiones en un único archivo final,
        usando el demuxer "concat" de ffmpeg (sin recodificar).
        """
        if not ffmpeg_available():
            log.warning(
                "ffmpeg no está disponible: se deja el último fragmento como archivo "
                "final y el resto quedan sueltos en el directorio de salida."
            )
            fragments[-1].rename(final_path)
            return final_path

        list_file = self.output_dir / "concat_list.txt"
        with open(list_file, "w", encoding="utf-8") as f:
            for frag in fragments:
                # ffmpeg concat requiere rutas escapadas
                f.write(f"file '{frag.resolve().as_posix()}'\n")

        cmd = [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0",
            "-i", str(list_file),
            "-c", "copy",
            str(final_path),
        ]
        log.info(f"Uniendo {len(fragments)} fragmentos en {final_path.name}...")
        result = subprocess.run(cmd, capture_output=True, text=True)

        if result.returncode != 0:
            log.error(f"Error uniendo fragmentos: {result.stderr[-500:]}")
            # fallback: dejar el primer fragmento como archivo final
            fragments[0].rename(final_path)
        else:
            # limpieza de fragmentos individuales tras unión exitosa
            for frag in fragments:
                frag.unlink(missing_ok=True)
            list_file.unlink(missing_ok=True)

        return final_path

    # ------------------------------------------------------------------
    # Muxeo de subtítulos (chat convertido a .srt/.ass) dentro del .mkv final
    # ------------------------------------------------------------------
    @staticmethod
    def mux_subtitles(video_path: Path, subtitle_path: Path, track_name: str = "Chat") -> Path:
        """
        Incrusta un archivo de subtítulos (.srt o .ass) como pista opcional
        dentro del .mkv, sin recodificar el video. Devuelve la ruta resultante
        (sobrescribe el original con la versión muxeada).
        """
        if not ffmpeg_available():
            log.warning("ffmpeg no disponible: no se pudo incrustar el chat como subtítulo.")
            return video_path
        if not subtitle_path.exists():
            log.warning(f"Archivo de subtítulos no encontrado: {subtitle_path}")
            return video_path

        tmp_output = video_path.with_suffix(".muxed.mkv")
        cmd = [
            "ffmpeg", "-y",
            "-i", str(video_path),
            "-i", str(subtitle_path),
            "-map", "0", "-map", "1",
            "-c", "copy",
            "-metadata:s:s:0", f"title={track_name}",
            "-disposition:s:0", "0",  # pista opcional, no forzada
            str(tmp_output),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            log.error(f"Error incrustando subtítulos: {result.stderr[-500:]}")
            return video_path

        tmp_output.replace(video_path)
        log.info(f"Chat incrustado como subtítulo opcional en {video_path.name}")
        return video_path
