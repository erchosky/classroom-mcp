# Cambios

## 2.1.0 — que la IA lea y conecte

- `leer_adjunto`: el contenido real de los adjuntos (PDF, Docs/Slides/Sheets de Google, Word, PowerPoint, Excel, notebooks, código, ZIP), por partes. Las imágenes llegan como imagen MCP y se pueden traer los comentarios del margen. Activación opcional con `autorizar --drive`.
- `hoy`: el parte del día en una llamada. `asignatura`: una materia entera por temas.
- `detalle_tarea` ahora es un expediente: materiales del mismo tema, avisos que mencionan la tarea, tiempo restante, comentarios del profesor en tus archivos y enunciados de hasta 12 000 caracteres (avisa si se recorta).
- Memoria local: `marcar_tarea` (ignorar, hecha fuera, en progreso con nota) y `cambios` (plazos movidos, enunciados editados, adjuntos sustituidos, notas nuevas...).
- `clase` acepta siglas (BD, MME) y URLs de Classroom; las tareas pendientes llevan `faltan` («faltan 29 h»).
- Prompts para Claude: `plan_semanal`, `preparar_examen`, `revisar_entrega`.
- Tono `sarcastico` **activado por defecto**, con «cambio de chip» a modo serio para estudiar. Se desactiva con `sh bin/classroom-mcp tono normal`.
- Nueva dependencia: `pypdf`.

## 2.0.0 — multiplataforma

- Un solo servidor y un solo lanzador (`bin/classroom-mcp`) para ChatGPT Desktop, Codex, Claude Code, Claude Desktop, Gemini CLI y Antigravity CLI, todos por stdio local y con la misma autorización de Google.
- Paquetes por plataforma en `dist/`, generados y verificados por `empaquetar.py` (sin credenciales ni tokens).
- Arreglado el error de ChatGPT «Plugin archive must contain `.codex-plugin/plugin.json`…»: el ZIP no tenía manifiesto y lo tenía todo dentro de una subcarpeta. Ahora lleva `.codex-plugin/plugin.json` y `.mcp.json` en la raíz.
- `instalar.sh` registra el servidor directamente en los clientes detectados, con copia de seguridad de las configuraciones JSON.
- El lanzador encuentra `uv` aunque las apps de escritorio no hereden el PATH de la terminal y, si no hay uv, crea un entorno propio en `~/.classroom-mcp/venv`.
- `INSTALACION.md`: pasos por cliente y qué se ha probado.

## 1.x — respecto a la versión inicial

### Qué tienes que hacer tú

1. Instala uv (`brew install uv`) o deja que el lanzador cree su entorno.
2. `sh bin/classroom-mcp autorizar`: para activar avisos, materiales y temas. Tu token anterior sigue funcionando para lo demás.
3. `sh bin/classroom-mcp comprobar`: primera prueba con tus datos reales.
4. Instala el paquete de cada cliente según INSTALACION.md.
5. Las herramientas `buscar_tareas` e `id_clase` ya no existen: ahora son `buscar` y `clase` (acepta nombre o ID).

### Fallos corregidos

- Permiso de tareas: se pide `classroom.coursework.me.readonly` (el documentado para `courseWork.list`) y se acepta su alias `student-submissions.me.readonly`.
- La comprobación de permisos del token no comprobaba nada (siempre daba por buenos los pedidos).
- Desmarcar una casilla en Google hacía fallar la autorización sin explicar por qué; ahora dice qué falta.
- El tiempo límite de `autorizar` no funcionaba (esperaba para siempre).
- Mensaje con un `LEEME.txt` inexistente y ruta fija aunque se usara `CLASSROOM_MCP_DATA`.
- Las clases en las que eres profesor salían con todas sus tareas en «revisar estado».
- `pendientes(dias=N)` escondía las tareas sin fecha.
- Las tareas con hora «24:00» (válida en la API) perdían la fecha.
- Las llamadas a Google no tenían tiempo máximo: si Google se colgaba, el asistente también.
- Tras volver a autorizar, podía seguir usándose el token y los datos anteriores en memoria.
- Guardado del token no atómico; ahora es atómico, con permisos 600 y nombre temporal único.
- Faltaban los IDs de tarea y la nota máxima en los resultados.
- Ordenación por fecha robusta al cambio de hora.

### Añadido

- Herramientas nuevas: `detalle_tarea` (enunciado, materiales, rúbrica con tu nivel, adjuntos entregados y fechas), `notas` (media con las ponderaciones reales de Classroom), `avisos`, `materiales` y `novedades` (incluye notas recién puestas y entregas devueltas).
- Clases y tareas por nombre, sin tildes ni mayúsculas; también clases archivadas.
- `pendientes` con agenda (vencidas, hoy, mañana, 7 días...), `dias_restantes`, fecha legible con día de la semana, tareas devueltas sin nota y filtro por clase.
- `buscar` en tareas, materiales y avisos, incluidos los temas y los nombres de los adjuntos.
- Temas (Tema 1, Evaluación 2...) en tareas y materiales.
- Consultas en paralelo, caché de 2 minutos, reintentos ante 429/5xx y límites en las listas largas.
- Comandos `comprobar`, `desconectar` y `calendario` (exporta las entregas a `.ics`).
- Modo `http` para VPS y ChatGPT: secreto obligatorio, calendario suscribible, `/healthz`, protección de `Host`, sin registrar rutas con secreto.
- Aviso opcional de caducidad del token (app en modo Pruebas) y registro de fallos en stderr sin datos sensibles.
- Todas las herramientas marcadas como de solo lectura (los clientes no piden confirmación).
- 31 pruebas automáticas.
