# 🌉 Puente toDus ↔ Telegram

Puente bidireccional de mensajes entre un grupo de **Telegram** y un grupo de
**toDus** (la mensajería cubana). Corre en **GitHub Actions** con reinicio
automático y base de datos persistente cifrada.

## Cómo funciona

- Los mensajes que se envían por el grupo de Telegram llegan al grupo de toDus
  con el formato `Nombre: mensaje`.
- Los mensajes del grupo de toDus llegan a Telegram con el mismo formato.
- **Fotos, videos, audios y notas de voz** se reenvían con el texto `Nombre:`
  (o `Nombre: mensaje` si la multimedia tenía leyenda).
- Si **respondes a un mensaje** en un lado, el puente responde al mensaje
  original en el otro lado — el hilo se mantiene.
- Mientras el puente está desconectado (reinicios de GitHub Actions), toDus
  guarda los mensajes offline y el puente los recupera al reconectar; Telegram
  también entrega los updates pendientes al bot.

## Configuración

### 1. Crea el bot de Telegram y agrégalo a un grupo

Crea un bot con [@BotFather](https://t.me/BotFather), desactiva su modo de
privacidad (`/setprivacy` → Disable) para que vea todos los mensajes del grupo,
agrégalo al grupo y (recomendado) hazlo administrador. En el grupo envía `/id`
para obtener el ID del grupo.

### 2. Cuenta toDus del puente

El puente usa una cuenta toDus (p. ej. tu número). La autenticación usa el
servidor `auth.todus.cu`:

1. `POST v2/auth/users.reserve` — pide el código SMS (una sola vez).
2. `POST v2/auth/users.register` — con el código; el servidor devuelve la
   **contraseña de la cuenta**.
3. `POST v2/auth/token` — con `username + password` devuelve un **JWT sin
   necesidad de SMS** (el puente se autentica solo, ideal para ejecución
   desatendida).

La contraseña se guarda en el secret `TODUS_PASSWD`.

### 3. Vincula los grupos

En el grupo de **toDus** escribe:

```
/bridge -100XXXXXXXXXX
```

(donde `-100XXXXXXXXXX` es el ID que te dio `/id` en Telegram). Ambos grupos
reciben la confirmación **"✅ Ambos grupos fueron vinculados"**.

### 4. Secrets de GitHub

| Secret | Descripción |
|---|---|
| `TG_BOT_TOKEN` | Token del bot de Telegram |
| `TODUS_NUMBER` | Número toDus del puente (ej. `5350321300`) |
| `TODUS_PASSWD` | Contraseña de la cuenta (devuelta por `users.register`) |
| `DB_ENC_KEY` | Clave cualquiera para cifrar la BD antes de subirla al repo |

### 5. Correr

El workflow `.github/workflows/bridge.yml` corre el puente durante ~5h30m,
cifra la base de datos (`openssl aes-256-cbc`), la sube al repo (`data/`),
y se relanza solo con `repository_dispatch`. Los mensajes que llegan durante
el reinicio (~2 min) se recuperan de la cola offline de toDus y de los updates
pendientes de Telegram.

## Comandos

| Lado | Comando | Efecto |
|---|---|---|
| Telegram | `/id` | Devuelve el ID del grupo |
| toDus | `/bridge <id>` | Vincula ambos grupos |
| toDus | `/unlink` | Desvincula |
| toDus | `/id` | Devuelve el JID del grupo toDus |

## Detalles técnicos

El protocolo toDus 2.x fue extraído de la APK oficial (ver `PROTOCOL.md`):
XMPP con namespaces renombrados sobre TLS implícito en `im.todus.cu:1756`,
autenticación SASL PLAIN con JWT, grupos estilo MUC Light (`muclight.im.todus.cu`),
multimedia por URLs prefirmadas de S3, respuestas con `forwarded` (XEP-0297).

## Aviso

Proyecto personal de interoperabilidad entre las cuentas del propio usuario.
No afiliado a toDus/XETID ni a Telegram.
