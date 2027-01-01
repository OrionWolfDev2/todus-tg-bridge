# 🌉 Telegram Bridge — Puente Telegram ↔ toDus

Puente bidireccional de mensajes entre un grupo de **Telegram** y un grupo de
**toDus** (la mensajería cubana). Corre en **GitHub Actions** con reinicio
automático y base de datos SQLite persistente (cifrada en el repo).

- Bot de Telegram: **@todusbridgetg_bot** («Telegram Bridge»)
- Cuenta toDus del puente: **5363285436** («Telegram Bridge», toDus ID `telegrambridge`)

---

## 📖 Guía de uso

### 1. Vincular los grupos (una sola vez)

1. **Agrega el bot [@todusbridgetg_bot](https://t.me/todus_puente_bot) a tu
   grupo de Telegram** (mejor como administrador; el modo privacidad del bot
   debe estar desactivado, ya lo está).
2. En el grupo de **Telegram** envía:
   ```
   /id
   ```
   El bot responde con el **ID del grupo**, algo como `-1005672704040`.
3. En el grupo de **toDus** (donde está la cuenta del puente, o cualquier
   grupo al que pertenezca) escribe:
   ```
   /bridge -1005672704040
   ```
   (usa el ID que te dio `/id`).
4. Recibirás la confirmación en **ambos grupos**:
   > ✅ Ambos grupos fueron vinculados. Los mensajes fluirán entre Telegram y toDus.

### 2. Usar el puente

- Escribe normalmente en cualquiera de los dos grupos: el mensaje aparece en
  el otro lado con el formato **`Nombre: mensaje`** (el nombre en negrita).
- **Fotos, videos, audios y notas de voz** se reenvían con el texto
  **`Nombre:`** o **`Nombre:`** + la leyenda si la multimedia traía texto.
- **Responde a cualquier mensaje** en un lado y la respuesta llega al otro
  lado como respuesta al mensaje original — el hilo se conserva.
- Mientras el puente se reinicia (~2 min entre turnos de GitHub Actions),
  nada se pierde: toDus retiene los mensajes offline y Telegram entrega los
  updates pendientes al bot al reconectar.

### 3. Comandos

| Dónde | Comando | Qué hace |
|---|---|---|
| Telegram | `/id` | Devuelve el ID del grupo (para el `/bridge`) |
| Telegram | `/help` | Ayuda del puente |
| toDus | `/bridge <id_telegram>` | Vincula ambos grupos |
| toDus | `/unlink` | Desvincula este grupo toDus |
| toDus | `/id` | Devuelve el JID del grupo toDus |

### 4. Ejemplo de flujo

```
Telegram (grupo)                      toDus (grupo)
──────────────────────────────        ──────────────────────────────
Carlos: Buenos días        ───────►   **Carlos:** Buenos días
        **Ana:** Hola Carlos ◄───────  Ana: Hola Carlos
Carlos: [foto de la playa] ───────►   **Carlos:** [foto]  (con su leyenda)
        (respondiendo a la foto)      Ana responde la foto
**Ana:** 👍                ◄───────   (llega como respuesta a la foto)
```

---

## ⚙️ Cómo funciona

```
Telegram group ⇄ Telethon (bot, long polling)
                    │
                bridge.py ── SQLite (vínculos, mapa de IDs, nombres)
                    │
                toDus client ── XMPP TLS implícito (im.todus.cu:1756, SASL PLAIN con JWT)
                    │
                toDus group (MUC Light) ⇄ S3 prefirmado para multimedia
```

- **Autenticación toDus sin SMS**: `auth.todus.cu/v2/auth/token` con
  `username + password` devuelve un JWT (~24 h). La contraseña solo se
  necesita una vez al registrar la cuenta (el registro por SMS la devuelve;
  ojo: cada `users.register` con código válido **rota** la contraseña).
- **Nombres en negrita**: los cuerpos viajan como `**Nombre:** mensaje`;
  toDus lo renderiza con Markwon y Telegram con parse_mode markdown.
- **Respuestas hiladas**: viajan como `<forwarded xmlns='urn:xmpp:forward:0'>`
  con el mensaje original embebido — **antes** del `<body>` (si va después,
  el servidor lo elimina; ver `PROTOCOL.md`).
- **Multimedia**: IQ `todus:purl` (imagen=5, audio/voz=6, video=7) → PUT a
  S3 → mensaje con extensión `image:n` / `audio:n` / `voice:n` / `video:n`
  (con atributos de duración `d`, dimensiones `w`/`he`).

## 🔧 Configuración (secrets del repo)

| Secret | Descripción |
|---|---|
| `TG_BOT_TOKEN` | Token del bot de Telegram |
| `TODUS_NUMBER` | Número toDus del puente (`5363285436`) |
| `TODUS_PASSWD` | Contraseña de la cuenta (la devuelve `users.register`) |
| `DB_ENC_KEY` | Clave para cifrar la BD antes de subirla al repo |
| `TODUS_JWT` | JWT emitido externamente (respaldo si la IP del runner está bloqueada) |
| `TODUS_NAMES` | Nombres sembrados `numero:Nombre,numero:Nombre` |

## 🚀 Despliegue

El workflow `.github/workflows/bridge.yml` corre el puente ~5h30m, cifra la
BD (`openssl aes-256-cbc`), la sube a `data/` y se relanza solo con
`repository_dispatch`. Un `schedule` cada 6 h sirve de red de seguridad.
Para un reinicio manual: **Actions → bridge → Run workflow**.

Los mensajes enviados por la propia cuenta del puente (5363285436) no se
reenvían (protección de bucle). No uses esa cuenta para chatear.

## 🧪 Pruebas verificadas en vivo

- Texto bidireccional con nombre en negrita ✅
- Foto JPEG TG→toDus (`media=image`) y toDus→TG (`MessageMediaPhoto`) ✅
- Video MP4 en ambas direcciones con duración ✅
- Audio MP3 y nota de voz OGG en ambas direcciones ✅
- Respuestas hiladas en ambas direcciones ✅
- `/id` + `/bridge` + confirmación en ambos grupos ✅
- Reconexión con cola offline de toDus ✅

## 🔑 Mantenimiento del JWT (~24 h)

El servidor de toDus **bloquea los rangos IP de los runners alojados de
GitHub** en ambas capas: la emisión de JWT en `auth.todus.cu` (403 aunque la
contraseña sea correcta) **y también el SASL del XMPP** (un JWT fresco y
válido es rechazado con `not-authorized` desde esas IPs). El puente por
tanto necesita un ejecutor con IP no bloqueada: variable de repo
`RUNNER_LABEL` para apuntar a un runner *self-hosted* (p. ej. una MV). Los JWT duran
~23 h y coexisten entre sí (emitir uno no invalida el anterior).

El puente resuelve el token en cadena, en este orden:

1. **JWT en caché** (estado persistido cifrado en `data/state.enc`)
2. **Emisión directa** contra `auth.todus.cu` (funciona desde IPs permitidas)
3. **Secret `TODUS_JWT`**: un JWT emitido desde un host permitido
   (p. ej. con `python -c "from todus.auth import TodusAuth; ..."`)

Si el JWT vence y ninguna vía funciona, el run termina ordenadamente,
persiste el estado y el **cron cada 6 h** reintenta; en cuanto el secret
`TODUS_JWT` se actualice con un JWT fresco, el puente se recupera solo.
Para emitirlo desde una IP permitida:

```python
import json, sys
sys.path.insert(0, '.')
from todus.auth import TodusAuth
pw = json.load(open('passwd.json'))['passwd']   # contraseña de la cuenta puente
print(TodusAuth().token('5363285436', pw)['token'])
```

y actualizar el secret: `gh secret set TODUS_JWT -b "<jwt>"`.

## ⚠️ Aviso

Proyecto personal de interoperabilidad entre las cuentas del propio usuario.
No afiliado a toDus/XETID ni a Telegram. El análisis del protocolo se hizo
sobre la APK oficial pública con fines de interoperabilidad.
