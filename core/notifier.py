"""
core/notifier.py
Envía alertas a Discord (webhook) y/o Telegram (bot API) para eventos clave:
inicio de grabación, caída/reconexión, y descarga completada.
"""

import requests

from core.utils import setup_logger

log = setup_logger("notifier")


class Notifier:
    def __init__(self, discord_webhook_url: str = "", telegram_bot_token: str = "",
                 telegram_chat_id: str = "", enabled: bool = True):
        self.discord_webhook_url = discord_webhook_url
        self.telegram_bot_token = telegram_bot_token
        self.telegram_chat_id = telegram_chat_id
        self.enabled = enabled

    def notify(self, event: str, message: str):
        """Punto de entrada único: recibe el tipo de evento y el mensaje ya formado."""
        if not self.enabled:
            return
        prefix = {
            "recording_start": "🟢",
            "stream_down": "🟡",
            "recording_done": "✅",
            "disk_low": "🔴",
            "error": "❌",
        }.get(event, "ℹ️")
        full_message = f"{prefix} {message}"

        if self.discord_webhook_url:
            self._send_discord(full_message)
        if self.telegram_bot_token and self.telegram_chat_id:
            self._send_telegram(full_message)

    def _send_discord(self, content: str):
        try:
            resp = requests.post(
                self.discord_webhook_url,
                json={"content": content},
                timeout=10,
            )
            if resp.status_code >= 300:
                log.warning(f"Discord webhook devolvió {resp.status_code}: {resp.text[:200]}")
        except requests.RequestException as e:
            log.warning(f"Error enviando notificación a Discord: {e}")

    def _send_telegram(self, content: str):
        url = f"https://api.telegram.org/bot{self.telegram_bot_token}/sendMessage"
        try:
            resp = requests.get(
                url,
                params={"chat_id": self.telegram_chat_id, "text": content},
                timeout=10,
            )
            if resp.status_code >= 300:
                log.warning(f"Telegram API devolvió {resp.status_code}: {resp.text[:200]}")
        except requests.RequestException as e:
            log.warning(f"Error enviando notificación a Telegram: {e}")
