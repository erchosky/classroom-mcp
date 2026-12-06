#!/bin/sh
# Registra Classroom MCP directamente en los clientes instalados, sin sistema de plugins.
# El servidor queda apuntando a ESTA carpeta: no la muevas ni la borres después.
#
#   sh instalar.sh                 todos los clientes detectados
#   sh instalar.sh codex           solo uno: codex | claude-code | claude-desktop | gemini | antigravity
#
# Las configuraciones JSON se editan con copia de seguridad (.bak) y conservando lo que ya hubiera.
set -eu

HERE=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
LAUNCHER="$HERE/bin/classroom-mcp"
NAME=classroom
ONLY="${1:-todos}"

merge_json() {  # merge_json <archivo> : añade/actualiza mcpServers.classroom
    python3 - "$1" "$LAUNCHER" "$NAME" <<'PY'
import json, shutil, sys
from pathlib import Path
path, launcher, name = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
data = {}
if path.exists():
    shutil.copy2(path, path.with_name(path.name + '.bak'))
    data = json.loads(path.read_text(encoding='utf-8') or '{}')
data.setdefault('mcpServers', {})[name] = {'command': '/bin/sh', 'args': [launcher]}
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
PY
}

want() { [ "$ONLY" = todos ] || [ "$ONLY" = "$1" ]; }
done_any=0

if want codex && command -v codex >/dev/null 2>&1; then
    codex mcp remove "$NAME" >/dev/null 2>&1 || true
    codex mcp add "$NAME" -- /bin/sh "$LAUNCHER" && echo "✓ Codex" && done_any=1
fi
if want claude-code && command -v claude >/dev/null 2>&1; then
    claude mcp remove --scope user "$NAME" >/dev/null 2>&1 || true
    claude mcp add --scope user "$NAME" -- /bin/sh "$LAUNCHER" && echo "✓ Claude Code" && done_any=1
fi
DESKTOP_CONFIG="$HOME/Library/Application Support/Claude/claude_desktop_config.json"
if want claude-desktop && [ -d "$HOME/Library/Application Support/Claude" ]; then
    merge_json "$DESKTOP_CONFIG" && echo "✓ Claude Desktop (reinícialo con Cmd+Q)" && done_any=1
fi
if want gemini && command -v gemini >/dev/null 2>&1; then
    gemini mcp remove -s user "$NAME" >/dev/null 2>&1 || true
    gemini mcp add -s user "$NAME" /bin/sh "$LAUNCHER" && echo "✓ Gemini CLI" && done_any=1
fi
if want antigravity && { command -v agy >/dev/null 2>&1 || [ -d "$HOME/.gemini/config" ]; }; then
    merge_json "$HOME/.gemini/config/mcp_config.json" && echo "✓ Antigravity" && done_any=1
fi

if [ "$done_any" = 0 ]; then
    echo "No se ha encontrado el cliente pedido ($ONLY)." >&2
    exit 1
fi
echo
echo "Si aún no lo has hecho, autoriza con Google (una vez para todos):  sh bin/classroom-mcp autorizar"
