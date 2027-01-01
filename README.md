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

## 🌐 Bloqueo de IPs de toDus — hallazgos definitivos (2027-01-01)

toDus filtra por **IP de origen en ambas capas**, y ni los runners de GitHub
ni Cloudflare WARP pasan el filtro (probado en vivo):

| IP de salida | auth.todus.cu (JWT) | im.todus.cu:1756 (SASL XMPP) |
|---|---|---|
| Servidor Alibaba HK (permitida) | ✅ 200 | ✅ `<ok/>` |
| Runner GitHub (Azure) | ❌ 403 unauthorized | ❌ not-authorized (JWT válido) |
| **Cloudflare WARP** (alphaxcv/warp@1.0, dual) | ❌ 403 unauthorized | ❌ not-authorized (JWT válido y fresco) |

El workflow monta WARP exactamente como pedido (`alphaxcv/warp@1.0`,
`stack: dual`), con rotación de identidad (`warp-rotate`, equivalente a
`warp-cli registration delete` + `registration new`) — la rotación **funciona**
y cambia la IP de salida (104.28.216.161 → 104.28.248.161 → 104.28.210.136),
pero todo el rango WARP de Cloudflare está bloqueado por toDus.

**Conclusión**: el puente necesita un ejecutor con IP no bloqueada. La
variable de repo `RUNNER_LABEL` permite apuntar el mismo workflow a un runner
*self-hosted* (p. ej. una MV propia) sin tocar el código. Los JWT (~23 h,
multi-token) los renueva el propio puente con la contraseña mientras la IP
del ejecutor esté permitida; el secret `TODUS_JWT` queda como respaldo.

## 📚 Activar el puente en otros grupos

Cada vínculo une **un grupo de Telegram** con **un grupo de toDus**:

1. **Telegram** — agrega a [@todusbridgetg_bot](https://t.me/todusbridgetg_bot)
   al grupo y hazlo **administrador** (así ve todos los mensajes, no solo los
   comandos).
2. **Telegram** — en ese grupo envía `/id`. El bot responde con el ID del
   grupo, p. ej. `-1001234567890`.
3. **toDus** — asegúrate de que la cuenta del puente
   (**Telegram Bridge**, `telegrambridge`, número `5363285436`) sea miembro
   del grupo de toDus: en la app toDus, agrégala como a cualquier contacto.
4. **toDus** — en ese grupo escribe:
   ```
   /bridge -1001234567890
   ```
   (el ID que te dio `/id`).
5. Ambos grupos reciben: *«✅ Ambos grupos fueron vinculados»*. Listo —
   textos, fotos, videos, audios, notas de voz y respuestas cruzan con el
   formato **`Nombre: mensaje`**.

Puedes tener varios vínculos a la vez (cada par va en la misma base de
datos). Para desvincular un grupo: `/unlink` en el grupo de toDus. Para
cambiar un grupo de Telegram por otro, repite el `/bridge` con el nuevo ID
desde el mismo grupo de toDus (reemplaza el vínculo anterior).

## ⚠️ Aviso

Proyecto personal de interoperabilidad entre las cuentas del propio usuario.
No afiliado a toDus/XETID ni a Telegram. El análisis del protocolo se hizo
sobre la APK oficial pública con fines de interoperabilidad.
