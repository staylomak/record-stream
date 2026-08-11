"""
main.py
Entrypoint de la herramienta. Soporta dos modos:

1) CLI puntual:
   python main.py -c ohnepixel -p twitch -q best

2) Modo daemon (monitoreo continuo de múltiples canales vía config.yaml):
   python main.py --daemon --config config.yaml
"""

import argparse
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from core.chat import create_chat_recorder, json_chat_to_srt
from core.notifier import Notifier
from core.recorder import StreamRecorder
from core.utils import get_stream_status, setup_logger

log = setup_logger("main")

_shutdown_requested = False


def _handle_sigint(signum, frame):
    global _shutdown_requested
    log.info("Señal de interrupción recibida, deteniendo grabaciones en curso...")
    _shutdown_requested = True


signal.signal(signal.SIGINT, _handle_sigint)
signal.signal(signal.SIGTERM, _handle_sigint)


# ---------------------------------------------------------------------------
# Lógica compartida: graba un canal de principio a fin (video + chat)
# ---------------------------------------------------------------------------
def record_channel_session(
    platform: str,
    channel: str,
    quality: str,
    output_dir: str,
    min_free_gb: float,
    reconnect_wait: int,
    max_reconnect_attempts: int,
    notifier: Notifier,
    capture_chat: bool = True,
    embed_chat: bool = True,
):
    status = get_stream_status(platform, channel)
    stream_title = status.get("title", "")

    recorder = StreamRecorder(
        platform=platform,
        channel=channel,
        quality=quality,
        output_dir=output_dir,
        min_free_gb=min_free_gb,
        reconnect_wait=reconnect_wait,
        max_reconnect_attempts=max_reconnect_attempts,
        on_event=lambda evento, msg: notifier.notify(evento, msg),
    )

    chat_recorder = None
    chat_json_path = None
    if capture_chat:
        chat_json_path = recorder.output_dir / f"chat_{channel}_{int(time.time())}.json"
        chat_recorder = create_chat_recorder(platform, channel, chat_json_path)
        chat_recorder.start()

    final_video = recorder.record(stream_title=stream_title)

    if chat_recorder:
        chat_recorder.stop()

    if final_video and chat_recorder and chat_json_path and chat_json_path.exists():
        srt_path = final_video.with_suffix(".srt")
        json_chat_to_srt(chat_json_path, srt_path)
        if embed_chat:
            StreamRecorder.mux_subtitles(final_video, srt_path, track_name="Chat")

    return final_video


# ---------------------------------------------------------------------------
# Modo CLI puntual
# ---------------------------------------------------------------------------
def run_single(args):
    notifier = Notifier(
        discord_webhook_url=args.discord_webhook or "",
        telegram_bot_token=args.telegram_token or "",
        telegram_chat_id=args.telegram_chat_id or "",
        enabled=bool(args.discord_webhook or args.telegram_token),
    )

    status = get_stream_status(args.platform, args.channel)
    if not status["live"]:
        log.info(f"{args.channel} ({args.platform}) no está en vivo actualmente. "
                  f"Esperando a que inicie (Ctrl+C para cancelar)...")
        while not status["live"] and not _shutdown_requested:
            time.sleep(args.check_interval)
            status = get_stream_status(args.platform, args.channel)

    if _shutdown_requested:
        return

    record_channel_session(
        platform=args.platform,
        channel=args.channel,
        quality=args.quality,
        output_dir=args.output_dir,
        min_free_gb=args.min_free_gb,
        reconnect_wait=args.reconnect_wait,
        max_reconnect_attempts=args.max_reconnect_attempts,
        notifier=notifier,
        capture_chat=not args.no_chat,
        embed_chat=not args.no_embed_chat,
    )


# ---------------------------------------------------------------------------
# Modo daemon: monitorea múltiples canales definidos en config.yaml
# ---------------------------------------------------------------------------
def load_config(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def monitor_channel_loop(channel_cfg: dict, global_cfg: dict, notifier: Notifier):
    platform = channel_cfg["platform"]
    channel = channel_cfg["channel"]
    check_interval = global_cfg.get("check_interval_seconds", 60)

    log.info(f"Monitoreando {channel} ({platform}) cada {check_interval}s...")

    while not _shutdown_requested:
        status = get_stream_status(platform, channel)
        if status["live"]:
            log.info(f"{channel} ({platform}) está en vivo. Iniciando grabación.")
            try:
                record_channel_session(
                    platform=platform,
                    channel=channel,
                    quality=channel_cfg.get("quality", global_cfg.get("default_quality", "best")),
                    output_dir=global_cfg.get("output_dir", "./grabaciones"),
                    min_free_gb=global_cfg.get("min_free_gb", 5.0),
                    reconnect_wait=global_cfg.get("reconnect_wait_seconds", 20),
                    max_reconnect_attempts=global_cfg.get("max_reconnect_attempts", 30),
                    notifier=notifier,
                    capture_chat=channel_cfg.get("capture_chat", True),
                    embed_chat=channel_cfg.get("embed_chat", True),
                )
            except Exception as e:
                log.error(f"Error grabando {channel} ({platform}): {e}")
                notifier.notify("error", f"Error grabando {channel} ({platform}): {e}")
        else:
            time.sleep(check_interval)


def run_daemon(args):
    config = load_config(args.config)
    global_cfg = config.get("global", {})
    channels_cfg = config.get("channels", [])

    if not channels_cfg:
        log.error("El config.yaml no define ningún canal en 'channels'.")
        sys.exit(1)

    notifier_cfg = config.get("notifications", {})
    notifier = Notifier(
        discord_webhook_url=notifier_cfg.get("discord_webhook_url", ""),
        telegram_bot_token=notifier_cfg.get("telegram_bot_token", ""),
        telegram_chat_id=notifier_cfg.get("telegram_chat_id", ""),
        enabled=notifier_cfg.get("enabled", True),
    )

    log.info(f"Iniciando modo daemon con {len(channels_cfg)} canal(es)...")

    with ThreadPoolExecutor(max_workers=len(channels_cfg)) as executor:
        futures = [
            executor.submit(monitor_channel_loop, ch_cfg, global_cfg, notifier)
            for ch_cfg in channels_cfg
        ]
        try:
            while not _shutdown_requested:
                time.sleep(1)
        finally:
            log.info("Cerrando daemon, esperando hilos activos...")
            for f in futures:
                f.cancel()


# ---------------------------------------------------------------------------
# Argumentos CLI
# ---------------------------------------------------------------------------
def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Herramienta de descarga automática de directos y chats de Twitch/Kick."
    )
    parser.add_argument("-c", "--channel", help="Canal a grabar (modo CLI puntual)")
    parser.add_argument("-p", "--platform", choices=["twitch", "kick"], help="Plataforma")
    parser.add_argument("-q", "--quality", default="best", help="Calidad del stream (default: best)")
    parser.add_argument("-o", "--output-dir", default="./grabaciones", help="Directorio de salida")
    parser.add_argument("--min-free-gb", type=float, default=5.0, help="Espacio mínimo libre en disco (GB)")
    parser.add_argument("--reconnect-wait", type=int, default=20, help="Segundos entre reintentos de reconexión")
    parser.add_argument("--max-reconnect-attempts", type=int, default=30, help="Máximo de reintentos de reconexión")
    parser.add_argument("--check-interval", type=int, default=60, help="Segundos entre chequeos de estado en vivo")
    parser.add_argument("--no-chat", action="store_true", help="Desactiva la captura de chat")
    parser.add_argument("--no-embed-chat", action="store_true", help="No incrusta el chat como subtítulo en el .mkv")
    parser.add_argument("--discord-webhook", default="", help="URL de webhook de Discord para notificaciones")
    parser.add_argument("--telegram-token", default="", help="Token del bot de Telegram")
    parser.add_argument("--telegram-chat-id", default="", help="Chat ID de Telegram")

    parser.add_argument("--daemon", action="store_true", help="Ejecuta en modo daemon (multi-canal, config.yaml)")
    parser.add_argument("--config", default="config.yaml", help="Ruta al archivo config.yaml (modo daemon)")
    return parser


def main():
    parser = build_arg_parser()
    args = parser.parse_args()

    if args.daemon:
        run_daemon(args)
    else:
        if not args.channel or not args.platform:
            parser.error("En modo CLI puntual son obligatorios -c/--channel y -p/--platform.")
        run_single(args)


if __name__ == "__main__":
    main()
