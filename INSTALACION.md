# Instalación por cliente

Aquí te dejo cómo instalarlo según la IA que uses. Todos los clientes utilizan el mismo servidor y la misma autorización de Google, así que solo tienes que configurar tu cuenta una vez. Para usarlo en local no necesitas VPS ni claves de API de una IA.

## 0. Antes de nada (una vez)

1. **uv** (recomendado): `brew install uv`. El lanzador descarga las dependencias la primera vez y las reutiliza. Sin uv, usa Python 3.10 o superior y crea un entorno en `~/.classroom-mcp/venv`.
2. Guarda el JSON OAuth de Google (tipo «Escritorio») como `~/.classroom-mcp/credentials.json`.
3. Autoriza y comprueba, desde la carpeta de cualquier paquete o del proyecto:

   ```bash
   sh bin/classroom-mcp autorizar
   ```

   ```bash
   sh bin/classroom-mcp comprobar
   ```

Opcional:
- `sh bin/classroom-mcp autorizar --drive` permite que el asistente lea el contenido de los PDF y documentos adjuntos.
- El tono gamberro viene activado; `sh bin/classroom-mcp tono normal` lo desactiva.

Los dos se explican en el README.

El token queda en `~/.classroom-mcp/token.json` y lo usan todos los clientes. **Ningún paquete contiene credenciales ni tokens.** Hacer `comprobar` antes tiene otra ventaja: deja las dependencias en caché, así que el primer arranque desde un cliente es rápido y no agota su tiempo de espera.

## Paquetes (`dist/`, se regeneran con `python3 empaquetar.py`)

| Cliente | Paquete | Manifiesto | Ruta del plugin en la configuración |
|---|---|---|---|
| ChatGPT Desktop y Codex | `classroom-mcp-chatgpt-codex.zip` | `.codex-plugin/plugin.json` + `.mcp.json` | `${PLUGIN_ROOT}` o `cwd` relativo |
| Claude Code | `classroom-mcp-claude-code.zip` | `.claude-plugin/plugin.json` + `.mcp.json` | `${CLAUDE_PLUGIN_ROOT}` |
| Claude Desktop | `classroom-mcp.mcpb` | `manifest.json` (MCPB 0.4, runtime uv) | el propio paquete |
| Gemini CLI | `classroom-mcp-gemini-cli.zip` | `gemini-extension.json` | `${extensionPath}` |
| Antigravity CLI (`agy`) | `classroom-mcp-antigravity.zip` | `.antigravity-plugin/plugin.json` + `mcp_config.json` | `${PLUGIN_ROOT}` |

Cada cliente expande una variable distinta. Por ejemplo, Claude Code solo sustituye `${CLAUDE_PLUGIN_ROOT}` y además carga a la vez `.mcp.json` y el `mcpServers` del manifiesto (comprobado con Claude Code 2.1). Por eso un `.mcp.json` común rompería algún cliente, y hay un paquete por plataforma. Todos llevan el mismo código.

## ChatGPT Desktop

1. Plugins → Crear plugin → **Subir ZIP** → `classroom-mcp-chatgpt-codex.zip` (tal cual, sin descomprimir).
2. El ZIP lleva `.codex-plugin/plugin.json` y `.mcp.json` **en la raíz**, que es lo que pedía el error «Plugin archive must contain…». El ZIP anterior no llevaba ningún manifiesto y además tenía todo dentro de una subcarpeta.
3. Los servidores locales (stdio) solo funcionan en la **app de escritorio**: en chatgpt.com no.

Limitación: OpenAI documenta los plugins con servidor local como «solo escritorio», y su publicación en el directorio está limitada a socios aprobados. La subida personal del ZIP no la he podido probar desde aquí.

## Codex CLI

Opción plugin, desde la carpeta descomprimida de `classroom-mcp-chatgpt-codex.zip`:

```bash
codex plugin marketplace add "$PWD"
```

```bash
codex plugin add classroom-mcp@classroom-mcp-local
```

Opción directa (sin plugin), desde el proyecto: `sh instalar.sh codex`. Equivale a `codex mcp add classroom -- /bin/sh "$PWD/bin/classroom-mcp"`.

Comprueba con `codex mcp list`.

## Claude Code

Desde la carpeta descomprimida de `classroom-mcp-claude-code.zip`:

```bash
claude plugin marketplace add "$PWD"
```

```bash
claude plugin install classroom-mcp@classroom-mcp-local
```

Comprueba con `claude mcp list`: debe salir `plugin:classroom-mcp:classroom … ✔ Connected`. Opción directa: `sh instalar.sh claude-code`.

## Claude Desktop

Doble clic en `classroom-mcp.mcpb`, o Ajustes → Extensiones → Configuración avanzada → Instalar extensión. Usa el runtime uv de MCPB: Claude Desktop prepara el entorno a partir de `pyproject.toml`.

Opción directa (edita `claude_desktop_config.json` con copia `.bak`): `sh instalar.sh claude-desktop`, y luego cierra Claude del todo con Cmd+Q y vuelve a abrirlo.

## Gemini CLI

```bash
gemini extensions install ./classroom-mcp
```

(desde la carpeta donde descomprimiste `classroom-mcp-gemini-cli.zip`). Comprueba con `gemini mcp list`. Opción directa: `sh instalar.sh gemini`.

Google sustituyó Gemini CLI por **Antigravity CLI** en junio de 2026. Si ya usas `agy`, usa el paquete siguiente, o importa la extensión con `agy plugin import gemini`.

## Antigravity CLI (`agy`)

```bash
agy plugin validate ./classroom-mcp
```

```bash
agy plugin install ./classroom-mcp
```

Comprueba con `agy plugin list`. Opción directa (edita `~/.gemini/config/mcp_config.json` con copia `.bak`): `sh instalar.sh antigravity`.

## Qué se ha comprobado y qué no

- **Probado aquí**: el servidor por stdio a través del lanzador, con uv y sin uv (entorno propio), usando el cliente MCP oficial; los manifiestos de Claude Code (`claude plugin validate`, instalación con marketplace local en un perfil aislado y `claude mcp list` conectado); Codex CLI (`codex plugin marketplace add` y `plugin add` en un `CODEX_HOME` aislado, con la configuración del servidor resuelta); el manifiesto MCPB con el validador oficial; y la estructura de cada ZIP (`python3 empaquetar.py`, que comprueba archivos ocultos, JSON, permisos y que no haya secretos).
- **Sin probar**: la subida a ChatGPT Desktop, Gemini CLI y Antigravity (no están instalados aquí), y el arranque real del servidor dentro de Codex (exige una sesión autenticada). Los manifiestos siguen la documentación oficial de cada uno.
- **Sistemas**: macOS y Linux (el lanzador es `sh`). El paquete de Claude Desktop (runtime uv) no depende de `sh`, pero en Windows no se ha probado.
