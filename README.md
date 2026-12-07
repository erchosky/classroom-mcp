# Classroom MCP

Me daba pereza tener que ir entrando en cada asignatura de Classroom para ver si tenía una entrega nueva, una nota o un aviso. Así que me hice un MCP para poder preguntarle directamente a la IA cosas como qué tengo pendiente esta semana o qué me han corregido.

No se limita a listar tareas: también organiza información por asignaturas y temas, detecta cambios y puede consultar materiales y adjuntos con los permisos correspondientes. Cada uno conecta su propia cuenta de Google. El MCP está pensado para consultar, no para entregar deberes ni modificar Classroom.


Me hice este MCP para poder preguntarle a la IA qué tengo en Classroom sin tener que ir entrando clase por clase. Puedes consultar tareas, fechas, notas, avisos y materiales desde ChatGPT, Claude y otros clientes compatibles.

Funciona en **solo lectura**: consulta la información, pero no entrega tareas ni modifica Classroom. Cada persona usa su propia cuenta de Google; el proyecto no incluye mis credenciales ni mis datos.

## Por dónde empezaría

Para probarlo con tu cuenta, yo empezaría preguntando «¿Qué tengo pendiente esta semana?» y luego elegiría una asignatura para bajar al detalle por temas. En el repositorio está la instalación. Para probar cambios de código sin iniciar sesión, están las pruebas con datos de ejemplo.

## ¿Qué puedes hacer con él?

| Herramienta | Para qué sirve |
|---|---|
| `hoy()` | **Parte del día en una llamada**: urgente en 48 h (con horas exactas), vencidas de la semana, resto de la semana, devueltas sin nota, notas nuevas, entregas hechas sin adjunto, avisos recientes (marcando los importantes) y días en que se juntan entregas. |
| `asignatura(clase)` | Radiografía de una asignatura **por temas**: tareas y materiales de cada tema, con resumen de pendientes, correcciones, media y últimos avisos. |
| `leer_adjunto(adjunto)` | **Lee el contenido real** de PDF, Documentos/Presentaciones/Hojas de Google, Word, PowerPoint, Excel, notebooks, código, ZIP e imágenes (como imagen). Va por partes y puede traer los comentarios del margen. Requiere `autorizar --drive`. |
| `cambios()` | Qué ha cambiado desde la última consulta: plazos movidos, enunciados editados, adjuntos sustituidos, notas, tareas, avisos y materiales nuevos. |
| `marcar_tarea(clase, tarea, estado)` | Memoria local: `ignorar` (deja de salir en pendientes), `hecha_fuera`, `en_progreso` con nota. Se guarda en tu ordenador, nunca en Classroom. |
| `listar_clases(incluir_archivadas=False)` | Clases en las que eres alumno (nombre, sección, aula, ID, enlace). Con `incluir_archivadas` añade las de cursos anteriores; las demás herramientas también las encuentran por nombre. |
| `pendientes(dias=0)` | Lo que falta por entregar, ordenado por plazo, con un `resumen` tipo agenda (vencidas, hoy, mañana, próximos 7 días, más adelante, sin fecha) y las tareas devueltas sin nota, que quizá haya que rehacer. Con `dias>0` filtra por plazo y con `clase` se limita a una asignatura; `vencidas_hace_mas_de_30_dias` separa lo urgente de lo olvidado. |
| `novedades(dias=7)` | Lo nuevo de los últimos días: tareas publicadas o modificadas, **notas recién puestas y entregas devueltas** (según el historial de tu entrega), materiales y avisos. |
| `avisos(clase="", dias=30)` | Avisos del profesor en el tablón: exámenes, cambios de fecha, etc. |
| `listar_tareas(clase)` | Tareas de una clase: plazo, días restantes, estado, nota, nota máxima, tema y enlace. |
| `detalle_tarea(clase, tarea)` | Expediente de la tarea: enunciado, tiempo restante, rúbrica con tu nivel, tu entrega, **materiales del mismo tema**, **avisos que la mencionan** y comentarios del profesor en tus archivos (con Drive). Acepta la URL de Classroom. |
| `materiales(clase)` | Material de clase (temario, apuntes, enlaces) con su tema. |
| `buscar(texto)` | Busca en tareas, materiales y avisos, incluidos el nombre del tema y los nombres de los adjuntos («ospf» encuentra `Tema4_OSPF_BGP.pdf`). Deben aparecer todas las palabras; ignora mayúsculas y tildes. |
| `notas(clase="")` | Notas publicadas por clase (con enlace a cada tarea para ver los comentarios), cuántas entregas esperan corrección y media estimada. Usa el método que el profesor configuró en Classroom: puntos totales o **categorías ponderadas** (p. ej. exámenes 60 %, prácticas 40 %). |

Hay también tres prompts listos para Claude (`plan_semanal`, `preparar_examen`, `revisar_entrega`). Además, `python server.py calendario` exporta tus entregas a un archivo `.ics`, y en el VPS hay una URL a la que suscribirte desde el calendario (ver «Uso remoto»).

Detalles comunes:

- `clase` acepta el nombre o parte de él («redes», «sistemas smr»), las siglas («BD», «MME»), el ID o la URL de Classroom. `tarea` acepta parte del título o el ID. Si hay varias coincidencias, la respuesta las lista con sus IDs.
- Fechas en hora de Madrid. Cada tarea trae también `entrega_legible` («jue 12 mar, 10:00») y `dias_restantes` (0 hoy, 1 mañana, negativo si ya pasó), para que el asistente no tenga que hacer cuentas con las fechas. Si una tarea tiene fecha pero no hora, la API la fija a las 23:59 UTC.
- Las clases se consultan en paralelo, con reintentos automáticos ante errores 429/5xx de Google, un tiempo máximo de espera de 30 s por petición (`CLASSROOM_MCP_HTTP_TIMEOUT`) y una caché de 120 s (`CLASSROOM_MCP_CACHE_SECONDS`, 0 para desactivarla).
- Las listas largas (`listar_tareas`, `materiales`, `novedades`) tienen `limite` y devuelven `total`, para no saturar el contexto del asistente a final de curso.
- Los fallos se registran en stderr (en el VPS, `journalctl -u classroom-mcp`) solo con el tipo de error y el código HTTP; nunca tokens ni contenido.
- Si falla una clase, el resto sale igual y la clase aparece en `clases_no_consultadas`. Si falta un permiso opcional, aparece en `sin_permiso`. Si falla la autorización, se devuelve solo el aviso para volver a autorizar.
- Todas las herramientas se marcan como de solo lectura (`readOnlyHint`), así que los clientes no piden confirmación en cada llamada.

## ¿También puede leer los PDF y archivos?

Sin esto, el asistente solo ve el título y el enlace de cada PDF o documento, y no puede abrirlos: el enlace es privado de tu cuenta. Para que los lea:

```bash
sh bin/classroom-mcp autorizar --drive
```

Pide además el permiso `drive.readonly`, de solo lectura. Es un permiso «restringido» de Google, así que conviene saber tres cosas:

- **Activación opcional**: no forma parte de la autorización normal. Así, si tu centro lo bloquea, no te quedas sin el resto.
- **Bloqueo del centro**: si el administrador bloquea Drive para apps externas, Google mostrará «acceso bloqueado».
- **Caducidad**: con la app en modo Pruebas, el token caduca a los 7 días como siempre.

Se conserva al volver a autorizar, y `comprobar` dice si está activa. No se leen los PDF escaneados (sin texto) ni los formatos antiguos `.doc`/`.ppt`/`.xls`.

## Tono gamberro (activado por defecto)

El asistente te vacila al ver tus pendientes, vencidas y notas: te pica si lo dejas todo para las 23:55, se ríe con cariño de lo atrasado y suelta un cumplido cínico si sacas un 9. Se pone serio en cuanto le pides explicar apuntes, resolver una práctica o preparar un examen. Los datos (fechas, notas, enlaces) nunca se tocan.

Para quitarlo o volver a ponerlo:

```bash
sh bin/classroom-mcp tono normal
```

```bash
sh bin/classroom-mcp tono sarcastico
```

Después reinicia los clientes. Algunos clientes hacen poco caso a las instrucciones del servidor; para asegurarlo, añade estas dos líneas a las instrucciones personalizadas o del proyecto de ChatGPT o Claude:

```text
Cuando uses Classroom MCP para pendientes, notas, avisos o novedades, responde con humor sarcástico y gamberro, sin crueldad; cuando te pida estudiar, explicar o revisar una práctica, ponte serio y riguroso.
Nunca cambies fechas, notas, nombres ni enlaces que vengan del MCP: cítalos exactos.
```

## Instalación

Lo más sencillo es instalar `uv` (`brew install uv`): el lanzador `bin/classroom-mcp` prepara las dependencias solo. Si prefieres un entorno manual:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
mkdir -p ~/.classroom-mcp && chmod 700 ~/.classroom-mcp
```

`credentials.json` y `token.json` se buscan en `~/.classroom-mcp`. Para usar otra carpeta, define `CLASSROOM_MCP_DATA`.

## Autorización

1. En Google Cloud, crea un cliente OAuth de tipo **Escritorio** y guarda su JSON como `credentials.json` en la carpeta de datos.
2. Ejecuta:

   ```bash
   .venv/bin/python server.py autorizar
   ```

3. Abre `http://localhost:8767` con el perfil de Chrome del instituto y **marca todas las casillas** de permisos. Si desmarcas alguna, el servidor te dice cuál falta y no guarda el token.

Permisos que se piden, todos de solo lectura:

| Permiso | ¿Imprescindible? | Para |
|---|---|---|
| `classroom.courses.readonly` | Sí | clases |
| `classroom.coursework.me.readonly` | Sí | tus tareas, entregas, notas y rúbricas |
| `classroom.announcements.readonly` | No | `avisos` y avisos en `novedades`/`buscar` |
| `classroom.courseworkmaterials.readonly` | No | `materiales` y materiales en `novedades`/`buscar` |
| `classroom.topics.readonly` | No | nombre del tema en tareas y materiales, y buscar por tema |

Google suele guardar el segundo con el nombre `classroom.student-submissions.me.readonly`. Los dos nombres valen para lo mismo y el servidor acepta cualquiera. **Un token de la versión anterior sigue funcionando**, pero no incluye avisos, materiales ni temas: para activarlos, vuelve a ejecutar `autorizar`.

Para revocar el acceso y borrar el token: `.venv/bin/python server.py desconectar`.

**Caducidad a los 7 días:** si la app OAuth está en modo *Pruebas*, Google invalida el token de renovación a la semana y hay que volver a ejecutar `autorizar`. Si tu app está en Pruebas, define `CLASSROOM_MCP_CADUCIDAD_DIAS=7`: el último día, las respuestas incluyen `aviso_token` y el asistente te avisará antes de que deje de funcionar. `comprobar` muestra cuántos días hace que autorizaste. Para evitar la caducidad, publica la app (Google Auth Platform → Público → Publicar). Para uso personal no hace falta verificarla: Google mostrará un aviso de «app no verificada» que puedes aceptar. Ojo: el administrador del centro puede bloquear apps no verificadas en cuentas educativas.

## Vamos a comprobar que funciona

```bash
.venv/bin/python server.py comprobar
```

Hace consultas reales a Google y muestra solo recuentos: permisos guardados, número de clases, tareas, pendientes y tareas sin registro de entrega. También dice qué clase falla y por qué. Nunca imprime tokens.

## Uso local en ChatGPT, Codex, Claude, Gemini y Antigravity

Todos los clientes usan el mismo servidor local por stdio, arrancado por un único lanzador (`bin/classroom-mcp`), y la misma autorización de Google. Sin VPS, sin túneles y sin API keys de proveedores de IA.

| Cliente | Cómo se instala |
|---|---|
| ChatGPT Desktop | Subir `dist/classroom-mcp-chatgpt-codex.zip` como plugin |
| Codex CLI | Plugin del mismo ZIP, o `sh instalar.sh codex` |
| Claude Code | Plugin `dist/classroom-mcp-claude-code.zip`, o `sh instalar.sh claude-code` |
| Claude Desktop | Extensión `dist/classroom-mcp.mcpb`, o `sh instalar.sh claude-desktop` |
| Gemini CLI | Extensión `dist/classroom-mcp-gemini-cli.zip`, o `sh instalar.sh gemini` |
| Antigravity CLI | Plugin `dist/classroom-mcp-antigravity.zip`, o `sh instalar.sh antigravity` |

Los pasos de cada uno, y qué se ha probado, están en [INSTALACION.md](INSTALACION.md). Para regenerar y verificar los paquetes tras cambiar el código: `python3 empaquetar.py`. Comprueba que cada ZIP lleve sus archivos ocultos en la raíz, que los JSON sean válidos, que el lanzador conserve el permiso de ejecución y que no haya credenciales ni tokens.

## Uso remoto opcional (VPS, para usarlo sin tener el Mac encendido)

`server.py http` sirve el MCP por *streamable HTTP*. Ninguna petición llega al MCP sin un secreto, que puede ir de dos formas:

- en la cabecera `Authorization: Bearer <secreto>`;
- en la ruta: `https://tu-dominio/<secreto>/mcp`, para clientes que no permiten poner cabeceras.

| Variable | Valor |
|---|---|
| `CLASSROOM_MCP_TOKEN` | Obligatoria. 32 caracteres o más: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `CLASSROOM_MCP_PUBLIC_HOST` | Dominio público, p. ej. `classroom.tudominio.es` (vale también con `https://` delante). Sin él, el MCP rechaza el `Host` con 421. |
| `CLASSROOM_MCP_HOST` / `CLASSROOM_MCP_PORT` | Por defecto `127.0.0.1` / `8000`. Déjalo en 127.0.0.1 detrás del proxy. |
| `CLASSROOM_MCP_DATA` | Carpeta con `credentials.json` y `token.json`. |
| `CLASSROOM_MCP_CADUCIDAD_DIAS` | `7` si la app OAuth está en modo Pruebas (activa el aviso de caducidad). |

**1. Token en el VPS.** Copia `credentials.json` y `token.json` desde el Mac (`scp`, con `chmod 600`). También puedes autorizar directamente en el VPS con un túnel: `ssh -L 8767:localhost:8767 usuario@vps`, ejecuta `server.py autorizar` en el VPS y abre `http://localhost:8767` en el Mac.

**2. Servicio systemd** (`/etc/systemd/system/classroom-mcp.service`):

```ini
[Unit]
Description=Classroom MCP
After=network-online.target

[Service]
User=classroom
WorkingDirectory=/opt/classroom-mcp
EnvironmentFile=/etc/classroom-mcp.env
ExecStart=/opt/classroom-mcp/.venv/bin/python server.py http
Restart=on-failure
RestartSec=30

[Install]
WantedBy=multi-user.target
```

Pon las variables en `/etc/classroom-mcp.env` y protégelo con `chmod 600`.

**3. HTTPS con Caddy** (`/etc/caddy/Caddyfile`). Caddy obtiene el certificado solo y no registra las peticiones salvo que añadas `log`. No lo añadas: la URL contiene el secreto.

```
classroom.tudominio.es {
    reverse_proxy 127.0.0.1:8000
}
```

**4. ChatGPT.** Activa el modo desarrollador de conectores y crea un conector con la URL `https://classroom.tudominio.es/<secreto>/mcp`, sin autenticación (el secreto va en la ruta). Esto **no se ha probado aún contra ChatGPT**. Sí se ha probado con el cliente MCP oficial: la cabecera, la ruta secreta, el 401 sin secreto y el 421 con un `Host` ajeno.

**5. Calendario.** Suscríbete a `https://classroom.tudominio.es/<secreto>/calendario.ics`: en Google Calendar, *Otros calendarios → Desde URL*; en Calendario de Apple, *Archivo → Nueva suscripción*. Incluye las entregas desde hace 30 días: las pendientes como «Entregar [Clase] …», con aviso el día antes (Google Calendar ignora los avisos de calendarios suscritos), y las entregadas con ✓. Google Calendar refresca las suscripciones cada varias horas, no al instante. Sin VPS: `python server.py calendario entregas.ics` e importa el archivo.

`/healthz` responde `ok` sin secreto ni datos, para monitores como UptimeRobot.

Seguridad: quien tenga la URL puede leer tus tareas y notas (nunca escribir). Si se filtra, cambia `CLASSROOM_MCP_TOKEN` y reinicia el servicio. El servidor no registra las rutas (`access_log` desactivado).

## Si algo no funciona

- **«Acceso bloqueado» / `admin_policy_enforced`**: el centro no permite apps de terceros no verificadas. Es habitual en cuentas educativas de menores. Solo el administrador del centro puede permitirlo. Una cuenta personal de Google inscrita en las clases sí funciona.
- **«Google no ha verificado esta app»**: es normal en un proyecto propio. Pulsa *Configuración avanzada* → *Ir a …*.
- **Desmarcaste una casilla**: si era imprescindible, `autorizar` no guarda nada y te dice cuál falta. Si era opcional, guarda el token y avisa de qué queda desactivado.
- **Claude Desktop no ve el servidor**: ciérralo del todo (Cmd+Q, no solo la ventana) y vuelve a abrirlo después de editar la configuración. Usa rutas absolutas a `.venv/bin/python`.
- **Antes funcionaba y ahora pide autorizar**: el token caducó (app en modo *Pruebas*, 7 días) o se revocó. Ejecuta `autorizar` otra vez.

## Pruebas

```bash
python3 tests/test_server.py
```

48 pruebas aisladas, sin red ni dependencias: fechas (horario de verano y «24:00»), alias y permisos opcionales, token (lectura, renovación, fecha de autorización y aviso de caducidad), resolución de clases y tareas por nombre, pendientes con agenda y filtros, novedades con notas y devoluciones, clases archivadas, límites, avisos, materiales, temas, búsqueda, notas con categorías ponderadas, detalle con rúbrica, calendario `.ics`, paginación, caché, el middleware del secreto HTTP, la validación del dominio público los paquetes de cada plataforma, la lectura de adjuntos (Office, ZIP con límites anti-bomba, imágenes, partes, comentarios), `hoy`, `asignatura`, el expediente de tarea, siglas y URLs, la memoria local (`marcar_tarea`, `cambios`) y el tono.

## Pendiente de verificar con datos reales

- Ejecutar `server.py comprobar` con tu token. Hasta ahora solo se ha probado con datos simulados y con un token falso (que da el aviso de reautorización correcto).
- Revisar con casos reales las tareas devueltas sin nota, las entregas sin estado (`revisar_estado`), los adjuntos y la rúbrica de `detalle_tarea`. Leer rúbricas puede no estar disponible en todos los centros; si falla, simplemente no aparece.
- Conectar con ChatGPT a través del VPS.

## Ojo con tus credenciales

No subas ni compartas `credentials.json`, `token.json`, el secreto HTTP, enlaces de autorización ni códigos de redirección. Si entregas el proyecto a terceros, no incluyas la carpeta de datos, `.venv` ni ficheros `.env`.
