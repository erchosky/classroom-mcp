"""Genera los paquetes de instalación de cada plataforma en dist/ y los verifica.

    python3 empaquetar.py

Un solo servidor (server.py) y un solo lanzador (bin/classroom-mcp): cada paquete solo añade el
manifiesto que su cliente espera. Los manifiestos se generan aquí a partir de METADATA, así que
nombre, versión y descripción no se duplican a mano. Solo usa la biblioteca estándar.
"""
import json
import stat
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / 'dist'

METADATA = {
    'name': 'classroom-mcp',
    'display_name': 'Classroom MCP',
    'version': '2.1.0',
    'description': 'Consulta tu Google Classroom de alumno en solo lectura: pendientes, novedades, notas, '
                   'avisos, materiales y detalle de tareas.',
    'short': 'Tu Classroom en solo lectura',  # máx. 30 caracteres (ChatGPT/Codex)
    'author': 'Chosky',
    'keywords': ['google-classroom', 'classroom', 'educacion', 'tareas', 'notas', 'mcp'],
    'server': 'classroom',  # nombre del servidor MCP en todos los clientes
}
PROMPTS = ['¿Qué tengo pendiente esta semana?', '¿Qué hay nuevo en Classroom?', '¿Cómo voy de notas?']
TOOLS = [
    ('listar_clases', 'Clases en las que eres alumno, incluidas las archivadas si se pide.'),
    ('pendientes', 'Lo que falta por entregar, con agenda y días restantes.'),
    ('novedades', 'Tareas, notas, devoluciones, avisos y materiales recientes.'),
    ('avisos', 'Avisos del profesor en el tablón.'),
    ('listar_tareas', 'Tareas de una clase con plazo, estado y nota.'),
    ('detalle_tarea', 'Enunciado, materiales, rúbrica y tu entrega.'),
    ('materiales', 'Material de clase con su tema.'),
    ('buscar', 'Búsqueda en tareas, materiales, avisos y adjuntos.'),
    ('notas', 'Notas por clase con media ponderada estimada.'),
    ('hoy', 'Parte del día: urgente, vencidas, notas nuevas, avisos y días cargados.'),
    ('asignatura', 'Radiografía de una asignatura organizada por temas.'),
    ('leer_adjunto', 'Lee el contenido de PDFs, documentos, presentaciones, hojas, ZIP e imágenes de Drive.'),
    ('cambios', 'Qué ha cambiado desde la última consulta.'),
    ('marcar_tarea', 'Recuerda en local tu estado de una tarea (ignorar, en progreso...).'),
]

# Archivos comunes a todos los paquetes (el mismo código para todos).
COMMON = ['server.py', 'lectores.py', 'requirements.txt', 'bin/classroom-mcp', 'assets/icon.png', 'README.md', 'INSTALACION.md']
LAUNCHER = 'bin/classroom-mcp'
FORBIDDEN = ('credentials.json', 'token.json', 'client_secret', '.env', '.venv/', '__pycache__', '.pyc',
             '.token-', 'venv/', '.DS_Store')

# ChatGPT/Codex pueden resolver la carpeta del plugin de tres formas según la versión: sustituyendo
# ${PLUGIN_ROOT} en args, exportándola como variable de entorno o arrancando en cwd="." (la carpeta
# del plugin, comprobado con Codex CLI). Este arranque prueba las tres y usa la primera que exista.
OPENAI_BOOT = ('for d in "$1" "$PLUGIN_ROOT" "$PWD"; do if [ -f "$d/bin/classroom-mcp" ]; then '
               'exec /bin/sh "$d/bin/classroom-mcp"; fi; done; '
               'echo "classroom-mcp: no encuentro la carpeta del plugin" >&2; exit 1')


def dump(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + '\n'


def readme(platform, steps):
    return (f'Classroom MCP {METADATA["version"]} para {platform}\n{"=" * 60}\n\n'
            'Requisito: uv (brew install uv) o Python 3.10+. La autorización de Google se hace una vez y la\n'
            'comparten todos los clientes (se guarda en ~/.classroom-mcp, nunca dentro del paquete).\n\n'
            + steps.strip() + '\n\nMás detalles: INSTALACION.md\n')


AUTH = '''
1. Autoriza con Google (una sola vez para todos los clientes), desde esta carpeta:
     sh bin/classroom-mcp autorizar
     sh bin/classroom-mcp comprobar
'''


def chatgpt_codex():
    m = METADATA
    return {
        '.codex-plugin/plugin.json': dump({
            'name': m['name'], 'version': m['version'], 'description': m['description'],
            'author': {'name': m['author']}, 'keywords': m['keywords'],
            'mcpServers': './.mcp.json',
            'interface': {
                'displayName': m['display_name'], 'shortDescription': m['short'],
                'longDescription': m['description'], 'developerName': m['author'],
                'category': 'Productivity', 'capabilities': [],
                'composerIcon': './assets/icon.png', 'logo': './assets/icon.png',
                'brandColor': '#1E8E3E', 'defaultPrompt': PROMPTS,
            },
        }),
        '.mcp.json': dump({'mcpServers': {m['server']: {
            'type': 'stdio', 'command': '/bin/sh',
            'args': ['-c', OPENAI_BOOT, 'classroom-mcp', '${PLUGIN_ROOT}'], 'cwd': '.'}}}),
        # Permite instalarlo en Codex CLI como marketplace local de un solo plugin.
        '.agents/plugins/marketplace.json': dump({
            'name': 'classroom-mcp-local', 'interface': {'displayName': 'Classroom MCP (local)'},
            'plugins': [{'name': m['name'], 'source': {'source': 'local', 'path': './'},
                         'policy': {'installation': 'AVAILABLE', 'authentication': 'ON_INSTALL'},
                         'category': 'Productivity'}]}),
        'LEEME.txt': readme('ChatGPT Desktop y Codex', AUTH + '''
2. ChatGPT Desktop: Plugins > Crear plugin > Subir ZIP > elige este mismo ZIP sin descomprimir.
   (Los plugins con servidor local solo funcionan en la app de escritorio, no en la web.)
3. Codex CLI, desde la carpeta descomprimida:
     codex plugin marketplace add "$PWD"
     codex plugin add classroom-mcp@classroom-mcp-local
   Alternativa sin plugin:  codex mcp add classroom -- /bin/sh "$PWD/bin/classroom-mcp"
'''),
    }


def claude_code():
    m = METADATA
    return {
        '.claude-plugin/plugin.json': dump({
            'name': m['name'], 'version': m['version'], 'description': m['description'],
            'author': {'name': m['author']}, 'keywords': m['keywords']}),
        # Claude Code solo sustituye ${CLAUDE_PLUGIN_ROOT} (comprobado con Claude Code 2.1).
        '.mcp.json': dump({'mcpServers': {m['server']: {
            'command': '/bin/sh', 'args': ['${CLAUDE_PLUGIN_ROOT}/bin/classroom-mcp']}}}),
        '.claude-plugin/marketplace.json': dump({
            'name': 'classroom-mcp-local', 'owner': {'name': m['author']},
            'description': 'Marketplace local con un solo plugin: Classroom MCP.',
            'plugins': [{'name': m['name'], 'source': './', 'description': m['description'],
                         'version': m['version']}]}),
        'LEEME.txt': readme('Claude Code', AUTH + '''
2. Desde la carpeta descomprimida:
     claude plugin marketplace add "$PWD"
     claude plugin install classroom-mcp@classroom-mcp-local
   Alternativa sin plugin:  claude mcp add --scope user classroom -- /bin/sh "$PWD/bin/classroom-mcp"
3. Comprueba con:  claude mcp list   (debe salir plugin:classroom-mcp:classroom conectado)
'''),
    }


def claude_desktop():
    m = METADATA
    return {
        # MCPB con runtime uv: Claude Desktop crea el entorno con pyproject.toml (manifest 0.4).
        'manifest.json': dump({
            'manifest_version': '0.4', 'name': m['name'], 'display_name': m['display_name'],
            'version': m['version'], 'description': m['description'],
            'long_description': m['description'] + ' La autorización de Google se hace una vez con '
                                '«sh bin/classroom-mcp autorizar» y se guarda en ~/.classroom-mcp.',
            'author': {'name': m['author']}, 'icon': 'icon.png', 'keywords': m['keywords'],
            # Con type=uv Claude Desktop lanza el servidor con su propio uv; mcp_config se incluye porque
            # alguna versión del esquema lo exige, y describe lo mismo.
            'server': {'type': 'uv', 'entry_point': 'server.py',
                       'mcp_config': {'command': 'uv', 'args': ['run', '--directory', '${__dirname}', 'server.py']}},
            'tools': [{'name': n, 'description': d} for n, d in TOOLS],
            'compatibility': {'platforms': ['darwin', 'win32'], 'runtimes': {'python': '>=3.10'}},
        }),
        'pyproject.toml': (ROOT / 'pyproject.toml').read_text(encoding='utf-8'),
        'icon.png': (ROOT / 'assets/icon.png').read_bytes(),
        'LEEME.txt': readme('Claude Desktop', '''
1. Autoriza con Google una vez (desde la carpeta del proyecto o de cualquier otro paquete):
     sh bin/classroom-mcp autorizar
2. Instala la extensión: doble clic en classroom-mcp.mcpb, o Claude > Ajustes > Extensiones >
   Configuración avanzada > Instalar extensión.
   Alternativa sin extensión:  sh instalar.sh claude-desktop   (desde el proyecto)
'''),
    }


def gemini():
    m = METADATA
    return {
        'gemini-extension.json': dump({
            'name': m['name'], 'version': m['version'], 'description': m['description'],
            'mcpServers': {m['server']: {'command': '/bin/sh',
                                         'args': ['${extensionPath}${/}bin${/}classroom-mcp'],
                                         'cwd': '${extensionPath}'}}}),
        'LEEME.txt': readme('Gemini CLI', AUTH + '''
2. Instala la extensión (desde la carpeta que contiene esta carpeta classroom-mcp):
     gemini extensions install ./classroom-mcp
3. Comprueba con:  gemini mcp list
Nota: Google sustituyó Gemini CLI por Antigravity CLI (agy) en junio de 2026. Para Antigravity usa
su paquete propio, o importa esta extensión con:  agy plugin import gemini
'''),
    }


def antigravity():
    m = METADATA
    return {
        '.antigravity-plugin/plugin.json': dump({
            '$schema': 'https://antigravity.google/schemas/v1/plugin.json',
            'name': m['name'], 'displayName': m['display_name'], 'version': m['version'],
            'description': m['description'], 'logo': 'assets/icon.png', 'suggestedPrompts': PROMPTS,
            'author': {'name': m['author']}, 'keywords': m['keywords']}),
        # Antigravity sustituye ${PLUGIN_ROOT} en args (documentado) y lo exporta como variable.
        'mcp_config.json': dump({'mcpServers': {m['server']: {
            'command': '/bin/sh', 'args': ['${PLUGIN_ROOT}/bin/classroom-mcp']}}}),
        'LEEME.txt': readme('Antigravity CLI (agy, sucesor de Gemini CLI)', AUTH + '''
2. Valida e instala (desde la carpeta que contiene esta carpeta classroom-mcp):
     agy plugin validate ./classroom-mcp
     agy plugin install ./classroom-mcp
3. Comprueba con:  agy plugin list
'''),
    }


# (archivo, función, carpeta raíz dentro del ZIP: '' = archivos en la raíz)
PACKAGES = [
    ('classroom-mcp-chatgpt-codex.zip', chatgpt_codex, ''),
    ('classroom-mcp-claude-code.zip', claude_code, ''),
    ('classroom-mcp.mcpb', claude_desktop, ''),
    ('classroom-mcp-gemini-cli.zip', gemini, 'classroom-mcp/'),
    ('classroom-mcp-antigravity.zip', antigravity, 'classroom-mcp/'),
]
REQUIRED = {
    'classroom-mcp-chatgpt-codex.zip': ['.codex-plugin/plugin.json', '.mcp.json', '.agents/plugins/marketplace.json'],
    'classroom-mcp-claude-code.zip': ['.claude-plugin/plugin.json', '.mcp.json', '.claude-plugin/marketplace.json'],
    'classroom-mcp.mcpb': ['manifest.json', 'pyproject.toml', 'icon.png'],
    'classroom-mcp-gemini-cli.zip': ['gemini-extension.json'],
    'classroom-mcp-antigravity.zip': ['.antigravity-plugin/plugin.json', 'mcp_config.json'],
}


def add(archive, name, data, executable=False):
    info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = ((0o755 if executable else 0o644) | stat.S_IFREG) << 16  # conserva +x al extraer
    archive.writestr(info, data)


def build(dest=DIST):
    dest.mkdir(exist_ok=True)
    built = []
    for filename, generator, prefix in PACKAGES:
        files = {path: (ROOT / path).read_bytes() for path in COMMON}
        files.update(generator())
        target = dest / filename
        with zipfile.ZipFile(target, 'w') as archive:
            for name in sorted(files):
                data = files[name]
                add(archive, prefix + name, data if isinstance(data, bytes) else data.encode('utf-8'),
                    executable=name == LAUNCHER)
        built.append(target)
    return built


def verify(path):
    """Devuelve la lista de problemas del paquete (vacía si está bien)."""
    problems = []
    prefix = next(p for f, _, p in PACKAGES if f == path.name)
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:
            problems.append('ZIP corrupto')
        names = archive.namelist()
        members = {n[len(prefix):]: n for n in names if n.startswith(prefix)}
        if len(members) != len(names):
            problems.append(f'hay archivos fuera de {prefix!r}')
        for required in REQUIRED[path.name] + COMMON:
            if required not in members:
                problems.append(f'falta {required}')
        for name in names:
            if name.startswith('/') or '..' in name.split('/'):
                problems.append(f'ruta insegura: {name}')
            if any(bad in name for bad in FORBIDDEN):
                problems.append(f'archivo prohibido: {name}')
        for name in members:
            if name.endswith('.json'):
                try:
                    json.loads(archive.read(members[name]))
                except ValueError as exc:
                    problems.append(f'{name} no es JSON válido: {exc}')
        launcher = archive.getinfo(members.get(LAUNCHER, LAUNCHER)) if LAUNCHER in members else None
        if launcher and not (launcher.external_attr >> 16) & 0o111:
            problems.append(f'{LAUNCHER} sin permiso de ejecución')
        text = b''.join(archive.read(n) for n in names if n.endswith(('.json', '.txt', '.toml')))
        for secret in (b'refresh_token', b'client_secret"', b'"token":'):
            if secret in text:
                problems.append(f'posible secreto en un manifiesto ({secret.decode()})')
    return problems


def main():
    ok = True
    for path in build():
        problems = verify(path)
        with zipfile.ZipFile(path) as archive:
            hidden = sorted({n.split('/')[0] if not n.startswith('classroom-mcp/') else n.split('/')[1]
                             for n in archive.namelist()} & {'.codex-plugin', '.claude-plugin', '.agents',
                                                             '.mcp.json', '.antigravity-plugin'})
        status = 'OK' if not problems else 'ERROR: ' + '; '.join(problems)
        print(f'{path.name:34} {path.stat().st_size // 1024:4d} KB  ocultos: {", ".join(hidden) or "-":45} {status}')
        ok &= not problems
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
