# twitch-kick-recorder

Herramienta de consola para grabar automáticamente directos (y su chat) de
Twitch y Kick, con reconexión ante caídas, unión de fragmentos, subtítulos
de chat incrustados y notificaciones por webhook.

## Estructura

```
twitch-kick-recorder/
├── main.py              # entrypoint (CLI puntual + modo daemon)
├── config.yaml           # plantilla de configuración para modo daemon
├── requirements.txt
├── core/
│   ├── recorder.py       # descarga de video, reconexión, unión de fragmentos
│   ├── chat.py            # captura de chat (Twitch IRC / Kick Pusher) + conversión a .srt
│   ├── notifier.py        # webhooks de Discord / Telegram
│   └── utils.py           # logging, disco, nombrado, chequeo de estado en vivo
```

## Instalación

Requisitos del sistema (no se instalan con pip):
- **Python 3.10+**
- **ffmpeg** en el PATH (unión de fragmentos y muxeo de subtítulos)
  - Ubuntu/Debian: `sudo apt install ffmpeg`
  - macOS: `brew install ffmpeg`
  - Windows: descargar desde ffmpeg.org y agregar al PATH

Dependencias de Python:

```bash
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

## Uso

### 1) Modo CLI puntual (un solo canal)

```bash
python main.py -c ohnepixel -p twitch -q best
```

Si el canal no está en vivo, la herramienta espera y revisa periódicamente
(`--check-interval`, default 60s) hasta que empiece.

Opciones útiles:

```bash
python main.py -c xqc -p kick -q best \
  --output-dir ./grabaciones \
  --min-free-gb 10 \
  --reconnect-wait 15 \
  --max-reconnect-attempts 50 \
  --discord-webhook "https://discord.com/api/webhooks/XXX/YYY" \
  --no-embed-chat
```

- `--no-chat`: no captura el chat.
- `--no-embed-chat`: guarda el chat en `.json`/`.srt` pero no lo incrusta en el `.mkv`.

### 2) Modo daemon (monitoreo continuo de varios canales)

Edita `config.yaml` con los canales que quieres vigilar, luego:

```bash
python main.py --daemon --config config.yaml
```

Cada canal se monitorea en su propio hilo; cuando entra en vivo, arranca la
grabación automáticamente (video + chat), y vuelve a vigilar cuando termina.

Para dejarlo corriendo 24/7 en un servidor Linux, lo más simple es un
servicio `systemd` o `tmux`/`screen`:

```ini
# /etc/systemd/system/stream-recorder.service
[Unit]
Description=Twitch/Kick Recorder
After=network.target

[Service]
WorkingDirectory=/ruta/a/twitch-kick-recorder
ExecStart=/ruta/a/venv/bin/python main.py --daemon --config config.yaml
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now stream-recorder
```

## Cómo funciona la reconexión

1. `streamlink` graba a un archivo `_part1.mkv`.
2. Si el proceso termina con código de error (caída de stream), se espera
   `reconnect_wait_seconds` y se abre un nuevo fragmento `_part2.mkv`, y así
   sucesivamente hasta `max_reconnect_attempts`.
3. Al finalizar (el stream cierra limpio, o se agotan los reintentos), todos
   los fragmentos se unen con `ffmpeg -f concat` (sin recodificar) en el
   archivo final `{fecha}_{plataforma}_{canal}_{titulo}.mkv`.

## Chat

- **Twitch**: conexión anónima al IRC (`justinfanXXXXX`), no necesita token.
- **Kick**: resuelve el `chatroom_id` vía la API pública de canal y se
  conecta al websocket de Pusher que usa el frontend de Kick. Al ser una
  API no documentada oficialmente, puede requerir ajustes si Kick cambia
  su infraestructura (`app_key`, cluster, endpoints en `core/chat.py`).

El chat se guarda siempre en `.json` con timestamps, y se convierte a `.srt`
para incrustarse como **pista de subtítulo opcional** (no forzada) en el
`.mkv` final — así puedes activarla/desactivarla en tu reproductor (VLC, MPV).

## Notificaciones

Configura `discord_webhook_url` y/o `telegram_bot_token` + `telegram_chat_id`
en `config.yaml` (o los flags `--discord-webhook` / `--telegram-token` /
`--telegram-chat-id` en modo CLI). Eventos notificados:

- 🟢 Iniciando grabación
- 🟡 Stream caído / reconectando
- ✅ Descarga completada
- 🔴 Espacio en disco insuficiente
- ❌ Error inesperado

## Limitaciones conocidas del prototipo

- La detección de título del stream depende de que `streamlink --json`
  exponga metadata; en algunos plugins puede venir vacía.
- El chat de Kick usa una API no oficial y es el punto más frágil del
  sistema ante cambios de la plataforma.
- No hay límite de duración de fragmento (`--hls-segment-attempts` u
  otros ajustes de streamlink pueden agregarse según necesidad).

## Qué ampliaría primero

Ver la explicación en la respuesta principal del asistente.
