# Protocolo toDus 2.1.2 (ingeniería inversa de la APK oficial)

Extraído con jadx de `toDus_latest.apk` (paquete `cu.todus.android`, Smack
modificado). Todos los detalles verificados contra el servidor en vivo.

## Servidores (producción)

| Servicio | URL / host |
|---|---|
| Auth (HTTPS, protobuf) | `https://auth.todus.cu/` (test: `auth-test.todus.cu`) |
| XMPP | `im.todus.cu:1756` (TLS implícito, sin STARTTLS) |
| Grupos (MUC Light) | `muclight.im.todus.cu` |
| Canales | `ch.im.todus.cu` |
| Archivos (S3) | URLs prefirmadas vía IQ (`s3.todus.cu` detrás) |
| Stickers | `https://stickers.todus.cu/` |
| Preview de enlaces | `https://chat.todus.cu/v3/preview` |

## Autenticación (auth.todus.cu, `Content-Type: application/x-protobuf`)

Header: `User-Agent: ToDus 2.1.2 Auth`. Respuestas protobuf (errores en JSON).

| Endpoint | Request (protobuf) | Response |
|---|---|---|
| `v2/auth/users.reserve` | `ProtoUserReserveRequest{1: username, 2: clientToken}` | vacío (manda SMS) |
| `v2/auth/users.register` | `ProtoUserRegisterRequest{1: username, 2: clientToken, 3: code}` | `ProtoUserRegisterResponse{1: passwd, 2: protoUserReserve{1: username, 2: alias, 3: pictureUrl, 4: description, 5: version, 6: toDusId}}` |
| `v2/auth/token` | `ProtoUserAuthTokenRequest{1: username, 2: password, 3: version}` | `ProtoUserAuthTokenResponse{1: success, 2: tokenString, 3: expireTime}` |
| `v2/auth/check` | `ProtoAuthCheckRequest{1: username, 2: password}` | check |

- `username` = número sin "+" (ej. `5350321300`), `version` = `"30102"`.
- **El registro devuelve la contraseña de la cuenta**; con `username+password`
  se obtiene el JWT **sin SMS** las veces que haga falta.
- Errores: `{'error': 'sms-code-mismatch'}`, `{'error': 'unauthorized'}`.

## XMPP (Smack renombrado)

Stream (TLS desde el arranque, certificado no verificado por la app):

```
<?xml version='1.0'?><stream:stream to='im.todus.cu' xmlns='jc' xmlns:stream='x1' version='1.0'>
```

Features: `<stream:features><es xmlns='x2'><e>PLAIN</e><e>X-OAUTH2</e></es><register .../></stream:features>`

SASL PLAIN (elemento `ah`, mecanismo en atributo `e`):

```
<ah xmlns='ah:ns' e='PLAIN'>base64("\0" + numero + "\0" + JWT)</ah>
→ <ok xmlns='x2'/>  |  <failure xmlns='x2'>…
```

Después del `<ok/>` se reabre el stream. Bind y sesión (elementos renombrados):

```
<iq xmlns='jc' t='set' i='1'><b1 xmlns='x4'><resource>md5(numero)_Android</resource></b1></iq>
<iq xmlns='jc' t='set' i='2'><s1 xmlns='x5'/></iq>
<p xmlns='jc'/>
```

### Stanzas renombradas

| Estándar | toDus |
|---|---|
| `<message type='groupchat'>` | `<m xmlns='jc' t='gc' o='destino' f='origen' i='uuid'>` |
| `<body>` | `<b>` |
| `<presence>` | `<p>` |
| `<iq type='get'>` | `<iq xmlns='jc' t='get' o='dest' i='id'>` |
| atributos `to/from/id` | `o/f/i` |
| tipos `chat/groupchat` | `c/gc` |

### Extensiones de mensajes (namespace `jc` en el hijo)

| Contenido | Elemento | Atributos |
|---|---|---|
| Imagen | `<image xmlns='image:n'>` | `i` id, `mi` msgId, `url`, `n` nombre, `s` bytes, `h` hash, `w`, `he`, `tnail` (thumb b64) |
| Video | `<video xmlns='video:n'>` | ídem |
| Audio | `<audio xmlns='audio:n'>` | ídem |
| Nota de voz | `<voice xmlns='voice:n'>` | ídem |
| GIF | `<gif xmlns='gif:n'>` | ídem |
| Archivo | `<file xmlns='file:n'>` | ídem (sin w/he) |
| Sticker | `<sticker xmlns='sticker:n'>` | |
| Ubicación | `<location xmlns='location:n'>` | |
| Contacto | `<contact xmlns='contact:n'>` | |
| Respuesta | `<forwarded xmlns='urn:xmpp:forward:0'><m …original…/></forwarded>` | el `i` del `<m>` interno es el id respondido |
| Marcadores | `<k xmlns='x8'/>` (markable), `<rd xmlns='x8' o='id'/>` (received), `<dd …/>`, `<ak …/>` | |
| Offline | `<todus_offline xmlns='jc' ts='epoch_ms'/>` como extensión; fin: `todus_end_offline` | |
| Editado | `<edited xmlns='edited:n'>` | |
| Borrado | `<deleted xmlns='deleted:n'>` | |
| Reacción | `<reaction xmlns='reaction:n'>` | |

### Grupos (MUC Light con namespaces renombrados)

El cliente genera el groupId (uuid). Room JID: `<groupid>@muclight.im.todus.cu`.

| Operación | IQ |
|---|---|
| Crear | `<query xmlns='x16'><configuration><roomname>N</roomname><subject>S</subject></configuration><occupants><user affiliation='member'>user@im.todus.cu</user>…</occupants></query>` (set a la room) |
| Mis grupos | `<query xmlns='todus:muclight:my_mucs:2' limit='n' offset='n'/>` (get a `muclight.im.todus.cu`) |
| Miembros | `<query xmlns='x11'/>` (get) |
| Añadir miembros | `<query xmlns='td:g:add_occupant' new_occupants='u1@im.todus.cu,u2@im.todus.cu'/>` (set) |
| Cambiar config | `<query xmlns='x10'><roomname>…</roomname><subject>…</subject></query>` (set) |
| Expulsar | `<query xmlns='x11'><user affiliation='none'>jid</user></query>` (set) |
| Invitación por link | `<query xmlns='td:g:join'><link>LINK</link></query>` (set a `<link>@muclight…`) |

En mensajes de grupo, el remitente va en el resource del `f`:
`room@muclight.im.todus.cu/5350321300`.

### Multimedia

1. `<iq t='get'><query xmlns='todus:purl' type='5|6|7' persistent='false' size='BYTES' room='ROOM'/></iq>`
   → `<query … put='URL' get='URL' status='200'/>` (tipos: **5** imagen, **6** audio/voz, **7** video).
2. `HTTP PUT` del contenido a `put` (sin auth adicional, URL prefirmada).
3. El `get` va en el atributo `url` de la extensión del mensaje.
4. Para descargar más tarde: `<query xmlns='todus:gurl' url='URL'/>` → URL fresca.

### Offline

Tras conectar: `<p xmlns='jc' type='xa'><status>offline</status></p>` e
`<iq t='get'><query xmlns='t:offline'/></iq>`. El servidor reenvía los mensajes
retenidos con la extensión `todus_offline` y termina con un mensaje con
`todus_end_offline`. Borrado de la cola: `<query xmlns='t:offline:del'/>` (set).

## Quirks del servidor (verificados empíricamente)

1. **El IQ `t:offline` no recibe respuesta IQ.** El servidor envía los
   mensajes retenidos y termina con un mensaje `<m><todus_end_offline/></m>`.
   No esperar el result del IQ.
2. **El servidor cierra conexiones inactivas en ~5-10 s.** La app hace ping
   cada 30 s (PingManager) pero con tráfico constante; el puente hace ping
   cada 10 s (`<ping xmlns='urn:xmpp:ping'/>` sí responde result).
3. **Presencia MUC obligatoria por sala y por recurso**: sin
   `<p o='room@muclight…/usuario'/>` los mensajes del grupo solo llegan por
   la cola offline. Al reconectar (socket nuevo) hay que re-enviar presencia
   a todas las salas.
4. **`<forwarded>` (citas) solo sobrevive si va ANTES del `<body>`** dentro
   del `<m>`. Si va después del body, el servidor lo elimina antes de
   despachar el mensaje al resto (verificado con 4 variaciones A/B/C/D).
   El inner debe llevar `o=sala@muclight…`, `f=autor` (JID del miembro),
   `t='gc'`, body no vacío y `<k xmlns='x8'/>`, más un `<delay>` con stamp.
5. **El roster clásico no existe** (`jabber:iq:roster` → service-unavailable).
   Los nombres hay que cachearlos aparte.
6. **`users.register` rota la contraseña de la cuenta** en cada llamada: el
   servidor devuelve una nueva y la anterior queda invalidada.
7. **JWT con validez ~24 h**; refrescar con `v2/auth/token` (sin SMS).
8. **Recursos múltiples por usuario coexisten** (`_Android` de la app y
   `_bridge` del puente), pero la presencia de sala parece registarse por
   recurso: cada recurso debe enviar su propia presencia a la sala.
