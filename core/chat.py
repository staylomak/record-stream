"""
core/chat.py
Captura el chat en vivo mientras se graba el stream y lo guarda como JSON
con timestamps. Incluye conversión a .srt para incrustar como subtítulo.

Twitch: se conecta de forma anónima al IRC de Twitch (justinfanXXXXX),
        no requiere token ni login.
Kick:   Kick no tiene un protocolo público estable; este módulo usa la
        API pública de Kick para resolver el chatroom_id y se conecta al
        websocket de Pusher que Kick utiliza. Al ser una API no oficial,
        puede requerir ajustes si Kick cambia su infraestructura.
"""

import json
import random
import re
import socket
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import requests

from core.utils import setup_logger

log = setup_logger("chat")

try:
    import websocket  # websocket-client
except ImportError:  # se valida también en requirements.txt
    websocket = None


class ChatRecorder:
    """Clase base con la interfaz común y el guardado a JSON."""

    def __init__(self, channel: str, output_path: Path):
        self.channel = channel
        self.output_path = output_path
        self.messages: list[dict] = []
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.start_time: Optional[datetime] = None

    def start(self):
        self.start_time = datetime.now()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=10)
        self._save_json()

    def _add_message(self, username: str, text: str):
        self.messages.append({
            "timestamp": datetime.now().isoformat(),
            "seconds_from_start": round(
                (datetime.now() - self.start_time).total_seconds(), 2
            ) if self.start_time else 0,
            "username": username,
            "message": text,
        })

    def _save_json(self):
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.output_path, "w", encoding="utf-8") as f:
            json.dump(self.messages, f, ensure_ascii=False, indent=2)
        log.info(f"Chat guardado: {self.output_path} ({len(self.messages)} mensajes)")

    def _run(self):
        raise NotImplementedError


class TwitchChatRecorder(ChatRecorder):
    """Captura chat de Twitch vía IRC anónimo (sin necesidad de token)."""

    IRC_HOST = "irc.chat.twitch.tv"
    IRC_PORT = 6667

    def _run(self):
        nick = f"justinfan{random.randint(10000, 99999)}"
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(1.0)
            sock.connect((self.IRC_HOST, self.IRC_PORT))
            sock.send(f"NICK {nick}\r\n".encode("utf-8"))
            sock.send(f"JOIN #{self.channel.lower()}\r\n".encode("utf-8"))
            log.info(f"Conectado al chat de Twitch: #{self.channel}")

            buffer = ""
            while not self._stop_event.is_set():
                try:
                    data = sock.recv(4096).decode("utf-8", errors="ignore")
                    if not data:
                        break
                    buffer += data
                    lines = buffer.split("\r\n")
                    buffer = lines.pop()  # línea incompleta se guarda para el siguiente recv

                    for line in lines:
                        if line.startswith("PING"):
                            sock.send("PONG :tmi.twitch.tv\r\n".encode("utf-8"))
                            continue
                        self._parse_privmsg(line)

                except socket.timeout:
                    continue
                except (ConnectionResetError, OSError) as e:
                    log.warning(f"Conexión de chat Twitch interrumpida: {e}. Reintentando...")
                    time.sleep(5)
                    try:
                        sock.close()
                        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                        sock.settimeout(1.0)
                        sock.connect((self.IRC_HOST, self.IRC_PORT))
                        sock.send(f"NICK {nick}\r\n".encode("utf-8"))
                        sock.send(f"JOIN #{self.channel.lower()}\r\n".encode("utf-8"))
                    except OSError:
                        continue

            sock.close()
        except Exception as e:
            log.error(f"Error en captura de chat de Twitch: {e}")

    _PRIVMSG_RE = re.compile(
        r"^:(?P<user>[^!]+)![^ ]+ PRIVMSG #[^ ]+ :(?P<msg>.*)$"
    )

    def _parse_privmsg(self, line: str):
        # Twitch antepone tags IRCv3 (badges, colores, etc.) separados por espacio.
        # Los ignoramos y buscamos el patrón PRIVMSG estándar en el resto de la línea.
        idx = line.find(" PRIVMSG #")
        if idx == -1:
            return
        # reconstruir desde el ':usuario!' previo al PRIVMSG
        start = line.rfind(":", 0, idx)
        segment = line[start:] if start != -1 else line
        match = self._PRIVMSG_RE.match(segment)
        if match:
            self._add_message(match.group("user"), match.group("msg"))


class KickChatRecorder(ChatRecorder):
    """
    Captura chat de Kick vía el websocket de Pusher que utiliza la plataforma.
    NOTA: Kick no ofrece una API pública oficial estable; esta implementación
    resuelve el chatroom_id mediante el endpoint público de canal y se conecta
    al websocket de Pusher. Puede requerir mantenimiento si Kick cambia su
    infraestructura (app_key, cluster, endpoints).
    """

    KICK_APP_KEY = "32cbd69e4b950bf97679"  # app_key público usado por el frontend de Kick
    PUSHER_CLUSTER = "us2"

    def _get_chatroom_id(self) -> Optional[int]:
        url = f"https://kick.com/api/v2/channels/{self.channel}"
        try:
            resp = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
            resp.raise_for_status()
            data = resp.json()
            return data.get("chatroom", {}).get("id")
        except Exception as e:
            log.error(f"No se pudo resolver chatroom_id de Kick para {self.channel}: {e}")
            return None

    def _run(self):
        if websocket is None:
            log.error("El paquete 'websocket-client' no está instalado; no se puede capturar chat de Kick.")
            return

        chatroom_id = self._get_chatroom_id()
        if not chatroom_id:
            return

        ws_url = (
            f"wss://ws-{self.PUSHER_CLUSTER}.pusher.com/app/{self.KICK_APP_KEY}"
            f"?protocol=7&client=js&version=7.6.0&flash=false"
        )

        def on_open(ws):
            channel_name = f"chatrooms.{chatroom_id}.v2"
            ws.send(json.dumps({
                "event": "pusher:subscribe",
                "data": {"auth": "", "channel": channel_name},
            }))
            log.info(f"Conectado al chat de Kick: {self.channel} (chatroom {chatroom_id})")

        def on_message(ws, message):
            try:
                payload = json.loads(message)
                if payload.get("event") == "App\\Events\\ChatMessageEvent":
                    inner = json.loads(payload.get("data", "{}"))
                    username = inner.get("sender", {}).get("username", "desconocido")
                    text = inner.get("content", "")
                    self._add_message(username, text)
            except (json.JSONDecodeError, KeyError):
                pass

        def on_error(ws, error):
            log.warning(f"Error en websocket de chat Kick: {error}")

        while not self._stop_event.is_set():
            try:
                ws_app = websocket.WebSocketApp(
                    ws_url, on_open=on_open, on_message=on_message, on_error=on_error
                )
                ws_app.run_forever(ping_interval=30, ping_timeout=10)
            except Exception as e:
                log.warning(f"Websocket de Kick caído: {e}. Reintentando en 10s...")
            if not self._stop_event.is_set():
                time.sleep(10)


def create_chat_recorder(platform: str, channel: str, output_path: Path) -> ChatRecorder:
    if platform == "twitch":
        return TwitchChatRecorder(channel, output_path)
    elif platform == "kick":
        return KickChatRecorder(channel, output_path)
    raise ValueError(f"Plataforma no soportada para chat: {platform}")


# ---------------------------------------------------------------------------
# Conversión de chat JSON -> subtítulos .srt
# ---------------------------------------------------------------------------
def json_chat_to_srt(json_path: Path, srt_path: Path, display_seconds: float = 5.0):
    """
    Convierte el chat capturado (JSON con seconds_from_start) a un archivo
    .srt donde cada mensaje aparece como un subtítulo breve. Pensado para
    incrustarse como pista OPCIONAL (no forzada) dentro del .mkv final.
    """
    if not json_path.exists():
        log.warning(f"No existe el archivo de chat JSON: {json_path}")
        return

    with open(json_path, "r", encoding="utf-8") as f:
        messages = json.load(f)

    def fmt_time(seconds: float) -> str:
        td = timedelta(seconds=max(seconds, 0))
        total_ms = int(td.total_seconds() * 1000)
        h, rem = divmod(total_ms, 3600_000)
        m, rem = divmod(rem, 60_000)
        s, ms = divmod(rem, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    srt_path.parent.mkdir(parents=True, exist_ok=True)
    with open(srt_path, "w", encoding="utf-8") as f:
        for i, msg in enumerate(messages, start=1):
            start = msg.get("seconds_from_start", 0)
            end = start + display_seconds
            f.write(f"{i}\n")
            f.write(f"{fmt_time(start)} --> {fmt_time(end)}\n")
            f.write(f"{msg.get('username', '?')}: {msg.get('message', '')}\n\n")

    log.info(f"Chat convertido a subtítulos: {srt_path} ({len(messages)} líneas)")
